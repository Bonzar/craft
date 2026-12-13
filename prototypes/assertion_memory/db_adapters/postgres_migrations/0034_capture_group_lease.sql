-- One existing capture capacity slot and one owner for a complete raw batch.
CREATE FUNCTION @schema@.private_capture_group_window(batch_key text,seconds int)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF seconds IS NULL OR seconds NOT BETWEEN 1 AND 3600 OR NOT @schema@.locked_private_capture_authority(batch_key)
 THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_processing_control c JOIN @schema@.memory_queue_processing_policy p USING(singleton)
 WHERE c.singleton=1 AND c.paused=0 AND p.revision~'^[0-9a-f]{32}$'
   AND p.revision<>'00000000000000000000000000000000'
   AND @schema@.private_capture_batch_policy_allows(p.document::jsonb,batch_key)
 FOR SHARE OF c,p;
 RETURN FOUND;
END $$;

CREATE FUNCTION @schema@.claim_private_capture_group(batch_key text,seconds int)
RETURNS TABLE(events jsonb,token text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE cap int; owned_slot int; lease text; expiry text; n int; src record; bodies jsonb:='[]'; ordered_ids text[]:='{}';
BEGIN
 IF NOT @schema@.private_capture_group_window(batch_key,seconds) THEN RETURN; END IF;
 SELECT limits.utterances INTO cap FROM @schema@.memory_queue_parallelism limits
 WHERE limits.singleton=1 FOR SHARE;
 IF NOT FOUND OR (SELECT count(*) FROM @schema@.memory_capture_slots)<>4 THEN RETURN; END IF;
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

CREATE FUNCTION @schema@.renew_private_capture_group(batch_key text,owner_token text,expected_ids text[],seconds int)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE expiry text; n int; src record; verified int:=0;
BEGIN
 IF owner_token IS NULL OR owner_token!~'^[0-9a-f]{32}$' OR array_ndims(expected_ids) IS DISTINCT FROM 1
    OR array_lower(expected_ids,1) IS DISTINCT FROM 1 OR cardinality(expected_ids) NOT BETWEEN 2 AND 128
    OR NOT @schema@.private_capture_group_window(batch_key,seconds) THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_capture_slots s WHERE s.batch_id=batch_key FOR UPDATE OF s SKIP LOCKED;
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_capture_batches b WHERE b.batch_id=batch_key AND b.state='dispatching'
 FOR UPDATE OF b SKIP LOCKED;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT count(*) INTO n FROM @schema@.memory_capture_batch_members m WHERE m.batch_id=batch_key;
 IF n<>cardinality(expected_ids) THEN RETURN false; END IF;
 FOR src IN
   SELECT m.ordinal,m.event_id,j.lease_until
   FROM @schema@.memory_capture_batch_members m
   JOIN @schema@.memory_capture_jobs j ON j.event_id=m.event_id
   JOIN @schema@.memory_capture_batches b ON b.batch_id=m.batch_id
   JOIN @schema@.memory_private_capture_admissions a ON a.batch_id=m.batch_id
   JOIN @schema@.memory_ingest_receipts r ON r.stream_id=b.stream_id AND r.event_id=m.event_id
         AND r.delivery_seq=a.delivery_seq+m.ordinal
   WHERE m.batch_id=batch_key AND j.phase='extract' AND j.status='running' AND j.attempts=1
     AND j.lease_token=owner_token AND j.lease_until IS NOT NULL
     AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals x WHERE x.queue_id='source' AND x.item_id=m.event_id)
   ORDER BY m.ordinal FOR UPDATE OF j SKIP LOCKED
 LOOP
   IF src.ordinal<>verified OR src.event_id IS DISTINCT FROM expected_ids[verified+1]
      OR src.lease_until::timestamptz<=clock_timestamp() THEN RETURN false; END IF;
   verified:=verified+1;
 END LOOP;
 IF verified<>n THEN RETURN false; END IF;
 expiry:=to_char((clock_timestamp()+seconds*interval '1 second') AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
 UPDATE @schema@.memory_capture_jobs SET lease_until=expiry WHERE event_id=ANY(expected_ids);
 RETURN true;
END $$;

REVOKE ALL ON FUNCTION @schema@.private_capture_group_window(text,int),
 @schema@.claim_private_capture_group(text,int),
 @schema@.renew_private_capture_group(text,text,text[],int) FROM PUBLIC;
