"""Read only exact candidate inputs; print a bounded compile/shape receipt."""
import argparse
import ast
import hashlib
import json
from pathlib import Path

from compose_pinned_host_pair import OLD_HOOK_SHA, compose
from transform_settled_guard import LIVE_GUARD_SHA

MAX=512*1024
HELPERS=(
    ('exact_guard_adapter.py','afe9ffe379920fa03f97b56c4de1af29b6a90bd157237ba1a7b2a6f3e22a2cfd'),
    ('exact_hook_adapter.py','e30ca2f83197b7cd2fd1988eae468d5ece20e38e6d5b7e5b12dff40ab1e318c0'),
)
ROOT=Path(__file__).resolve().parent


def digest(data):
    return hashlib.sha256(data).hexdigest()


def bounded(path):
    with Path(path).open('rb') as stream:
        data=stream.read(MAX+1)
    if not 0<len(data)<=MAX:
        raise ValueError('input read or length mismatch')
    return data


def resolve(tree,name):
    found=[n for n in tree.body if type(n) is ast.FunctionDef and n.name==name]
    if len(found)!=1:
        raise ValueError('missing exact installed function')
    return found[0]


def shape(guard,hook):
    g,h=ast.parse(guard),ast.parse(hook)
    settled=resolve(g,'verify_settled')
    start=resolve(h,'start_services')
    run=resolve(h,'run')
    names=lambda n:{v.id for v in ast.walk(n) if isinstance(v,ast.Name)}
    literals=lambda n:{v.value for v in ast.walk(n) if isinstance(v,ast.Constant) and isinstance(v.value,str)}
    # Structural observations only: no code, names outside the reviewed
    # allowlist, runtime state or claims about authorization/health.
    return {
        'verify_settled_references_new_units':'NEW' in names(settled),
        'verify_settled_references_old_units':'OLD' in names(settled),
        'hook_start_mentions_restore':'restore' in literals(start),
        'hook_start_mentions_settled_restart':'receiver-restart-after-settlement' in literals(start),
        'hook_run_references_start_services':'start_services' in names(run),
        'hook_run_references_check_live':'check_live' in names(run),
    }


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('guard_input')
    p.add_argument('hook_input')
    args=p.parse_args()
    stage='read_pinned_sources'
    try:
        guard,hook=bounded(args.guard_input),bounded(args.hook_input)
        if (digest(guard),digest(hook))!=(LIVE_GUARD_SHA,OLD_HOOK_SHA):
            raise ValueError('input source mismatch')
        stage='structural_rollback_review'
        evidence=shape(guard,hook)
        stage='exact_candidate_compose'
        (guard_helper,guard_pin),(hook_helper,hook_pin)=HELPERS
        new_guard,new_hook=compose(raw_guard=guard,raw_hook=hook,
            guard_adapter=bounded(ROOT/guard_helper),guard_adapter_pin=guard_pin,
            hook_adapter=bounded(ROOT/hook_helper),hook_adapter_pin=hook_pin)
        print(json.dumps({'status':'compiled_offline','candidate_guard_sha256':digest(new_guard),
              'candidate_hook_sha256':digest(new_hook),'facts':evidence},sort_keys=True))
    except (ValueError,OSError,SyntaxError,UnicodeError):
        print(json.dumps({'status':'refused','stage':stage},sort_keys=True))
        raise SystemExit(1)


if __name__=='__main__':
    main()
