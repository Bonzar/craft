-- Isolated TEST review only; this file is deliberately not registered or packaged.
-- Substitute pinned schema/stage/issuer after protected ledger and exact role checks.
ALTER TABLE @schema@.memory_ingest_streams ALTER COLUMN acked_through TYPE bigint,
  ADD CONSTRAINT pg48_ack_canonical CHECK(acked_through BETWEEN 0 AND 9007199254740991);
ALTER TABLE @schema@.memory_ingest_receipts ALTER COLUMN delivery_seq TYPE bigint,
  ADD CONSTRAINT pg48_receipt_canonical CHECK(delivery_seq BETWEEN 1 AND 9007199254740991);
ALTER TABLE @schema@.memory_private_capture_admissions ALTER COLUMN delivery_seq TYPE bigint,
  ADD CONSTRAINT pg48_admission_canonical CHECK(delivery_seq BETWEEN 1 AND 9007199254740991);


CREATE FUNCTION @schema@.admit_private_capture(
 sel text,batch text,stream text,epoch_key text,seq bigint,event_key text,
 member_hash text,request_hash text,message_wire text,receipt_fingerprint text
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE m jsonb; subject record; prior record; current_row record; stamp text; inserted_event jsonb;
BEGIN
  IF sel IS NULL OR sel!~'^[0-9a-f]{64}$' OR batch IS NULL OR batch!~'^[0-9a-f]{64}$'
     OR seq IS NULL OR seq NOT BETWEEN 1 AND 9007199254740991 OR event_key IS NULL OR event_key!~'^event-[0-9a-f]{64}$'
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

CREATE FUNCTION @schema@.admit_private_capture_envelope(
    sel text,batch text,stream_key text,epoch_key text,first_seq bigint,
    member_hash text,request_hash text,members jsonb
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE session_key text; scope_key text; generation_key text; final_seq bigint; member_count int;
        ack bigint; header record; evt record; src record; n int; wire jsonb; stamp text; output jsonb:='[]';
BEGIN
 IF sel IS NULL OR sel!~'^[0-9a-f]{64}$' OR batch IS NULL OR batch!~'^[0-9a-f]{64}$'
    OR member_hash IS NULL OR member_hash!~'^[0-9a-f]{64}$'
    OR request_hash IS NULL OR request_hash!~'^[0-9a-f]{64}$'
    OR first_seq IS NULL OR first_seq NOT BETWEEN 1 AND 9007199254740991
    OR jsonb_typeof(members) IS DISTINCT FROM 'array' THEN RETURN NULL; END IF;
 member_count:=jsonb_array_length(members);
 IF member_count NOT BETWEEN 2 AND 128 OR octet_length(members::text)>2000000
    THEN RETURN NULL; END IF;
 IF first_seq>9007199254740991-(member_count-1) THEN RETURN NULL; END IF;
 final_seq:=first_seq+member_count-1;
 session_key:=members->0->'message'->>'session_id';
 scope_key:=members->0->'message'->>'scope';
 IF session_key IS NULL OR scope_key IS NULL OR
    (SELECT count(DISTINCT item->>'event_id') FROM jsonb_array_elements(members) item)<>member_count OR
    (SELECT count(DISTINCT item->'message'->>'message_id') FROM jsonb_array_elements(members) item)<>member_count OR
    (SELECT sum(char_length(item->'message'->>'text')) FROM jsonb_array_elements(members) item)>256000
 THEN RETURN NULL; END IF;
 FOR wire IN SELECT value FROM jsonb_array_elements(members) LOOP
   IF jsonb_typeof(wire) IS DISTINCT FROM 'object' THEN RETURN NULL; END IF;
   IF wire IS DISTINCT FROM jsonb_build_object('event_id',wire->>'event_id',
        'fingerprint',wire->>'fingerprint','message',wire->'message')
     OR wire->>'event_id' IS NULL OR wire->>'event_id'!~'^event-[0-9a-f]{64}$'
     OR wire->>'fingerprint' IS NULL OR octet_length(wire->>'fingerprint')>2048
     OR jsonb_typeof(wire->'message') IS DISTINCT FROM 'object' THEN RETURN NULL; END IF;
   IF (wire->'message') IS DISTINCT FROM jsonb_build_object(
     'session_id',session_key,'scope',scope_key,'message_id',wire->'message'->>'message_id',
     'actor_id',wire->'message'->>'actor_id','source',wire->'message'->>'source','text',wire->'message'->>'text','role','user')
     OR EXISTS(SELECT 1 FROM jsonb_each_text(wire->'message') WHERE value IS NULL OR btrim(value)='')
     OR wire->'message'->>'source' LIKE 'codex://%'
     OR wire->'message'->>'actor_id' IN ('assistant','tool','system','developer','reasoning')
     OR wire->'message'->>'actor_id' LIKE 'tool:%' THEN RETURN NULL; END IF;
 END LOOP;
 SELECT g.revision INTO generation_key FROM @schema@.memory_base_pg_contract b
   JOIN @schema@.memory_database_clear_state g USING(singleton)
   WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
     AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
     AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
   FOR SHARE OF b,g;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT s.acked_through INTO ack FROM @schema@.memory_ingest_streams s
   JOIN @schema@.memory_ingest_principal_grants g ON g.stream_id=s.stream_id AND g.epoch=s.epoch
        AND g.producer_id=s.producer_id AND g.session_id=s.session_id
   WHERE s.stream_id=stream_key AND s.epoch=epoch_key AND s.session_id=session_key
     AND g.stage='@stage@' AND g.principal_selector=sel AND g.active
   FOR UPDATE OF s FOR SHARE OF g;
 IF NOT FOUND THEN RETURN NULL; END IF;
 INSERT INTO @schema@.memory_capture_session_fences VALUES(session_key) ON CONFLICT DO NOTHING;
 PERFORM 1 FROM @schema@.memory_capture_session_fences WHERE session_id=session_key FOR UPDATE;
 IF EXISTS(SELECT 1 FROM @schema@.memory_capture_batches b WHERE b.batch_id=batch) THEN
   SELECT b.*,a.selector,a.epoch,a.generation,a.delivery_seq INTO header
     FROM @schema@.memory_capture_batches b JOIN @schema@.memory_private_capture_admissions a USING(batch_id)
     WHERE b.batch_id=batch;
   IF NOT FOUND OR header.stream_id<>stream_key OR header.session_id<>session_key OR header.selector<>sel
      OR header.epoch<>epoch_key OR header.generation<>generation_key OR header.delivery_seq<>first_seq
      OR header.member_digest<>member_hash OR header.request_digest<>request_hash OR ack<final_seq
      OR (SELECT count(*) FROM @schema@.memory_capture_batch_members cm WHERE cm.batch_id=batch)<>member_count
   THEN RETURN NULL; END IF;
   FOR src IN SELECT value AS wire,ordinality-1 AS ordinal FROM jsonb_array_elements(members) WITH ORDINALITY LOOP
     wire:=src.wire;
     SELECT to_jsonb(e) AS body INTO evt FROM @schema@.memory_capture_batch_members cm
       JOIN @schema@.memory_raw_events e ON e.id=cm.event_id
       JOIN @schema@.memory_ingest_receipts r ON r.event_id=e.id
       JOIN @schema@.memory_message_receipts mr ON mr.event_id=e.id AND mr.session_id=e.session_id
       WHERE cm.batch_id=batch AND cm.ordinal=src.ordinal AND e.id=wire->>'event_id'
         AND e.turn_id=wire->'message'->>'message_id' AND e.prompt=wire->'message'->>'text'
         AND e.actor=wire->'message'->>'actor_id' AND e.source=wire->'message'->>'source' AND e.scope=scope_key
         AND r.stream_id=stream_key AND r.delivery_seq=first_seq+src.ordinal AND mr.payload=wire->>'fingerprint'
         AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals x WHERE x.queue_id='source' AND x.item_id=e.id);
     IF NOT FOUND THEN RETURN NULL; END IF;
     output:=output||jsonb_build_array(evt.body);
   END LOOP;
   RETURN jsonb_build_object('events',output,'acked_through',ack,'replayed',true);
 END IF;
 IF ack+1<>first_seq THEN RETURN NULL; END IF;
 FOR wire IN SELECT value FROM jsonb_array_elements(members) LOOP
   IF EXISTS(SELECT 1 FROM @schema@.memory_raw_events e WHERE e.id=wire->>'event_id')
      OR EXISTS(SELECT 1 FROM @schema@.memory_message_receipts mr
                  WHERE mr.session_id=session_key AND mr.message_id=wire->'message'->>'message_id')
      OR EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals x
                  WHERE x.queue_id='source' AND x.item_id=wire->>'event_id') THEN RETURN NULL; END IF;
 END LOOP;
 stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
 INSERT INTO @schema@.memory_capture_batches VALUES(batch,stream_key,session_key,member_hash,request_hash,'pending',NULL);
 INSERT INTO @schema@.memory_private_capture_admissions VALUES(batch,sel,epoch_key,generation_key,first_seq);
 FOR src IN SELECT value AS wire,ordinality-1 AS ordinal FROM jsonb_array_elements(members) WITH ORDINALITY LOOP
   wire:=src.wire;
   INSERT INTO @schema@.memory_raw_events AS e VALUES(wire->>'event_id',session_key,wire->'message'->>'message_id',
      wire->'message'->>'text',wire->'message'->>'actor_id',wire->'message'->>'source',scope_key,stamp,
      jsonb_build_object('role','user','message_id',wire->'message'->>'message_id','capture_batch_id',batch)::text)
      RETURNING to_jsonb(e) AS body INTO evt;
   INSERT INTO @schema@.memory_source_order(event_id) VALUES(wire->>'event_id');
   INSERT INTO @schema@.memory_message_receipts VALUES(session_key,wire->'message'->>'message_id',wire->>'fingerprint',wire->>'event_id');
   INSERT INTO @schema@.memory_ingest_receipts VALUES(stream_key,first_seq+src.ordinal,wire->>'event_id',stamp);
   INSERT INTO @schema@.memory_capture_jobs(id,event_id,status,phase,updated_at,available_at,created_at)
      VALUES(wire->>'event_id',wire->>'event_id','waiting_model','extract',stamp,stamp,stamp);
   INSERT INTO @schema@.memory_capture_batch_members VALUES(batch,src.ordinal,wire->>'event_id');
   output:=output||jsonb_build_array(evt.body);
 END LOOP;
 UPDATE @schema@.memory_ingest_streams SET acked_through=final_seq WHERE stream_id=stream_key;
 RETURN jsonb_build_object('events',output,'acked_through',final_seq,'replayed',false);
END $$;

CREATE FUNCTION @schema@.admit_private_attributed_envelope(
    sel text,batch text,stream_key text,epoch_key text,first_seq bigint,
    member_hash text,request_hash text,members jsonb
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE session_key text; scope_key text; generation_key text; final_seq bigint; member_count int;
        ack bigint; header record; evt record; src record; n int; wire jsonb; stamp text; output jsonb:='[]'; metadata jsonb;
BEGIN
 IF sel IS NULL OR sel!~'^[0-9a-f]{64}$' OR batch IS NULL OR batch!~'^[0-9a-f]{64}$'
    OR member_hash IS NULL OR member_hash!~'^[0-9a-f]{64}$'
    OR request_hash IS NULL OR request_hash!~'^[0-9a-f]{64}$'
    OR first_seq IS NULL OR first_seq NOT BETWEEN 1 AND 9007199254740991
    OR jsonb_typeof(members) IS DISTINCT FROM 'array' THEN RETURN NULL; END IF;
 member_count:=jsonb_array_length(members);
 IF member_count NOT BETWEEN 2 AND 128 OR octet_length(members::text)>2000000
    THEN RETURN NULL; END IF;
 IF first_seq>9007199254740991-(member_count-1) THEN RETURN NULL; END IF;
 final_seq:=first_seq+member_count-1;
 session_key:=members->0->'message'->>'session_id';
 scope_key:=members->0->'message'->>'scope';
 IF session_key IS NULL OR scope_key IS NULL OR
    (SELECT count(DISTINCT item->>'event_id') FROM jsonb_array_elements(members) item)<>member_count OR
    (SELECT count(DISTINCT item->'message'->>'message_id') FROM jsonb_array_elements(members) item)<>member_count OR
    (SELECT sum(char_length(item->'message'->>'text')) FROM jsonb_array_elements(members) item)>256000
 THEN RETURN NULL; END IF;
 FOR wire IN SELECT value FROM jsonb_array_elements(members) LOOP
   IF jsonb_typeof(wire) IS DISTINCT FROM 'object' THEN RETURN NULL; END IF;
   IF wire IS DISTINCT FROM jsonb_build_object('event_id',wire->>'event_id',
        'fingerprint',wire->>'fingerprint','message',wire->'message','metadata',wire->'metadata','position',wire->'position')
     OR wire->>'event_id' IS NULL OR wire->>'event_id'!~'^event-[0-9a-f]{64}$'
     OR wire->>'fingerprint' IS NULL OR octet_length(wire->>'fingerprint')>2048
     OR jsonb_typeof(wire->'message') IS DISTINCT FROM 'object'
     OR jsonb_typeof(wire->'metadata') IS DISTINCT FROM 'object'
     OR jsonb_typeof(wire->'position') NOT IN ('null','number')
     OR (wire->>'position' IS NOT NULL AND wire->>'position'!~'^[0-9]{1,18}$')
   THEN RETURN NULL; END IF;
   metadata:=wire->'metadata';
   IF (wire->'message') IS DISTINCT FROM jsonb_build_object(
     'session_id',session_key,'scope',scope_key,'message_id',wire->'message'->>'message_id',
     'actor_id',wire->'message'->>'actor_id','source',wire->'message'->>'source',
     'text',wire->'message'->>'text','role',wire->'message'->>'role')
     OR EXISTS(SELECT 1 FROM jsonb_each_text(wire->'message') WHERE value IS NULL OR btrim(value)='')
     OR wire->'message'->>'role' NOT IN ('user','assistant','tool')
     OR wire->'message'->>'actor_id' IN ('system','developer','reasoning')
     OR (wire->'message'->>'role'='user' AND (wire->'message'->>'actor_id' IN ('assistant','tool')
         OR wire->'message'->>'actor_id' LIKE 'tool:%' OR wire->'message'->>'actor_id' LIKE 'assistant:%'))
     OR (wire->'message'->>'role'='assistant' AND (wire->'message'->>'actor_id' IN ('user','tool')
         OR wire->'message'->>'actor_id' LIKE 'tool:%'))
     OR (wire->'message'->>'role'='tool' AND (wire->'message'->>'actor_id' NOT LIKE 'tool:_%'
         OR wire->'message'->>'source' LIKE 'codex://%'))
     OR metadata->>'role' IS DISTINCT FROM wire->'message'->>'role'
     OR metadata->>'message_id' IS DISTINCT FROM wire->'message'->>'message_id'
     OR metadata->>'capture_batch_id' IS DISTINCT FROM batch
     OR jsonb_typeof(metadata->'source_message_at') IS DISTINCT FROM 'string'
     OR jsonb_typeof(metadata->'source_message_clock_basis') IS DISTINCT FROM 'object'
     OR metadata->'source_message_clock_basis'->>'kind' IS DISTINCT FROM 'producer'
     OR metadata->'source_message_clock_basis'->>'source' IS DISTINCT FROM wire->'message'->>'source'
     OR coalesce(metadata->'source_message_clock_basis'->>'message_id',metadata->>'message_id')<>metadata->>'message_id'
     OR metadata->'source_message_clock_basis'->>'value' IS DISTINCT FROM metadata->>'source_message_at'
     OR metadata-ARRAY['role','message_id','capture_batch_id','source_message_at','source_message_clock_basis','timezone']<>'{}'::jsonb
   THEN RETURN NULL; END IF;
 END LOOP;
 SELECT g.revision INTO generation_key FROM @schema@.memory_base_pg_contract b
   JOIN @schema@.memory_database_clear_state g USING(singleton)
   WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
     AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
     AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
   FOR SHARE OF b,g;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT s.acked_through INTO ack FROM @schema@.memory_ingest_streams s
   JOIN @schema@.memory_ingest_principal_grants g ON g.stream_id=s.stream_id AND g.epoch=s.epoch
        AND g.producer_id=s.producer_id AND g.session_id=s.session_id
   WHERE s.stream_id=stream_key AND s.epoch=epoch_key AND s.session_id=session_key
     AND g.stage='@stage@' AND g.principal_selector=sel AND g.active
   FOR UPDATE OF s FOR SHARE OF g;
 IF NOT FOUND THEN RETURN NULL; END IF;
 FOR wire IN SELECT value FROM jsonb_array_elements(members) LOOP
   PERFORM 1 FROM @schema@.memory_private_attribution_grants g
    WHERE g.stage='@stage@' AND g.principal_selector=sel AND g.stream_id=stream_key AND g.epoch=epoch_key
      AND g.role=wire->'message'->>'role' AND g.actor_id=wire->'message'->>'actor_id'
      AND g.source=wire->'message'->>'source' AND g.active FOR SHARE OF g;
   IF NOT FOUND THEN RETURN NULL; END IF;
 END LOOP;
 IF (SELECT count(wire_value->>'position')-count(DISTINCT wire_value->>'position')
       FROM jsonb_array_elements(members) wire_value)<>0 THEN RETURN NULL; END IF;
 INSERT INTO @schema@.memory_capture_session_fences VALUES(session_key) ON CONFLICT DO NOTHING;
 PERFORM 1 FROM @schema@.memory_capture_session_fences WHERE session_id=session_key FOR UPDATE;
 IF EXISTS(SELECT 1 FROM @schema@.memory_capture_batches b WHERE b.batch_id=batch) THEN
   SELECT b.*,a.selector,a.epoch,a.generation,a.delivery_seq INTO header
     FROM @schema@.memory_capture_batches b JOIN @schema@.memory_private_capture_admissions a USING(batch_id)
     WHERE b.batch_id=batch;
   IF NOT FOUND OR NOT EXISTS(SELECT 1 FROM @schema@.memory_private_attributed_batches t WHERE t.batch_id=batch)
      OR header.stream_id<>stream_key OR header.session_id<>session_key OR header.selector<>sel
      OR header.epoch<>epoch_key OR header.generation<>generation_key OR header.delivery_seq<>first_seq
      OR header.member_digest<>member_hash OR header.request_digest<>request_hash OR ack<final_seq
      OR (SELECT count(*) FROM @schema@.memory_capture_batch_members cm WHERE cm.batch_id=batch)<>member_count
   THEN RETURN NULL; END IF;
   FOR src IN SELECT value AS wire,ordinality-1 AS ordinal FROM jsonb_array_elements(members) WITH ORDINALITY LOOP
     wire:=src.wire;
     SELECT to_jsonb(e) AS body INTO evt FROM @schema@.memory_capture_batch_members cm
       JOIN @schema@.memory_raw_events e ON e.id=cm.event_id
       JOIN @schema@.memory_ingest_receipts r ON r.event_id=e.id
       JOIN @schema@.memory_message_receipts mr ON mr.event_id=e.id AND mr.session_id=e.session_id
       LEFT JOIN @schema@.memory_private_producer_positions pos ON pos.event_id=e.id
       WHERE pos.position IS NOT DISTINCT FROM (wire->>'position')::bigint
         AND e.metadata::jsonb=wire->'metadata' AND cm.batch_id=batch AND cm.ordinal=src.ordinal AND e.id=wire->>'event_id'
         AND e.turn_id=wire->'message'->>'message_id' AND e.prompt=wire->'message'->>'text'
         AND e.actor=wire->'message'->>'actor_id' AND e.source=wire->'message'->>'source' AND e.scope=scope_key
         AND r.stream_id=stream_key AND r.delivery_seq=first_seq+src.ordinal AND mr.payload=wire->>'fingerprint'
         AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals x WHERE x.queue_id='source' AND x.item_id=e.id);
     IF NOT FOUND THEN RETURN NULL; END IF;
     output:=output||jsonb_build_array(evt.body);
   END LOOP;
   RETURN jsonb_build_object('events',output,'acked_through',ack,'replayed',true);
 END IF;
 IF ack+1<>first_seq THEN RETURN NULL; END IF;
 FOR wire IN SELECT value FROM jsonb_array_elements(members) LOOP
   IF EXISTS(SELECT 1 FROM @schema@.memory_raw_events e WHERE e.id=wire->>'event_id')
      OR EXISTS(SELECT 1 FROM @schema@.memory_message_receipts mr
                  WHERE mr.session_id=session_key AND mr.message_id=wire->'message'->>'message_id')
      OR EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals x
                  WHERE x.queue_id='source' AND x.item_id=wire->>'event_id')
      OR EXISTS(SELECT 1 FROM @schema@.memory_private_producer_positions pos
                    WHERE pos.session_id=session_key AND pos.position=(wire->>'position')::bigint) THEN RETURN NULL; END IF;
 END LOOP;
 stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
 INSERT INTO @schema@.memory_capture_batches VALUES(batch,stream_key,session_key,member_hash,request_hash,'pending',NULL);
 INSERT INTO @schema@.memory_private_capture_admissions VALUES(batch,sel,epoch_key,generation_key,first_seq);
 INSERT INTO @schema@.memory_private_attributed_batches VALUES(batch);
 FOR src IN SELECT value AS wire,ordinality-1 AS ordinal FROM jsonb_array_elements(members) WITH ORDINALITY LOOP
   wire:=src.wire;
   INSERT INTO @schema@.memory_raw_events AS e VALUES(wire->>'event_id',session_key,wire->'message'->>'message_id',
      wire->'message'->>'text',wire->'message'->>'actor_id',wire->'message'->>'source',scope_key,stamp,
      (wire->'metadata')::text)
      RETURNING to_jsonb(e) AS body INTO evt;
   INSERT INTO @schema@.memory_source_order(event_id) VALUES(wire->>'event_id');
   IF wire->>'position' IS NOT NULL THEN
      INSERT INTO @schema@.memory_private_producer_positions VALUES(wire->>'event_id',session_key,(wire->>'position')::bigint);
   END IF;
   INSERT INTO @schema@.memory_message_receipts VALUES(session_key,wire->'message'->>'message_id',wire->>'fingerprint',wire->>'event_id');
   INSERT INTO @schema@.memory_ingest_receipts VALUES(stream_key,first_seq+src.ordinal,wire->>'event_id',stamp);
   INSERT INTO @schema@.memory_capture_jobs(id,event_id,status,phase,updated_at,available_at,created_at)
      VALUES(wire->>'event_id',wire->>'event_id','waiting_origin','extract',stamp,stamp,stamp);
   INSERT INTO @schema@.memory_capture_batch_members VALUES(batch,src.ordinal,wire->>'event_id');
   output:=output||jsonb_build_array(evt.body);
 END LOOP;
 UPDATE @schema@.memory_ingest_streams SET acked_through=final_seq WHERE stream_id=stream_key;
 RETURN jsonb_build_object('events',output,'acked_through',final_seq,'replayed',false);
END $$;

CREATE FUNCTION @schema@.admit_private_routable_attributed_envelope(
 sel text,batch text,stream_key text,epoch_key text,first_seq bigint,member_hash text,request_hash text,members jsonb)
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

REVOKE ALL ON FUNCTION @schema@.admit_private_capture(text,text,text,text,bigint,text,text,text,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION @schema@.admit_private_capture(text,text,text,text,bigint,text,text,text,text,text) TO @issuer@;

REVOKE ALL ON FUNCTION @schema@.admit_private_capture_envelope(text,text,text,text,bigint,text,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION @schema@.admit_private_capture_envelope(text,text,text,text,bigint,text,text,jsonb) TO @issuer@;

REVOKE ALL ON FUNCTION @schema@.admit_private_attributed_envelope(text,text,text,text,bigint,text,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION @schema@.admit_private_attributed_envelope(text,text,text,text,bigint,text,text,jsonb) TO @issuer@;

REVOKE ALL ON FUNCTION @schema@.admit_private_routable_attributed_envelope(text,text,text,text,bigint,text,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION @schema@.admit_private_routable_attributed_envelope(text,text,text,text,bigint,text,text,jsonb) TO @issuer@;
