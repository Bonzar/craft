-- Pair review and derived refresh share the one stock links budget.
CREATE TABLE @schema@.memory_link_slots(
 slot int PRIMARY KEY CHECK(slot BETWEEN 1 AND 4),
 kind text,job_id text,generation bigint,owner_token text,
 CHECK((kind IS NULL AND job_id IS NULL AND generation IS NULL AND owner_token IS NULL)
    OR (kind IN('pair','refresh') AND job_id IS NOT NULL AND generation IS NOT NULL
        AND owner_token IS NOT NULL AND owner_token~'^[0-9a-f]{32}$'
        AND (kind='pair' AND generation=0 OR kind='refresh' AND generation>0))),
 UNIQUE(kind,job_id,generation)
);
INSERT INTO @schema@.memory_link_slots(slot) SELECT generate_series(1,4);

CREATE FUNCTION @schema@.reserve_private_link_slot()
RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE cap int; owned_slot int;
BEGIN
 SELECT l.links INTO cap FROM @schema@.memory_queue_parallelism l WHERE l.singleton=1 FOR SHARE;
 IF NOT FOUND OR (SELECT count(*) FROM @schema@.memory_link_slots)<>4 THEN RETURN NULL; END IF;
 SELECT s.slot INTO owned_slot FROM @schema@.memory_link_slots s
 WHERE s.slot BETWEEN 1 AND cap AND s.job_id IS NULL AND NOT EXISTS(
    SELECT 1 FROM @schema@.memory_link_slots higher WHERE higher.slot>cap AND higher.job_id IS NOT NULL)
 ORDER BY s.slot LIMIT 1 FOR UPDATE OF s SKIP LOCKED;
 RETURN owned_slot;
END $$;
REVOKE ALL ON FUNCTION @schema@.reserve_private_link_slot() FROM PUBLIC;


CREATE OR REPLACE FUNCTION @schema@.claim_private_pair(job text,seconds int)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE owner text; owned_slot int;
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
 owned_slot:=@schema@.reserve_private_link_slot();
 IF owned_slot IS NULL THEN RETURN NULL; END IF;
 PERFORM 1 FROM @schema@.memory_thought_pair_reviews WHERE id=job
   AND status='pending' AND available_at<=clock_timestamp() AND attempts<5 FOR UPDATE SKIP LOCKED;
 IF NOT FOUND THEN RETURN NULL; END IF;
 owner:=replace(gen_random_uuid()::text,'-','');
 UPDATE @schema@.memory_thought_pair_reviews SET status='running',lease_token=owner,
    lease_until=clock_timestamp()+seconds*interval '1 second',attempts=attempts+1 WHERE id=job;
 IF NOT EXISTS(SELECT 1 FROM @schema@.freeze_pair_inputs(job,owner)) THEN
   RAISE SQLSTATE 'PZ019';
 END IF;
 UPDATE @schema@.memory_link_slots SET kind='pair',job_id=job,generation=0,owner_token=owner WHERE slot=owned_slot;
 RETURN owner;
EXCEPTION WHEN SQLSTATE 'PZ019' THEN RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION @schema@.claim_exact_maintenance(thought text, generation bigint, authority_generation text, seconds int)
RETURNS TABLE(version bigint,token text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
  policy jsonb; requested bigint; owner text; owned_slot int;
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
  owned_slot:=@schema@.reserve_private_link_slot();
  IF owned_slot IS NULL THEN RETURN; END IF;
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
  UPDATE @schema@.memory_link_slots SET kind='refresh',job_id=thought,
       generation=claim_exact_maintenance.generation,owner_token=owner WHERE slot=owned_slot;
  RETURN QUERY SELECT requested,owner;
END $$;

CREATE FUNCTION @schema@.private_pair_candidates(n int)
RETURNS TABLE(id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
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
 ORDER BY q.available_at,q.id COLLATE "C" LIMIT least(greatest(coalesce(n,0),0),4)
$$;

CREATE FUNCTION @schema@.private_refresh_candidates(n int)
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
 ORDER BY w.available_at,w.thought_id COLLATE "C" LIMIT least(greatest(coalesce(n,0),0),4)
$$;

CREATE FUNCTION @schema@.release_private_pair_slot()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 UPDATE @schema@.memory_link_slots SET kind=NULL,job_id=NULL,generation=NULL,owner_token=NULL
 WHERE kind='pair' AND job_id=OLD.id AND generation=0 AND owner_token=OLD.lease_token;
 RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION @schema@.release_private_pair_slot() FROM PUBLIC;
CREATE TRIGGER release_private_pair_slot AFTER UPDATE OF status ON @schema@.memory_thought_pair_reviews
FOR EACH ROW WHEN (OLD.status='running' AND NEW.status='completed' AND NEW.lease_token IS NULL)
EXECUTE FUNCTION @schema@.release_private_pair_slot();

CREATE FUNCTION @schema@.release_private_refresh_slot()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 UPDATE @schema@.memory_link_slots SET kind=NULL,job_id=NULL,generation=NULL,owner_token=NULL
 WHERE kind='refresh' AND job_id=OLD.thought_id AND generation=OLD.claimed_generation AND owner_token=OLD.lease_token;
 RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION @schema@.release_private_refresh_slot() FROM PUBLIC;
CREATE TRIGGER release_private_refresh_slot AFTER UPDATE OF completed_generation ON @schema@.memory_thought_work
FOR EACH ROW WHEN (OLD.status='running' AND NEW.completed_generation=OLD.claimed_generation
    AND NEW.completed_generation>OLD.completed_generation AND NEW.lease_token IS NULL)
EXECUTE FUNCTION @schema@.release_private_refresh_slot();

CREATE FUNCTION @schema@.private_set_link_capacity(wanted int,expected text,next_revision text)
RETURNS TABLE(links int,revision text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE previous int; version text;
BEGIN
 IF wanted IS NULL OR wanted NOT BETWEEN 1 AND 4 OR expected IS NULL OR expected!~'^[0-9a-f]{32}$'
 OR next_revision IS NULL OR next_revision!~'^[0-9a-f]{32}$' OR next_revision=expected THEN RETURN; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover) FOR SHARE OF b,g;
 IF NOT FOUND THEN RETURN; END IF;
 SELECT l.links,l.revision INTO previous,version FROM @schema@.memory_queue_parallelism l
 WHERE l.singleton=1 FOR UPDATE;
 IF NOT FOUND OR version<>expected THEN RETURN; END IF;
 IF previous=wanted THEN RETURN QUERY SELECT previous,version; RETURN; END IF;
 UPDATE @schema@.memory_queue_parallelism l SET links=wanted,revision=next_revision WHERE l.singleton=1;
 RETURN QUERY SELECT wanted,next_revision;
END $$;


