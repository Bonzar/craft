-- Durable selection; a still-running or uncertain pair is never reopened.
CREATE FUNCTION @schema@.next_private_pair()
RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT q.id FROM @schema@.memory_thought_pair_reviews q
 JOIN @schema@.memory_thoughts lh ON (lh.id,lh.current_version)=(q.left_id,q.left_version)
 JOIN @schema@.memory_thoughts rh ON (rh.id,rh.current_version)=(q.right_id,q.right_version)
 JOIN @schema@.memory_thought_versions l ON (l.thought_id,l.version)=(q.left_id,q.left_version)
 JOIN @schema@.memory_thought_versions r ON (r.thought_id,r.version)=(q.right_id,q.right_version)
 JOIN @schema@.memory_raw_events a ON a.id=l.payload::jsonb->'origin'->>'event_id'
 JOIN @schema@.memory_raw_events z ON z.id=r.payload::jsonb->'origin'->>'event_id'
 JOIN @schema@.memory_processing_control c ON c.singleton=1
 JOIN @schema@.memory_base_pg_contract b ON b.singleton=1 AND b.stage='@stage@'
 JOIN @schema@.memory_database_clear_state g ON g.singleton=1
 JOIN @schema@.memory_queue_processing_policy p ON p.singleton=1
 WHERE q.status='pending' AND q.attempts<5 AND q.available_at<=statement_timestamp()
   AND (a.session_id,a.scope,z.session_id,z.scope)=(q.session_id,q.scope,q.session_id,q.scope)
   AND c.paused=0 AND g.revision='00000000000000000000000000000000'
   AND p.revision<>g.revision AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND p.document::jsonb='{"mode":"all","included_session_ids":[],"excluded_session_ids":[],"added_from":null,"added_through":null}'::jsonb
 ORDER BY q.available_at,q.id COLLATE "C" LIMIT 1
$$;
