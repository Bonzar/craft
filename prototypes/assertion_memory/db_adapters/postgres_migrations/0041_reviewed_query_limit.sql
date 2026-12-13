-- Sanitized side receipt for one explicitly scoped, native-reviewed query run.
CREATE TABLE @schema@.memory_private_reviewed_query_runs(
 job_id text PRIMARY KEY REFERENCES @schema@.memory_interactive_queries(id),run_id text UNIQUE NOT NULL,
 frontier text NOT NULL CHECK(frontier~'^[0-9a-f]{64}$'),started_at timestamptz NOT NULL,
 completed_at timestamptz, outcome text CHECK(outcome IS NULL OR outcome IN ('knowledge_limit','accepted'))
);
REVOKE ALL ON @schema@.memory_private_reviewed_query_runs FROM PUBLIC;

CREATE FUNCTION @schema@.private_reviewed_query_frontier(job text,owner_token text)
RETURNS text LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT encode(sha256(convert_to(jsonb_agg(jsonb_build_array(s.event,s.ordinal,s.thought,
          (SELECT jsonb_agg(p.value ORDER BY p.value::text COLLATE "C") FROM jsonb_array_elements(s.proofs) p))
                                ORDER BY s.ordinal)::text,'UTF8')),'hex')
 FROM @schema@.freeze_resolved_capture_query(job,owner_token) s
 HAVING count(*) BETWEEN 1 AND 16
$$;

CREATE FUNCTION @schema@.begin_private_reviewed_query(job text,owner_token text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE frontier_key text; run_key text;
BEGIN
 frontier_key:=@schema@.private_reviewed_query_frontier(job,owner_token);
 IF frontier_key IS NULL THEN RETURN NULL; END IF;
 INSERT INTO @schema@.memory_private_reviewed_query_runs
 VALUES(job,replace(gen_random_uuid()::text,'-',''),frontier_key,clock_timestamp(),NULL,NULL)
 ON CONFLICT(job_id) DO NOTHING RETURNING run_id INTO run_key;
 RETURN run_key;
END $$;

CREATE FUNCTION @schema@.finish_private_reviewed_query_limit(job text,owner_token text,run_key text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE admitted record; work record; expected text; graph_key text; result_body jsonb;
 notice CONSTANT text:='В полученных материалах нет сведений для ответа на этот вопрос';
BEGIN
 IF owner_token IS NULL OR owner_token!~'^[0-9a-f]{32}$' OR run_key IS NULL OR run_key!~'^[0-9a-f]{32}$' THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
  JOIN @schema@.memory_database_clear_state g USING(singleton)
  JOIN @schema@.memory_processing_control ctl USING(singleton)
  WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000' AND ctl.paused=0
      AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
  FOR SHARE OF b,g,ctl;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT a.admitted_session,a.admitted_scope INTO admitted
 FROM @schema@.memory_scoped_query_admission a JOIN @schema@.memory_scoped_query_grants p ON p.selector=a.selector
 WHERE a.job_id=job AND p.active AND p.stage='@stage@' AND p.session_id=a.admitted_session AND p.scope=a.admitted_scope
   AND a.generation='00000000000000000000000000000000' FOR SHARE OF p;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT j.arguments,c.expires_at INTO work FROM @schema@.memory_interactive_queries j
  JOIN @schema@.memory_query_effect_claims c ON c.job_id=j.id
  WHERE j.id=job AND j.state='running' AND j.claim_token=owner_token AND c.token=owner_token
    AND c.generation='00000000000000000000000000000000'
  FOR UPDATE OF j,c;
 IF NOT FOUND OR work.expires_at<=clock_timestamp() THEN RETURN false; END IF;
 SELECT r.frontier INTO expected FROM @schema@.memory_private_reviewed_query_runs r
 WHERE r.job_id=job AND r.run_id=run_key AND r.outcome IS NULL FOR UPDATE OF r;
 IF NOT FOUND THEN RETURN false; END IF;

 -- Existing per-session source insertion fence, then exact graph identities, never a global queue lock.
 PERFORM 1 FROM @schema@.memory_capture_session_fences f WHERE f.session_id=admitted.admitted_session FOR UPDATE OF f;
 IF NOT FOUND THEN RETURN false; END IF;
 FOR graph_key IN SELECT DISTINCT ((s.thought::jsonb)->>'id') COLLATE "C"
   FROM @schema@.freeze_resolved_capture_query(job,owner_token) s ORDER BY 1
 LOOP
   PERFORM 1 FROM @schema@.memory_graph_write_identities w WHERE w.thought_id=graph_key FOR UPDATE OF w;
   IF NOT FOUND THEN RETURN false; END IF;
 END LOOP;
 IF expected IS DISTINCT FROM @schema@.private_reviewed_query_frontier(job,owner_token)
   OR work.expires_at<=clock_timestamp() THEN RETURN false; END IF;
 result_body:=jsonb_build_object('answer',notice,'answer_accepted',false,
   'answer_payload_complete',true,'answer_continuations','[]'::jsonb,
   'run_id',run_key,'knowledge_limit','No relevant evidence was found in admitted materials.',
   'answer_metadata',jsonb_build_object('notice',jsonb_build_object(
     'purpose','knowledge_limit_notice','scope','retrieved_material','text',notice,'notice_payload_complete',true)));
 UPDATE @schema@.memory_interactive_queries SET state='completed',result=result_body::text,claim_token=NULL
 WHERE id=job AND claim_token=owner_token AND state='running';
 IF NOT FOUND THEN RAISE EXCEPTION 'exact reviewed query no longer owned'; END IF;
 UPDATE @schema@.memory_private_reviewed_query_runs SET outcome='knowledge_limit',completed_at=clock_timestamp()
 WHERE job_id=job AND run_id=run_key AND outcome IS NULL;
 IF NOT FOUND THEN RAISE EXCEPTION 'exact reviewed query trace no longer owned'; END IF;
 UPDATE @schema@.memory_interactive_query_slots SET job_id=NULL WHERE job_id=job;
 DELETE FROM @schema@.memory_query_effect_claims WHERE job_id=job AND token=owner_token;
 RETURN true;
END $$;

CREATE FUNCTION @schema@.finish_private_reviewed_query_reuse(
 job text,owner_token text,run_key text,thought_key text,expected_payload text,resolved text,nominations text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF NOT EXISTS(SELECT 1 FROM @schema@.memory_private_reviewed_query_runs r
           WHERE r.job_id=job AND r.run_id=run_key AND r.outcome IS NULL) THEN RETURN false; END IF;
 IF NOT @schema@.reuse_resolved_capture_answer(job,owner_token,thought_key,expected_payload,resolved,nominations)
 THEN RETURN false; END IF;
 UPDATE @schema@.memory_interactive_queries j SET result=(j.result::jsonb||jsonb_build_object('run_id',run_key))::text
 WHERE j.id=job AND j.state='completed' AND j.result::jsonb->'answer_accepted'='true'::jsonb;
 IF NOT FOUND THEN RAISE EXCEPTION 'reviewed reuse receipt differs'; END IF;
 UPDATE @schema@.memory_private_reviewed_query_runs SET outcome='accepted',completed_at=clock_timestamp()
 WHERE job_id=job AND run_id=run_key AND outcome IS NULL;
 IF NOT FOUND THEN RAISE EXCEPTION 'reviewed reuse trace differs'; END IF;
 RETURN true;
END $$;

REVOKE ALL ON FUNCTION @schema@.private_reviewed_query_frontier(text,text),
 @schema@.begin_private_reviewed_query(text,text),
 @schema@.finish_private_reviewed_query_limit(text,text,text),
 @schema@.finish_private_reviewed_query_reuse(text,text,text,text,text,text,text) FROM PUBLIC;
