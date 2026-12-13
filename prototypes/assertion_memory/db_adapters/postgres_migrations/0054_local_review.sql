-- Review-only stream state. Historical last heartbeat is unknown, not fabricated.
CREATE SEQUENCE @schema@.memory_private_producer_revision START 1;
REVOKE ALL ON SEQUENCE @schema@.memory_private_producer_revision FROM PUBLIC;
ALTER TABLE @schema@.memory_ingest_streams
 ADD COLUMN lifecycle text NOT NULL DEFAULT 'active' CHECK(lifecycle IN ('active','closed')),
 ADD COLUMN last_seen_at timestamptz,
 ADD COLUMN lease_until timestamptz,
 ADD COLUMN presence_revision bigint NOT NULL DEFAULT 0,
 ADD CONSTRAINT pg54_lease_exact CHECK((last_seen_at IS NULL AND lease_until IS NULL)
    OR (last_seen_at IS NOT NULL AND lease_until IS NOT NULL AND lease_until=last_seen_at+interval '60 seconds'));

CREATE FUNCTION @schema@.private_producer_delivery_presence() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF TG_OP='UPDATE' AND NEW.epoch IS NOT DISTINCT FROM OLD.epoch THEN
    IF NEW.acked_through IS NOT DISTINCT FROM OLD.acked_through THEN RETURN NEW; END IF;
    IF OLD.lifecycle='closed' THEN
       RAISE EXCEPTION 'closed producer must reopen before new delivery' USING ERRCODE='P5501';
    END IF;
 ELSE NEW.lifecycle:='active';
 END IF;
 NEW.last_seen_at:=clock_timestamp();
 NEW.lease_until:=NEW.last_seen_at+interval '60 seconds';
 NEW.presence_revision:=nextval('@schema@.memory_private_producer_revision'::regclass);
 RETURN NEW;
END $$;
CREATE TRIGGER pg54_producer_delivery_presence BEFORE INSERT OR UPDATE OF epoch,acked_through
 ON @schema@.memory_ingest_streams FOR EACH ROW EXECUTE FUNCTION @schema@.private_producer_delivery_presence();
REVOKE ALL ON FUNCTION @schema@.private_producer_delivery_presence() FROM PUBLIC;

ALTER TABLE @schema@.memory_private_producer_report
 ADD COLUMN lifecycle text NOT NULL DEFAULT 'active' CHECK(lifecycle IN ('active','closed'));
ALTER TABLE @schema@.memory_private_producer_retired_reports
 ADD COLUMN lifecycle text NOT NULL DEFAULT 'active' CHECK(lifecycle IN ('active','closed'));

CREATE FUNCTION @schema@.report_private_producer_lifecycle(
 sel text, stream_key text, epoch_key text, serial bigint, observed bigint, scan text, gaps bigint, requested text
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE state @schema@.memory_ingest_streams%ROWTYPE;
        prior @schema@.memory_private_producer_report%ROWTYPE;
        result jsonb; instant timestamptz;
BEGIN
 IF requested IS NULL OR requested NOT IN ('active','closed')
 THEN RETURN NULL; END IF;
 -- Match capture and reset ordering: generation, then stream, then grants.
 PERFORM 1 FROM @schema@.memory_base_pg_contract b
  JOIN @schema@.memory_database_clear_state g USING(singleton)
  WHERE b.singleton=1 AND b.stage='@stage@' AND g.revision='00000000000000000000000000000000'
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_cutover)
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_database_clear_replay_fence)
  FOR SHARE OF b,g;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT s.* INTO state FROM @schema@.memory_ingest_streams s
   WHERE s.stream_id=stream_key AND s.epoch=epoch_key FOR UPDATE;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT r.* INTO prior FROM @schema@.memory_private_producer_report r WHERE r.stream_id=stream_key;
 IF prior.report_seq=serial AND prior.lifecycle IS DISTINCT FROM requested THEN RETURN NULL; END IF;
 IF requested='closed' AND (observed IS DISTINCT FROM state.acked_through OR scan IS DISTINCT FROM 'current'
     OR gaps IS DISTINCT FROM 0) THEN RETURN NULL; END IF;
 -- Existing cumulative frontier, exact grant, provenance and replay restrictions.
 result:=@schema@.report_existing_private_producer(sel,stream_key,epoch_key,serial,observed,scan,gaps);
 IF result IS NULL THEN RETURN NULL; END IF;
 IF serial IS DISTINCT FROM prior.report_seq THEN
   instant:=clock_timestamp();
   UPDATE @schema@.memory_ingest_streams SET lifecycle=requested,last_seen_at=instant,
      lease_until=instant+interval '60 seconds',
      presence_revision=nextval('@schema@.memory_private_producer_revision'::regclass)
    WHERE stream_id=stream_key RETURNING * INTO state;
   UPDATE @schema@.memory_private_producer_report SET lifecycle=requested WHERE stream_id=stream_key;
 END IF;
 RETURN (result-'reported_at')||jsonb_build_object(
     'producer_id',state.producer_id,'session_id',state.session_id,'lifecycle',state.lifecycle,
     'last_seen_at',state.last_seen_at,'lease_until',state.lease_until,'revision',state.presence_revision);
END $$;
REVOKE ALL ON FUNCTION @schema@.report_private_producer_lifecycle(text,text,text,bigint,bigint,text,bigint,text) FROM PUBLIC;
