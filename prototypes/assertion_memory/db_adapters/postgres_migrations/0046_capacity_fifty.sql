-- Schema 46: normalize the stage's three durable slot budgets to 50.
-- Preserve all existing slot IDs and ownership. No live limit reset per request.
ALTER TABLE @schema@.memory_queue_parallelism
  DROP CONSTRAINT memory_queue_parallelism_questions_check,
  DROP CONSTRAINT memory_queue_parallelism_utterances_check,
  DROP CONSTRAINT memory_queue_parallelism_links_check,
  ADD CHECK (questions BETWEEN 1 AND 50),
  ADD CHECK (utterances BETWEEN 1 AND 50),
  ADD CHECK (links BETWEEN 1 AND 50);
ALTER TABLE @schema@.memory_capture_slots DROP CONSTRAINT memory_capture_slots_slot_check,
  ADD CHECK(slot BETWEEN 1 AND 50);
ALTER TABLE @schema@.memory_link_slots DROP CONSTRAINT memory_link_slots_slot_check,
  ADD CHECK(slot BETWEEN 1 AND 50);
ALTER TABLE @schema@.memory_interactive_query_slots ADD CHECK(slot<=50);
INSERT INTO @schema@.memory_interactive_query_slots(slot) SELECT generate_series(9,50);
INSERT INTO @schema@.memory_capture_slots(slot) SELECT generate_series(5,50);
INSERT INTO @schema@.memory_link_slots(slot) SELECT generate_series(5,50);
UPDATE @schema@.memory_queue_parallelism SET questions=50,utterances=50,links=50,
    revision=replace(gen_random_uuid()::text,'-','') WHERE singleton=1;

CREATE OR REPLACE FUNCTION @schema@.claim_ready_resolved_capture_query(job text,seconds int)
RETURNS TABLE(token text, arguments text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE cap int; owned_slot int; receipt record;
BEGIN
  IF job IS NULL OR seconds IS NULL OR seconds NOT BETWEEN 1 AND 3600 THEN RETURN; END IF;
  SELECT limits.questions INTO cap FROM @schema@.memory_base_pg_contract b
   JOIN @schema@.memory_database_clear_state g USING(singleton)
   JOIN @schema@.memory_processing_control ctl USING(singleton)
   JOIN @schema@.memory_queue_parallelism limits USING(singleton)
  WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
    AND ctl.paused=0 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
  FOR SHARE OF b,g,ctl,limits;
  IF NOT FOUND OR NOT EXISTS(SELECT 1 FROM @schema@.private_question_candidates(50) job_list WHERE job_list.id=job)
     OR (SELECT count(*) FROM @schema@.memory_interactive_query_slots WHERE slot BETWEEN 1 AND 50)<>50
     THEN RETURN; END IF;
  -- No count-then-claim race: reserve an individual idle row. Shared
  -- configuration lock permits parallel claimers, but serializes a cap edit.
  SELECT s.slot INTO owned_slot FROM @schema@.memory_interactive_query_slots s
  WHERE s.slot BETWEEN 1 AND cap AND s.job_id IS NULL
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_interactive_query_slots higher
                   WHERE higher.slot>cap AND higher.job_id IS NOT NULL)
  ORDER BY s.slot LIMIT 1 FOR UPDATE OF s SKIP LOCKED;
  IF NOT FOUND THEN RETURN; END IF;
  SELECT * INTO receipt FROM @schema@.claim_scoped_query(job,seconds);
  IF NOT FOUND THEN RETURN; END IF;
  UPDATE @schema@.memory_interactive_query_slots SET job_id=job WHERE slot=owned_slot;
  RETURN QUERY SELECT receipt.token,receipt.arguments;
END $$;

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
 WHERE n BETWEEN 1 AND 50 AND b.state='pending' AND j.status='waiting_model' AND j.phase='extract'
   AND binding.stage='@stage@' AND g.stage=binding.stage AND g.active
   AND c.revision='00000000000000000000000000000000' AND a.generation=c.revision
   AND ctl.paused=0 AND policy.revision~'^[0-9a-f]{32}$' AND policy.revision<>c.revision
   AND @schema@.private_capture_policy_allows(policy.document::jsonb,b.session_id,j.created_at)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=m.event_id)
 ORDER BY o.intake_ordinal,b.batch_id COLLATE "C" LIMIT least(greatest(coalesce(n,0),0),50)
$$;

CREATE OR REPLACE FUNCTION @schema@.claim_private_capture(batch text,seconds int)
RETURNS TABLE(event jsonb,token text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE member text; lease text; body jsonb; cap int; owned_slot int;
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
  IF NOT FOUND OR (SELECT count(*) FROM @schema@.memory_capture_slots)<>50 THEN RETURN; END IF;
  SELECT s.slot INTO owned_slot FROM @schema@.memory_capture_slots s
    WHERE s.slot BETWEEN 1 AND cap AND s.batch_id IS NULL AND NOT EXISTS(
      SELECT 1 FROM @schema@.memory_capture_slots higher WHERE higher.slot>cap AND higher.batch_id IS NOT NULL)
    ORDER BY s.slot LIMIT 1 FOR UPDATE OF s SKIP LOCKED;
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
  UPDATE @schema@.memory_capture_slots SET batch_id=batch WHERE slot=owned_slot;
  RETURN QUERY SELECT body,lease;
END $$;

CREATE OR REPLACE FUNCTION @schema@.reserve_private_link_slot()
RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE cap int; owned_slot int;
BEGIN
 SELECT l.links INTO cap FROM @schema@.memory_queue_parallelism l WHERE l.singleton=1 FOR SHARE;
 IF NOT FOUND OR (SELECT count(*) FROM @schema@.memory_link_slots)<>50 THEN RETURN NULL; END IF;
 SELECT s.slot INTO owned_slot FROM @schema@.memory_link_slots s
 WHERE s.slot BETWEEN 1 AND cap AND s.job_id IS NULL AND NOT EXISTS(
    SELECT 1 FROM @schema@.memory_link_slots higher WHERE higher.slot>cap AND higher.job_id IS NOT NULL)
 ORDER BY s.slot LIMIT 1 FOR UPDATE OF s SKIP LOCKED;
 RETURN owned_slot;
END $$;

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
 ORDER BY q.available_at,q.id COLLATE "C" LIMIT least(greatest(coalesce(n,0),0),50)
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
 ORDER BY w.available_at,w.thought_id COLLATE "C" LIMIT least(greatest(coalesce(n,0),0),50)
$$;

CREATE OR REPLACE FUNCTION @schema@.read_private_owner_parallelism()
RETURNS TABLE(questions int,utterances int,links int,revision text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT l.questions,l.utterances,l.links,l.revision
 FROM @schema@.memory_queue_parallelism l
 JOIN @schema@.memory_base_pg_contract b USING(singleton)
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE l.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND (SELECT count(*) FROM @schema@.memory_interactive_query_slots WHERE slot BETWEEN 1 AND 50)=50
   AND (SELECT count(*) FROM @schema@.memory_capture_slots)=50
   AND (SELECT count(*) FROM @schema@.memory_link_slots)=50
$$;

CREATE OR REPLACE FUNCTION @schema@.set_private_owner_parallelism(q int,u int,k int,expected text,next_revision text)
RETURNS TABLE(questions int,utterances int,links int,revision text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE old record;
BEGIN
 IF q IS NULL OR u IS NULL OR k IS NULL OR q NOT BETWEEN 1 AND 50 OR u NOT BETWEEN 1 AND 50 OR k NOT BETWEEN 1 AND 50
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

CREATE OR REPLACE FUNCTION @schema@.verify_private_slot_diagnostic_stage(expected text[])
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT EXISTS(
   SELECT 1 FROM @schema@.memory_base_pg_contract b JOIN @schema@.memory_database_clear_state g USING(singleton)
   JOIN @schema@.memory_queue_parallelism p USING(singleton)
   WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND (SELECT count(*) FROM @schema@.memory_interactive_query_slots WHERE slot BETWEEN 1 AND 50)=50
   AND (SELECT count(*) FROM @schema@.memory_capture_slots)=50
   AND (SELECT count(*) FROM @schema@.memory_link_slots)=50
   AND (p.questions,p.utterances,p.links)=(50,50,50)
   AND (SELECT array_agg(digest ORDER BY version) FROM @schema@.memory_base_pg_migrations)=expected
 )
$$;

CREATE OR REPLACE FUNCTION @schema@.claim_private_capture_group(batch_key text,seconds int)
RETURNS TABLE(events jsonb,token text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE cap int; owned_slot int; lease text; expiry text; n int; src record; bodies jsonb:='[]'; ordered_ids text[]:='{}';
BEGIN
 IF NOT @schema@.private_capture_group_window(batch_key,seconds) THEN RETURN; END IF;
 SELECT limits.utterances INTO cap FROM @schema@.memory_queue_parallelism limits
 WHERE limits.singleton=1 FOR SHARE;
 IF NOT FOUND OR (SELECT count(*) FROM @schema@.memory_capture_slots)<>50 THEN RETURN; END IF;
 SELECT s.slot INTO owned_slot FROM @schema@.memory_capture_slots s
 WHERE s.slot BETWEEN 1 AND cap AND s.batch_id IS NULL AND NOT EXISTS(
    SELECT 1 FROM @schema@.memory_capture_slots hi WHERE hi.slot>cap AND hi.batch_id IS NOT NULL)
 ORDER BY s.slot LIMIT 1 FOR UPDATE OF s SKIP LOCKED;
 IF NOT FOUND THEN RETURN; END IF;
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
 WHERE n BETWEEN 1 AND 50 AND b.state='pending' AND j.status='waiting_model' AND j.phase='extract'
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
 ORDER BY o.intake_ordinal,b.batch_id COLLATE "C" LIMIT least(greatest(coalesce(n,0),0),50)
$$;

CREATE OR REPLACE FUNCTION @schema@.private_question_candidates(n int)
RETURNS TABLE(id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT j.id FROM @schema@.memory_interactive_queries j
 JOIN @schema@.memory_scoped_query_admission a ON a.job_id=j.id
 JOIN @schema@.memory_scoped_query_grants p ON p.selector=a.selector
 JOIN @schema@.memory_base_pg_contract b ON b.singleton=1
 JOIN @schema@.memory_database_clear_state g ON g.singleton=b.singleton
 JOIN @schema@.memory_processing_control ctl ON ctl.singleton=b.singleton
 WHERE n BETWEEN 1 AND 50 AND j.state='queued' AND j.claim_token IS NULL
  AND j.retry_after<=extract(epoch FROM statement_timestamp())
  AND b.stage='@stage@' AND p.stage=b.stage AND p.active AND p.session_id=a.admitted_session AND p.scope=a.admitted_scope
  AND a.generation=g.revision AND g.revision='00000000000000000000000000000000' AND ctl.paused=0
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
  AND EXISTS(SELECT 1 FROM @schema@.map_mixed_query_scope(a.admitted_session,a.admitted_scope))
 ORDER BY j.created,j.id COLLATE "C" LIMIT least(greatest(coalesce(n,0),0),50)
$$;
