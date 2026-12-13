-- Disposable review only. The initial migration transaction owns all
-- preexisting ordinals; only snapshots created after admission are supported.
ALTER TABLE @schema@.memory_source_order ADD COLUMN writer_xid xid8 NOT NULL DEFAULT pg_current_xact_id();
CREATE TABLE @schema@.memory_private_export_scope(
 owner_selector text NOT NULL CHECK(owner_selector~'^[a-f0-9]{64}$'),
 scoped_query_selector text NOT NULL REFERENCES @schema@.memory_scoped_query_grants(selector),
 active boolean NOT NULL,
 PRIMARY KEY(owner_selector,scoped_query_selector)
);
CREATE TABLE @schema@.memory_private_export_snapshots(
 id bigint PRIMARY KEY GENERATED ALWAYS AS IDENTITY CHECK(id BETWEEN 1 AND 9007199254740991),
 owner_selector text NOT NULL CHECK(owner_selector~'^[a-f0-9]{64}$'),
 roster jsonb NOT NULL,
 cut pg_snapshot NOT NULL
);
REVOKE ALL ON @schema@.memory_private_export_scope,@schema@.memory_private_export_snapshots FROM PUBLIC;

CREATE FUNCTION @schema@.private_export_roster(sel text) RETURNS jsonb
LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT jsonb_agg(jsonb_build_array(q.selector,q.session_id,q.scope) ORDER BY q.selector)
 FROM @schema@.memory_private_export_scope x
 JOIN @schema@.memory_scoped_query_grants q ON q.selector=x.scoped_query_selector
 JOIN @schema@.memory_base_pg_contract b ON b.singleton=1 AND b.stage=q.stage
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE x.owner_selector=sel AND x.active AND q.active AND q.stage='@stage@'
   AND g.revision='00000000000000000000000000000000'
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
   AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
$$;
REVOKE ALL ON FUNCTION @schema@.private_export_roster(text) FROM PUBLIC;

CREATE FUNCTION @schema@.open_private_export_snapshot(sel text) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE owner_scopes jsonb; snapshot_key bigint;
BEGIN
 IF sel IS NULL OR sel!~'^[a-f0-9]{64}$' THEN RETURN NULL; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b JOIN @schema@.memory_database_clear_state g USING(singleton)
 WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
 FOR SHARE OF b,g;
 IF NOT FOUND THEN RETURN NULL; END IF;
 owner_scopes:=@schema@.private_export_roster(sel);
 IF owner_scopes IS NULL THEN RETURN NULL; END IF;
 INSERT INTO @schema@.memory_private_export_snapshots(owner_selector,roster,cut)
    VALUES(sel,owner_scopes,pg_current_snapshot()) RETURNING id INTO snapshot_key;
 RETURN snapshot_key;
END $$;
REVOKE ALL ON FUNCTION @schema@.open_private_export_snapshot(text) FROM PUBLIC;

CREATE FUNCTION @schema@.read_private_export_snapshot(sel text, snapshot_key bigint, mode text,
 requested_session text, turn_key text, message_key text, skip_count bigint, row_limit integer) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE roster_now jsonb; visible_cut pg_snapshot; total bigint; data jsonb;
BEGIN
 IF sel IS NULL OR sel!~'^[a-f0-9]{64}$'
  OR snapshot_key IS NULL OR snapshot_key NOT BETWEEN 1 AND 9007199254740991
  OR skip_count IS NULL OR skip_count NOT BETWEEN 0 AND 9007199254740991
  OR row_limit IS NULL OR row_limit NOT BETWEEN 1 AND 200
  OR mode IS NULL OR mode NOT IN ('sessions','messages')
  OR (mode='sessions' AND (requested_session IS NOT NULL OR turn_key IS NOT NULL OR message_key IS NOT NULL))
  OR (mode='messages' AND (requested_session IS NULL OR btrim(requested_session)='' OR length(requested_session)>2048))
  OR (turn_key IS NOT NULL AND (btrim(turn_key)='' OR length(turn_key)>2048))
  OR (message_key IS NOT NULL AND (btrim(message_key)='' OR length(message_key)>2048))
 THEN RETURN NULL; END IF;
 roster_now:=@schema@.private_export_roster(sel);
 IF roster_now IS NULL THEN RETURN NULL; END IF;
 SELECT q.cut INTO visible_cut FROM @schema@.memory_private_export_snapshots q
  WHERE q.id=snapshot_key AND q.owner_selector=sel AND q.roster=roster_now;
 IF NOT FOUND THEN RETURN NULL; END IF;
 WITH scoped AS MATERIALIZED (
   SELECT e.id,e.session_id,e.turn_id,e.actor,e.recorded_at,e.metadata::jsonb AS md,
      char_length(e.prompt) AS n,o.intake_ordinal,p.position,
      CASE WHEN jsonb_typeof(e.metadata::jsonb->'native_session_id')='string'
        AND btrim(e.metadata::jsonb->>'native_session_id')<>'' THEN e.metadata::jsonb->>'native_session_id' END AS explicit_native
   FROM @schema@.memory_raw_events e
   JOIN @schema@.memory_source_order o ON o.event_id=e.id
   LEFT JOIN @schema@.memory_private_producer_positions p ON p.event_id=e.id
   WHERE pg_visible_in_snapshot(o.writer_xid,visible_cut) AND EXISTS(
     SELECT 1 FROM jsonb_array_elements(roster_now) r
      WHERE (r->>1,r->>2)=(e.session_id,e.scope))
 ), matched AS MATERIALIZED (
   SELECT *,coalesce(explicit_native,session_id) AS source_session
     FROM scoped WHERE mode='sessions' OR (
       (coalesce(explicit_native,session_id)=requested_session OR session_id=requested_session)
       AND (turn_key IS NULL OR turn_id=turn_key) AND (message_key IS NULL OR md->>'message_id'=message_key))
 ), aggregate_sessions AS (
   SELECT source_session,count(*) AS total_count,count(explicit_native) AS native_count,
     min(recorded_at) AS first_recorded,max(recorded_at) AS last_recorded,
     count(DISTINCT session_id) AS distinct_captures,min(session_id) AS capture
   FROM matched WHERE mode='sessions' GROUP BY source_session
 ), session_page AS (
   SELECT * FROM aggregate_sessions ORDER BY source_session COLLATE "C" LIMIT row_limit OFFSET skip_count
 ), message_page AS (
   SELECT * FROM matched WHERE mode='messages'
     ORDER BY coalesce(position,intake_ordinal),intake_ordinal LIMIT row_limit OFFSET skip_count
 ), page AS (
   SELECT row_number() OVER (ORDER BY source_session COLLATE "C") AS row_order,
    jsonb_build_object('session_id',source_session,'source_session_id',source_session,'message_count',total_count,
      'first_recorded_at',first_recorded,'last_recorded_at',last_recorded,'capture_session_count',distinct_captures,
      'capture_session_id',CASE WHEN distinct_captures=1 THEN capture END,'native_message_count',native_count,
      'native_session_id',CASE WHEN native_count>0 THEN source_session END,'fallback_message_count',total_count-native_count,
      'session_id_basis',CASE WHEN native_count=total_count THEN 'metadata.native_session_id'
          WHEN native_count=0 THEN 'stored_session_id_fallback' ELSE 'mixed_native_and_stored_fallback' END,
      'title',NULL,'title_source',NULL) AS item
    FROM session_page
   UNION ALL
   SELECT row_number() OVER (ORDER BY coalesce(position,intake_ordinal),intake_ordinal),
    jsonb_build_object('event_id',id,'session_id',source_session,'source_session_id',source_session,
      'capture_session_id',session_id,'native_session_id',explicit_native,'turn_id',turn_id,
      'native_turn_id',md->>'native_turn_id','message_id',md->>'message_id','role',md->>'role',
      'actor',actor,'recorded_at',recorded_at,'text_characters',n,'position',position,
      'session_id_basis',CASE WHEN explicit_native IS NULL THEN 'stored_session_id_fallback'
          ELSE 'metadata.native_session_id' END,'turn_id_basis','stored_capture_turn_id')
    FROM message_page
 )
 SELECT CASE WHEN mode='sessions' THEN (SELECT count(*) FROM aggregate_sessions) ELSE (SELECT count(*) FROM matched) END,
        coalesce(jsonb_agg(item ORDER BY row_order),'[]'::jsonb) INTO total,data FROM page;
 RETURN jsonb_build_object('total',total,'items',data,'snapshot_id',snapshot_key,'offset',skip_count);
END $$;
REVOKE ALL ON FUNCTION @schema@.read_private_export_snapshot(text,bigint,text,text,text,text,bigint,integer) FROM PUBLIC;
