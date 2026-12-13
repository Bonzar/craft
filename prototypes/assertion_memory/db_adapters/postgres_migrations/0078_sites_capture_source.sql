-- Preserve producer context in typed metadata. Existing routine ACL and scope fences are retained.
CREATE OR REPLACE FUNCTION @schema@.admit_current_attributed_variable_held(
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
 IF member_count NOT BETWEEN 1 AND 128 OR octet_length(members::text)>2000000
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
     OR (NOT (stream_key LIKE 'sites-%' AND NOT (metadata ? 'source_message_at')
                  AND NOT (metadata ? 'source_message_clock_basis')) AND (
         jsonb_typeof(metadata->'source_message_at') IS DISTINCT FROM 'string'
     OR jsonb_typeof(metadata->'source_message_clock_basis') IS DISTINCT FROM 'object'
     OR metadata->'source_message_clock_basis'->>'kind' IS DISTINCT FROM 'producer'
     OR metadata->'source_message_clock_basis'->>'source' IS DISTINCT FROM wire->'message'->>'source'
     OR coalesce(metadata->'source_message_clock_basis'->>'message_id',metadata->>'message_id')<>metadata->>'message_id'
     OR metadata->'source_message_clock_basis'->>'value' IS DISTINCT FROM metadata->>'source_message_at'))
     OR (metadata ? 'source_context' AND (
          jsonb_typeof(metadata->'source_context') IS DISTINCT FROM 'object'
          OR metadata->'source_context' = '{}'::jsonb
          OR (metadata->'source_context')-ARRAY['session_start','image_caption'] <> '{}'::jsonb
          OR (metadata->'source_context' ? 'image_caption' AND
             (jsonb_typeof(metadata->'source_context'->'image_caption') IS DISTINCT FROM 'string'
              OR char_length(metadata->'source_context'->>'image_caption') NOT BETWEEN 1 AND 4096))
          OR (metadata->'source_context' ? 'session_start' AND
              jsonb_typeof(metadata->'source_context'->'session_start') IS DISTINCT FROM 'object')))
     OR metadata-ARRAY['role','message_id','capture_batch_id','source_message_at','source_message_clock_basis','timezone','source_context']<>'{}'::jsonb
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
     AND (stream_key NOT LIKE 'sites-%' OR s.producer_id='base-sites-internal')
   FOR UPDATE OF s FOR SHARE OF g;
 IF NOT FOUND THEN RETURN NULL; END IF;
 PERFORM 1 FROM @schema@.memory_review_single_lane lane
 WHERE (lane.selector,lane.session_id,lane.scope)=(sel,session_key,scope_key) FOR SHARE OF lane;
 IF NOT FOUND THEN RETURN NULL; END IF;
 FOR wire IN SELECT value FROM jsonb_array_elements(members) LOOP
   PERFORM 1 FROM @schema@.memory_private_attribution_grants g
    WHERE g.stage='@stage@' AND g.principal_selector=sel AND g.stream_id=stream_key AND g.epoch=epoch_key
      AND g.role=wire->'message'->>'role' AND g.actor_id=wire->'message'->>'actor_id'
      AND g.source=wire->'message'->>'source' AND g.active FOR SHARE OF g;
   IF NOT FOUND THEN RETURN NULL; END IF;
 END LOOP;
 IF EXISTS(SELECT 1 FROM (
     SELECT pos,lag(pos) OVER (ORDER BY ordinal) AS prior
     FROM (SELECT (value->>'position')::bigint AS pos,ordinality AS ordinal
           FROM jsonb_array_elements(members) WITH ORDINALITY
           WHERE value->>'position' IS NOT NULL) positioned
   ) chronological WHERE pos<=prior) THEN RETURN NULL; END IF;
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

-- Issuer-only single-message Sites transport. Existing protected provisioning
-- binds one server-owned stream to the authorized Sites scope and attribution.
CREATE FUNCTION @schema@.admit_sites_single(sel text, batch_key text, member_hash text,
                                           request_hash text, member jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE sid text:=member->'message'->>'session_id'; scope_key text:=member->'message'->>'scope';
 stream_row record; seq_key bigint; admitted jsonb; job jsonb;
BEGIN
 IF inet_server_addr() IS NOT NULL OR '@stage@'<>'test'
    OR jsonb_typeof(member) IS DISTINCT FROM 'object' THEN RETURN NULL; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE b.singleton=1 AND b.stage='test' AND g.revision='00000000000000000000000000000000'
   AND NOT EXISTS(SELECT FROM @schema@.memory_database_clear_cutover)
   AND NOT EXISTS(SELECT FROM @schema@.memory_database_clear_replay_fence) FOR SHARE OF b,g;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT s.stream_id,s.epoch,s.acked_through INTO stream_row
 FROM @schema@.memory_ingest_streams s
 JOIN @schema@.memory_ingest_principal_grants g
  ON (g.stream_id,g.epoch,g.producer_id,g.session_id)=(s.stream_id,s.epoch,s.producer_id,s.session_id)
 JOIN @schema@.memory_review_single_lane lane ON (lane.selector,lane.session_id,lane.scope)=(sel,sid,scope_key)
 WHERE g.stage='test' AND g.active AND g.principal_selector=sel AND s.session_id=sid
   AND s.producer_id='base-sites-internal' AND s.stream_id='sites-'||encode(sha256(
       convert_to(jsonb_build_array(sel,sid,scope_key)::text,'UTF8')),'hex')
 FOR UPDATE OF s FOR SHARE OF g,lane;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT a.delivery_seq INTO seq_key FROM @schema@.memory_private_capture_admissions a
 WHERE a.batch_id=batch_key;
 admitted:=@schema@.admit_current_attributed_variable_held(sel,batch_key,stream_row.stream_id,stream_row.epoch,
   coalesce(seq_key,stream_row.acked_through+1),member_hash,request_hash,jsonb_build_array(member));
 IF admitted IS NULL THEN RETURN NULL; END IF;
 SELECT jsonb_build_object('id',j.id,'event_id',j.event_id,'status',j.status,'phase',j.phase,
   'attempts',j.attempts,'error',j.error,'updated_at',j.updated_at,'available_at',j.available_at,
   'extracted_count',jsonb_array_length(j.extracted_ids::jsonb),
   'review_count',0) INTO STRICT job
 FROM @schema@.memory_capture_jobs j WHERE j.event_id=admitted->'events'->0->>'id';
 RETURN admitted||jsonb_build_object('job',job);
END $$;
REVOKE ALL ON FUNCTION @schema@.admit_sites_single(text,text,text,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION @schema@.admit_sites_single(text,text,text,text,jsonb) TO @issuer@;

CREATE FUNCTION @schema@.read_sites_source(selectors text[], source_id text)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT to_jsonb(e) FROM @schema@.memory_raw_events e
 JOIN @schema@.memory_scoped_query_grants p ON (p.session_id,p.scope)=(e.session_id,e.scope)
 JOIN @schema@.memory_base_pg_contract b ON b.singleton=1 AND b.stage=p.stage
 JOIN @schema@.memory_database_clear_state g ON g.singleton=b.singleton
 WHERE inet_server_addr() IS NULL AND '@stage@'='test' AND p.stage='test' AND p.active
 AND cardinality(selectors) BETWEEN 1 AND 512 AND p.selector=ANY(selectors)
 AND e.id=source_id AND source_id~'^event-[a-f0-9]{64}$'
 AND g.revision='00000000000000000000000000000000'
 AND NOT EXISTS(SELECT FROM @schema@.memory_database_clear_cutover)
 AND NOT EXISTS(SELECT FROM @schema@.memory_database_clear_replay_fence)
 AND NOT EXISTS(SELECT FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=e.id)
$$;
REVOKE ALL ON FUNCTION @schema@.read_sites_source(text[],text) FROM PUBLIC;
