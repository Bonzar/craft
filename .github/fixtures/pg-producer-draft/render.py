"""Emit test-only SQL (no database/network/process calls). Native SQL slice only."""
from pathlib import Path

draft = Path(__file__).with_name('report.sql.draft').read_text()
schema = 'fixture_report_test'
selector = 'a'*64
other = 'b'*64
print("""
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
""")
print(draft.replace('@schema@',schema).replace('@stage@','test'))
print("""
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
""")
