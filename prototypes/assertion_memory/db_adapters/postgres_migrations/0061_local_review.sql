-- Bounded current ordinary NEW group, exact source/session authority.
CREATE FUNCTION @schema@.current_group_scope(batch_key text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE sid text; wanted_scope text; n int; producer_selector text;
BEGIN
 IF NOT @schema@.locked_private_capture_authority(batch_key) THEN RETURN false; END IF;
 SELECT b.session_id,e.scope,a.selector INTO sid,wanted_scope,producer_selector
 FROM @schema@.memory_capture_batches b JOIN @schema@.memory_private_capture_admissions a USING(batch_id)
 JOIN @schema@.memory_capture_batch_members m USING(batch_id) JOIN @schema@.memory_raw_events e ON e.id=m.event_id
 WHERE b.batch_id=batch_key AND m.ordinal=0;
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_capture_session_fences WHERE session_id=sid FOR SHARE;
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_review_single_lane w
   WHERE (w.selector,w.session_id,w.scope)=(producer_selector,sid,wanted_scope) FOR SHARE;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT count(*) INTO n FROM @schema@.memory_capture_batch_members m WHERE m.batch_id=batch_key;
 RETURN n BETWEEN 2 AND 128 AND NOT EXISTS(
   SELECT 1 FROM @schema@.memory_raw_events e WHERE e.session_id=sid AND NOT EXISTS(
       SELECT 1 FROM @schema@.memory_capture_batch_members m WHERE m.batch_id=batch_key AND m.event_id=e.id))
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_capture_batch_members m JOIN @schema@.memory_raw_events e ON e.id=m.event_id
       WHERE m.batch_id=batch_key AND (e.session_id<>sid OR e.scope<>wanted_scope OR
        e.source LIKE 'codex://%' OR e.metadata::jsonb IS DISTINCT FROM
                jsonb_build_object('role','user','message_id',e.turn_id,'capture_batch_id',batch_key)));
END $$;
REVOKE ALL ON FUNCTION @schema@.current_group_scope(text) FROM PUBLIC;

CREATE FUNCTION @schema@.claim_current_group(batch_key text,secs int)
RETURNS TABLE(events jsonb,token text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF NOT @schema@.current_group_scope(batch_key) THEN RETURN; END IF;
 RETURN QUERY SELECT * FROM @schema@.claim_private_capture_group(batch_key,secs);
END $$;
REVOKE ALL ON FUNCTION @schema@.claim_current_group(text,int) FROM PUBLIC;

CREATE FUNCTION @schema@.commit_current_group(batch_key text,token text,plans jsonb,secs int)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF NOT @schema@.current_group_scope(batch_key) THEN RETURN false; END IF;
 RETURN @schema@.publish_private_capture_group(batch_key,token,plans,secs);
END $$;
REVOKE ALL ON FUNCTION @schema@.commit_current_group(text,text,jsonb,int) FROM PUBLIC;

CREATE FUNCTION @schema@.block_current_group(batch_key text,token text,ids text[],reason text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF reason NOT IN ('batch_semantic_no_unsupported','batch_semantic_no_unresolved',
                   'batch_semantic_no_citation_missing','batch_semantic_no_does_not_cover',
                   'batch_semantic_no_existing_covers','batch_publish_drift_scope_or_material')
 OR NOT @schema@.current_group_scope(batch_key)
 OR NOT @schema@.renew_private_capture_group(batch_key,token,ids,120)
 THEN RETURN false; END IF;
 UPDATE @schema@.memory_capture_jobs j SET status='failed',error='Atomic source batch requires manual review',
  lease_token=NULL,lease_until=NULL WHERE j.event_id=ANY(ids) AND j.lease_token=token;
 UPDATE @schema@.memory_capture_batches SET state='blocked',error_code=reason WHERE batch_id=batch_key;
 UPDATE @schema@.memory_capture_slots SET batch_id=NULL WHERE batch_id=batch_key;
 RETURN true;
END $$;
REVOKE ALL ON FUNCTION @schema@.block_current_group(text,text,text[],text) FROM PUBLIC;
