-- Exact tested native question lane. No owner-facing three-lane limit is enabled.
CREATE TABLE @schema@.memory_queue_parallelism(
    singleton int PRIMARY KEY CHECK(singleton=1),
    questions int NOT NULL CHECK(questions BETWEEN 1 AND 8),
    utterances int NOT NULL CHECK(utterances BETWEEN 1 AND 4),
    links int NOT NULL CHECK(links BETWEEN 1 AND 4),
    revision text NOT NULL CHECK(revision~'^[0-9a-f]{32}$')
);
INSERT INTO @schema@.memory_queue_parallelism VALUES(1,4,2,1,'00000000000000000000000000000000');
INSERT INTO @schema@.memory_interactive_query_slots(slot) SELECT generate_series(1,8);

-- Bounded queue candidates; input may only shrink the hardware limit.
CREATE FUNCTION @schema@.private_question_candidates(n int)
RETURNS TABLE(id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT j.id FROM @schema@.memory_interactive_queries j
 JOIN @schema@.memory_scoped_query_admission a ON a.job_id=j.id
 JOIN @schema@.memory_scoped_query_grants p ON p.selector=a.selector
 JOIN @schema@.memory_base_pg_contract b ON b.singleton=1
 JOIN @schema@.memory_database_clear_state g ON g.singleton=b.singleton
 JOIN @schema@.memory_processing_control ctl ON ctl.singleton=b.singleton
 WHERE n BETWEEN 1 AND 8 AND j.state='queued' AND j.claim_token IS NULL
  AND j.retry_after<=extract(epoch FROM statement_timestamp())
  AND b.stage='@stage@' AND p.stage=b.stage AND p.active AND p.session_id=a.admitted_session AND p.scope=a.admitted_scope
  AND a.generation=g.revision AND g.revision='00000000000000000000000000000000' AND ctl.paused=0
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
  AND EXISTS(SELECT 1 FROM @schema@.map_resolved_capture_scope(a.admitted_session,a.admitted_scope))
 ORDER BY j.created,j.id COLLATE "C" LIMIT least(greatest(coalesce(n,0),0),8)
$$;

CREATE OR REPLACE FUNCTION @schema@.claim_ready_resolved_capture_query(job text,seconds int)
RETURNS TABLE(token text, arguments text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE cap int; owned_slot int; receipt record;
BEGIN
  IF job IS NULL OR seconds IS NULL OR seconds NOT BETWEEN 1 AND 3600 THEN RETURN; END IF;
  SELECT limits.questions INTO cap FROM @schema@.memory_base_pg_contract b
   JOIN @schema@.memory_database_clear_state g USING(singleton)
   JOIN @schema@.memory_processing_control ctl USING(singleton)
   JOIN @schema@.memory_queue_parallelism limits USING(singleton)
  WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
    AND ctl.paused=0 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
  FOR SHARE OF b,g,ctl,limits;
  IF NOT FOUND OR NOT EXISTS(SELECT 1 FROM @schema@.private_question_candidates(8) job_list WHERE job_list.id=job)
     OR (SELECT count(*) FROM @schema@.memory_interactive_query_slots WHERE slot BETWEEN 1 AND 8)<>8
     THEN RETURN; END IF;
  -- No count-then-claim race: reserve an individual idle row. Shared
  -- configuration lock permits parallel claimers, but serializes a cap edit.
  SELECT s.slot INTO owned_slot FROM @schema@.memory_interactive_query_slots s
  WHERE s.slot BETWEEN 1 AND cap AND s.job_id IS NULL
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_interactive_query_slots higher
                   WHERE higher.slot>cap AND higher.job_id IS NOT NULL)
  ORDER BY s.slot LIMIT 1 FOR UPDATE OF s SKIP LOCKED;
  IF NOT FOUND THEN RETURN; END IF;
  SELECT * INTO receipt FROM @schema@.claim_scoped_query(job,seconds);
  IF NOT FOUND THEN RETURN; END IF;
  UPDATE @schema@.memory_interactive_query_slots SET job_id=job WHERE slot=owned_slot;
  RETURN QUERY SELECT receipt.token,receipt.arguments;
END $$;

CREATE FUNCTION @schema@.private_set_question_capacity(wanted int,expected text,next_revision text)
RETURNS TABLE(questions int,revision text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE previous int; version text;
BEGIN
 IF wanted IS NULL OR wanted NOT BETWEEN 1 AND 8 OR expected IS NULL OR expected!~'^[0-9a-f]{32}$'
 OR next_revision IS NULL OR next_revision!~'^[0-9a-f]{32}$' OR next_revision=expected THEN RETURN; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover) FOR SHARE OF b,g;
 IF NOT FOUND THEN RETURN; END IF;
 SELECT l.questions,l.revision INTO previous,version FROM @schema@.memory_queue_parallelism l
 WHERE l.singleton=1 FOR UPDATE;
 IF NOT FOUND OR version<>expected THEN RETURN; END IF;
 IF previous=wanted THEN RETURN QUERY SELECT previous,version; RETURN; END IF;
 UPDATE @schema@.memory_queue_parallelism l SET questions=wanted,revision=next_revision WHERE l.singleton=1;
 RETURN QUERY SELECT wanted,next_revision;
END $$;
