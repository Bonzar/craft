-- Exact reviewed assistant span corroborated by an independently admitted user span in the same owned group.
CREATE FUNCTION @schema@.apply_confirmed_assistant_group_member(batch text,member text,owner_token text,
 fingerprint_wire text,payload_wire text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE src record; doc jsonb; expected_origin jsonb; basis jsonb; span jsonb; expires text;
 identity text; material text; quote text; pos1 int; pos2 int; stamp text;
 now_at timestamptz; cause_key text; meta jsonb;
 support record; proof jsonb; q jsonb; anchor text; ref text; supporting_span jsonb; expected_pins jsonb;
 support_pos1 int; support_pos2 int; support_quote text;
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
 IF NOT EXISTS(SELECT 1 FROM @schema@.memory_private_attributed_batches WHERE batch_id=batch) THEN RETURN false; END IF;
 SELECT e.*,m.ordinal INTO src FROM @schema@.memory_raw_events e
 JOIN @schema@.memory_capture_batch_members m ON m.event_id=e.id
 WHERE e.id=member AND m.batch_id=batch AND e.metadata::jsonb->>'capture_batch_id'=batch
   AND e.metadata::jsonb->>'message_id'=e.turn_id AND e.metadata::jsonb->>'role'='assistant'
 FOR SHARE OF e;
 IF NOT FOUND THEN RETURN false; END IF;
 meta:=src.metadata::jsonb;
 IF jsonb_typeof(fingerprint_wire::jsonb) IS DISTINCT FROM 'array'
    OR jsonb_array_length(fingerprint_wire::jsonb)<>2 THEN RETURN false; END IF;
 SELECT jsonb_agg(value::jsonb ORDER BY ordinality) INTO proof
 FROM jsonb_array_elements_text(fingerprint_wire::jsonb) WITH ORDINALITY;
 anchor:=proof->0->'source'->>'id';
 ref:=proof->1->'source'->>'id';
 IF anchor IS DISTINCT FROM member OR ref IS NULL OR ref=member THEN RETURN false; END IF;
 SELECT e.* INTO support FROM @schema@.memory_raw_events e
 JOIN @schema@.memory_capture_batch_members m ON m.event_id=e.id
 JOIN @schema@.memory_capture_jobs j ON j.event_id=e.id
 WHERE e.id=ref AND m.batch_id=batch AND m.ordinal<src.ordinal AND e.session_id=src.session_id AND e.scope=src.scope
   AND e.actor<>src.actor AND e.source<>src.source AND e.metadata::jsonb->>'role'='user'
   AND e.metadata::jsonb->>'capture_batch_id'=batch AND e.metadata::jsonb->>'message_id'=e.turn_id
   AND j.status IN ('running','completed')
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals x WHERE x.queue_id='source' AND x.item_id=e.id)
 FOR SHARE OF e;
 IF NOT FOUND THEN RETURN false; END IF;
 supporting_span:=proof->1->'span';
 IF jsonb_typeof(supporting_span) IS DISTINCT FROM 'object'
  OR supporting_span->>'start' IS NULL OR supporting_span->>'start'!~'^[0-9]{1,7}$'
  OR supporting_span->>'end' IS NULL OR supporting_span->>'end'!~'^[0-9]{1,7}$' THEN RETURN false; END IF;
 support_pos1:=(supporting_span->>'start')::int; support_pos2:=(supporting_span->>'end')::int;
 IF support_pos2<=support_pos1 OR support_pos2>char_length(support.prompt) THEN RETURN false; END IF;
 support_quote:=substring(support.prompt FROM support_pos1+1 FOR support_pos2-support_pos1);
 IF proof->1 IS DISTINCT FROM jsonb_build_object('source',to_jsonb(support),
                                                'span',supporting_span,'text',support_quote)
 THEN RETURN false; END IF;
 doc:=payload_wire::jsonb;
 identity:=doc->>'id'; material:=doc->>'text'; basis:=doc->'bases'->0; span:=basis->'span';
 IF identity IS NULL OR identity!~'^thought-[0-9a-f]{32}$' OR material IS NULL OR btrim(material)=''
  OR char_length(material)>6000 OR jsonb_typeof(span) IS DISTINCT FROM 'object'
  OR span->>'start' IS NULL OR span->>'start'!~'^[0-9]{1,7}$'
  OR span->>'end' IS NULL OR span->>'end'!~'^[0-9]{1,7}$' THEN RETURN false; END IF;
 pos1:=(span->>'start')::int; pos2:=(span->>'end')::int;
 IF pos2<=pos1 OR pos2>char_length(src.prompt) THEN RETURN false; END IF;
 quote:=substring(src.prompt FROM pos1+1 FOR pos2-pos1);
 IF material<>quote OR material<>support_quote THEN RETURN false; END IF;
 q:=proof->0;
 IF q IS DISTINCT FROM jsonb_build_object('source',to_jsonb(src)-'ordinal','span',span,'text',quote)
    OR jsonb_typeof(doc->'bases') IS DISTINCT FROM 'array' OR jsonb_array_length(doc->'bases')<>2
 THEN RETURN false; END IF;
 -- Canonical per-pin SHA-256 is prepared and checked against exact JSON text (UTF-8).
 expected_pins:=(SELECT jsonb_agg(jsonb_build_object('event_id',pins.pin->'source'->>'id',
       'span',pins.pin->'span','meaning',pins.pin->>'text','content_hash',
       encode(sha256(convert_to(pins.serialized,'UTF8')),'hex')) ORDER BY pins.n)
    FROM (SELECT wire.value AS serialized,wire.value::jsonb AS pin,wire.ordinality AS n
          FROM jsonb_array_elements_text(fingerprint_wire::jsonb) WITH ORDINALITY wire) pins);
 IF expected_pins IS NULL OR doc->'bases' IS DISTINCT FROM expected_pins THEN RETURN false; END IF;
 expected_origin:=jsonb_build_object('kind','source_interpretation','event_id',member,'actor',src.actor,
       'source',src.source,'session_id',src.session_id,'recorded_at',src.recorded_at,
       'role',meta->>'role','timezone',meta->>'timezone','source_message_at',meta->>'source_message_at',
       'source_message_clock_basis',meta->'source_message_clock_basis');
 IF doc IS DISTINCT FROM jsonb_build_object('id',identity,'version',1,'text',material,'question',NULL,
       'origin',expected_origin,'bases',expected_pins,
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
CREATE OR REPLACE FUNCTION @schema@.publish_private_capture_group(batch_key text,owner_token text,plans jsonb,seconds int)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE raw jsonb; expected_ids text[]; plan record; identity_key text; stamp text;
BEGIN
 IF jsonb_typeof(plans) IS DISTINCT FROM 'array' OR octet_length(plans::text)>2000000
 THEN RETURN false; END IF;
 IF jsonb_array_length(plans) NOT BETWEEN 2 AND 128 THEN RETURN false; END IF;
 FOR raw IN SELECT value FROM jsonb_array_elements(plans) LOOP
   IF raw->>'event_id' IS NULL OR raw->>'event_id'!~'^event-[0-9a-f]{64}$' THEN RETURN false; END IF;
   IF raw IS DISTINCT FROM jsonb_build_object('event_id',raw->>'event_id')
      AND (raw IS DISTINCT FROM jsonb_build_object('event_id',raw->>'event_id',
               'fingerprint',raw->>'fingerprint','payload',raw->>'payload')
           OR raw->>'fingerprint' IS NULL OR raw->>'payload' IS NULL)
   THEN RETURN false; END IF;
 END LOOP;
 SELECT array_agg(value->>'event_id' ORDER BY ordinality) INTO expected_ids
   FROM jsonb_array_elements(plans) WITH ORDINALITY;
 IF NOT @schema@.renew_private_capture_group(batch_key,owner_token,expected_ids,seconds) THEN RETURN false; END IF;

 -- Locks are acquired by version identity, independent of raw member order.
 IF EXISTS(SELECT 1 FROM jsonb_array_elements(plans) WHERE value ? 'payload'
             AND coalesce((value->>'payload')::jsonb->>'id','')!~'^thought-[0-9a-f]{32}$')
 THEN RAISE SQLSTATE 'PZ018'; END IF;
 FOR identity_key IN SELECT DISTINCT ((value->>'payload')::jsonb->>'id') COLLATE "C"
                       FROM jsonb_array_elements(plans) WHERE value ? 'payload' ORDER BY 1 LOOP
    INSERT INTO @schema@.memory_graph_write_identities VALUES(identity_key) ON CONFLICT DO NOTHING;
    PERFORM 1 FROM @schema@.memory_graph_write_identities WHERE thought_id=identity_key FOR UPDATE;
    IF EXISTS(SELECT 1 FROM @schema@.memory_thought_versions WHERE thought_id=identity_key)
    THEN RAISE SQLSTATE 'PZ018'; END IF;
 END LOOP;
 FOR plan IN SELECT value FROM jsonb_array_elements(plans) WITH ORDINALITY ORDER BY ordinality LOOP
    raw:=plan.value;
    IF raw ? 'payload' THEN
      IF EXISTS(SELECT 1 FROM @schema@.memory_private_attributed_batches mb
                JOIN @schema@.memory_capture_batch_members mm USING (batch_id)
                JOIN @schema@.memory_raw_events e ON e.id=mm.event_id
                WHERE mb.batch_id=batch_key AND e.id=raw->>'event_id' AND e.metadata::jsonb->>'role'='assistant') THEN
        IF NOT @schema@.apply_confirmed_assistant_group_member(batch_key,raw->>'event_id',owner_token,
                                                raw->>'fingerprint',raw->>'payload')
        THEN RAISE SQLSTATE 'PZ018'; END IF;
      ELSIF NOT @schema@.apply_capture_group_member(batch_key,raw->>'event_id',owner_token,
                                               raw->>'fingerprint',raw->>'payload')
      THEN RAISE SQLSTATE 'PZ018'; END IF;
    ELSE
      stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
      UPDATE @schema@.memory_capture_jobs SET status='completed',phase='done',error=NULL,
        lease_token=NULL,lease_until=NULL,updated_at=stamp,available_at=stamp
        WHERE event_id=raw->>'event_id' AND status='running' AND phase='extract'
          AND extracted_ids='[]' AND lease_token=owner_token AND lease_until::timestamptz>clock_timestamp();
      IF NOT FOUND THEN RAISE SQLSTATE 'PZ018'; END IF;
    END IF;
 END LOOP;
 UPDATE @schema@.memory_capture_batches SET state='completed' WHERE batch_id=batch_key AND state='dispatching';
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ018'; END IF;
 RETURN true;
EXCEPTION WHEN SQLSTATE 'PZ018' THEN RETURN false;
END $$;

REVOKE ALL ON FUNCTION @schema@.apply_confirmed_assistant_group_member(text,text,text,text,text) FROM PUBLIC;
