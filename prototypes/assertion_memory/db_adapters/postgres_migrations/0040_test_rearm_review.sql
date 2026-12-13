-- Read-only owner dry-run and a pre-provisioned TEST reset successor. No erase, allocation, or replay.
CREATE TABLE @schema@.memory_private_test_rearm_review(
 generation text NOT NULL CHECK(generation~'^[a-f0-9]{32}$'),
 principal_selector text NOT NULL CHECK(principal_selector~'^[a-f0-9]{64}$'),
 prior_digest bytea NOT NULL CHECK(octet_length(prior_digest)=32),
 successor_digest bytea NOT NULL REFERENCES @schema@.memory_database_clear_stream_transitions(successor_digest),
 successor_stream text NOT NULL REFERENCES @schema@.memory_ingest_streams(stream_id),
 successor_epoch text NOT NULL,
 cleared_at text NOT NULL, acknowledged_at text,
 PRIMARY KEY(generation,prior_digest),UNIQUE(generation,successor_digest),UNIQUE(generation,successor_stream)
);
REVOKE ALL ON @schema@.memory_private_test_rearm_review FROM PUBLIC;

CREATE FUNCTION @schema@.private_review_rearm_hmac(secret bytea,tag text,parts text[])
RETURNS bytea LANGUAGE plpgsql IMMUTABLE SET search_path=pg_catalog,pg_temp AS $$
DECLARE inner_pad bytea; outer_pad bytea; idx int; msg text;
BEGIN
 IF secret IS NULL OR octet_length(secret)<>32 OR tag NOT IN ('owner-clear-prior-v1','owner-clear-successor-v1')
   OR cardinality(parts) IS DISTINCT FROM 5 OR EXISTS(
      SELECT 1 FROM unnest(parts) p WHERE p IS NULL OR p!~'^[a-zA-Z0-9_.:-]{1,128}$') THEN RETURN NULL; END IF;
 inner_pad:=decode(repeat('36',64),'hex');
 outer_pad:=decode(repeat('5c',64),'hex');
 FOR idx IN 0..31 LOOP
   inner_pad:=set_byte(inner_pad,idx,get_byte(secret,idx)#54);
   outer_pad:=set_byte(outer_pad,idx,get_byte(secret,idx)#92);
 END LOOP;
 SELECT '['||to_json(tag)::text||','||string_agg(to_json(p)::text,',' ORDER BY n)||']' INTO msg
 FROM unnest(parts) WITH ORDINALITY AS t(p,n);
 RETURN sha256(outer_pad||sha256(inner_pad||convert_to(msg,'UTF8')));
END $$;

CREATE FUNCTION @schema@.read_private_test_clear_review()
RETURNS TABLE(generation text,paused boolean,held_count bigint,expected_count bigint,ready_count bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT g.revision,c.paused=1,
   (SELECT count(*) FROM @schema@.memory_capture_slots WHERE batch_id IS NOT NULL)
   +(SELECT count(*) FROM @schema@.memory_interactive_query_slots WHERE job_id IS NOT NULL)
   +(SELECT count(*) FROM @schema@.memory_link_slots WHERE job_id IS NOT NULL),
   (SELECT count(*) FROM @schema@.memory_private_test_rearm_review r WHERE r.generation=g.revision),
   (SELECT count(*) FROM @schema@.memory_private_test_rearm_review r
      JOIN @schema@.memory_database_clear_stream_transitions t USING(successor_digest)
      WHERE r.generation=g.revision AND t.ready=1)
 FROM @schema@.memory_base_pg_contract b JOIN @schema@.memory_database_clear_state g USING(singleton)
 JOIN @schema@.memory_processing_control c USING(singleton)
 LEFT JOIN @schema@.memory_database_clear_cutover cut USING(singleton)
 WHERE b.singleton=1 AND b.stage='@stage@'
   AND ((g.revision='00000000000000000000000000000000' AND cut.generation IS NULL) OR cut.generation=g.revision)
$$;

CREATE FUNCTION @schema@.private_test_reset_receipt(stream_key text,epoch_key text,producer_key text,
   session_key text,reported_at text)
RETURNS jsonb LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT jsonb_build_object('stream_id',stream_key,'epoch',epoch_key,'producer_id',producer_key,'session_id',session_key,
  'report_seq',CASE WHEN reported_at IS NULL THEN 0 ELSE 1 END,'observed_seq',0,'acked_through',0,
  'gap_count',0,'scan_state',CASE WHEN reported_at IS NULL THEN 'unknown' ELSE 'current' END,
  'lifecycle','active','last_seen_at',reported_at,'lease_until',CASE WHEN reported_at IS NULL THEN NULL ELSE
  to_char((reported_at::timestamptz+interval '60 seconds') AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00' END)
$$;

CREATE FUNCTION @schema@.register_private_test_reset(sel text,producer_key text,session_key text,
       previous_stream text,previous_epoch text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE state record; mark record;
BEGIN
 IF previous_stream IS NULL OR previous_epoch IS NULL
   OR previous_stream!~'^[a-f0-9-]{36}$' OR previous_epoch!~'^[a-f0-9-]{36}$'
   OR EXISTS(SELECT 1 FROM @schema@.memory_ingest_streams WHERE stream_id=previous_stream) THEN RETURN NULL; END IF;
 SELECT g.revision,g.salt INTO state FROM @schema@.memory_base_pg_contract b
   JOIN @schema@.memory_database_clear_state g USING(singleton)
   JOIN @schema@.memory_database_clear_cutover cut USING(singleton)
   WHERE b.singleton=1 AND b.stage='@stage@' AND cut.generation=g.revision AND g.revision<>'00000000000000000000000000000000'
   FOR SHARE OF b,g,cut;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT r.successor_stream,r.successor_epoch,r.cleared_at,r.acknowledged_at INTO mark
 FROM @schema@.memory_private_test_rearm_review r
 JOIN @schema@.memory_database_clear_stream_transitions t USING(successor_digest)
 JOIN @schema@.memory_ingest_streams s ON s.stream_id=r.successor_stream AND s.epoch=r.successor_epoch
 JOIN @schema@.memory_ingest_principal_grants g ON g.stream_id=s.stream_id AND g.epoch=s.epoch
  AND g.producer_id=s.producer_id AND g.session_id=s.session_id
 WHERE r.generation=state.revision AND r.principal_selector=sel AND g.stage='@stage@'
   AND g.principal_selector=sel AND g.active AND s.producer_id=producer_key AND s.session_id=session_key AND s.acked_through=0
   AND r.prior_digest=@schema@.private_review_rearm_hmac(state.salt,'owner-clear-prior-v1',
                     ARRAY[state.revision,producer_key,session_key,previous_stream,previous_epoch])
   AND r.successor_digest=@schema@.private_review_rearm_hmac(state.salt,'owner-clear-successor-v1',
                     ARRAY[state.revision,producer_key,session_key,s.stream_id,s.epoch])
   AND (r.acknowledged_at IS NULL)=(t.ready=0)
 FOR SHARE OF r,t,s,g;
 IF NOT FOUND THEN RETURN NULL; END IF;
 RETURN @schema@.private_test_reset_receipt(mark.successor_stream,mark.successor_epoch,producer_key,session_key,mark.acknowledged_at)
   ||jsonb_build_object('database_clear_reset',jsonb_build_object('protocol','owner-clear-v1','generation',state.revision,
        'cleared_at',mark.cleared_at,'previous_stream_id',previous_stream,'previous_epoch',previous_epoch,
        'producer_id',producer_key,'session_id',session_key));
END $$;

CREATE FUNCTION @schema@.ack_private_test_reset(sel text,stream_key text,epoch_key text,expected_generation text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE state record; mark record; stamp text;
BEGIN
 SELECT g.revision,g.salt INTO state FROM @schema@.memory_base_pg_contract b
   JOIN @schema@.memory_database_clear_state g USING(singleton)
   JOIN @schema@.memory_database_clear_cutover cut USING(singleton)
   WHERE b.singleton=1 AND b.stage='@stage@' AND cut.generation=g.revision AND g.revision=expected_generation
     AND g.revision<>'00000000000000000000000000000000' FOR SHARE OF b,g,cut;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT r.successor_digest,r.acknowledged_at,s.producer_id,s.session_id,t.ready INTO mark
 FROM @schema@.memory_private_test_rearm_review r
 JOIN @schema@.memory_database_clear_stream_transitions t USING(successor_digest)
 JOIN @schema@.memory_ingest_streams s ON s.stream_id=r.successor_stream AND s.epoch=r.successor_epoch
 JOIN @schema@.memory_ingest_principal_grants g ON g.stream_id=s.stream_id AND g.epoch=s.epoch
  AND g.producer_id=s.producer_id AND g.session_id=s.session_id
 WHERE r.generation=state.revision AND r.principal_selector=sel AND g.stage='@stage@'
   AND g.principal_selector=sel AND g.active AND s.stream_id=stream_key AND s.epoch=epoch_key AND s.acked_through=0
   AND r.successor_digest=@schema@.private_review_rearm_hmac(state.salt,'owner-clear-successor-v1',
                   ARRAY[state.revision,s.producer_id,s.session_id,s.stream_id,s.epoch])
   AND (r.acknowledged_at IS NULL)=(t.ready=0)
 FOR UPDATE OF r,t FOR SHARE OF s,g;
 IF NOT FOUND THEN RETURN NULL; END IF;
 stamp:=mark.acknowledged_at;
 IF mark.ready=0 THEN
   stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
   UPDATE @schema@.memory_database_clear_stream_transitions SET ready=1 WHERE successor_digest=mark.successor_digest;
   UPDATE @schema@.memory_private_test_rearm_review SET acknowledged_at=stamp
    WHERE generation=state.revision AND successor_digest=mark.successor_digest;
 END IF;
 RETURN @schema@.private_test_reset_receipt(stream_key,epoch_key,mark.producer_id,mark.session_id,stamp)
     ||jsonb_build_object('database_clear_rearmed',true);
END $$;

REVOKE ALL ON FUNCTION @schema@.private_review_rearm_hmac(bytea,text,text[]),
 @schema@.private_test_reset_receipt(text,text,text,text,text),@schema@.read_private_test_clear_review(),
 @schema@.register_private_test_reset(text,text,text,text,text),
 @schema@.ack_private_test_reset(text,text,text,text) FROM PUBLIC;
