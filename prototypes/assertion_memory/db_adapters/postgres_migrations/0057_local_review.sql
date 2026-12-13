-- Separate affirmative machine authority for original body reads. No default grants.
CREATE TABLE @schema@.memory_private_export_body_scope(
 owner_selector text NOT NULL,
 scoped_query_selector text NOT NULL,
 PRIMARY KEY(owner_selector,scoped_query_selector),
 FOREIGN KEY(owner_selector,scoped_query_selector)
 REFERENCES @schema@.memory_private_export_scope(owner_selector,scoped_query_selector)
);
REVOKE ALL ON @schema@.memory_private_export_body_scope FROM PUBLIC;

CREATE FUNCTION @schema@.private_export_raw(sel text, cut_key bigint, event_key text,
 at_offset bigint, max_chars integer) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE roster_now jsonb; visible_cut pg_snapshot; result jsonb;
BEGIN
 IF sel IS NULL OR sel!~'^[a-f0-9]{64}$' OR event_key IS NULL
 OR btrim(event_key)='' OR char_length(event_key)>2048
 OR at_offset IS NULL OR at_offset NOT BETWEEN 0 AND 9007199254740991
 OR max_chars IS NULL OR max_chars NOT BETWEEN 0 AND 12000 THEN RETURN NULL; END IF;
 roster_now:=@schema@.private_export_roster(sel);
 IF roster_now IS NULL THEN RETURN NULL; END IF;
 IF cut_key IS NOT NULL THEN
   SELECT s.cut INTO visible_cut FROM @schema@.memory_private_export_snapshots s
    WHERE s.id=cut_key AND s.owner_selector=sel AND s.roster=roster_now;
   IF NOT FOUND THEN RETURN NULL; END IF;
 END IF;
 SELECT jsonb_build_object('id',e.id,'capture_session_id',e.session_id,'native_session_id',n.native_id,
   'source_session_id',coalesce(n.native_id,e.session_id),'total',char_length(e.prompt),
   'content',CASE WHEN max_chars=0 OR at_offset>=char_length(e.prompt) THEN ''
                  ELSE substring(e.prompt FROM (at_offset+1)::integer FOR max_chars) END)
 INTO result FROM @schema@.memory_raw_events e
 JOIN @schema@.memory_source_order o ON o.event_id=e.id
 CROSS JOIN LATERAL (SELECT CASE WHEN jsonb_typeof(e.metadata::jsonb->'native_session_id')='string'
  AND btrim(e.metadata::jsonb->>'native_session_id')<>'' THEN e.metadata::jsonb->>'native_session_id' END AS native_id) n
 WHERE e.id=event_key AND (cut_key IS NULL OR pg_visible_in_snapshot(o.writer_xid,visible_cut))
 AND EXISTS(SELECT 1 FROM jsonb_array_elements(roster_now) r
    JOIN @schema@.memory_private_export_body_scope x ON x.owner_selector=sel AND x.scoped_query_selector=r->>0
    WHERE (e.session_id,e.scope)=(r->>1,r->>2));
 RETURN result;
END $$;
REVOKE ALL ON FUNCTION @schema@.private_export_raw(text,bigint,text,bigint,integer) FROM PUBLIC;
