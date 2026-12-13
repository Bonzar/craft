-- One native verified inference from one frozen admitted head. No corpus-negative claim.
CREATE FUNCTION @schema@.finish_private_reviewed_grounded_query(job text,owner_token text,run_key text,payload text,proof_wire text,edge_material_wire text,edge_wire text)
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
REVOKE ALL ON FUNCTION @schema@.finish_private_reviewed_grounded_query(text,text,text,text,text,text,text) FROM PUBLIC;
