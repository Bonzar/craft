-- Initial operational work tables for the PostgreSQL authority schema.
-- Owned by the provisioner, never created by Base startup.
CREATE TABLE @schema@.memory_base_pg_migrations(
  version integer PRIMARY KEY CHECK(version>0),
  digest text NOT NULL CHECK(digest~'^[0-9a-f]{64}$')
);
CREATE TABLE @schema@.memory_capture_jobs(
  id text PRIMARY KEY,event_id text NOT NULL UNIQUE,status text NOT NULL,
  phase text NOT NULL,updated_at text NOT NULL,available_at text NOT NULL,created_at text NOT NULL,
  attempts integer NOT NULL DEFAULT 0, error text, lease_token text,lease_until text,
  extracted_ids text NOT NULL DEFAULT '[]'
);
CREATE TABLE @schema@.memory_interactive_queries(
  id text PRIMARY KEY,request_key text UNIQUE,arguments text NOT NULL,
  state text NOT NULL CHECK(state IN ('queued','running','completed','failed')),
  result text,created double precision NOT NULL,version_conflicts integer NOT NULL DEFAULT 0,
  retry_after double precision NOT NULL DEFAULT 0,claim_token text
);
CREATE TABLE @schema@.memory_interactive_query_slots(
  slot integer PRIMARY KEY CHECK(slot>0),
  job_id text UNIQUE REFERENCES @schema@.memory_interactive_queries(id)
);
CREATE TABLE @schema@.memory_interactive_query_admission(
  kind integer NOT NULL,identity text NOT NULL,PRIMARY KEY(kind,identity)
);
CREATE INDEX memory_interactive_queries_waiting ON @schema@.memory_interactive_queries(created,id) WHERE state='queued';
CREATE INDEX memory_interactive_queries_active_request ON @schema@.memory_interactive_queries(md5(arguments))
 WHERE state IN ('queued','running');
CREATE TABLE @schema@.memory_thought_work(
  thought_id text PRIMARY KEY,desired_version bigint NOT NULL,status text NOT NULL,
  available_at timestamptz NOT NULL,action text NOT NULL,desired_generation bigint NOT NULL,
  completed_generation bigint NOT NULL DEFAULT 0,claimed_generation bigint NOT NULL DEFAULT 0,
  attempts integer NOT NULL DEFAULT 0,completed_version bigint NOT NULL DEFAULT 0,
  lease_token text,lease_until timestamptz,error text
);
CREATE TABLE @schema@.memory_thought_work_causes(
  thought_id text NOT NULL,cause text NOT NULL,generation bigint NOT NULL,
  added_at timestamptz NOT NULL,PRIMARY KEY(thought_id,cause)
);
CREATE TABLE @schema@.memory_thought_cause_sessions(
  thought_id text NOT NULL,cause text NOT NULL,session_id text NOT NULL,
  PRIMARY KEY(thought_id,cause,session_id),
  FOREIGN KEY(thought_id,cause) REFERENCES @schema@.memory_thought_work_causes(thought_id,cause)
);
-- Lock exact rows before reading the clock, so waiting for a concurrent
-- ownership transition never extends an already expired lease.
CREATE FUNCTION @schema@.renew_capture_owner(job text, event text, token text, seconds integer)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE expires text;
BEGIN
  IF token IS NULL OR token !~ '^[0-9a-f]{32}$' OR seconds IS NULL OR seconds NOT BETWEEN 1 AND 3600
     OR NOT EXISTS (SELECT 1 FROM @schema@.memory_base_pg_contract WHERE singleton=1 AND stage='@stage@')
  THEN RETURN false; END IF;
  SELECT lease_until INTO expires FROM @schema@.memory_capture_jobs
    WHERE id=job AND event_id=event AND lease_token=token AND status='running' FOR UPDATE;
  IF NOT FOUND OR expires IS NULL OR expires::timestamptz<=clock_timestamp() THEN RETURN false; END IF;
  UPDATE @schema@.memory_capture_jobs
    SET lease_until=to_char(greatest(expires::timestamptz,clock_timestamp()+seconds*interval '1 second')
                AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00' WHERE id=job;
  RETURN true;
END $$;
CREATE FUNCTION @schema@.verify_query_owner(job text, token text)
RETURNS boolean LANGUAGE sql SECURITY DEFINER STABLE SET search_path=pg_catalog,pg_temp AS $$
  SELECT coalesce(token ~ '^[0-9a-f]{32}$',false)
    AND EXISTS (SELECT 1 FROM @schema@.memory_base_pg_contract WHERE singleton=1 AND stage='@stage@')
    AND EXISTS (SELECT 1 FROM @schema@.memory_interactive_queries
                WHERE id=job AND claim_token=token AND state='running')
$$;
CREATE FUNCTION @schema@.renew_thought_owner(thought text, generation bigint, token text, seconds integer)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE expires timestamptz;
BEGIN
  IF token IS NULL OR token !~ '^[0-9a-f]{32}$' OR generation IS NULL OR generation<1
     OR seconds IS NULL OR seconds NOT BETWEEN 1 AND 3600
     OR NOT EXISTS (SELECT 1 FROM @schema@.memory_base_pg_contract WHERE singleton=1 AND stage='@stage@')
  THEN RETURN false; END IF;
  SELECT lease_until INTO expires FROM @schema@.memory_thought_work
    WHERE thought_id=thought AND claimed_generation=generation AND lease_token=token AND status='running' FOR UPDATE;
  IF NOT FOUND OR expires IS NULL OR expires<=clock_timestamp() THEN RETURN false; END IF;
  UPDATE @schema@.memory_thought_work SET lease_until=greatest(expires,clock_timestamp()+seconds*interval '1 second')
    WHERE thought_id=thought;
  RETURN true;
END $$;
