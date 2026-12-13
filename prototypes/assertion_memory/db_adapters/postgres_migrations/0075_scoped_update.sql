-- Isolated TEST scoped UPDATE. No runtime role is provisioned or granted here.
CREATE TABLE @schema@.memory_scoped_update_attempts(
 event_id text PRIMARY KEY, binding jsonb NOT NULL
);
REVOKE ALL ON TABLE @schema@.memory_scoped_update_attempts FROM PUBLIC;

CREATE FUNCTION @schema@.scoped_update_source_receipt(batch_key text, wanted_session text, wanted_scope text)
RETURNS TABLE(event_id text, prompt text, receipt_sha256 text)
LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT e.id,e.prompt,encode(sha256(convert_to(jsonb_build_array(
        b.batch_id,e.id,e.session_id,e.scope,b.stream_id,a.epoch,a.generation,r.delivery_seq,
        m.payload,to_jsonb(e))::text,'UTF8')),'hex')
 FROM @schema@.memory_capture_batches b
 JOIN @schema@.memory_private_capture_admissions a USING(batch_id)
 JOIN @schema@.memory_capture_batch_members member USING(batch_id)
 JOIN @schema@.memory_raw_events e ON e.id=member.event_id
 JOIN @schema@.memory_ingest_receipts r ON (r.event_id,r.stream_id,r.delivery_seq)=(e.id,b.stream_id,a.delivery_seq)
 JOIN @schema@.memory_message_receipts m ON (m.event_id,m.session_id,m.message_id)=(e.id,e.session_id,e.turn_id)
 WHERE b.batch_id=batch_key AND member.ordinal=0
   AND (b.session_id,e.session_id,e.scope)=(wanted_session,wanted_session,wanted_scope)
$$;
REVOKE ALL ON FUNCTION @schema@.scoped_update_source_receipt(text,text,text) FROM PUBLIC;

CREATE FUNCTION @schema@.record_scoped_update_attempt(
 batch_key text, wanted_session text, wanted_scope text, expected_receipt text,
 wanted_head text, expected_version int, expected_head_hash text, owner_token text,
 quote_start int, quote_end int, exact_quote text, reviewed_material_hash text
)
RETURNS text LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
DECLARE src record; frozen record; head_doc jsonb; binding jsonb; previous jsonb;
BEGIN
 IF inet_server_addr() IS NOT NULL
    OR NOT EXISTS(SELECT FROM @schema@.memory_base_pg_contract WHERE singleton=1 AND stage='test')
 THEN RETURN 'deny_stage_boundary'; END IF;
 IF NOT @schema@.private_capture_group_window(batch_key,120) THEN RETURN 'deny_authority'; END IF;
 SELECT * INTO src FROM @schema@.scoped_update_source_receipt(batch_key,wanted_session,wanted_scope);
 IF NOT FOUND OR src.receipt_sha256 IS DISTINCT FROM expected_receipt THEN RETURN 'deny_receipt'; END IF;
 SELECT * INTO frozen FROM @schema@.freeze_current_update(batch_key,wanted_head);
 IF NOT FOUND OR frozen.event->>'id' IS DISTINCT FROM src.event_id THEN RETURN 'deny_target'; END IF;

 -- Match the publication lock order. No model or signing operation under a lock.
 PERFORM 1 FROM @schema@.memory_capture_slots WHERE batch_id=batch_key FOR UPDATE;
 IF NOT FOUND THEN RETURN 'reacquire_lease'; END IF;
 PERFORM 1 FROM @schema@.memory_capture_batches b
  WHERE b.batch_id=batch_key AND b.state='dispatching' FOR UPDATE;
 IF NOT FOUND THEN RETURN 'reacquire_lease'; END IF;
 PERFORM 1 FROM @schema@.memory_graph_write_identities h WHERE h.thought_id=wanted_head FOR UPDATE;
 IF NOT FOUND THEN RETURN 'deny_target'; END IF;
 SELECT * INTO src FROM @schema@.scoped_update_source_receipt(batch_key,wanted_session,wanted_scope);
 IF NOT FOUND OR src.receipt_sha256 IS DISTINCT FROM expected_receipt THEN RETURN 'deny_receipt'; END IF;
 PERFORM 1 FROM @schema@.memory_capture_jobs j
 WHERE j.event_id=src.event_id AND j.status='running' AND j.phase='extract'
   AND j.lease_token=owner_token AND j.lease_until::timestamptz>clock_timestamp() AND j.extracted_ids='[]'
 FOR UPDATE;
 IF NOT FOUND THEN RETURN 'reacquire_lease'; END IF;
 SELECT * INTO frozen FROM @schema@.freeze_current_update(batch_key,wanted_head);
 IF NOT FOUND OR frozen.event->>'id' IS DISTINCT FROM src.event_id THEN RETURN 'deny_target'; END IF;
 head_doc:=frozen.prior::jsonb;
 IF (head_doc->>'version')::int IS DISTINCT FROM expected_version
    OR encode(sha256(convert_to(frozen.prior,'UTF8')),'hex') IS DISTINCT FROM expected_head_hash
 THEN RETURN 'refreeze_head'; END IF;
 IF quote_start IS NULL OR quote_end IS NULL OR quote_start<0 OR quote_end<=quote_start
    OR quote_end>char_length(src.prompt)
    OR substring(src.prompt FROM quote_start+1 FOR quote_end-quote_start) IS DISTINCT FROM exact_quote
    OR NOT coalesce(reviewed_material_hash~'^[0-9a-f]{64}$',false)
 THEN RETURN 'deny_material'; END IF;
 binding:=jsonb_build_object('batch',batch_key,'source',src.event_id,'session',wanted_session,'scope',wanted_scope,
   'receipt_sha256',expected_receipt,'head',wanted_head,'version',expected_version,'head_sha256',expected_head_hash,
   'lease',owner_token,'span',jsonb_build_array(quote_start,quote_end),'quote',exact_quote,
   'reviewed_material_sha256',reviewed_material_hash);
 INSERT INTO @schema@.memory_scoped_update_attempts VALUES(src.event_id,binding) ON CONFLICT DO NOTHING;
 IF FOUND THEN RETURN 'recorded'; END IF;
 SELECT r.binding INTO previous FROM @schema@.memory_scoped_update_attempts r WHERE r.event_id=src.event_id;
 RETURN CASE WHEN previous=binding THEN 'already_recorded' ELSE 'deny_conflict' END;
END $$;
REVOKE ALL ON FUNCTION @schema@.record_scoped_update_attempt(text,text,text,text,text,int,text,text,int,int,text,text) FROM PUBLIC;

CREATE TABLE @schema@.memory_scoped_update_admissions(
 batch_id text PRIMARY KEY, login name NOT NULL, profile_digest text NOT NULL,
 session_id text NOT NULL, scope text NOT NULL, head_id text NOT NULL,
 receipt_sha256 text NOT NULL, expires_at timestamptz NOT NULL
);
REVOKE ALL ON TABLE @schema@.memory_scoped_update_admissions FROM PUBLIC;

CREATE FUNCTION @schema@.publish_scoped_update(
 profile text, batch_key text, wanted_session text, wanted_scope text, receipt_sha text,
 owner_token text, prior_wire text, card_wire text, proofs jsonb
)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE gate record; src record; old_card jsonb; new_card jsonb; quote jsonb;
 expected_hash text; material_hash text; result text; prior_entry jsonb;
BEGIN
 IF inet_server_addr() IS NOT NULL
    OR NOT EXISTS(SELECT FROM @schema@.memory_base_pg_contract WHERE singleton=1 AND stage='test')
 THEN RETURN 'deny_profile'; END IF;
 SELECT * INTO gate FROM @schema@.memory_scoped_update_admissions a
 WHERE a.batch_id=batch_key AND a.login=session_user AND a.profile_digest=profile
   AND (a.session_id,a.scope)=(wanted_session,wanted_scope) AND a.expires_at>clock_timestamp()
 FOR UPDATE;
 IF NOT FOUND THEN RETURN 'deny_profile'; END IF;
 IF gate.receipt_sha256 IS DISTINCT FROM receipt_sha THEN RETURN 'deny_receipt'; END IF;
 SELECT * INTO src FROM @schema@.scoped_update_source_receipt(batch_key,wanted_session,wanted_scope);
 IF NOT FOUND OR src.receipt_sha256 IS DISTINCT FROM receipt_sha THEN RETURN 'deny_receipt'; END IF;
 IF prior_wire IS NULL OR card_wire IS NULL OR proofs IS NULL
    OR greatest(octet_length(prior_wire),octet_length(card_wire),octet_length(proofs::text))>300000
 THEN RETURN 'deny_material'; END IF;
 old_card:=prior_wire::jsonb;
 new_card:=card_wire::jsonb;
 quote:=new_card->'bases'->0;
 IF old_card->>'id' IS DISTINCT FROM gate.head_id OR new_card->>'id' IS DISTINCT FROM gate.head_id
    OR quote->>'event_id' IS DISTINCT FROM src.event_id
 THEN RETURN 'deny_target'; END IF;
 expected_hash:=encode(sha256(convert_to(prior_wire,'UTF8')),'hex');
 material_hash:=encode(sha256(convert_to(jsonb_build_array(card_wire,proofs)::text,'UTF8')),'hex');
 SELECT r.binding INTO prior_entry FROM @schema@.memory_scoped_update_attempts r WHERE r.event_id=src.event_id;
 IF FOUND THEN
   IF prior_entry->>'reviewed_material_sha256'=material_hash
      AND prior_entry->>'head_sha256'=expected_hash AND prior_entry->>'lease'=owner_token
      AND EXISTS(SELECT FROM @schema@.memory_current_capture_updates u
             JOIN @schema@.memory_capture_jobs j USING(event_id)
             WHERE u.event_id=src.event_id AND u.batch_id=batch_key AND u.thought_id=gate.head_id
               AND u.prior_version=(old_card->>'version')::int
               AND u.version=(new_card->>'version')::int AND j.status='completed')
   THEN RETURN 'already_committed'; END IF;
   RETURN 'deny_completion_conflict';
 END IF;
 result:=@schema@.record_scoped_update_attempt(batch_key,wanted_session,wanted_scope,receipt_sha,
    gate.head_id,(old_card->>'version')::int,expected_hash,owner_token,
    (quote->'span'->>'start')::int,(quote->'span'->>'end')::int,quote->>'meaning',material_hash);
 IF result<>'recorded' THEN RETURN result; END IF;
 IF gate.expires_at<=clock_timestamp()
    OR NOT @schema@.publish_current_update(batch_key,owner_token,prior_wire,card_wire,proofs) THEN
   -- This block is a savepoint: never retain a tentative attempt without publication.
   RAISE SQLSTATE 'PZ075';
 END IF;
 RETURN 'committed';
EXCEPTION
 WHEN SQLSTATE 'PZ075' THEN RETURN 'deny_publication';
 WHEN invalid_text_representation OR numeric_value_out_of_range THEN RETURN 'deny_material';
END $$;
REVOKE ALL ON FUNCTION @schema@.publish_scoped_update(text,text,text,text,text,text,text,text,jsonb) FROM PUBLIC;

CREATE FUNCTION @schema@.dispatch_scoped_update(
 operation text, profile text, wanted_session text, wanted_scope text,
 batch_key text DEFAULT NULL, receipt_sha text DEFAULT NULL, owner_token text DEFAULT NULL,
 prior_wire text DEFAULT NULL, card_wire text DEFAULT NULL, proofs jsonb DEFAULT NULL
)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE gate record; source_row record; claimed record; reclaim boolean;
BEGIN
 IF inet_server_addr() IS NOT NULL
    OR NOT EXISTS(SELECT FROM @schema@.memory_base_pg_contract WHERE singleton=1 AND stage='test')
 THEN RETURN NULL; END IF;
 IF operation='next' THEN
   SELECT a.batch_id,a.head_id,a.receipt_sha256 INTO gate
   FROM @schema@.memory_scoped_update_admissions a
   JOIN @schema@.memory_capture_batches b USING(batch_id)
   JOIN @schema@.memory_capture_batch_members m USING(batch_id)
   JOIN @schema@.memory_capture_jobs j USING(event_id)
   JOIN @schema@.memory_private_capture_admissions src USING(batch_id)
   WHERE a.login=session_user AND a.profile_digest=profile
     AND (a.session_id,a.scope)=(wanted_session,wanted_scope)
     AND a.expires_at>clock_timestamp() AND m.ordinal=0
     AND ((b.state='pending' AND j.status='waiting_origin')
       OR (b.state='dispatching' AND j.status='running'
           AND j.lease_until::timestamptz<=clock_timestamp() AND j.extracted_ids='[]'))
   ORDER BY src.delivery_seq,a.batch_id LIMIT 1;
   IF NOT FOUND THEN RETURN NULL; END IF;
   RETURN to_jsonb(gate);
 END IF;

 SELECT * INTO gate FROM @schema@.memory_scoped_update_admissions a
 WHERE a.batch_id=batch_key AND a.profile_digest=profile AND a.login=session_user
  AND (a.session_id,a.scope)=(wanted_session,wanted_scope)
  AND a.expires_at>clock_timestamp() AND a.receipt_sha256=receipt_sha FOR UPDATE;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT * INTO source_row FROM @schema@.scoped_update_source_receipt(batch_key,wanted_session,wanted_scope);
 IF NOT FOUND OR source_row.receipt_sha256 IS DISTINCT FROM receipt_sha THEN RETURN NULL; END IF;

 IF operation='publish' THEN
   RETURN to_jsonb(@schema@.publish_scoped_update(profile,batch_key,wanted_session,wanted_scope,
                         receipt_sha,owner_token,prior_wire,card_wire,proofs));
 ELSIF operation='refresh' THEN
   SELECT * INTO claimed FROM @schema@.refresh_current_update(batch_key,gate.head_id,owner_token,prior_wire);
   IF NOT FOUND THEN RETURN NULL; END IF;
   RETURN to_jsonb(claimed);
 ELSIF operation<>'claim' OR operation IS NULL THEN
   RETURN NULL;
 END IF;

 -- Do not change a held row unless the existing scoped head fence passes.
 SELECT * INTO claimed FROM @schema@.freeze_current_update(batch_key,gate.head_id);
 IF NOT FOUND OR claimed.event->>'id' IS DISTINCT FROM source_row.event_id THEN RETURN NULL; END IF;
 SELECT EXISTS(SELECT FROM @schema@.memory_capture_batches
               WHERE batch_id=batch_key AND state='dispatching') INTO reclaim;
 IF reclaim THEN
   PERFORM 1 FROM @schema@.memory_capture_slots WHERE batch_id=batch_key FOR UPDATE SKIP LOCKED;
   IF NOT FOUND THEN RETURN NULL; END IF;
   PERFORM 1 FROM @schema@.memory_capture_batches
    WHERE batch_id=batch_key AND state='dispatching' FOR UPDATE SKIP LOCKED;
   IF NOT FOUND THEN RETURN NULL; END IF;
   UPDATE @schema@.memory_capture_jobs j SET status='waiting_origin',lease_token=NULL,lease_until=NULL
    WHERE j.event_id=source_row.event_id AND j.status='running' AND j.phase='extract'
      AND j.lease_token IS NOT NULL AND j.lease_until::timestamptz<=clock_timestamp() AND j.extracted_ids='[]';
   IF NOT FOUND THEN RETURN NULL; END IF;
   UPDATE @schema@.memory_capture_batches SET state='pending' WHERE batch_id=batch_key;
   UPDATE @schema@.memory_capture_slots SET batch_id=NULL WHERE batch_id=batch_key;
 END IF;
 UPDATE @schema@.memory_capture_jobs j SET status='waiting_model'
 WHERE j.event_id=source_row.event_id AND j.status='waiting_origin' AND j.phase='extract'
   AND (reclaim OR j.attempts=0) AND j.lease_token IS NULL AND j.lease_until IS NULL AND j.extracted_ids='[]';
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ076'; END IF;
 SELECT * INTO claimed FROM @schema@.claim_current_update(batch_key,gate.head_id);
 IF NOT FOUND OR claimed.event->>'id' IS DISTINCT FROM source_row.event_id
    OR gate.expires_at<=clock_timestamp()
 THEN RAISE SQLSTATE 'PZ076'; END IF;
 RETURN to_jsonb(claimed);
EXCEPTION WHEN SQLSTATE 'PZ076' THEN RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION @schema@.dispatch_scoped_update(text,text,text,text,text,text,text,text,text,jsonb) FROM PUBLIC;
