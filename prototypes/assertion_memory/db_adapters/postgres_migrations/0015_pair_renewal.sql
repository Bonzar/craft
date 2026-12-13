-- Renewal holds only the exact current pair and current stage policy.
CREATE FUNCTION @schema@.renew_private_pair(job text,token text,seconds int)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF seconds IS NULL OR seconds NOT BETWEEN 1 AND 3600 OR token IS NULL OR token!~'^[0-9a-f]{32}$'
 THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
   JOIN @schema@.memory_processing_control c USING(singleton)
   JOIN @schema@.memory_database_clear_state g USING(singleton)
   JOIN @schema@.memory_queue_processing_policy p USING(singleton)
   WHERE b.singleton=1 AND b.stage='@stage@' AND c.paused=0 AND g.revision='00000000000000000000000000000000'
   FOR SHARE OF b,c,g,p;
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_thought_pair_reviews WHERE id=job AND status='running'
    AND lease_token=token AND lease_until>clock_timestamp() FOR UPDATE;
 IF NOT FOUND OR NOT EXISTS(SELECT 1 FROM @schema@.freeze_pair_inputs(job,token)) THEN RETURN false; END IF;
 UPDATE @schema@.memory_thought_pair_reviews SET lease_until=clock_timestamp()+seconds*interval '1 second'
    WHERE id=job AND status='running' AND lease_token=token AND lease_until>clock_timestamp();
 RETURN FOUND;
END $$;
