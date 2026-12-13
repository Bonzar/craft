GRANT EXECUTE ON FUNCTION pg72_data_test.review_question_jobs(text,text) TO pg72_query_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.review_consolidation_jobs(text,text),
 pg72_data_test.claim_current_consolidation(text),pg72_data_test.finish_current_consolidation(text,text,jsonb) TO pg72_maintenance_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.claim_current_attributed_group(text,int),
 pg72_data_test.commit_current_attributed_group(text,text,jsonb,int),
 pg72_data_test.block_current_attributed_group(text,text,text[],text),pg72_data_test.commit_current_group(text,text,jsonb,int),
 pg72_data_test.block_current_group(text,text,text[],text) TO pg72_capture_test;
