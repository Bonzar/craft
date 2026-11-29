"""Opt-in disposable Base smoke with an unmodified Codex app-server.

Use an independently admitted, clean and already authorized CODEX_HOME. This
runner never enrolls, reads credentials, copies credentials or changes config.
"""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import tomllib
import time

from .frozen_application_cycle import FrozenApplicationCycle
from .frozen_single_source import FrozenSingleSource
from .model import ModelError
from .queue import CaptureQueue
from .storage import MemoryStore
from .thought_engine import ThoughtEngine
from .thought_store import ThoughtStore
from .thought_worker import ThoughtWorker
from .turn_source.capture_repair import Session
from .turn_source.transport import StdioTransport

PROFILE = {'features': {'shell_tool':False, 'hooks':False, 'plugins':False, 'apps':False}}
OPTS = {
    'web_search':'"disabled"', 'project_doc_max_bytes':'0',
    'check_for_update_on_startup':'false','skills.include_instructions':'false',
    **{f'features.{key}':'false' for key in (
        'shell_tool','hooks','plugins','apps','unified_exec','multi_agent','multi_agent_v2',
        'view_image','goals','image_generation','default_mode_request_user_input','remote_plugin',
        'skill_search','skill_mcp_dependency_install')},
}
SCHEMA = dict(type='object', additionalProperties=True)
QUALIFIED_BINARY_SHA256 = 'b8c20a7af7f4608bd02dea61981fa42de10e49101ae19bfa9bff1ed6bc400ec0'


def verify_profile(home):
    path = home / 'config.toml'
    if not path.is_symlink() and (not path.exists() or tomllib.loads(path.read_text()) in ({}, PROFILE)):
        return
    raise ModelError('smoke requires an independently approved clean profile; existing configuration was not modified')


class NativeSession:
    def __init__(self, wire, thread, stats, role):
        self.wire, self.thread, self.stats, self.role = wire, thread, stats, role

    def turn(self, request, *, tools, dispatch):
        original = self.wire._notification
        def notification(message):
            if 'id' not in message:
                return original(message)
            if message.get('method') != 'item/tool/call':
                # No authorization, human input or builtin callbacks available.
                return original(message)
            params = message['params']
            if params.get('threadId') != self.thread or params.get('namespace') is not None:
                raise ModelError('dynamic request escaped the admitted scope')
            result = dispatch({'jsonrpc':'2.0','id':message['id'],'method':'tools/call',
                               'params':{'name':params.get('tool'),'arguments':params.get('arguments')}})
            success = self.role == 'generator' and 'result' in result
            self.stats['tool_results'].append(success)
            self.wire._send({'jsonrpc':'2.0','id':message['id'],'result':{
                'success':success,'contentItems':[{'type':'inputText','text':
                    result['result']['content'][0]['text'] if success else 'Tool not available'}]}})
            return None
        self.wire._notification = notification
        try:
            session = Session(self.wire, None, ())
            session.process = self.wire.process
            session.thread_id = self.thread
            session.turn_ids = self.stats['turn_ids'][self.thread]
            self.stats['operations'].append((self.role,request['operation']))
            return json.loads(session.turn(request, SCHEMA))
        finally:
            self.wire._notification = original


def serve_cycle(binary, home, cwd, stats):
    @contextmanager
    def open_session(role):
        verify_profile(home)
        command=[str(binary),'app-server','--strict-config','--listen','stdio://']
        for key,value in OPTS.items():
            command+=['-c',f'{key}={value}']
        wire=StdioTransport(command,allow_spawn=True)
        wire.deadline=time.monotonic()+300
        # Do not inherit ambient provider/exec/plugin overrides.
        wire.process=subprocess.Popen(command,cwd=cwd,
            env={'CODEX_HOME':str(home),'HOME':str(cwd),'PATH':'/usr/local/bin:/usr/bin:/bin','LANG':'C.UTF-8'},
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,start_new_session=True,bufsize=0)
        try:
            os.set_blocking(wire.process.stdout.fileno(),False)
            os.set_blocking(wire.process.stdin.fileno(),False)
            wire.call('initialize',{'clientInfo':{'name':'base-frozen-smoke','version':'1'},
                 'capabilities':{'experimentalApi':True}})
            wire.notify('initialized',{})
            params={'ephemeral':True,'sandbox':'read-only','approvalPolicy':'never',
                    'environments':[],'cwd':str(cwd)}
            if role=='generator':
                params['dynamicTools']=[{'type':'function','name':'frozen_capture',
                    'description':'Read the original frozen source.',
                    'inputSchema':{'type':'object','properties':{},'additionalProperties':False}}]
            started=wire.call('thread/start',params)
            thread=started['thread']['id']
            sandbox=started.get('sandbox',{})
            if (started['thread'].get('ephemeral') is not True or sandbox.get('type')!='readOnly'
                or sandbox.get('networkAccess') is not False or thread in stats['turn_ids']):
                raise ModelError('native app-server did not confirm the expected scope')
            stats['turn_ids'][thread]=[]
            yield NativeSession(wire,thread,stats,role)
        finally:
            wire.close()
    return FrozenApplicationCycle(lambda:open_session('generator'),lambda:open_session('reviewer'))


def run(binary, home):
    fixture=('The fictional community print shop moved Saturday pickup to the west entrance. '
             'Pickup details: https://example.invalid/fixture/pickup.')
    stats={'tool_results':[],'operations':[],'turn_ids':{}}
    with tempfile.TemporaryDirectory(prefix='frozen-base-craft-') as temp:
        cwd=Path(temp)/'work'; cwd.mkdir()
        def no_fallback(_):
            raise ModelError('legacy inference is not admitted')
        with MemoryStore(Path(temp)/'fixture.sqlite') as db:
            queue=CaptureQueue(db); store=ThoughtStore(db)
            with db.transaction(write=True) as c: queue._scheduler_schema(c)
            queue.capture_event('fictional-session','fixture',fixture,source='fixture')
            worker=ThoughtWorker(queue,ThoughtEngine(store,no_fallback),lane='source',
                source_extractor_factory=lambda engine:FrozenSingleSource(engine,
                    lambda:serve_cycle(binary,home,cwd,stats)))
            result=worker.run_once()
            verdict={'completed':result.status=='completed','published':len(store.list_thoughts()),
                     'generator_turns':len(next(iter(stats['turn_ids'].values()),())),
                     'reviewer_sessions':max(0,len(stats['turn_ids'])-1),'operations':stats['operations'],
                     'tool_results':stats['tool_results']}
            print(json.dumps(verdict))
            # Merely accepting on first review isn't proof of repair continuity.
            return 0 if verdict['completed'] and verdict['published'] and verdict['generator_turns']>1 else 2


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--codex',type=Path,required=True)
    parser.add_argument('--approved-clean-codex-home',type=Path,required=True)
    args=parser.parse_args()
    binary = args.codex.resolve(strict=True)
    with binary.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != QUALIFIED_BINARY_SHA256:
            parser.error('native binary not qualified by the capability canary')
    home = args.approved_clean_codex_home.resolve(strict=True)
    if not home.is_dir():
        parser.error('expected an approved profile directory')
    return run(binary, home)


if __name__=='__main__':
    raise SystemExit(main())
