-- Authoritative exact-version ledgers, no runtime write privileges.
CREATE TABLE @schema@.memory_thought_links(
 id text PRIMARY KEY,source_id text NOT NULL,source_version int NOT NULL,
 target_id text NOT NULL,target_version int NOT NULL,payload text NOT NULL,
 FOREIGN KEY(source_id,source_version) REFERENCES @schema@.memory_thought_versions(thought_id,version),
 FOREIGN KEY(target_id,target_version) REFERENCES @schema@.memory_thought_versions(thought_id,version),
 CHECK ((payload::jsonb->>'id' = id AND payload::jsonb->>'source_id' = source_id
 AND (payload::jsonb->>'source_version')::int = source_version
 AND payload::jsonb->>'target_id' = target_id
 AND (payload::jsonb->>'target_version')::int = target_version) IS TRUE)
);
CREATE INDEX ON @schema@.memory_thought_links(source_id,source_version);
CREATE INDEX ON @schema@.memory_thought_links(target_id,target_version);
CREATE TABLE @schema@.memory_thought_repeat_sources(
 thought_id text NOT NULL,thought_version int NOT NULL,event_id text NOT NULL,
 span_start int NOT NULL,span_end int NOT NULL,basis text NOT NULL,
 PRIMARY KEY(thought_id,thought_version,event_id,span_start,span_end),
 FOREIGN KEY(thought_id,thought_version) REFERENCES @schema@.memory_thought_versions(thought_id,version),
 FOREIGN KEY(event_id) REFERENCES @schema@.memory_raw_events(id),
 CHECK(span_start>=0 AND span_end>span_start),
 CHECK ((basis::jsonb->>'event_id'=event_id
 AND (basis::jsonb#>>'{span,start}')::int=span_start
 AND (basis::jsonb#>>'{span,end}')::int=span_end) IS TRUE)
);
