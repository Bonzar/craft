-- A single authenticated direct-user machine batch, exact transport ACK.
CREATE TABLE @schema@.memory_ingest_streams(
 stream_id text PRIMARY KEY,producer_id text NOT NULL,session_id text NOT NULL,epoch text NOT NULL,
 acked_through integer NOT NULL DEFAULT 0
);
CREATE TABLE @schema@.memory_ingest_receipts(
 stream_id text NOT NULL REFERENCES @schema@.memory_ingest_streams(stream_id),
 delivery_seq integer NOT NULL CHECK(delivery_seq>0),event_id text NOT NULL REFERENCES @schema@.memory_raw_events(id),
 received_at text NOT NULL,PRIMARY KEY(stream_id,delivery_seq),UNIQUE(stream_id,event_id)
);
CREATE TABLE @schema@.memory_capture_session_fences(session_id text PRIMARY KEY);
CREATE TABLE @schema@.memory_message_receipts(
 session_id text NOT NULL,message_id text NOT NULL,payload text NOT NULL,
 event_id text NOT NULL REFERENCES @schema@.memory_raw_events(id),PRIMARY KEY(session_id,message_id)
);
CREATE TABLE @schema@.memory_capture_batches(
 batch_id text PRIMARY KEY,stream_id text NOT NULL,session_id text NOT NULL,
 member_digest text NOT NULL,request_digest text NOT NULL,state text NOT NULL,error_code text
);
CREATE TABLE @schema@.memory_capture_batch_members(
 batch_id text NOT NULL REFERENCES @schema@.memory_capture_batches(batch_id),ordinal int NOT NULL,
 event_id text UNIQUE NOT NULL REFERENCES @schema@.memory_raw_events(id),PRIMARY KEY(batch_id,ordinal)
);
CREATE TABLE @schema@.memory_private_capture_admissions(
 batch_id text PRIMARY KEY REFERENCES @schema@.memory_capture_batches(batch_id),
 selector text NOT NULL,epoch text NOT NULL,generation text NOT NULL,
 delivery_seq int NOT NULL
);
CREATE FUNCTION @schema@.admit_private_capture(
 sel text,batch text,stream text,epoch_key text,seq int,event_key text,
 member_hash text,request_hash text,message_wire text,receipt_fingerprint text
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE m jsonb; subject record; prior record; current_row record; stamp text; inserted_event jsonb;
BEGIN
  IF sel IS NULL OR sel!~'^[0-9a-f]{64}$' OR batch IS NULL OR batch!~'^[0-9a-f]{64}$'
     OR seq IS NULL OR seq<1 OR event_key IS NULL OR event_key!~'^event-[0-9a-f]{64}$'
     OR member_hash IS NULL OR member_hash!~'^[0-9a-f]{64}$'
     OR request_hash IS NULL OR request_hash!~'^[0-9a-f]{64}$'
     OR receipt_fingerprint IS NULL OR octet_length(receipt_fingerprint)>2048
     OR message_wire IS NULL OR octet_length(message_wire)>1050000 THEN RETURN NULL; END IF;
  m:=message_wire::jsonb;
  IF m IS DISTINCT FROM jsonb_build_object('session_id',m->>'session_id','message_id',m->>'message_id',
       'actor_id',m->>'actor_id','role','user','text',m->>'text','source',m->>'source','scope',m->>'scope')
     OR EXISTS(SELECT 1 FROM jsonb_each_text(m) WHERE value IS NULL OR btrim(value)='')
     OR char_length(m->>'text')>256000 OR m->>'source' LIKE 'codex://%'
     OR m->>'actor_id' IN ('assistant','tool','system','developer','reasoning')
     OR m->>'actor_id' LIKE 'tool:%' THEN RETURN NULL; END IF;
  PERFORM 1 FROM @schema@.memory_base_pg_contract b JOIN @schema@.memory_database_clear_state gen USING(singleton)
    WHERE b.singleton=1 AND b.stage='@stage@' AND gen.revision='00000000000000000000000000000000'
      AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
      AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence) FOR SHARE OF b,gen;
  IF NOT FOUND THEN RETURN NULL; END IF;
  SELECT s.acked_through INTO subject FROM @schema@.memory_ingest_streams s
    JOIN @schema@.memory_ingest_principal_grants g ON g.stream_id=s.stream_id AND g.epoch=s.epoch
       AND g.producer_id=s.producer_id AND g.session_id=s.session_id
    WHERE s.stream_id=stream AND s.epoch=epoch_key AND s.session_id=m->>'session_id'
       AND g.stage='@stage@' AND g.principal_selector=sel AND g.active FOR UPDATE OF s FOR SHARE OF g;
  IF NOT FOUND THEN RETURN NULL; END IF;
  INSERT INTO @schema@.memory_capture_session_fences VALUES(m->>'session_id') ON CONFLICT DO NOTHING;
  PERFORM 1 FROM @schema@.memory_capture_session_fences WHERE session_id=m->>'session_id' FOR UPDATE;
  SELECT b.stream_id,b.session_id,b.member_digest,b.request_digest,a.selector,a.epoch,a.delivery_seq,members.event_id
    INTO prior FROM @schema@.memory_capture_batches b
    JOIN @schema@.memory_private_capture_admissions a USING(batch_id)
    JOIN @schema@.memory_capture_batch_members members USING(batch_id)
    WHERE b.batch_id=batch AND members.ordinal=0;
  IF FOUND THEN
    IF prior.stream_id<>stream OR prior.session_id<>m->>'session_id'
       OR prior.member_digest<>member_hash OR prior.request_digest<>request_hash OR prior.selector<>sel
       OR prior.epoch<>epoch_key OR prior.delivery_seq<>seq OR prior.event_id<>event_key THEN RETURN NULL; END IF;
    SELECT to_jsonb(e) AS body INTO current_row FROM @schema@.memory_raw_events e
      JOIN @schema@.memory_ingest_receipts r ON r.event_id=e.id
      JOIN @schema@.memory_message_receipts rm ON rm.event_id=e.id AND rm.session_id=e.session_id
      WHERE e.id=event_key AND r.stream_id=stream AND r.delivery_seq=seq AND e.prompt=m->>'text'
      AND e.turn_id=m->>'message_id' AND e.actor=m->>'actor_id' AND e.source=m->>'source' AND e.scope=m->>'scope'
      AND rm.payload=receipt_fingerprint AND NOT EXISTS (
         SELECT 1 FROM @schema@.memory_test_queue_removals x WHERE x.queue_id='source' AND x.item_id=e.id);
    IF NOT FOUND THEN RETURN NULL; END IF;
    RETURN jsonb_build_object('event',current_row.body,'acked_through',subject.acked_through,'replayed',true);
  END IF;
  IF subject.acked_through+1<>seq OR EXISTS(SELECT 1 FROM @schema@.memory_capture_batches b WHERE b.batch_id=batch)
    OR EXISTS(SELECT 1 FROM @schema@.memory_ingest_receipts WHERE stream_id=stream AND event_id=event_key)
    OR EXISTS(SELECT 1 FROM @schema@.memory_message_receipts r WHERE r.session_id=m->>'session_id' AND r.message_id=m->>'message_id')
    OR EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=event_key)
  THEN RETURN NULL; END IF;
  stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
  INSERT INTO @schema@.memory_raw_events AS e VALUES(event_key,m->>'session_id',m->>'message_id',m->>'text',
    m->>'actor_id',m->>'source',m->>'scope',stamp,
    jsonb_build_object('role','user','message_id',m->>'message_id','capture_batch_id',batch)::text)
    RETURNING to_jsonb(e) INTO inserted_event;
  INSERT INTO @schema@.memory_source_order(event_id) VALUES(event_key);
  INSERT INTO @schema@.memory_message_receipts VALUES(m->>'session_id',m->>'message_id',receipt_fingerprint,event_key);
  INSERT INTO @schema@.memory_ingest_receipts VALUES(stream,seq,event_key,stamp);
  INSERT INTO @schema@.memory_capture_jobs(id,event_id,status,phase,updated_at,available_at,created_at)
    VALUES(event_key,event_key,'waiting_model','extract',stamp,stamp,stamp);
  INSERT INTO @schema@.memory_capture_batches VALUES(batch,stream,m->>'session_id',member_hash,request_hash,'pending',NULL);
  INSERT INTO @schema@.memory_capture_batch_members VALUES(batch,0,event_key);
  INSERT INTO @schema@.memory_private_capture_admissions VALUES(batch,sel,epoch_key,'00000000000000000000000000000000',seq);
  UPDATE @schema@.memory_ingest_streams SET acked_through=seq WHERE stream_id=stream;
  RETURN jsonb_build_object('event',inserted_event,'acked_through',seq,'replayed',false);
END $$;

CREATE FUNCTION @schema@.locked_private_capture_authority(batch text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
  PERFORM 1 FROM @schema@.memory_base_pg_contract b JOIN @schema@.memory_database_clear_state gen USING(singleton)
    WHERE b.singleton=1 AND b.stage='@stage@' AND gen.revision='00000000000000000000000000000000'
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
    FOR SHARE OF b,gen;
  IF NOT FOUND THEN RETURN false; END IF;
  PERFORM 1 FROM @schema@.memory_capture_batches b
    JOIN @schema@.memory_private_capture_admissions a USING(batch_id)
    JOIN @schema@.memory_ingest_streams s ON s.stream_id=b.stream_id AND s.session_id=b.session_id AND s.epoch=a.epoch
    JOIN @schema@.memory_ingest_principal_grants g ON g.stream_id=s.stream_id AND g.epoch=s.epoch
        AND g.producer_id=s.producer_id AND g.session_id=s.session_id AND g.principal_selector=a.selector
    WHERE b.batch_id=batch AND a.generation='00000000000000000000000000000000' AND g.stage='@stage@' AND g.active
    FOR SHARE OF s,g;
  RETURN FOUND;
END $$;
CREATE FUNCTION @schema@.claim_private_capture(batch text,seconds int)
RETURNS TABLE(event jsonb,token text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE member text; lease text; body jsonb;
BEGIN
  IF seconds IS NULL OR seconds NOT BETWEEN 1 AND 3600 OR NOT @schema@.locked_private_capture_authority(batch)
  THEN RETURN; END IF;
  PERFORM 1 FROM @schema@.memory_processing_control c JOIN @schema@.memory_queue_processing_policy p USING(singleton)
  WHERE c.singleton=1 AND c.paused=0 AND p.revision~'^[0-9a-f]{32}$'
    AND p.revision<>'00000000000000000000000000000000'
    AND p.document::jsonb='{"mode":"all","included_session_ids":[],"excluded_session_ids":[],"added_from":null,"added_through":null}'::jsonb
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

CREATE FUNCTION @schema@.finish_empty_private_capture(batch text,member text,owner_token text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE expires text; stamp text;
BEGIN
  IF owner_token IS NULL OR owner_token!~'^[0-9a-f]{32}$'
     OR NOT @schema@.locked_private_capture_authority(batch) THEN RETURN false; END IF;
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
  stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
  UPDATE @schema@.memory_capture_jobs SET status='completed',phase='done',error=NULL,lease_token=NULL,
    lease_until=NULL,updated_at=stamp,available_at=stamp WHERE event_id=member;
  UPDATE @schema@.memory_capture_batches SET state='completed' WHERE batch_id=batch;
  RETURN true;
END $$;
