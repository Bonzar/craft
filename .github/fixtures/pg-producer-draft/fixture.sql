
CREATE ROLE fixture_report_ingress NOLOGIN;
CREATE ROLE fixture_report_forbidden NOLOGIN;
CREATE SCHEMA fixture_report_test;
REVOKE ALL ON SCHEMA fixture_report_test FROM PUBLIC;
GRANT USAGE ON SCHEMA fixture_report_test TO fixture_report_ingress,fixture_report_forbidden;
SET search_path=fixture_report_test,pg_catalog;
CREATE TABLE memory_base_pg_contract(singleton int PRIMARY KEY,stage text NOT NULL);
CREATE TABLE memory_database_clear_state(singleton int PRIMARY KEY,revision text NOT NULL);
CREATE TABLE memory_database_clear_cutover(singleton int PRIMARY KEY);
CREATE TABLE memory_database_clear_replay_fence(singleton int PRIMARY KEY);
CREATE TABLE memory_ingest_streams(stream_id text PRIMARY KEY,producer_id text NOT NULL,
 session_id text NOT NULL,epoch text NOT NULL,acked_through integer NOT NULL DEFAULT 0);
CREATE TABLE memory_ingest_principal_grants(stage text NOT NULL,principal_selector text NOT NULL,
 stream_id text NOT NULL,epoch text NOT NULL,producer_id text NOT NULL,session_id text NOT NULL,
 active boolean NOT NULL,PRIMARY KEY(stage,principal_selector,stream_id));
INSERT INTO memory_base_pg_contract VALUES (1,'test');
INSERT INTO memory_database_clear_state VALUES (1,repeat('0',32));
INSERT INTO memory_ingest_streams VALUES ('one','p1','s1','e1',3),('two','p2','s2','e2',0);
INSERT INTO memory_ingest_principal_grants VALUES
 ('test',repeat('a',64),'one','e1','p1','s1',true),
 ('test',repeat('b',64),'two','e2','p2','s2',true);

-- DESIGN DRAFT ONLY, not in packaged ordered ledger. Do not apply.
-- One report on an EXISTING active grant. Does not provision/grant/register/rearm.
-- Stock capture owns acked_through; no replacement of earlier migrations.
CREATE TABLE fixture_report_test.memory_private_producer_report(
 stream_id text PRIMARY KEY REFERENCES fixture_report_test.memory_ingest_streams(stream_id),
 principal_selector text NOT NULL CHECK(principal_selector~'^[0-9a-f]{64}$'),
 epoch text NOT NULL,
 report_seq bigint NOT NULL CHECK(report_seq BETWEEN 1 AND 9007199254740991),
 reported_observed_seq bigint NOT NULL CHECK(reported_observed_seq BETWEEN 0 AND 9007199254740991),
 scan_state text NOT NULL CHECK(scan_state IN ('current','catching_up','gapped','unknown')),
 gap_count bigint NOT NULL CHECK(gap_count BETWEEN 0 AND 9007199254740991 AND ((scan_state='gapped')=(gap_count>0))),
 reported_at timestamptz NOT NULL
);
REVOKE ALL ON fixture_report_test.memory_private_producer_report FROM PUBLIC;

CREATE FUNCTION fixture_report_test.report_existing_private_producer(
 sel text, stream_key text, epoch_key text, serial bigint, observed bigint, scan text, gaps bigint
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE ack int; prior fixture_report_test.memory_private_producer_report%ROWTYPE;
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

 PERFORM 1 FROM fixture_report_test.memory_base_pg_contract b
  JOIN fixture_report_test.memory_database_clear_state st USING(singleton)
  WHERE b.singleton=1 AND b.stage='test' AND st.revision='00000000000000000000000000000000'
    AND NOT EXISTS(SELECT 1 FROM fixture_report_test.memory_database_clear_cutover)
    AND NOT EXISTS(SELECT 1 FROM fixture_report_test.memory_database_clear_replay_fence)
  FOR SHARE OF b,st;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT s.acked_through INTO ack FROM fixture_report_test.memory_ingest_streams s
  JOIN fixture_report_test.memory_ingest_principal_grants g ON (g.stream_id,g.epoch,g.producer_id,g.session_id)
    =(s.stream_id,s.epoch,s.producer_id,s.session_id)
  WHERE s.stream_id=stream_key AND s.epoch=epoch_key
    AND g.stage='test' AND g.principal_selector=sel AND g.active IS TRUE
  FOR UPDATE OF s FOR SHARE OF g;
 IF NOT FOUND THEN RETURN NULL; END IF;

 SELECT r.* INTO prior FROM fixture_report_test.memory_private_producer_report r WHERE r.stream_id=stream_key;
 IF FOUND AND (prior.principal_selector,prior.epoch) IS DISTINCT FROM (sel,epoch_key)
 THEN RETURN NULL; END IF;
 IF FOUND AND serial=prior.report_seq THEN
   IF (observed,scan,gaps) IS DISTINCT FROM (prior.reported_observed_seq,prior.scan_state,prior.gap_count)
   THEN RETURN NULL; END IF;
 ELSE
   IF serial<coalesce(prior.report_seq,0) OR observed<greatest(ack,coalesce(prior.reported_observed_seq,0))
   THEN RETURN NULL; END IF;
   INSERT INTO fixture_report_test.memory_private_producer_report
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
REVOKE ALL ON FUNCTION fixture_report_test.report_existing_private_producer(text,text,text,bigint,bigint,text,bigint) FROM PUBLIC;
-- No GRANT here. Pre-proof fixture may supply a dedicated disposable ingress role.


GRANT EXECUTE ON FUNCTION fixture_report_test.report_existing_private_producer(text,text,text,bigint,bigint,text,bigint) TO fixture_report_ingress;
DO $check$
BEGIN
 IF has_function_privilege('fixture_report_forbidden','fixture_report_test.report_existing_private_producer(text,text,text,bigint,bigint,text,bigint)','EXECUTE') THEN RAISE EXCEPTION 'unexpected foreign execute'; END IF;
 IF has_table_privilege('fixture_report_ingress','fixture_report_test.memory_private_producer_report','SELECT')
 OR has_table_privilege('fixture_report_ingress','fixture_report_test.memory_private_producer_report','INSERT') THEN RAISE EXCEPTION 'unexpected direct authority'; END IF;
END $check$;
BEGIN;
SET LOCAL ROLE fixture_report_ingress;
DO $check$
DECLARE first jsonb; again jsonb;
BEGIN
 IF fixture_report_test.report_existing_private_producer(repeat('b',64),'one','e1',1,3,'current',0) IS NOT NULL THEN RAISE EXCEPTION 'cross-selector report'; END IF;
 IF fixture_report_test.report_existing_private_producer(repeat('a',64),'one','stale',1,3,'current',0) IS NOT NULL THEN RAISE EXCEPTION 'old epoch report'; END IF;
 IF fixture_report_test.report_existing_private_producer(repeat('a',64),'one','e1',1,2,'current',0) IS NOT NULL THEN RAISE EXCEPTION 'ACK regression'; END IF;
 first:=fixture_report_test.report_existing_private_producer(repeat('a',64),'one','e1',1,3,'current',0);
 PERFORM pg_sleep(0.01);
 again:=fixture_report_test.report_existing_private_producer(repeat('a',64),'one','e1',1,3,'current',0);
 IF first IS NULL OR first IS DISTINCT FROM again THEN RAISE EXCEPTION 'replay writes or changes projection'; END IF;
 IF fixture_report_test.report_existing_private_producer(repeat('a',64),'one','e1',1,4,'current',0) IS NOT NULL THEN RAISE EXCEPTION 'conflict overwrote report'; END IF;
END $check$;
ROLLBACK;
DO $check$
BEGIN
 IF EXISTS(SELECT 1 FROM memory_private_producer_report) THEN RAISE EXCEPTION 'report leaked through rollback'; END IF;
END $check$;
SET ROLE fixture_report_ingress;
SELECT fixture_report_test.report_existing_private_producer(repeat('a',64),'one','e1',1,3,'current',0);
RESET ROLE;
INSERT INTO memory_ingest_principal_grants VALUES ('test',repeat('b',64),'one','e1','p1','s1',true);
SET ROLE fixture_report_ingress;
DO $check$
BEGIN
 IF fixture_report_test.report_existing_private_producer(repeat('b',64),'one','e1',1,3,'current',0) IS NOT NULL THEN RAISE EXCEPTION 'duplicate scoped grant leaked stored receipt'; END IF;
END $check$;
RESET ROLE;
UPDATE memory_database_clear_state SET revision=repeat('1',32);
SET ROLE fixture_report_ingress;
DO $check$
BEGIN
 IF fixture_report_test.report_existing_private_producer(repeat('a',64),'one','e1',2,4,'current',0) IS NOT NULL THEN RAISE EXCEPTION 'wrong generation accepted'; END IF;
END $check$;
RESET ROLE;
SELECT 'native-report-draft-metadata-verified';

