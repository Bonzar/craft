-- Complete bounded capture intake. This operation is not granted to a running
-- service until group claim and atomic publication are available there.
CREATE FUNCTION @schema@.admit_private_capture_envelope(
    sel text,batch text,stream_key text,epoch_key text,first_seq int,
    member_hash text,request_hash text,members jsonb
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE session_key text; scope_key text; generation_key text; final_seq int; member_count int;
        ack int; header record; evt record; src record; n int; wire jsonb; stamp text; output jsonb:='[]';
BEGIN
 IF sel IS NULL OR sel!~'^[0-9a-f]{64}$' OR batch IS NULL OR batch!~'^[0-9a-f]{64}$'
    OR member_hash IS NULL OR member_hash!~'^[0-9a-f]{64}$'
    OR request_hash IS NULL OR request_hash!~'^[0-9a-f]{64}$'
    OR first_seq IS NULL OR first_seq NOT BETWEEN 1 AND 2147483520
    OR jsonb_typeof(members) IS DISTINCT FROM 'array' THEN RETURN NULL; END IF;
 member_count:=jsonb_array_length(members);
 IF member_count NOT BETWEEN 2 AND 128 OR octet_length(members::text)>2000000
    THEN RETURN NULL; END IF;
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
REVOKE ALL ON FUNCTION @schema@.admit_private_capture_envelope(text,text,text,text,int,text,text,jsonb) FROM PUBLIC;
