-- Current access to exact historical receipts, without rewriting them.
CREATE TABLE @schema@.memory_thought_answer_lineage(
 thought_id text NOT NULL,version int NOT NULL,original_id text NOT NULL,original_version int NOT NULL,
 PRIMARY KEY(thought_id,version,original_id,original_version),
 FOREIGN KEY(thought_id,version) REFERENCES @schema@.memory_thought_versions(thought_id,version),
 FOREIGN KEY(original_id,original_version) REFERENCES @schema@.memory_thought_versions(thought_id,version),
 CHECK((thought_id,version)<>(original_id,original_version))
);

CREATE FUNCTION @schema@.publish_private_pair_merge_with_history(job text,token text,left_wire text,right_wire text,merged_wire text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE q record; frozen record; keep jsonb; lose jsonb; merged jsonb; expected jsonb;
 k text; l text; kv int; lv int; nv int; linked record; material jsonb; edge text; stamp text;
 peers text[]; locked_rows int; from_id text; to_id text; sv int; tv int;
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
 -- The directed native entry has exactly two immutable direct raw bases.
 -- A dependent graph needs its own verified scheduling transaction.
 IF EXISTS(SELECT 1 FROM @schema@.memory_thought_dependencies WHERE dependency_id IN(k,l))
 THEN RETURN false; END IF;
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
 UPDATE @schema@.memory_thought_pair_reviews SET status='completed',outcome='merged',lease_token=NULL,lease_until=NULL
 WHERE id=job AND status='running' AND lease_token=token AND lease_until>clock_timestamp();
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ020'; END IF;
 RETURN true;
EXCEPTION WHEN SQLSTATE 'PZ020' THEN RETURN false;
END $$;

-- Exact captured provenance survives a native retired alias; never guess.
CREATE OR REPLACE FUNCTION @schema@.map_resolved_capture_scope(wanted_session text,wanted_scope text)
RETURNS TABLE(event jsonb,ordinal bigint,thought text,proofs jsonb)
LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 WITH RECURSIVE raw_scope AS MATERIALIZED (
   SELECT e.id FROM @schema@.memory_raw_events e WHERE (e.session_id,e.scope)=(wanted_session,wanted_scope)
   ORDER BY e.id COLLATE "C" LIMIT 17
 ), paths(event_id,identity,depth,seen) AS (
   SELECT e.id,p.thought_id,0,ARRAY[p.thought_id]
   FROM raw_scope e
   JOIN @schema@.memory_private_capture_thoughts p ON p.event_id=e.id
   JOIN @schema@.memory_thought_versions starter ON (starter.thought_id,starter.version)=(p.thought_id,p.version)
   WHERE starter.payload::jsonb->'bases'->0->>'event_id'=e.id
   UNION ALL
   SELECT chain.event_id,alias.canonical_id,chain.depth+1,chain.seen||alias.canonical_id
   FROM paths chain JOIN @schema@.memory_thought_aliases alias ON alias.alias_id=chain.identity
   WHERE chain.depth<16 AND NOT alias.canonical_id=ANY(chain.seen)
 ), matched AS MATERIALIZED (
   SELECT e.id AS event_id,to_jsonb(e) AS event,o.intake_ordinal,v.thought_id,v.version,v.payload
   FROM paths p JOIN @schema@.memory_raw_events e ON e.id=p.event_id
   JOIN @schema@.memory_source_order o ON o.event_id=e.id
   JOIN @schema@.memory_capture_jobs j ON j.event_id=e.id AND j.status='completed' AND j.phase='done'
   JOIN @schema@.memory_thoughts h ON h.id=p.identity
   JOIN @schema@.memory_thought_versions v ON (v.thought_id,v.version)=(h.id,h.current_version)
   WHERE NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_aliases alias WHERE alias.alias_id=p.identity)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=e.id)
   AND v.payload::jsonb->'metadata'->>'verification'='accepted'
   AND NOT (v.payload::jsonb->'metadata' ? 'selection_context')
   AND v.payload::jsonb->'origin'->>'session_id'=wanted_session
   AND (v.payload::jsonb->'origin'->>'event_id') IN(SELECT id FROM raw_scope)
   AND EXISTS(SELECT 1 FROM jsonb_array_elements(v.payload::jsonb->'bases') b WHERE b->>'event_id'=e.id)
   AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(v.payload::jsonb->'bases') b
       WHERE b->>'event_id' IS NULL OR (b->>'event_id') NOT IN (SELECT id FROM raw_scope))
 )
 SELECT m.event,m.intake_ordinal,m.payload,coalesce((SELECT jsonb_agg(row_doc) FROM (
    SELECT to_jsonb(checks) AS row_doc FROM @schema@.memory_thought_reuse_checks checks
    WHERE (checks.thought_id,checks.version)=(m.thought_id,m.version)
    UNION ALL
    SELECT jsonb_build_object('question',checks.question,'frontier','',
             'proofs',jsonb_agg(proof.value)::text)
    FROM @schema@.memory_thought_answer_lineage inherited
    JOIN @schema@.memory_thought_reuse_checks checks ON
         (checks.thought_id,checks.version)=(inherited.original_id,inherited.original_version)
    JOIN @schema@.memory_thought_versions historical ON
         (historical.thought_id,historical.version)=(inherited.original_id,inherited.original_version)
    CROSS JOIN LATERAL jsonb_array_elements(checks.proofs::jsonb) proof(value)
    WHERE (inherited.thought_id,inherited.version)=(m.thought_id,m.version)
      AND historical.payload::jsonb->'origin'->>'session_id'=wanted_session
      AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(historical.payload::jsonb->'bases') h
                   WHERE h->>'event_id' IS NULL OR (h->>'event_id') NOT IN (SELECT id FROM raw_scope))
      AND proof.value->>'kind'='answer_receipt' AND proof.value->'scopes'=jsonb_build_array(wanted_scope)
    GROUP BY checks.thought_id,checks.version,checks.question
 ) exact),'[]')
 FROM matched m
 WHERE (SELECT count(*) FROM raw_scope) BETWEEN 1 AND 16
   AND (SELECT count(*) FROM matched)=(SELECT count(*) FROM raw_scope)
 ORDER BY m.intake_ordinal
$$;

