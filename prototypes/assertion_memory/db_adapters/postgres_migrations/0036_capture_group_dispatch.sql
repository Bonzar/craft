-- One ordered candidate selector for single and grouped deliveries.
CREATE FUNCTION @schema@.private_capture_ack_is_complete(batch_key text)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT EXISTS (
   SELECT 1 FROM @schema@.memory_capture_batches b
   JOIN @schema@.memory_private_capture_admissions a USING(batch_id)
   JOIN @schema@.memory_ingest_streams s ON s.stream_id=b.stream_id AND s.session_id=b.session_id AND s.epoch=a.epoch
   CROSS JOIN LATERAL (
     SELECT count(*) AS n,min(m.ordinal) AS first,max(m.ordinal) AS last,
          count(r.event_id) AS receipts
     FROM @schema@.memory_capture_batch_members m
     LEFT JOIN @schema@.memory_ingest_receipts r ON r.stream_id=b.stream_id AND r.event_id=m.event_id
          AND r.delivery_seq=a.delivery_seq::bigint+m.ordinal
     WHERE m.batch_id=b.batch_id
   ) proof
   WHERE b.batch_id=batch_key AND proof.n BETWEEN 1 AND 128 AND proof.first=0
     AND proof.last=proof.n-1 AND proof.receipts=proof.n
     AND s.acked_through>=a.delivery_seq::bigint+proof.last
 )
$$;

CREATE OR REPLACE FUNCTION @schema@.private_capture_group_window(batch_key text,seconds int)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF seconds IS NULL OR seconds NOT BETWEEN 1 AND 3600
    OR NOT @schema@.locked_private_capture_authority(batch_key)
    OR NOT @schema@.private_capture_ack_is_complete(batch_key)
 THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_processing_control c JOIN @schema@.memory_queue_processing_policy p USING(singleton)
 WHERE c.singleton=1 AND c.paused=0 AND p.revision~'^[0-9a-f]{32}$'
   AND p.revision<>'00000000000000000000000000000000'
   AND @schema@.private_capture_batch_policy_allows(p.document::jsonb,batch_key)
 FOR SHARE OF c,p;
 RETURN FOUND;
END $$;

CREATE FUNCTION @schema@.private_capture_window_candidates(n int)
RETURNS TABLE(batch_id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT b.batch_id FROM @schema@.memory_capture_batches b
  JOIN @schema@.memory_capture_batch_members first ON first.batch_id=b.batch_id AND first.ordinal=0
  JOIN @schema@.memory_capture_jobs j ON j.event_id=first.event_id
  JOIN @schema@.memory_source_order o ON o.event_id=first.event_id
  JOIN @schema@.memory_private_capture_admissions a ON a.batch_id=b.batch_id
  JOIN @schema@.memory_ingest_streams s ON s.stream_id=b.stream_id AND s.session_id=b.session_id AND s.epoch=a.epoch
  JOIN @schema@.memory_ingest_principal_grants g ON g.stream_id=s.stream_id AND g.epoch=s.epoch
    AND g.producer_id=s.producer_id AND g.session_id=s.session_id AND g.principal_selector=a.selector
  JOIN @schema@.memory_base_pg_contract binding ON binding.singleton=1
  JOIN @schema@.memory_database_clear_state c ON c.singleton=binding.singleton
  JOIN @schema@.memory_processing_control ctl ON ctl.singleton=binding.singleton
  JOIN @schema@.memory_queue_processing_policy policy ON policy.singleton=binding.singleton
 WHERE n BETWEEN 1 AND 4 AND b.state='pending' AND j.status='waiting_model' AND j.phase='extract'
   AND binding.stage='@stage@' AND g.stage=binding.stage AND g.active
   AND c.revision='00000000000000000000000000000000' AND a.generation=c.revision
   AND ctl.paused=0 AND policy.revision~'^[0-9a-f]{32}$' AND policy.revision<>c.revision
   AND @schema@.private_capture_batch_policy_allows(policy.document::jsonb,b.batch_id)
   AND @schema@.private_capture_ack_is_complete(b.batch_id)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
   AND NOT EXISTS(
      SELECT 1 FROM @schema@.memory_capture_batch_members member
      LEFT JOIN @schema@.memory_capture_jobs exact_job ON exact_job.event_id=member.event_id
      WHERE member.batch_id=b.batch_id
        AND (exact_job.status IS DISTINCT FROM 'waiting_model' OR exact_job.phase IS DISTINCT FROM 'extract'
             OR exact_job.attempts IS DISTINCT FROM 0 OR exact_job.lease_token IS NOT NULL OR exact_job.lease_until IS NOT NULL
             OR EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=member.event_id)))
 ORDER BY o.intake_ordinal,b.batch_id COLLATE "C" LIMIT least(greatest(coalesce(n,0),0),4)
$$;

REVOKE ALL ON FUNCTION @schema@.private_capture_ack_is_complete(text),
 @schema@.private_capture_window_candidates(int) FROM PUBLIC;
