-- Disposable PG74 only. Install after pg74_inner_update_receipt.sql.
BEGIN;
DO $$
BEGIN
 IF current_database()<>'assertion_pg73_sol_fixture' OR inet_server_addr() IS NOT NULL
    OR (SELECT max(version) FROM pg72_data_test.memory_base_pg_migrations)<>74
    OR NOT EXISTS(SELECT FROM pg72_data_test.memory_base_pg_contract WHERE singleton=1 AND stage='test')
 THEN RAISE EXCEPTION 'expected the disposable local TEST PG74 fixture'; END IF;
END $$;
CREATE ROLE pg74_scoped_worker_fixture_test LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
SET LOCAL ROLE pg72_setup_test;
CREATE TABLE pg72_data_test.qa_scoped_update_admissions(
 batch_id text PRIMARY KEY, login name NOT NULL, profile_digest text NOT NULL,
 session_id text NOT NULL, scope text NOT NULL, head_id text NOT NULL,
 receipt_sha256 text NOT NULL, expires_at timestamptz NOT NULL
);
REVOKE ALL ON TABLE pg72_data_test.qa_scoped_update_admissions FROM PUBLIC;

CREATE FUNCTION pg72_data_test.qa_publish_scoped_update(
 profile text, batch_key text, wanted_session text, wanted_scope text, receipt_sha text,
 owner_token text, prior_wire text, card_wire text, proofs jsonb
)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE gate record; src record; old_card jsonb; new_card jsonb; quote jsonb;
 expected_hash text; material_hash text; result text; prior_entry jsonb;
BEGIN
 IF current_database()<>'assertion_pg73_sol_fixture' OR inet_server_addr() IS NOT NULL
    OR NOT EXISTS(SELECT FROM pg72_data_test.memory_base_pg_contract WHERE singleton=1 AND stage='test')
 THEN RETURN 'deny_profile'; END IF;
 SELECT * INTO gate FROM pg72_data_test.qa_scoped_update_admissions a
 WHERE a.batch_id=batch_key AND a.login=session_user AND a.profile_digest=profile
   AND (a.session_id,a.scope)=(wanted_session,wanted_scope) AND a.expires_at>clock_timestamp()
 FOR UPDATE;
 IF NOT FOUND THEN RETURN 'deny_profile'; END IF;
 IF gate.receipt_sha256 IS DISTINCT FROM receipt_sha THEN RETURN 'deny_receipt'; END IF;
 SELECT * INTO src FROM pg72_data_test.qa_update_source_receipt(batch_key,wanted_session,wanted_scope);
 IF NOT FOUND OR src.receipt_sha256 IS DISTINCT FROM receipt_sha THEN RETURN 'deny_receipt'; END IF;
 IF prior_wire IS NULL OR card_wire IS NULL OR proofs IS NULL
    OR greatest(octet_length(prior_wire),octet_length(card_wire),octet_length(proofs::text))>300000
 THEN RETURN 'deny_material'; END IF;
 old_card:=prior_wire::jsonb;
 new_card:=card_wire::jsonb;
 quote:=new_card->'bases'->0;
 IF old_card->>'id' IS DISTINCT FROM gate.head_id OR new_card->>'id' IS DISTINCT FROM gate.head_id
    OR quote->>'event_id' IS DISTINCT FROM src.event_id
 THEN RETURN 'deny_target'; END IF;
 expected_hash:=encode(sha256(convert_to(prior_wire,'UTF8')),'hex');
 material_hash:=encode(sha256(convert_to(jsonb_build_array(card_wire,proofs)::text,'UTF8')),'hex');
 SELECT r.binding INTO prior_entry FROM pg72_data_test.qa_inner_update_receipts r WHERE r.event_id=src.event_id;
 IF FOUND THEN
   IF prior_entry->>'reviewed_material_sha256'=material_hash
      AND prior_entry->>'head_sha256'=expected_hash AND prior_entry->>'lease'=owner_token
      AND EXISTS(SELECT FROM pg72_data_test.memory_current_capture_updates u
             JOIN pg72_data_test.memory_capture_jobs j USING(event_id)
             WHERE u.event_id=src.event_id AND u.batch_id=batch_key AND u.thought_id=gate.head_id
               AND u.prior_version=(old_card->>'version')::int
               AND u.version=(new_card->>'version')::int AND j.status='completed')
   THEN RETURN 'already_committed'; END IF;
   RETURN 'deny_completion_conflict';
 END IF;
 result:=pg72_data_test.qa_record_inner_update(batch_key,wanted_session,wanted_scope,receipt_sha,
    gate.head_id,(old_card->>'version')::int,expected_hash,owner_token,
    (quote->'span'->>'start')::int,(quote->'span'->>'end')::int,quote->>'meaning',material_hash);
 IF result<>'recorded' THEN RETURN result; END IF;
 IF gate.expires_at<=clock_timestamp()
    OR NOT pg72_data_test.publish_current_update(batch_key,owner_token,prior_wire,card_wire,proofs) THEN
   -- This block is a savepoint: never retain a tentative attempt without publication.
   RAISE SQLSTATE 'PZ075';
 END IF;
 RETURN 'committed';
EXCEPTION
 WHEN SQLSTATE 'PZ075' THEN RETURN 'deny_publication';
 WHEN invalid_text_representation OR numeric_value_out_of_range THEN RETURN 'deny_material';
END $$;
REVOKE ALL ON FUNCTION pg72_data_test.qa_publish_scoped_update(text,text,text,text,text,text,text,text,jsonb) FROM PUBLIC;
GRANT USAGE ON SCHEMA pg72_data_test TO pg74_scoped_worker_fixture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.qa_publish_scoped_update(text,text,text,text,text,text,text,text,jsonb) TO pg74_scoped_worker_fixture_test;
COMMIT;
