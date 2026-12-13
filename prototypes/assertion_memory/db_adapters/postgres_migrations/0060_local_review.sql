-- Only explicit single-member TEST replay-safe inference lanes can be scheduled.
CREATE TABLE @schema@.memory_review_single_lane(
 selector text NOT NULL CHECK(selector~'^[0-9a-f]{64}$'), session_id text NOT NULL, scope text NOT NULL,
 PRIMARY KEY(selector,session_id,scope)
);
CREATE TABLE @schema@.memory_review_single_lease(
 batch_id text PRIMARY KEY REFERENCES @schema@.memory_capture_batches(batch_id),
 token text NOT NULL CHECK(token~'^[0-9a-f]{32}$')
);
REVOKE ALL ON @schema@.memory_review_single_lane,@schema@.memory_review_single_lease FROM PUBLIC;

CREATE FUNCTION @schema@.review_single_eligible(batch_key text) RETURNS boolean
LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT EXISTS(
 SELECT 1 FROM @schema@.memory_capture_batches b
 JOIN @schema@.memory_private_capture_admissions a USING(batch_id)
 JOIN @schema@.memory_capture_batch_members m USING(batch_id)
 JOIN @schema@.memory_raw_events e ON e.id=m.event_id
 JOIN @schema@.memory_review_single_lane w ON (w.selector,w.session_id,w.scope)=(a.selector,e.session_id,e.scope)
 JOIN @schema@.memory_capture_jobs j ON j.event_id=e.id
 LEFT JOIN @schema@.memory_review_single_lease held USING(batch_id)
 WHERE b.batch_id=batch_key AND m.ordinal=0
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_capture_batch_members more WHERE more.batch_id=b.batch_id AND more.ordinal<>0)
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_raw_events more WHERE more.session_id=e.session_id AND more.id<>e.id)
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals x WHERE x.queue_id='source' AND x.item_id=e.id)
 AND ((b.state='pending' AND j.status='waiting_model' AND j.lease_token IS NULL AND held.token IS NULL)
 OR (b.state='dispatching' AND j.status='running' AND held.token=j.lease_token AND j.lease_until::timestamptz<=clock_timestamp()))
 );
$$;
REVOKE ALL ON FUNCTION @schema@.review_single_eligible(text) FROM PUBLIC;

CREATE FUNCTION @schema@.next_review_single_source() RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT m.batch_id FROM @schema@.memory_capture_batch_members m
 JOIN @schema@.memory_source_order o USING(event_id)
 JOIN @schema@.memory_capture_batches b USING(batch_id)
 JOIN @schema@.memory_private_capture_admissions a USING(batch_id)
 JOIN @schema@.memory_ingest_streams s ON s.stream_id=b.stream_id AND s.session_id=b.session_id AND s.epoch=a.epoch
 JOIN @schema@.memory_ingest_principal_grants g ON (g.stream_id,g.epoch,g.producer_id,g.session_id,g.principal_selector)=(s.stream_id,s.epoch,s.producer_id,s.session_id,a.selector)
 JOIN @schema@.memory_base_pg_contract c ON c.singleton=1 AND c.stage='test' AND g.stage=c.stage AND g.active
 JOIN @schema@.memory_database_clear_state st USING(singleton)
 JOIN @schema@.memory_processing_control ctl USING(singleton)
 JOIN @schema@.memory_queue_processing_policy p USING(singleton)
 WHERE m.ordinal=0 AND ctl.paused=0 AND st.revision=a.generation AND st.revision='00000000000000000000000000000000'
 AND @schema@.private_capture_batch_policy_allows(p.document::jsonb,b.batch_id)
 AND @schema@.review_single_eligible(b.batch_id)
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
 ORDER BY o.intake_ordinal,m.batch_id COLLATE "C" LIMIT 1
$$;
REVOKE ALL ON FUNCTION @schema@.next_review_single_source() FROM PUBLIC;

CREATE FUNCTION @schema@.claim_review_single_source(batch_key text,secs int)
RETURNS TABLE(event jsonb,token text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE taken record;
BEGIN
 IF NOT @schema@.review_single_eligible(batch_key) THEN RETURN; END IF;
 IF EXISTS(SELECT 1 FROM @schema@.memory_review_single_lease h WHERE h.batch_id=batch_key) THEN
   PERFORM 1 FROM @schema@.memory_capture_slots s WHERE s.batch_id=batch_key FOR UPDATE OF s SKIP LOCKED;
   IF NOT FOUND OR NOT @schema@.review_single_eligible(batch_key) THEN RETURN; END IF;
   SELECT * INTO taken FROM @schema@.claim_current_new_source(batch_key,secs);
 ELSE
   SELECT * INTO taken FROM @schema@.claim_private_capture(batch_key,secs);
 END IF;
 IF NOT FOUND THEN RETURN; END IF;
 INSERT INTO @schema@.memory_review_single_lease VALUES(batch_key,taken.token)
 ON CONFLICT(batch_id) DO UPDATE SET token=EXCLUDED.token;
 RETURN QUERY SELECT taken.event,taken.token;
END $$;
REVOKE ALL ON FUNCTION @schema@.claim_review_single_source(text,int) FROM PUBLIC;

CREATE FUNCTION @schema@.finish_review_single_source(batch_key text,event_key text,lease text,fingerprint text,payload text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE ok boolean;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM @schema@.memory_review_single_lease h WHERE h.batch_id=batch_key AND h.token=lease)
 OR NOT EXISTS(SELECT 1 FROM @schema@.memory_capture_batches b
    JOIN @schema@.memory_private_capture_admissions a USING(batch_id)
    JOIN @schema@.memory_raw_events e ON e.id=event_key AND e.session_id=b.session_id
    JOIN @schema@.memory_review_single_lane w ON (w.selector,w.session_id,w.scope)=(a.selector,e.session_id,e.scope)
    WHERE b.batch_id=batch_key)
 THEN RETURN false; END IF;
 IF fingerprint IS NULL AND payload IS NULL THEN
   ok:=@schema@.finish_current_empty_source(batch_key,event_key,lease);
 ELSIF fingerprint IS NOT NULL AND payload IS NOT NULL THEN
   ok:=@schema@.publish_current_new_source(batch_key,event_key,lease,fingerprint,payload);
 ELSE RETURN false; END IF;
 IF ok THEN DELETE FROM @schema@.memory_review_single_lease WHERE batch_id=batch_key AND token=lease; END IF;
 RETURN coalesce(ok,false);
END $$;
REVOKE ALL ON FUNCTION @schema@.finish_review_single_source(text,text,text,text,text) FROM PUBLIC;
