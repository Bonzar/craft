-- DESIGN DRAFT ONLY, not in packaged ordered ledger. Do not apply.
-- One report on an EXISTING active grant. Does not provision/grant/register/rearm.
-- Stock capture owns acked_through; no replacement of earlier migrations.
CREATE TABLE @schema@.memory_private_producer_report(
 stream_id text PRIMARY KEY REFERENCES @schema@.memory_ingest_streams(stream_id),
 principal_selector text NOT NULL CHECK(principal_selector~'^[0-9a-f]{64}$'),
 epoch text NOT NULL,
 report_seq bigint NOT NULL CHECK(report_seq BETWEEN 1 AND 9007199254740991),
 reported_observed_seq bigint NOT NULL CHECK(reported_observed_seq BETWEEN 0 AND 9007199254740991),
 scan_state text NOT NULL CHECK(scan_state IN ('current','catching_up','gapped','unknown')),
 gap_count bigint NOT NULL CHECK(gap_count BETWEEN 0 AND 9007199254740991 AND ((scan_state='gapped')=(gap_count>0))),
 reported_at timestamptz NOT NULL
);
REVOKE ALL ON @schema@.memory_private_producer_report FROM PUBLIC;

CREATE FUNCTION @schema@.report_existing_private_producer(
 sel text, stream_key text, epoch_key text, serial bigint, observed bigint, scan text, gaps bigint
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE ack bigint; prior @schema@.memory_private_producer_report%ROWTYPE;
BEGIN
 IF sel IS NULL OR sel !~ '^[0-9a-f]{64}$'
    OR stream_key IS NULL OR length(stream_key)>2048 OR btrim(stream_key)=''
    OR epoch_key IS NULL OR length(epoch_key)>2048 OR btrim(epoch_key)=''
    OR serial IS NULL OR serial NOT BETWEEN 1 AND 9007199254740991
    OR observed IS NULL OR observed NOT BETWEEN 0 AND 9007199254740991
    OR gaps IS NULL OR gaps NOT BETWEEN 0 AND 9007199254740991
    OR scan IS NULL OR scan NOT IN ('current','catching_up','gapped','unknown')
    OR ((scan='gapped')<>(gaps>0))
 THEN RETURN NULL; END IF;

 PERFORM 1 FROM @schema@.memory_base_pg_contract b
  JOIN @schema@.memory_database_clear_state st USING(singleton)
  WHERE b.singleton=1 AND b.stage='@stage@' AND st.revision='00000000000000000000000000000000'
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
  FOR SHARE OF b,st;
 IF NOT FOUND THEN RETURN NULL; END IF;
 -- Lock the stock receipt ACK row before its grant, matching capture.
 SELECT s.acked_through INTO ack FROM @schema@.memory_ingest_streams s
  WHERE s.stream_id=stream_key AND s.epoch=epoch_key FOR UPDATE;
 IF NOT FOUND THEN RETURN NULL; END IF;
 PERFORM 1 FROM @schema@.memory_ingest_principal_grants g
  JOIN @schema@.memory_ingest_streams s ON (g.stream_id,g.epoch,g.producer_id,g.session_id)
    =(s.stream_id,s.epoch,s.producer_id,s.session_id)
  WHERE s.stream_id=stream_key AND s.epoch=epoch_key
    AND g.stage='@stage@' AND g.principal_selector=sel AND g.active IS TRUE
  FOR SHARE OF g;
 IF NOT FOUND THEN RETURN NULL; END IF;
 -- PG47 allows duplicate active owners for one stream/epoch. No implicit
 -- first-reporter wins: this unqualified operation refuses ambiguous grants.
 IF EXISTS(SELECT 1 FROM @schema@.memory_ingest_principal_grants g
     JOIN @schema@.memory_ingest_streams s ON (g.stream_id,g.epoch,g.producer_id,g.session_id)
       =(s.stream_id,s.epoch,s.producer_id,s.session_id)
    WHERE s.stream_id=stream_key AND s.epoch=epoch_key AND g.stage='@stage@'
      AND g.principal_selector<>sel AND g.active IS TRUE)
 THEN RETURN NULL; END IF;

 SELECT r.* INTO prior FROM @schema@.memory_private_producer_report r WHERE r.stream_id=stream_key;
 IF FOUND AND (prior.principal_selector,prior.epoch) IS DISTINCT FROM (sel,epoch_key)
 THEN RETURN NULL; END IF;
 IF FOUND AND serial=prior.report_seq THEN
   IF (observed,scan,gaps) IS DISTINCT FROM (prior.reported_observed_seq,prior.scan_state,prior.gap_count)
   THEN RETURN NULL; END IF;
 ELSE
   IF serial<coalesce(prior.report_seq,0) OR observed<greatest(ack,coalesce(prior.reported_observed_seq,0))
   THEN RETURN NULL; END IF;
   INSERT INTO @schema@.memory_private_producer_report
     VALUES(stream_key,sel,epoch_key,serial,observed,scan,gaps,clock_timestamp())
     ON CONFLICT(stream_id) DO UPDATE SET report_seq=excluded.report_seq,
       reported_observed_seq=excluded.reported_observed_seq,scan_state=excluded.scan_state,
       gap_count=excluded.gap_count,reported_at=excluded.reported_at
     RETURNING * INTO prior;
 END IF;
 RETURN jsonb_build_object('stream_id',stream_key,'epoch',epoch_key,'report_seq',prior.report_seq,
    'observed_seq',greatest(ack,prior.reported_observed_seq),'acked_through',ack,
    'scan_state',prior.scan_state,'gap_count',prior.gap_count,'reported_at',prior.reported_at);
END $$;
REVOKE ALL ON FUNCTION @schema@.report_existing_private_producer(text,text,text,bigint,bigint,text,bigint) FROM PUBLIC;
-- No GRANT here. Pre-proof fixture may supply a dedicated disposable ingress role.
