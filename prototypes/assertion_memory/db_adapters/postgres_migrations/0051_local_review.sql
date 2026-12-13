-- Disposable hot-path index, no runtime grants and no change to old ledger.
CREATE INDEX pg51_ingest_noncompleted_stream ON @schema@.memory_capture_batches(stream_id)
 WHERE state IS DISTINCT FROM 'completed';
