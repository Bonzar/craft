-- Stock reviewed in-place revision of a standalone scoped answer.
CREATE FUNCTION @schema@.private_reviewed_revision_targets(job text,owner_token text)
RETURNS TABLE(payload text) LANGUAGE sql SECURITY DEFINER STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT DISTINCT v.payload
 FROM @schema@.memory_scoped_query_admission a
 JOIN @schema@.memory_interactive_queries fresh ON fresh.id=a.job_id
 JOIN @schema@.memory_scoped_query_admission prior ON (prior.selector,prior.admitted_session,prior.admitted_scope,prior.generation)=
      (a.selector,a.admitted_session,a.admitted_scope,a.generation)
 JOIN @schema@.memory_interactive_queries old ON old.id=prior.job_id AND old.state='completed'
 JOIN @schema@.memory_private_reviewed_query_runs r ON r.job_id=old.id AND r.outcome='accepted'
 JOIN @schema@.memory_thoughts h ON h.id=old.result::jsonb->>'view_id' AND h.current_version=1
 JOIN @schema@.memory_thought_versions v ON (v.thought_id,v.version)=(h.id,h.current_version)
 WHERE a.job_id=job AND old.id<>job AND old.arguments::jsonb=fresh.arguments::jsonb
   AND (v.payload::jsonb->>'created_at')::timestamptz BETWEEN r.started_at AND r.completed_at
   AND v.payload::jsonb->'origin'='{"kind":"inference"}'::jsonb
   AND v.payload::jsonb->'metadata'='{"protocol":"unified-thought-v1","verification":"accepted"}'::jsonb
   AND v.payload::jsonb->>'question'=btrim(fresh.arguments::jsonb->>'query',' '||chr(9)||chr(10)||chr(13))
   AND old.result::jsonb->>'run_id'=r.run_id AND old.result::jsonb->'answer_accepted'='true'::jsonb
   AND old.result::jsonb->'thought'->'bases'=v.payload::jsonb->'bases'
   AND jsonb_array_length(v.payload::jsonb->'bases')=1
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_retirements x WHERE x.thought_id=h.id)
   AND EXISTS(SELECT 1 FROM @schema@.freeze_resolved_capture_query(job,owner_token) s
        WHERE s.thought::jsonb->>'id'=v.payload::jsonb->'bases'->0->>'thought_id'
          AND s.thought::jsonb->'version'=v.payload::jsonb->'bases'->0->'version')
   AND r.frontier IS DISTINCT FROM @schema@.private_reviewed_query_frontier(job,owner_token)
 LIMIT 2
$$;

CREATE FUNCTION @schema@.finish_private_reviewed_revision(job text,owner_token text,run_key text,prior_wire text,payload text,proofs_wire text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE admitted record; work record; expected text; graph_key text; result_body jsonb;
 card jsonb; prior jsonb; source_event jsonb; ground jsonb; history jsonb; basis jsonb; proof jsonb; src jsonb;
 answer_key text; current_text text; base_order bigint; new_order bigint; pins jsonb; pin_number int;
 quote text; l int; u int; stamp timestamptz; dep record; dep_keys text[]; observed_dep_keys text[]; cause text;
BEGIN
 IF prior_wire IS NULL OR payload IS NULL OR proofs_wire IS NULL
   OR greatest(octet_length(prior_wire),octet_length(payload),octet_length(proofs_wire))>300000 THEN RETURN false; END IF;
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

 prior:=prior_wire::jsonb; card:=payload::jsonb; pins:=proofs_wire::jsonb;
 answer_key:=prior->>'id'; current_text:=card->>'text';
 IF answer_key IS NULL OR answer_key!~'^thought-[0-9a-f]{32}$' OR prior->'version'<>'1'::jsonb
  OR current_text IS NULL OR btrim(current_text)='' OR char_length(current_text)>6000 OR current_text=prior->>'text'
  OR jsonb_typeof(card->'bases') IS DISTINCT FROM 'array' OR jsonb_array_length(card->'bases')<>2
  OR jsonb_typeof(pins) IS DISTINCT FROM 'array' OR jsonb_array_length(pins)<>2
  OR card IS DISTINCT FROM jsonb_build_object('id',answer_key,'version',2,'text',current_text,
    'question',prior->>'question','origin',prior->'origin','bases',card->'bases','metadata',prior->'metadata',
    'created_at',card->>'created_at')
  OR card->>'created_at' IS NULL
  OR (card->>'created_at')::timestamptz NOT BETWEEN clock_timestamp()-interval '15 minutes' AND clock_timestamp()+interval '30 seconds'
 THEN RETURN false; END IF;
 SELECT array_agg(DISTINCT d.dependent_id ORDER BY d.dependent_id) INTO dep_keys
 FROM @schema@.memory_thought_dependencies d WHERE d.dependency_id=answer_key AND d.dependent_id<>answer_key;
 IF coalesce(cardinality(dep_keys),0)>64 THEN RETURN false; END IF;
 FOR graph_key IN SELECT x.id COLLATE "C" FROM (
    SELECT s.thought::jsonb->>'id' AS id FROM @schema@.freeze_resolved_capture_query(job,owner_token) s WHERE s.thought IS NOT NULL
    UNION SELECT answer_key UNION SELECT unnest(dep_keys)
 ) x ORDER BY 1 LOOP
    PERFORM 1 FROM @schema@.memory_graph_write_identities g WHERE g.thought_id=graph_key FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
 END LOOP;
 SELECT array_agg(DISTINCT d.dependent_id ORDER BY d.dependent_id) INTO observed_dep_keys
 FROM @schema@.memory_thought_dependencies d WHERE d.dependency_id=answer_key AND d.dependent_id<>answer_key;
 IF observed_dep_keys IS DISTINCT FROM dep_keys
    OR expected IS DISTINCT FROM @schema@.private_reviewed_query_frontier(job,owner_token)
    OR work.expires_at<=clock_timestamp()
    OR (SELECT count(*) FROM @schema@.private_reviewed_revision_targets(job,owner_token))<>1
    OR NOT EXISTS(SELECT 1 FROM @schema@.private_reviewed_revision_targets(job,owner_token) t WHERE t.payload::jsonb=prior)
 THEN RETURN false; END IF;
 ground:=card->'bases'->0; history:=card->'bases'->1;
 SELECT s.event-'position',s.ordinal INTO source_event,new_order FROM @schema@.freeze_resolved_capture_query(job,owner_token) s
 WHERE s.event->>'id'=ground->>'event_id';
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT max(s.ordinal) INTO base_order FROM @schema@.freeze_resolved_capture_query(job,owner_token) s
 WHERE s.thought::jsonb->>'id'=prior->'bases'->0->>'thought_id'
       AND s.thought::jsonb->'version'=prior->'bases'->0->'version';
 IF base_order IS NULL OR new_order<=base_order THEN RETURN false; END IF;
 FOR pin_number IN 0..1 LOOP
    basis:=card->'bases'->pin_number; proof:=(pins->>pin_number)::jsonb;
    src:=CASE WHEN pin_number=0 THEN source_event ELSE prior END;
    IF jsonb_typeof(basis->'span') IS DISTINCT FROM 'object'
       OR (basis->'span'->>'start') IS NULL OR (basis->'span'->>'start')!~'^[0-9]{1,7}$'
       OR (basis->'span'->>'end') IS NULL OR (basis->'span'->>'end')!~'^[0-9]{1,7}$' THEN RETURN false;
    END IF;
    l:=(basis->'span'->>'start')::int; u:=(basis->'span'->>'end')::int;
    quote:=src->>CASE WHEN pin_number=0 THEN 'prompt' ELSE 'text' END;
    IF u<=l OR u>length(quote) THEN RETURN false; END IF;
    quote:=substring(quote FROM l+1 FOR u-l);
    IF proof IS DISTINCT FROM jsonb_build_object('source',src,'span',basis->'span','text',quote)
       OR basis IS DISTINCT FROM (
          CASE WHEN pin_number=0 THEN jsonb_build_object('event_id',src->>'id')
               ELSE jsonb_build_object('thought_id',answer_key,'version',1) END
          ||jsonb_build_object('span',jsonb_build_object('start',l,'end',u),'meaning',quote,
          'content_hash',encode(sha256(convert_to(pins->>pin_number,'UTF8')),'hex')))
    THEN RETURN false; END IF;
 END LOOP;
 stamp:=clock_timestamp();
 UPDATE @schema@.memory_thoughts SET current_version=2 WHERE id=answer_key AND current_version=1;
 IF NOT FOUND THEN RETURN false; END IF;
 INSERT INTO @schema@.memory_thought_versions VALUES(answer_key,2,payload,encode(sha256(convert_to(payload,'UTF8')),'hex'));
 UPDATE @schema@.memory_thought_fts SET text=current_text,question=jsonb_build_array(card->>'question')::text
 WHERE thought_id=answer_key;
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ045'; END IF;
 -- The self pin is immutable history, never an active graph edge. No provisional
 -- queue state or old dependency graph record may masquerade as a completed refresh.
 FOR dep IN SELECT d.dependent_id AS id,v.version,v.payload::jsonb AS body,d.dependency_version
   FROM @schema@.memory_thought_dependencies d JOIN @schema@.memory_thoughts h ON h.id=d.dependent_id
   JOIN @schema@.memory_thought_versions v ON (v.thought_id,v.version)=(h.id,h.current_version)
   WHERE d.dependency_id=answer_key AND d.dependent_id<>answer_key ORDER BY d.dependent_id COLLATE "C"
 LOOP
    IF dep.body->'origin'->>'event_id' IS NOT NULL OR dep.body->'metadata' ? 'selection_context'
      OR dep.body->'origin'->>'kind' IN('source_interpretation','legacy_assertion') THEN CONTINUE; END IF;
    IF nullif(dep.body->>'question','') IS NULL AND NOT EXISTS(
       SELECT 1 FROM @schema@.memory_thought_reuse_checks q WHERE (q.thought_id,q.version)=(dep.id,dep.version))
    THEN CONTINUE; END IF;
    IF dep.dependency_version<>1 OR dep.body->'origin'<>'{"kind":"inference"}'::jsonb
       OR dep.body->'metadata'<>'{"protocol":"unified-thought-v1","verification":"accepted"}'::jsonb
       OR dep.body->'bases'->0->>'thought_id' IS DISTINCT FROM answer_key
       OR dep.body->'bases'->0->'version' IS DISTINCT FROM '1'::jsonb
       OR jsonb_array_length(dep.body->'bases')<>1 OR nullif(dep.body->>'question','') IS NULL
       OR EXISTS(SELECT 1 FROM @schema@.memory_thought_work w WHERE w.thought_id=dep.id)
       OR EXISTS(SELECT 1 FROM @schema@.memory_thought_reuse_checks q WHERE (q.thought_id,q.version)=(dep.id,dep.version))
    THEN RAISE SQLSTATE 'PZ045'; END IF;
    cause:=jsonb_build_array('basis',answer_key,2)::text;
    INSERT INTO @schema@.memory_thought_work(thought_id,desired_version,status,available_at,action,desired_generation)
    VALUES(dep.id,dep.version,'pending',stamp,'refresh',1);
    INSERT INTO @schema@.memory_thought_work_causes VALUES(dep.id,cause,1,stamp);
    INSERT INTO @schema@.memory_thought_cause_sessions VALUES(dep.id,cause,admitted.admitted_session);
 END LOOP;
 result_body:=jsonb_build_object('answer',current_text,'answer_accepted',true,'answer_payload_complete',true,
       'answer_continuations','[]'::jsonb,'version_id',2,'view_id',answer_key,'run_id',run_key,
       'query_snapshot',jsonb_build_object('scope',admitted.admitted_scope,'valid_as_of',NULL,'recorded_as_of',NULL),
       'thought',jsonb_build_object('id',answer_key,'version',2,'created_at',card->'created_at',
         'origin',card->'origin','basis_count',2,'publication',NULL,'bases',card->'bases','questions',jsonb_build_array(card->>'question')));
 UPDATE @schema@.memory_interactive_queries SET state='completed',result=result_body::text,claim_token=NULL
 WHERE id=job AND claim_token=owner_token AND state='running';
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ045'; END IF;
 UPDATE @schema@.memory_private_reviewed_query_runs SET outcome='accepted',completed_at=stamp
 WHERE job_id=job AND run_id=run_key AND outcome IS NULL;
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ045'; END IF;
 UPDATE @schema@.memory_interactive_query_slots SET job_id=NULL WHERE job_id=job;
 DELETE FROM @schema@.memory_query_effect_claims WHERE job_id=job AND token=owner_token;
 RETURN true;
EXCEPTION WHEN SQLSTATE 'PZ045' THEN RETURN false;
END $$;

REVOKE ALL ON FUNCTION @schema@.private_reviewed_revision_targets(text,text),
 @schema@.finish_private_reviewed_revision(text,text,text,text,text,text) FROM PUBLIC;
