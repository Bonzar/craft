-- Internal evidence snapshot for a currently owned existing query. No new
-- caller-authored scope, backend fallback or graph mutation capability.
CREATE FUNCTION @schema@.freeze_owned_historical_graph(job text, owner_token text)
RETURNS jsonb LANGUAGE sql SECURITY DEFINER STABLE SET search_path=pg_catalog,pg_temp AS $$
WITH RECURSIVE permit AS MATERIALIZED (
 SELECT a.admitted_scope scope,a.admitted_session session_id
 FROM @schema@.memory_interactive_queries j
 JOIN @schema@.memory_query_effect_claims c ON c.job_id=j.id
 JOIN @schema@.memory_scoped_query_admission a ON a.job_id=j.id
 JOIN @schema@.memory_scoped_query_grants p ON p.selector=a.selector
 JOIN @schema@.memory_base_pg_contract b ON b.singleton=1
 JOIN @schema@.memory_database_clear_state g ON g.singleton=b.singleton
 JOIN @schema@.memory_processing_control ctl ON ctl.singleton=b.singleton
 WHERE j.id=job AND j.state='running' AND j.claim_token=owner_token AND c.token=owner_token
   AND b.stage='@stage@' AND p.stage=b.stage AND p.active
   AND (p.session_id,p.scope)=(a.admitted_session,a.admitted_scope)
   AND a.generation=g.revision AND c.generation=g.revision AND c.expires_at>statement_timestamp()
   AND EXISTS(SELECT 1 FROM @schema@.memory_interactive_query_slots slot WHERE slot.job_id=j.id)
   AND g.revision='00000000000000000000000000000000' AND ctl.paused=0
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
), raw AS MATERIALIZED (
 SELECT e.* FROM @schema@.memory_raw_events e
 JOIN permit p ON p.scope=e.scope AND p.session_id=e.session_id
 JOIN @schema@.memory_capture_jobs j ON j.event_id=e.id
 WHERE j.status='completed' AND j.phase='done' AND j.lease_token IS NULL AND j.lease_until IS NULL
   AND NOT @schema@.mixed_query_source_excluded(e.source,e.actor,e.metadata::jsonb)
 ORDER BY e.id COLLATE "C" LIMIT 257
), nodes AS MATERIALIZED (
 SELECT v.thought_id,v.version,v.payload::jsonb payload,h.current_version
 FROM @schema@.memory_thought_versions v LEFT JOIN @schema@.memory_thoughts h ON h.id=v.thought_id
 CROSS JOIN permit p
 WHERE coalesce(v.payload::jsonb->'origin'->>'scope',p.scope)=p.scope
    OR EXISTS(SELECT 1 FROM jsonb_array_elements(v.payload::jsonb->'bases') x WHERE x->>'event_id' IN(SELECT id FROM raw))
 ORDER BY v.thought_id COLLATE "C",v.version LIMIT 257
), closure(root,root_version,id,version) AS (
 SELECT n.thought_id,n.version,n.thought_id,n.version FROM nodes n
 UNION
 SELECT c.root,c.root_version,child.thought_id,child.version
 FROM closure c JOIN nodes n ON (n.thought_id,n.version)=(c.id,c.version)
 CROSS JOIN LATERAL jsonb_array_elements(n.payload->'bases') x
 JOIN nodes child ON child.thought_id=x->>'thought_id' AND child.version=(x->>'version')::integer
), allowed AS MATERIALIZED (
 SELECT n.thought_id,n.version
 FROM nodes n CROSS JOIN permit p
 WHERE NOT EXISTS (
   SELECT 1 FROM closure c JOIN nodes q ON (q.thought_id,q.version)=(c.id,c.version)
   WHERE (c.root,c.root_version)=(n.thought_id,n.version) AND (
     coalesce(q.payload->'origin'->>'scope',p.scope)<>p.scope
     OR coalesce(q.payload->'origin'->>'session_id',p.session_id)<>p.session_id
     OR q.payload->'metadata' ? 'legacy' -- legacy authority has not been ported
     OR (q.payload->'origin' ? 'event_id' AND NOT EXISTS(
          SELECT 1 FROM raw WHERE raw.id=q.payload->'origin'->>'event_id'))
     OR EXISTS(SELECT 1 FROM jsonb_array_elements(q.payload->'bases') x WHERE
          CASE WHEN x ? 'event_id' AND NOT x ? 'thought_id'
                      THEN NOT EXISTS(SELECT 1 FROM raw WHERE raw.id=x->>'event_id')
               WHEN x ? 'thought_id' AND NOT x ? 'event_id'
                      THEN NOT EXISTS(SELECT 1 FROM nodes d
                        WHERE d.thought_id=x->>'thought_id' AND d.version=(x->>'version')::integer)
               ELSE true END)
   )
 )
 AND EXISTS(
   SELECT 1 FROM closure c JOIN nodes q ON (q.thought_id,q.version)=(c.id,c.version)
   WHERE (c.root,c.root_version)=(n.thought_id,n.version) AND
     ((q.payload->'origin'->>'event_id') IN(SELECT id FROM raw)
       OR EXISTS(SELECT 1 FROM jsonb_array_elements(q.payload->'bases') x
                    WHERE x->>'event_id' IN(SELECT id FROM raw)))
 )
)
SELECT jsonb_build_object('scope',p.scope,'session_id',p.session_id,
 'nodes',coalesce((SELECT jsonb_agg(jsonb_build_array(n.payload,n.current_version,r.retired_at)
                        ORDER BY n.thought_id COLLATE "C",n.version)
    FROM nodes n JOIN allowed a USING(thought_id,version)
    LEFT JOIN @schema@.memory_thought_retirements r ON (r.thought_id,r.version)=(n.thought_id,n.current_version)),'[]'::jsonb),
 'raw',coalesce((SELECT jsonb_agg(to_jsonb(raw) ORDER BY id COLLATE "C") FROM raw),'[]'::jsonb))
FROM permit p
WHERE (SELECT count(*) FROM raw)<=256 AND (SELECT count(*) FROM nodes)<=256
 AND EXISTS(SELECT 1 FROM @schema@.map_mixed_query_scope(p.session_id,p.scope))
$$;

REVOKE ALL ON FUNCTION @schema@.freeze_owned_historical_graph(text,text) FROM PUBLIC;

-- A historical clock belongs to the normalized, immutable authenticated admission.
CREATE TABLE @schema@.memory_historical_query_pins(
 job_id text PRIMARY KEY REFERENCES @schema@.memory_interactive_queries(id),
 valid_as_of text, recorded_as_of text, frontier text CHECK(frontier~'^[0-9a-f]{64}$'),
 CHECK(valid_as_of IS NOT NULL OR recorded_as_of IS NOT NULL)
);
REVOKE ALL ON @schema@.memory_historical_query_pins FROM PUBLIC;

CREATE FUNCTION @schema@.admit_historical_query(sel text,wire text,request_id text,v text,r text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE requested jsonb; grant_row record; job text; request_key_value text; existing text;
 clock_pattern CONSTANT text:='^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}\+00:00$';
BEGIN
  IF (v IS NULL AND r IS NULL) OR (v IS NOT NULL AND v!~clock_pattern) OR (r IS NOT NULL AND r!~clock_pattern)
  THEN RETURN NULL; END IF;
  PERFORM v::timestamptz,r::timestamptz;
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
    INSERT INTO @schema@.memory_historical_query_pins VALUES(job,v,r,NULL);
    RETURN job;
  END IF;
  SELECT j.id,j.arguments INTO job,existing
    FROM @schema@.memory_interactive_queries j JOIN @schema@.memory_scoped_query_admission a ON a.job_id=j.id
    WHERE j.request_key=request_key_value AND a.selector=sel AND a.admitted_session=grant_row.session_id
      AND a.admitted_scope=grant_row.scope AND a.generation='00000000000000000000000000000000';
  RETURN CASE WHEN existing=wire AND EXISTS(
    SELECT 1 FROM @schema@.memory_historical_query_pins pin WHERE pin.job_id=job
    AND pin.valid_as_of IS NOT DISTINCT FROM v AND pin.recorded_as_of IS NOT DISTINCT FROM r)
    THEN job ELSE NULL END;
END $$;

CREATE FUNCTION @schema@.assert_current_query_admission(sel text,job text)
RETURNS boolean LANGUAGE sql SECURITY DEFINER STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT NOT EXISTS(SELECT 1 FROM @schema@.memory_historical_query_pins p
 JOIN @schema@.memory_scoped_query_admission a USING(job_id) WHERE p.job_id=job AND a.selector=sel)
$$;

CREATE FUNCTION @schema@.historical_query_inputs(job text,owner_token text)
RETURNS jsonb LANGUAGE sql SECURITY DEFINER STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT jsonb_build_array(p.valid_as_of,p.recorded_as_of)
 FROM @schema@.memory_historical_query_pins p WHERE p.job_id=job
 AND EXISTS (SELECT 1 FROM @schema@.memory_query_effect_claims c
             WHERE c.job_id=job AND c.token=owner_token AND c.expires_at>statement_timestamp())
$$;

CREATE FUNCTION @schema@.begin_historical_query(job text,owner_token text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE graph jsonb; run text;
BEGIN
 graph:=@schema@.freeze_owned_historical_graph(job,owner_token);
 IF graph IS NULL THEN RETURN NULL; END IF;
 UPDATE @schema@.memory_historical_query_pins SET frontier=encode(sha256(convert_to(graph::text,'UTF8')),'hex')
 WHERE job_id=job AND frontier IS NULL;
 IF NOT FOUND THEN RETURN NULL; END IF;
 run:=@schema@.begin_private_reviewed_query(job,owner_token);
 IF run IS NULL THEN RAISE EXCEPTION 'owned historical review unavailable'; END IF;
 RETURN jsonb_build_array(run,graph);
END $$;

CREATE FUNCTION @schema@.refuse_mixed_historical_receipt()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE pin record;
BEGIN
 SELECT valid_as_of,recorded_as_of INTO pin FROM @schema@.memory_historical_query_pins WHERE job_id=NEW.id;
 IF FOUND AND (NEW.result IS NULL OR NEW.result::jsonb->'query_snapshot'->>'valid_as_of' IS DISTINCT FROM pin.valid_as_of
                  OR NEW.result::jsonb->'query_snapshot'->>'recorded_as_of' IS DISTINCT FROM pin.recorded_as_of)
 THEN RAISE EXCEPTION 'historical receipt lost exact requested cutoffs'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER protect_historical_query_terminal BEFORE UPDATE OF result ON @schema@.memory_interactive_queries
 FOR EACH ROW WHEN (NEW.state='completed') EXECUTE FUNCTION @schema@.refuse_mixed_historical_receipt();

CREATE FUNCTION @schema@.historical_direct_visible(node jsonb,graph jsonb,v text,r text)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT coalesce(jsonb_array_length(node->'bases')=1 AND NOT node->'metadata' ? 'selection_context'
        AND node->'metadata'->>'verification'='accepted' AND raw.value IS NOT NULL
        AND (r IS NULL OR greatest((raw.value->>'recorded_at')::timestamptz,
             (node->>'created_at')::timestamptz,(node->'origin'->>'recorded_at')::timestamptz)<=r::timestamptz)
        AND (v IS NULL OR coalesce(node->'origin'->>'valid_at',node->'metadata'->>'valid_at',
                                   (raw.value->>'metadata')::jsonb->>'valid_at')::timestamptz<=v::timestamptz),false)
 FROM jsonb_array_elements(graph->'raw') raw WHERE raw.value->>'id'=node->'bases'->0->>'event_id'
$$;
REVOKE ALL ON FUNCTION @schema@.admit_historical_query(text,text,text,text,text),
 @schema@.assert_current_query_admission(text,text),@schema@.historical_query_inputs(text,text),@schema@.begin_historical_query(text,text),
 @schema@.refuse_mixed_historical_receipt(),@schema@.historical_direct_visible(jsonb,jsonb,text,text) FROM PUBLIC;

-- One native verified inference from one frozen admitted head. No corpus-negative claim.
CREATE FUNCTION @schema@.finish_owned_historical_answer(job text,owner_token text,run_key text,payload text,proof_wire text,edge_material_wire text,edge_wire text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE admitted record; work record; expected text; result_body jsonb; bound record; graph jsonb; context jsonb;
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

 SELECT valid_as_of,recorded_as_of,frontier INTO bound FROM @schema@.memory_historical_query_pins WHERE job_id=job;
 IF NOT FOUND OR bound.frontier IS NULL THEN RETURN false; END IF;
 context:=jsonb_build_object('scopes',jsonb_build_array(admitted.admitted_scope),
                            'valid_as_of',bound.valid_as_of,'recorded_as_of',bound.recorded_as_of);

 -- Existing per-session source insertion fence, then exact graph identities, never a global queue lock.
 PERFORM 1 FROM @schema@.memory_capture_session_fences f WHERE f.session_id=admitted.admitted_session FOR UPDATE OF f;
 IF NOT FOUND THEN RETURN false; END IF;
 -- Protect only the exact existing evidence identity named in this qualified
 -- answer. Read the scoped frontier after taking that short lock.
 card:=payload::jsonb;
 base_id:=card->'bases'->0->>'thought_id';
 IF base_id IS NULL OR base_id!~'^thought-[0-9a-f]{32}$' THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_graph_write_identities w WHERE w.thought_id=base_id FOR UPDATE OF w;
 IF NOT FOUND THEN RETURN false; END IF;
 graph:=@schema@.freeze_owned_historical_graph(job,owner_token);
 IF graph IS NULL OR bound.frontier IS DISTINCT FROM encode(sha256(convert_to(graph::text,'UTF8')),'hex')
   OR expected IS DISTINCT FROM @schema@.private_reviewed_query_frontier(job,owner_token)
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
 -- First supported publication: the exact single direct source; signed historical composites remain gated.
 SELECT e.value->0 INTO source_body FROM jsonb_array_elements(graph->'nodes') e
 WHERE e.value->0->>'id'=base_id AND e.value->0->'version'=to_jsonb(base_version)
   AND e.value->1<>'null'::jsonb AND e.value->2='null'::jsonb
   AND @schema@.historical_direct_visible(e.value->0,graph,bound.valid_as_of,bound.recorded_as_of)
   AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(graph->'nodes') newer
       WHERE newer.value->0->>'id'=base_id AND (newer.value->0->>'version')::int>base_version
         AND @schema@.historical_direct_visible(newer.value->0,graph,bound.valid_as_of,bound.recorded_as_of))
 LIMIT 1;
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
          'metadata',jsonb_build_object('protocol','unified-thought-v1','verification','accepted','selection_context',context),
          'created_at',card->>'created_at')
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
       'query_snapshot',jsonb_build_object('scope',admitted.admitted_scope,'valid_as_of',bound.valid_as_of,'recorded_as_of',bound.recorded_as_of),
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
REVOKE ALL ON FUNCTION @schema@.finish_owned_historical_answer(text,text,text,text,text,text,text) FROM PUBLIC;
