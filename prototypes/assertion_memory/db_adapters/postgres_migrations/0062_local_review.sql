-- Protected native consolidation classification without relation effects.
CREATE FUNCTION @schema@.freeze_current_consolidation(k text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE batch_value text; state_token text; positions jsonb;
BEGIN
 SELECT m.batch_id INTO batch_value FROM @schema@.memory_private_capture_thoughts p
  JOIN @schema@.memory_capture_batch_members m USING(event_id) WHERE p.thought_id=k;
 IF NOT FOUND OR NOT @schema@.current_group_scope(batch_value) THEN RETURN NULL; END IF;
 SELECT g.revision INTO state_token FROM @schema@.memory_base_pg_contract b
 JOIN @schema@.memory_database_clear_state g USING(singleton)
 JOIN @schema@.memory_processing_control c USING(singleton)
 WHERE b.singleton=1 AND b.stage='test' AND c.paused=0 AND g.revision='00000000000000000000000000000000'
 FOR SHARE OF b,g,c;
 IF NOT FOUND THEN RETURN NULL; END IF;
 PERFORM 1 FROM @schema@.memory_capture_batches b WHERE b.batch_id=batch_value AND b.state='completed' FOR SHARE;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT jsonb_agg(payload ORDER BY ordinal) INTO positions FROM (
  SELECT m.ordinal,v.payload FROM @schema@.memory_capture_batch_members m
   JOIN @schema@.memory_private_capture_thoughts p USING(event_id)
   JOIN @schema@.memory_thoughts h ON h.id=p.thought_id AND h.current_version=p.version
   JOIN @schema@.memory_thought_versions v ON (v.thought_id,v.version)=(h.id,h.current_version)
   WHERE m.batch_id=batch_value ORDER BY h.id COLLATE "C" FOR SHARE OF h
 ) x;
 IF jsonb_array_length(positions) IS DISTINCT FROM
    (SELECT count(*) FROM @schema@.memory_capture_batch_members WHERE batch_id=batch_value)
 THEN RETURN NULL; END IF;
 RETURN positions;
END $$;
REVOKE ALL ON FUNCTION @schema@.freeze_current_consolidation(text) FROM PUBLIC;

CREATE FUNCTION @schema@.claim_current_consolidation(k text)
RETURNS TABLE(token text, frontier jsonb)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE plan jsonb; scoped_policy jsonb; owned_slot int; own_value text; g bigint;
BEGIN
 plan:=@schema@.freeze_current_consolidation(k);
 IF plan IS NULL THEN RETURN; END IF;
 SELECT p.document::jsonb INTO scoped_policy FROM @schema@.memory_queue_processing_policy p
  WHERE singleton=1 AND revision~'^[a-f0-9]{32}$' AND revision<>'00000000000000000000000000000000'
 FOR SHARE;
 IF NOT FOUND THEN RETURN; END IF;
 owned_slot:=@schema@.reserve_private_link_slot();
 IF owned_slot IS NULL THEN RETURN; END IF;
 SELECT w.desired_generation INTO g FROM @schema@.memory_thought_work w
 WHERE w.thought_id=k AND w.status='pending' AND w.action='consolidate' AND w.available_at<=clock_timestamp()
 AND w.completed_generation<w.desired_generation AND @schema@.private_maintenance_policy_allows(
          scoped_policy,k,w.completed_generation,w.desired_generation) FOR UPDATE OF w SKIP LOCKED;
 IF NOT FOUND THEN RETURN; END IF;
 own_value:=replace(gen_random_uuid()::text,'-','');
 UPDATE @schema@.memory_thought_work SET status='running',claimed_generation=g,
   lease_token=own_value,lease_until=clock_timestamp()+interval '120 seconds',attempts=attempts+1 WHERE thought_id=k;
 UPDATE @schema@.memory_link_slots SET kind='refresh',job_id=k,generation=g,owner_token=own_value
  WHERE slot=owned_slot;
 RETURN QUERY SELECT own_value,plan;
END $$;
REVOKE ALL ON FUNCTION @schema@.claim_current_consolidation(text) FROM PUBLIC;

CREATE FUNCTION @schema@.finish_current_consolidation(k text,owner text,frontier jsonb) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE viewed jsonb; scoped_policy jsonb;
BEGIN
 IF owner IS NULL OR owner!~'^[a-f0-9]{32}$' OR frontier IS NULL THEN RETURN false; END IF;
 viewed:=@schema@.freeze_current_consolidation(k);
 IF viewed IS NULL OR viewed IS DISTINCT FROM frontier THEN RETURN false; END IF;
 SELECT p.document::jsonb INTO scoped_policy FROM @schema@.memory_queue_processing_policy p
  WHERE singleton=1 AND revision~'^[a-f0-9]{32}$' AND revision<>'00000000000000000000000000000000'
 FOR SHARE;
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_link_slots WHERE job_id=k AND owner_token=owner AND kind='refresh' FOR UPDATE SKIP LOCKED;
 IF NOT FOUND THEN RETURN false; END IF;
 UPDATE @schema@.memory_thought_work w
 SET completed_generation=w.claimed_generation,completed_version=w.desired_version,status='completed',
     lease_token=NULL,lease_until=NULL,error=NULL
 WHERE w.thought_id=k AND w.status='running' AND w.action='consolidate' AND w.lease_token=owner
 AND w.lease_until>clock_timestamp() AND w.claimed_generation=w.desired_generation
 AND @schema@.private_maintenance_policy_allows(scoped_policy,k,w.completed_generation,w.desired_generation);
 IF NOT FOUND THEN RETURN false; END IF;
 UPDATE @schema@.memory_link_slots SET kind=NULL,job_id=NULL,generation=NULL,owner_token=NULL
  WHERE job_id=k AND owner_token=owner AND kind='refresh';
 RETURN true;
END $$;
REVOKE ALL ON FUNCTION @schema@.finish_current_consolidation(text,text,jsonb) FROM PUBLIC;
