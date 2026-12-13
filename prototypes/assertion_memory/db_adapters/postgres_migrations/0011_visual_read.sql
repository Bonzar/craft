-- This package keeps the exact reviewed private worker, not portable startup.
CREATE FUNCTION @schema@.verify_private_visual_workflow(expected text[])
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT EXISTS(
   SELECT 1 FROM @schema@.memory_base_pg_contract b
    JOIN @schema@.memory_database_clear_state g USING(singleton)
    JOIN @schema@.memory_processing_control c USING(singleton)
    JOIN @schema@.memory_queue_processing_policy p USING(singleton)
   WHERE b.singleton=1 AND b.stage='@stage@' AND b.schema_version=1
      AND b.adapter_version='base-pg-core-contract-v1' AND g.revision='00000000000000000000000000000000'
      AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
      AND p.revision~'^[0-9a-f]{32}$' AND p.revision<>g.revision
      AND p.document::jsonb='{"mode":"all","included_session_ids":[],"excluded_session_ids":[],"added_from":null,"added_through":null}'::jsonb
      AND (SELECT array_agg(digest ORDER BY version) FROM @schema@.memory_base_pg_migrations)=expected)
$$;
