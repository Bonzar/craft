-- Durable work selection. No wake or query arrival implies readiness.
CREATE FUNCTION @schema@.next_private_capture()
RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT b.batch_id FROM @schema@.memory_capture_batches b
  JOIN @schema@.memory_capture_batch_members m ON m.batch_id=b.batch_id AND m.ordinal=0
  JOIN @schema@.memory_capture_jobs j ON j.event_id=m.event_id
  JOIN @schema@.memory_source_order o ON o.event_id=m.event_id
  JOIN @schema@.memory_private_capture_admissions a ON a.batch_id=b.batch_id
  JOIN @schema@.memory_ingest_streams s ON s.stream_id=b.stream_id AND s.session_id=b.session_id AND s.epoch=a.epoch
  JOIN @schema@.memory_ingest_principal_grants g ON g.stream_id=s.stream_id AND g.epoch=s.epoch
    AND g.producer_id=s.producer_id AND g.session_id=s.session_id AND g.principal_selector=a.selector
  JOIN @schema@.memory_base_pg_contract binding ON binding.singleton=1
  JOIN @schema@.memory_database_clear_state c ON c.singleton=binding.singleton
  JOIN @schema@.memory_processing_control ctl ON ctl.singleton=binding.singleton
  JOIN @schema@.memory_queue_processing_policy policy ON policy.singleton=binding.singleton
 WHERE b.state='pending' AND j.status='waiting_model' AND j.phase='extract'
   AND binding.stage='@stage@' AND g.stage=binding.stage AND g.active
   AND c.revision='00000000000000000000000000000000' AND a.generation=c.revision
   AND ctl.paused=0 AND policy.revision~'^[0-9a-f]{32}$' AND policy.revision<>c.revision
   AND policy.document::jsonb='{"mode":"all","included_session_ids":[],"excluded_session_ids":[],"added_from":null,"added_through":null}'::jsonb
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=m.event_id)
 ORDER BY o.intake_ordinal,b.batch_id COLLATE "C" LIMIT 1
$$;

CREATE FUNCTION @schema@.next_captured_query()
RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT j.id FROM @schema@.memory_interactive_queries j
  JOIN @schema@.memory_scoped_query_admission a ON a.job_id=j.id
  JOIN @schema@.memory_scoped_query_grants p ON p.selector=a.selector
  JOIN @schema@.memory_base_pg_contract b ON b.singleton=1
  JOIN @schema@.memory_database_clear_state g ON g.singleton=b.singleton
  JOIN @schema@.memory_processing_control ctl ON ctl.singleton=b.singleton
 WHERE j.state='queued' AND j.claim_token IS NULL AND j.retry_after<=extract(epoch FROM statement_timestamp())
  AND b.stage='@stage@' AND p.stage=b.stage AND p.active AND p.session_id=a.admitted_session AND p.scope=a.admitted_scope
  AND a.generation=g.revision AND g.revision='00000000000000000000000000000000' AND ctl.paused=0
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
  AND EXISTS(SELECT 1 FROM @schema@.memory_private_capture_thoughts item
    JOIN @schema@.memory_raw_events e ON e.id=item.event_id
    JOIN @schema@.memory_thoughts h ON h.id=item.thought_id AND h.current_version=item.version
    JOIN @schema@.memory_capture_jobs done ON done.event_id=item.event_id AND done.status='completed' AND done.phase='done'
    WHERE e.session_id=a.admitted_session AND e.scope=a.admitted_scope
      AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=e.id)
      AND NOT EXISTS(SELECT 1 FROM @schema@.memory_raw_events extra WHERE extra.session_id=e.session_id
        AND extra.scope=e.scope AND extra.id<>e.id))
 ORDER BY j.created,j.id COLLATE "C" LIMIT 1
$$;

CREATE FUNCTION @schema@.claim_ready_captured_query(job text,seconds int)
RETURNS TABLE(token text, arguments text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
  PERFORM 1 FROM @schema@.memory_base_pg_contract b
   JOIN @schema@.memory_database_clear_state g USING(singleton)
   JOIN @schema@.memory_processing_control ctl USING(singleton)
  WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
    AND ctl.paused=0 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
  FOR SHARE OF b,g,ctl;
  IF NOT FOUND OR @schema@.next_captured_query() IS DISTINCT FROM job THEN RETURN; END IF;
  RETURN QUERY SELECT * FROM @schema@.claim_scoped_query(job,seconds);
END $$;

CREATE FUNCTION @schema@.verify_private_worker_contract(digest_pin text)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT EXISTS(
   SELECT 1 FROM @schema@.memory_base_pg_contract b
    JOIN @schema@.memory_database_clear_state g USING(singleton)
    JOIN @schema@.memory_processing_control c USING(singleton)
    JOIN @schema@.memory_queue_processing_policy p USING(singleton)
   WHERE b.singleton=1 AND b.stage='@stage@' AND b.schema_version=1
      AND b.adapter_version='base-pg-core-contract-v1' AND g.revision='00000000000000000000000000000000'
      AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
      AND p.revision~'^[0-9a-f]{32}$' AND p.revision<>g.revision
      AND p.document::jsonb='{"mode":"all","included_session_ids":[],"excluded_session_ids":[],"added_from":null,"added_through":null}'::jsonb
      AND (SELECT count(*) FROM @schema@.memory_base_pg_migrations)=6
      AND EXISTS(SELECT 1 FROM @schema@.memory_base_pg_migrations WHERE version=6 AND digest=digest_pin))
$$;
