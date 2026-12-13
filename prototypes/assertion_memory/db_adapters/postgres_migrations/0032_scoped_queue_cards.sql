-- Read candidates only for the server-bound Visual scope. Python reuses the native
-- exact-version visibility/eligibility check on thought pins in this same snapshot.
CREATE FUNCTION @schema@.read_private_queue_cards(sid text,scope_key text,work_lane text)
RETURNS TABLE(id text,status text,phase text,available_at timestamptz,ordinal bigint,
              body_text text,member_id text,first_id text,first_version int,second_id text,second_version int)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 WITH authority AS (
  SELECT b.stage,g.revision AS generation,c.paused,p.document::jsonb AS policy
  FROM @schema@.memory_base_pg_contract b JOIN @schema@.memory_database_clear_state g USING(singleton)
  JOIN @schema@.memory_processing_control c USING(singleton)
  JOIN @schema@.memory_queue_processing_policy p USING(singleton)
  WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
  AND sid IS NOT NULL AND btrim(sid)<>'' AND scope_key IS NOT NULL AND btrim(scope_key)<>''
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
 ), candidates AS (
  SELECT 'batch:'||b.batch_id AS id,CASE
    WHEN b.state='dispatching' AND j.status='running' THEN
      CASE WHEN j.lease_until::timestamptz<=transaction_timestamp() THEN 'expired' ELSE 'running' END
    WHEN j.status='waiting_origin' THEN 'waiting_origin'
    WHEN a.paused=1 OR g.active IS NOT TRUE OR NOT @schema@.private_capture_policy_allows(a.policy,b.session_id,j.created_at) THEN 'paused'
    WHEN j.available_at::timestamptz>transaction_timestamp() THEN 'delayed'
    ELSE 'ready' END AS status,
    'extract'::text AS phase,j.available_at::timestamptz AS available_at,o.intake_ordinal AS ordinal,
    left(e.prompt,2000) AS body_text,e.id AS member_id,
    NULL::text AS first_id,NULL::int AS first_version,NULL::text AS second_id,NULL::int AS second_version
  FROM authority a CROSS JOIN @schema@.memory_capture_batches b
  JOIN @schema@.memory_capture_batch_members m ON m.batch_id=b.batch_id AND m.ordinal=0
  JOIN @schema@.memory_private_capture_admissions ad ON ad.batch_id=b.batch_id AND ad.generation=a.generation
  JOIN @schema@.memory_raw_events e ON e.id=m.event_id AND (e.session_id,e.scope)=(sid,scope_key)
  JOIN @schema@.memory_capture_jobs j ON j.event_id=m.event_id
  JOIN @schema@.memory_source_order o ON o.event_id=m.event_id
  LEFT JOIN @schema@.memory_ingest_streams s ON s.stream_id=b.stream_id AND s.session_id=b.session_id AND s.epoch=ad.epoch
  LEFT JOIN @schema@.memory_ingest_principal_grants g ON g.stage=a.stage AND g.stream_id=s.stream_id
    AND g.epoch=s.epoch AND g.session_id=s.session_id AND g.producer_id=s.producer_id AND g.principal_selector=ad.selector
  WHERE work_lane='source' AND b.session_id=sid AND b.state IN ('pending','dispatching')
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_capture_batch_members extra WHERE extra.batch_id=b.batch_id AND extra.ordinal<>0)
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=e.id)
  UNION ALL
  SELECT j.id, CASE
    WHEN j.state='running' THEN CASE WHEN cl.expires_at<=transaction_timestamp() THEN 'expired' ELSE 'running' END
    WHEN a.paused=1 OR g.active IS NOT TRUE OR NOT EXISTS(
          SELECT 1 FROM @schema@.map_resolved_capture_scope(sid,scope_key)) THEN 'paused'
    WHEN j.retry_after>extract(epoch FROM transaction_timestamp()) THEN 'delayed' ELSE 'ready' END,
    'query',to_timestamp(j.created),NULL,left(j.arguments::jsonb->>'query',2000),
    NULL,NULL,NULL,NULL,NULL
  FROM authority a CROSS JOIN @schema@.memory_interactive_queries j
  JOIN @schema@.memory_scoped_query_admission ad ON ad.job_id=j.id AND ad.generation=a.generation
  JOIN @schema@.memory_scoped_query_grants g ON g.selector=ad.selector AND g.stage=a.stage
     AND (g.session_id,g.scope)=(ad.admitted_session,ad.admitted_scope)
  LEFT JOIN @schema@.memory_query_effect_claims cl ON cl.job_id=j.id AND cl.token=j.claim_token AND cl.generation=a.generation
  WHERE work_lane='interactive' AND (ad.admitted_session,ad.admitted_scope)=(sid,scope_key) AND j.state IN ('queued','running')
  UNION ALL
  SELECT w.thought_id,CASE
    WHEN w.status='running' THEN CASE WHEN w.lease_until<=transaction_timestamp() THEN 'expired' ELSE 'running' END
    WHEN a.paused=1 OR w.action<>'refresh' OR NOT @schema@.private_maintenance_policy_allows(
           a.policy,w.thought_id,w.completed_generation,w.desired_generation) THEN 'paused'
    WHEN w.available_at>transaction_timestamp() THEN 'delayed' ELSE 'ready' END,
    w.action,w.available_at,NULL,NULL,NULL,w.thought_id,w.desired_version::int,NULL,NULL
  FROM authority a CROSS JOIN @schema@.memory_thought_work w
  WHERE work_lane='maintenance' AND w.status IN ('pending','running')
   AND w.desired_version BETWEEN 1 AND 2147483647
   AND EXISTS (SELECT 1 FROM @schema@.memory_thought_work_causes cause
       JOIN @schema@.memory_thought_cause_sessions sx ON (sx.thought_id,sx.cause)=(cause.thought_id,cause.cause)
       WHERE cause.thought_id=w.thought_id AND cause.generation>w.completed_generation AND sx.session_id=sid)
  UNION ALL
  SELECT 'pair:'||q.id,CASE
    WHEN q.status='running' THEN CASE WHEN q.lease_until<=transaction_timestamp() THEN 'expired' ELSE 'running' END
    WHEN a.paused=1 OR q.attempts>=5 OR NOT @schema@.private_capture_policy_allows(
           a.policy,q.session_id,to_char(q.added_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00') THEN 'paused'
    WHEN q.available_at>transaction_timestamp() THEN 'delayed' ELSE 'ready' END,
    'pair_review',q.available_at,NULL,NULL,NULL,q.left_id,q.left_version,q.right_id,q.right_version
  FROM authority a CROSS JOIN @schema@.memory_thought_pair_reviews q
  WHERE work_lane='maintenance' AND (q.session_id,q.scope)=(sid,scope_key) AND q.status IN ('pending','running')
 )
 SELECT * FROM candidates ORDER BY id COLLATE "C" LIMIT 257
$$;

CREATE FUNCTION @schema@.read_private_queue_card_control()
RETURNS TABLE(paused bool,revision text,snapshot_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT c.paused=1,c.revision,transaction_timestamp()
 FROM @schema@.memory_processing_control c JOIN @schema@.memory_base_pg_contract b USING(singleton)
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
$$;
