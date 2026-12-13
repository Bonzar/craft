-- This role can inspect capacity without seeing raw input, results, IDs or lease tokens.
CREATE FUNCTION @schema@.read_private_slot_diagnostics()
RETURNS TABLE(lane text,slot int,mode text,capacity int,reason text,lease_until timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 WITH available AS (
  SELECT q.questions,q.utterances,q.links FROM @schema@.memory_queue_parallelism q
  JOIN @schema@.memory_base_pg_contract b USING(singleton) JOIN @schema@.memory_database_clear_state g USING(singleton)
  WHERE q.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
 ), occupied AS (
  SELECT 'questions' AS lane,s.slot,'interactive' AS mode,d.questions AS capacity,
   j.state IN ('completed','failed') AS terminal,
   j.state='running' AND l.token=j.claim_token AND l.generation='00000000000000000000000000000000' AS owned,
   l.expires_at AS until_at
  FROM available d CROSS JOIN @schema@.memory_interactive_query_slots s
  LEFT JOIN @schema@.memory_interactive_queries j ON j.id=s.job_id
  LEFT JOIN @schema@.memory_query_effect_claims l ON l.job_id=j.id
  WHERE s.job_id IS NOT NULL
  UNION ALL
  SELECT 'utterances',s.slot,'capture',d.utterances,
   b.state='completed' AND j.status='completed',
   b.state='dispatching' AND j.status='running' AND j.lease_token~'^[0-9a-f]{32}$'
    AND a.generation='00000000000000000000000000000000'
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_capture_batch_members extra WHERE extra.batch_id=b.batch_id AND extra.ordinal<>0),
   CASE WHEN pg_input_is_valid(j.lease_until,'timestamp with time zone') THEN j.lease_until::timestamptz END
  FROM available d CROSS JOIN @schema@.memory_capture_slots s
  LEFT JOIN @schema@.memory_capture_batches b ON b.batch_id=s.batch_id
  LEFT JOIN @schema@.memory_private_capture_admissions a ON a.batch_id=b.batch_id
  LEFT JOIN @schema@.memory_capture_batch_members m ON m.batch_id=b.batch_id AND m.ordinal=0
  LEFT JOIN @schema@.memory_capture_jobs j ON j.event_id=m.event_id
  WHERE s.batch_id IS NOT NULL
  UNION ALL
  SELECT 'links',s.slot,s.kind,d.links,
   CASE WHEN s.kind='pair' THEN p.status='completed'
        WHEN s.kind='refresh' THEN w.completed_generation>=s.generation END,
   CASE WHEN s.kind='pair' THEN p.status='running' AND p.lease_token=s.owner_token AND s.generation=0
        WHEN s.kind='refresh' THEN w.status='running' AND w.lease_token=s.owner_token AND w.claimed_generation=s.generation END,
   CASE WHEN s.kind='pair' THEN p.lease_until WHEN s.kind='refresh' THEN w.lease_until END
  FROM available d CROSS JOIN @schema@.memory_link_slots s
  LEFT JOIN @schema@.memory_thought_pair_reviews p ON s.kind='pair' AND p.id=s.job_id
  LEFT JOIN @schema@.memory_thought_work w ON s.kind='refresh' AND w.thought_id=s.job_id
  WHERE s.job_id IS NOT NULL
 )
 SELECT o.lane,o.slot,o.mode,o.capacity,CASE
        WHEN o.terminal IS TRUE THEN 'terminal_slot_mismatch'
        WHEN o.owned IS NOT TRUE THEN 'ownership_mismatch'
        WHEN o.until_at IS NULL THEN 'lease_clock_missing'
        WHEN o.until_at<=transaction_timestamp() THEN 'expired_outcome_unconfirmed'
        ELSE 'active_lease_recorded' END,
   CASE WHEN o.owned IS TRUE AND o.terminal IS NOT TRUE THEN o.until_at END
 FROM occupied o ORDER BY o.lane COLLATE "C",o.slot
$$;

CREATE FUNCTION @schema@.verify_private_slot_diagnostic_stage(expected text[])
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT EXISTS(
   SELECT 1 FROM @schema@.memory_base_pg_contract b JOIN @schema@.memory_database_clear_state g USING(singleton)
   JOIN @schema@.memory_queue_parallelism p USING(singleton)
   WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND (SELECT count(*) FROM @schema@.memory_interactive_query_slots WHERE slot BETWEEN 1 AND 8)=8
   AND (SELECT count(*) FROM @schema@.memory_capture_slots)=4
   AND (SELECT count(*) FROM @schema@.memory_link_slots)=4
   AND (SELECT array_agg(digest ORDER BY version) FROM @schema@.memory_base_pg_migrations)=expected
 )
$$;
