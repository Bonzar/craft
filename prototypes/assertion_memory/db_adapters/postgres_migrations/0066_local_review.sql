CREATE OR REPLACE FUNCTION @schema@.freeze_current_update(batch_key text,wanted text)
RETURNS TABLE(event jsonb,prior text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE sid text;
BEGIN
 IF NOT @schema@.locked_private_capture_authority(batch_key) THEN RETURN; END IF;
 SELECT b.session_id INTO sid FROM @schema@.memory_capture_batches b WHERE b.batch_id=batch_key;
 IF NOT FOUND THEN RETURN; END IF;
 PERFORM 1 FROM @schema@.memory_capture_session_fences f WHERE f.session_id=sid FOR SHARE OF f;
 IF NOT FOUND THEN RETURN; END IF;
 RETURN QUERY
 SELECT to_jsonb(e),v.payload FROM @schema@.memory_capture_batches b
 JOIN @schema@.memory_private_capture_admissions a USING(batch_id)
 JOIN @schema@.memory_capture_batch_members m USING(batch_id)
 JOIN @schema@.memory_raw_events e ON e.id=m.event_id
 JOIN @schema@.memory_ingest_receipts ir ON ir.event_id=e.id AND ir.stream_id=b.stream_id
 JOIN @schema@.memory_review_single_lane w ON (w.selector,w.session_id,w.scope)=(a.selector,e.session_id,e.scope)
 JOIN @schema@.memory_private_capture_thoughts original ON original.thought_id=wanted AND original.version=1
 JOIN @schema@.memory_thoughts h ON h.id=original.thought_id 
 JOIN @schema@.memory_thought_versions v ON (v.thought_id,v.version)=(h.id,h.current_version)
 JOIN @schema@.memory_raw_events old ON old.id=original.event_id
 JOIN @schema@.memory_capture_batch_members om ON om.event_id=old.id
 JOIN @schema@.memory_capture_batches ob ON ob.batch_id=om.batch_id AND ob.state='completed' AND ob.stream_id=b.stream_id
 JOIN @schema@.memory_private_capture_admissions oa ON oa.batch_id=ob.batch_id AND oa.selector=a.selector AND oa.epoch=a.epoch
 JOIN @schema@.memory_ingest_receipts oldir ON oldir.event_id=old.id AND oldir.stream_id=ir.stream_id AND oldir.delivery_seq<ir.delivery_seq
 WHERE b.batch_id=batch_key AND m.ordinal=0 AND b.state IN ('pending','dispatching')
 AND (old.session_id,old.scope,old.actor,old.source)=(e.session_id,e.scope,e.actor,e.source)
 AND old.metadata::jsonb->>'role'='user' AND e.metadata::jsonb->>'role'='user'
 AND e.source NOT LIKE 'codex://%'
 AND v.payload::jsonb->'origin'->>'event_id'=old.id
 AND v.payload::jsonb->'origin'->>'kind'='source_interpretation'
 AND v.payload::jsonb->'question'='null'::jsonb AND NOT(v.payload::jsonb->'metadata' ? 'event_time')
 AND (h.current_version=1 OR EXISTS(
     SELECT 1 FROM @schema@.memory_current_capture_updates u
     JOIN @schema@.memory_ingest_receipts prior_ir ON prior_ir.event_id=u.event_id
     JOIN @schema@.memory_private_capture_admissions ua ON ua.batch_id=u.batch_id
     WHERE (u.thought_id,u.version)=(h.id,h.current_version) AND prior_ir.stream_id=ir.stream_id AND prior_ir.delivery_seq<ir.delivery_seq
       AND (ua.selector,ua.epoch)=(a.selector,a.epoch)))
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_aliases x WHERE x.alias_id=wanted)
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_capture_batch_members n WHERE n.batch_id=batch_key AND n.ordinal<>0)
 AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals removal WHERE removal.queue_id='source' AND removal.item_id IN(e.id,old.id));
END $$;
REVOKE ALL ON FUNCTION @schema@.freeze_current_update(text,text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION @schema@.claim_current_update(batch_key text,wanted text)
RETURNS TABLE(event jsonb,prior text,token text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE frozen record; claim record;
BEGIN
 SELECT * INTO frozen FROM @schema@.freeze_current_update(batch_key,wanted);
 IF NOT FOUND THEN RETURN; END IF;
 SELECT * INTO claim FROM @schema@.claim_private_capture(batch_key,120);
 IF NOT FOUND THEN RETURN; END IF;
 IF claim.event IS DISTINCT FROM frozen.event THEN RAISE SQLSTATE 'PZ064'; END IF;
 RETURN QUERY SELECT frozen.event,frozen.prior,claim.token;
EXCEPTION WHEN SQLSTATE 'PZ064' THEN RETURN;
END $$;
REVOKE ALL ON FUNCTION @schema@.claim_current_update(text,text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION @schema@.publish_current_update(batch_key text,owner text,expected text,card_wire text,proofs jsonb)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE doc jsonb; old jsonb; k text; frozen record; event_key text; span jsonb;
 evidence jsonb; history jsonb; start_at int; end_at int; source_text text; ts text; old_version integer;
BEGIN
 IF owner IS NULL OR owner!~'^[a-f0-9]{32}$' OR greatest(octet_length(expected),octet_length(card_wire),octet_length(proofs::text))>300000
     OR jsonb_typeof(proofs) IS DISTINCT FROM 'array' OR jsonb_array_length(proofs)<>2
     OR NOT @schema@.private_capture_group_window(batch_key,120) THEN RETURN false; END IF;
 old:=expected::jsonb; doc:=card_wire::jsonb; k:=old->>'id';
 IF k IS NULL OR k!~'^thought-[a-f0-9]{32}$' THEN RETURN false; END IF;
 SELECT * INTO frozen FROM @schema@.freeze_current_update(batch_key,k);
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_capture_slots WHERE batch_id=batch_key FOR UPDATE SKIP LOCKED;
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_capture_batches b WHERE b.batch_id=batch_key AND b.state='dispatching' FOR UPDATE OF b;
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM 1 FROM @schema@.memory_graph_write_identities h WHERE h.thought_id=k FOR UPDATE OF h;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT * INTO frozen FROM @schema@.freeze_current_update(batch_key,k);
 IF NOT FOUND OR frozen.prior IS DISTINCT FROM expected OR EXISTS(
       SELECT 1 FROM @schema@.memory_thought_dependencies d WHERE d.dependency_id=k AND d.dependent_id<>k)
 THEN RETURN false; END IF;
 old_version:=(old->>'version')::integer;
 IF old_version NOT BETWEEN 1 AND 2147483646 THEN RETURN false; END IF;
 event_key:=frozen.event->>'id';
 PERFORM 1 FROM @schema@.memory_capture_jobs j WHERE j.event_id=event_key AND j.status='running'
    AND j.phase='extract' AND j.lease_token=owner AND j.lease_until::timestamptz>clock_timestamp()
    AND j.extracted_ids='[]' FOR UPDATE OF j;
 IF NOT FOUND THEN RETURN false; END IF;
 span:=doc->'bases'->0->'span'; source_text:=frozen.event->>'prompt';
 IF jsonb_typeof(span) IS DISTINCT FROM 'object' OR coalesce(span->>'start','')!~'^[0-9]{1,7}$'
 OR coalesce(span->>'end','')!~'^[0-9]{1,7}$' THEN RETURN false; END IF;
 start_at:=(span->>'start')::int;end_at:=(span->>'end')::int;
 IF start_at>=end_at OR end_at>char_length(source_text) THEN RETURN false; END IF;
 source_text:=substring(source_text FROM start_at+1 FOR end_at-start_at);
 IF (proofs->>0)::jsonb IS DISTINCT FROM jsonb_build_object('source',frozen.event,'span',span,'text',source_text)
 OR (proofs->>1)::jsonb IS DISTINCT FROM jsonb_build_object('source',old,'span',NULL,'text',old->>'text')
 THEN RETURN false; END IF;
 evidence:=jsonb_build_object('event_id',event_key,'span',span,'meaning',source_text,
            'content_hash',encode(sha256(convert_to(proofs->>0,'UTF8')),'hex'));
 history:=jsonb_build_object('thought_id',k,'version',old_version,'content_hash',encode(sha256(convert_to(proofs->>1,'UTF8')),'hex'));
 IF (doc->>'text') IS NULL OR btrim(doc->>'text')='' OR length(doc->>'text')>6000
 OR (doc->>'text') IS NOT DISTINCT FROM old->>'text'
 OR doc IS DISTINCT FROM jsonb_build_object('id',k,'version',old_version+1,'text',doc->>'text','question',NULL,
   'origin',old->'origin','bases',jsonb_build_array(evidence,history),
   'metadata',jsonb_build_object('protocol','unified-thought-v1','verification','accepted'),'created_at',doc->>'created_at')
 OR doc->>'created_at' IS NULL
 OR (doc->>'created_at')::timestamptz NOT BETWEEN clock_timestamp()-interval '15 minutes' AND clock_timestamp()+interval '30 seconds'
 THEN RETURN false; END IF;
 INSERT INTO @schema@.memory_thought_versions VALUES(k,old_version+1,card_wire,encode(sha256(convert_to(card_wire,'UTF8')),'hex'));
 UPDATE @schema@.memory_thoughts SET current_version=old_version+1 WHERE id=k AND current_version=old_version;
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ064'; END IF;
 UPDATE @schema@.memory_thought_fts SET text=doc->>'text',question='[]' WHERE thought_id=k;
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ064'; END IF;
 INSERT INTO @schema@.memory_current_capture_updates VALUES(event_key,batch_key,k,old_version,old_version+1);
 ts:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
 UPDATE @schema@.memory_capture_jobs j SET status='completed',phase='done',error=NULL,lease_token=NULL,lease_until=NULL,
   updated_at=ts,available_at=ts,extracted_ids=jsonb_build_array(k)::text WHERE j.event_id=event_key AND j.lease_token=owner
   AND j.lease_until::timestamptz>clock_timestamp();
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ064'; END IF;
 UPDATE @schema@.memory_capture_batches SET state='completed' WHERE batch_id=batch_key AND state='dispatching';
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ064'; END IF;
 RETURN true;
EXCEPTION WHEN SQLSTATE 'PZ064' THEN RETURN false;
END $$;
REVOKE ALL ON FUNCTION @schema@.publish_current_update(text,text,text,text,jsonb) FROM PUBLIC;

CREATE FUNCTION @schema@.refresh_current_update(batch_key text,wanted text,owner text,expected text)
RETURNS TABLE(event jsonb,prior text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF owner IS NULL OR owner!~'^[a-f0-9]{32}$' OR octet_length(expected)>300000 THEN RETURN; END IF;
 RETURN QUERY SELECT f.event,f.prior FROM @schema@.freeze_current_update(batch_key,wanted) f
 JOIN @schema@.memory_capture_jobs j ON j.event_id=f.event->>'id'
 WHERE j.status='running' AND j.phase='extract' AND j.lease_token=owner AND
 j.lease_until::timestamptz>clock_timestamp() AND j.extracted_ids='[]'
 AND (f.prior::jsonb->>'version')::integer>(expected::jsonb->>'version')::integer
 AND EXISTS(SELECT 1 FROM @schema@.memory_thought_versions old
     WHERE (old.thought_id,old.version)=(wanted,(expected::jsonb->>'version')::integer) AND old.payload=expected);
END $$;
REVOKE ALL ON FUNCTION @schema@.refresh_current_update(text,text,text,text) FROM PUBLIC;
