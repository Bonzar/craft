"""Eval supervision only: stall on lack of progress, rather than total queue wait."""
import asyncio
from time import monotonic


def bind(queue_state, dispatch_source_worker, require):
    async def drain(config, repo, work, event_id, timeout):
        deadline = monotonic() + timeout
        lanes_to_complete = ('query', 'maintenance', 'pair_review')
        best_done = (-1,) * len(lanes_to_complete)
        while True:
            # One source/maintenance pass still has its own stall/process cap.
            remaining = deadline - monotonic()
            require(remaining > 0, 'eval stalled before worker dispatch')
            await asyncio.to_thread(dispatch_source_worker, config, repo, work, remaining)
            while True:
                source, lanes = queue_state(config.db, event_id)
                if source[0] != 'completed' or source[1] != 'done':
                    raise RuntimeError(f'raw source did not complete: status={source[0]}, '
                                       f'phase={source[1]}, receipt={source[2]}')
                for name in lanes_to_complete:
                    require(not lanes[name].get('failed'), f'{name} work failed: {lanes}')
                done = tuple(lanes[k].get('completed', 0) for k in lanes_to_complete)
                if any(current > best for current, best in zip(done, best_done, strict=True)):
                    best_done = tuple(max(current, best) for current, best in zip(done, best_done, strict=True))
                    deadline = monotonic() + timeout
                require(monotonic() < deadline, f'eval stalled without completions: {lanes}')
                if not any(lanes['query'].get(k, 0) for k in ('queued', 'running')):
                    break
                await asyncio.sleep(.2)
            if not any(lanes[lane].get(k, 0) for lane in ('maintenance', 'pair_review')
                       for k in ('pending', 'running')):
                return lanes
            await asyncio.sleep(.2)
    return drain
