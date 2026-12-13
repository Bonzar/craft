-- Atomic three-member direct-source NEW / UPDATE / independent NEW.
ALTER TABLE @schema@.memory_current_capture_updates DROP CONSTRAINT memory_current_capture_updates_batch_id_key;
CREATE FUNCTION @schema@.commit_current_prospective_group(batch_key text,owner text,plans jsonb,card_wire text,proofs jsonb)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE doc jsonb; old jsonb; k text; frozen record; event_key text; span jsonb;
 evidence jsonb; history jsonb; start_at int; end_at int; source_text text; cause_key text; now_at timestamptz;
BEGIN
 IF jsonb_typeof(plans) IS DISTINCT FROM 'array' OR jsonb_typeof(proofs) IS DISTINCT FROM 'array'
 OR card_wire IS NULL THEN RETURN false; END IF;
 IF jsonb_array_length(plans)<>3 OR jsonb_array_length(proofs)<>2
 OR octet_length(card_wire)>300000 OR octet_length(proofs::text)>300000
 OR NOT @schema@.current_group_scope(batch_key) THEN RETURN false; END IF;
 IF NOT @schema@.publish_private_capture_group(batch_key,owner,plans,120) THEN RETURN false; END IF;
 -- Prior and current rows were processed in this transaction. Any subsequent exception
 -- rolls back the whole stock group, including first/last bindings and queue transitions.
 SELECT to_jsonb(e) AS event,v.payload INTO frozen
 FROM @schema@.memory_capture_batch_members m
 JOIN @schema@.memory_raw_events e ON e.id=m.event_id
 JOIN @schema@.memory_capture_batch_members n ON n.batch_id=m.batch_id AND n.ordinal=0
 JOIN @schema@.memory_raw_events earlier ON earlier.id=n.event_id
 JOIN @schema@.memory_private_capture_thoughts origin ON origin.event_id=earlier.id
 JOIN @schema@.memory_thought_versions v ON (v.thought_id,v.version)=(origin.thought_id,origin.version)
 JOIN @schema@.memory_capture_jobs j ON j.event_id=e.id AND j.status='completed' AND j.extracted_ids='[]'
 JOIN @schema@.memory_ingest_receipts old_ir ON old_ir.event_id=earlier.id
 JOIN @schema@.memory_ingest_receipts new_ir ON new_ir.event_id=e.id AND new_ir.stream_id=old_ir.stream_id
 WHERE m.batch_id=batch_key AND m.ordinal=1 AND origin.version=1 AND old_ir.delivery_seq<new_ir.delivery_seq
 AND (earlier.actor,earlier.source,earlier.session_id,earlier.scope)=(e.actor,e.source,e.session_id,e.scope)
 AND (plans->1)=jsonb_build_object('event_id',e.id)
 AND EXISTS(SELECT 1 FROM @schema@.memory_capture_batch_members z
    JOIN @schema@.memory_private_capture_thoughts independent ON independent.event_id=z.event_id
    WHERE z.batch_id=batch_key AND z.ordinal=2 AND independent.thought_id<>origin.thought_id);
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ067'; END IF;
 old:=frozen.payload::jsonb;doc:=card_wire::jsonb;k:=old->>'id';event_key:=frozen.event->>'id';
 span:=doc->'bases'->0->'span'; source_text:=frozen.event->>'prompt';
 IF jsonb_typeof(span) IS DISTINCT FROM 'object' OR coalesce(span->>'start','')!~'^[0-9]{1,7}$'
 OR coalesce(span->>'end','')!~'^[0-9]{1,7}$' THEN RAISE SQLSTATE 'PZ067'; END IF;
 start_at:=(span->>'start')::int;end_at:=(span->>'end')::int;
 IF start_at>=end_at OR end_at>char_length(source_text) THEN RAISE SQLSTATE 'PZ067'; END IF;
 source_text:=substring(source_text FROM start_at+1 FOR end_at-start_at);
 IF (proofs->>0)::jsonb IS DISTINCT FROM jsonb_build_object('source',frozen.event,'span',span,'text',source_text)
 OR (proofs->>1)::jsonb IS DISTINCT FROM jsonb_build_object('source',old,'span',NULL,'text',old->>'text')
 THEN RAISE SQLSTATE 'PZ067'; END IF;
 evidence:=jsonb_build_object('event_id',event_key,'span',span,'meaning',source_text,
            'content_hash',encode(sha256(convert_to(proofs->>0,'UTF8')),'hex'));
 history:=jsonb_build_object('thought_id',k,'version',1,'content_hash',encode(sha256(convert_to(proofs->>1,'UTF8')),'hex'));
 IF (doc->>'text') IS NULL OR btrim(doc->>'text')='' OR length(doc->>'text')>6000
 OR (doc->>'text') IS NOT DISTINCT FROM old->>'text'
 OR doc IS DISTINCT FROM jsonb_build_object('id',k,'version',2,'text',doc->>'text','question',NULL,
   'origin',old->'origin','bases',jsonb_build_array(evidence,history),
   'metadata',jsonb_build_object('protocol','unified-thought-v1','verification','accepted'),'created_at',doc->>'created_at')
 OR doc->>'created_at' IS NULL
 OR (doc->>'created_at')::timestamptz NOT BETWEEN clock_timestamp()-interval '15 minutes' AND clock_timestamp()+interval '30 seconds'
 THEN RAISE SQLSTATE 'PZ067'; END IF;
 INSERT INTO @schema@.memory_thought_versions VALUES(k,2,card_wire,encode(sha256(convert_to(card_wire,'UTF8')),'hex'));
 UPDATE @schema@.memory_thoughts SET current_version=2 WHERE id=k AND current_version=1;
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ067'; END IF;
 UPDATE @schema@.memory_thought_fts SET text=doc->>'text',question='[]' WHERE thought_id=k;
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ067'; END IF;
 INSERT INTO @schema@.memory_current_capture_updates VALUES(event_key,batch_key,k,1,2);
 -- This root is new in this transaction, so no other worker can already
 -- hold its version-1 work row. Keep both causes and expose only v2 work.
 now_at:=clock_timestamp();
 cause_key:=jsonb_build_array('published',k,2)::text;
 UPDATE @schema@.memory_thought_work SET desired_version=2,desired_generation=2,available_at=least(available_at,now_at)
 WHERE thought_id=k AND desired_version=1 AND desired_generation=1 AND status='pending' AND action='consolidate';
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ067'; END IF;
 INSERT INTO @schema@.memory_thought_work_causes VALUES(k,cause_key,2,now_at);
 INSERT INTO @schema@.memory_thought_cause_sessions VALUES(k,cause_key,frozen.event->>'session_id');

 UPDATE @schema@.memory_capture_jobs SET extracted_ids=jsonb_build_array(k)::text
 WHERE event_id=event_key AND status='completed' AND extracted_ids='[]';
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ067'; END IF;
 RETURN true;
EXCEPTION WHEN SQLSTATE 'PZ067' THEN RETURN false;
END $$;
REVOKE ALL ON FUNCTION @schema@.commit_current_prospective_group(text,text,jsonb,text,jsonb) FROM PUBLIC;
