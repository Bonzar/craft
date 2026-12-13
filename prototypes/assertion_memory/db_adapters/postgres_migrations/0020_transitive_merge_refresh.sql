-- Read only the exact archived causal ancestry of an admitted derived basis.
CREATE FUNCTION @schema@.refresh_raw_ancestry(root text,pin int,prior_pin int,cohort text)
RETURNS jsonb LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 WITH RECURSIVE paths(identity,version,depth,trail) AS (
   SELECT root,start_pin,0,ARRAY[root||':'||start_pin::text]
   FROM (SELECT pin AS start_pin UNION SELECT prior_pin) roots
   UNION ALL
   SELECT item->>'thought_id',(item->>'version')::int,p.depth+1, p.trail||(item->>'thought_id'||':'||(item->>'version'))
   FROM paths p JOIN @schema@.memory_thought_versions v ON (v.thought_id,v.version)=(p.identity,p.version)
   CROSS JOIN LATERAL jsonb_array_elements(v.payload::jsonb->'bases') item
   WHERE item ? 'thought_id' AND p.depth<8 AND NOT (item->>'thought_id'||':'||(item->>'version'))=ANY(p.trail)
 ), visited AS MATERIALIZED (SELECT DISTINCT identity,version FROM paths LIMIT 17),
 vetted AS MATERIALIZED (
   SELECT v.payload::jsonb AS payload FROM visited i
   JOIN @schema@.memory_thought_versions v ON (v.thought_id,v.version)=(i.identity,i.version)
   WHERE v.payload::jsonb->'metadata'->>'verification'='accepted'
     AND NOT (v.payload::jsonb->'metadata' ? 'selection_context')
 ), refs AS MATERIALIZED (
   SELECT value->>'event_id' AS event_key FROM vetted v CROSS JOIN LATERAL jsonb_array_elements(v.payload->'bases')
      WHERE value ? 'event_id'
   UNION SELECT payload->'origin'->>'event_id' FROM vetted WHERE payload->'origin' ? 'event_id'
 ), raw AS MATERIALIZED (
   SELECT e.* FROM refs r JOIN @schema@.memory_raw_events e ON e.id=r.event_key AND e.session_id=cohort
   JOIN @schema@.memory_capture_jobs j ON j.event_id=e.id AND j.status='completed' AND j.phase='done'
   WHERE NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals x WHERE x.queue_id='source' AND x.item_id=e.id)
 )
 SELECT CASE WHEN (SELECT count(*) FROM visited) BETWEEN 1 AND 16
    AND (SELECT count(*) FROM vetted)=(SELECT count(*) FROM visited)
    AND count(*)=(SELECT count(*) FROM refs)
    AND count(*) BETWEEN 1 AND 16 AND count(DISTINCT raw.scope)=1
    AND NOT EXISTS(SELECT 1 FROM paths WHERE depth>=8)
    AND NOT EXISTS(SELECT 1 FROM vetted v CROSS JOIN LATERAL jsonb_array_elements(v.payload->'bases') b
                WHERE b ? 'thought_id' AND NOT EXISTS(SELECT 1 FROM visited x
                          WHERE x.identity=b->>'thought_id' AND x.version=(b->>'version')::int))
 THEN jsonb_build_object(
    'events',jsonb_agg(to_jsonb(raw) ORDER BY raw.recorded_at COLLATE "C",raw.id COLLATE "C"),
    'versions',(SELECT jsonb_agg(payload) FROM vetted),
    'current',(SELECT jsonb_agg(jsonb_build_array(i.identity,i.version)) FROM visited i
                JOIN @schema@.memory_thoughts h ON (h.id,h.current_version)=(i.identity,i.version)))
 ELSE NULL END
 FROM raw
$$;

-- Atomically schedule native scoped refresh when a merge retires an exact basis.
CREATE FUNCTION @schema@.publish_private_pair_merge_with_chain(job text,token text,left_wire text,right_wire text,merged_wire text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE q record; frozen record; keep jsonb; lose jsonb; merged jsonb; expected jsonb;
 k text; l text; kv int; lv int; nv int; linked record; material jsonb; edge text; stamp text;
 child record; cause_key text; peers text[]; locked_rows int; from_id text; to_id text; sv int; tv int;
BEGIN
 IF token IS NULL OR token!~'^[0-9a-f]{32}$' OR merged_wire IS NULL OR octet_length(merged_wire)>65000
   OR left_wire IS NULL OR right_wire IS NULL THEN RETURN false; END IF;
 SELECT * INTO q FROM @schema@.memory_thought_pair_reviews WHERE id=job AND status='running' AND lease_token=token;
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract a
   JOIN @schema@.memory_processing_control c USING(singleton)
   JOIN @schema@.memory_database_clear_state g USING(singleton)
   JOIN @schema@.memory_queue_processing_policy p USING(singleton)
   WHERE a.stage='@stage@' AND a.singleton=1 AND c.paused=0
     AND g.revision='00000000000000000000000000000000' FOR SHARE OF a,c,g,p;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT array_agg(DISTINCT id) INTO peers FROM (
   SELECT q.left_id AS id UNION ALL SELECT q.right_id
   UNION ALL SELECT source_id FROM @schema@.memory_thought_links WHERE target_id IN(q.left_id,q.right_id)
   UNION ALL SELECT target_id FROM @schema@.memory_thought_links WHERE source_id IN(q.left_id,q.right_id)
   UNION ALL SELECT dependent_id FROM @schema@.memory_thought_dependencies
      WHERE dependency_id IN(q.left_id,q.right_id)
 ) graph;
 IF cardinality(peers)>64 THEN RETURN false; END IF;
 PERFORM thought_id FROM @schema@.memory_graph_write_identities WHERE thought_id=ANY(peers)
   ORDER BY thought_id COLLATE "C" FOR UPDATE;
 GET DIAGNOSTICS locked_rows=ROW_COUNT;
 IF locked_rows<>cardinality(peers) THEN RETURN false; END IF;
 SELECT * INTO q FROM @schema@.memory_thought_pair_reviews WHERE id=job AND status='running' AND lease_token=token
   AND lease_until>clock_timestamp() FOR UPDATE;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT * INTO frozen FROM @schema@.freeze_pair_inputs(job,token);
 IF NOT FOUND OR (frozen.left_wire,frozen.right_wire) IS DISTINCT FROM (left_wire,right_wire) THEN RETURN false; END IF;
 keep:=left_wire::jsonb; lose:=right_wire::jsonb;
 IF (keep->>'created_at',keep->>'id')>(lose->>'created_at',lose->>'id') THEN
   keep:=right_wire::jsonb; lose:=left_wire::jsonb;
 END IF;
 k:=keep->>'id'; l:=lose->>'id'; kv:=(keep->>'version')::int; lv:=(lose->>'version')::int; nv:=kv+1;
 IF EXISTS(SELECT 1 FROM @schema@.memory_thought_repeat_sources rs
   JOIN @schema@.memory_raw_events raw ON raw.id=rs.event_id
   WHERE (rs.thought_id,rs.thought_version) IN((k,kv),(l,lv))
     AND (raw.session_id<>q.session_id OR raw.scope<>q.scope OR raw.metadata::jsonb->>'role' IS DISTINCT FROM 'user'
          OR rs.span_end>char_length(raw.prompt) OR NOT (rs.basis::jsonb ? 'content_hash')))
 THEN RETURN false; END IF;
 merged:=merged_wire::jsonb;
 expected:=keep||jsonb_build_object('version',nv,
    'question',coalesce(keep->>'question',lose->>'question'),
    'bases',(keep->'bases')||(lose->'bases'),
    'metadata',(keep->'metadata')||jsonb_build_object('meaning_version',
       coalesce(keep->'metadata'->'meaning_version',keep->'version')),
    'created_at',merged->>'created_at');
 IF merged IS DISTINCT FROM expected OR merged->>'created_at' IS NULL
   OR (merged->>'created_at')::timestamptz NOT BETWEEN clock_timestamp()-interval '15 minutes' AND clock_timestamp()+interval '30 seconds'
 THEN RETURN false; END IF;
 INSERT INTO @schema@.memory_thought_versions VALUES(k,nv,merged_wire,
          encode(sha256(convert_to(merged_wire,'UTF8')),'hex'));
 INSERT INTO @schema@.memory_thought_answer_lineage VALUES(k,nv,k,kv),(k,nv,l,lv);
 UPDATE @schema@.memory_thoughts SET current_version=nv WHERE id=k AND current_version=kv;
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ020'; END IF;
 UPDATE @schema@.memory_thought_fts SET text=merged->>'text',
   question=(CASE WHEN merged->>'question' IS NULL THEN '[]' ELSE jsonb_build_array(merged->>'question')::text END)
   WHERE thought_id=k;
 INSERT INTO @schema@.memory_thought_repeat_sources
 SELECT k,nv,event_id,span_start,span_end,basis FROM @schema@.memory_thought_repeat_sources
 WHERE (thought_id,thought_version) IN((k,kv),(l,lv))
 ORDER BY (thought_id<>k),event_id,span_start,span_end ON CONFLICT DO NOTHING;
 FOR linked IN SELECT e.* FROM @schema@.memory_thought_links e
   JOIN @schema@.memory_thoughts s ON s.id=e.source_id
   JOIN @schema@.memory_thoughts t ON t.id=e.target_id
   WHERE ((e.source_id,e.source_version) IN((k,kv),(l,lv)) OR (e.target_id,e.target_version) IN((k,kv),(l,lv)))
    AND (s.id IN(k,l) OR s.current_version=e.source_version) AND (t.id IN(k,l) OR t.current_version=e.target_version)
   ORDER BY e.id COLLATE "C"
 LOOP
   IF linked.source_id IN(k,l) AND linked.target_id IN(k,l) THEN CONTINUE; END IF;
   IF NOT (linked.source_id=ANY(peers) AND linked.target_id=ANY(peers)) OR NOT EXISTS(
        SELECT 1 FROM @schema@.memory_thought_versions v
        JOIN @schema@.memory_raw_events raw ON raw.id=v.payload::jsonb->'origin'->>'event_id'
        WHERE (v.thought_id,v.version)=CASE WHEN linked.source_id IN(k,l)
                THEN ROW(linked.target_id,linked.target_version) ELSE ROW(linked.source_id,linked.source_version) END
          AND raw.session_id=q.session_id AND raw.scope=q.scope AND raw.metadata::jsonb->>'role'='user'
          AND NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_aliases x WHERE x.alias_id=v.thought_id)
          AND v.payload::jsonb->'metadata'->>'verification'='accepted'
          AND NOT (v.payload::jsonb->'metadata' ? 'selection_context')
          AND jsonb_array_length(v.payload::jsonb->'bases')=1 AND v.payload::jsonb->'bases'->0->>'event_id'=raw.id
   ) THEN RAISE SQLSTATE 'PZ020'; END IF;
   from_id:=CASE WHEN linked.source_id IN(k,l) THEN k ELSE linked.source_id END;
   to_id:=CASE WHEN linked.target_id IN(k,l) THEN k ELSE linked.target_id END;
   sv:=CASE WHEN linked.source_id IN(k,l) THEN nv ELSE linked.source_version END;
   tv:=CASE WHEN linked.target_id IN(k,l) THEN nv ELSE linked.target_version END;
   material:=linked.payload::jsonb||jsonb_build_object('source_id',from_id,'source_version',sv,
        'target_id',to_id,'target_version',tv,'source_span',CASE WHEN linked.source_id=l THEN NULL ELSE linked.payload::jsonb->'source_span' END,
        'target_span',CASE WHEN linked.target_id=l THEN NULL ELSE linked.payload::jsonb->'target_span' END);
   material:=material-'id'-'created_at';
   -- Encode the same sorted, compact UTF-8 identity bytes as native JSON.
   edge:='thought-link-'||encode(sha256(convert_to(@schema@.compact_merge_json(material),'UTF8')),'hex');
   material:=material||jsonb_build_object('id',edge,'created_at',merged->>'created_at');
   INSERT INTO @schema@.memory_thought_links VALUES(edge,from_id,sv,to_id,tv,material::text) ON CONFLICT(id) DO NOTHING;
 END LOOP;
 stamp:=merged->>'created_at';
 DELETE FROM @schema@.memory_thoughts WHERE id=l AND current_version=lv;
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ020'; END IF;
 DELETE FROM @schema@.memory_thought_fts WHERE thought_id=l;
 DELETE FROM @schema@.memory_thought_dependencies WHERE dependent_id=l;
 INSERT INTO @schema@.memory_thought_retirements(thought_id,version,reason,proof,retired_at)
 VALUES(l,lv,'Verified duplicate; former versions retained.',
   jsonb_build_object('verification','accepted','kind','duplicate_merge','expected_versions',jsonb_build_object(l,lv))::text,stamp);
 INSERT INTO @schema@.memory_thought_aliases VALUES(l,k,lv,nv);
 -- The survivor kept its exact meaning version. Only derived thoughts
 -- grounded in the retired original need their canonical basis refreshed.
 FOR child IN SELECT d.dependent_id AS id,v.version,v.payload::jsonb AS payload,d.dependency_version
    FROM @schema@.memory_thought_dependencies d
    JOIN @schema@.memory_thoughts h ON h.id=d.dependent_id
    JOIN @schema@.memory_thought_versions v ON (v.thought_id,v.version)=(h.id,h.current_version)
    WHERE d.dependency_id=l AND d.dependent_id NOT IN(k,l)
 ORDER BY d.dependent_id COLLATE "C"
 LOOP
    IF child.payload->'origin'->>'event_id' IS NOT NULL
       OR child.payload->'origin'->>'kind' IN('source_interpretation','legacy_assertion')
       OR child.payload->'metadata' ? 'selection_context'
    THEN CONTINUE; END IF;
    IF nullif(child.payload->>'question','') IS NULL AND NOT EXISTS(
          SELECT 1 FROM @schema@.memory_thought_reuse_checks qx
           WHERE (qx.thought_id,qx.version)=(child.id,child.version))
    THEN CONTINUE; END IF;
    IF NOT child.id=ANY(peers) OR child.dependency_version<>lv
       OR child.payload->'origin' IS DISTINCT FROM jsonb_build_object('kind','inference')
       OR child.payload->'metadata' IS DISTINCT FROM jsonb_build_object('protocol','unified-thought-v1','verification','accepted')
       OR nullif(child.payload->>'question','') IS NULL
       OR jsonb_array_length(child.payload->'bases')<>1
       OR child.payload->'bases'->0->>'thought_id' IS DISTINCT FROM l
       OR (child.payload->'bases'->0->>'version')::int IS DISTINCT FROM lv
       OR EXISTS(SELECT 1 FROM @schema@.memory_thought_reuse_checks qx
                 WHERE (qx.thought_id,qx.version)=(child.id,child.version))
       OR EXISTS(SELECT 1 FROM @schema@.memory_thought_work wx WHERE wx.thought_id=child.id)
    THEN RAISE SQLSTATE 'PZ020'; END IF;
    cause_key:=jsonb_build_array('basis',k,nv)::text;
    INSERT INTO @schema@.memory_thought_work(thought_id,desired_version,status,available_at,action,desired_generation)
        VALUES(child.id,child.version,'pending',clock_timestamp(),'refresh',1);
    INSERT INTO @schema@.memory_thought_work_causes VALUES(child.id,cause_key,1,clock_timestamp());
    INSERT INTO @schema@.memory_thought_cause_sessions VALUES(child.id,cause_key,q.session_id);
 END LOOP;

 UPDATE @schema@.memory_thought_pair_reviews SET status='completed',outcome='merged',lease_token=NULL,lease_until=NULL
 WHERE id=job AND status='running' AND lease_token=token AND lease_until>clock_timestamp();
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ020'; END IF;
 RETURN true;
EXCEPTION WHEN SQLSTATE 'PZ020' THEN RETURN false;
END $$;

CREATE OR REPLACE FUNCTION @schema@.freeze_private_refresh(parent text,request_generation bigint,owner_token text)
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
  AND (SELECT count(*) FROM @schema@.memory_thought_work_causes x
      WHERE x.thought_id=w.thought_id AND x.generation>w.completed_generation AND x.generation<=w.claimed_generation)=1
  AND (SELECT array_agg(cs.session_id) FROM @schema@.memory_thought_cause_sessions cs
       WHERE cs.thought_id=w.thought_id AND cs.cause=cause.cause)=ARRAY[e.session_id]
 UNION ALL
 SELECT p.payload,prior.payload,child.payload,cause.cause,e.session_id,source.events
 FROM @schema@.memory_thought_work w
  JOIN @schema@.memory_thoughts parent_head ON parent_head.id=w.thought_id AND parent_head.current_version=w.desired_version
  JOIN @schema@.memory_thought_versions p ON p.thought_id=parent_head.id AND p.version=parent_head.current_version
  JOIN @schema@.memory_thought_work_causes cause ON cause.thought_id=w.thought_id
    AND cause.generation>w.completed_generation AND cause.generation<=w.claimed_generation
  JOIN @schema@.memory_thoughts child_head ON child_head.id=cause.cause::jsonb->>1
     AND child_head.current_version::text=cause.cause::jsonb->>2
  JOIN @schema@.memory_thought_versions child ON child.thought_id=child_head.id AND child.version=child_head.current_version
  JOIN @schema@.memory_thought_aliases a ON a.canonical_id=child_head.id AND a.merged_version=child_head.current_version
      AND a.alias_id=p.payload::jsonb->'bases'->0->>'thought_id'
      AND a.alias_version::text=p.payload::jsonb->'bases'->0->>'version'
  JOIN @schema@.memory_thought_versions prior ON (prior.thought_id,prior.version)=(a.alias_id,a.alias_version)
  JOIN @schema@.memory_raw_events e ON e.id=child.payload::jsonb->'origin'->>'event_id'
  CROSS JOIN LATERAL (SELECT jsonb_agg(m.event ORDER BY m.ordinal) AS events
      FROM @schema@.map_resolved_capture_scope(e.session_id,e.scope) m WHERE m.thought=child.payload) source
  JOIN @schema@.memory_base_pg_contract b ON b.singleton=1
  JOIN @schema@.memory_database_clear_state g ON g.singleton=b.singleton
  JOIN @schema@.memory_processing_control ctl ON ctl.singleton=b.singleton
 WHERE w.thought_id=parent AND w.status='running' AND w.action='refresh'
  AND w.claimed_generation=request_generation AND w.lease_token=owner_token AND w.lease_until>statement_timestamp()
  AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000' AND ctl.paused=0
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=e.id)
  AND cause.cause::jsonb=jsonb_build_array('basis',child.thought_id,child.version)
  AND jsonb_array_length(source.events)=2
  AND jsonb_array_length(p.payload::jsonb->'bases')=1
  AND child.payload::jsonb->'origin'->>'event_id'=e.id
  AND child.payload::jsonb->'origin'->>'kind'='source_interpretation'
  AND child.payload::jsonb->'metadata'->>'verification'='accepted'
  AND child.payload::jsonb->'bases'->0->>'event_id'=e.id
  AND p.payload::jsonb->'origin'=jsonb_build_object('kind','inference')
  AND p.payload::jsonb->'metadata'=jsonb_build_object('protocol','unified-thought-v1','verification','accepted')
  AND nullif(p.payload::jsonb->>'question','') IS NOT NULL
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_reuse_checks proof WHERE proof.thought_id=p.thought_id AND proof.version=p.version)
  AND (SELECT count(*) FROM @schema@.memory_thought_work_causes x
      WHERE x.thought_id=w.thought_id AND x.generation>w.completed_generation AND x.generation<=w.claimed_generation)=1
  AND (SELECT array_agg(cs.session_id) FROM @schema@.memory_thought_cause_sessions cs
       WHERE cs.thought_id=w.thought_id AND cs.cause=cause.cause)=ARRAY[e.session_id]
 UNION ALL
 SELECT p.payload,prior.payload,child.payload,cause.cause,cohort.session_id,ancestry.events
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
  JOIN @schema@.memory_thought_cause_sessions cohort ON (cohort.thought_id,cohort.cause)=(w.thought_id,cause.cause)
  CROSS JOIN LATERAL (SELECT @schema@.refresh_raw_ancestry(child.thought_id,child.version,prior.version,cohort.session_id) AS events) ancestry
  JOIN @schema@.memory_base_pg_contract b ON b.singleton=1
  JOIN @schema@.memory_database_clear_state g ON g.singleton=b.singleton
  JOIN @schema@.memory_processing_control ctl ON ctl.singleton=b.singleton
 WHERE w.thought_id=parent AND w.status='running' AND w.action='refresh'
  AND w.claimed_generation=request_generation AND w.lease_token=owner_token AND w.lease_until>statement_timestamp()
  AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000' AND ctl.paused=0
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
  AND cause.cause::jsonb=jsonb_build_array('basis',child.thought_id,child.version)
  AND prior.version<child.version
  AND jsonb_array_length(p.payload::jsonb->'bases')=1
  AND p.payload::jsonb->'bases'->0->>'thought_id'=child.thought_id
  AND child.payload::jsonb->'origin'->>'kind'='inference'
  AND child.payload::jsonb->'metadata'->>'verification'='accepted'
  AND ancestry.events IS NOT NULL
  AND p.payload::jsonb->'origin'=jsonb_build_object('kind','inference')
  AND p.payload::jsonb->'metadata'=jsonb_build_object('protocol','unified-thought-v1','verification','accepted')
  AND nullif(p.payload::jsonb->>'question','') IS NOT NULL
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_reuse_checks proof WHERE proof.thought_id=p.thought_id AND proof.version=p.version)
  AND (SELECT count(*) FROM @schema@.memory_thought_work_causes x
      WHERE x.thought_id=w.thought_id AND x.generation>w.completed_generation AND x.generation<=w.claimed_generation)=1
  AND (SELECT array_agg(cs.session_id) FROM @schema@.memory_thought_cause_sessions cs
       WHERE cs.thought_id=w.thought_id AND cs.cause=cause.cause)=ARRAY[cohort.session_id]
$$;

CREATE FUNCTION @schema@.publish_private_refresh_with_chain(
 parent text,generation bigint,owner_token text,expected_parent text,expected_child text,expected_cause text,
 fingerprint_wire text,payload_wire text,frontier_wire text,changed boolean,material_wire text,edge_wire text
) RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE output text; peers text[]; child_key text; next_version int; prior_ver int;
 descendant record; cause_key text; cohort text; locked_rows int;
BEGIN
 IF changed IS DISTINCT FROM true THEN
  RETURN @schema@.publish_private_refresh_with_link(parent,generation,owner_token,expected_parent,expected_child,
    expected_cause,fingerprint_wire,payload_wire,frontier_wire,changed,material_wire,edge_wire);
 END IF;
 IF expected_child IS NULL OR payload_wire IS NULL OR owner_token IS NULL OR octet_length(payload_wire)>65000
 THEN RETURN 'denied'; END IF;
 SELECT session_id INTO cohort FROM @schema@.memory_thought_cause_sessions
 WHERE thought_id=parent AND cause=expected_cause;
 IF NOT FOUND THEN RETURN 'denied'; END IF;
 child_key:=expected_child::jsonb->>'id';
 prior_ver:=(expected_parent::jsonb->>'version')::int;
 next_version:=prior_ver+1;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
   JOIN @schema@.memory_processing_control ctl USING(singleton)
   JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE b.singleton=1 AND b.stage='@stage@' AND ctl.paused=0 AND g.revision='00000000000000000000000000000000'
 FOR SHARE OF b,ctl,g;
 IF NOT FOUND THEN RETURN 'denied'; END IF;
 SELECT array_agg(DISTINCT id) INTO peers FROM (
   SELECT parent AS id UNION ALL SELECT child_key
   UNION ALL SELECT dependent_id FROM @schema@.memory_thought_dependencies WHERE dependency_id=parent
 ) affected;
 IF cardinality(peers)>64 THEN RETURN 'denied'; END IF;
 PERFORM thought_id FROM @schema@.memory_graph_write_identities WHERE thought_id=ANY(peers)
    ORDER BY thought_id COLLATE "C" FOR UPDATE;
 GET DIAGNOSTICS locked_rows=ROW_COUNT;
 IF locked_rows<>cardinality(peers) THEN RETURN 'denied'; END IF;
 output:=@schema@.publish_private_refresh_with_link(parent,generation,owner_token,expected_parent,
    expected_child,expected_cause,fingerprint_wire,payload_wire,frontier_wire,changed,material_wire,edge_wire);
 IF output<>'completed' THEN RETURN output; END IF;
 FOR descendant IN SELECT h.id,v.version,v.payload::jsonb AS payload,d.dependency_version
   FROM @schema@.memory_thought_dependencies d JOIN @schema@.memory_thoughts h ON h.id=d.dependent_id
   JOIN @schema@.memory_thought_versions v ON (v.thought_id,v.version)=(h.id,h.current_version)
   WHERE d.dependency_id=parent AND d.dependent_id NOT IN(parent,child_key)
   ORDER BY h.id COLLATE "C"
 LOOP
   IF descendant.payload->'origin'->>'event_id' IS NOT NULL
      OR descendant.payload->'origin'->>'kind' IN('source_interpretation','legacy_assertion')
      OR descendant.payload->'metadata' ? 'selection_context'
   THEN CONTINUE; END IF;
   IF nullif(descendant.payload->>'question','') IS NULL AND NOT EXISTS(
     SELECT 1 FROM @schema@.memory_thought_reuse_checks qx WHERE (qx.thought_id,qx.version)=(descendant.id,descendant.version))
   THEN CONTINUE; END IF;
   IF NOT descendant.id=ANY(peers) OR descendant.dependency_version<>prior_ver
      OR descendant.payload->'origin' IS DISTINCT FROM jsonb_build_object('kind','inference')
      OR descendant.payload->'metadata' IS DISTINCT FROM jsonb_build_object('protocol','unified-thought-v1','verification','accepted')
      OR jsonb_array_length(descendant.payload->'bases')<>1
      OR descendant.payload->'bases'->0->>'thought_id' IS DISTINCT FROM parent
      OR (descendant.payload->'bases'->0->>'version')::int IS DISTINCT FROM prior_ver
      OR EXISTS(SELECT 1 FROM @schema@.memory_thought_reuse_checks qx
                WHERE (qx.thought_id,qx.version)=(descendant.id,descendant.version))
      OR EXISTS(SELECT 1 FROM @schema@.memory_thought_work w WHERE w.thought_id=descendant.id)
   THEN RAISE SQLSTATE 'PZ023'; END IF;
   cause_key:=jsonb_build_array('basis',parent,next_version)::text;
   INSERT INTO @schema@.memory_thought_work(thought_id,desired_version,status,available_at,action,desired_generation)
      VALUES(descendant.id,descendant.version,'pending',clock_timestamp(),'refresh',1);
   INSERT INTO @schema@.memory_thought_work_causes VALUES(descendant.id,cause_key,1,clock_timestamp());
   INSERT INTO @schema@.memory_thought_cause_sessions VALUES(descendant.id,cause_key,cohort);
 END LOOP;
 RETURN 'completed';
EXCEPTION WHEN SQLSTATE 'PZ023' THEN RETURN 'denied';
END $$;
