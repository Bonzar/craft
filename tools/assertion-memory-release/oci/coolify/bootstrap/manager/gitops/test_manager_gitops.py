"""Offline timeout precision and no-retry contract for the manager."""
import io
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

# Match the manager Docker image's packaging of these sibling modules.
sys.path.insert(0, str(Path(__file__).resolve().parents[4]/'portainer-gitops'))
import manager_gitops as manager

class ManagerGitOpsTimeoutTest(unittest.TestCase):
    def test_only_stack_repository_creation_waits_for_git_clone(self):
        requests = [
            ('GET','/gitops/sources?type=git',45),
            ('POST','/gitops/sources/git',45),
            ('PUT','/gitops/sources/git/1',45),
            ('POST','/stacks/create/standalone/repository?endpointId=1',900),
            ('GET','/stacks/create/standalone/repository?endpointId=1',45),
            ('POST','/stacks/create/standalone/repository-shadow?endpointId=1',45),
            ('GET','/stacks/1',45),
        ]
        expected = [('POST','/auth',45),*requests]
        seen = []
        def connect(host,port,*,context,timeout):
            method,path,wanted=expected[len(seen)]
            self.assertEqual((host,port,timeout),('portainer.craft.internal',9443,wanted))
            seen.append(timeout)
            conn=MagicMock()
            def request(got_method,got_path,**kwargs):
                self.assertEqual((got_method,got_path),(method,'/api'+path))
                self.assertEqual(kwargs['headers'].get('Authorization'),
                                 None if path=='/auth' else 'Bearer synthetic.token-000')
                # http.client forwards the same timeout to the direct socket.
                conn._create_connection((host,port),timeout,None)
            conn.request.side_effect=request
            conn.getresponse.return_value.status=200
            conn.getresponse.return_value.read.return_value=json.dumps(
                {'jwt':'synthetic.token-000'} if path=='/auth' else {'ok':True}).encode()
            return conn
        def configure(call, profiles):
            for method,path,_ in requests:
                self.assertEqual(call(method,path),{'ok':True})
            return {'ok':True}
        with patch.object(manager.http.client,'HTTPSConnection',side_effect=connect), \
             patch.object(manager.ssl,'create_default_context'), \
             patch.object(manager.socket,'create_connection') as dial, \
             patch.object(manager,'configure',side_effect=configure), redirect_stdout(io.StringIO()):
            manager.invoke({'admin_password':'synthetic-do-not-log','test':{}},'/ca')
        self.assertEqual(seen,[item[2] for item in expected])
        self.assertEqual([c.args for c in dial.call_args_list],
                         [(('127.0.0.1',9443),item[2],None) for item in expected])

    def test_timed_out_post_is_not_retried_and_connection_is_closed(self):
        auth=MagicMock()
        auth.getresponse.return_value.status=200
        auth.getresponse.return_value.read.return_value=b'{"jwt":"synthetic.token-000"}'
        clone=MagicMock()
        clone.getresponse.side_effect=TimeoutError
        with patch.object(manager.http.client,'HTTPSConnection',side_effect=[auth,clone]) as connect, \
             patch.object(manager.ssl,'create_default_context'), \
             patch.object(manager,'configure',side_effect=lambda call,test:call(
                 'POST','/stacks/create/standalone/repository?endpointId=1')):
            with self.assertRaises(TimeoutError):
                manager.invoke({'admin_password':'synthetic-do-not-log','test':{}},'/ca')
        self.assertEqual(connect.call_count,2)
        self.assertEqual(connect.call_args.kwargs['timeout'],900)
        auth.close.assert_called_once()
        clone.close.assert_called_once()

if __name__=='__main__':
    unittest.main()
