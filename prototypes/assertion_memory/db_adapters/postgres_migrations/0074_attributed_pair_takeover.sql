-- Take over only a previously claimed attributed pair with one expired owner.
CREATE FUNCTION @schema@.expired_attributed_pair_owner(batch_key text)
RETURNS text LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT min(j.lease_token)
 FROM @schema@.memory_capture_batches b
 JOIN @schema@.memory_private_attributed_batches a USING(batch_id)
 JOIN @schema@.memory_capture_batch_members m USING(batch_id)
 JOIN @schema@.memory_capture_jobs j USING(event_id)
 WHERE b.batch_id=batch_key AND b.state='dispatching'
 HAVING count(*)=2 AND min(m.ordinal)=0 AND max(m.ordinal)=1
    AND count(DISTINCT j.attempts)=1 AND min(j.attempts) BETWEEN 1 AND 2147483646
    AND count(DISTINCT j.lease_token)=1
    AND count(*) FILTER (WHERE j.status='running' AND j.phase='extract'
        AND j.extracted_ids='[]' AND j.lease_token~'^[0-9a-f]{32}$'
        AND j.lease_until::timestamptz<=statement_timestamp()
        AND NOT EXISTS (SELECT FROM @schema@.memory_test_queue_removals r
                        WHERE r.queue_id='source' AND r.item_id=j.event_id))=2
$$;
REVOKE ALL ON FUNCTION @schema@.expired_attributed_pair_owner(text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION @schema@.claim_current_attributed_group(batch_key text,secs int)
RETURNS TABLE(events jsonb,token text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE prior text; replacement text; ids text[]; bodies jsonb; expiry text;
BEGIN
 IF NOT @schema@.current_attributed_group_scope(batch_key) THEN RETURN; END IF;
 IF NOT EXISTS (SELECT FROM @schema@.memory_capture_batches b
                WHERE b.batch_id=batch_key AND b.state='dispatching') THEN
   RETURN QUERY SELECT * FROM @schema@.claim_private_capture_group(batch_key,secs);
   RETURN;
 END IF;
 IF NOT @schema@.private_capture_group_window(batch_key,secs) THEN RETURN; END IF;
 PERFORM 1 FROM @schema@.memory_capture_slots s WHERE s.batch_id=batch_key FOR UPDATE SKIP LOCKED;
 IF NOT FOUND THEN RETURN; END IF;
 PERFORM 1 FROM @schema@.memory_capture_batches b
  WHERE b.batch_id=batch_key AND b.state='dispatching' FOR UPDATE SKIP LOCKED;
 IF NOT FOUND THEN RETURN; END IF;

 SELECT array_agg(member.event_id ORDER BY member.ordinal),jsonb_agg(member.body ORDER BY member.ordinal)
 INTO ids,bodies FROM (
   SELECT m.event_id,m.ordinal,to_jsonb(e) AS body
   FROM @schema@.memory_capture_batch_members m
   JOIN @schema@.memory_capture_jobs j USING(event_id)
   JOIN @schema@.memory_raw_events e ON e.id=m.event_id
   JOIN @schema@.memory_private_capture_admissions a ON a.batch_id=m.batch_id
   JOIN @schema@.memory_capture_batches b ON b.batch_id=m.batch_id
   JOIN @schema@.memory_ingest_receipts r ON r.stream_id=b.stream_id AND r.event_id=e.id
        AND r.delivery_seq=a.delivery_seq+m.ordinal
   WHERE m.batch_id=batch_key
   ORDER BY m.ordinal FOR UPDATE OF j SKIP LOCKED
 ) member;
 IF cardinality(ids) IS DISTINCT FROM 2 THEN RETURN; END IF;
 prior:=@schema@.expired_attributed_pair_owner(batch_key);
 IF prior IS NULL THEN RETURN; END IF;
 replacement:=replace(gen_random_uuid()::text,'-','');
 expiry:=to_char((clock_timestamp()+secs*interval '1 second') AT TIME ZONE 'UTC',
                 'YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
 UPDATE @schema@.memory_capture_jobs j SET lease_token=replacement,lease_until=expiry,attempts=attempts+1
 WHERE j.event_id=ANY(ids) AND j.lease_token=prior;
 RETURN QUERY SELECT bodies,replacement;
END $$;

-- Scoped native attributed candidate: ordinary read only before exact claim.
CREATE OR REPLACE FUNCTION @schema@.next_current_attributed_session(wanted_session text,wanted_scope text)
RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT b.batch_id FROM @schema@.memory_capture_batches b
 JOIN @schema@.memory_capture_batch_members m USING(batch_id)
 JOIN @schema@.memory_raw_events e ON e.id=m.event_id
 JOIN @schema@.memory_capture_jobs j ON j.event_id=e.id
 JOIN @schema@.memory_source_order o ON o.event_id=e.id
 JOIN @schema@.memory_private_attributed_batches a USING(batch_id)
 WHERE b.session_id=wanted_session AND e.scope=wanted_scope AND m.ordinal=0
 AND ((b.state='pending' AND j.status='waiting_model' AND j.attempts=0)
      OR (b.state='dispatching' AND @schema@.expired_attributed_pair_owner(b.batch_id) IS NOT NULL))
 AND b.session_id=e.session_id AND j.available_at::timestamptz<=statement_timestamp()
 AND @schema@.private_attribution_window_allowed(b.batch_id,false)
 ORDER BY o.intake_ordinal,b.batch_id COLLATE "C" LIMIT 1
$$;

CREATE OR REPLACE FUNCTION @schema@.renew_private_capture_group(batch_key text,owner_token text,expected_ids text[],seconds int)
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
   WHERE m.batch_id=batch_key AND j.phase='extract' AND j.status='running' AND (j.attempts=1 OR (j.attempts>1 AND n=2 AND
         EXISTS (SELECT FROM @schema@.memory_private_attributed_batches a WHERE a.batch_id=batch_key)
         AND @schema@.current_attributed_group_scope(batch_key)))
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

