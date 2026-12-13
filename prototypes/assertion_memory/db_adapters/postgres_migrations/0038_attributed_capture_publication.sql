-- Admitted mixed content remains authenticated and exactly attributed at claim/renew/publish.
CREATE FUNCTION @schema@.private_attribution_window_allowed(batch_key text,lock_grants boolean)
RETURNS boolean LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
DECLARE row record;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM @schema@.memory_private_attributed_batches WHERE batch_id=batch_key)
 THEN RETURN true; END IF;
 FOR row IN SELECT a.selector,a.epoch,b.stream_id,e.actor,e.source,e.metadata::jsonb->>'role' AS role
   FROM @schema@.memory_capture_batches b JOIN @schema@.memory_private_capture_admissions a USING(batch_id)
   JOIN @schema@.memory_capture_batch_members m USING(batch_id)
   JOIN @schema@.memory_raw_events e ON e.id=m.event_id
   WHERE b.batch_id=batch_key ORDER BY m.ordinal
 LOOP
   IF lock_grants THEN
      PERFORM 1 FROM @schema@.memory_private_attribution_grants g
       WHERE g.stage='@stage@' AND g.principal_selector=row.selector AND g.stream_id=row.stream_id AND g.epoch=row.epoch
         AND g.role=row.role AND g.actor_id=row.actor AND g.source=row.source AND g.active FOR SHARE OF g;
   ELSE
      PERFORM 1 FROM @schema@.memory_private_attribution_grants g
       WHERE g.stage='@stage@' AND g.principal_selector=row.selector AND g.stream_id=row.stream_id AND g.epoch=row.epoch
         AND g.role=row.role AND g.actor_id=row.actor AND g.source=row.source AND g.active;
   END IF;
   IF NOT FOUND THEN RETURN false; END IF;
 END LOOP;
 RETURN true;
END $$;

CREATE FUNCTION @schema@.admit_private_routable_attributed_envelope(
 sel text,batch text,stream_key text,epoch_key text,first_seq int,member_hash text,request_hash text,members jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE accepted jsonb; touched int;
BEGIN
 accepted:=@schema@.admit_private_attributed_envelope(sel,batch,stream_key,epoch_key,first_seq,member_hash,request_hash,members);
 IF accepted IS NULL OR (accepted->>'replayed')::boolean THEN RETURN accepted; END IF;
 UPDATE @schema@.memory_capture_jobs j SET status='waiting_model'
   FROM @schema@.memory_capture_batch_members m
   WHERE m.batch_id=batch AND j.event_id=m.event_id AND j.status='waiting_origin' AND j.attempts=0;
 GET DIAGNOSTICS touched=ROW_COUNT;
 IF touched<>jsonb_array_length(members) THEN RAISE SQLSTATE 'PZ018'; END IF;
 RETURN accepted;
EXCEPTION WHEN SQLSTATE 'PZ018' THEN RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION @schema@.private_capture_group_window(batch_key text,seconds int)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF seconds IS NULL OR seconds NOT BETWEEN 1 AND 3600
    OR NOT @schema@.locked_private_capture_authority(batch_key)
    OR NOT @schema@.private_capture_ack_is_complete(batch_key)
    OR NOT @schema@.private_attribution_window_allowed(batch_key,true)
 THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_processing_control c JOIN @schema@.memory_queue_processing_policy p USING(singleton)
 WHERE c.singleton=1 AND c.paused=0 AND p.revision~'^[0-9a-f]{32}$'
   AND p.revision<>'00000000000000000000000000000000'
   AND @schema@.private_capture_batch_policy_allows(p.document::jsonb,batch_key)
 FOR SHARE OF c,p;
 RETURN FOUND;
END $$;

CREATE OR REPLACE FUNCTION @schema@.private_capture_window_candidates(n int)
RETURNS TABLE(batch_id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT b.batch_id FROM @schema@.memory_capture_batches b
  JOIN @schema@.memory_capture_batch_members first ON first.batch_id=b.batch_id AND first.ordinal=0
  JOIN @schema@.memory_capture_jobs j ON j.event_id=first.event_id
  JOIN @schema@.memory_source_order o ON o.event_id=first.event_id
  JOIN @schema@.memory_private_capture_admissions a ON a.batch_id=b.batch_id
  JOIN @schema@.memory_ingest_streams s ON s.stream_id=b.stream_id AND s.session_id=b.session_id AND s.epoch=a.epoch
  JOIN @schema@.memory_ingest_principal_grants g ON g.stream_id=s.stream_id AND g.epoch=s.epoch
    AND g.producer_id=s.producer_id AND g.session_id=s.session_id AND g.principal_selector=a.selector
  JOIN @schema@.memory_base_pg_contract binding ON binding.singleton=1
  JOIN @schema@.memory_database_clear_state c ON c.singleton=binding.singleton
  JOIN @schema@.memory_processing_control ctl ON ctl.singleton=binding.singleton
  JOIN @schema@.memory_queue_processing_policy policy ON policy.singleton=binding.singleton
 WHERE n BETWEEN 1 AND 4 AND b.state='pending' AND j.status='waiting_model' AND j.phase='extract'
   AND binding.stage='@stage@' AND g.stage=binding.stage AND g.active
   AND c.revision='00000000000000000000000000000000' AND a.generation=c.revision
   AND ctl.paused=0 AND policy.revision~'^[0-9a-f]{32}$' AND policy.revision<>c.revision
   AND @schema@.private_capture_batch_policy_allows(policy.document::jsonb,b.batch_id)
   AND @schema@.private_capture_ack_is_complete(b.batch_id)
   AND @schema@.private_attribution_window_allowed(b.batch_id,false)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
   AND NOT EXISTS(
      SELECT 1 FROM @schema@.memory_capture_batch_members member
      LEFT JOIN @schema@.memory_capture_jobs exact_job ON exact_job.event_id=member.event_id
      WHERE member.batch_id=b.batch_id
        AND (exact_job.status IS DISTINCT FROM 'waiting_model' OR exact_job.phase IS DISTINCT FROM 'extract'
             OR exact_job.attempts IS DISTINCT FROM 0 OR exact_job.lease_token IS NOT NULL OR exact_job.lease_until IS NOT NULL
             OR EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=member.event_id)))
 ORDER BY o.intake_ordinal,b.batch_id COLLATE "C" LIMIT least(greatest(coalesce(n,0),0),4)
$$;
CREATE OR REPLACE FUNCTION @schema@.apply_capture_group_member(batch text,member text,owner_token text,
 fingerprint_wire text,payload_wire text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE src record; doc jsonb; expected_origin jsonb; basis jsonb; span jsonb; expires text;
 identity text; material text; quote text; pos1 int; pos2 int; proof_key text; stamp text;
 now_at timestamptz; cause_key text; meta jsonb; attributed boolean;
BEGIN
 IF owner_token IS NULL OR owner_token!~'^[0-9a-f]{32}$'
    OR fingerprint_wire IS NULL OR payload_wire IS NULL OR octet_length(fingerprint_wire)>5000000
    OR octet_length(payload_wire)>65000 OR NOT @schema@.locked_private_capture_authority(batch)
 THEN RETURN false; END IF;
 SELECT j.lease_until INTO expires FROM @schema@.memory_capture_batch_members m
  JOIN @schema@.memory_capture_jobs j ON j.event_id=m.event_id
  WHERE m.batch_id=batch AND m.event_id=member
  AND j.status='running' AND j.phase='extract' AND j.extracted_ids='[]' AND j.lease_token=owner_token
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=m.event_id)
  FOR UPDATE OF j;
 IF NOT FOUND OR expires IS NULL OR expires::timestamptz<=clock_timestamp() THEN RETURN false; END IF;
 attributed:=EXISTS(SELECT 1 FROM @schema@.memory_private_attributed_batches WHERE batch_id=batch);
 SELECT e.* INTO src FROM @schema@.memory_raw_events e WHERE e.id=member
  AND e.metadata::jsonb->>'capture_batch_id'=batch AND e.metadata::jsonb->>'message_id'=e.turn_id
  AND (
    (NOT attributed AND e.source NOT LIKE 'codex://%' AND e.metadata::jsonb=jsonb_build_object(
       'role','user','message_id',e.turn_id,'capture_batch_id',batch))
    OR (attributed AND e.metadata::jsonb->>'role' IN ('user','tool')
        AND (e.metadata::jsonb->>'role'<>'tool' OR (e.actor LIKE 'tool:_%' AND e.source NOT LIKE 'codex://%')))
  ) FOR SHARE OF e;
 IF NOT FOUND THEN RETURN false; END IF;
 meta:=src.metadata::jsonb;
 doc:=payload_wire::jsonb;
 identity:=doc->>'id'; material:=doc->>'text'; basis:=doc->'bases'->0; span:=basis->'span';
 IF identity IS NULL OR identity!~'^thought-[0-9a-f]{32}$' OR material IS NULL OR btrim(material)=''
  OR char_length(material)>6000 OR jsonb_typeof(span) IS DISTINCT FROM 'object'
  OR span->>'start' IS NULL OR span->>'start'!~'^[0-9]{1,7}$'
  OR span->>'end' IS NULL OR span->>'end'!~'^[0-9]{1,7}$' THEN RETURN false; END IF;
 pos1:=(span->>'start')::int; pos2:=(span->>'end')::int;
 IF pos2<=pos1 OR pos2>char_length(src.prompt) THEN RETURN false; END IF;
 quote:=substring(src.prompt FROM pos1+1 FOR pos2-pos1);
 IF meta->>'role'='tool' AND material<>quote THEN RETURN false; END IF;
 proof_key:=encode(sha256(convert_to(fingerprint_wire,'UTF8')),'hex');
 expected_origin:=jsonb_build_object('kind','source_interpretation','event_id',member,'actor',src.actor,
       'source',src.source,'session_id',src.session_id,'recorded_at',src.recorded_at,
       'role',meta->>'role','timezone',meta->>'timezone','source_message_at',meta->>'source_message_at',
       'source_message_clock_basis',meta->'source_message_clock_basis');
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
 RETURN true;
EXCEPTION WHEN SQLSTATE 'PZ018' THEN RETURN false;
END $$;

REVOKE ALL ON FUNCTION @schema@.private_attribution_window_allowed(text,boolean),
 @schema@.admit_private_routable_attributed_envelope(text,text,text,text,int,text,text,jsonb) FROM PUBLIC;
