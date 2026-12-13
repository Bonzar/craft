-- One native dependent refresh: one exact changed basis and one parent question.
CREATE TABLE @schema@.memory_thought_dependencies(
 dependent_id text NOT NULL,dependency_id text NOT NULL,dependency_version int NOT NULL,
 PRIMARY KEY(dependent_id,dependency_id,dependency_version),
 FOREIGN KEY(dependency_id,dependency_version) REFERENCES @schema@.memory_thought_versions(thought_id,version)
);
CREATE INDEX memory_thought_dependency_lookup ON @schema@.memory_thought_dependencies(dependency_id,dependent_id);

CREATE FUNCTION @schema@.next_private_refresh()
RETURNS TABLE(thought_id text,generation bigint) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT w.thought_id,w.desired_generation FROM @schema@.memory_thought_work w
  JOIN @schema@.memory_base_pg_contract b ON b.singleton=1
  JOIN @schema@.memory_database_clear_state g ON g.singleton=b.singleton
  JOIN @schema@.memory_processing_control c ON c.singleton=b.singleton
 WHERE b.stage='@stage@' AND g.revision='00000000000000000000000000000000' AND c.paused=0
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND w.status='pending' AND w.action='refresh' AND w.available_at<=statement_timestamp()
   AND w.desired_generation>w.completed_generation
 ORDER BY w.available_at,w.thought_id COLLATE "C" LIMIT 1
$$;
CREATE FUNCTION @schema@.freeze_private_refresh(parent text,request_generation bigint,owner_token text)
RETURNS TABLE(parent_wire text,old_child_wire text,child_wire text,cause_wire text,source_session text,source_event jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT p.payload,prior.payload,child.payload,cause.cause,e.session_id,to_jsonb(e)
 FROM @schema@.memory_thought_work w
  JOIN @schema@.memory_thoughts parent_head ON parent_head.id=w.thought_id AND parent_head.current_version=w.desired_version
  JOIN @schema@.memory_thought_versions p ON p.thought_id=parent_head.id AND p.version=parent_head.current_version
  JOIN @schema@.memory_thought_work_causes cause ON cause.thought_id=w.thought_id
    AND cause.generation>w.completed_generation AND cause.generation<=w.claimed_generation
  JOIN @schema@.memory_thoughts child_head ON child_head.id=cause.cause::jsonb->>1
     AND child_head.current_version::text=cause.cause::jsonb->>2
  JOIN @schema@.memory_thought_versions child ON child.thought_id=child_head.id AND child.version=child_head.current_version
  JOIN @schema@.memory_thought_versions prior ON prior.thought_id=child_head.id
     AND prior.version::text=p.payload::jsonb->'bases'->0->>'version'
  JOIN @schema@.memory_private_capture_thoughts source ON source.thought_id=child.thought_id AND source.version=child.version
  JOIN @schema@.memory_raw_events e ON e.id=source.event_id
  JOIN @schema@.memory_capture_jobs done ON done.event_id=e.id AND done.status='completed' AND done.phase='done'
  JOIN @schema@.memory_base_pg_contract b ON b.singleton=1
  JOIN @schema@.memory_database_clear_state g ON g.singleton=b.singleton
  JOIN @schema@.memory_processing_control ctl ON ctl.singleton=b.singleton
 WHERE w.thought_id=parent AND w.status='running' AND w.action='refresh'
  AND w.claimed_generation=request_generation AND w.lease_token=owner_token AND w.lease_until>statement_timestamp()
  AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000' AND ctl.paused=0
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=e.id)
  AND cause.cause::jsonb=jsonb_build_array('basis',child.thought_id,child.version)
  AND prior.version<child.version
  AND jsonb_array_length(p.payload::jsonb->'bases')=1
  AND p.payload::jsonb->'bases'->0->>'thought_id'=child.thought_id
  AND child.payload::jsonb->'origin'->>'event_id'=e.id
  AND child.payload::jsonb->'origin'->>'kind'='source_interpretation'
  AND child.payload::jsonb->'metadata'->>'verification'='accepted'
  AND child.payload::jsonb->'bases'->0->>'event_id'=e.id
  AND p.payload::jsonb->'origin'=jsonb_build_object('kind','inference')
  AND p.payload::jsonb->'metadata'=jsonb_build_object('protocol','unified-thought-v1','verification','accepted')
  AND nullif(p.payload::jsonb->>'question','') IS NOT NULL
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_reuse_checks proof WHERE proof.thought_id=p.thought_id AND proof.version=p.version)
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_dependencies d WHERE d.dependency_id=p.thought_id AND d.dependent_id<>p.thought_id)
  AND (SELECT count(*) FROM @schema@.memory_thought_work_causes x
      WHERE x.thought_id=w.thought_id AND x.generation>w.completed_generation AND x.generation<=w.claimed_generation)=1
  AND (SELECT array_agg(cs.session_id) FROM @schema@.memory_thought_cause_sessions cs
       WHERE cs.thought_id=w.thought_id AND cs.cause=cause.cause)=ARRAY[e.session_id]
$$;

CREATE FUNCTION @schema@.publish_private_refresh(parent text,generation bigint,owner_token text,
 expected_parent text,expected_child text,expected_cause text,
 fingerprint_wire text,payload_wire text,frontier_wire text,changed boolean)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE frozen record; owned record; p jsonb; child jsonb; updated jsonb; span jsonb; expected_metadata jsonb;
 quote text; pin text; selected_id text; newversion int; childversion int; topic text; answer text;
 s int; f int; stamp text; frontier text; locked_rows int;
BEGIN
 IF owner_token IS NULL OR owner_token!~'^[0-9a-f]{32}$' OR changed IS NULL
  OR expected_parent IS NULL OR expected_child IS NULL OR expected_cause IS NULL
  OR fingerprint_wire IS NULL OR payload_wire IS NULL OR frontier_wire IS NULL
  OR greatest(octet_length(expected_parent),octet_length(expected_child),octet_length(payload_wire),
              octet_length(fingerprint_wire),octet_length(frontier_wire))>65000
 THEN RETURN 'denied'; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
  JOIN @schema@.memory_database_clear_state g USING(singleton)
  JOIN @schema@.memory_processing_control c USING(singleton)
  WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
    AND c.paused=0 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover) FOR SHARE OF b,g,c;
 IF NOT FOUND THEN RETURN 'denied'; END IF;
 child:=expected_child::jsonb; selected_id:=child->>'id';
 IF selected_id IS NULL OR selected_id=parent THEN RETURN 'denied'; END IF;
 -- Match graph-first ordering of native follow-ups. Never lock while reviewing.
 PERFORM thought_id FROM @schema@.memory_graph_write_identities WHERE thought_id IN(parent,selected_id)
    ORDER BY thought_id COLLATE "C" FOR UPDATE;
 GET DIAGNOSTICS locked_rows=ROW_COUNT;
 IF locked_rows<>2 THEN RETURN 'denied'; END IF;
 SELECT w.lease_until,w.desired_generation INTO owned FROM @schema@.memory_thought_work w
  WHERE w.thought_id=parent AND w.claimed_generation=generation AND w.lease_token=owner_token
  AND w.status='running' FOR UPDATE;
 IF NOT FOUND OR owned.lease_until IS NULL OR owned.lease_until<=clock_timestamp() THEN RETURN 'denied'; END IF;
 SELECT * INTO frozen FROM @schema@.freeze_private_refresh(parent,generation,owner_token);
 IF NOT FOUND THEN RETURN 'denied'; END IF;
 IF (frozen.parent_wire,frozen.child_wire,frozen.cause_wire) IS DISTINCT FROM (expected_parent,expected_child,expected_cause)
   THEN RETURN 'stale'; END IF;
 p:=frozen.parent_wire::jsonb;
 updated:=payload_wire::jsonb;
 span:=updated->'bases'->0->'span';
 IF jsonb_typeof(span) IS DISTINCT FROM 'object' OR span->>'start' IS NULL OR span->>'start'!~'^[0-9]{1,7}$'
 OR span->>'end' IS NULL OR span->>'end'!~'^[0-9]{1,7}$' THEN RETURN 'denied'; END IF;
 s:=(span->>'start')::int; f:=(span->>'end')::int;
 IF f<=s OR f>char_length(child->>'text') THEN RETURN 'denied'; END IF;
 quote:=substring(child->>'text' FROM s+1 FOR f-s);
 pin:=encode(sha256(convert_to(fingerprint_wire,'UTF8')),'hex');
 topic:=p->>'question'; newversion:=(p->>'version')::int+1; childversion:=(child->>'version')::int;
 answer:=updated->>'text';
 expected_metadata:=jsonb_build_object('protocol','unified-thought-v1','verification','accepted');
 IF NOT changed THEN expected_metadata:=expected_metadata||jsonb_build_object('meaning_version',newversion-1); END IF;
 IF answer IS NULL OR btrim(answer)='' OR char_length(answer)>6000 OR (NOT changed AND answer<>p->>'text')
 OR fingerprint_wire::jsonb IS DISTINCT FROM jsonb_build_object('source',child,'span',span,'text',quote)
 OR frontier_wire::jsonb IS DISTINCT FROM jsonb_build_array(answer,updated->'bases',jsonb_build_array(topic))
 OR updated IS DISTINCT FROM jsonb_build_object('id',parent,'version',newversion,'text',answer,
      'question',CASE WHEN changed THEN NULL ELSE topic END,'origin',jsonb_build_object('kind','inference'),
      'bases',jsonb_build_array(jsonb_build_object('thought_id',selected_id,'version',childversion,
       'span',jsonb_build_object('start',s,'end',f),'meaning',quote,'content_hash',pin)),
      'metadata',expected_metadata,'created_at',updated->>'created_at')
 OR updated->>'created_at' IS NULL OR
 (updated->>'created_at')::timestamptz NOT BETWEEN clock_timestamp()-interval '15 minutes' AND clock_timestamp()+interval '30 seconds'
 THEN RETURN 'denied'; END IF;
 IF owned.lease_until<=clock_timestamp() THEN RETURN 'denied'; END IF;
 INSERT INTO @schema@.memory_thought_versions VALUES(parent,newversion,payload_wire,encode(sha256(convert_to(payload_wire,'UTF8')),'hex'));
 UPDATE @schema@.memory_thoughts SET current_version=newversion WHERE id=parent;
 UPDATE @schema@.memory_thought_fts SET text=answer,question=jsonb_build_array(topic)::text WHERE thought_id=parent;
 DELETE FROM @schema@.memory_thought_dependencies WHERE dependent_id=parent;
 INSERT INTO @schema@.memory_thought_dependencies VALUES(parent,selected_id,childversion);
 frontier:='whole-refresh:'||encode(sha256(convert_to(frontier_wire,'UTF8')),'hex');
 stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
 INSERT INTO @schema@.memory_thought_reuse_checks VALUES(parent,newversion,topic,frontier,
   jsonb_build_array(jsonb_build_object('frontier',frontier,'context',NULL,
       'first_checked_at',stamp,'checked_at',stamp))::text);
 UPDATE @schema@.memory_thought_work SET completed_version=newversion,completed_generation=generation,
    status=CASE WHEN desired_generation>generation THEN 'pending' ELSE 'completed' END,
    attempts=0,lease_token=NULL,lease_until=NULL,error=NULL
 WHERE thought_id=parent AND claimed_generation=generation AND lease_token=owner_token;
 IF NOT FOUND THEN RAISE EXCEPTION 'exact refresh receipt no longer owned'; END IF;
 RETURN 'completed';
END $$;

CREATE FUNCTION @schema@.verify_private_refresh_workflow(worker_digest text,refresh_digest text)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT EXISTS(
   SELECT 1 FROM @schema@.memory_base_pg_contract b
    JOIN @schema@.memory_database_clear_state g USING(singleton)
    JOIN @schema@.memory_processing_control c USING(singleton)
    JOIN @schema@.memory_queue_processing_policy p USING(singleton)
   WHERE b.singleton=1 AND b.stage='@stage@' AND b.schema_version=1
      AND b.adapter_version='base-pg-core-contract-v1' AND g.revision='00000000000000000000000000000000'
      AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
      AND p.revision~'^[0-9a-f]{32}$' AND p.revision<>g.revision
      AND p.document::jsonb='{"mode":"all","included_session_ids":[],"excluded_session_ids":[],"added_from":null,"added_through":null}'::jsonb
      AND (SELECT count(*) FROM @schema@.memory_base_pg_migrations)=7
      AND EXISTS(SELECT 1 FROM @schema@.memory_base_pg_migrations WHERE version=6 AND digest=worker_digest)
      AND EXISTS(SELECT 1 FROM @schema@.memory_base_pg_migrations WHERE version=7 AND digest=refresh_digest))
$$;
