-- Pair leases are distinct from single-thought maintenance leases.
CREATE TABLE @schema@.memory_thought_pair_reviews(
 id text PRIMARY KEY,left_id text NOT NULL,left_version int NOT NULL,
 right_id text NOT NULL,right_version int NOT NULL,session_id text NOT NULL,scope text NOT NULL,
 status text NOT NULL CHECK(status IN ('pending','running','completed','failed')),
 attempts int NOT NULL DEFAULT 0 CHECK(attempts>=0),available_at timestamptz NOT NULL,
 lease_token text,lease_until timestamptz,outcome text,added_at timestamptz NOT NULL,
 UNIQUE(left_id,right_id),CHECK(left_id COLLATE "C"<right_id COLLATE "C"),
 FOREIGN KEY(left_id,left_version) REFERENCES @schema@.memory_thought_versions(thought_id,version),
 FOREIGN KEY(right_id,right_version) REFERENCES @schema@.memory_thought_versions(thought_id,version)
);
CREATE INDEX ON @schema@.memory_thought_pair_reviews(status,available_at,id);

CREATE FUNCTION @schema@.freeze_pair_inputs(job text,token text)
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
   AND p.document::jsonb='{"mode":"all","included_session_ids":[],"excluded_session_ids":[],"added_from":null,"added_through":null}'::jsonb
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

CREATE FUNCTION @schema@.claim_private_pair(job text,seconds int)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE owner text;
BEGIN
 IF seconds NOT BETWEEN 1 AND 3600 OR seconds IS NULL THEN RETURN NULL; END IF;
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

CREATE FUNCTION @schema@.settle_private_pair_nonmerge(job text,token text,decision text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF decision IS NULL OR decision NOT IN ('different','ambiguous') THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_thought_pair_reviews WHERE id=job AND status='running'
   AND lease_token=token AND lease_until>clock_timestamp() FOR UPDATE;
 IF NOT FOUND OR NOT EXISTS(SELECT 1 FROM @schema@.freeze_pair_inputs(job,token)) THEN RETURN false; END IF;
 UPDATE @schema@.memory_thought_pair_reviews SET status='completed',outcome=decision,
    lease_until=NULL,lease_token=NULL WHERE id=job;
 RETURN true;
END $$;
