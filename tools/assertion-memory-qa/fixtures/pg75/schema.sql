BEGIN;
GRANT CREATE ON DATABASE assertion_pg75_sol_fixture TO pg72_setup_test;
SET LOCAL ROLE pg72_setup_test;
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
SET LOCAL search_path=pg_catalog,pg_temp;
CREATE SCHEMA pg72_data_test;
REVOKE ALL ON SCHEMA pg72_data_test FROM PUBLIC;
CREATE TABLE pg72_data_test.memory_base_pg_contract(
 singleton integer PRIMARY KEY CHECK(singleton=1),schema_version integer NOT NULL,
 adapter_version text NOT NULL,stage text NOT NULL CHECK(stage IN ('test','prod')),
 grant_interface text NOT NULL,retirement_interface text NOT NULL);
CREATE TABLE pg72_data_test.memory_database_clear_state(
 singleton integer PRIMARY KEY CHECK(singleton=1),revision text NOT NULL CHECK(revision~'^[0-9a-f]{32}$'),
 salt bytea NOT NULL CHECK(octet_length(salt)=32));
CREATE TABLE pg72_data_test.memory_database_clear_cutover(
 singleton integer PRIMARY KEY REFERENCES pg72_data_test.memory_database_clear_state(singleton),generation text NOT NULL);
CREATE TABLE pg72_data_test.memory_database_clear_replay_fence(digest bytea PRIMARY KEY);
CREATE TABLE pg72_data_test.memory_database_clear_stream_transitions(
 successor_digest bytea PRIMARY KEY,ready integer NOT NULL CHECK(ready IN (0,1)));
CREATE TABLE pg72_data_test.memory_ingest_principal_grants(
 stage text NOT NULL CHECK(stage IN ('test','prod')),principal_selector text NOT NULL,
 producer_id text NOT NULL,session_id text NOT NULL,stream_id text NOT NULL,epoch text NOT NULL,
 active boolean NOT NULL,PRIMARY KEY(stage,principal_selector,stream_id));
INSERT INTO pg72_data_test.memory_base_pg_contract VALUES
 (1,1,'base-pg-core-contract-v1','test','verified-machine-stream-grants-v1','exact-source-and-graph-tombstones-v1');
INSERT INTO pg72_data_test.memory_database_clear_state VALUES(1,repeat('0',32),sha256('isolated synthetic fixture'::bytea));
