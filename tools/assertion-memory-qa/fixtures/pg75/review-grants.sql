BEGIN; SET LOCAL ROLE pg72_setup_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.verify_private_visual_workflow(text[]) TO pg72_capture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.next_private_capture() TO pg72_capture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.claim_private_capture(text,int) TO pg72_capture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.publish_private_capture_thought(text,text,text,text,text) TO pg72_capture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.private_capture_candidates(int) TO pg72_capture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.private_capture_window_candidates(int) TO pg72_capture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.claim_private_capture_group(text,int) TO pg72_capture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.renew_private_capture_group(text,text,text[],int) TO pg72_capture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.publish_private_capture_group(text,text,jsonb,int) TO pg72_capture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.next_current_attributed_session(text,text) TO pg72_capture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.scoped_attributed_terminal_receipt(text,text,text) TO pg72_capture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.read_current_source_scheduler() TO pg72_capture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.claim_current_group(text,int) TO pg72_capture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.commit_current_prospective_group(text,text,jsonb,text,jsonb) TO pg72_capture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.claim_current_update(text,text) TO pg72_capture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.refresh_current_update(text,text,text,text) TO pg72_capture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.verify_private_visual_workflow(text[]) TO pg72_query_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.next_resolved_capture_query() TO pg72_query_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.freeze_resolved_capture_query(text,text) TO pg72_query_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.private_question_candidates(int) TO pg72_query_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.claim_ready_resolved_capture_query(text,int) TO pg72_query_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.begin_private_reviewed_query(text,text) TO pg72_query_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.finish_private_reviewed_query_limit(text,text,text) TO pg72_query_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.finish_private_reviewed_query_reuse(text,text,text,text,text,text,text) TO pg72_query_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.finish_private_reviewed_grounded_query(text,text,text,text,text,text,text) TO pg72_query_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.finish_private_reviewed_grounded_exact(text,text,text) TO pg72_query_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.private_reviewed_revision_targets(text,text) TO pg72_query_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.finish_private_reviewed_revision(text,text,text,text,text,text) TO pg72_query_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.historical_query_inputs(text,text) TO pg72_query_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.begin_historical_query(text,text) TO pg72_query_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.finish_owned_historical_answer(text,text,text,text,text,text,text) TO pg72_query_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.reuse_resolved_capture_answer(text,text,text,text,text,text) TO pg72_query_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.verify_private_visual_workflow(text[]) TO pg72_maintenance_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.next_private_refresh() TO pg72_maintenance_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.next_private_pair() TO pg72_maintenance_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.renew_private_pair(text,text,int) TO pg72_maintenance_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.publish_private_pair_merge_with_two_basis_dependents(text,text,text,text,text) TO pg72_maintenance_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.private_pair_candidates(int) TO pg72_maintenance_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.private_refresh_candidates(int) TO pg72_maintenance_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.claim_private_pair(text,int) TO pg72_maintenance_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.freeze_pair_inputs(text,text) TO pg72_maintenance_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.claim_exact_maintenance(text,bigint,text,int) TO pg72_maintenance_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.freeze_two_basis_refresh(text,bigint,text) TO pg72_maintenance_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.publish_two_basis_refresh(text,bigint,text,text,text,text,text,text,text,boolean) TO pg72_maintenance_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.admit_private_capture(text,text,text,text,bigint,text,text,text,text,text) TO pg72_capture_issuer_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.admit_private_capture_envelope(text,text,text,text,bigint,text,text,jsonb) TO pg72_capture_issuer_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.admit_private_attributed_envelope(text,text,text,text,bigint,text,text,jsonb) TO pg72_capture_issuer_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.admit_private_routable_attributed_envelope(text,text,text,text,bigint,text,text,jsonb) TO pg72_capture_issuer_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.register_private_test_reset(text,text,text,text,text) TO pg72_capture_issuer_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.ack_private_test_reset(text,text,text,text) TO pg72_capture_issuer_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.register_existing_private_producer(text,text,text,text) TO pg72_capture_issuer_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.enroll_exact_private_producer(text,text,text) TO pg72_capture_issuer_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.report_private_producer_lifecycle(text,text,text,bigint,bigint,text,bigint,text) TO pg72_capture_issuer_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.admit_current_attributed_variable_held(text,text,text,text,bigint,text,text,jsonb) TO pg72_capture_issuer_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.admit_scoped_query(text,text,text) TO pg72_query_issuer_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.read_scoped_query(text,text) TO pg72_query_issuer_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.admit_historical_query(text,text,text,text,text) TO pg72_query_issuer_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.assert_current_query_admission(text,text) TO pg72_query_issuer_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.read_private_queue_cards(text,text,text) TO pg72_visual_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.read_private_queue_card_control() TO pg72_visual_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.read_private_owner_pause() TO pg72_owner_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.set_private_owner_pause(boolean,text,text) TO pg72_owner_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.read_private_owner_policy() TO pg72_owner_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.set_private_owner_policy(jsonb,text,text) TO pg72_owner_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.read_private_owner_parallelism() TO pg72_owner_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.set_private_owner_parallelism(bigint,bigint,bigint,text,text) TO pg72_owner_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.read_private_test_clear_review() TO pg72_owner_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.issue_private_producer_enrollment(text,text,text,text) TO pg72_owner_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.read_private_slot_diagnostics() TO pg72_diagnostic_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.read_current_lane_budget() TO pg72_diagnostic_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.verify_private_slot_diagnostic_stage(text[]) TO pg72_diagnostic_test;

GRANT EXECUTE ON FUNCTION pg72_data_test.claim_current_attributed_group(text,int) TO pg72_capture_test;
GRANT SELECT ON pg72_data_test.memory_base_pg_migrations, pg72_data_test.memory_base_pg_contract,
    pg72_data_test.memory_database_clear_state, pg72_data_test.memory_database_clear_cutover TO pg72_visual_test;
INSERT INTO pg72_data_test.memory_processing_control VALUES(1,0,repeat('a',32));
INSERT INTO pg72_data_test.memory_queue_processing_policy VALUES
 (1,'{"mode":"all","included_session_ids":[],"excluded_session_ids":[],"added_from":null,"added_through":null}',repeat('b',32));


INSERT INTO pg72_data_test.memory_ingest_streams(stream_id,producer_id,session_id,epoch)
 VALUES('pg72-fixed-stream','pg72-producer','pg72-fixed-session','pg72-fixed-epoch');
INSERT INTO pg72_data_test.memory_ingest_principal_grants
 VALUES('test','e378fbc1d5409f2a4f0b51be5bb0ee82cf33a12cafff43c041edc7f4cbd6208e','pg72-producer','pg72-fixed-session','pg72-fixed-stream','pg72-fixed-epoch',true);
INSERT INTO pg72_data_test.memory_review_single_lane VALUES('e378fbc1d5409f2a4f0b51be5bb0ee82cf33a12cafff43c041edc7f4cbd6208e','pg72-fixed-session','pg72-fixed-owner');

INSERT INTO pg72_data_test.memory_private_attribution_grants
 VALUES('test','e378fbc1d5409f2a4f0b51be5bb0ee82cf33a12cafff43c041edc7f4cbd6208e','pg72-fixed-stream','pg72-fixed-epoch','user','source fixture','capture://pg72/user',true);
INSERT INTO pg72_data_test.memory_private_attribution_grants
 VALUES('test','e378fbc1d5409f2a4f0b51be5bb0ee82cf33a12cafff43c041edc7f4cbd6208e','pg72-fixed-stream','pg72-fixed-epoch','assistant','assistant:fixture','capture://pg72/assistant',true);
INSERT INTO pg72_data_test.memory_private_attribution_grants
 VALUES('test','e378fbc1d5409f2a4f0b51be5bb0ee82cf33a12cafff43c041edc7f4cbd6208e','pg72-fixed-stream','pg72-fixed-epoch','tool','tool:fixture','capture://pg72/tool',true);
COMMIT;
