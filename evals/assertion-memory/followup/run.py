"""Domain-independent follow-up prompt eval. Runs the production cycle, without a DB."""
import argparse
from contextlib import contextmanager
import json
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from prototypes.assertion_memory.frozen_application_cycle import FrozenApplicationCycle
from prototypes.assertion_memory.frozen_craft_runner import NativeSession, OPTS, StdioTransport, serve_cycle


def load(path):
    cases = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if not cases or len({c['id'] for c in cases}) != len(cases):
        raise ValueError('Empty or duplicate case IDs')
    for c in cases:
        if set(c) != {'id', 'thought', 'expect', 'forbid'} or not c['thought'].strip() or not c['expect']:
            raise ValueError(f"Invalid or empty fixture: {c['id']}")
        for group in c['expect'] + c['forbid']:
            if type(group) is not list or not group or not all(isinstance(p, str) and p for p in group):
                raise ValueError(f"Invalid matcher: {c['id']}")
            for pattern in group:
                re.compile(pattern)
    return cases


def grade(case, results):
    questions = [item['question'] for item in results]
    matches = lambda group, q: all(re.search(p, q, re.IGNORECASE) for p in group)
    missing = [group for group in case['expect'] if not any(matches(group, q) for q in questions)]
    forbidden = [q for q in questions if any(matches(group, q) for group in case['forbid'])]
    return missing, forbidden


RETAIL_PAIR = ('retail-open', 'retail-resolved')


def retail_pair_matches(cases, output):
    """Require the A4 delivery question in both turns to bind to the same order."""
    for key in RETAIL_PAIR:
        groups = cases[key]['expect']
        candidates = (item for item in output[key] if any(
            all(re.search(p, item['question'], re.IGNORECASE) for p in group) for group in groups))
        if not any(re.search(r'лист', row['question'] + ' ' + row['basis'], re.IGNORECASE)
                   and re.search(r'компус', row['question'] + ' ' + row['basis'], re.IGNORECASE)
                   for row in candidates):
            return False
    return True


def validate_regressions(cases):
    if not all(key in cases for key in RETAIL_PAIR):
        return
    q = {'question': 'Когда ожидается поставка бумаги А4 от «Листа» для «Компуса»?',
         'basis': 'заказать ещё 30 пачек бумаги А4 у «Листа»'}
    reason = {'question': 'Почему в резерв оставили именно семь пачек?', 'basis': 'семь пачек'}
    unrelated = {'question': 'Когда ожидается поставка бумаги А4 от «Клёна» для «Компуса»?',
                 'basis': 'бумаги А4 от «Клёна»'}
    if grade(cases['retail-open'], [q]) != ([], []):
        raise ValueError('Grounded delivery question must pass')
    if not grade(cases['retail-open'], [q, reason])[1]:
        raise ValueError('Unsupported reserve rationale must fail')
    if not retail_pair_matches(cases, dict.fromkeys(RETAIL_PAIR, [q])):
        raise ValueError('Same-order pair must pass')
    if retail_pair_matches(cases, {'retail-open': [q], 'retail-resolved': [unrelated]}):
        raise ValueError('Unrelated supplier must fail the pair check')


def configured_local_cycle(binary, work, stats):
    """Use the existing local authorization unchanged; no database or agent tools."""
    options = {**OPTS, 'mcp_servers': '{}', 'model': '"gpt-6.2-sol"',
               'sqlite_home': json.dumps(str(work)), 'log_dir': json.dumps(str(work)),
               'history.persistence': '"none"'}
    command = [str(binary), 'app-server', '--listen', 'stdio://']
    for key, value in options.items():
        command += ['-c', f'{key}={value}']

    @contextmanager
    def opened(role):
        wire = StdioTransport(command, allow_spawn=True)
        wire.deadline = monotonic() + 90
        wire.process = subprocess.Popen(command, cwd=work, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        start_new_session=True, bufsize=0)
        try:
            os.set_blocking(wire.process.stdout.fileno(), False)
            os.set_blocking(wire.process.stdin.fileno(), False)
            wire.call('initialize', {'clientInfo': {'name': 'craft-followup-eval', 'version': '1'},
                                     'capabilities': {'experimentalApi': True}})
            wire.notify('initialized', {})
            opened_thread = wire.call('thread/start', {
                'model': 'gpt-6.2-sol', 'ephemeral': True, 'sandbox': 'read-only',
                'approvalPolicy': 'never', 'environments': [], 'cwd': str(work)})
            thread = opened_thread['thread']
            sandbox = opened_thread.get('sandbox', {})
            if (opened_thread.get('model') != 'gpt-6.2-sol' or thread.get('ephemeral') is not True
                    or sandbox.get('type') != 'readOnly' or sandbox.get('networkAccess') is not False
                    or opened_thread.get('approvalPolicy') != 'never'):
                raise RuntimeError('Local App Server did not confirm the requested model and read-only scope')
            mcp = wire.call('mcpServerStatus/list', {
                'threadId': thread['id'], 'limit': 1, 'detail': 'toolsAndAuthOnly'})
            if mcp.get('data') != [] or mcp.get('nextCursor') is not None:
                raise RuntimeError('Local eval requires an empty MCP registry')
            stats['turn_ids'][thread['id']] = []
            yield NativeSession(wire, thread['id'], stats, role)
        finally:
            wire.close()

    return FrozenApplicationCycle(lambda: opened('generator'), lambda: opened('reviewer'))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--fixtures', type=Path, default=Path(__file__).with_name('cases.jsonl'))
    p.add_argument('--validate-fixtures', action='store_true')
    p.add_argument('--codex', type=Path)
    p.add_argument('--approved-clean-codex-home', type=Path)
    p.add_argument('--stock-catalog', type=Path)
    p.add_argument('--configured-local', action='store_true')
    p.add_argument('--repeat', type=int, default=1)
    p.add_argument('--case', action='append', default=[])
    args = p.parse_args()
    cases = load(args.fixtures)
    if args.case:
        cases = [c for c in cases if c['id'] in args.case]
        if len(cases) != len(set(args.case)):
            p.error('unknown case ID')
    cases_by_id = {c['id']: c for c in cases}
    if args.validate_fixtures:
        validate_regressions(cases_by_id)
        for c in cases:
            missing, forbidden = grade(c, [])
            if not missing or forbidden:
                raise ValueError(f"Empty response must fail case {c['id']}")
        print(f'{len(cases)} fixtures validated; no model calls')
        return 0
    if not args.codex or args.repeat < 1:
        p.error('live eval requires a binary and a positive repeat count')
    if args.configured_local:
        if args.stock_catalog or args.approved_clean_codex_home:
            p.error('configured-local uses the existing runtime; do not pass a profile or catalog')
    elif not (args.approved_clean_codex_home and args.stock_catalog):
        p.error('stock eval requires the existing approved clean profile and pinned catalog')
    binary = args.codex.resolve(strict=True)
    failures = 0
    for iteration in range(1, args.repeat + 1):
        output = {}
        for c in cases:
            started = monotonic()
            stats = {'operations': [], 'turn_ids': {}, 'tool_results': []}
            try:
                with TemporaryDirectory(prefix='craft-followup-eval-') as work:
                    if args.configured_local:
                        cycle_factory = configured_local_cycle(binary, Path(work), stats)
                    else:
                        cycle_factory = serve_cycle(binary, args.approved_clean_codex_home.resolve(strict=True),
                                                   Path(work), stats, stock_catalog=args.stock_catalog)
                    with cycle_factory as cycle:
                        groups = cycle.followup_questions([c['thought']])
                    if stats['tool_results']:
                        raise RuntimeError('Follow-up eval must not request tools')
                result = groups[0]['questions']
                output[c['id']] = result
                missing, forbidden = grade(c, result)
                verdict = {'ok': not (missing or forbidden), 'missing': missing,
                           'unexpected': forbidden, 'questions': result}
            except Exception as e:
                verdict = {'ok': False, 'error': f'{type(e).__name__}: {e}'}
            failures += not verdict['ok']
            print(json.dumps({'case': c['id'], 'iteration': iteration,
                              'seconds': round(monotonic() - started, 2), **verdict}, ensure_ascii=False), flush=True)
        if all(key in cases_by_id for key in RETAIL_PAIR):
            same_order = all(key in output for key in RETAIL_PAIR) and retail_pair_matches(cases_by_id, output)
            print(json.dumps({'case': 'retail-same-order-pair', 'iteration': iteration,
                              'ok': same_order}), flush=True)
            failures += not same_order
    return bool(failures)


if __name__ == '__main__':
    raise SystemExit(main())
