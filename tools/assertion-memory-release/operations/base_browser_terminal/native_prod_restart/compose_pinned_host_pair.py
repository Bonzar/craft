"""Offline exact guard and hook transform requiring approved embedded adapters."""
import ast
from hashlib import sha256
from transform_settled_guard import transform_pinned_guard
OLD_HOOK_SHA='0b3f585ffc1668fe3627a967de66d21fb275271c1e891915466542b9a1445c5e'

def _name_set(tree):
    return {f.name for f in tree.body if type(f) is ast.FunctionDef}

def _embedded(source, pin, definitions):
    if type(source) is not bytes or sha256(source).hexdigest()!=pin or not source.endswith(b'\n'):
        raise ValueError('unreviewed embedded adapter')
    tree=ast.parse(source)
    if not set(definitions)<=_name_set(tree):
        raise ValueError('missing exact embedded adapter entrypoints')
    return source

def _find_function(tree,name):
    found=[f for f in tree.body if type(f) is ast.FunctionDef and f.name==name]
    if len(found)!=1: raise ValueError('changed protected source shape')
    return found[0]

def _append_before_main(source, helper):
    tree=ast.parse(source)
    matches=[]
    for node in tree.body:
        if isinstance(node,ast.If) and ast.dump(node.test)==ast.dump(
                ast.parse("__name__ == '__main__'",mode='eval').body):
            matches.append(node)
    if len(matches)!=1:
        raise ValueError('changed protected entrypoint order')
    lines=source.splitlines(keepends=True)
    at=matches[0].lineno-1
    result=b''.join(lines[:at])+b'\n'+helper+b'\n'+b''.join(lines[at:])
    compile(result,'protected Base candidate','exec',dont_inherit=True)
    return result

def _transform_hook(raw,expected):
    if type(raw) is not bytes or sha256(raw).hexdigest()!=expected:
        raise ValueError('unverified original PROD service hook')
    tree=ast.parse(raw)
    check=_find_function(tree,'check_live')
    classes=[x for x in tree.body if type(x) is ast.ClassDef and x.name=='Smoke']
    if len(classes)!=1:
        raise ValueError('unexpected original Smoke class')
    smoke=_find_function(classes[0],'run')
    mcp=[n for n in smoke.body if n.end_lineno==165]
    browser=[n for n in smoke.body if n.lineno==166]
    if (check.lineno!=309 or smoke.lineno!=155 or len(mcp)!=1 or len(browser)!=1
            or not smoke.args.args or smoke.args.args[0].arg!='self'
            or smoke.body.index(browser[0])!=smoke.body.index(mcp[0])+1):
        raise ValueError('unexpected exact old application proof boundary')
    # Locate digest-pinned legacy resource checks, not just candidate words.
    roles=[n for n in ast.walk(check) if isinstance(n,ast.Tuple)
           and [el.value if isinstance(el,ast.Constant) else None for el in n.elts]==['mcp','graph']]
    distinct=ast.dump(ast.parse('pids[0]!=pids[1]',mode='eval').body)
    checks=[n for n in check.body if (isinstance(n,ast.Expr) and isinstance(n.value,ast.Call)
            and isinstance(n.value.func,ast.Name) and n.value.func.id=='need'
            and len(n.value.args)==2 and not n.value.keywords
            and ast.dump(n.value.args[0])==distinct
            and isinstance(n.value.args[1],ast.Constant) and type(n.value.args[1].value) is str)]
    if len(roles)!=1 or len(checks)!=1:
        raise ValueError('unexpected legacy owner listener proof')
    role, require=roles[0],checks[0]
    if (role.lineno!=316 or require.lineno!=330
            or role.lineno!=role.end_lineno or require.lineno!=require.end_lineno):
        raise ValueError('unexpected multiline listener proof')
    # Preserve ordinary private MCP proof. The native branch must perform
    # its own positive owner read proof, not skip post-restart validation.
    # The old owner smoke remains byte-for-byte when the profile is absent.
    additions={
        166:b'        if _base_browser_sidecar_enabled():\n            return _base_browser_sidecar_smoke(self, graph_password)\n',
        check.body[0].lineno:
             b'    native_graph = _base_browser_sidecar_enabled(release)\n',
    }
    lines=[]
    for number,line in enumerate(raw.splitlines(keepends=True),1):
        lines.append(additions.get(number,b''))
        if number==role.lineno:
            line=line[:role.col_offset]+b"(('mcp',) if native_graph else ('mcp','graph'))"+line[role.end_col_offset:]
        if number==require.lineno:
            line=(b'    if native_graph:\n'
                  b'        _base_browser_sidecar_check_listener(ss, pids[0])\n'
                  b'    else:\n'+b'    '+line)
        lines.append(line)
    return b''.join(lines)

def compose(*, raw_guard, raw_hook, guard_adapter, guard_adapter_pin, hook_adapter, hook_adapter_pin):
    guard_helpers=_embedded(guard_adapter,guard_adapter_pin,('_base_browser_restart_selected',))
    hook_helpers=_embedded(hook_adapter,hook_adapter_pin,('_base_browser_sidecar_enabled',
                                                         '_base_browser_sidecar_check_listener',
                                                         '_base_browser_sidecar_smoke'))
    guard=_append_before_main(transform_pinned_guard(raw_guard),guard_helpers)
    hook=_append_before_main(_transform_hook(raw_hook,OLD_HOOK_SHA),hook_helpers)
    return guard,hook
