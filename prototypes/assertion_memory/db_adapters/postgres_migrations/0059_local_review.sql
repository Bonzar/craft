-- Restricted independent direct-source NEW; no grouping or launcher binding.
CREATE FUNCTION @schema@.claim_current_new_source(batch_key text,secs int)
RETURNS TABLE(event jsonb,token text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE old_state text; expired_id text;
BEGIN
 IF NOT @schema@.current_empty_source_scope(batch_key)
 OR NOT @schema@.private_capture_group_window(batch_key,secs) THEN RETURN; END IF;
 SELECT state INTO old_state FROM @schema@.memory_capture_batches WHERE batch_id=batch_key;
 IF old_state='dispatching' THEN
  PERFORM 1 FROM @schema@.memory_capture_slots WHERE batch_id=batch_key FOR UPDATE SKIP LOCKED;
  IF NOT FOUND THEN RETURN; END IF;
  PERFORM 1 FROM @schema@.memory_capture_batches WHERE batch_id=batch_key AND state='dispatching' FOR UPDATE SKIP LOCKED;
  IF NOT FOUND THEN RETURN; END IF;
  SELECT j.id INTO expired_id FROM @schema@.memory_capture_batch_members m
   JOIN @schema@.memory_capture_jobs j USING(event_id)
   WHERE m.batch_id=batch_key AND m.ordinal=0 AND j.status='running' AND j.phase='extract'
     AND j.lease_token IS NOT NULL AND j.lease_until::timestamptz<=clock_timestamp()
     AND j.extracted_ids='[]' AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals x
       WHERE x.queue_id='source' AND x.item_id=m.event_id)
   FOR UPDATE OF j SKIP LOCKED;
  IF NOT FOUND THEN RETURN; END IF;
  UPDATE @schema@.memory_capture_jobs SET status='waiting_model',lease_token=NULL,lease_until=NULL WHERE id=expired_id;
  UPDATE @schema@.memory_capture_batches SET state='pending' WHERE batch_id=batch_key;
  UPDATE @schema@.memory_capture_slots SET batch_id=NULL WHERE batch_id=batch_key;
 ELSIF old_state IS DISTINCT FROM 'pending' THEN RETURN;
 END IF;
 RETURN QUERY SELECT * FROM @schema@.claim_private_capture(batch_key,secs);
END $$;
REVOKE ALL ON FUNCTION @schema@.claim_current_new_source(text,int) FROM PUBLIC;

CREATE FUNCTION @schema@.publish_current_new_source(batch_key text,event_key text,lease text,fingerprint text,payload text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF NOT @schema@.current_empty_source_scope(batch_key) THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_capture_slots WHERE batch_id=batch_key FOR UPDATE SKIP LOCKED;
 IF NOT FOUND THEN RETURN false; END IF;
 RETURN @schema@.publish_private_capture_thought(batch_key,event_key,lease,fingerprint,payload);
END $$;
REVOKE ALL ON FUNCTION @schema@.publish_current_new_source(text,text,text,text,text) FROM PUBLIC;
