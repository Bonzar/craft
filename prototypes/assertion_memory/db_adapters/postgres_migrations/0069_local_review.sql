-- Scoped native attributed candidate: ordinary read only before exact claim.
CREATE FUNCTION @schema@.next_current_attributed_session(wanted_session text,wanted_scope text)
RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT b.batch_id FROM @schema@.memory_capture_batches b
 JOIN @schema@.memory_capture_batch_members m USING(batch_id)
 JOIN @schema@.memory_raw_events e ON e.id=m.event_id
 JOIN @schema@.memory_capture_jobs j ON j.event_id=e.id
 JOIN @schema@.memory_source_order o ON o.event_id=e.id
 JOIN @schema@.memory_private_attributed_batches a USING(batch_id)
 WHERE b.session_id=wanted_session AND e.scope=wanted_scope AND m.ordinal=0
 AND b.state='pending' AND j.status='waiting_model' AND j.attempts=0
 AND b.session_id=e.session_id AND j.available_at::timestamptz<=statement_timestamp()
 AND @schema@.private_attribution_window_allowed(b.batch_id,false)
 ORDER BY o.intake_ordinal,b.batch_id COLLATE "C" LIMIT 1
$$;
REVOKE ALL ON FUNCTION @schema@.next_current_attributed_session(text,text) FROM PUBLIC;

CREATE FUNCTION @schema@.scoped_attributed_terminal_receipt(batch_key text,wanted_session text,wanted_scope text)
RETURNS TABLE(event_id text,actor text,role text,state text,thought_count int)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF NOT @schema@.current_attributed_group_scope(batch_key) THEN RETURN; END IF;
 RETURN QUERY SELECT e.id,e.actor,e.metadata::jsonb->>'role',j.status,jsonb_array_length(j.extracted_ids::jsonb)
 FROM @schema@.memory_capture_batches b JOIN @schema@.memory_capture_batch_members m USING(batch_id)
 JOIN @schema@.memory_raw_events e ON e.id=m.event_id JOIN @schema@.memory_capture_jobs j ON j.event_id=e.id
 WHERE b.batch_id=batch_key AND b.session_id=wanted_session AND e.scope=wanted_scope AND b.state='completed'
 ORDER BY m.ordinal;
END $$;
REVOKE ALL ON FUNCTION @schema@.scoped_attributed_terminal_receipt(text,text,text) FROM PUBLIC;
