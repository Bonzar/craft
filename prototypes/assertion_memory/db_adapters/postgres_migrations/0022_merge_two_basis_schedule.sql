-- Exact automatic two-basis refresh after a retired merge pin.
CREATE FUNCTION @schema@.publish_private_pair_merge_with_two_basis_dependents(job text,token text,left_wire text,right_wire text,merged_wire text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE q record; frozen record; keep jsonb; lose jsonb; merged jsonb; expected jsonb;
 k text; l text; kv int; lv int; nv int; linked record; material jsonb; edge text; stamp text;
 child record; protected record; cause_key text; peers text[]; locked_rows int; from_id text; to_id text; sv int; tv int;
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
   UNION ALL SELECT other.dependency_id FROM @schema@.memory_thought_dependencies other
      JOIN @schema@.memory_thought_dependencies affected ON affected.dependent_id=other.dependent_id
      WHERE affected.dependency_id IN(q.left_id,q.right_id)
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
       OR jsonb_array_length(child.payload->'bases') NOT IN(1,2)
       OR (SELECT count(*) FROM jsonb_array_elements(child.payload->'bases') item
           WHERE item->>'thought_id'=l AND (item->>'version')::int=lv)<>1
       OR EXISTS(SELECT 1 FROM @schema@.memory_thought_reuse_checks qx
                 WHERE (qx.thought_id,qx.version)=(child.id,child.version))
    THEN RAISE SQLSTATE 'PZ020'; END IF;
    IF jsonb_array_length(child.payload->'bases')=2 THEN
       SELECT h.id, @schema@.refresh_raw_ancestry(h.id,h.current_version,pin.version,q.session_id) AS evidence
       INTO protected FROM jsonb_array_elements(child.payload->'bases') item
       JOIN @schema@.memory_thoughts h ON h.id=item->>'thought_id'
       JOIN @schema@.memory_thought_versions pin ON pin.thought_id=h.id AND pin.version=(item->>'version')::int
       JOIN @schema@.memory_thought_versions now ON (now.thought_id,now.version)=(h.id,h.current_version)
       WHERE h.id NOT IN(k,l,child.id) AND h.id=ANY(peers)
         AND NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_aliases a WHERE a.alias_id=h.id)
         AND NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_dependencies dx
                  WHERE dx.dependency_id=child.id AND dx.dependent_id<>child.id)
         AND coalesce(pin.payload::jsonb->'metadata'->'meaning_version',to_jsonb(pin.version))
             =coalesce(now.payload::jsonb->'metadata'->'meaning_version',to_jsonb(now.version));
       IF NOT FOUND OR protected.evidence->'events'->0->>'scope' IS DISTINCT FROM q.scope
       THEN RAISE SQLSTATE 'PZ020'; END IF;
    END IF;
    cause_key:=jsonb_build_array('basis',k,nv)::text;
    PERFORM 1 FROM @schema@.memory_thought_work wx WHERE wx.thought_id=child.id FOR UPDATE;
    IF FOUND THEN
       -- Stock semantics: an identical already pending cause is idempotent.
       -- Never replace, swallow or steal a different or running generation.
       IF EXISTS (SELECT 1 FROM @schema@.memory_thought_work wx
          JOIN @schema@.memory_thought_work_causes cx ON cx.thought_id=wx.thought_id AND cx.generation=wx.desired_generation
          JOIN @schema@.memory_thought_cause_sessions cs ON (cs.thought_id,cs.cause)=(cx.thought_id,cx.cause)
          WHERE wx.thought_id=child.id AND wx.status='pending' AND wx.action='refresh'
            AND wx.desired_version=child.version AND wx.desired_generation>wx.completed_generation
            AND wx.lease_token IS NULL AND wx.lease_until IS NULL AND cx.cause=cause_key AND cs.session_id=q.session_id
            AND (SELECT count(*) FROM @schema@.memory_thought_cause_sessions exact_cohort
                 WHERE (exact_cohort.thought_id,exact_cohort.cause)=(cx.thought_id,cx.cause))=1
            AND (SELECT count(*) FROM @schema@.memory_thought_work_causes candidate
                 WHERE candidate.thought_id=wx.thought_id AND candidate.generation>wx.completed_generation)=1)
       THEN CONTINUE; END IF;
       RAISE SQLSTATE 'PZ020';
    END IF;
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

CREATE OR REPLACE FUNCTION @schema@.freeze_two_basis_refresh(parent text,wanted bigint,owner text)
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
 LEFT JOIN @schema@.memory_thought_aliases moved ON moved.alias_id=left_basis->>'thought_id'
       AND moved.alias_version=(left_basis->>'version')::int
 JOIN @schema@.memory_thoughts changed ON changed.id=coalesce(moved.canonical_id,left_basis->>'thought_id')
       AND (moved.alias_id IS NULL OR changed.current_version=moved.merged_version)
 JOIN @schema@.memory_thought_versions new ON (new.thought_id,new.version)=(changed.id,changed.current_version)
 JOIN @schema@.memory_thought_versions old ON old.thought_id=left_basis->>'thought_id' AND old.version=(left_basis->>'version')::int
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
   AND (moved.alias_id IS NOT NULL OR (old.version<new.version
     AND coalesce(old.payload::jsonb->'metadata'->'meaning_version',to_jsonb(old.version))
         IS DISTINCT FROM coalesce(new.payload::jsonb->'metadata'->'meaning_version',to_jsonb(new.version))))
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

