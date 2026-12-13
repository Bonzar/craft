-- Distinct capture lane; its slot belongs to the existing exact owned batch.
CREATE TABLE @schema@.memory_capture_slots(
  slot int PRIMARY KEY CHECK(slot BETWEEN 1 AND 4),
  batch_id text UNIQUE REFERENCES @schema@.memory_capture_batches(batch_id)
);
INSERT INTO @schema@.memory_capture_slots(slot) SELECT generate_series(1,4);


CREATE FUNCTION @schema@.private_capture_candidates(n int)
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
 WHERE n BETWEEN 1 AND 4 AND b.state='pending' AND j.status='waiting_model' AND j.phase='extract'
   AND binding.stage='@stage@' AND g.stage=binding.stage AND g.active
   AND c.revision='00000000000000000000000000000000' AND a.generation=c.revision
   AND ctl.paused=0 AND policy.revision~'^[0-9a-f]{32}$' AND policy.revision<>c.revision
   AND @schema@.private_capture_policy_allows(policy.document::jsonb,b.session_id,j.created_at)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=m.event_id)
 ORDER BY o.intake_ordinal,b.batch_id COLLATE "C" LIMIT least(greatest(coalesce(n,0),0),4)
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
  IF NOT FOUND OR (SELECT count(*) FROM @schema@.memory_capture_slots)<>4 THEN RETURN; END IF;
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

CREATE FUNCTION @schema@.release_private_capture_slot()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 UPDATE @schema@.memory_capture_slots SET batch_id=NULL WHERE batch_id=NEW.batch_id;
 RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION @schema@.release_private_capture_slot() FROM PUBLIC;
CREATE TRIGGER release_private_capture_slot AFTER UPDATE OF state ON @schema@.memory_capture_batches
FOR EACH ROW WHEN (OLD.state='dispatching' AND NEW.state='completed')
EXECUTE FUNCTION @schema@.release_private_capture_slot();

CREATE FUNCTION @schema@.private_set_utterance_capacity(wanted int,expected text,next_revision text)
RETURNS TABLE(utterances int,revision text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE previous int; version text;
BEGIN
 IF wanted IS NULL OR wanted NOT BETWEEN 1 AND 4 OR expected IS NULL OR expected!~'^[0-9a-f]{32}$'
 OR next_revision IS NULL OR next_revision!~'^[0-9a-f]{32}$' OR next_revision=expected THEN RETURN; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover) FOR SHARE OF b,g;
 IF NOT FOUND THEN RETURN; END IF;
 SELECT l.utterances,l.revision INTO previous,version FROM @schema@.memory_queue_parallelism l
 WHERE l.singleton=1 FOR UPDATE;
 IF NOT FOUND OR version<>expected THEN RETURN; END IF;
 IF previous=wanted THEN RETURN QUERY SELECT previous,version; RETURN; END IF;
 UPDATE @schema@.memory_queue_parallelism l SET utterances=wanted,revision=next_revision WHERE l.singleton=1;
 RETURN QUERY SELECT wanted,next_revision;
END $$;

