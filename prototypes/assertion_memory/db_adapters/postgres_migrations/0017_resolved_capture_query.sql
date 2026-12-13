-- Exact captured provenance survives a native retired alias; never guess.
CREATE FUNCTION @schema@.map_resolved_capture_scope(wanted_session text,wanted_scope text)
RETURNS TABLE(event jsonb,ordinal bigint,thought text,proofs jsonb)
LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 WITH RECURSIVE raw_scope AS MATERIALIZED (
   SELECT e.id FROM @schema@.memory_raw_events e WHERE (e.session_id,e.scope)=(wanted_session,wanted_scope)
   ORDER BY e.id COLLATE "C" LIMIT 17
 ), paths(event_id,identity,depth,seen) AS (
   SELECT e.id,p.thought_id,0,ARRAY[p.thought_id]
   FROM raw_scope e
   JOIN @schema@.memory_private_capture_thoughts p ON p.event_id=e.id
   JOIN @schema@.memory_thought_versions starter ON (starter.thought_id,starter.version)=(p.thought_id,p.version)
   WHERE starter.payload::jsonb->'bases'->0->>'event_id'=e.id
   UNION ALL
   SELECT chain.event_id,alias.canonical_id,chain.depth+1,chain.seen||alias.canonical_id
   FROM paths chain JOIN @schema@.memory_thought_aliases alias ON alias.alias_id=chain.identity
   WHERE chain.depth<16 AND NOT alias.canonical_id=ANY(chain.seen)
 ), matched AS MATERIALIZED (
   SELECT e.id AS event_id,to_jsonb(e) AS event,o.intake_ordinal,v.thought_id,v.version,v.payload
   FROM paths p JOIN @schema@.memory_raw_events e ON e.id=p.event_id
   JOIN @schema@.memory_source_order o ON o.event_id=e.id
   JOIN @schema@.memory_capture_jobs j ON j.event_id=e.id AND j.status='completed' AND j.phase='done'
   JOIN @schema@.memory_thoughts h ON h.id=p.identity
   JOIN @schema@.memory_thought_versions v ON (v.thought_id,v.version)=(h.id,h.current_version)
   WHERE NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_aliases alias WHERE alias.alias_id=p.identity)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=e.id)
   AND v.payload::jsonb->'metadata'->>'verification'='accepted'
   AND NOT (v.payload::jsonb->'metadata' ? 'selection_context')
   AND v.payload::jsonb->'origin'->>'session_id'=wanted_session
   AND (v.payload::jsonb->'origin'->>'event_id') IN(SELECT id FROM raw_scope)
   AND EXISTS(SELECT 1 FROM jsonb_array_elements(v.payload::jsonb->'bases') b WHERE b->>'event_id'=e.id)
   AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(v.payload::jsonb->'bases') b
       WHERE b->>'event_id' IS NULL OR (b->>'event_id') NOT IN (SELECT id FROM raw_scope))
 )
 SELECT m.event,m.intake_ordinal,m.payload,coalesce((SELECT jsonb_agg(to_jsonb(checks))
    FROM @schema@.memory_thought_reuse_checks checks WHERE (checks.thought_id,checks.version)=(m.thought_id,m.version)),'[]')
 FROM matched m
 WHERE (SELECT count(*) FROM raw_scope) BETWEEN 1 AND 16
   AND (SELECT count(*) FROM matched)=(SELECT count(*) FROM raw_scope)
 ORDER BY m.intake_ordinal
$$;

CREATE FUNCTION @schema@.freeze_resolved_capture_query(job text,owner_token text)
RETURNS TABLE(event jsonb,ordinal bigint,thought text,proofs jsonb) LANGUAGE sql SECURITY DEFINER STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT m.event,m.ordinal,m.thought,m.proofs
 FROM @schema@.memory_interactive_queries j
  JOIN @schema@.memory_query_effect_claims c ON c.job_id=j.id
  JOIN @schema@.memory_scoped_query_admission a ON a.job_id=j.id
  JOIN @schema@.memory_scoped_query_grants p ON p.selector=a.selector
  JOIN @schema@.memory_base_pg_contract b ON b.singleton=1
  JOIN @schema@.memory_database_clear_state g ON g.singleton=b.singleton
  CROSS JOIN LATERAL @schema@.map_resolved_capture_scope(a.admitted_session,a.admitted_scope) m
 WHERE j.id=job AND j.state='running' AND j.claim_token=owner_token AND c.token=owner_token
  AND b.stage='@stage@' AND p.stage=b.stage AND p.active AND p.session_id=a.admitted_session AND p.scope=a.admitted_scope
  AND a.generation=g.revision AND c.generation=g.revision AND c.expires_at>statement_timestamp()
  AND g.revision='00000000000000000000000000000000'
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
 ORDER BY m.ordinal LIMIT 17
$$;

CREATE FUNCTION @schema@.reuse_resolved_capture_answer(job text,owner_token text,thought_key text,expected_payload text,resolved text,nominations text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE frozen record; job_row record; doc jsonb; result_body jsonb; asked text;
 pair jsonb; candidate_left record; candidate_right record; left_id text; right_id text;
 receipt jsonb; old_proofs jsonb; old_frontier text; authority_gen CONSTANT text:='00000000000000000000000000000000';
BEGIN
 IF owner_token IS NULL OR owner_token!~'^[0-9a-f]{32}$' OR expected_payload IS NULL
  OR nominations IS NULL OR octet_length(nominations)>4096 OR jsonb_typeof(nominations::jsonb)<>'array'
  OR jsonb_array_length(nominations::jsonb)>16 OR octet_length(expected_payload)>65000 OR resolved IS NULL OR char_length(resolved)>8000 OR btrim(resolved)=''
 THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
  JOIN @schema@.memory_database_clear_state g USING(singleton)
  JOIN @schema@.memory_processing_control ctl USING(singleton)
  WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision=authority_gen AND ctl.paused=0 FOR SHARE OF b,g,ctl;
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_scoped_query_admission a JOIN @schema@.memory_scoped_query_grants p ON p.selector=a.selector
    WHERE a.job_id=job AND a.generation=authority_gen AND p.active AND p.stage='@stage@'
    AND p.session_id=a.admitted_session AND p.scope=a.admitted_scope FOR SHARE OF p;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT j.arguments,c.expires_at INTO job_row FROM @schema@.memory_interactive_queries j
  JOIN @schema@.memory_query_effect_claims c ON c.job_id=j.id
  WHERE j.id=job AND j.state='running' AND j.claim_token=owner_token AND c.token=owner_token AND c.generation=authority_gen
  FOR UPDATE OF j,c;
 IF NOT FOUND OR job_row.expires_at<=clock_timestamp() THEN RETURN false; END IF;
 -- Frozen source, source completion, immutable head and ownership must all still agree.
 PERFORM 1 FROM @schema@.memory_graph_write_identities WHERE thought_id=thought_key FOR UPDATE;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT * INTO frozen FROM @schema@.freeze_resolved_capture_query(job,owner_token) rows
  WHERE rows.thought::jsonb->>'id'=thought_key ORDER BY rows.ordinal LIMIT 1;
 IF NOT FOUND OR frozen.thought<>expected_payload OR job_row.expires_at<=clock_timestamp() THEN RETURN false; END IF;
 doc:=frozen.thought::jsonb;
 IF doc->>'id' IS DISTINCT FROM thought_key THEN RETURN false; END IF;
 FOR pair IN SELECT value FROM jsonb_array_elements(nominations::jsonb)
 LOOP
   left_id:=pair->>'left_id'; right_id:=pair->>'right_id';
   IF left_id IS NULL OR right_id IS NULL OR left_id COLLATE "C">=right_id COLLATE "C"
     OR pair->'left_version' IS DISTINCT FROM to_jsonb(1) OR pair->'right_version' IS DISTINCT FROM to_jsonb(1)
   THEN RAISE SQLSTATE 'PZ021'; END IF;
   SELECT * INTO candidate_left FROM @schema@.freeze_resolved_capture_query(job,owner_token) candidate
    WHERE candidate.thought::jsonb->>'id'=left_id AND candidate.thought::jsonb->>'version'='1' LIMIT 1;
   IF NOT FOUND THEN RAISE SQLSTATE 'PZ021'; END IF;
   SELECT * INTO candidate_right FROM @schema@.freeze_resolved_capture_query(job,owner_token) candidate
    WHERE candidate.thought::jsonb->>'id'=right_id AND candidate.thought::jsonb->>'version'='1' LIMIT 1;
   IF NOT FOUND OR (candidate_left.event->>'actor',candidate_left.event->>'source') IS DISTINCT FROM
        (candidate_right.event->>'actor',candidate_right.event->>'source') THEN RAISE SQLSTATE 'PZ021'; END IF;
   INSERT INTO @schema@.memory_thought_pair_reviews(id,left_id,left_version,right_id,right_version,session_id,
     scope,status,available_at,added_at)
   VALUES(replace(gen_random_uuid()::text,'-',''),left_id,1,right_id,1,candidate_left.event->>'session_id',candidate_left.event->>'scope',
          'pending',clock_timestamp(),clock_timestamp()) ON CONFLICT ON CONSTRAINT memory_thought_pair_reviews_left_id_right_id_key DO NOTHING;
 END LOOP;
 asked:=job_row.arguments::jsonb->>'query';
 SELECT proofs::jsonb,frontier INTO old_proofs,old_frontier FROM @schema@.memory_thought_reuse_checks
  WHERE thought_id=thought_key AND version=(doc->>'version')::int AND question=resolved FOR UPDATE;
 old_proofs:=coalesce(old_proofs,'[]'::jsonb);
 old_frontier:=coalesce(old_frontier,'');
 IF NOT EXISTS(SELECT 1 FROM jsonb_array_elements(old_proofs) p WHERE p->>'kind'='answer_receipt'
      AND p->>'asked'=asked AND p->'scopes'=jsonb_build_array(frozen.event->>'scope')) THEN
   receipt:=jsonb_build_object('kind','answer_receipt','asked',asked,
     'scopes',jsonb_build_array(frozen.event->>'scope'),'answered_at',
     to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00');
   INSERT INTO @schema@.memory_thought_reuse_checks AS proofs
     VALUES(thought_key,(doc->>'version')::int,resolved,old_frontier,(old_proofs||jsonb_build_array(receipt))::text)
     ON CONFLICT(thought_id,version,question) DO UPDATE SET proofs=excluded.proofs;
 END IF;
 result_body:=jsonb_build_object('answer',doc->>'text','answer_accepted',true,'answer_payload_complete',true,
     'answer_continuations','[]'::jsonb,'version_id',doc->'version','view_id',thought_key,'query_snapshot',
     jsonb_build_object('scope',frozen.event->>'scope','valid_as_of',NULL,'recorded_as_of',NULL),'thought',
     jsonb_build_object('id',thought_key,'version',doc->'version','created_at',doc->'created_at','origin',doc->'origin',
     'basis_count',jsonb_array_length(doc->'bases'),'publication',NULL,'bases',doc->'bases','questions',jsonb_build_array(resolved)));
 UPDATE @schema@.memory_interactive_queries SET state='completed',result=result_body::text,claim_token=NULL
    WHERE id=job AND claim_token=owner_token AND state='running';
 IF NOT FOUND THEN RAISE EXCEPTION 'exact captured-query receipt no longer owned'; END IF;
 UPDATE @schema@.memory_interactive_query_slots SET job_id=NULL WHERE job_id=job;
 DELETE FROM @schema@.memory_query_effect_claims WHERE job_id=job AND token=owner_token;
 RETURN true;
EXCEPTION WHEN SQLSTATE 'PZ021' THEN RETURN false;
END $$;

CREATE FUNCTION @schema@.next_resolved_capture_query()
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
  AND EXISTS(SELECT 1 FROM @schema@.map_resolved_capture_scope(a.admitted_session,a.admitted_scope))
 ORDER BY j.created,j.id COLLATE "C" LIMIT 1
$$;

CREATE FUNCTION @schema@.claim_ready_resolved_capture_query(job text,seconds int)
RETURNS TABLE(token text, arguments text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
  PERFORM 1 FROM @schema@.memory_base_pg_contract b
   JOIN @schema@.memory_database_clear_state g USING(singleton)
   JOIN @schema@.memory_processing_control ctl USING(singleton)
  WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
    AND ctl.paused=0 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
  FOR SHARE OF b,g,ctl;
  IF NOT FOUND OR @schema@.next_resolved_capture_query() IS DISTINCT FROM job THEN RETURN; END IF;
  RETURN QUERY SELECT * FROM @schema@.claim_scoped_query(job,seconds);
END $$;

