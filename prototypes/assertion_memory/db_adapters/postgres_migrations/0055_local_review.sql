-- Review only: stock capture-session messages under a pre-existing query grant.
-- A per-session append watermark is not a whole-database catalog snapshot.
CREATE FUNCTION @schema@.read_exact_private_session_messages(
 sel text, requested_session text, turn_key text, message_key text,
 skip_count bigint, row_limit integer, snapshot_ordinal bigint
) RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE grant_scope text; frontier bigint; total bigint; rows jsonb;
BEGIN
 IF sel IS NULL OR sel!~'^[a-f0-9]{64}$' OR requested_session IS NULL
  OR length(requested_session)>2048 OR btrim(requested_session)=''
  OR (turn_key IS NOT NULL AND (length(turn_key)>2048 OR btrim(turn_key)=''))
  OR (message_key IS NOT NULL AND (length(message_key)>2048 OR btrim(message_key)=''))
  OR skip_count IS NULL OR skip_count NOT BETWEEN 0 AND 9007199254740991
  OR row_limit IS NULL OR row_limit NOT BETWEEN 1 AND 200
  OR (snapshot_ordinal IS NOT NULL AND snapshot_ordinal NOT BETWEEN 0 AND 9007199254740991)
 THEN RETURN NULL; END IF;
 SELECT q.scope INTO grant_scope FROM @schema@.memory_scoped_query_grants q
  JOIN @schema@.memory_base_pg_contract b ON b.singleton=1 AND q.stage=b.stage
  JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE q.selector=sel AND q.active IS TRUE AND q.stage='@stage@'
  AND q.session_id=requested_session AND g.revision='00000000000000000000000000000000'
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence);
 IF NOT FOUND THEN RETURN NULL; END IF;
 IF snapshot_ordinal IS NOT NULL AND snapshot_ordinal>0 AND NOT EXISTS(
  SELECT 1 FROM @schema@.memory_source_order n
   JOIN @schema@.memory_raw_events e ON e.id=n.event_id
   WHERE n.intake_ordinal=snapshot_ordinal AND e.session_id=requested_session AND e.scope=grant_scope)
 THEN RETURN NULL; END IF;
 SELECT coalesce(snapshot_ordinal,max(n.intake_ordinal),0) INTO frontier
    FROM @schema@.memory_raw_events e JOIN @schema@.memory_source_order n ON n.event_id=e.id
    WHERE e.session_id=requested_session AND e.scope=grant_scope;
 IF frontier>9007199254740991 THEN RETURN NULL; END IF;
 WITH scoped AS MATERIALIZED (
  SELECT e.id AS event_id,e.session_id,e.turn_id,e.actor,e.recorded_at,
         (e.metadata::jsonb) AS metadata,char_length(e.prompt) AS text_characters,n.intake_ordinal,p.position
   FROM @schema@.memory_raw_events e JOIN @schema@.memory_source_order n ON n.event_id=e.id
   LEFT JOIN @schema@.memory_private_producer_positions p ON p.event_id=e.id
   WHERE e.session_id=requested_session AND e.scope=grant_scope AND n.intake_ordinal<=frontier
     AND (turn_key IS NULL OR e.turn_id=turn_key)
     AND (message_key IS NULL OR e.metadata::jsonb->>'message_id'=message_key)
 ), page AS (
   SELECT *,CASE WHEN jsonb_typeof(metadata->'native_session_id')='string'
         AND btrim(metadata->>'native_session_id')<>'' THEN metadata->>'native_session_id' END AS explicit_native
     FROM scoped ORDER BY coalesce(position,intake_ordinal),intake_ordinal LIMIT row_limit OFFSET skip_count
 )
 SELECT (SELECT count(*) FROM scoped), coalesce(jsonb_agg(jsonb_build_object(
     'event_id',page.event_id,'session_id',coalesce(page.explicit_native,page.session_id),
     'source_session_id',coalesce(page.explicit_native,page.session_id),'capture_session_id',page.session_id,
     'native_session_id',page.explicit_native,'turn_id',page.turn_id,'native_turn_id',page.metadata->>'native_turn_id',
     'message_id',page.metadata->>'message_id','role',page.metadata->>'role','actor',page.actor,
     'recorded_at',page.recorded_at,'text_characters',page.text_characters,'position',page.position,
     'session_id_basis',CASE WHEN page.explicit_native IS NULL THEN 'stored_session_id_fallback' ELSE 'metadata.native_session_id' END,
     'turn_id_basis','stored_capture_turn_id') ORDER BY coalesce(page.position,page.intake_ordinal),page.intake_ordinal),'[]'::jsonb)
 INTO total,rows FROM page;
 RETURN jsonb_build_object('total',total,'offset',skip_count,'snapshot_id',frontier,'items',rows);
END $$;
REVOKE ALL ON FUNCTION @schema@.read_exact_private_session_messages(text,text,text,text,bigint,integer,bigint) FROM PUBLIC;
