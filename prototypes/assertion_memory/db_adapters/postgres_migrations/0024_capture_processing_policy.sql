-- Exact stock policy source predicate for the private capture worker.
-- Session is the admitted batch session and time is immutable job creation, not event date.
CREATE FUNCTION @schema@.valid_private_capture_policy(doc jsonb)
RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT CASE WHEN jsonb_typeof(doc)='object'
 AND doc ?& ARRAY['mode','included_session_ids','excluded_session_ids','added_from','added_through']
 AND (doc - ARRAY['mode','included_session_ids','excluded_session_ids','added_from','added_through'])='{}'::jsonb
 AND jsonb_typeof(doc->'included_session_ids')='array' AND jsonb_typeof(doc->'excluded_session_ids')='array'
 THEN coalesce(doc->>'mode' IN ('include','all')
   AND (doc->>'mode'<>'all' OR doc->'included_session_ids'='[]'::jsonb)
   AND jsonb_array_length(doc->'included_session_ids')<=50
   AND jsonb_array_length(doc->'excluded_session_ids')<=50
   AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements((doc->'included_session_ids')||(doc->'excluded_session_ids')) AS x(v)
       WHERE jsonb_typeof(v)<>'string' OR (v#>>'{}') !~ '^[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,255}$')
   AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements((doc->'included_session_ids')||(doc->'excluded_session_ids')) AS x(v)
       GROUP BY v HAVING count(*)>1)
   AND (doc->>'added_from' IS NULL OR doc->>'added_from' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[.][0-9]{6}[+]00:00$')
   AND (doc->>'added_through' IS NULL OR doc->>'added_through' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[.][0-9]{6}[+]00:00$')
   AND (doc->>'added_from' IS NULL OR doc->>'added_through' IS NULL
        OR (doc->>'added_from' COLLATE "C") <= (doc->>'added_through' COLLATE "C")),false)
 ELSE false END
$$;
REVOKE ALL ON FUNCTION @schema@.valid_private_capture_policy(jsonb) FROM PUBLIC;
CREATE FUNCTION @schema@.private_capture_policy_allows(doc jsonb,sid text,added text)
RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT coalesce(
   @schema@.valid_private_capture_policy(doc)
   AND (doc->>'mode'='all' OR doc->'included_session_ids' ? sid)
   AND (sid IS NULL OR NOT (doc->'excluded_session_ids' ? sid))
   AND (doc->>'added_from' IS NULL OR (added COLLATE "C") >= (doc->>'added_from' COLLATE "C"))
   AND (doc->>'added_through' IS NULL OR (added COLLATE "C") <= (doc->>'added_through' COLLATE "C"))
 ,false)
$$;
CREATE FUNCTION @schema@.private_capture_batch_policy_allows(doc jsonb,target_batch text)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT coalesce((SELECT @schema@.private_capture_policy_allows(doc,b.session_id,j.created_at)
   FROM @schema@.memory_capture_batches b
   JOIN @schema@.memory_capture_batch_members m ON m.batch_id=b.batch_id AND m.ordinal=0
   JOIN @schema@.memory_capture_jobs j ON j.event_id=m.event_id
   WHERE b.batch_id=target_batch),false)
$$;
REVOKE ALL ON FUNCTION @schema@.private_capture_policy_allows(jsonb,text,text) FROM PUBLIC;
REVOKE ALL ON FUNCTION @schema@.private_capture_batch_policy_allows(jsonb,text) FROM PUBLIC;


CREATE OR REPLACE FUNCTION @schema@.claim_private_capture(batch text,seconds int)
RETURNS TABLE(event jsonb,token text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE member text; lease text; body jsonb;
BEGIN
  IF seconds IS NULL OR seconds NOT BETWEEN 1 AND 3600 OR NOT @schema@.locked_private_capture_authority(batch)
  THEN RETURN; END IF;
  PERFORM 1 FROM @schema@.memory_processing_control c JOIN @schema@.memory_queue_processing_policy p USING(singleton)
  WHERE c.singleton=1 AND c.paused=0 AND p.revision~'^[0-9a-f]{32}$'
    AND p.revision<>'00000000000000000000000000000000'
    AND @schema@.private_capture_batch_policy_allows(p.document::jsonb,batch)
    FOR SHARE OF c,p;
  IF NOT FOUND THEN RETURN; END IF;
  PERFORM 1 FROM @schema@.memory_capture_batches b WHERE b.batch_id=batch AND b.state='pending' FOR UPDATE SKIP LOCKED;
  IF NOT FOUND THEN RETURN; END IF;
  SELECT m.event_id,to_jsonb(e) INTO member,body FROM @schema@.memory_capture_batch_members m
    JOIN @schema@.memory_capture_jobs j ON j.event_id=m.event_id
    JOIN @schema@.memory_raw_events e ON e.id=m.event_id
    WHERE m.batch_id=batch AND m.ordinal=0 AND j.phase='extract' AND j.status='waiting_model'
      AND NOT EXISTS(SELECT 1 FROM @schema@.memory_capture_batch_members k WHERE k.batch_id=batch AND k.ordinal<>0)
      AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=e.id)
      FOR UPDATE OF j SKIP LOCKED;
  IF NOT FOUND THEN RETURN; END IF;
  lease:=replace(gen_random_uuid()::text,'-','');
  UPDATE @schema@.memory_capture_batches SET state='dispatching' WHERE batch_id=batch;
  UPDATE @schema@.memory_capture_jobs SET status='running',lease_token=lease,attempts=attempts+1,
    lease_until=to_char((clock_timestamp()+seconds*interval '1 second') AT TIME ZONE 'UTC',
                    'YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00' WHERE event_id=member;
  RETURN QUERY SELECT body,lease;
END $$;

CREATE OR REPLACE FUNCTION @schema@.finish_empty_private_capture(batch text,member text,owner_token text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE expires text; stamp text;
BEGIN
  IF owner_token IS NULL OR owner_token!~'^[0-9a-f]{32}$'
     OR NOT @schema@.locked_private_capture_authority(batch) THEN RETURN false; END IF;
  PERFORM 1 FROM @schema@.memory_processing_control c JOIN @schema@.memory_queue_processing_policy p USING(singleton)
  WHERE c.singleton=1 AND c.paused=0 AND p.revision~'^[0-9a-f]{32}$'
    AND p.revision<>'00000000000000000000000000000000'
    AND @schema@.private_capture_batch_policy_allows(p.document::jsonb,batch)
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
  stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
  UPDATE @schema@.memory_capture_jobs SET status='completed',phase='done',error=NULL,lease_token=NULL,
    lease_until=NULL,updated_at=stamp,available_at=stamp WHERE event_id=member;
  UPDATE @schema@.memory_capture_batches SET state='completed' WHERE batch_id=batch;
  RETURN true;
END $$;

CREATE OR REPLACE FUNCTION @schema@.publish_private_capture_thought(batch text,member text,owner_token text,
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
  AND @schema@.private_capture_batch_policy_allows(p.document::jsonb,batch)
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

CREATE OR REPLACE FUNCTION @schema@.next_private_capture()
RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT b.batch_id FROM @schema@.memory_capture_batches b
  JOIN @schema@.memory_capture_batch_members m ON m.batch_id=b.batch_id AND m.ordinal=0
  JOIN @schema@.memory_capture_jobs j ON j.event_id=m.event_id
  JOIN @schema@.memory_source_order o ON o.event_id=m.event_id
  JOIN @schema@.memory_private_capture_admissions a ON a.batch_id=b.batch_id
  JOIN @schema@.memory_ingest_streams s ON s.stream_id=b.stream_id AND s.session_id=b.session_id AND s.epoch=a.epoch
  JOIN @schema@.memory_ingest_principal_grants g ON g.stream_id=s.stream_id AND g.epoch=s.epoch
    AND g.producer_id=s.producer_id AND g.session_id=s.session_id AND g.principal_selector=a.selector
  JOIN @schema@.memory_base_pg_contract binding ON binding.singleton=1
  JOIN @schema@.memory_database_clear_state c ON c.singleton=binding.singleton
  JOIN @schema@.memory_processing_control ctl ON ctl.singleton=binding.singleton
  JOIN @schema@.memory_queue_processing_policy policy ON policy.singleton=binding.singleton
 WHERE b.state='pending' AND j.status='waiting_model' AND j.phase='extract'
   AND binding.stage='@stage@' AND g.stage=binding.stage AND g.active
   AND c.revision='00000000000000000000000000000000' AND a.generation=c.revision
   AND ctl.paused=0 AND policy.revision~'^[0-9a-f]{32}$' AND policy.revision<>c.revision
   AND @schema@.private_capture_policy_allows(policy.document::jsonb,b.session_id,j.created_at)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=m.event_id)
 ORDER BY o.intake_ordinal,b.batch_id COLLATE "C" LIMIT 1
$$;

CREATE OR REPLACE FUNCTION @schema@.verify_private_visual_workflow(expected text[])
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT EXISTS(
   SELECT 1 FROM @schema@.memory_base_pg_contract b
    JOIN @schema@.memory_database_clear_state g USING(singleton)
    JOIN @schema@.memory_processing_control c USING(singleton)
    JOIN @schema@.memory_queue_processing_policy p USING(singleton)
   WHERE b.singleton=1 AND b.stage='@stage@' AND b.schema_version=1
      AND b.adapter_version='base-pg-core-contract-v1' AND g.revision='00000000000000000000000000000000'
      AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
      AND p.revision~'^[0-9a-f]{32}$' AND p.revision<>g.revision
      AND @schema@.valid_private_capture_policy(p.document::jsonb)
      AND (SELECT array_agg(digest ORDER BY version) FROM @schema@.memory_base_pg_migrations)=expected)
$$;
