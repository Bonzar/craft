-- Disposable QA fixture only. No runtime role receives EXECUTE or table access.
BEGIN;
SET LOCAL ROLE pg72_setup_test;
CREATE TABLE pg72_data_test.qa_inner_update_receipts(
 event_id text PRIMARY KEY, binding jsonb NOT NULL
);
REVOKE ALL ON TABLE pg72_data_test.qa_inner_update_receipts FROM PUBLIC;

CREATE FUNCTION pg72_data_test.qa_update_source_receipt(batch_key text, wanted_session text, wanted_scope text)
RETURNS TABLE(event_id text, prompt text, receipt_sha256 text)
LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT e.id,e.prompt,encode(sha256(convert_to(jsonb_build_array(
        b.batch_id,e.id,e.session_id,e.scope,b.stream_id,a.epoch,a.generation,r.delivery_seq,
        m.payload,to_jsonb(e))::text,'UTF8')),'hex')
 FROM pg72_data_test.memory_capture_batches b
 JOIN pg72_data_test.memory_private_capture_admissions a USING(batch_id)
 JOIN pg72_data_test.memory_capture_batch_members member USING(batch_id)
 JOIN pg72_data_test.memory_raw_events e ON e.id=member.event_id
 JOIN pg72_data_test.memory_ingest_receipts r ON (r.event_id,r.stream_id,r.delivery_seq)=(e.id,b.stream_id,a.delivery_seq)
 JOIN pg72_data_test.memory_message_receipts m ON (m.event_id,m.session_id,m.message_id)=(e.id,e.session_id,e.turn_id)
 WHERE b.batch_id=batch_key AND member.ordinal=0
   AND (b.session_id,e.session_id,e.scope)=(wanted_session,wanted_session,wanted_scope)
$$;
REVOKE ALL ON FUNCTION pg72_data_test.qa_update_source_receipt(text,text,text) FROM PUBLIC;

CREATE FUNCTION pg72_data_test.qa_record_inner_update(
 batch_key text, wanted_session text, wanted_scope text, expected_receipt text,
 wanted_head text, expected_version int, expected_head_hash text, owner_token text,
 quote_start int, quote_end int, exact_quote text, reviewed_material_hash text
)
RETURNS text LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
DECLARE src record; frozen record; head_doc jsonb; binding jsonb; previous jsonb;
BEGIN
 IF current_database()<>'assertion_pg73_sol_fixture' OR inet_server_addr() IS NOT NULL
    OR current_user<>'pg72_setup_test'
    OR NOT EXISTS(SELECT FROM pg72_data_test.memory_base_pg_contract WHERE singleton=1 AND stage='test')
 THEN RETURN 'deny_fixture_boundary'; END IF;
 IF NOT pg72_data_test.private_capture_group_window(batch_key,120) THEN RETURN 'deny_authority'; END IF;
 SELECT * INTO src FROM pg72_data_test.qa_update_source_receipt(batch_key,wanted_session,wanted_scope);
 IF NOT FOUND OR src.receipt_sha256 IS DISTINCT FROM expected_receipt THEN RETURN 'deny_receipt'; END IF;
 SELECT * INTO frozen FROM pg72_data_test.freeze_current_update(batch_key,wanted_head);
 IF NOT FOUND OR frozen.event->>'id' IS DISTINCT FROM src.event_id THEN RETURN 'deny_target'; END IF;

 -- Match the publication lock order. No model or signing operation under a lock.
 PERFORM 1 FROM pg72_data_test.memory_capture_slots WHERE batch_id=batch_key FOR UPDATE;
 IF NOT FOUND THEN RETURN 'reacquire_lease'; END IF;
 PERFORM 1 FROM pg72_data_test.memory_capture_batches b
  WHERE b.batch_id=batch_key AND b.state='dispatching' FOR UPDATE;
 IF NOT FOUND THEN RETURN 'reacquire_lease'; END IF;
 PERFORM 1 FROM pg72_data_test.memory_graph_write_identities h WHERE h.thought_id=wanted_head FOR UPDATE;
 IF NOT FOUND THEN RETURN 'deny_target'; END IF;
 SELECT * INTO src FROM pg72_data_test.qa_update_source_receipt(batch_key,wanted_session,wanted_scope);
 IF NOT FOUND OR src.receipt_sha256 IS DISTINCT FROM expected_receipt THEN RETURN 'deny_receipt'; END IF;
 PERFORM 1 FROM pg72_data_test.memory_capture_jobs j
 WHERE j.event_id=src.event_id AND j.status='running' AND j.phase='extract'
   AND j.lease_token=owner_token AND j.lease_until::timestamptz>clock_timestamp() AND j.extracted_ids='[]'
 FOR UPDATE;
 IF NOT FOUND THEN RETURN 'reacquire_lease'; END IF;
 SELECT * INTO frozen FROM pg72_data_test.freeze_current_update(batch_key,wanted_head);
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
 INSERT INTO pg72_data_test.qa_inner_update_receipts VALUES(src.event_id,binding) ON CONFLICT DO NOTHING;
 IF FOUND THEN RETURN 'recorded'; END IF;
 SELECT r.binding INTO previous FROM pg72_data_test.qa_inner_update_receipts r WHERE r.event_id=src.event_id;
 RETURN CASE WHEN previous=binding THEN 'already_recorded' ELSE 'deny_conflict' END;
END $$;
REVOKE ALL ON FUNCTION pg72_data_test.qa_record_inner_update(text,text,text,text,text,int,text,text,int,int,text,text) FROM PUBLIC;
COMMIT;
