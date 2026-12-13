-- One changed and one exact independently admitted, same-meaning ground.
CREATE FUNCTION @schema@.freeze_two_basis_refresh(parent text,wanted bigint,owner text)
RETURNS TABLE(parent_wire text,prior_wire text,changed_wire text,peer_wire text,cause_wire text,cohort text,inputs jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT p.payload,old.payload,new.payload,peer.payload,cause.cause,sessions.session_id,
        jsonb_build_array(first.material,second.material)
 FROM @schema@.memory_thought_work w
 JOIN @schema@.memory_thoughts h ON (h.id,h.current_version)=(w.thought_id,w.desired_version)
 JOIN @schema@.memory_thought_versions p ON (p.thought_id,p.version)=(h.id,h.current_version)
 JOIN @schema@.memory_thought_work_causes cause ON cause.thought_id=w.thought_id
      AND cause.generation>w.completed_generation AND cause.generation<=w.claimed_generation
 JOIN @schema@.memory_thought_cause_sessions sessions ON (sessions.thought_id,sessions.cause)=(w.thought_id,cause.cause)
 CROSS JOIN LATERAL jsonb_array_elements(p.payload::jsonb->'bases') left_basis
 CROSS JOIN LATERAL jsonb_array_elements(p.payload::jsonb->'bases') right_basis
 JOIN @schema@.memory_thoughts changed ON changed.id=left_basis->>'thought_id'
 JOIN @schema@.memory_thought_versions new ON (new.thought_id,new.version)=(changed.id,changed.current_version)
 JOIN @schema@.memory_thought_versions old ON old.thought_id=changed.id AND old.version=(left_basis->>'version')::int
 JOIN @schema@.memory_thoughts other ON other.id=right_basis->>'thought_id'
 JOIN @schema@.memory_thought_versions peer ON (peer.thought_id,peer.version)=(other.id,other.current_version)
 JOIN @schema@.memory_thought_versions peer_prior ON peer_prior.thought_id=other.id AND peer_prior.version=(right_basis->>'version')::int
 CROSS JOIN LATERAL (SELECT @schema@.refresh_raw_ancestry(new.thought_id,new.version,old.version,sessions.session_id) AS material) first
 CROSS JOIN LATERAL (SELECT @schema@.refresh_raw_ancestry(peer.thought_id,peer.version,peer_prior.version,sessions.session_id) AS material) second
 JOIN @schema@.memory_base_pg_contract b ON b.singleton=1
 JOIN @schema@.memory_database_clear_state g ON g.singleton=1
 JOIN @schema@.memory_processing_control ctl ON ctl.singleton=1
 JOIN @schema@.memory_queue_processing_policy policy ON policy.singleton=1
 WHERE w.thought_id=parent AND w.status='running' AND w.action='refresh' AND w.claimed_generation=wanted
   AND w.lease_token=owner AND w.lease_until>statement_timestamp() AND changed.id<>other.id
   AND changed.id<>parent AND other.id<>parent
   AND cause.cause::jsonb=jsonb_build_array('basis',changed.id,changed.current_version)
   AND (SELECT count(*) FROM @schema@.memory_thought_work_causes c WHERE c.thought_id=w.thought_id
         AND c.generation>w.completed_generation AND c.generation<=w.claimed_generation)=1
   AND (SELECT count(*) FROM @schema@.memory_thought_cause_sessions cs WHERE (cs.thought_id,cs.cause)=(w.thought_id,cause.cause))=1
   AND old.version<new.version
   AND coalesce(old.payload::jsonb->'metadata'->'meaning_version',to_jsonb(old.version))
         IS DISTINCT FROM coalesce(new.payload::jsonb->'metadata'->'meaning_version',to_jsonb(new.version))
   AND coalesce(peer_prior.payload::jsonb->'metadata'->'meaning_version',to_jsonb(peer_prior.version))
         =coalesce(peer.payload::jsonb->'metadata'->'meaning_version',to_jsonb(peer.version))
   AND jsonb_array_length(p.payload::jsonb->'bases')=2
   AND p.payload::jsonb->'origin'=jsonb_build_object('kind','inference')
   AND p.payload::jsonb->'metadata'=jsonb_build_object('protocol','unified-thought-v1','verification','accepted')
   AND nullif(p.payload::jsonb->>'question','') IS NOT NULL
   AND first.material IS NOT NULL AND second.material IS NOT NULL
   AND (first.material->'events'->0->>'scope')=(second.material->'events'->0->>'scope')
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_reuse_checks x WHERE (x.thought_id,x.version)=(p.thought_id,p.version))
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_dependencies d WHERE d.dependency_id=parent AND d.dependent_id<>parent)
   AND b.stage='@stage@' AND ctl.paused=0 AND g.revision='00000000000000000000000000000000'
   AND policy.revision<>g.revision AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND policy.document::jsonb='{"mode":"all","included_session_ids":[],"excluded_session_ids":[],"added_from":null,"added_through":null}'::jsonb
$$;

CREATE FUNCTION @schema@.publish_two_basis_refresh(
 parent text,wanted bigint,owner text,parent_wire text,changed_wire text,peer_wire text,cause_wire text,
 fingerprint_wires text,payload_wire text,changed boolean)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE frozen record; owned record; old jsonb; draft jsonb; fingerprint jsonb; proposal jsonb; ground jsonb;
 item jsonb; span jsonb; expected jsonb; identity text; protected_key text; base_old jsonb; seen text[]:=ARRAY[]::text[];
 m text; f int; s int; version int; prior int; topic text; new_version int; edge_id text; material jsonb;
 stamp text; locked int; expected_metadata jsonb;
BEGIN
 IF owner IS NULL OR owner!~'^[0-9a-f]{32}$' OR changed IS NULL OR parent_wire IS NULL OR changed_wire IS NULL
    OR peer_wire IS NULL OR cause_wire IS NULL OR fingerprint_wires IS NULL OR payload_wire IS NULL
    OR greatest(octet_length(payload_wire),octet_length(fingerprint_wires),octet_length(parent_wire),
                octet_length(changed_wire),octet_length(peer_wire))>130000 THEN RETURN 'denied'; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
 JOIN @schema@.memory_processing_control ctl USING(singleton)
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 JOIN @schema@.memory_queue_processing_policy policy USING(singleton)
 WHERE b.singleton=1 AND b.stage='@stage@' AND ctl.paused=0 AND g.revision='00000000000000000000000000000000'
 FOR SHARE OF b,ctl,g,policy;
 IF NOT FOUND THEN RETURN 'denied'; END IF;
 protected_key:=peer_wire::jsonb->>'id';
 PERFORM thought_id FROM @schema@.memory_graph_write_identities WHERE thought_id IN(parent,changed_wire::jsonb->>'id',protected_key)
 ORDER BY thought_id COLLATE "C" FOR UPDATE;
 GET DIAGNOSTICS locked=ROW_COUNT;
 IF locked<>3 THEN RETURN 'denied'; END IF;
 SELECT w.lease_until INTO owned FROM @schema@.memory_thought_work w
 WHERE w.thought_id=parent AND w.claimed_generation=wanted AND w.lease_token=owner AND w.status='running' FOR UPDATE;
 IF NOT FOUND OR owned.lease_until<=clock_timestamp() THEN RETURN 'denied'; END IF;
 SELECT * INTO frozen FROM @schema@.freeze_two_basis_refresh(parent,wanted,owner);
 IF NOT FOUND THEN RETURN 'denied'; END IF;
 IF (frozen.parent_wire,frozen.changed_wire,frozen.peer_wire,frozen.cause_wire)
    IS DISTINCT FROM (parent_wire,changed_wire,peer_wire,cause_wire) THEN RETURN 'stale'; END IF;
 old:=parent_wire::jsonb; draft:=payload_wire::jsonb;
 fingerprint:=fingerprint_wires::jsonb;
 IF jsonb_typeof(fingerprint) IS DISTINCT FROM 'array' OR jsonb_array_length(fingerprint)<>2
    OR jsonb_typeof(draft->'bases') IS DISTINCT FROM 'array' OR jsonb_array_length(draft->'bases')<>2
 THEN RETURN 'denied'; END IF;
 FOR item IN SELECT value FROM jsonb_array_elements(draft->'bases')
 LOOP
   identity:=item->>'thought_id';
   IF identity IS NULL OR identity=ANY(seen) OR identity NOT IN(changed_wire::jsonb->>'id',protected_key)
   THEN RETURN 'denied'; END IF;
   seen:=array_append(seen,identity);
   ground:=CASE WHEN identity=protected_key THEN peer_wire::jsonb ELSE changed_wire::jsonb END;
   version:=(ground->>'version')::int;
   span:=item->'span';
   IF jsonb_typeof(span) IS DISTINCT FROM 'object' OR span->>'start' IS NULL OR span->>'start'!~'^[0-9]{1,7}$'
        OR span->>'end' IS NULL OR span->>'end'!~'^[0-9]{1,7}$' THEN RETURN 'denied'; END IF;
   s:=(span->>'start')::int; f:=(span->>'end')::int;
   IF f<=s OR f>char_length(ground->>'text') THEN RETURN 'denied'; END IF;
   m:=substring(ground->>'text' FROM s+1 FOR f-s);
   SELECT value INTO proposal FROM jsonb_array_elements(fingerprint)
     WHERE (value #>> '{}')::jsonb->'source'->>'id'=identity;
   IF NOT FOUND OR (proposal#>>'{}')::jsonb IS DISTINCT FROM jsonb_build_object('source',ground,'span',span,'text',m)
   OR item IS DISTINCT FROM jsonb_build_object('thought_id',identity,'version',version,'span',span,'meaning',m,
       'content_hash',encode(sha256(convert_to(proposal#>>'{}','UTF8')),'hex'))
   THEN RETURN 'denied'; END IF;
   IF identity=protected_key THEN
      SELECT value INTO base_old FROM jsonb_array_elements(old->'bases') WHERE value->>'thought_id'=identity;
      IF NOT FOUND OR (span,m) IS DISTINCT FROM (base_old->'span',base_old->>'meaning')
         OR (base_old->'version'=to_jsonb(version) AND item IS DISTINCT FROM base_old) THEN RETURN 'denied'; END IF;
   END IF;
 END LOOP;
 prior:=(old->>'version')::int; new_version:=prior+1; topic:=old->>'question';
 expected_metadata:=jsonb_build_object('protocol','unified-thought-v1','verification','accepted');
 IF NOT changed THEN expected_metadata:=expected_metadata||jsonb_build_object('meaning_version',prior); END IF;
 expected:=jsonb_build_object('id',parent,'version',new_version,'text',draft->>'text',
      'question',CASE WHEN changed THEN NULL ELSE topic END,'origin',jsonb_build_object('kind','inference'),
      'bases',draft->'bases','metadata',expected_metadata,'created_at',draft->>'created_at');
 IF draft IS DISTINCT FROM expected OR nullif(btrim(draft->>'text'),'') IS NULL OR char_length(draft->>'text')>6000
      OR (NOT changed AND draft->>'text'<>old->>'text') OR draft->>'created_at' IS NULL
      OR (draft->>'created_at')::timestamptz NOT BETWEEN clock_timestamp()-interval '15 minutes' AND clock_timestamp()+interval '30 seconds'
      OR owned.lease_until<=clock_timestamp() THEN RETURN 'denied'; END IF;
 INSERT INTO @schema@.memory_thought_versions VALUES(parent,new_version,payload_wire,encode(sha256(convert_to(payload_wire,'UTF8')),'hex'));
 UPDATE @schema@.memory_thoughts SET current_version=new_version WHERE id=parent AND current_version=prior;
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ024'; END IF;
 UPDATE @schema@.memory_thought_fts SET text=draft->>'text',question=jsonb_build_array(topic)::text WHERE thought_id=parent;
 DELETE FROM @schema@.memory_thought_dependencies WHERE dependent_id=parent;
 FOR item IN SELECT value FROM jsonb_array_elements(draft->'bases')
 LOOP
   identity:=item->>'thought_id';version:=(item->>'version')::int;
   INSERT INTO @schema@.memory_thought_dependencies VALUES(parent,identity,version);
   material:=jsonb_build_object('source_id',parent,'source_version',new_version,'target_id',identity,'target_version',version,
      'meaning','Thought rests on this reviewed evidence.','source_span',NULL,'target_span',item->'span',
      'metadata',jsonb_build_object('kind','verified_thought_support'));
   edge_id:='thought-link-'||encode(sha256(convert_to(@schema@.compact_merge_json(material),'UTF8')),'hex');
   INSERT INTO @schema@.memory_thought_links VALUES(edge_id,parent,new_version,identity,version,
      (material||jsonb_build_object('id',edge_id,'created_at',draft->>'created_at'))::text);
 END LOOP;
 stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
 m:='whole-refresh:'||encode(sha256(convert_to(@schema@.compact_merge_json(jsonb_build_array(draft->>'text',draft->'bases',jsonb_build_array(topic))),'UTF8')),'hex');
 INSERT INTO @schema@.memory_thought_reuse_checks VALUES(parent,new_version,topic,m,
   jsonb_build_array(jsonb_build_object('frontier',m,'context',NULL,'first_checked_at',stamp,'checked_at',stamp))::text);
 UPDATE @schema@.memory_thought_work SET completed_version=new_version,completed_generation=wanted,
    status=CASE WHEN desired_generation>wanted THEN 'pending' ELSE 'completed' END,
    attempts=0,lease_token=NULL,lease_until=NULL,error=NULL
 WHERE thought_id=parent AND claimed_generation=wanted AND lease_token=owner AND lease_until>clock_timestamp();
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ024'; END IF;
 RETURN 'completed';
EXCEPTION WHEN SQLSTATE 'PZ024' THEN RETURN 'denied';
END $$;
