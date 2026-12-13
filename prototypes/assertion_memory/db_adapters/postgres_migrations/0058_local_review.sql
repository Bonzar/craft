-- Current stock semantic worker slice: one isolated owner-admitted raw source,
-- exact native claim/durable no-thought finish, with a final same-session fence.
CREATE FUNCTION @schema@.current_empty_source_scope(batch_key text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE wanted text; target_event text;
BEGIN
 IF NOT @schema@.locked_private_capture_authority(batch_key) THEN RETURN false; END IF;
 SELECT b.session_id,m.event_id INTO wanted,target_event
 FROM @schema@.memory_capture_batches b JOIN @schema@.memory_capture_batch_members m USING(batch_id)
 WHERE b.batch_id=batch_key AND m.ordinal=0 AND NOT EXISTS(
   SELECT 1 FROM @schema@.memory_capture_batch_members more WHERE more.batch_id=b.batch_id AND more.ordinal<>0);
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_capture_session_fences WHERE session_id=wanted FOR SHARE;
 IF NOT FOUND THEN RETURN false; END IF;
 RETURN NOT EXISTS(SELECT 1 FROM @schema@.memory_raw_events e WHERE e.session_id=wanted AND e.id<>target_event)
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_private_capture_thoughts t WHERE t.event_id=target_event);
END $$;
REVOKE ALL ON FUNCTION @schema@.current_empty_source_scope(text) FROM PUBLIC;

CREATE FUNCTION @schema@.claim_current_empty_source(batch_key text,secs int)
RETURNS TABLE(event jsonb,token text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF NOT @schema@.current_empty_source_scope(batch_key) THEN RETURN; END IF;
 RETURN QUERY SELECT * FROM @schema@.claim_private_capture(batch_key,secs);
END $$;
REVOKE ALL ON FUNCTION @schema@.claim_current_empty_source(text,int) FROM PUBLIC;

CREATE FUNCTION @schema@.finish_current_empty_source(batch_key text,event_key text,lease text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF NOT @schema@.current_empty_source_scope(batch_key) THEN RETURN false; END IF;
 -- Consume capacity only if the stock exact-lease completion succeeds.
 PERFORM 1 FROM @schema@.memory_capture_slots s WHERE s.batch_id=batch_key FOR UPDATE OF s SKIP LOCKED;
 IF NOT FOUND OR NOT @schema@.finish_empty_private_capture(batch_key,event_key,lease) THEN RETURN false; END IF;
 UPDATE @schema@.memory_capture_slots SET batch_id=NULL WHERE batch_id=batch_key;
 RETURN true;
END $$;
REVOKE ALL ON FUNCTION @schema@.finish_current_empty_source(text,text,text) FROM PUBLIC;
