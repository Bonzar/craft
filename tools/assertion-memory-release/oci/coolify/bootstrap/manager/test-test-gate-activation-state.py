from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
import runpy
import unittest

M = runpy.run_path(str(Path(__file__).with_name("test-gate-activation-state.py")))
W, G, Guard = (M[n] for n in ("Witness", "Grant", "Guard"))
A = M["activate"]
OLD=W("old","old","old",True,"socket","outside")
AUTH=G("old","new","socket","outside",100,"cold_bootstrap")

class Crash(BaseException): pass

class Host:
    def __init__(self, fault=None):
        self.fault=fault
        self.w=OLD
        self.marker=None
        self.lock=False
        self.history=[]
        self.approval=True
        self.fenced=False
        self.bad_candidate=False

    def rec(self, event):
        self.history.append(event)
        if self.fault==event: raise Crash(event)

    @contextmanager
    def test_activation_lock(self):
        if self.lock: raise Guard("already locked")
        self.lock=True
        try: yield
        finally: self.lock=False

    def recovery_witness(self,_marker):return self.witness()

    def witness(self): return self.w
    def read_durable_marker(self): return self.marker
    def write_durable_marker(self,marker):
        self.rec("before_fsync_"+marker.phase)
        self.marker=marker
        self.rec("after_fsync_"+marker.phase)
    def clear_durable_marker(self): self.marker=None
    def validate_activation_authority(self,grant):
        if not self.approval: raise Guard("unapproved generation")
    def require_atomic_drained_generation(self,old,deadline):
        if not self.fenced: raise Guard("no atomic admission proof")
        self.rec("generation_acknowledged")
    def require_candidate_starts_fenced(self,target):
        if not self.fenced: raise Guard("candidate startup fence not proven")
        self.rec("candidate_fence")
    def release_exact_generation_fence(self,generation):
        if self.fenced:
            assert self.w.running==generation and self.w.accepting
            self.rec("release_fence_"+generation)
            self.fenced=False
    def begin_recovery_budget(self): self.history.append("recovery_budget_started")
    def stop_test_socket_and_service(self):
        assert self.marker is not None
        self.w=replace(self.w,accepting=False)
        self.rec("after_socket_stops")
        self.w=replace(self.w,running=None)
        self.rec("after_service_stops")
    def install_exact_unit(self,v):
        assert not self.w.accepting and self.w.running is None
        self.w=replace(self.w,unit=v)
        self.rec("after_swap")
    def reload_exact_test_unit(self):
        self.w=replace(self.w,loaded=self.w.unit)
        self.rec("after_reload")
    def start_existing_test_socket_and_service(self):
        assert self.w.running is None and not self.w.accepting
        self.w=replace(self.w,accepting=True)
        self.rec("after_socket_starts")
        self.w=replace(self.w,running=self.w.loaded)
        self.rec("after_service_starts")
    def require_read_only_health(self,v):
        if self.bad_candidate and v=="new": raise Guard("read-only health fails")
        if (self.w.running,self.w.accepting)!=(v,True): raise Guard("wrong live readback")
        self.rec("read_only_health_"+v)

class Tests(unittest.TestCase):
    def test_no_mutation_without_exact_current_authority(self):
        for g in (None,replace(AUTH,deadline=5),replace(AUTH,mode="unproven"),
                  replace(AUTH,old="wrong"),replace(AUTH,outside="wrong")):
            h=Host()
            with self.subTest(grant=g), self.assertRaises(Guard): A(h,g,clock=lambda:5)
            self.assertEqual(h.history,[])
        h=Host();h.approval=False
        with self.assertRaises(Guard): A(h,AUTH,clock=lambda:5)
        self.assertEqual(h.history,[])

    def test_cold_signed_transaction_success_and_idempotent_commit(self):
        h=Host()
        self.assertEqual(A(h,AUTH,clock=lambda:5),"committed")
        self.assertLess(h.history.index("after_fsync_intent"),h.history.index("after_socket_stops"))
        self.assertLess(h.history.index("after_service_stops"),h.history.index("after_swap"))
        self.assertLess(h.history.index("after_fsync_restart_intent"),h.history.index("after_socket_starts"))
        before=list(h.history)
        self.assertEqual(A(h,AUTH,clock=lambda:5),"already_committed")
        self.assertEqual(h.history,before+["recovery_budget_started"])

    def test_future_warm_mode_does_not_enable_cold_mutation_or_marker(self):
        h=Host();h.fenced=True
        with self.assertRaises(Guard): A(h,replace(AUTH,mode="fenced_warm"),clock=lambda:5)
        self.assertEqual(h.history,[])
        self.assertIsNone(h.marker)

    def test_crashes_restore_only_even_if_new_grant_is_present(self):
        for phase in ("after_fsync_intent","after_socket_stops","after_service_stops","before_fsync_stopped",
                      "after_swap","after_reload","before_fsync_restart_intent","after_socket_starts",
                      "after_service_starts","before_fsync_committed"):
            h=Host(phase)
            with self.subTest(phase=phase), self.assertRaises(Crash): A(h,AUTH,clock=lambda:5)
            self.assertIsNotNone(h.marker)
            h.fault=None
            n=len(h.history)
            self.assertEqual(A(h,AUTH,clock=lambda:5),"rolled_back")
            self.assertEqual(h.w,OLD)
            self.assertIsNone(h.marker)
            self.assertNotIn("read_only_health_new",h.history[n:])

    def test_crash_before_durable_marker_leaves_original_unmodified(self):
        h=Host("before_fsync_intent")
        with self.assertRaises(Crash): A(h,AUTH,clock=lambda:5)
        self.assertEqual(h.w,OLD)
        self.assertIsNone(h.marker)

    def test_unrelated_boundary_drift_denies_automatic_recovery(self):
        for field in ("socket","outside","unit","loaded","running"):
            h=Host("after_swap")
            with self.assertRaises(Crash): A(h,AUTH,clock=lambda:5)
            h.fault=None
            h.w=replace(h.w,**{field:"foreign"})
            before=list(h.history)
            with self.assertRaises(Guard): A(h,AUTH,clock=lambda:5)
            self.assertEqual(h.history,before+["recovery_budget_started"])
            self.assertIsNotNone(h.marker)

    def test_read_only_no_model_failure_restores_before_returning_error(self):
        h=Host();h.bad_candidate=True
        with self.assertRaises(Guard): A(h,AUTH,clock=lambda:5)
        self.assertEqual(h.w,OLD)
        self.assertIsNone(h.marker)

if __name__=="__main__":unittest.main()
