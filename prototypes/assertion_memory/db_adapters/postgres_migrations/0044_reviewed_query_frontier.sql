-- One complete bounded source frontier. A missing projection is never empty.
CREATE FUNCTION @schema@.mixed_query_source_excluded(source text,actor text,m jsonb)
RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT coalesce((source LIKE 'codex://%' OR m->>'transport' IN ('codex-native-client','codex-desktop')
  OR m->>'ingest_provider'='codex') AND (
    coalesce(m->>'role',actor) IN ('tool','analysis','reasoning','system','developer')
    OR actor IN ('tool','system','developer','reasoning') OR actor LIKE 'tool:%'
    OR m->>'channel' IN ('analysis','reasoning') OR m->>'content_type'='reasoning'
    OR EXISTS (SELECT 1 FROM jsonb_each_text(m) e
        WHERE e.key IN ('type','message_type','payload_type','response_item_type') AND e.value
         IN ('function_call','function_call_output','tool_call','tool_result','custom_tool_call','custom_tool_call_output'))),false)
$$;

CREATE FUNCTION @schema@.map_mixed_query_scope(wanted_session text,wanted_scope text)
RETURNS TABLE(event jsonb,ordinal bigint,thought text,proofs jsonb)
LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 WITH RECURSIVE raw_scope AS MATERIALIZED (
   SELECT e.*, o.intake_ordinal, j.status,j.phase,j.extracted_ids,j.updated_at,j.error,j.lease_token,j.lease_until,
     @schema@.mixed_query_source_excluded(e.source,e.actor,e.metadata::jsonb) AS excluded,
     p.thought_id,p.version,pos.position
   FROM @schema@.memory_raw_events e
   LEFT JOIN @schema@.memory_source_order o ON o.event_id=e.id
   LEFT JOIN @schema@.memory_capture_jobs j ON j.event_id=e.id
   LEFT JOIN @schema@.memory_private_capture_thoughts p ON p.event_id=e.id
   LEFT JOIN @schema@.memory_private_producer_positions pos ON pos.event_id=e.id AND pos.session_id=e.session_id
   WHERE (e.session_id,e.scope)=(wanted_session,wanted_scope)
   ORDER BY e.id COLLATE "C" LIMIT 17
 ), admitted AS MATERIALIZED (
   SELECT r.* FROM raw_scope r
   WHERE r.intake_ordinal IS NOT NULL AND r.status='completed' AND r.lease_token IS NULL AND r.lease_until IS NULL
     AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals x WHERE x.queue_id='source' AND x.item_id=r.id)
     AND ((NOT r.excluded AND r.phase='done' AND r.error IS NULL
       AND ((r.extracted_ids::jsonb='[]'::jsonb AND r.thought_id IS NULL)
          OR (r.thought_id IS NOT NULL AND r.extracted_ids::jsonb=jsonb_build_array(r.thought_id))))
       OR (r.excluded AND r.phase='excluded' AND r.thought_id IS NULL AND r.extracted_ids::jsonb='[]'::jsonb
           AND r.error LIKE 'codex-visible-dialogue-only-v1:%'))
 ), paths(event_id,identity,depth,seen) AS (
   SELECT r.id,r.thought_id,0,ARRAY[r.thought_id] FROM admitted r
   JOIN @schema@.memory_thought_versions starter ON (starter.thought_id,starter.version)=(r.thought_id,r.version)
   WHERE NOT r.excluded AND EXISTS(SELECT 1 FROM jsonb_array_elements(starter.payload::jsonb->'bases') x
                                   WHERE x->>'event_id'=r.id)
   UNION ALL
   SELECT chain.event_id,a.canonical_id,chain.depth+1,chain.seen||a.canonical_id
   FROM paths chain JOIN @schema@.memory_thought_aliases a ON a.alias_id=chain.identity
   WHERE chain.depth<16 AND NOT a.canonical_id=ANY(chain.seen)
 ), heads AS MATERIALIZED (
   SELECT p.event_id,h.id,v.version,v.payload FROM paths p
   JOIN @schema@.memory_thoughts h ON h.id=p.identity
   JOIN @schema@.memory_thought_versions v ON (v.thought_id,v.version)=(h.id,h.current_version)
   WHERE NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_aliases a WHERE a.alias_id=h.id)
   AND v.payload::jsonb->'metadata'->>'verification'='accepted'
   AND NOT (v.payload::jsonb->'metadata' ? 'selection_context')
   AND v.payload::jsonb->'origin'->>'session_id'=wanted_session
   AND (v.payload::jsonb->'origin'->>'event_id') IN(SELECT id FROM admitted WHERE NOT excluded)
   AND EXISTS(SELECT 1 FROM jsonb_array_elements(v.payload::jsonb->'bases') b WHERE b->>'event_id'=p.event_id)
   AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(v.payload::jsonb->'bases') b
       WHERE b->>'event_id' IS NULL OR (b->>'event_id') NOT IN (SELECT id FROM admitted WHERE NOT excluded))
 ), material AS MATERIALIZED (
   SELECT r.intake_ordinal,
     CASE WHEN r.excluded THEN jsonb_build_object('frontier_marker','excluded','fingerprint',
            encode(sha256(convert_to(jsonb_build_array(r.id,r.phase,r.updated_at)::text,'UTF8')),'hex'))
          ELSE jsonb_build_object('id',r.id,'session_id',r.session_id,'turn_id',r.turn_id,'prompt',r.prompt,
              'actor',r.actor,'source',r.source,'scope',r.scope,'recorded_at',r.recorded_at,'metadata',r.metadata,'position',r.position)
      END AS event,
     h.payload,
     coalesce((SELECT jsonb_agg(to_jsonb(c)) FROM @schema@.memory_thought_reuse_checks c
                  WHERE (c.thought_id,c.version)=(h.id,h.version)),'[]'::jsonb) AS proofs
   FROM admitted r LEFT JOIN heads h ON h.event_id=r.id
   WHERE r.thought_id IS NULL OR h.id IS NOT NULL
 )
 SELECT m.event,m.intake_ordinal,m.payload,m.proofs FROM material m
 WHERE (SELECT count(*) FROM raw_scope) BETWEEN 1 AND 16
   AND (SELECT count(*) FROM material)=(SELECT count(*) FROM raw_scope)
 UNION ALL
 SELECT jsonb_build_object('frontier_marker','empty'),0::bigint,NULL::text,'[]'::jsonb
 WHERE NOT EXISTS(SELECT 1 FROM raw_scope)
 ORDER BY 2
$$;

CREATE OR REPLACE FUNCTION @schema@.private_question_candidates(n int)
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
  AND EXISTS(SELECT 1 FROM @schema@.map_mixed_query_scope(a.admitted_session,a.admitted_scope))
 ORDER BY j.created,j.id COLLATE "C" LIMIT least(greatest(coalesce(n,0),0),8)
$$;

CREATE OR REPLACE FUNCTION @schema@.freeze_resolved_capture_query(job text,owner_token text)
RETURNS TABLE(event jsonb,ordinal bigint,thought text,proofs jsonb) LANGUAGE sql SECURITY DEFINER STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT m.event,m.ordinal,m.thought,m.proofs
 FROM @schema@.memory_interactive_queries j
  JOIN @schema@.memory_query_effect_claims c ON c.job_id=j.id
  JOIN @schema@.memory_scoped_query_admission a ON a.job_id=j.id
  JOIN @schema@.memory_scoped_query_grants p ON p.selector=a.selector
  JOIN @schema@.memory_base_pg_contract b ON b.singleton=1
  JOIN @schema@.memory_database_clear_state g ON g.singleton=b.singleton
  CROSS JOIN LATERAL @schema@.map_mixed_query_scope(a.admitted_session,a.admitted_scope) m
 WHERE j.id=job AND j.state='running' AND j.claim_token=owner_token AND c.token=owner_token
  AND b.stage='@stage@' AND p.stage=b.stage AND p.active AND p.session_id=a.admitted_session AND p.scope=a.admitted_scope
  AND a.generation=g.revision AND c.generation=g.revision AND c.expires_at>statement_timestamp()
  AND g.revision='00000000000000000000000000000000'
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
 ORDER BY m.ordinal LIMIT 17
$$;

CREATE OR REPLACE FUNCTION @schema@.finish_private_reviewed_query_limit(job text,owner_token text,run_key text)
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
 INSERT INTO @schema@.memory_capture_session_fences VALUES(admitted.admitted_session) ON CONFLICT DO NOTHING;
 PERFORM 1 FROM @schema@.memory_capture_session_fences f WHERE f.session_id=admitted.admitted_session FOR UPDATE OF f;
 IF NOT FOUND THEN RETURN false; END IF;
 FOR graph_key IN SELECT DISTINCT ((s.thought::jsonb)->>'id') COLLATE "C"
   FROM @schema@.freeze_resolved_capture_query(job,owner_token) s WHERE s.thought IS NOT NULL ORDER BY 1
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

CREATE OR REPLACE FUNCTION @schema@.finish_private_reviewed_grounded_query(job text,owner_token text,run_key text,payload text,proof_wire text,edge_material_wire text,edge_wire text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE admitted record; work record; expected text; graph_key text; result_body jsonb;
 edge_material jsonb; edge jsonb; edge_key text; card jsonb; basis jsonb; proof jsonb; source_body jsonb; fragment text;
 base_id text; base_version int; new_id text; question text; answer text; start_at int; end_at int; cause text; stamp timestamptz;
BEGIN
 IF edge_material_wire IS NULL OR edge_wire IS NULL OR octet_length(edge_material_wire)>12000 OR octet_length(edge_wire)>12000 THEN RETURN false; END IF;
 IF payload IS NULL OR proof_wire IS NULL OR octet_length(payload)>65000 OR octet_length(proof_wire)>200000 THEN RETURN false; END IF;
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
 INSERT INTO @schema@.memory_capture_session_fences VALUES(admitted.admitted_session) ON CONFLICT DO NOTHING;
 PERFORM 1 FROM @schema@.memory_capture_session_fences f WHERE f.session_id=admitted.admitted_session FOR UPDATE OF f;
 IF NOT FOUND THEN RETURN false; END IF;
 FOR graph_key IN SELECT DISTINCT ((s.thought::jsonb)->>'id') COLLATE "C"
   FROM @schema@.freeze_resolved_capture_query(job,owner_token) s WHERE s.thought IS NOT NULL ORDER BY 1
 LOOP
   PERFORM 1 FROM @schema@.memory_graph_write_identities w WHERE w.thought_id=graph_key FOR UPDATE OF w;
   IF NOT FOUND THEN RETURN false; END IF;
 END LOOP;
 IF expected IS DISTINCT FROM @schema@.private_reviewed_query_frontier(job,owner_token)
   OR work.expires_at<=clock_timestamp() THEN RETURN false; END IF;

 card:=payload::jsonb; basis:=card->'bases'->0; proof:=proof_wire::jsonb;
 new_id:=card->>'id'; question:=card->>'question'; answer:=card->>'text';
 base_id:=basis->>'thought_id';
 IF new_id IS NULL OR new_id!~'^thought-[0-9a-f]{32}$' OR base_id IS NULL OR new_id=base_id
    OR (basis->>'version') IS NULL OR (basis->>'version')!~'^[1-9][0-9]{0,8}$'
    OR answer IS NULL OR btrim(answer)='' OR length(answer)>6000
    OR question IS NULL OR question IS DISTINCT FROM btrim(work.arguments::jsonb->>'query',' '||chr(9)||chr(10)||chr(13))
    OR (basis->'span'->>'start') IS NULL OR (basis->'span'->>'start')!~'^[0-9]{1,7}$'
    OR (basis->'span'->>'end') IS NULL OR (basis->'span'->>'end')!~'^[0-9]{1,7}$'
 THEN RETURN false; END IF;
 base_version:=(basis->>'version')::int;
 SELECT s.thought::jsonb INTO source_body FROM @schema@.freeze_resolved_capture_query(job,owner_token) s
 WHERE s.thought::jsonb->>'id'=base_id AND s.thought::jsonb->'version'=to_jsonb(base_version) LIMIT 1;
 IF NOT FOUND OR source_body->'metadata'->>'verification' IS DISTINCT FROM 'accepted' THEN RETURN false; END IF;
 start_at:=(basis->'span'->>'start')::int; end_at:=(basis->'span'->>'end')::int;
 IF end_at<=start_at OR end_at>length(source_body->>'text') THEN RETURN false; END IF;
 fragment:=substring(source_body->>'text' FROM start_at+1 FOR end_at-start_at);
 IF proof IS DISTINCT FROM jsonb_build_object('source',source_body,'span',basis->'span','text',fragment)
    OR basis IS DISTINCT FROM jsonb_build_object('thought_id',base_id,'version',base_version,
       'span',jsonb_build_object('start',start_at,'end',end_at),'meaning',fragment,
       'content_hash',encode(sha256(convert_to(proof_wire,'UTF8')),'hex'))
    OR card IS DISTINCT FROM jsonb_build_object('id',new_id,'version',1,'text',answer,'question',question,
          'origin','{"kind":"inference"}'::jsonb,'bases',jsonb_build_array(basis),
          'metadata','{"protocol":"unified-thought-v1","verification":"accepted"}'::jsonb,'created_at',card->>'created_at')
    OR card->>'created_at' IS NULL
    OR (card->>'created_at')::timestamptz NOT BETWEEN clock_timestamp()-interval '15 minutes' AND clock_timestamp()+interval '30 seconds'
    OR work.expires_at<=clock_timestamp()
 THEN RETURN false; END IF;
 edge_material:=jsonb_build_object('source_id',new_id,'source_version',1,'target_id',base_id,
      'target_version',base_version,'meaning','Thought rests on this reviewed evidence.',
      'source_span',NULL,'target_span',basis->'span','metadata','{"kind":"verified_thought_support"}'::jsonb);
 edge_key:='thought-link-'||encode(sha256(convert_to(edge_material_wire,'UTF8')),'hex');
 edge:=edge_wire::jsonb;
 IF edge_material_wire::jsonb IS DISTINCT FROM edge_material OR
    edge IS DISTINCT FROM edge_material||jsonb_build_object('id',edge_key,'created_at',card->>'created_at')
 THEN RETURN false; END IF;
 INSERT INTO @schema@.memory_graph_write_identities VALUES(new_id);
 INSERT INTO @schema@.memory_thought_versions VALUES(new_id,1,payload,encode(sha256(convert_to(payload,'UTF8')),'hex'));
 INSERT INTO @schema@.memory_thoughts VALUES(new_id,1);
 INSERT INTO @schema@.memory_thought_fts VALUES(new_id,answer,jsonb_build_array(question)::text);
 INSERT INTO @schema@.memory_thought_links VALUES(edge_key,new_id,1,base_id,base_version,edge_wire);
 stamp:=clock_timestamp(); cause:=jsonb_build_array('published',new_id,1)::text;
 INSERT INTO @schema@.memory_thought_work(thought_id,desired_version,status,available_at,action,desired_generation)
 VALUES(new_id,1,'pending',stamp,'consolidate',1);
 INSERT INTO @schema@.memory_thought_work_causes VALUES(new_id,cause,1,stamp);
 INSERT INTO @schema@.memory_thought_cause_sessions VALUES(new_id,cause,admitted.admitted_session);
 result_body:=jsonb_build_object('answer',answer,'answer_accepted',true,'answer_payload_complete',true,
       'answer_continuations','[]'::jsonb,'version_id',1,'view_id',new_id,'run_id',run_key,
       'query_snapshot',jsonb_build_object('scope',admitted.admitted_scope,'valid_as_of',NULL,'recorded_as_of',NULL),
       'thought',jsonb_build_object('id',new_id,'version',1,'created_at',card->'created_at',
         'origin',card->'origin','basis_count',1,'publication',NULL,'bases',card->'bases','questions',jsonb_build_array(question)));
 UPDATE @schema@.memory_interactive_queries SET state='completed',result=result_body::text,claim_token=NULL
 WHERE id=job AND claim_token=owner_token AND state='running';
 IF NOT FOUND THEN RAISE EXCEPTION 'grounded query lost owned receipt'; END IF;
 UPDATE @schema@.memory_private_reviewed_query_runs SET outcome='accepted',completed_at=clock_timestamp()
 WHERE job_id=job AND run_id=run_key AND outcome IS NULL;
 IF NOT FOUND THEN RAISE EXCEPTION 'grounded query lost owned trace'; END IF;
 UPDATE @schema@.memory_interactive_query_slots SET job_id=NULL WHERE job_id=job;
 DELETE FROM @schema@.memory_query_effect_claims WHERE job_id=job AND token=owner_token;
 RETURN true;
END $$;

CREATE OR REPLACE FUNCTION @schema@.finish_private_reviewed_grounded_exact(job text,owner_token text,run_key text)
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
 INSERT INTO @schema@.memory_capture_session_fences VALUES(admitted.admitted_session) ON CONFLICT DO NOTHING;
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
   SELECT (s.thought::jsonb)->>'id' AS id FROM @schema@.freeze_resolved_capture_query(job,owner_token) s WHERE s.thought IS NOT NULL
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

REVOKE ALL ON FUNCTION @schema@.map_mixed_query_scope(text,text),@schema@.mixed_query_source_excluded(text,text,jsonb) FROM PUBLIC;
