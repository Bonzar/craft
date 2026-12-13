-- Disposable first enrollment plan. No self-issuance, no reset or stage bypass.
CREATE TABLE @schema@.memory_private_producer_enrollment(
 stage text NOT NULL CHECK(stage IN ('test','prod')),
 principal_selector text NOT NULL CHECK(principal_selector~'^[0-9a-f]{64}$'),
 producer_id text NOT NULL CHECK(length(producer_id) BETWEEN 1 AND 2048 AND btrim(producer_id)<>''),
 session_id text NOT NULL CHECK(length(session_id) BETWEEN 1 AND 2048 AND btrim(session_id)<>''),
 active boolean NOT NULL,
 enrolled_stream text UNIQUE REFERENCES @schema@.memory_ingest_streams(stream_id),
 PRIMARY KEY(stage,producer_id,session_id)
);
REVOKE ALL ON @schema@.memory_private_producer_enrollment FROM PUBLIC;
CREATE FUNCTION @schema@.enroll_exact_private_producer(sel text, producer text, session_key text)
 RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE a @schema@.memory_private_producer_enrollment%ROWTYPE; id text; epoch_key text; result jsonb;
BEGIN
 IF sel IS NULL OR sel!~'^[0-9a-f]{64}$' OR producer IS NULL OR session_key IS NULL
    OR length(producer)>2048 OR length(session_key)>2048 OR btrim(producer)='' OR btrim(session_key)=''
 THEN RETURN NULL; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
  JOIN @schema@.memory_database_clear_state st USING(singleton)
  WHERE b.singleton=1 AND b.stage='@stage@' AND st.revision='00000000000000000000000000000000'
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
  FOR SHARE OF b,st;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT r.* INTO a FROM @schema@.memory_private_producer_enrollment r WHERE
    (r.stage,r.principal_selector,r.producer_id,r.session_id)=('@stage@',sel,producer,session_key)
    AND r.active IS TRUE FOR UPDATE;
 IF NOT FOUND THEN RETURN NULL; END IF;
 IF a.enrolled_stream IS NOT NULL THEN
    -- Reuse only the existing-grant contract; do not reinstate a revoked grant.
    result:=@schema@.register_existing_private_producer(sel,producer,session_key,NULL);
    IF result->>'stream_id' IS DISTINCT FROM a.enrolled_stream THEN RETURN NULL; END IF;
    RETURN result;
 END IF;
 IF EXISTS(SELECT 1 FROM @schema@.memory_ingest_streams s
     WHERE (s.producer_id,s.session_id)=(producer,session_key))
 THEN RETURN NULL; END IF;
 id:=gen_random_uuid()::text; epoch_key:=gen_random_uuid()::text;
 INSERT INTO @schema@.memory_ingest_streams(stream_id,producer_id,session_id,epoch)
    VALUES(id,producer,session_key,epoch_key);
 INSERT INTO @schema@.memory_ingest_principal_grants(stage,principal_selector,producer_id,session_id,stream_id,epoch,active)
    VALUES('@stage@',sel,producer,session_key,id,epoch_key,true);
 UPDATE @schema@.memory_private_producer_enrollment SET enrolled_stream=id
   WHERE (stage,producer_id,session_id)=('@stage@',producer,session_key);
 result:=@schema@.register_existing_private_producer(sel,producer,session_key,NULL);
 IF result->>'stream_id' IS DISTINCT FROM id THEN RAISE EXCEPTION 'enrollment did not establish exact stock grant'; END IF;
 RETURN result;
END $$;
REVOKE ALL ON FUNCTION @schema@.enroll_exact_private_producer(text,text,text) FROM PUBLIC;
