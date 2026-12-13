-- TEST native groups use the existing group slot and exact publication contract.
CREATE TABLE @schema@.memory_native_user_group_claims(
 batch_id text PRIMARY KEY REFERENCES @schema@.memory_capture_batches(batch_id), owner_token text NOT NULL
);
REVOKE ALL ON TABLE @schema@.memory_native_user_group_claims FROM PUBLIC;

CREATE FUNCTION @schema@.claim_native_user_group(sid text, scope_key text, seconds int)
RETURNS TABLE(claimed_batch text, events jsonb, token text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE chosen text; member_count int; transitioned int; claimed record;
BEGIN
 IF inet_server_addr() IS NOT NULL OR '@stage@'<>'test' THEN RETURN; END IF;
 SELECT b.batch_id INTO chosen
 FROM @schema@.memory_capture_batches b
 JOIN @schema@.memory_private_attributed_batches attributed USING(batch_id)
 JOIN @schema@.memory_private_capture_admissions a USING(batch_id)
 JOIN @schema@.memory_review_single_lane lane ON (lane.selector,lane.session_id,lane.scope)=(a.selector,sid,scope_key)
 JOIN @schema@.memory_capture_batch_members first ON first.batch_id=b.batch_id AND first.ordinal=0
 JOIN @schema@.memory_raw_events origin ON origin.id=first.event_id
 JOIN @schema@.memory_source_order ordering ON ordering.event_id=first.event_id
 WHERE b.state='pending' AND (b.session_id,origin.session_id,origin.scope)=(sid,sid,scope_key)
 AND NOT EXISTS(SELECT FROM @schema@.memory_scoped_update_admissions correction
                WHERE correction.batch_id=b.batch_id)
 AND (SELECT count(*) FROM @schema@.memory_capture_batch_members m WHERE m.batch_id=b.batch_id) BETWEEN 2 AND 128
 AND NOT EXISTS(
   SELECT FROM @schema@.memory_capture_batch_members m
   JOIN @schema@.memory_raw_events e ON e.id=m.event_id
   LEFT JOIN @schema@.memory_capture_jobs j ON j.event_id=e.id
   WHERE m.batch_id=b.batch_id AND ((e.session_id,e.scope) IS DISTINCT FROM (sid,scope_key)
     OR e.metadata::jsonb->>'role' IS DISTINCT FROM 'user' OR e.source LIKE 'codex://%'
     OR j.status IS DISTINCT FROM 'waiting_origin' OR j.phase IS DISTINCT FROM 'extract'
     OR j.attempts IS DISTINCT FROM 0 OR j.lease_token IS NOT NULL OR j.lease_until IS NOT NULL))
 AND @schema@.private_capture_group_window(b.batch_id,seconds)
 ORDER BY ordering.intake_ordinal LIMIT 1 FOR UPDATE OF b SKIP LOCKED;
 IF NOT FOUND THEN RETURN; END IF;

 -- Recheck UPDATE reservation at the batch fence before changing any member.
 IF EXISTS(SELECT FROM @schema@.memory_scoped_update_admissions WHERE memory_scoped_update_admissions.batch_id=chosen)
 THEN RETURN; END IF;
 SELECT count(*) INTO member_count FROM @schema@.memory_capture_batch_members m WHERE m.batch_id=chosen;
 PERFORM 1 FROM @schema@.memory_capture_jobs j JOIN @schema@.memory_capture_batch_members m ON j.event_id=m.event_id
 WHERE m.batch_id=chosen ORDER BY m.ordinal FOR UPDATE OF j SKIP LOCKED;
 GET DIAGNOSTICS transitioned=ROW_COUNT;
 IF transitioned<>member_count THEN RAISE SQLSTATE 'PZ077'; END IF;
 UPDATE @schema@.memory_capture_jobs j SET status='waiting_model'
 FROM @schema@.memory_capture_batch_members m
 WHERE m.batch_id=chosen AND j.event_id=m.event_id AND j.status='waiting_origin'
   AND j.phase='extract' AND j.attempts=0 AND j.lease_token IS NULL AND j.lease_until IS NULL;
 GET DIAGNOSTICS transitioned=ROW_COUNT;
 IF transitioned<>member_count THEN RAISE SQLSTATE 'PZ077'; END IF;
 SELECT * INTO claimed FROM @schema@.claim_private_capture_group(chosen,seconds);
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ077'; END IF;
 INSERT INTO @schema@.memory_native_user_group_claims VALUES(chosen,claimed.token);
 RETURN QUERY SELECT chosen,claimed.events,claimed.token;
EXCEPTION WHEN SQLSTATE 'PZ077' THEN RETURN;
END $$;

CREATE FUNCTION @schema@.finish_native_user_group(batch_key text, owner_token text, plans jsonb)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE member_ids text[];
BEGIN
 IF inet_server_addr() IS NOT NULL OR '@stage@'<>'test' THEN RETURN false; END IF;
 SELECT array_agg(e.id ORDER BY m.ordinal) INTO member_ids
 FROM @schema@.memory_capture_batch_members m JOIN @schema@.memory_raw_events e ON e.id=m.event_id
 WHERE m.batch_id=batch_key
 HAVING count(*) BETWEEN 2 AND 128 AND bool_and(coalesce(e.metadata::jsonb->>'role'='user',false));
 IF member_ids IS NULL OR NOT EXISTS(
     SELECT FROM @schema@.memory_private_attributed_batches a WHERE a.batch_id=batch_key)
    OR EXISTS(SELECT FROM @schema@.memory_scoped_update_admissions a WHERE a.batch_id=batch_key)
 THEN RETURN false; END IF;
 IF NOT EXISTS(SELECT FROM @schema@.memory_native_user_group_claims claim
               WHERE (claim.batch_id,claim.owner_token)=(batch_key,finish_native_user_group.owner_token))
 THEN RETURN false; END IF;
 IF plans IS NOT NULL THEN
   IF NOT @schema@.publish_private_capture_group(batch_key,owner_token,plans,120) THEN RETURN false; END IF;
   DELETE FROM @schema@.memory_native_user_group_claims WHERE batch_id=batch_key;
   RETURN true;
 END IF;
 IF NOT @schema@.renew_private_capture_group(batch_key,owner_token,member_ids,120) THEN RETURN false; END IF;
 UPDATE @schema@.memory_capture_jobs SET status='failed',error='Native batch requires semantic review',
   lease_token=NULL,lease_until=NULL WHERE event_id=ANY(member_ids) AND lease_token=owner_token;
 UPDATE @schema@.memory_capture_batches SET state='blocked',error_code='batch_semantic_no_unsupported'
 WHERE batch_id=batch_key;
 DELETE FROM @schema@.memory_native_user_group_claims WHERE batch_id=batch_key;
 RETURN true;
END $$;
REVOKE ALL ON FUNCTION @schema@.claim_native_user_group(text,text,int),
 @schema@.finish_native_user_group(text,text,jsonb) FROM PUBLIC;

-- Exact source proof includes the typed annotations already carried by the raw event.
CREATE OR REPLACE FUNCTION @schema@.apply_capture_group_member(batch text,member text,owner_token text,
 fingerprint_wire text,payload_wire text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE src record; doc jsonb; expected_origin jsonb; basis jsonb; span jsonb; expires text;
 identity text; material text; quote text; pos1 int; pos2 int; proof_key text; stamp text;
 now_at timestamptz; cause_key text; meta jsonb; attributed boolean;
BEGIN
 IF owner_token IS NULL OR owner_token!~'^[0-9a-f]{32}$'
    OR fingerprint_wire IS NULL OR payload_wire IS NULL OR octet_length(fingerprint_wire)>5000000
    OR octet_length(payload_wire)>65000 OR NOT @schema@.locked_private_capture_authority(batch)
 THEN RETURN false; END IF;
 SELECT j.lease_until INTO expires FROM @schema@.memory_capture_batch_members m
  JOIN @schema@.memory_capture_jobs j ON j.event_id=m.event_id
  WHERE m.batch_id=batch AND m.event_id=member
  AND j.status='running' AND j.phase='extract' AND j.extracted_ids='[]' AND j.lease_token=owner_token
  AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals r WHERE r.queue_id='source' AND r.item_id=m.event_id)
  FOR UPDATE OF j;
 IF NOT FOUND OR expires IS NULL OR expires::timestamptz<=clock_timestamp() THEN RETURN false; END IF;
 attributed:=EXISTS(SELECT 1 FROM @schema@.memory_private_attributed_batches WHERE batch_id=batch);
 SELECT e.* INTO src FROM @schema@.memory_raw_events e WHERE e.id=member
  AND e.metadata::jsonb->>'capture_batch_id'=batch AND e.metadata::jsonb->>'message_id'=e.turn_id
  AND (
    (NOT attributed AND e.source NOT LIKE 'codex://%' AND e.metadata::jsonb=jsonb_build_object(
       'role','user','message_id',e.turn_id,'capture_batch_id',batch))
    OR (attributed AND e.metadata::jsonb->>'role' IN ('user','tool')
        AND (e.metadata::jsonb->>'role'<>'tool' OR (e.actor LIKE 'tool:_%' AND e.source NOT LIKE 'codex://%')))
  ) FOR SHARE OF e;
 IF NOT FOUND THEN RETURN false; END IF;
 meta:=src.metadata::jsonb;
 doc:=payload_wire::jsonb;
 identity:=doc->>'id'; material:=doc->>'text'; basis:=doc->'bases'->0; span:=basis->'span';
 IF identity IS NULL OR identity!~'^thought-[0-9a-f]{32}$' OR material IS NULL OR btrim(material)=''
  OR char_length(material)>6000 OR jsonb_typeof(span) IS DISTINCT FROM 'object'
  OR span->>'start' IS NULL OR span->>'start'!~'^[0-9]{1,7}$'
  OR span->>'end' IS NULL OR span->>'end'!~'^[0-9]{1,7}$' THEN RETURN false; END IF;
 pos1:=(span->>'start')::int; pos2:=(span->>'end')::int;
 IF pos2<=pos1 OR pos2>char_length(src.prompt) THEN RETURN false; END IF;
 quote:=substring(src.prompt FROM pos1+1 FOR pos2-pos1);
 IF meta->>'role'='tool' AND material<>quote THEN RETURN false; END IF;
 proof_key:=encode(sha256(convert_to(fingerprint_wire,'UTF8')),'hex');
 expected_origin:=jsonb_build_object('kind','source_interpretation','event_id',member,'actor',src.actor,
       'source',src.source,'session_id',src.session_id,'recorded_at',src.recorded_at,
       'role',meta->>'role','timezone',meta->>'timezone','source_message_at',meta->>'source_message_at',
       'source_message_clock_basis',meta->'source_message_clock_basis');
 IF meta ? 'source_context' THEN
   expected_origin:=expected_origin||jsonb_build_object('source_context',meta->'source_context');
 END IF;
 IF fingerprint_wire::jsonb IS DISTINCT FROM jsonb_build_object('source',to_jsonb(src),'span',span,'text',quote)
  OR doc IS DISTINCT FROM jsonb_build_object('id',identity,'version',1,'text',material,'question',NULL,
       'origin',expected_origin,'bases',jsonb_build_array(jsonb_build_object('event_id',member,
       'span',jsonb_build_object('start',pos1,'end',pos2),'meaning',quote,'content_hash',proof_key)),
       'metadata',jsonb_build_object('protocol','unified-thought-v1','verification','accepted'),'created_at',doc->>'created_at')
  OR doc->>'created_at' IS NULL
  OR (doc->>'created_at')::timestamptz NOT BETWEEN clock_timestamp()-interval '15 minutes' AND clock_timestamp()+interval '30 seconds'
 THEN RETURN false; END IF;
 INSERT INTO @schema@.memory_graph_write_identities VALUES(identity) ON CONFLICT DO NOTHING;
 PERFORM 1 FROM @schema@.memory_graph_write_identities WHERE thought_id=identity FOR UPDATE;
 IF expires::timestamptz<=clock_timestamp() OR EXISTS(
     SELECT 1 FROM @schema@.memory_thought_versions WHERE thought_id=identity)
 THEN RAISE SQLSTATE 'PZ018'; END IF;
 INSERT INTO @schema@.memory_thought_versions VALUES(identity,1,payload_wire,encode(sha256(convert_to(payload_wire,'UTF8')),'hex'));
 INSERT INTO @schema@.memory_thoughts VALUES(identity,1);
 INSERT INTO @schema@.memory_thought_fts VALUES(identity,material,'[]');
 INSERT INTO @schema@.memory_private_capture_thoughts VALUES(member,identity,1);
 now_at:=clock_timestamp();
 stamp:=to_char(now_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
 cause_key:=jsonb_build_array('published',identity,1)::text;
 INSERT INTO @schema@.memory_thought_work(thought_id,desired_version,status,available_at,action,desired_generation)
  VALUES(identity,1,'pending',now_at,'consolidate',1);
 INSERT INTO @schema@.memory_thought_work_causes VALUES(identity,cause_key,1,now_at);
 INSERT INTO @schema@.memory_thought_cause_sessions VALUES(identity,cause_key,src.session_id);
 UPDATE @schema@.memory_capture_jobs SET status='completed',phase='done',error=NULL,
  lease_token=NULL,lease_until=NULL,updated_at=stamp,available_at=stamp,extracted_ids=jsonb_build_array(identity)::text
  WHERE event_id=member AND lease_token=owner_token;
 IF NOT FOUND THEN RAISE EXCEPTION 'exact source receipt no longer owned'; END IF;
 RETURN true;
EXCEPTION WHEN SQLSTATE 'PZ018' THEN RETURN false;
END $$;
