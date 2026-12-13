-- Narrow direct-user raw source publication. Other evidence and all updates fail closed.
CREATE TABLE @schema@.memory_raw_events(
  id text PRIMARY KEY,session_id text NOT NULL,turn_id text NOT NULL,prompt text NOT NULL,
  actor text NOT NULL,source text NOT NULL,scope text NOT NULL,recorded_at text NOT NULL,metadata text NOT NULL
);
CREATE TABLE @schema@.memory_graph_write_identities(thought_id text PRIMARY KEY);
CREATE TABLE @schema@.memory_thoughts(id text PRIMARY KEY,current_version int NOT NULL);
CREATE TABLE @schema@.memory_thought_versions(
  thought_id text NOT NULL,version int NOT NULL,payload text NOT NULL,content_hash text NOT NULL,
  PRIMARY KEY(thought_id,version)
);
CREATE TABLE @schema@.memory_thought_fts(thought_id text PRIMARY KEY,text text NOT NULL,question text NOT NULL);
CREATE TABLE @schema@.memory_test_queue_removals(queue_id text,item_id text,PRIMARY KEY(queue_id,item_id));
CREATE TABLE @schema@.memory_query_effect_claims(
  job_id text PRIMARY KEY REFERENCES @schema@.memory_interactive_queries(id) ON DELETE RESTRICT,
  token text NOT NULL CHECK(token~'^[0-9a-f]{32}$'), generation text NOT NULL,
  expires_at timestamptz NOT NULL
);
CREATE FUNCTION @schema@.publish_owned_direct_answer(
  job text, owner_token text, authority_generation text, evidence text,
  fingerprint_wire text, payload_wire text
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
  q record; src record; graph jsonb; fingerprint jsonb; basis jsonb;
  thought text; answer text; question text; wire_question text; pin text; span jsonb;
  begin_at int; end_at int; excerpt text; accepted jsonb; cause_key text; now_at timestamptz;
BEGIN
  IF owner_token IS NULL OR owner_token !~ '^[0-9a-f]{32}$'
     OR authority_generation IS DISTINCT FROM '00000000000000000000000000000000'
     OR evidence IS NULL OR evidence='' OR octet_length(fingerprint_wire)>5000000
     OR octet_length(payload_wire)>65000 OR payload_wire IS NULL OR fingerprint_wire IS NULL
  THEN RETURN false; END IF;
  -- Initial-only; lock authority before job and exact evidence rows.
  PERFORM 1 FROM @schema@.memory_base_pg_contract b JOIN @schema@.memory_database_clear_state g USING(singleton)
    WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision=authority_generation
      AND NOT EXISTS (SELECT 1 FROM @schema@.memory_database_clear_cutover)
    FOR SHARE OF b,g;
  IF NOT FOUND THEN RETURN false; END IF;
  SELECT j.arguments, claim.expires_at INTO q
    FROM @schema@.memory_interactive_queries j
    JOIN @schema@.memory_query_effect_claims claim ON claim.job_id=j.id
    WHERE j.id=job AND j.state='running' AND j.claim_token=owner_token
      AND claim.token=owner_token AND claim.generation=authority_generation FOR UPDATE OF j,claim;
  IF NOT FOUND OR q.expires_at<=clock_timestamp() THEN RETURN false; END IF;

  SELECT e.* INTO src FROM @schema@.memory_raw_events e JOIN @schema@.memory_capture_jobs j ON j.event_id=e.id
   WHERE e.id=evidence AND e.session_id=q.arguments::jsonb->>'request_session_id'
     AND e.scope=q.arguments::jsonb->>'scope' AND e.actor='user' AND e.source NOT LIKE 'codex://%'
     AND e.metadata::jsonb='{}'::jsonb AND j.status='completed' AND j.phase='done'
     AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=e.id)
     FOR SHARE OF e,j;
  IF NOT FOUND THEN RETURN false; END IF;
  -- Python passes exact native canonical bytes. Validate every semantic
  -- field before storing those bytes and their native SHA-256 identity.
  graph := payload_wire::jsonb;
  fingerprint := fingerprint_wire::jsonb;
  basis := graph->'bases'->0;
  span := basis->'span';
  thought := graph->>'id'; answer := graph->>'text'; question := graph->>'question';
  wire_question := btrim(q.arguments::jsonb->>'query', ' '||chr(9)||chr(10)||chr(13));
  IF thought IS NULL OR thought !~ '^thought-[0-9a-f]{32}$' OR answer IS NULL
     OR char_length(answer)>6000 OR btrim(answer)='' OR question IS NULL OR question=''
     OR question IS DISTINCT FROM wire_question
     OR jsonb_typeof(span) IS DISTINCT FROM 'object'
     OR (span->>'start') IS NULL OR span->>'start' !~ '^[0-9]{1,7}$'
     OR (span->>'end') IS NULL OR span->>'end' !~ '^[0-9]{1,7}$'
  THEN RETURN false; END IF;
  begin_at := (span->>'start')::int; end_at := (span->>'end')::int;
  IF end_at<=begin_at OR end_at>char_length(src.prompt) THEN RETURN false; END IF;
  excerpt := substring(src.prompt FROM begin_at+1 FOR end_at-begin_at);
  pin := encode(sha256(convert_to(fingerprint_wire,'UTF8')),'hex');
  IF fingerprint IS DISTINCT FROM jsonb_build_object('source',to_jsonb(src),'span',span,'text',excerpt)
     OR graph IS DISTINCT FROM jsonb_build_object('id',thought,'version',1,'text',answer,'question',question,
             'origin',jsonb_build_object('kind','inference'),
             'bases',jsonb_build_array(jsonb_build_object('event_id',evidence,'span',jsonb_build_object('start',begin_at,'end',end_at),
                           'meaning',excerpt,'content_hash',pin)),
             'metadata',jsonb_build_object('protocol','unified-thought-v1','verification','accepted'),
             'created_at',graph->>'created_at')
     OR graph->>'created_at' IS NULL
     OR (graph->>'created_at')::timestamptz NOT BETWEEN clock_timestamp()-interval '15 minutes' AND clock_timestamp()+interval '30 seconds'
  THEN RETURN false; END IF;

  INSERT INTO @schema@.memory_graph_write_identities VALUES(thought) ON CONFLICT DO NOTHING;
  PERFORM 1 FROM @schema@.memory_graph_write_identities WHERE thought_id=thought FOR UPDATE;
  IF EXISTS(SELECT 1 FROM @schema@.memory_thought_versions WHERE thought_id=thought)
     OR q.expires_at<=clock_timestamp() THEN RAISE SQLSTATE 'PZ017'; END IF;
  -- The job lock, immutable graph/index, followup and terminal receipt share this transaction.
  INSERT INTO @schema@.memory_thought_versions VALUES(thought,1,payload_wire,encode(sha256(convert_to(payload_wire,'UTF8')),'hex'));
  INSERT INTO @schema@.memory_thoughts VALUES(thought,1);
  INSERT INTO @schema@.memory_thought_fts VALUES(thought,answer,jsonb_build_array(question)::text);
  now_at:=clock_timestamp();
  cause_key:=jsonb_build_array('published',thought,1)::text;
  INSERT INTO @schema@.memory_thought_work(thought_id,desired_version,status,available_at,action,desired_generation)
    VALUES(thought,1,'pending',now_at,'consolidate',1);
  INSERT INTO @schema@.memory_thought_work_causes VALUES(thought,cause_key,1,now_at);
  INSERT INTO @schema@.memory_thought_cause_sessions VALUES(thought,cause_key,src.session_id);

  accepted:=jsonb_build_object('answer',answer,'answer_accepted',true,'answer_payload_complete',true,
      'answer_continuations','[]'::jsonb,'version_id',1,'view_id',thought,
      'query_snapshot',jsonb_build_object('scope',src.scope,'valid_as_of',NULL,'recorded_as_of',NULL),
      'thought',jsonb_build_object('id',thought,'version',1,'created_at',graph->'created_at',
        'origin',graph->'origin','basis_count',1,'publication',NULL,'bases',graph->'bases',
        'questions',jsonb_build_array(question)));
  UPDATE @schema@.memory_interactive_queries SET state='completed',result=accepted::text,claim_token=NULL
    WHERE id=job AND claim_token=owner_token AND state='running';
  IF NOT FOUND THEN RAISE EXCEPTION 'owned answer publication lost exact receipt'; END IF;
  UPDATE @schema@.memory_interactive_query_slots SET job_id=NULL WHERE job_id=job;
  DELETE FROM @schema@.memory_query_effect_claims WHERE job_id=job AND token=owner_token;
  RETURN true;
EXCEPTION WHEN SQLSTATE 'PZ017' THEN RETURN false;
END $$;

-- Operator initializes pause/policy explicitly. Missing rows never admit work.
CREATE TABLE @schema@.memory_processing_control(
  singleton integer PRIMARY KEY CHECK(singleton=1),paused integer NOT NULL CHECK(paused IN (0,1)),revision text NOT NULL
);
CREATE TABLE @schema@.memory_queue_processing_policy(
  singleton integer PRIMARY KEY CHECK(singleton=1),document text NOT NULL,revision text NOT NULL
);
CREATE FUNCTION @schema@.claim_exact_maintenance(thought text, generation bigint, authority_generation text, seconds int)
RETURNS TABLE(version bigint,token text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
  policy jsonb; requested bigint; owner text;
BEGIN
  IF thought IS NULL OR thought='' OR generation IS NULL OR generation<1
    OR seconds IS NULL OR seconds NOT BETWEEN 1 AND 3600
    OR authority_generation IS DISTINCT FROM '00000000000000000000000000000000' THEN RETURN; END IF;
  SELECT p.document::jsonb INTO policy FROM @schema@.memory_base_pg_contract b
     JOIN @schema@.memory_database_clear_state g USING(singleton)
     JOIN @schema@.memory_processing_control c USING(singleton)
     JOIN @schema@.memory_queue_processing_policy p USING(singleton)
     WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision=authority_generation AND c.paused=0
       AND p.revision~'^[0-9a-f]{32}$' AND p.revision<>authority_generation
       AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
     FOR SHARE OF b,g,c,p;
  -- Initially support only the reviewed unbounded/all-session operator policy
  -- and rebuild (refresh), not consolidate or restricted policy semantics.
  IF NOT FOUND OR policy IS DISTINCT FROM
    '{"mode":"all","included_session_ids":[],"excluded_session_ids":[],"added_from":null,"added_through":null}'::jsonb
  THEN RETURN; END IF;
  SELECT desired_version INTO requested FROM @schema@.memory_thought_work
    WHERE thought_id=thought AND desired_generation=generation AND completed_generation<generation
      AND status='pending' AND action='refresh' AND available_at<=clock_timestamp()
    FOR UPDATE SKIP LOCKED;
  IF NOT FOUND THEN RETURN; END IF;
  owner:=replace(gen_random_uuid()::text,'-','');
  UPDATE @schema@.memory_thought_work SET status='running',claimed_generation=generation,
        lease_token=owner,lease_until=clock_timestamp()+seconds*interval '1 second',attempts=attempts+1
        WHERE thought_id=thought;
  RETURN QUERY SELECT requested,owner;
END $$;
