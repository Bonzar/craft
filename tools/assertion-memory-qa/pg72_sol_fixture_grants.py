from hashlib import sha256
fingerprint = sha256(sha256(b'pg72-synthetic-live-provider-fixture').hexdigest().encode()).hexdigest()
selector = sha256(f'base-machine-grant-v1:test:{fingerprint}'.encode()).hexdigest()
print(f"""
BEGIN;
SET LOCAL ROLE pg72_setup_test;
INSERT INTO pg72_data_test.memory_ingest_streams(stream_id,producer_id,session_id,epoch)
 VALUES('pg72-sol-stream','pg72-sol-producer','pg72-sol-legacy','pg72-sol-epoch');
INSERT INTO pg72_data_test.memory_ingest_principal_grants VALUES
 ('test','{selector}','pg72-sol-producer','pg72-sol-legacy','pg72-sol-stream','pg72-sol-epoch',true);
INSERT INTO pg72_data_test.memory_review_single_lane VALUES('{selector}','pg72-sol-legacy','pg72-sol-owner');
INSERT INTO pg72_data_test.memory_private_attribution_grants VALUES
 ('test','{selector}','pg72-sol-stream','pg72-sol-epoch','user','source fixture','capture://pg72-sol/user',true),
 ('test','{selector}','pg72-sol-stream','pg72-sol-epoch','assistant','assistant:fixture','capture://pg72-sol/assistant',true);
COMMIT;
""")
