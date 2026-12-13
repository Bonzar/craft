-- Fresh request fast path for a previously verified standalone exact answer.
CREATE FUNCTION @schema@.finish_private_reviewed_grounded_exact(job text,owner_token text,run_key text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE admitted record; work record; expected text; graph_key text; result_body jsonb;
 candidates text[]; answer_key text; prior record; card jsonb; b jsonb; at_time timestamptz;
BEGIN
 IF owner_token IS NULL OR owner_token!~'^[0-9a-f]{32}$' OR run_key IS NULL OR run_key!~'^[0-9a-f]{32}$' THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
  JOIN @schema@.memory_database_clear_state g USING(singleton)
  JOIN @schema@.memory_processing_control ctl USING(singleton)
  WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000' AND ctl.paused=0
      AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
  FOR SHARE OF b,g,ctl;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT a.admitted_session,a.admitted_scope,a.selector,a.generation INTO admitted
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

 -- Reuse a semantic answer, not the prior request ID. The owning principal,
 -- complete ordered source+proof snapshot, and exact submitted question match.
 -- The old still-current answer and its source support must remain independently visible.
 at_time:=clock_timestamp();
 SELECT array_agg(candidate.id ORDER BY candidate.id COLLATE "C") INTO candidates
 FROM (
   SELECT DISTINCT q.result::jsonb->>'view_id' AS id
   FROM @schema@.memory_scoped_query_admission a
   JOIN @schema@.memory_private_reviewed_query_runs r ON r.job_id=a.job_id
   JOIN @schema@.memory_interactive_queries q ON q.id=r.job_id
   JOIN @schema@.memory_thoughts h ON h.id=q.result::jsonb->>'view_id' AND h.current_version=1
   JOIN @schema@.memory_thought_versions v ON (v.thought_id,v.version)=(h.id,1)
   WHERE a.selector=admitted.selector AND a.admitted_session=admitted.admitted_session AND a.admitted_scope=admitted.admitted_scope
     AND a.generation=admitted.generation AND q.id<>job AND r.outcome='accepted' AND r.frontier=expected
     AND q.state='completed' AND q.arguments::jsonb=work.arguments::jsonb
     AND q.result::jsonb->>'run_id'=r.run_id AND q.result::jsonb->'answer_accepted'='true'::jsonb
     AND q.result::jsonb->>'answer'=v.payload::jsonb->>'text'
     AND v.payload::jsonb->'origin'='{"kind":"inference"}'::jsonb
     AND v.payload::jsonb->>'question'=btrim(work.arguments::jsonb->>'query',' '||chr(9)||chr(10)||chr(13))
     AND v.payload::jsonb->'metadata'='{"protocol":"unified-thought-v1","verification":"accepted"}'::jsonb
     AND q.result::jsonb->'thought'->'bases'=v.payload::jsonb->'bases'
     AND (r.started_at AT TIME ZONE 'UTC')::date=(at_time AT TIME ZONE 'UTC')::date
     AND NOT EXISTS(
       SELECT 1 FROM @schema@.freeze_resolved_capture_query(job,owner_token) f
       LEFT JOIN pg_timezone_names tz ON tz.name=(f.event->>'metadata')::jsonb->>'timezone'
       WHERE ((f.event->>'metadata')::jsonb ? 'timezone') AND CASE WHEN tz.name IS NULL THEN true
         ELSE (r.started_at AT TIME ZONE tz.name)::date<>(at_time AT TIME ZONE tz.name)::date END)
     -- Only the receipt that actually published this standalone version can authorize it;
     -- replay receipts can never enlarge its clock context.
     AND (v.payload::jsonb->>'created_at')::timestamptz BETWEEN r.started_at AND r.completed_at
   LIMIT 2
 ) candidate;
 IF cardinality(candidates) IS DISTINCT FROM 1 THEN RETURN false; END IF;
 answer_key:=candidates[1];
 FOR graph_key IN SELECT entry.id COLLATE "C" FROM (
   SELECT (s.thought::jsonb)->>'id' AS id FROM @schema@.freeze_resolved_capture_query(job,owner_token) s
   UNION SELECT answer_key
 ) entry ORDER BY 1
 LOOP
   PERFORM 1 FROM @schema@.memory_graph_write_identities w WHERE w.thought_id=graph_key FOR UPDATE OF w;
   IF NOT FOUND THEN RETURN false; END IF;
 END LOOP;
 IF expected IS DISTINCT FROM @schema@.private_reviewed_query_frontier(job,owner_token)
   OR work.expires_at<=clock_timestamp() THEN RETURN false; END IF;


 SELECT v.payload::jsonb AS body INTO prior
 FROM @schema@.memory_thoughts h JOIN @schema@.memory_thought_versions v
  ON (v.thought_id,v.version)=(h.id,h.current_version)
 WHERE h.id=answer_key AND h.current_version=1
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_retirements r WHERE r.thought_id=h.id)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_aliases a WHERE a.alias_id=h.id);
 IF NOT FOUND THEN RETURN false; END IF;
 card:=prior.body; b:=card->'bases'->0;
 IF jsonb_array_length(card->'bases')<>1 OR b->>'thought_id' IS NULL OR b->>'content_hash' IS NULL
    OR NOT EXISTS(SELECT 1 FROM @schema@.freeze_resolved_capture_query(job,owner_token) s
         WHERE s.thought::jsonb->>'id'=b->>'thought_id' AND s.thought::jsonb->'version'=b->'version'
           AND b->>'meaning'=substring(s.thought::jsonb->>'text' FROM (b->'span'->>'start')::int+1
                                                    FOR (b->'span'->>'end')::int-(b->'span'->>'start')::int))
    OR NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_links l
       WHERE l.source_id=answer_key AND l.source_version=1 AND l.target_id=b->>'thought_id'
          AND l.target_version=(b->>'version')::int AND l.payload::jsonb->'target_span'=b->'span'
          AND l.payload::jsonb->'metadata'='{"kind":"verified_thought_support"}'::jsonb)
    OR work.expires_at<=clock_timestamp()
 THEN RETURN false; END IF;
 result_body:=jsonb_build_object('answer',card->>'text','answer_accepted',true,'answer_payload_complete',true,
       'answer_continuations','[]'::jsonb,'version_id',1,'view_id',answer_key,'run_id',run_key,
       'query_snapshot',jsonb_build_object('scope',admitted.admitted_scope,'valid_as_of',NULL,'recorded_as_of',NULL),
       'thought',jsonb_build_object('id',answer_key,'version',1,'created_at',card->'created_at',
         'origin',card->'origin','basis_count',1,'publication',NULL,'bases',card->'bases','questions',jsonb_build_array(card->>'question')));
 UPDATE @schema@.memory_interactive_queries SET state='completed',result=result_body::text,claim_token=NULL
 WHERE id=job AND claim_token=owner_token AND state='running';
 IF NOT FOUND THEN RAISE EXCEPTION 'grounded exact reuse lost owned receipt'; END IF;
 UPDATE @schema@.memory_private_reviewed_query_runs SET outcome='accepted',completed_at=clock_timestamp()
 WHERE job_id=job AND run_id=run_key AND outcome IS NULL;
 IF NOT FOUND THEN RAISE EXCEPTION 'grounded exact reuse lost owned trace'; END IF;
 UPDATE @schema@.memory_interactive_query_slots SET job_id=NULL WHERE job_id=job;
 DELETE FROM @schema@.memory_query_effect_claims WHERE job_id=job AND token=owner_token;
 RETURN true;
END $$;
REVOKE ALL ON FUNCTION @schema@.finish_private_reviewed_grounded_exact(text,text,text) FROM PUBLIC;
