-- Only for the review fixture. The owner writer resolves known device identity
-- in its own generation before invoking this exact stage transaction.
CREATE FUNCTION @schema@.issue_private_producer_enrollment(
 expected_generation text, sel text, producer text, session_key text
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF expected_generation IS DISTINCT FROM '00000000000000000000000000000000'
    OR sel IS NULL OR sel!~'^[0-9a-f]{64}$' OR producer IS NULL OR session_key IS NULL
    OR length(producer)>2048 OR length(session_key)>2048 OR btrim(producer)='' OR btrim(session_key)=''
 THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
  JOIN @schema@.memory_database_clear_state st USING(singleton)
  WHERE b.singleton=1 AND b.stage='@stage@' AND st.revision=expected_generation
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
  FOR SHARE OF b,st;
 IF NOT FOUND THEN RETURN false; END IF;
 INSERT INTO @schema@.memory_private_producer_enrollment(stage,principal_selector,producer_id,session_id,active)
   VALUES('@stage@',sel,producer,session_key,true)
   ON CONFLICT (stage,producer_id,session_id) DO NOTHING;
 RETURN EXISTS(SELECT 1 FROM @schema@.memory_private_producer_enrollment r
      WHERE (r.stage,r.principal_selector,r.producer_id,r.session_id)=('@stage@',sel,producer,session_key)
        AND r.active IS TRUE);
END $$;
REVOKE ALL ON FUNCTION @schema@.issue_private_producer_enrollment(text,text,text,text) FROM PUBLIC;
