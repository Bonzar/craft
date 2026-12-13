-- All three stock defaults stay at 50. Stored counts use exact JSON positive integers.
ALTER TABLE @schema@.memory_queue_parallelism
  DROP CONSTRAINT memory_queue_parallelism_questions_check,
  DROP CONSTRAINT memory_queue_parallelism_links_check,
  ALTER COLUMN questions TYPE bigint, ALTER COLUMN utterances TYPE bigint, ALTER COLUMN links TYPE bigint,
  ADD CHECK(questions BETWEEN 1 AND 9007199254740991),
  ADD CHECK(utterances BETWEEN 1 AND 9007199254740991),
  ADD CHECK(links BETWEEN 1 AND 9007199254740991);
ALTER TABLE @schema@.memory_interactive_query_slots DROP CONSTRAINT memory_interactive_query_slots_slot_check1, ALTER COLUMN slot TYPE bigint;
ALTER TABLE @schema@.memory_capture_slots ALTER COLUMN slot TYPE bigint;
ALTER TABLE @schema@.memory_link_slots DROP CONSTRAINT memory_link_slots_slot_check, ALTER COLUMN slot TYPE bigint, ADD CHECK(slot>0);

-- Preserve exact current guarded APIs, use widened counterparts for role admission.
DROP FUNCTION @schema@.set_private_owner_parallelism(int,int,int,text,text);
DROP FUNCTION @schema@.private_set_question_capacity(int,text,text);
DROP FUNCTION @schema@.private_set_utterance_capacity(int,text,text);
DROP FUNCTION @schema@.private_set_link_capacity(int,text,text);
DROP FUNCTION @schema@.read_private_owner_parallelism();
DROP FUNCTION @schema@.read_current_source_scheduler();
CREATE FUNCTION @schema@.read_private_owner_parallelism()
RETURNS TABLE(questions bigint,utterances bigint,links bigint,revision text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT l.questions,l.utterances,l.links,l.revision
 FROM @schema@.memory_queue_parallelism l
 JOIN @schema@.memory_base_pg_contract b USING(singleton)
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE l.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
$$;
CREATE OR REPLACE FUNCTION @schema@.set_private_owner_parallelism(q bigint,u bigint,k bigint,expected text,next_revision text)
RETURNS TABLE(questions bigint,utterances bigint,links bigint,revision text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE old record;
BEGIN
 IF q IS NULL OR u IS NULL OR k IS NULL OR q NOT BETWEEN 1 AND 9007199254740991 OR u NOT BETWEEN 1 AND 9007199254740991 OR k NOT BETWEEN 1 AND 9007199254740991
 OR expected IS NULL OR expected!~'^[0-9a-f]{32}$' OR next_revision IS NULL
 OR next_revision!~'^[0-9a-f]{32}$' OR next_revision IN(expected,'00000000000000000000000000000000') THEN RETURN; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover) FOR SHARE OF b,g;
 IF NOT FOUND THEN RETURN; END IF;
 SELECT l.questions,l.utterances,l.links,l.revision INTO old FROM @schema@.memory_queue_parallelism l
 WHERE l.singleton=1 FOR UPDATE;
 IF NOT FOUND OR old.revision<>expected OR NOT EXISTS(SELECT 1 FROM @schema@.read_private_owner_parallelism())
 THEN RETURN; END IF;
 IF (old.questions,old.utterances,old.links)=(q,u,k)
 THEN RETURN QUERY SELECT old.questions,old.utterances,old.links,old.revision; RETURN; END IF;
 UPDATE @schema@.memory_queue_parallelism l SET questions=q,utterances=u,links=k,revision=next_revision WHERE l.singleton=1;
 RETURN QUERY SELECT q,u,k,next_revision;
END $$;

CREATE FUNCTION @schema@.read_current_source_scheduler()
RETURNS TABLE(paused bool,source_slots bigint,held_slots bigint) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT c.paused=1,p.utterances,(SELECT count(*) FROM @schema@.memory_capture_slots WHERE batch_id IS NOT NULL)
 FROM @schema@.memory_base_pg_contract b JOIN @schema@.memory_queue_parallelism p USING(singleton)
 JOIN @schema@.memory_processing_control c USING(singleton) JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE b.stage='test' AND g.revision='00000000000000000000000000000000'
 AND NOT EXISTS (SELECT 1 FROM @schema@.memory_database_clear_cutover)
 AND NOT EXISTS (SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
$$;

CREATE OR REPLACE FUNCTION @schema@.verify_private_slot_diagnostic_stage(expected text[])
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT EXISTS(
   SELECT 1 FROM @schema@.memory_base_pg_contract b JOIN @schema@.memory_database_clear_state g USING(singleton)
   JOIN @schema@.memory_queue_parallelism p USING(singleton)
   WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND (SELECT array_agg(digest ORDER BY version) FROM @schema@.memory_base_pg_migrations)=expected
 )
$$;

REVOKE ALL ON FUNCTION @schema@.read_private_owner_parallelism(),
 @schema@.set_private_owner_parallelism(bigint,bigint,bigint,text,text),
 @schema@.read_current_source_scheduler() FROM PUBLIC;
CREATE OR REPLACE FUNCTION @schema@.private_capture_candidates(n int)
RETURNS TABLE(batch_id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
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
 WHERE n>0 AND b.state='pending' AND j.status='waiting_model' AND j.phase='extract'
   AND binding.stage='@stage@' AND g.stage=binding.stage AND g.active
   AND c.revision='00000000000000000000000000000000' AND a.generation=c.revision
   AND ctl.paused=0 AND policy.revision~'^[0-9a-f]{32}$' AND policy.revision<>c.revision
   AND @schema@.private_capture_policy_allows(policy.document::jsonb,b.session_id,j.created_at)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=m.event_id)
 ORDER BY o.intake_ordinal,b.batch_id COLLATE "C" LIMIT least(greatest(coalesce(n,0),0),(SELECT utterances FROM @schema@.memory_queue_parallelism WHERE singleton=1))
$$;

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
 WHERE n>0 AND b.state='pending' AND j.status='waiting_model' AND j.phase='extract'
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
 ORDER BY o.intake_ordinal,b.batch_id COLLATE "C" LIMIT least(greatest(coalesce(n,0),0),(SELECT utterances FROM @schema@.memory_queue_parallelism WHERE singleton=1))
$$;

CREATE FUNCTION @schema@.private_question_candidates_wide(n bigint)
RETURNS TABLE(id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT j.id FROM @schema@.memory_interactive_queries j
 JOIN @schema@.memory_scoped_query_admission a ON a.job_id=j.id
 JOIN @schema@.memory_scoped_query_grants p ON p.selector=a.selector
 JOIN @schema@.memory_base_pg_contract b ON b.singleton=1
 JOIN @schema@.memory_database_clear_state g ON g.singleton=b.singleton
 JOIN @schema@.memory_processing_control ctl ON ctl.singleton=b.singleton
 WHERE n>0 AND j.state='queued' AND j.claim_token IS NULL
  AND j.retry_after<=extract(epoch FROM statement_timestamp())
  AND b.stage='@stage@' AND p.stage=b.stage AND p.active AND p.session_id=a.admitted_session AND p.scope=a.admitted_scope
  AND a.generation=g.revision AND g.revision='00000000000000000000000000000000' AND ctl.paused=0
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
  AND EXISTS(SELECT 1 FROM @schema@.map_mixed_query_scope(a.admitted_session,a.admitted_scope))
 ORDER BY j.created,j.id COLLATE "C" LIMIT least(greatest(coalesce(n,0),0),(SELECT questions FROM @schema@.memory_queue_parallelism WHERE singleton=1))
$$;

REVOKE ALL ON FUNCTION @schema@.private_question_candidates_wide(bigint) FROM PUBLIC;
CREATE OR REPLACE FUNCTION @schema@.private_question_candidates(n int)
RETURNS TABLE(id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT * FROM @schema@.private_question_candidates_wide(n::bigint)
$$;
CREATE OR REPLACE FUNCTION @schema@.private_pair_candidates(n int)
RETURNS TABLE(id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT q.id FROM @schema@.memory_thought_pair_reviews q
 JOIN @schema@.memory_thoughts lh ON (lh.id,lh.current_version)=(q.left_id,q.left_version)
 JOIN @schema@.memory_thoughts rh ON (rh.id,rh.current_version)=(q.right_id,q.right_version)
 JOIN @schema@.memory_thought_versions l ON (l.thought_id,l.version)=(q.left_id,q.left_version)
 JOIN @schema@.memory_thought_versions r ON (r.thought_id,r.version)=(q.right_id,q.right_version)
 JOIN @schema@.memory_raw_events a ON a.id=l.payload::jsonb->'origin'->>'event_id'
 JOIN @schema@.memory_raw_events z ON z.id=r.payload::jsonb->'origin'->>'event_id'
 JOIN @schema@.memory_processing_control c ON c.singleton=1
 JOIN @schema@.memory_base_pg_contract b ON b.singleton=1 AND b.stage='@stage@'
 JOIN @schema@.memory_database_clear_state g ON g.singleton=1
 JOIN @schema@.memory_queue_processing_policy p ON p.singleton=1
 WHERE q.status='pending' AND q.attempts<5 AND q.available_at<=statement_timestamp()
   AND (a.session_id,a.scope,z.session_id,z.scope)=(q.session_id,q.scope,q.session_id,q.scope)
   AND c.paused=0 AND g.revision='00000000000000000000000000000000'
   AND p.revision<>g.revision AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND @schema@.private_capture_policy_allows(p.document::jsonb,q.session_id,
       to_char(q.added_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00')
 ORDER BY q.available_at,q.id COLLATE "C" LIMIT least(greatest(coalesce(n,0),0),(SELECT links FROM @schema@.memory_queue_parallelism WHERE singleton=1))
$$;

CREATE OR REPLACE FUNCTION @schema@.private_refresh_candidates(n int)
RETURNS TABLE(thought_id text,generation bigint) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT w.thought_id,w.desired_generation FROM @schema@.memory_thought_work w
  JOIN @schema@.memory_base_pg_contract b ON b.singleton=1
  JOIN @schema@.memory_database_clear_state g ON g.singleton=b.singleton
  JOIN @schema@.memory_processing_control c ON c.singleton=b.singleton
  JOIN @schema@.memory_queue_processing_policy p ON p.singleton=b.singleton
 WHERE b.stage='@stage@' AND g.revision='00000000000000000000000000000000' AND c.paused=0
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND w.status='pending' AND w.action='refresh' AND w.available_at<=statement_timestamp()
   AND w.desired_generation>w.completed_generation
   AND @schema@.private_maintenance_policy_allows(p.document::jsonb,w.thought_id,w.completed_generation,w.desired_generation)
 ORDER BY w.available_at,w.thought_id COLLATE "C" LIMIT least(greatest(coalesce(n,0),0),(SELECT links FROM @schema@.memory_queue_parallelism WHERE singleton=1))
$$;

CREATE OR REPLACE FUNCTION @schema@.claim_ready_resolved_capture_query(job text,seconds int)
RETURNS TABLE(token text, arguments text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE cap bigint; owned_slot bigint; receipt record;
BEGIN
  IF job IS NULL OR seconds IS NULL OR seconds NOT BETWEEN 1 AND 3600 THEN RETURN; END IF;
  SELECT limits.questions INTO cap FROM @schema@.memory_base_pg_contract b
   JOIN @schema@.memory_database_clear_state g USING(singleton)
   JOIN @schema@.memory_processing_control ctl USING(singleton)
   JOIN @schema@.memory_queue_parallelism limits USING(singleton)
  WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
    AND ctl.paused=0 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
  FOR SHARE OF b,g,ctl,limits;
  IF NOT FOUND OR NOT EXISTS(SELECT 1 FROM @schema@.private_question_candidates_wide(cap) job_list WHERE job_list.id=job)
     THEN RETURN; END IF;
  -- No count-then-claim race: reserve an individual idle row. Shared
  -- configuration lock permits parallel claimers, but serializes a cap edit.
  SELECT s.slot INTO owned_slot FROM @schema@.memory_interactive_query_slots s
  WHERE s.slot BETWEEN 1 AND cap AND s.job_id IS NULL
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_interactive_query_slots higher
                   WHERE higher.slot>cap AND higher.job_id IS NOT NULL)
  ORDER BY s.slot LIMIT 1 FOR UPDATE OF s SKIP LOCKED;
  IF NOT FOUND THEN
    IF EXISTS(SELECT 1 FROM @schema@.memory_interactive_query_slots high WHERE high.slot>cap AND high.job_id IS NOT NULL)
    THEN RETURN; END IF;
    INSERT INTO @schema@.memory_interactive_query_slots(slot)
    SELECT next_slot FROM (SELECT coalesce(max(slot),0)+1 AS next_slot FROM @schema@.memory_interactive_query_slots) room
    WHERE next_slot<=cap ON CONFLICT DO NOTHING RETURNING slot INTO owned_slot;
    IF NOT FOUND THEN RETURN; END IF;
  END IF;
  SELECT * INTO receipt FROM @schema@.claim_scoped_query(job,seconds);
  IF NOT FOUND THEN RETURN; END IF;
  UPDATE @schema@.memory_interactive_query_slots SET job_id=job WHERE slot=owned_slot;
  RETURN QUERY SELECT receipt.token,receipt.arguments;
END $$;

CREATE OR REPLACE FUNCTION @schema@.claim_private_capture(batch text,seconds int)
RETURNS TABLE(event jsonb,token text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE member text; lease text; body jsonb; cap bigint; owned_slot bigint;
BEGIN
  IF seconds IS NULL OR seconds NOT BETWEEN 1 AND 3600 OR NOT @schema@.locked_private_capture_authority(batch)
  THEN RETURN; END IF;
  PERFORM 1 FROM @schema@.memory_processing_control c JOIN @schema@.memory_queue_processing_policy p USING(singleton)
  WHERE c.singleton=1 AND c.paused=0 AND p.revision~'^[0-9a-f]{32}$'
    AND p.revision<>'00000000000000000000000000000000'
    AND @schema@.private_capture_batch_policy_allows(p.document::jsonb,batch)
    FOR SHARE OF c,p;
  IF NOT FOUND THEN RETURN; END IF;
  SELECT limits.utterances INTO cap FROM @schema@.memory_queue_parallelism limits
    WHERE limits.singleton=1 FOR SHARE;
  IF NOT FOUND THEN RETURN; END IF;
  SELECT s.slot INTO owned_slot FROM @schema@.memory_capture_slots s
    WHERE s.slot BETWEEN 1 AND cap AND s.batch_id IS NULL AND NOT EXISTS(
      SELECT 1 FROM @schema@.memory_capture_slots higher WHERE higher.slot>cap AND higher.batch_id IS NOT NULL)
    ORDER BY s.slot LIMIT 1 FOR UPDATE OF s SKIP LOCKED;
  IF NOT FOUND THEN
    IF EXISTS(SELECT 1 FROM @schema@.memory_capture_slots high WHERE high.slot>cap AND high.batch_id IS NOT NULL)
    THEN RETURN; END IF;
    INSERT INTO @schema@.memory_capture_slots(slot)
    SELECT next_slot FROM (SELECT coalesce(max(slot),0)+1 AS next_slot FROM @schema@.memory_capture_slots) room
    WHERE next_slot<=cap ON CONFLICT DO NOTHING RETURNING slot INTO owned_slot;
    IF NOT FOUND THEN RETURN; END IF;
  END IF;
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
  UPDATE @schema@.memory_capture_slots SET batch_id=batch WHERE slot=owned_slot;
  RETURN QUERY SELECT body,lease;
END $$;

CREATE OR REPLACE FUNCTION @schema@.claim_private_capture_group(batch_key text,seconds int)
RETURNS TABLE(events jsonb,token text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE cap bigint; owned_slot bigint; lease text; expiry text; n int; src record; bodies jsonb:='[]'; ordered_ids text[]:='{}';
BEGIN
 IF NOT @schema@.private_capture_group_window(batch_key,seconds) THEN RETURN; END IF;
 SELECT limits.utterances INTO cap FROM @schema@.memory_queue_parallelism limits
 WHERE limits.singleton=1 FOR SHARE;
 IF NOT FOUND THEN RETURN; END IF;
 SELECT s.slot INTO owned_slot FROM @schema@.memory_capture_slots s
 WHERE s.slot BETWEEN 1 AND cap AND s.batch_id IS NULL AND NOT EXISTS(
    SELECT 1 FROM @schema@.memory_capture_slots hi WHERE hi.slot>cap AND hi.batch_id IS NOT NULL)
 ORDER BY s.slot LIMIT 1 FOR UPDATE OF s SKIP LOCKED;
 IF NOT FOUND THEN
    IF EXISTS(SELECT 1 FROM @schema@.memory_capture_slots high WHERE high.slot>cap AND high.batch_id IS NOT NULL)
    THEN RETURN; END IF;
    INSERT INTO @schema@.memory_capture_slots(slot)
    SELECT next_slot FROM (SELECT coalesce(max(slot),0)+1 AS next_slot FROM @schema@.memory_capture_slots) room
    WHERE next_slot<=cap ON CONFLICT DO NOTHING RETURNING slot INTO owned_slot;
    IF NOT FOUND THEN RETURN; END IF;
  END IF;
 PERFORM 1 FROM @schema@.memory_capture_batches b WHERE b.batch_id=batch_key AND b.state='pending'
 FOR UPDATE OF b SKIP LOCKED;
 IF NOT FOUND THEN RETURN; END IF;
 SELECT count(*) INTO n FROM @schema@.memory_capture_batch_members m WHERE m.batch_id=batch_key;
 IF n NOT BETWEEN 2 AND 128 THEN RETURN; END IF;
 FOR src IN
   SELECT m.ordinal,e.id,to_jsonb(e) AS body
   FROM @schema@.memory_capture_batch_members m
   JOIN @schema@.memory_capture_jobs j ON j.event_id=m.event_id
   JOIN @schema@.memory_raw_events e ON e.id=m.event_id
   JOIN @schema@.memory_private_capture_admissions a ON a.batch_id=m.batch_id
   JOIN @schema@.memory_capture_batches b ON b.batch_id=m.batch_id
   JOIN @schema@.memory_ingest_receipts r ON r.stream_id=b.stream_id AND r.event_id=e.id
         AND r.delivery_seq=a.delivery_seq+m.ordinal
   WHERE m.batch_id=batch_key AND j.phase='extract' AND j.status='waiting_model'
     AND j.lease_token IS NULL AND j.lease_until IS NULL AND j.attempts=0
     AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals x WHERE x.queue_id='source' AND x.item_id=e.id)
   ORDER BY m.ordinal FOR UPDATE OF j SKIP LOCKED
 LOOP
   IF src.ordinal<>cardinality(ordered_ids) THEN RETURN; END IF;
   ordered_ids:=array_append(ordered_ids,src.id);
   bodies:=bodies||jsonb_build_array(src.body);
 END LOOP;
 IF cardinality(ordered_ids)<>n THEN RETURN; END IF;
 lease:=replace(gen_random_uuid()::text,'-','');
 expiry:=to_char((clock_timestamp()+seconds*interval '1 second') AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
 UPDATE @schema@.memory_capture_batches SET state='dispatching' WHERE batch_id=batch_key;
 UPDATE @schema@.memory_capture_jobs SET status='running',lease_token=lease,attempts=attempts+1,lease_until=expiry
 WHERE event_id=ANY(ordered_ids);
 UPDATE @schema@.memory_capture_slots SET batch_id=batch_key WHERE slot=owned_slot;
 RETURN QUERY SELECT bodies,lease;
END $$;

CREATE OR REPLACE FUNCTION @schema@.reserve_private_link_slot_wide()
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE cap bigint; owned_slot bigint;
BEGIN
 SELECT l.links INTO cap FROM @schema@.memory_queue_parallelism l WHERE l.singleton=1 FOR SHARE;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT s.slot INTO owned_slot FROM @schema@.memory_link_slots s
 WHERE s.slot BETWEEN 1 AND cap AND s.job_id IS NULL AND NOT EXISTS(
    SELECT 1 FROM @schema@.memory_link_slots higher WHERE higher.slot>cap AND higher.job_id IS NOT NULL)
 ORDER BY s.slot LIMIT 1 FOR UPDATE OF s SKIP LOCKED;
 IF NOT FOUND THEN
    IF EXISTS(SELECT 1 FROM @schema@.memory_link_slots high WHERE high.slot>cap AND high.job_id IS NOT NULL)
    THEN RETURN NULL; END IF;
    INSERT INTO @schema@.memory_link_slots(slot)
    SELECT next_slot FROM (SELECT coalesce(max(slot),0)+1 AS next_slot FROM @schema@.memory_link_slots) room
    WHERE next_slot<=cap ON CONFLICT DO NOTHING RETURNING slot INTO owned_slot;
    IF NOT FOUND THEN RETURN NULL; END IF;
  END IF;
 RETURN owned_slot;
END $$;

CREATE OR REPLACE FUNCTION @schema@.claim_private_pair(job text,seconds int)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE owner text; owned_slot bigint;
BEGIN
 IF seconds NOT BETWEEN 1 AND 3600 OR seconds IS NULL THEN RETURN NULL; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 JOIN @schema@.memory_processing_control c USING(singleton)
 JOIN @schema@.memory_queue_processing_policy p USING(singleton)
 WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
 AND c.paused=0 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
 FOR SHARE OF b,g,c,p;
 IF NOT FOUND THEN RETURN NULL; END IF;
 owned_slot:=@schema@.reserve_private_link_slot_wide();
 IF owned_slot IS NULL THEN RETURN NULL; END IF;
 PERFORM 1 FROM @schema@.memory_thought_pair_reviews WHERE id=job
   AND status='pending' AND available_at<=clock_timestamp() AND attempts<5 FOR UPDATE SKIP LOCKED;
 IF NOT FOUND THEN RETURN NULL; END IF;
 owner:=replace(gen_random_uuid()::text,'-','');
 UPDATE @schema@.memory_thought_pair_reviews SET status='running',lease_token=owner,
    lease_until=clock_timestamp()+seconds*interval '1 second',attempts=attempts+1 WHERE id=job;
 IF NOT EXISTS(SELECT 1 FROM @schema@.freeze_pair_inputs(job,owner)) THEN
   RAISE SQLSTATE 'PZ019';
 END IF;
 UPDATE @schema@.memory_link_slots SET kind='pair',job_id=job,generation=0,owner_token=owner WHERE slot=owned_slot;
 RETURN owner;
EXCEPTION WHEN SQLSTATE 'PZ019' THEN RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION @schema@.claim_exact_maintenance(thought text, generation bigint, authority_generation text, seconds int)
RETURNS TABLE(version bigint,token text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
  policy jsonb; requested bigint; owner text; owned_slot bigint;
BEGIN
  IF thought IS NULL OR thought='' OR generation IS NULL OR generation<1
    OR seconds IS NULL OR seconds NOT BETWEEN 1 AND 3600
    OR authority_generation IS DISTINCT FROM '00000000000000000000000000000000' THEN RETURN; END IF;
  SELECT p.document::jsonb INTO policy FROM @schema@.memory_base_pg_contract b
     JOIN @schema@.memory_database_clear_state g USING(singleton)
     JOIN @schema@.memory_processing_control c USING(singleton)
     JOIN @schema@.memory_queue_processing_policy p USING(singleton)
     WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision=authority_generation AND c.paused=0
       AND p.revision~'^[0-9a-f]{32}$' AND p.revision<>authority_generation
       AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
     FOR SHARE OF b,g,c,p;
  IF NOT FOUND THEN RETURN; END IF;
  owned_slot:=@schema@.reserve_private_link_slot_wide();
  IF owned_slot IS NULL THEN RETURN; END IF;
  SELECT desired_version INTO requested FROM @schema@.memory_thought_work
    WHERE thought_id=thought AND desired_generation=generation AND completed_generation<generation
      AND status='pending' AND action='refresh' AND available_at<=clock_timestamp()
      AND @schema@.private_maintenance_policy_allows(policy,thought,completed_generation,generation)
    FOR UPDATE SKIP LOCKED;
  IF NOT FOUND THEN RETURN; END IF;
  owner:=replace(gen_random_uuid()::text,'-','');
  UPDATE @schema@.memory_thought_work SET status='running',claimed_generation=generation,
        lease_token=owner,lease_until=clock_timestamp()+seconds*interval '1 second',attempts=attempts+1
        WHERE thought_id=thought;
  UPDATE @schema@.memory_link_slots SET kind='refresh',job_id=thought,
       generation=claim_exact_maintenance.generation,owner_token=owner WHERE slot=owned_slot;
  RETURN QUERY SELECT requested,owner;
END $$;

REVOKE ALL ON FUNCTION @schema@.reserve_private_link_slot_wide() FROM PUBLIC;
CREATE OR REPLACE FUNCTION @schema@.claim_current_consolidation(k text)
RETURNS TABLE(token text, frontier jsonb)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE plan jsonb; scoped_policy jsonb; owned_slot bigint; own_value text; g bigint;
BEGIN
 plan:=@schema@.freeze_current_consolidation(k);
 IF plan IS NULL THEN RETURN; END IF;
 SELECT p.document::jsonb INTO scoped_policy FROM @schema@.memory_queue_processing_policy p
  WHERE singleton=1 AND revision~'^[a-f0-9]{32}$' AND revision<>'00000000000000000000000000000000'
 FOR SHARE;
 IF NOT FOUND THEN RETURN; END IF;
 owned_slot:=@schema@.reserve_private_link_slot_wide();
 IF owned_slot IS NULL THEN RETURN; END IF;
 SELECT w.desired_generation INTO g FROM @schema@.memory_thought_work w
 WHERE w.thought_id=k AND w.status='pending' AND w.action='consolidate' AND w.available_at<=clock_timestamp()
 AND w.completed_generation<w.desired_generation AND @schema@.private_maintenance_policy_allows(
          scoped_policy,k,w.completed_generation,w.desired_generation) FOR UPDATE OF w SKIP LOCKED;
 IF NOT FOUND THEN RETURN; END IF;
 own_value:=replace(gen_random_uuid()::text,'-','');
 UPDATE @schema@.memory_thought_work SET status='running',claimed_generation=g,
   lease_token=own_value,lease_until=clock_timestamp()+interval '120 seconds',attempts=attempts+1 WHERE thought_id=k;
 UPDATE @schema@.memory_link_slots SET kind='refresh',job_id=k,generation=g,owner_token=own_value
  WHERE slot=owned_slot;
 RETURN QUERY SELECT own_value,plan;
END $$;

DROP FUNCTION @schema@.reserve_private_link_slot();
DROP FUNCTION @schema@.read_private_slot_diagnostics();
CREATE FUNCTION @schema@.read_private_slot_diagnostics()
RETURNS TABLE(lane text,slot bigint,mode text,capacity bigint,reason text,lease_until timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 WITH available AS (
  SELECT q.questions,q.utterances,q.links FROM @schema@.memory_queue_parallelism q
  JOIN @schema@.memory_base_pg_contract b USING(singleton) JOIN @schema@.memory_database_clear_state g USING(singleton)
  WHERE q.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
 ), occupied AS (
  SELECT 'questions' AS lane,s.slot,'interactive' AS mode,d.questions AS capacity,
   j.state IN ('completed','failed') AS terminal,
   j.state='running' AND l.token=j.claim_token AND l.generation='00000000000000000000000000000000' AS owned,
   l.expires_at AS until_at
  FROM available d CROSS JOIN @schema@.memory_interactive_query_slots s
  LEFT JOIN @schema@.memory_interactive_queries j ON j.id=s.job_id
  LEFT JOIN @schema@.memory_query_effect_claims l ON l.job_id=j.id
  WHERE s.job_id IS NOT NULL
  UNION ALL
  SELECT 'utterances',s.slot,'capture',d.utterances,
   b.state='completed' AND j.status='completed',
   b.state='dispatching' AND j.status='running' AND j.lease_token~'^[0-9a-f]{32}$'
    AND a.generation='00000000000000000000000000000000'
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_capture_batch_members extra WHERE extra.batch_id=b.batch_id AND extra.ordinal<>0),
   CASE WHEN pg_input_is_valid(j.lease_until,'timestamp with time zone') THEN j.lease_until::timestamptz END
  FROM available d CROSS JOIN @schema@.memory_capture_slots s
  LEFT JOIN @schema@.memory_capture_batches b ON b.batch_id=s.batch_id
  LEFT JOIN @schema@.memory_private_capture_admissions a ON a.batch_id=b.batch_id
  LEFT JOIN @schema@.memory_capture_batch_members m ON m.batch_id=b.batch_id AND m.ordinal=0
  LEFT JOIN @schema@.memory_capture_jobs j ON j.event_id=m.event_id
  WHERE s.batch_id IS NOT NULL
  UNION ALL
  SELECT 'links',s.slot,s.kind,d.links,
   CASE WHEN s.kind='pair' THEN p.status='completed'
        WHEN s.kind='refresh' THEN w.completed_generation>=s.generation END,
   CASE WHEN s.kind='pair' THEN p.status='running' AND p.lease_token=s.owner_token AND s.generation=0
        WHEN s.kind='refresh' THEN w.status='running' AND w.lease_token=s.owner_token AND w.claimed_generation=s.generation END,
   CASE WHEN s.kind='pair' THEN p.lease_until WHEN s.kind='refresh' THEN w.lease_until END
  FROM available d CROSS JOIN @schema@.memory_link_slots s
  LEFT JOIN @schema@.memory_thought_pair_reviews p ON s.kind='pair' AND p.id=s.job_id
  LEFT JOIN @schema@.memory_thought_work w ON s.kind='refresh' AND w.thought_id=s.job_id
  WHERE s.job_id IS NOT NULL
 )
 SELECT o.lane,o.slot,o.mode,o.capacity,CASE
        WHEN o.terminal IS TRUE THEN 'terminal_slot_mismatch'
        WHEN o.owned IS NOT TRUE THEN 'ownership_mismatch'
        WHEN o.until_at IS NULL THEN 'lease_clock_missing'
        WHEN o.until_at<=transaction_timestamp() THEN 'expired_outcome_unconfirmed'
        ELSE 'active_lease_recorded' END,
   CASE WHEN o.owned IS TRUE AND o.terminal IS NOT TRUE THEN o.until_at END
 FROM occupied o ORDER BY o.lane COLLATE "C",o.slot
$$;

REVOKE ALL ON FUNCTION @schema@.read_private_slot_diagnostics() FROM PUBLIC;
CREATE FUNCTION @schema@.read_current_lane_budget()
RETURNS TABLE(lane text,capacity bigint,slots bigint,held bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT 'questions',p.questions,(SELECT count(*) FROM @schema@.memory_interactive_query_slots),(SELECT count(*) FROM @schema@.memory_interactive_query_slots WHERE job_id IS NOT NULL)
 FROM @schema@.read_private_owner_parallelism() p
 UNION ALL
 SELECT 'utterances',p.utterances,(SELECT count(*) FROM @schema@.memory_capture_slots),(SELECT count(*) FROM @schema@.memory_capture_slots WHERE batch_id IS NOT NULL)
 FROM @schema@.read_private_owner_parallelism() p
 UNION ALL
 SELECT 'links',p.links,(SELECT count(*) FROM @schema@.memory_link_slots),(SELECT count(*) FROM @schema@.memory_link_slots WHERE job_id IS NOT NULL)
 FROM @schema@.read_private_owner_parallelism() p
$$;
REVOKE ALL ON FUNCTION @schema@.read_current_lane_budget() FROM PUBLIC;
