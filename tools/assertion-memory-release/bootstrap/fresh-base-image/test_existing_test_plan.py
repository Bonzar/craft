from dataclasses import replace
import unittest
from plan_existing_test import (
    AUTHORITY, DATABASE, GRAPH, MCP, ORIGIN, OWNER_STATE, PORTABLE, ROOT,
    Baseline, Listener, plan_transition, prove_unified,
)

class ExistingTestPlan(unittest.TestCase):
    def test_wrong_baseline_refuses_before_a_plan_and_exact_successor_keeps_db(self):
        active=ROOT/'releases'/('a'*40+'-'+'b'*64)
        old=Baseline(active,(4,5),(Listener(8891,GRAPH,10,active),Listener(8893,MCP,11,active)),
                     (1,2),(1,3),False)
        config=dict(stage='test',state_directory=str(DATABASE.parent),public_origin=ORIGIN,
                    browser_port=8891,private_port=8893,service={},
                    private_operations=dict(release_root=str(ROOT),authority_directory=str(AUTHORITY),
                    database_path=str(DATABASE),owner_state_directory=str(OWNER_STATE)))
        actions=[]
        for drift in (replace(old,db_identity=(1,99)),replace(old,pid_starttimes=(4,11)),
                      replace(old,pending_activation=True)):
            with self.assertRaisesRegex(ValueError,'baseline'):
                actions.extend(plan_transition(expected=old,observed=drift,current_lock=(1,2),runtime=config))
        self.assertEqual(actions,[])
        with self.assertRaisesRegex(ValueError,'canonical destinations'):
            wrong=config|{'private_operations':config['private_operations']|{'database_path':str(DATABASE.parent/'memory.sqlite3')}}
            plan_transition(expected=old,observed=old,current_lock=(1,2),runtime=wrong)
        self.assertEqual(plan_transition(expected=old,observed=old,current_lock=(1,2),runtime=config),
                         (('stop',GRAPH),('stop',MCP),('start',PORTABLE)))
        new=replace(old,ports=(Listener(8891,PORTABLE,12,active),Listener(8893,PORTABLE,12,active)),
                    pid_starttimes=(6,6))
        self.assertTrue(prove_unified(predecessor=old,observed=new,current_lock=(1,2)))
        with self.assertRaisesRegex(ValueError,'unchanged release and DB'):
            prove_unified(predecessor=old,observed=replace(new,db_identity=(1,99)),current_lock=(1,2))



class ExistingTestCommissioning(unittest.TestCase):
    def test_fixed_steps_and_no_effect_for_missing_binding_or_changed_baseline(self):
        from contextlib import contextmanager
        from commission_existing_test import Launcher, TestTarget, commission

        release=ROOT/'releases'/('a'*40+'-'+'b'*64)
        old=Baseline(release,(4,5),(Listener(8891,GRAPH,10,release),Listener(8893,MCP,11,release)),
                     (1,2),(1,3),False)
        new=replace(old,ports=(Listener(8891,PORTABLE,12,release),Listener(8893,PORTABLE,12,release)),
                    pid_starttimes=(6,6))
        launcher=Launcher('7'*64,'8'*64,'9'*64)
        config=dict(stage='test',state_directory=str(DATABASE.parent),public_origin=ORIGIN,
                    browser_port=8891,private_port=8893,service={},
                    private_operations=dict(release_root=str(ROOT),authority_directory=str(AUTHORITY),
                    database_path=str(DATABASE),owner_state_directory=str(OWNER_STATE)))
        assert_true=self.assertTrue
        class Operator:
            def __init__(self, observed=old,binding=launcher,result=new):
                self.seen=observed;self.binding=binding;self.result=result;self.actions=[];self.held=False
            @contextmanager
            def hold_canonical_test_lock(self):
                self.held=True
                try: yield old.lock_identity
                finally: self.held=False
            def observe_test(self): return self.seen
            def portable_binding(self): return self.binding,config
            def step(self,name):
                assert_true(self.held)
                self.actions.append(name)
            def stop_existing_test_graph(self): self.step('stop_graph')
            def stop_existing_test_mcp(self): self.step('stop_mcp')
            def test_ports_released(self):
                self.step('ports_released');return True
            def observe_target(self):
                self.step('observe_target')
                return TestTarget(release,old.db_identity,old.lock_identity,False)
            def start_installed_portable_base(self): self.step('start_portable')
            def wait_for_unified_test(self):
                self.step('observe_successor');return self.result
        for adapter in (Operator(replace(old,db_identity=(1,123))),Operator(binding=None)):
            with self.assertRaises(ValueError):
                commission(adapter,approved=old,approved_launcher=launcher)
            self.assertEqual(adapter.actions,[])
        success=Operator()
        self.assertEqual(commission(success,approved=old,approved_launcher=launcher),new)
        self.assertEqual(success.actions,['stop_graph','stop_mcp','ports_released','observe_target','start_portable','observe_successor'])
        split=Operator(result=replace(new,ports=(new.ports[0],replace(new.ports[1],pid=13))))
        with self.assertRaisesRegex(ValueError,'one new Base'):
            commission(split,approved=old,approved_launcher=launcher)
        self.assertEqual(split.actions,success.actions)
        for changed in (
                TestTarget(release.with_name('c'*40+'-'+'b'*64),old.db_identity,old.lock_identity,False),
                TestTarget(release,(1,99),old.lock_identity,False),
                TestTarget(release,old.db_identity,(1,99),False),
                TestTarget(release,old.db_identity,old.lock_identity,True)):
            class AfterStopDrift(Operator):
                def observe_target(self):
                    super().observe_target()
                    return changed
            stale=AfterStopDrift()
            with self.assertRaisesRegex(ValueError,'changed before start'):
                commission(stale,approved=old,approved_launcher=launcher)
            self.assertEqual(stale.actions,['stop_graph','stop_mcp','ports_released','observe_target'])


if __name__=='__main__':
    unittest.main()
