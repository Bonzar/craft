-- One source CREATE and its ordinary-query reuse under existing sealed roles.
CREATE TABLE @schema@.memory_private_capture_thoughts(
 event_id text PRIMARY KEY REFERENCES @schema@.memory_raw_events(id),
 thought_id text NOT NULL UNIQUE,version int NOT NULL,
 FOREIGN KEY(thought_id,version) REFERENCES @schema@.memory_thought_versions(thought_id,version)
);
CREATE TABLE @schema@.memory_thought_reuse_checks(
 thought_id text NOT NULL,version int NOT NULL,question text NOT NULL,frontier text NOT NULL,proofs text NOT NULL,
 PRIMARY KEY(thought_id,version,question),
 FOREIGN KEY(thought_id,version) REFERENCES @schema@.memory_thought_versions(thought_id,version)
);

CREATE FUNCTION @schema@.publish_private_capture_thought(batch text,member text,owner_token text,
 fingerprint_wire text,payload_wire text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE src record; doc jsonb; expected_origin jsonb; basis jsonb; span jsonb; expires text;
 identity text; material text; quote text; pos1 int; pos2 int; proof_key text; stamp text;
 now_at timestamptz; cause_key text;
BEGIN
 IF owner_token IS NULL OR owner_token!~'^[0-9a-f]{32}$'
    OR fingerprint_wire IS NULL OR payload_wire IS NULL OR octet_length(fingerprint_wire)>5000000
    OR octet_length(payload_wire)>65000 OR NOT @schema@.locked_private_capture_authority(batch)
 THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_processing_control c JOIN @schema@.memory_queue_processing_policy p USING(singleton)
  WHERE c.singleton=1 AND c.paused=0 AND p.revision~'^[0-9a-f]{32}$'
  AND p.revision<>'00000000000000000000000000000000'
  AND p.document::jsonb='{"mode":"all","included_session_ids":[],"excluded_session_ids":[],"added_from":null,"added_through":null}'::jsonb
  FOR SHARE OF c,p;
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_capture_batches b WHERE b.batch_id=batch AND b.state='dispatching' FOR UPDATE;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT j.lease_until INTO expires FROM @schema@.memory_capture_batch_members m
  JOIN @schema@.memory_capture_jobs j ON j.event_id=m.event_id
  WHERE m.batch_id=batch AND m.ordinal=0 AND m.event_id=member
  AND j.status='running' AND j.phase='extract' AND j.extracted_ids='[]' AND j.lease_token=owner_token
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_capture_batch_members k WHERE k.batch_id=batch AND k.ordinal<>0)
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=m.event_id)
  FOR UPDATE OF j;
 IF NOT FOUND OR expires IS NULL OR expires::timestamptz<=clock_timestamp() THEN RETURN false; END IF;
 SELECT e.* INTO src FROM @schema@.memory_raw_events e WHERE e.id=member
  AND e.source NOT LIKE 'codex://%' AND e.metadata::jsonb=jsonb_build_object(
     'role','user','message_id',e.turn_id,'capture_batch_id',batch) FOR SHARE OF e;
 IF NOT FOUND THEN RETURN false; END IF;
 doc:=payload_wire::jsonb;
 identity:=doc->>'id'; material:=doc->>'text'; basis:=doc->'bases'->0; span:=basis->'span';
 IF identity IS NULL OR identity!~'^thought-[0-9a-f]{32}$' OR material IS NULL OR btrim(material)=''
  OR char_length(material)>6000 OR jsonb_typeof(span) IS DISTINCT FROM 'object'
  OR span->>'start' IS NULL OR span->>'start'!~'^[0-9]{1,7}$'
  OR span->>'end' IS NULL OR span->>'end'!~'^[0-9]{1,7}$' THEN RETURN false; END IF;
 pos1:=(span->>'start')::int; pos2:=(span->>'end')::int;
 IF pos2<=pos1 OR pos2>char_length(src.prompt) THEN RETURN false; END IF;
 quote:=substring(src.prompt FROM pos1+1 FOR pos2-pos1);
 proof_key:=encode(sha256(convert_to(fingerprint_wire,'UTF8')),'hex');
 expected_origin:=jsonb_build_object('kind','source_interpretation','event_id',member,'actor',src.actor,
       'source',src.source,'session_id',src.session_id,'recorded_at',src.recorded_at,'role','user','timezone',NULL,       'source_message_at',NULL,'source_message_clock_basis',NULL);
 IF fingerprint_wire::jsonb IS DISTINCT FROM jsonb_build_object('source',to_jsonb(src),'span',span,'text',quote)
  OR doc IS DISTINCT FROM jsonb_build_object('id',identity,'version',1,'text',material,'question',NULL,
       'origin',expected_origin,'bases',jsonb_build_array(jsonb_build_object('event_id',member,
       'span',jsonb_build_object('start',pos1,'end',pos2),'meaning',quote,'content_hash',proof_key)),
       'metadata',jsonb_build_object('protocol','unified-thought-v1','verification','accepted'),'created_at',doc->>'created_at')
  OR doc->>'created_at' IS NULL
  OR (doc->>'created_at')::timestamptz NOT BETWEEN clock_timestamp()-interval '15 minutes' AND clock_timestamp()+interval '30 seconds'
 THEN RETURN false; END IF;
 INSERT INTO @schema@.memory_graph_write_identities VALUES(identity) ON CONFLICT DO NOTHING;
 PERFORM 1 FROM @schema@.memory_graph_write_identities WHERE thought_id=identity FOR UPDATE;
 IF expires::timestamptz<=clock_timestamp() OR EXISTS(
     SELECT 1 FROM @schema@.memory_thought_versions WHERE thought_id=identity)
 THEN RAISE SQLSTATE 'PZ018'; END IF;
 INSERT INTO @schema@.memory_thought_versions VALUES(identity,1,payload_wire,encode(sha256(convert_to(payload_wire,'UTF8')),'hex'));
 INSERT INTO @schema@.memory_thoughts VALUES(identity,1);
 INSERT INTO @schema@.memory_thought_fts VALUES(identity,material,'[]');
 INSERT INTO @schema@.memory_private_capture_thoughts VALUES(member,identity,1);
 now_at:=clock_timestamp();
 stamp:=to_char(now_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
 cause_key:=jsonb_build_array('published',identity,1)::text;
 INSERT INTO @schema@.memory_thought_work(thought_id,desired_version,status,available_at,action,desired_generation)
  VALUES(identity,1,'pending',now_at,'consolidate',1);
 INSERT INTO @schema@.memory_thought_work_causes VALUES(identity,cause_key,1,now_at);
 INSERT INTO @schema@.memory_thought_cause_sessions VALUES(identity,cause_key,src.session_id);
 UPDATE @schema@.memory_capture_jobs SET status='completed',phase='done',error=NULL,
  lease_token=NULL,lease_until=NULL,updated_at=stamp,available_at=stamp,extracted_ids=jsonb_build_array(identity)::text
  WHERE event_id=member AND lease_token=owner_token;
 IF NOT FOUND THEN RAISE EXCEPTION 'exact source receipt no longer owned'; END IF;
 UPDATE @schema@.memory_capture_batches SET state='completed' WHERE batch_id=batch AND state='dispatching';
 IF NOT FOUND THEN RAISE EXCEPTION 'exact batch receipt no longer owned'; END IF;
 RETURN true;
EXCEPTION WHEN SQLSTATE 'PZ018' THEN RETURN false;
END $$;

CREATE FUNCTION @schema@.freeze_captured_query(job text,owner_token text)
RETURNS TABLE(event jsonb,ordinal bigint,thought text,proofs jsonb) LANGUAGE sql SECURITY DEFINER STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT to_jsonb(e),o.intake_ordinal,v.payload,
  coalesce((SELECT jsonb_agg(to_jsonb(checks))
   FROM @schema@.memory_thought_reuse_checks checks WHERE checks.thought_id=v.thought_id AND checks.version=v.version),'[]'::jsonb)
 FROM @schema@.memory_interactive_queries j
  JOIN @schema@.memory_query_effect_claims c ON c.job_id=j.id
  JOIN @schema@.memory_scoped_query_admission a ON a.job_id=j.id
  JOIN @schema@.memory_scoped_query_grants p ON p.selector=a.selector
  JOIN @schema@.memory_base_pg_contract b ON b.singleton=1
  JOIN @schema@.memory_database_clear_state g ON g.singleton=b.singleton
  JOIN @schema@.memory_raw_events e ON e.session_id=a.admitted_session AND e.scope=a.admitted_scope
  JOIN @schema@.memory_capture_jobs s ON s.event_id=e.id
  JOIN @schema@.memory_source_order o ON o.event_id=e.id
  JOIN @schema@.memory_private_capture_thoughts proven ON proven.event_id=e.id
  JOIN @schema@.memory_thoughts h ON h.id=proven.thought_id AND h.current_version=proven.version
  JOIN @schema@.memory_thought_versions v ON v.thought_id=h.id AND v.version=h.current_version
 WHERE j.id=job AND j.state='running' AND j.claim_token=owner_token AND c.token=owner_token
  AND b.stage='@stage@' AND p.stage=b.stage AND p.active AND p.session_id=a.admitted_session AND p.scope=a.admitted_scope
  AND a.generation=g.revision AND c.generation=g.revision AND c.expires_at>statement_timestamp()
  AND g.revision='00000000000000000000000000000000'
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
  AND s.status='completed' AND s.phase='done'
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=e.id)
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_raw_events extra
    WHERE extra.session_id=a.admitted_session AND extra.scope=a.admitted_scope AND extra.id<>e.id)
 ORDER BY o.intake_ordinal LIMIT 2
$$;

CREATE FUNCTION @schema@.reuse_captured_answer(job text,owner_token text,thought_key text,expected_payload text,resolved text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE frozen record; job_row record; doc jsonb; result_body jsonb; asked text;
 receipt jsonb; old_proofs jsonb; old_frontier text; authority_gen CONSTANT text:='00000000000000000000000000000000';
BEGIN
 IF owner_token IS NULL OR owner_token!~'^[0-9a-f]{32}$' OR expected_payload IS NULL
  OR octet_length(expected_payload)>65000 OR resolved IS NULL OR char_length(resolved)>8000 OR btrim(resolved)=''
 THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
  JOIN @schema@.memory_database_clear_state g USING(singleton)
  WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision=authority_gen FOR SHARE OF b,g;
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_scoped_query_admission a JOIN @schema@.memory_scoped_query_grants p ON p.selector=a.selector
    WHERE a.job_id=job AND a.generation=authority_gen AND p.active AND p.stage='@stage@'
    AND p.session_id=a.admitted_session AND p.scope=a.admitted_scope FOR SHARE OF p;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT j.arguments,c.expires_at INTO job_row FROM @schema@.memory_interactive_queries j
  JOIN @schema@.memory_query_effect_claims c ON c.job_id=j.id
  WHERE j.id=job AND j.state='running' AND j.claim_token=owner_token AND c.token=owner_token AND c.generation=authority_gen
  FOR UPDATE OF j,c;
 IF NOT FOUND OR job_row.expires_at<=clock_timestamp() THEN RETURN false; END IF;
 -- Frozen source, source completion, immutable head and ownership must all still agree.
 PERFORM 1 FROM @schema@.memory_graph_write_identities WHERE thought_id=thought_key FOR UPDATE;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT * INTO frozen FROM @schema@.freeze_captured_query(job,owner_token);
 IF NOT FOUND OR frozen.thought<>expected_payload OR job_row.expires_at<=clock_timestamp() THEN RETURN false; END IF;
 doc:=frozen.thought::jsonb;
 IF doc->>'id' IS DISTINCT FROM thought_key THEN RETURN false; END IF;
 asked:=job_row.arguments::jsonb->>'query';
 SELECT proofs::jsonb,frontier INTO old_proofs,old_frontier FROM @schema@.memory_thought_reuse_checks
  WHERE thought_id=thought_key AND version=1 AND question=resolved FOR UPDATE;
 old_proofs:=coalesce(old_proofs,'[]'::jsonb);
 old_frontier:=coalesce(old_frontier,'');
 IF NOT EXISTS(SELECT 1 FROM jsonb_array_elements(old_proofs) p WHERE p->>'kind'='answer_receipt'
      AND p->>'asked'=asked AND p->'scopes'=jsonb_build_array(frozen.event->>'scope')) THEN
   receipt:=jsonb_build_object('kind','answer_receipt','asked',asked,
     'scopes',jsonb_build_array(frozen.event->>'scope'),'answered_at',
     to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00');
   INSERT INTO @schema@.memory_thought_reuse_checks AS proofs
     VALUES(thought_key,1,resolved,old_frontier,(old_proofs||jsonb_build_array(receipt))::text)
     ON CONFLICT(thought_id,version,question) DO UPDATE SET proofs=excluded.proofs;
 END IF;
 result_body:=jsonb_build_object('answer',doc->>'text','answer_accepted',true,'answer_payload_complete',true,
     'answer_continuations','[]'::jsonb,'version_id',1,'view_id',thought_key,'query_snapshot',
     jsonb_build_object('scope',frozen.event->>'scope','valid_as_of',NULL,'recorded_as_of',NULL),'thought',
     jsonb_build_object('id',thought_key,'version',1,'created_at',doc->'created_at','origin',doc->'origin',
     'basis_count',1,'publication',NULL,'bases',doc->'bases','questions',jsonb_build_array(resolved)));
 UPDATE @schema@.memory_interactive_queries SET state='completed',result=result_body::text,claim_token=NULL
    WHERE id=job AND claim_token=owner_token AND state='running';
 IF NOT FOUND THEN RAISE EXCEPTION 'exact captured-query receipt no longer owned'; END IF;
 UPDATE @schema@.memory_interactive_query_slots SET job_id=NULL WHERE job_id=job;
 DELETE FROM @schema@.memory_query_effect_claims WHERE job_id=job AND token=owner_token;
 RETURN true;
END $$;
