-- Only exact scoped native candidates. The ordinary claim routines still own
-- pause, capacity, lease, authority and publication decisions.
CREATE FUNCTION @schema@.review_question_jobs(sid text, scope_key text)
RETURNS TABLE(id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT j.id FROM @schema@.memory_interactive_queries j
 JOIN @schema@.memory_scoped_query_admission a ON a.job_id=j.id
 JOIN @schema@.memory_base_pg_contract b ON b.singleton=1 AND b.stage='test'
 JOIN @schema@.memory_queue_parallelism limits ON limits.singleton=1
 WHERE (a.admitted_session,a.admitted_scope)=(sid,scope_key)
 AND EXISTS(SELECT 1 FROM @schema@.private_question_candidates_wide(limits.questions) candidate WHERE candidate.id=j.id)
 ORDER BY j.created,j.id COLLATE "C" LIMIT 8
$$;
REVOKE ALL ON FUNCTION @schema@.review_question_jobs(text,text) FROM PUBLIC;

CREATE FUNCTION @schema@.review_consolidation_jobs(sid text, scope_key text)
RETURNS TABLE(id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT w.thought_id FROM @schema@.memory_thought_work w
 JOIN @schema@.memory_private_capture_thoughts t ON t.thought_id=w.thought_id AND t.version=w.desired_version
 JOIN @schema@.memory_raw_events e ON e.id=t.event_id
 JOIN @schema@.memory_capture_batch_members m ON m.event_id=e.id
 JOIN @schema@.memory_capture_batches cb ON cb.batch_id=m.batch_id AND cb.state='completed'
 JOIN @schema@.memory_base_pg_contract b ON b.singleton=1 AND b.stage='test'
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 JOIN @schema@.memory_processing_control c USING(singleton)
 JOIN @schema@.memory_queue_processing_policy p USING(singleton)
 WHERE (e.session_id,e.scope)=(sid,scope_key) AND c.paused=0
 AND g.revision='00000000000000000000000000000000'
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
 AND w.status='pending' AND w.action='consolidate' AND w.available_at<=statement_timestamp()
 AND w.completed_generation<w.desired_generation
 AND @schema@.private_maintenance_policy_allows(p.document::jsonb,w.thought_id,w.completed_generation,w.desired_generation)
 ORDER BY w.available_at,w.thought_id COLLATE "C" LIMIT 8
$$;
REVOKE ALL ON FUNCTION @schema@.review_consolidation_jobs(text,text) FROM PUBLIC;
