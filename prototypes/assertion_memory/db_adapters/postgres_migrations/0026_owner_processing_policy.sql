-- Stock TEST owner policy: read admitted session choices and compare/set one row only.
CREATE FUNCTION @schema@.read_private_owner_policy()
RETURNS TABLE(document jsonb,revision text,sessions jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 WITH authorized AS (
   SELECT p.document::jsonb AS doc,p.revision
   FROM @schema@.memory_queue_processing_policy p
   JOIN @schema@.memory_base_pg_contract b USING(singleton)
   JOIN @schema@.memory_database_clear_state g USING(singleton)
   WHERE p.singleton=1 AND b.stage='@stage@'
     AND g.revision='00000000000000000000000000000000'
     AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
     AND p.revision~'^[0-9a-f]{32}$' AND p.revision<>g.revision
     AND @schema@.valid_private_capture_policy(p.document::jsonb)
 ), eligible AS (
   SELECT b.session_id AS id,count(*) FILTER (WHERE j.status IN ('pending','running','waiting_model')) AS queued
   FROM @schema@.memory_capture_batches b
   JOIN @schema@.memory_capture_batch_members m ON m.batch_id=b.batch_id
   JOIN @schema@.memory_private_capture_admissions a ON a.batch_id=b.batch_id
   JOIN @schema@.memory_capture_jobs j ON j.event_id=m.event_id
   JOIN @schema@.memory_raw_events e ON e.id=m.event_id AND e.session_id=b.session_id
   WHERE a.generation='00000000000000000000000000000000' AND j.status<>'waiting_origin'
     AND b.session_id~'^[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,255}$'
   GROUP BY b.session_id ORDER BY queued DESC,b.session_id COLLATE "C" LIMIT 100
 ), selected AS (
   SELECT DISTINCT s.id
   FROM authorized a CROSS JOIN LATERAL jsonb_array_elements_text(
     (a.doc->'included_session_ids')||(a.doc->'excluded_session_ids')) s(id)
 ), choices AS (
   SELECT id,queued,true AS eligible FROM eligible
   UNION ALL
   SELECT id,0,false FROM selected s WHERE NOT EXISTS(SELECT 1 FROM eligible e WHERE e.id=s.id)
 )
 SELECT a.doc,a.revision,coalesce((SELECT jsonb_agg(to_jsonb(c) ORDER BY c.eligible DESC,c.queued DESC,c.id COLLATE "C")
                                  FROM choices c),'[]'::jsonb) FROM authorized a
$$;

CREATE FUNCTION @schema@.set_private_owner_policy(wanted jsonb,expected text,next_revision text)
RETURNS TABLE(document jsonb,revision text,sessions jsonb)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE prior text;
BEGIN
 IF NOT @schema@.valid_private_capture_policy(wanted)
   OR expected IS NULL OR expected !~ '^[0-9a-f]{32}$'
   OR next_revision IS NULL OR next_revision !~ '^[0-9a-f]{32}$'
   OR next_revision IN(expected,'00000000000000000000000000000000') THEN RETURN; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
 FOR SHARE OF b,g;
 IF NOT FOUND THEN RETURN; END IF;
 SELECT p.revision INTO prior FROM @schema@.memory_queue_processing_policy p
 WHERE p.singleton=1 AND @schema@.valid_private_capture_policy(p.document::jsonb) FOR UPDATE;
 IF NOT FOUND OR prior<>expected THEN RETURN; END IF;
 UPDATE @schema@.memory_queue_processing_policy p SET document=wanted::text,revision=next_revision WHERE p.singleton=1;
 RETURN QUERY SELECT q.document,q.revision,q.sessions FROM @schema@.read_private_owner_policy() q;
END $$;
