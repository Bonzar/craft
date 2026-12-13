-- Existing browser owner pause only; no delete, restore, scheduler policy or data grants.
CREATE FUNCTION @schema@.read_private_owner_pause()
RETURNS TABLE(paused boolean,revision text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT c.paused=1,c.revision FROM @schema@.memory_processing_control c
 JOIN @schema@.memory_base_pg_contract b USING(singleton)
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE c.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
 AND c.paused IN (0,1) AND c.revision~'^[0-9a-f]{32}$'
$$;

CREATE FUNCTION @schema@.set_private_owner_pause(requested boolean,expected text,next_revision text)
RETURNS TABLE(paused boolean,revision text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE old_value integer; old_revision text;
BEGIN
 IF requested IS NULL OR expected IS NULL OR expected !~ '^[0-9a-f]{32}$'
   OR next_revision IS NULL OR next_revision !~ '^[0-9a-f]{32}$' OR next_revision=expected
 THEN RETURN; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
 FOR SHARE OF b,g;
 IF NOT FOUND THEN RETURN; END IF;
 SELECT c.paused,c.revision INTO old_value,old_revision
 FROM @schema@.memory_processing_control c WHERE c.singleton=1 FOR UPDATE;
 IF NOT FOUND OR old_revision<>expected OR old_value NOT IN (0,1) THEN RETURN; END IF;
 IF (old_value=1)=requested THEN RETURN QUERY SELECT requested,old_revision; RETURN; END IF;
 UPDATE @schema@.memory_processing_control c SET paused=CASE WHEN requested THEN 1 ELSE 0 END,
 revision=next_revision WHERE c.singleton=1;
 RETURN QUERY SELECT requested,next_revision;
END $$;
