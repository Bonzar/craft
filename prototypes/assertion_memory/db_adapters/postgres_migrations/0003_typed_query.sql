-- Exact private issuer grant: only a provisioner may write grants.
CREATE TABLE @schema@.memory_scoped_query_grants(
    selector text PRIMARY KEY CHECK(selector~'^[0-9a-f]{64}$'),
    stage text NOT NULL CHECK(stage IN ('test','prod')),
    session_id text NOT NULL CHECK(session_id<>''),
    scope text NOT NULL CHECK(scope<>''),
    active boolean NOT NULL, UNIQUE(stage,session_id,scope)
);
CREATE TABLE @schema@.memory_scoped_query_admission(
    job_id text PRIMARY KEY REFERENCES @schema@.memory_interactive_queries(id),
    selector text NOT NULL REFERENCES @schema@.memory_scoped_query_grants(selector),
    admitted_session text NOT NULL, admitted_scope text NOT NULL, generation text NOT NULL
);
CREATE TABLE @schema@.memory_source_order(
    event_id text PRIMARY KEY REFERENCES @schema@.memory_raw_events(id),
    intake_ordinal bigint GENERATED ALWAYS AS IDENTITY UNIQUE
);

CREATE FUNCTION @schema@.admit_scoped_query(sel text, wire text, request_id text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE requested jsonb; grant_row record; job text; request_key_value text; existing text;
BEGIN
  IF sel IS NULL OR sel!~'^[0-9a-f]{64}$' OR wire IS NULL OR octet_length(wire)>35000
    OR request_id IS NULL OR request_id!~'^[A-Za-z0-9_.:-]{1,160}$' THEN RETURN NULL; END IF;
  requested:=wire::jsonb;
  PERFORM 1 FROM @schema@.memory_base_pg_contract b JOIN @schema@.memory_database_clear_state g USING(singleton)
    WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
      AND NOT EXISTS (SELECT 1 FROM @schema@.memory_database_clear_cutover)
    FOR SHARE OF b,g;
  IF NOT FOUND THEN RETURN NULL; END IF;
  SELECT session_id,scope INTO grant_row FROM @schema@.memory_scoped_query_grants
    WHERE selector=sel AND stage='@stage@' AND active FOR SHARE;
  IF NOT FOUND THEN RETURN NULL; END IF;
  IF requested IS DISTINCT FROM jsonb_build_object('query',requested->>'query',
        'request_session_id',grant_row.session_id,'scope',grant_row.scope)
     OR requested->>'query' IS NULL OR btrim(requested->>'query')=''
     OR char_length(requested->>'query')>8000 THEN RETURN NULL; END IF;
  request_key_value:=encode(sha256(convert_to(jsonb_build_array('private-typed-query-v1','@stage@',sel,request_id)::text,'UTF8')),'hex');
  job:=replace(gen_random_uuid()::text,'-','');
  INSERT INTO @schema@.memory_interactive_queries(id,request_key,arguments,state,created)
    VALUES(job,request_key_value,wire,'queued',extract(epoch FROM clock_timestamp()))
    ON CONFLICT (request_key) DO NOTHING;
  IF FOUND THEN
    INSERT INTO @schema@.memory_scoped_query_admission
      VALUES(job,sel,grant_row.session_id,grant_row.scope,'00000000000000000000000000000000');
    RETURN job;
  END IF;
  SELECT j.id,j.arguments INTO job,existing
    FROM @schema@.memory_interactive_queries j JOIN @schema@.memory_scoped_query_admission a ON a.job_id=j.id
    WHERE j.request_key=request_key_value AND a.selector=sel AND a.admitted_session=grant_row.session_id
      AND a.admitted_scope=grant_row.scope AND a.generation='00000000000000000000000000000000';
  RETURN CASE WHEN existing=wire THEN job ELSE NULL END;
END $$;

CREATE FUNCTION @schema@.read_scoped_query(sel text, job text)
RETURNS TABLE(state text,result text) LANGUAGE sql SECURITY DEFINER STABLE SET search_path=pg_catalog,pg_temp AS $$
  SELECT j.state,j.result FROM @schema@.memory_interactive_queries j
   JOIN @schema@.memory_scoped_query_admission a ON a.job_id=j.id
   JOIN @schema@.memory_scoped_query_grants p ON p.selector=a.selector
   JOIN @schema@.memory_base_pg_contract b ON b.singleton=1
   JOIN @schema@.memory_database_clear_state g ON g.singleton=b.singleton
  WHERE j.id=job AND p.selector=sel AND b.stage='@stage@' AND p.stage=b.stage AND p.active
   AND p.session_id=a.admitted_session AND p.scope=a.admitted_scope AND g.revision=a.generation
   AND g.revision='00000000000000000000000000000000'
   AND NOT EXISTS (SELECT 1 FROM @schema@.memory_database_clear_cutover)
$$;

CREATE FUNCTION @schema@.claim_scoped_query(job text, seconds integer)
RETURNS TABLE(token text, arguments text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE gen text; granted text; wire text; fresh_token text;
BEGIN
  IF seconds IS NULL OR seconds NOT BETWEEN 1 AND 3600 THEN RETURN; END IF;
  SELECT g.revision INTO gen FROM @schema@.memory_base_pg_contract b
    JOIN @schema@.memory_database_clear_state g USING(singleton)
    WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
      AND NOT EXISTS (SELECT 1 FROM @schema@.memory_database_clear_cutover) FOR SHARE OF b,g;
  IF NOT FOUND THEN RETURN; END IF;
  SELECT p.selector INTO granted FROM @schema@.memory_scoped_query_admission a
    JOIN @schema@.memory_scoped_query_grants p ON p.selector=a.selector
    WHERE a.job_id=job AND a.generation=gen AND p.stage='@stage@' AND p.active
      AND p.session_id=a.admitted_session AND p.scope=a.admitted_scope
    FOR SHARE OF p;
  IF NOT FOUND THEN RETURN; END IF;
  SELECT j.arguments INTO wire FROM @schema@.memory_interactive_queries j
    WHERE j.id=job AND j.state='queued' AND j.claim_token IS NULL
      AND j.retry_after<=extract(epoch FROM clock_timestamp()) FOR UPDATE SKIP LOCKED;
  IF NOT FOUND THEN RETURN; END IF;
  fresh_token:=replace(gen_random_uuid()::text,'-','');
  UPDATE @schema@.memory_interactive_queries j SET state='running',claim_token=fresh_token WHERE j.id=job;
  INSERT INTO @schema@.memory_query_effect_claims VALUES(job,fresh_token,gen,clock_timestamp()+seconds*interval '1 second');
  RETURN QUERY SELECT fresh_token,wire;
END $$;

CREATE FUNCTION @schema@.freeze_scoped_query(job text, owner_token text)
RETURNS TABLE(event jsonb, ordinal bigint) LANGUAGE sql SECURITY DEFINER STABLE SET search_path=pg_catalog,pg_temp AS $$
  SELECT to_jsonb(e),o.intake_ordinal FROM @schema@.memory_interactive_queries j
   JOIN @schema@.memory_query_effect_claims c ON c.job_id=j.id
   JOIN @schema@.memory_scoped_query_admission a ON a.job_id=j.id
   JOIN @schema@.memory_scoped_query_grants p ON p.selector=a.selector
   JOIN @schema@.memory_base_pg_contract b ON b.singleton=1
   JOIN @schema@.memory_database_clear_state g ON g.singleton=b.singleton
   JOIN @schema@.memory_raw_events e ON e.session_id=a.admitted_session AND e.scope=a.admitted_scope
   JOIN @schema@.memory_capture_jobs s ON s.event_id=e.id
   JOIN @schema@.memory_source_order o ON o.event_id=e.id
   WHERE j.id=job AND j.state='running' AND j.claim_token=owner_token AND c.token=owner_token
    AND b.stage='@stage@' AND p.stage=b.stage AND p.active AND p.session_id=a.admitted_session AND p.scope=a.admitted_scope
    AND a.generation=g.revision AND c.generation=g.revision AND c.expires_at>statement_timestamp()
    AND g.revision='00000000000000000000000000000000'
    AND NOT EXISTS (SELECT 1 FROM @schema@.memory_database_clear_cutover)
    AND e.actor='user' AND e.source NOT LIKE 'codex://%' AND e.metadata::jsonb='{}'::jsonb
    AND s.status='completed' AND s.phase='done'
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=e.id)
    AND NOT EXISTS (
      SELECT 1 FROM @schema@.memory_thoughts h
        JOIN @schema@.memory_thought_versions v ON v.thought_id=h.id AND v.version=h.current_version
        LEFT JOIN @schema@.memory_raw_events raw ON raw.id=v.payload::jsonb->'bases'->0->>'event_id'
      WHERE raw.id IS NULL OR (raw.session_id=a.admitted_session AND raw.scope=a.admitted_scope))
   ORDER BY o.intake_ordinal LIMIT 2001
$$;

CREATE FUNCTION @schema@.publish_scoped_query(job text, owner_token text, authority_generation text,
  evidence text, fingerprint_wire text, payload_wire text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
  -- A revoked or rebound principal cannot publish after model review.
  PERFORM 1 FROM @schema@.memory_base_pg_contract b
    JOIN @schema@.memory_database_clear_state g USING(singleton)
    WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision=authority_generation
    FOR SHARE OF b,g;
  IF NOT FOUND THEN RETURN false; END IF;
  PERFORM 1 FROM @schema@.memory_scoped_query_admission a JOIN @schema@.memory_scoped_query_grants p ON p.selector=a.selector
    WHERE a.job_id=job AND a.generation=authority_generation AND p.active AND p.stage='@stage@'
    AND p.session_id=a.admitted_session AND p.scope=a.admitted_scope FOR UPDATE OF p;
  IF NOT FOUND THEN RETURN false; END IF;
  IF NOT EXISTS(SELECT 1 FROM @schema@.freeze_scoped_query(job,owner_token) WHERE event->>'id'=evidence)
    THEN RETURN false; END IF;
  RETURN @schema@.publish_owned_direct_answer(job,owner_token,authority_generation,evidence,fingerprint_wire,payload_wire);
END $$;
