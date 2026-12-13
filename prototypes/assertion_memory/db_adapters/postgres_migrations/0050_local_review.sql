-- Disposable reset-free successor, no automatic enrollment of a new principal.
CREATE TABLE @schema@.memory_private_producer_retired_reports
 (LIKE @schema@.memory_private_producer_report INCLUDING CONSTRAINTS,
  PRIMARY KEY(stream_id,epoch));
REVOKE ALL ON @schema@.memory_private_producer_retired_reports FROM PUBLIC;
ALTER TABLE @schema@.memory_private_producer_report
 DROP CONSTRAINT memory_private_producer_report_report_seq_check,
 ADD CONSTRAINT pg50_report_sequence CHECK(report_seq BETWEEN 0 AND 9007199254740991);
ALTER TABLE @schema@.memory_private_producer_retired_reports
 ALTER COLUMN report_seq SET NOT NULL;
-- Zero is retained state without a report for the new epoch.
-- The PG49 entrypoint still only admits strictly positive report serials.
CREATE FUNCTION @schema@.register_existing_private_producer(
 sel text, producer text, session_key text, replace_epoch text
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE prior @schema@.memory_ingest_streams%ROWTYPE;
        report @schema@.memory_private_producer_report%ROWTYPE;
        owned text[]; streams text[]; new_epoch text;
BEGIN
 IF sel IS NULL OR sel !~ '^[0-9a-f]{64}$'
    OR producer IS NULL OR session_key IS NULL OR btrim(producer)='' OR btrim(session_key)=''
    OR length(producer)>2048 OR length(session_key)>2048
    OR (replace_epoch IS NOT NULL AND (btrim(replace_epoch)='' OR length(replace_epoch)>2048))
 THEN RETURN NULL; END IF;
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
  JOIN @schema@.memory_database_clear_state st USING(singleton)
  WHERE b.singleton=1 AND b.stage='@stage@' AND st.revision='00000000000000000000000000000000'
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
  FOR SHARE OF b,st;
 IF NOT FOUND THEN RETURN NULL; END IF;

 SELECT array_agg(candidate.stream_id) INTO streams FROM (SELECT s.stream_id FROM @schema@.memory_ingest_streams s
   WHERE s.producer_id=producer AND s.session_id=session_key
    AND EXISTS (SELECT 1 FROM @schema@.memory_ingest_principal_grants g
      WHERE (g.stream_id,g.producer_id,g.session_id)=(s.stream_id,s.producer_id,s.session_id)
      AND g.stage='@stage@' AND g.principal_selector=sel AND g.active IS TRUE)
   ORDER BY s.stream_id LIMIT 2 FOR UPDATE) candidate;
 IF cardinality(streams) IS DISTINCT FROM 1 THEN RETURN NULL; END IF;
 SELECT s.* INTO STRICT prior FROM @schema@.memory_ingest_streams s WHERE s.stream_id=streams[1];
 -- Include stale-epoch active grants to deny ambiguity, not choose a first caller.
 SELECT array_agg(grant_row.principal_selector) INTO owned FROM (
   SELECT g.principal_selector FROM @schema@.memory_ingest_principal_grants g
    WHERE g.stage='@stage@' AND g.stream_id=prior.stream_id AND g.active IS TRUE
    ORDER BY g.principal_selector FOR UPDATE
 ) grant_row;
 IF owned IS DISTINCT FROM ARRAY[sel] OR NOT EXISTS (
   SELECT 1 FROM @schema@.memory_ingest_principal_grants g WHERE g.stage='@stage@'
    AND (g.principal_selector,g.stream_id,g.producer_id,g.session_id,g.epoch)=
        (sel,prior.stream_id,producer,session_key,prior.epoch) AND g.active IS TRUE)
 THEN RETURN NULL; END IF;
 SELECT r.* INTO report FROM @schema@.memory_private_producer_report r WHERE r.stream_id=prior.stream_id;
 IF FOUND AND (report.principal_selector,report.epoch) IS DISTINCT FROM (sel,prior.epoch)
 THEN RETURN NULL; END IF;
 IF replace_epoch IS NOT NULL THEN
    IF replace_epoch <> prior.epoch THEN RETURN NULL; END IF;
    -- Admission locks this same stream before inserting a batch, and any
    -- non-completed batch can still need its original epoch for publication.
    IF EXISTS(SELECT 1 FROM @schema@.memory_capture_batches b
        WHERE b.stream_id=prior.stream_id AND b.state IS DISTINCT FROM 'completed')
    THEN RETURN NULL; END IF;
    new_epoch:=gen_random_uuid()::text;
    IF report.stream_id IS NOT NULL THEN
       IF report.report_seq>0 THEN
          INSERT INTO @schema@.memory_private_producer_retired_reports SELECT (report).*;
       END IF;
       -- Carry forward the observed frontier and gaps, never its replay identity.
       UPDATE @schema@.memory_private_producer_report SET epoch=new_epoch,report_seq=0,
          scan_state=CASE WHEN report.scan_state='current' THEN 'unknown' ELSE report.scan_state END
        WHERE stream_id=prior.stream_id;
    END IF;
    -- Scope grants keep identical attribution, never reacquire a revoked grant.
    WITH moved AS (
        UPDATE @schema@.memory_private_attribution_grants SET active=false
        WHERE stage='@stage@' AND principal_selector=sel AND stream_id=prior.stream_id
            AND epoch=prior.epoch AND active IS TRUE
        RETURNING stage,principal_selector,stream_id,role,actor_id,source
    )
    INSERT INTO @schema@.memory_private_attribution_grants
      SELECT stage,principal_selector,stream_id,new_epoch,role,actor_id,source,true FROM moved;
    UPDATE @schema@.memory_ingest_streams SET epoch=new_epoch WHERE stream_id=prior.stream_id;
    UPDATE @schema@.memory_ingest_principal_grants SET epoch=new_epoch WHERE stage='@stage@'
      AND principal_selector=sel AND stream_id=prior.stream_id AND active IS TRUE;
 END IF;
 RETURN jsonb_build_object('stream_id',prior.stream_id,'producer_id',producer,
    'session_id',session_key,'epoch',coalesce(CASE WHEN replace_epoch IS NOT NULL THEN new_epoch END,prior.epoch),
    'acked_through',prior.acked_through,'observed_seq',greatest(prior.acked_through,report.reported_observed_seq),
    'report_seq',CASE WHEN replace_epoch IS NULL THEN coalesce(report.report_seq,0) ELSE 0 END);
END $$;
REVOKE ALL ON FUNCTION @schema@.register_existing_private_producer(text,text,text,text) FROM PUBLIC;
