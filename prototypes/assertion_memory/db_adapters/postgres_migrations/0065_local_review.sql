-- Exact independently checked current REPEAT: add provenance, never change head.
CREATE FUNCTION @schema@.publish_current_repeat(batch_key text,owner text,expected text,pinned_wire text,proof text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE old jsonb; k text; frozen record; event_key text; span jsonb;
 expected_pin jsonb; pinned jsonb; start_at int; end_at int; source_text text; ts text;
BEGIN
 IF owner IS NULL OR owner!~'^[a-f0-9]{32}$'
  OR greatest(octet_length(expected),octet_length(pinned_wire),octet_length(proof))>300000
  OR NOT @schema@.private_capture_group_window(batch_key,120) THEN RETURN false; END IF;
 old:=expected::jsonb; k:=old->>'id';
 IF k IS NULL OR k!~'^thought-[a-f0-9]{32}$' THEN RETURN false; END IF;
 SELECT * INTO frozen FROM @schema@.freeze_current_update(batch_key,k);
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_capture_slots WHERE batch_id=batch_key FOR UPDATE SKIP LOCKED;
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_capture_batches b WHERE b.batch_id=batch_key AND b.state='dispatching' FOR UPDATE OF b;
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_graph_write_identities h WHERE h.thought_id=k FOR UPDATE OF h;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT * INTO frozen FROM @schema@.freeze_current_update(batch_key,k);
 IF NOT FOUND OR frozen.prior IS DISTINCT FROM expected THEN RETURN false; END IF;
 event_key:=frozen.event->>'id';
 PERFORM 1 FROM @schema@.memory_capture_jobs j WHERE j.event_id=event_key AND j.status='running'
    AND j.phase='extract' AND j.lease_token=owner AND j.lease_until::timestamptz>clock_timestamp()
    AND j.extracted_ids='[]' FOR UPDATE OF j;
 IF NOT FOUND THEN RETURN false; END IF;
 pinned:=pinned_wire::jsonb; span:=pinned->'span';source_text:=frozen.event->>'prompt';
 IF jsonb_typeof(span) IS DISTINCT FROM 'object' OR coalesce(span->>'start','')!~'^[0-9]{1,7}$'
 OR coalesce(span->>'end','')!~'^[0-9]{1,7}$' THEN RETURN false; END IF;
 start_at:=(span->>'start')::int;end_at:=(span->>'end')::int;
 IF start_at>=end_at OR end_at>char_length(source_text) THEN RETURN false; END IF;
 source_text:=substring(source_text FROM start_at+1 FOR end_at-start_at);
 IF source_text IS DISTINCT FROM old->>'text'
 OR proof::jsonb IS DISTINCT FROM jsonb_build_object('source',frozen.event,'span',span,'text',source_text)
 THEN RETURN false; END IF;
 expected_pin:=jsonb_build_object('event_id',event_key,'span',span,'meaning',source_text,
            'content_hash',encode(sha256(convert_to(proof,'UTF8')),'hex'));
 IF pinned IS DISTINCT FROM expected_pin THEN RETURN false; END IF;
 INSERT INTO @schema@.memory_thought_repeat_sources(thought_id,thought_version,event_id,span_start,span_end,basis)
 VALUES(k,1,event_key,start_at,end_at,pinned_wire);
 ts:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
 UPDATE @schema@.memory_capture_jobs j SET status='completed',phase='done',error=NULL,lease_token=NULL,lease_until=NULL,
   updated_at=ts,available_at=ts,extracted_ids=jsonb_build_array(k)::text WHERE j.event_id=event_key AND j.lease_token=owner
   AND j.lease_until::timestamptz>clock_timestamp();
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ065'; END IF;
 UPDATE @schema@.memory_capture_batches SET state='completed' WHERE batch_id=batch_key AND state='dispatching';
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ065'; END IF;
 RETURN true;
EXCEPTION WHEN SQLSTATE 'PZ065' THEN RETURN false;
END $$;
REVOKE ALL ON FUNCTION @schema@.publish_current_repeat(text,text,text,text,text) FROM PUBLIC;
