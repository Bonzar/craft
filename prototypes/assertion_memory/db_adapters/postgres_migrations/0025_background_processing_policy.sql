-- Stock background policy follows immutable work cause data. Interactive queries remain independently scoped.
CREATE FUNCTION @schema@.private_maintenance_policy_allows(doc jsonb,parent text,done bigint,wanted bigint)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT @schema@.valid_private_capture_policy(doc) AND CASE
 WHEN doc='{"mode":"all","included_session_ids":[],"excluded_session_ids":[],"added_from":null,"added_through":null}'::jsonb
 THEN true ELSE
 EXISTS(SELECT 1 FROM @schema@.memory_thought_work_causes x
   WHERE x.thought_id=parent AND x.generation>done AND x.generation<=wanted)
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_work_causes x
   WHERE x.thought_id=parent AND x.generation>done AND x.generation<=wanted AND
      (NOT @schema@.private_capture_policy_allows(doc||'{"mode":"all","included_session_ids":[],"excluded_session_ids":[]}'::jsonb,NULL,
           to_char(x.added_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00')
      OR ((doc->>'mode'='include' OR doc->'excluded_session_ids'<>'[]'::jsonb) AND
         (NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_cause_sessions s
                WHERE s.thought_id=x.thought_id AND s.cause=x.cause)
          OR EXISTS(SELECT 1 FROM @schema@.memory_thought_cause_sessions s
                WHERE s.thought_id=x.thought_id AND s.cause=x.cause AND NOT
                    @schema@.private_capture_policy_allows(doc,s.session_id,
                        to_char(x.added_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00'))))))
 END
$$;
REVOKE ALL ON FUNCTION @schema@.private_maintenance_policy_allows(jsonb,text,bigint,bigint) FROM PUBLIC;


CREATE OR REPLACE FUNCTION @schema@.freeze_pair_inputs(job text,token text)
RETURNS TABLE(left_wire text,right_wire text,left_raw jsonb,right_raw jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT l.payload,r.payload,to_jsonb(a),to_jsonb(b)
 FROM @schema@.memory_thought_pair_reviews q
 JOIN @schema@.memory_thoughts lh ON (lh.id,lh.current_version)=(q.left_id,q.left_version)
 JOIN @schema@.memory_thoughts rh ON (rh.id,rh.current_version)=(q.right_id,q.right_version)
 JOIN @schema@.memory_thought_versions l ON (l.thought_id,l.version)=(q.left_id,q.left_version)
 JOIN @schema@.memory_thought_versions r ON (r.thought_id,r.version)=(q.right_id,q.right_version)
 JOIN @schema@.memory_raw_events a ON a.id=l.payload::jsonb->'origin'->>'event_id'
 JOIN @schema@.memory_raw_events b ON b.id=r.payload::jsonb->'origin'->>'event_id'
 JOIN @schema@.memory_base_pg_contract contract ON contract.singleton=1 AND contract.stage='@stage@'
 JOIN @schema@.memory_database_clear_state g ON g.singleton=1
 JOIN @schema@.memory_processing_control c ON c.singleton=1
 JOIN @schema@.memory_queue_processing_policy p ON p.singleton=1
 WHERE q.id=job AND q.status='running' AND q.lease_token=token AND q.lease_until>statement_timestamp()
   AND g.revision='00000000000000000000000000000000' AND c.paused=0 AND p.revision<>g.revision
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND @schema@.private_capture_policy_allows(p.document::jsonb,q.session_id,
       to_char(q.added_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00')
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_aliases x WHERE x.alias_id IN(q.left_id,q.right_id))
   AND (a.session_id,a.scope,b.session_id,b.scope)=(q.session_id,q.scope,q.session_id,q.scope)
   AND a.actor=b.actor AND a.source=b.source AND a.id<>b.id
   AND a.source NOT LIKE 'codex://%' AND a.metadata::jsonb->>'role'='user' AND b.metadata::jsonb->>'role'='user'
   AND l.payload::jsonb->'origin'->>'kind'='source_interpretation'
   AND r.payload::jsonb->'origin'->>'kind'='source_interpretation'
   AND l.payload::jsonb->'metadata'->>'verification'='accepted'
   AND r.payload::jsonb->'metadata'->>'verification'='accepted'
   AND NOT (l.payload::jsonb->'metadata' ? 'selection_context' OR r.payload::jsonb->'metadata' ? 'selection_context')
   AND jsonb_array_length(l.payload::jsonb->'bases')=1 AND jsonb_array_length(r.payload::jsonb->'bases')=1
   AND l.payload::jsonb->'bases'->0->>'event_id'=a.id AND r.payload::jsonb->'bases'->0->>'event_id'=b.id
$$;

CREATE OR REPLACE FUNCTION @schema@.next_private_pair()
RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT q.id FROM @schema@.memory_thought_pair_reviews q
 JOIN @schema@.memory_thoughts lh ON (lh.id,lh.current_version)=(q.left_id,q.left_version)
 JOIN @schema@.memory_thoughts rh ON (rh.id,rh.current_version)=(q.right_id,q.right_version)
 JOIN @schema@.memory_thought_versions l ON (l.thought_id,l.version)=(q.left_id,q.left_version)
 JOIN @schema@.memory_thought_versions r ON (r.thought_id,r.version)=(q.right_id,q.right_version)
 JOIN @schema@.memory_raw_events a ON a.id=l.payload::jsonb->'origin'->>'event_id'
 JOIN @schema@.memory_raw_events z ON z.id=r.payload::jsonb->'origin'->>'event_id'
 JOIN @schema@.memory_processing_control c ON c.singleton=1
 JOIN @schema@.memory_base_pg_contract b ON b.singleton=1 AND b.stage='@stage@'
 JOIN @schema@.memory_database_clear_state g ON g.singleton=1
 JOIN @schema@.memory_queue_processing_policy p ON p.singleton=1
 WHERE q.status='pending' AND q.attempts<5 AND q.available_at<=statement_timestamp()
   AND (a.session_id,a.scope,z.session_id,z.scope)=(q.session_id,q.scope,q.session_id,q.scope)
   AND c.paused=0 AND g.revision='00000000000000000000000000000000'
   AND p.revision<>g.revision AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND @schema@.private_capture_policy_allows(p.document::jsonb,q.session_id,
       to_char(q.added_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00')
 ORDER BY q.available_at,q.id COLLATE "C" LIMIT 1
$$;

CREATE OR REPLACE FUNCTION @schema@.claim_private_pair(job text,seconds int)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE owner text;
BEGIN
 IF seconds NOT BETWEEN 1 AND 3600 OR seconds IS NULL THEN RETURN NULL; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 JOIN @schema@.memory_processing_control c USING(singleton)
 JOIN @schema@.memory_queue_processing_policy p USING(singleton)
 WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
 AND c.paused=0 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
 FOR SHARE OF b,g,c,p;
 IF NOT FOUND THEN RETURN NULL; END IF;
 PERFORM 1 FROM @schema@.memory_thought_pair_reviews WHERE id=job
   AND status='pending' AND available_at<=clock_timestamp() AND attempts<5 FOR UPDATE SKIP LOCKED;
 IF NOT FOUND THEN RETURN NULL; END IF;
 owner:=replace(gen_random_uuid()::text,'-','');
 UPDATE @schema@.memory_thought_pair_reviews SET status='running',lease_token=owner,
    lease_until=clock_timestamp()+seconds*interval '1 second',attempts=attempts+1 WHERE id=job;
 IF NOT EXISTS(SELECT 1 FROM @schema@.freeze_pair_inputs(job,owner)) THEN
   RAISE SQLSTATE 'PZ019';
 END IF;
 RETURN owner;
EXCEPTION WHEN SQLSTATE 'PZ019' THEN RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION @schema@.settle_private_pair_nonmerge(job text,token text,decision text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF decision IS NULL OR decision NOT IN ('different','ambiguous') THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 JOIN @schema@.memory_processing_control c USING(singleton)
 JOIN @schema@.memory_queue_processing_policy p USING(singleton)
 WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
 AND c.paused=0 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
 FOR SHARE OF b,g,c,p;
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_thought_pair_reviews WHERE id=job AND status='running'
   AND lease_token=token AND lease_until>clock_timestamp() FOR UPDATE;
 IF NOT FOUND OR NOT EXISTS(SELECT 1 FROM @schema@.freeze_pair_inputs(job,token)) THEN RETURN false; END IF;
 UPDATE @schema@.memory_thought_pair_reviews SET status='completed',outcome=decision,
    lease_until=NULL,lease_token=NULL WHERE id=job;
 RETURN true;
END $$;

CREATE OR REPLACE FUNCTION @schema@.claim_exact_maintenance(thought text, generation bigint, authority_generation text, seconds int)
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
  IF NOT FOUND THEN RETURN; END IF;
  SELECT desired_version INTO requested FROM @schema@.memory_thought_work
    WHERE thought_id=thought AND desired_generation=generation AND completed_generation<generation
      AND status='pending' AND action='refresh' AND available_at<=clock_timestamp()
      AND @schema@.private_maintenance_policy_allows(policy,thought,completed_generation,generation)
    FOR UPDATE SKIP LOCKED;
  IF NOT FOUND THEN RETURN; END IF;
  owner:=replace(gen_random_uuid()::text,'-','');
  UPDATE @schema@.memory_thought_work SET status='running',claimed_generation=generation,
        lease_token=owner,lease_until=clock_timestamp()+seconds*interval '1 second',attempts=attempts+1
        WHERE thought_id=thought;
  RETURN QUERY SELECT requested,owner;
END $$;

CREATE OR REPLACE FUNCTION @schema@.next_private_refresh()
RETURNS TABLE(thought_id text,generation bigint) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT w.thought_id,w.desired_generation FROM @schema@.memory_thought_work w
  JOIN @schema@.memory_base_pg_contract b ON b.singleton=1
  JOIN @schema@.memory_database_clear_state g ON g.singleton=b.singleton
  JOIN @schema@.memory_processing_control c ON c.singleton=b.singleton
  JOIN @schema@.memory_queue_processing_policy p ON p.singleton=b.singleton
 WHERE b.stage='@stage@' AND g.revision='00000000000000000000000000000000' AND c.paused=0
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND w.status='pending' AND w.action='refresh' AND w.available_at<=statement_timestamp()
   AND w.desired_generation>w.completed_generation
   AND @schema@.private_maintenance_policy_allows(p.document::jsonb,w.thought_id,w.completed_generation,w.desired_generation)
 ORDER BY w.available_at,w.thought_id COLLATE "C" LIMIT 1
$$;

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
  JOIN @schema@.memory_queue_processing_policy policy ON policy.singleton=b.singleton
 WHERE w.thought_id=parent AND w.status='running' AND w.action='refresh'
  AND @schema@.private_maintenance_policy_allows(policy.document::jsonb,w.thought_id,w.completed_generation,w.claimed_generation)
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
  JOIN @schema@.memory_queue_processing_policy policy ON policy.singleton=b.singleton
 WHERE w.thought_id=parent AND w.status='running' AND w.action='refresh'
  AND @schema@.private_maintenance_policy_allows(policy.document::jsonb,w.thought_id,w.completed_generation,w.claimed_generation)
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
  JOIN @schema@.memory_queue_processing_policy policy ON policy.singleton=b.singleton
 WHERE w.thought_id=parent AND w.status='running' AND w.action='refresh'
  AND @schema@.private_maintenance_policy_allows(policy.document::jsonb,w.thought_id,w.completed_generation,w.claimed_generation)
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
   AND @schema@.private_maintenance_policy_allows(policy.document::jsonb,w.thought_id,w.completed_generation,w.claimed_generation)
$$;

CREATE OR REPLACE FUNCTION @schema@.publish_private_refresh(parent text,generation bigint,owner_token text,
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
   JOIN @schema@.memory_queue_processing_policy p USING(singleton)
  JOIN @schema@.memory_processing_control c USING(singleton)
  WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
    AND c.paused=0 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover) FOR SHARE OF b,g,c,p;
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

CREATE OR REPLACE FUNCTION @schema@.publish_private_refresh_with_chain(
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
   JOIN @schema@.memory_queue_processing_policy p USING(singleton)
 WHERE b.singleton=1 AND b.stage='@stage@' AND ctl.paused=0 AND g.revision='00000000000000000000000000000000'
 FOR SHARE OF b,ctl,g,p;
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
