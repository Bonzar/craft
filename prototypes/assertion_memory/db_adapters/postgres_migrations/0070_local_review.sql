-- Grow the already owned source capacity; neither editable policy nor driver has a chosen upper cap.
-- Other lanes are unchanged. Existing leases in higher rows drain before another lower-cap claim.
ALTER TABLE @schema@.memory_queue_parallelism DROP CONSTRAINT memory_queue_parallelism_utterances_check,
 ADD CHECK(utterances>=1);
ALTER TABLE @schema@.memory_capture_slots DROP CONSTRAINT memory_capture_slots_slot_check,
 ADD CHECK(slot>=1);

CREATE OR REPLACE FUNCTION @schema@.private_capture_group_window(batch_key text,seconds int)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF seconds IS NULL OR seconds NOT BETWEEN 1 AND 3600
    OR NOT @schema@.locked_private_capture_authority(batch_key)
    OR NOT @schema@.private_capture_ack_is_complete(batch_key)
    OR NOT @schema@.private_attribution_window_allowed(batch_key,true)
 THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_processing_control c JOIN @schema@.memory_queue_processing_policy p USING(singleton)
 WHERE c.singleton=1 AND (c.paused=0 OR EXISTS(SELECT 1 FROM @schema@.memory_capture_batches batch WHERE batch.batch_id=batch_key AND batch.state='dispatching')) AND p.revision~'^[0-9a-f]{32}$'
   AND p.revision<>'00000000000000000000000000000000'
   AND @schema@.private_capture_batch_policy_allows(p.document::jsonb,batch_key)
 FOR SHARE OF c,p;
 RETURN FOUND;
END $$;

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
   AND (SELECT count(*) FROM @schema@.memory_capture_slots WHERE slot BETWEEN 1 AND l.utterances)=l.utterances
   AND (SELECT count(*) FROM @schema@.memory_link_slots)=50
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
  IF NOT FOUND OR (SELECT count(*) FROM @schema@.memory_capture_slots WHERE slot BETWEEN 1 AND cap)<>cap THEN RETURN; END IF;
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

CREATE OR REPLACE FUNCTION @schema@.set_private_owner_parallelism(q int,u int,k int,expected text,next_revision text)
RETURNS TABLE(questions int,utterances int,links int,revision text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE old record;
BEGIN
 IF q IS NULL OR u IS NULL OR k IS NULL OR q NOT BETWEEN 1 AND 50 OR u<1 OR k NOT BETWEEN 1 AND 50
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
 IF u>old.utterances THEN
  INSERT INTO @schema@.memory_capture_slots(slot)
  SELECT candidate FROM generate_series(1,u) candidate
  LEFT JOIN @schema@.memory_capture_slots existing ON existing.slot=candidate
  WHERE existing.slot IS NULL ORDER BY candidate ON CONFLICT DO NOTHING;
 END IF;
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
   AND (SELECT count(*) FROM @schema@.memory_capture_slots WHERE slot BETWEEN 1 AND p.utterances)=p.utterances
   AND (SELECT count(*) FROM @schema@.memory_link_slots)=50
   AND (p.questions,p.links)=(50,50) AND p.utterances>0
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
 IF NOT FOUND OR (SELECT count(*) FROM @schema@.memory_capture_slots WHERE slot BETWEEN 1 AND cap)<>cap THEN RETURN; END IF;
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


CREATE FUNCTION @schema@.read_current_source_scheduler()
RETURNS TABLE(paused bool,source_slots int,held_slots bigint) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT c.paused=1,p.utterances,(SELECT count(*) FROM @schema@.memory_capture_slots WHERE batch_id IS NOT NULL)
 FROM @schema@.memory_base_pg_contract b JOIN @schema@.memory_queue_parallelism p USING(singleton)
 JOIN @schema@.memory_processing_control c USING(singleton) JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE b.stage='test' AND g.revision='00000000000000000000000000000000'
 AND NOT EXISTS (SELECT 1 FROM @schema@.memory_database_clear_cutover)
 AND NOT EXISTS (SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
$$;
REVOKE ALL ON FUNCTION @schema@.read_current_source_scheduler() FROM PUBLIC;
