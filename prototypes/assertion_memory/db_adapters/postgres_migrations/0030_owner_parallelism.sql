-- Browser owner's stock three-lane settings. Exact single-row compare and set;
-- claims share a compatible config lock and reserve only their own lane slot.
CREATE FUNCTION @schema@.read_private_owner_parallelism()
RETURNS TABLE(questions int,utterances int,links int,revision text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT l.questions,l.utterances,l.links,l.revision
 FROM @schema@.memory_queue_parallelism l
 JOIN @schema@.memory_base_pg_contract b USING(singleton)
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE l.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND (SELECT count(*) FROM @schema@.memory_interactive_query_slots WHERE slot BETWEEN 1 AND 8)=8
   AND (SELECT count(*) FROM @schema@.memory_capture_slots)=4
   AND (SELECT count(*) FROM @schema@.memory_link_slots)=4
$$;

CREATE FUNCTION @schema@.set_private_owner_parallelism(q int,u int,k int,expected text,next_revision text)
RETURNS TABLE(questions int,utterances int,links int,revision text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE old record;
BEGIN
 IF q IS NULL OR u IS NULL OR k IS NULL OR q NOT BETWEEN 1 AND 8 OR u NOT BETWEEN 1 AND 4 OR k NOT BETWEEN 1 AND 4
 OR expected IS NULL OR expected!~'^[0-9a-f]{32}$' OR next_revision IS NULL
 OR next_revision!~'^[0-9a-f]{32}$' OR next_revision IN(expected,'00000000000000000000000000000000') THEN RETURN; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover) FOR SHARE OF b,g;
 IF NOT FOUND THEN RETURN; END IF;
 SELECT l.questions,l.utterances,l.links,l.revision INTO old FROM @schema@.memory_queue_parallelism l
 WHERE l.singleton=1 FOR UPDATE;
 IF NOT FOUND OR old.revision<>expected OR NOT EXISTS(SELECT 1 FROM @schema@.read_private_owner_parallelism())
 THEN RETURN; END IF;
 IF (old.questions,old.utterances,old.links)=(q,u,k)
 THEN RETURN QUERY SELECT old.questions,old.utterances,old.links,old.revision; RETURN; END IF;
 UPDATE @schema@.memory_queue_parallelism l SET questions=q,utterances=u,links=k,revision=next_revision WHERE l.singleton=1;
 RETURN QUERY SELECT q,u,k,next_revision;
END $$;
