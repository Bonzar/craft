CREATE FUNCTION @schema@.map_mixed_query_scope_pg44(wanted_session text,wanted_scope text)
RETURNS TABLE(event jsonb,ordinal bigint,thought text,proofs jsonb)
LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 WITH RECURSIVE raw_scope AS MATERIALIZED (
   SELECT e.*, o.intake_ordinal, j.status,j.phase,j.extracted_ids,j.updated_at,j.error,j.lease_token,j.lease_until,
     @schema@.mixed_query_source_excluded(e.source,e.actor,e.metadata::jsonb) AS excluded,
     p.thought_id,p.version,pos.position
   FROM @schema@.memory_raw_events e
   LEFT JOIN @schema@.memory_source_order o ON o.event_id=e.id
   LEFT JOIN @schema@.memory_capture_jobs j ON j.event_id=e.id
   LEFT JOIN @schema@.memory_private_capture_thoughts p ON p.event_id=e.id
   LEFT JOIN @schema@.memory_private_producer_positions pos ON pos.event_id=e.id AND pos.session_id=e.session_id
   WHERE (e.session_id,e.scope)=(wanted_session,wanted_scope)
   ORDER BY e.id COLLATE "C" LIMIT 17
 ), admitted AS MATERIALIZED (
   SELECT r.* FROM raw_scope r
   WHERE r.intake_ordinal IS NOT NULL AND r.status='completed' AND r.lease_token IS NULL AND r.lease_until IS NULL
     AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals x WHERE x.queue_id='source' AND x.item_id=r.id)
     AND ((NOT r.excluded AND r.phase='done' AND r.error IS NULL
       AND ((r.extracted_ids::jsonb='[]'::jsonb AND r.thought_id IS NULL)
          OR (r.thought_id IS NOT NULL AND r.extracted_ids::jsonb=jsonb_build_array(r.thought_id))))
       OR (r.excluded AND r.phase='excluded' AND r.thought_id IS NULL AND r.extracted_ids::jsonb='[]'::jsonb
           AND r.error LIKE 'codex-visible-dialogue-only-v1:%'))
 ), paths(event_id,identity,depth,seen) AS (
   SELECT r.id,r.thought_id,0,ARRAY[r.thought_id] FROM admitted r
   JOIN @schema@.memory_thought_versions starter ON (starter.thought_id,starter.version)=(r.thought_id,r.version)
   WHERE NOT r.excluded AND EXISTS(SELECT 1 FROM jsonb_array_elements(starter.payload::jsonb->'bases') x
                                   WHERE x->>'event_id'=r.id)
   UNION ALL
   SELECT chain.event_id,a.canonical_id,chain.depth+1,chain.seen||a.canonical_id
   FROM paths chain JOIN @schema@.memory_thought_aliases a ON a.alias_id=chain.identity
   WHERE chain.depth<16 AND NOT a.canonical_id=ANY(chain.seen)
 ), heads AS MATERIALIZED (
   SELECT p.event_id,h.id,v.version,v.payload FROM paths p
   JOIN @schema@.memory_thoughts h ON h.id=p.identity
   JOIN @schema@.memory_thought_versions v ON (v.thought_id,v.version)=(h.id,h.current_version)
   WHERE NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_aliases a WHERE a.alias_id=h.id)
   AND v.payload::jsonb->'metadata'->>'verification'='accepted'
   AND NOT (v.payload::jsonb->'metadata' ? 'selection_context')
   AND v.payload::jsonb->'origin'->>'session_id'=wanted_session
   AND (v.payload::jsonb->'origin'->>'event_id') IN(SELECT id FROM admitted WHERE NOT excluded)
   AND EXISTS(SELECT 1 FROM jsonb_array_elements(v.payload::jsonb->'bases') b WHERE b->>'event_id'=p.event_id)
   AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(v.payload::jsonb->'bases') b
       WHERE b->>'event_id' IS NULL OR (b->>'event_id') NOT IN (SELECT id FROM admitted WHERE NOT excluded))
 ), material AS MATERIALIZED (
   SELECT r.intake_ordinal,
     CASE WHEN r.excluded THEN jsonb_build_object('frontier_marker','excluded','fingerprint',
            encode(sha256(convert_to(jsonb_build_array(r.id,r.phase,r.updated_at)::text,'UTF8')),'hex'))
          ELSE jsonb_build_object('id',r.id,'session_id',r.session_id,'turn_id',r.turn_id,'prompt',r.prompt,
              'actor',r.actor,'source',r.source,'scope',r.scope,'recorded_at',r.recorded_at,'metadata',r.metadata,'position',r.position)
      END AS event,
     h.payload,
     coalesce((SELECT jsonb_agg(to_jsonb(c)) FROM @schema@.memory_thought_reuse_checks c
                  WHERE (c.thought_id,c.version)=(h.id,h.version)),'[]'::jsonb) AS proofs
   FROM admitted r LEFT JOIN heads h ON h.event_id=r.id
   WHERE r.thought_id IS NULL OR h.id IS NOT NULL
 )
 SELECT m.event,m.intake_ordinal,m.payload,m.proofs FROM material m
 WHERE (SELECT count(*) FROM raw_scope) BETWEEN 1 AND 16
   AND (SELECT count(*) FROM material)=(SELECT count(*) FROM raw_scope)
 UNION ALL
 SELECT jsonb_build_object('frontier_marker','empty'),0::bigint,NULL::text,'[]'::jsonb
 WHERE NOT EXISTS(SELECT 1 FROM raw_scope)
 ORDER BY 2
$$;


REVOKE ALL ON FUNCTION @schema@.map_mixed_query_scope_pg44(text,text) FROM PUBLIC;
CREATE OR REPLACE FUNCTION @schema@.map_mixed_query_scope(wanted_session text,wanted_scope text)
RETURNS TABLE(event jsonb,ordinal bigint,thought text,proofs jsonb)
LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
WITH raw AS MATERIALIZED (
  SELECT e.*,o.intake_ordinal,pos.position,j.status,j.phase,j.lease_token,j.lease_until,j.error,j.extracted_ids,
    p.thought_id root_id,u.thought_id mutation_id,u.prior_version,u.version mut_version,u.batch_id mut_batch,
    ir.delivery_seq,ir.stream_id,ad.epoch,b.batch_id admitted_batch
  FROM @schema@.memory_raw_events e LEFT JOIN @schema@.memory_source_order o ON o.event_id=e.id
  LEFT JOIN @schema@.memory_capture_jobs j ON j.event_id=e.id
  LEFT JOIN @schema@.memory_private_capture_thoughts p ON p.event_id=e.id
  LEFT JOIN @schema@.memory_current_capture_updates u ON u.event_id=e.id
  LEFT JOIN @schema@.memory_private_producer_positions pos ON pos.event_id=e.id AND pos.session_id=e.session_id
  LEFT JOIN @schema@.memory_ingest_receipts ir ON ir.event_id=e.id
  LEFT JOIN @schema@.memory_capture_batch_members bm ON bm.event_id=e.id
  LEFT JOIN @schema@.memory_capture_batches b ON b.batch_id=bm.batch_id AND b.stream_id=ir.stream_id AND b.state='completed'
  LEFT JOIN @schema@.memory_private_capture_admissions ad ON ad.batch_id=b.batch_id
  WHERE (e.session_id,e.scope)=(wanted_session,wanted_scope)
  ORDER BY e.id COLLATE "C" LIMIT 17
), mode AS MATERIALIZED (
 SELECT EXISTS(SELECT 1 FROM raw WHERE mutation_id IS NOT NULL) changed
), candidates AS MATERIALIZED (
 SELECT r.id event_id,m.id correction_id,h.id,v.version,v.payload
 FROM raw r JOIN @schema@.memory_thoughts h ON h.id=r.root_id
 JOIN @schema@.memory_thought_versions v ON (v.thought_id,v.version)=(h.id,h.current_version)
 JOIN @schema@.memory_thought_versions orig ON (orig.thought_id,orig.version)=(h.id,1)
 LEFT JOIN raw m ON m.mutation_id=h.id AND m.mut_version=v.version
 WHERE NOT EXISTS(SELECT 1 FROM @schema@.memory_thought_aliases x WHERE x.alias_id=h.id OR x.canonical_id=h.id)
 AND (v.payload::jsonb->'origin')=(orig.payload::jsonb->'origin')
 AND orig.payload::jsonb->'origin'->>'kind'='source_interpretation'
 AND orig.payload::jsonb->'origin'->>'event_id'=r.id
 AND orig.payload::jsonb->'origin'->>'session_id'=wanted_session
 AND coalesce(orig.payload::jsonb->'origin'->>'scope',r.scope)=wanted_scope
 AND orig.payload::jsonb->'origin'->>'actor'=r.actor
 AND orig.payload::jsonb->'origin'->>'source'=r.source
 AND orig.payload::jsonb->'bases'->0->>'event_id'=r.id
 AND v.payload::jsonb->'metadata'->>'verification'='accepted'
 AND v.content_hash=encode(sha256(convert_to(v.payload,'UTF8')),'hex')
 AND orig.content_hash=encode(sha256(convert_to(orig.payload,'UTF8')),'hex')
 AND NOT v.payload::jsonb->'metadata' ? 'selection_context'
 AND ((v.version=1 AND m.id IS NULL AND jsonb_array_length(v.payload::jsonb->'bases')=1)
      OR (v.version=2 AND m.prior_version=1 AND (m.actor,m.source,m.stream_id,m.epoch)=(r.actor,r.source,r.stream_id,r.epoch)
           AND r.delivery_seq<m.delivery_seq AND m.root_id IS NULL AND m.mut_batch=m.admitted_batch
           AND m.metadata::jsonb->>'role'='user' AND r.metadata::jsonb->>'role'='user'
           AND jsonb_array_length(v.payload::jsonb->'bases')=2
           AND v.payload::jsonb->'bases'->0->>'event_id'=m.id
           AND (v.payload::jsonb->'bases'->1->>'thought_id',v.payload::jsonb->'bases'->1->>'version')=(r.root_id,'1')
           AND (v.payload::jsonb->'bases'->0->'span'->>'start')::int BETWEEN 0 AND char_length(m.prompt)-1
           AND (v.payload::jsonb->'bases'->0->'span'->>'end')::int BETWEEN 1 AND char_length(m.prompt)
           AND v.payload::jsonb->'bases'->0->>'meaning'=substring(m.prompt
                FROM (v.payload::jsonb->'bases'->0->'span'->>'start')::int+1
                FOR (v.payload::jsonb->'bases'->0->'span'->>'end')::int-(v.payload::jsonb->'bases'->0->'span'->>'start')::int)))
), scoped AS MATERIALIZED (
 SELECT jsonb_build_object('id',r.id,'session_id',r.session_id,'turn_id',r.turn_id,'prompt',r.prompt,
  'actor',r.actor,'source',r.source,'scope',r.scope,'recorded_at',r.recorded_at,'metadata',r.metadata,'position',r.position) event,
  r.intake_ordinal,c.payload,coalesce((SELECT jsonb_agg(to_jsonb(q)) FROM @schema@.memory_thought_reuse_checks q
      WHERE (q.thought_id,q.version)=(c.id,c.version)),'[]'::jsonb) proofs
 FROM raw r LEFT JOIN candidates c ON c.event_id=r.id
 WHERE r.intake_ordinal IS NOT NULL AND r.status='completed' AND r.phase='done'
    AND r.lease_token IS NULL AND r.lease_until IS NULL AND r.error IS NULL
    AND NOT @schema@.mixed_query_source_excluded(r.source,r.actor,r.metadata::jsonb)
    AND NOT EXISTS(SELECT 1 FROM @schema@.memory_test_queue_removals x WHERE x.queue_id='source' AND x.item_id=r.id)
    AND ((c.id=r.root_id AND r.mutation_id IS NULL AND r.extracted_ids::jsonb=jsonb_build_array(r.root_id))
        OR (r.root_id IS NULL AND r.mutation_id IS NOT NULL AND r.extracted_ids::jsonb=jsonb_build_array(r.mutation_id)
            AND EXISTS(SELECT 1 FROM candidates basis WHERE basis.correction_id=r.id AND basis.id=r.mutation_id)))
)
SELECT prev.* FROM mode CROSS JOIN LATERAL @schema@.map_mixed_query_scope_pg44(wanted_session,wanted_scope) prev WHERE NOT mode.changed
UNION ALL
SELECT s.event,s.intake_ordinal,s.payload,s.proofs FROM scoped s,mode
 WHERE mode.changed AND (SELECT count(*) FROM raw) BETWEEN 1 AND 16
 AND (SELECT count(*) FROM scoped)=(SELECT count(*) FROM raw)
 ORDER BY 2
$$;
