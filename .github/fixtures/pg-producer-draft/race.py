"""Opt-in local synthetic locking proof, NOT stock capture-workflow proof."""
import os
import re
import select
import subprocess
import sys
import time

def prove(cid):
    if os.environ.get('GITHUB_REPOSITORY') != 'Bonzar/craft' or os.environ.get('GITHUB_ACTIONS') != 'true':
        raise ValueError('this test is scoped to the hosted repository workflow')
    if not re.fullmatch('[a-f0-9]{64}',cid):
        raise ValueError('expect exact container id')
    inspection = subprocess.run(['docker','inspect','--format','{{.HostConfig.NetworkMode}} {{.HostConfig.ReadonlyRootfs}} {{len .HostConfig.PortBindings}}',cid],capture_output=True,text=True,timeout=4,check=True)
    if inspection.stdout.strip() != 'none true 0':
        raise ValueError('expected private no-publish hosted fixture')
    command=['docker','exec','--user','postgres:postgres','-i']
    psql=[cid,'psql','-X','-qAt','--set=ON_ERROR_STOP=1','--no-password','--host','/tmp/craft-proof',
          '--port','55432','--username','fixture_admin','--dbname','assertion_fixture','-f','-']
    def run(sql, name='assertion_fixture_report'):
        return subprocess.run(command+['-e','PGAPPNAME='+name]+psql,input=sql,text=True,
                              capture_output=True,timeout=5,check=True).stdout.strip()
    if run('SELECT inet_server_addr() IS NULL;')!='t':
        raise RuntimeError('expected Unix socket transport')
    run("UPDATE fixture_report_test.memory_database_clear_state SET revision=repeat('0',32);")
    main=run("SELECT (acked_through=3) FROM fixture_report_test.memory_ingest_streams WHERE stream_id='one';")
    if main!='t':
        raise RuntimeError('requires pristine dedicated fixture before race')
    held=None
    waiter=None
    def start(name):
        return subprocess.Popen(command+['-e','PGAPPNAME='+name]+psql,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                                text=True)
    try:
        held=start('assertion_fixture_lock_holder')
        held.stdin.write("BEGIN; UPDATE fixture_report_test.memory_ingest_streams SET acked_through=4 WHERE stream_id='one'; SELECT 'held';\n")
        held.stdin.flush()
        if not select.select([held.stdout],[],[],5)[0] or held.stdout.readline().strip()!='held':
            raise RuntimeError('fixture writer failed to lock exact stream')
        waiter=start('assertion_fixture_same_row')
        waiter.stdin.write("""SET statement_timeout='4s'; SET ROLE fixture_report_ingress;
          SELECT fixture_report_test.report_existing_private_producer(repeat('a',64),'one','e1',2,3,'current',0) IS NULL;\n""")
        waiter.stdin.flush()
        for _ in range(20):
            if run("SELECT count(*) FROM pg_stat_activity WHERE application_name='assertion_fixture_same_row' AND wait_event_type='Lock';")=='1':
                break
            time.sleep(0.04)
        else:
            raise RuntimeError('same-row report did not wait')
        output=run("""SET statement_timeout='1s'; SET ROLE fixture_report_ingress;
          SELECT (fixture_report_test.report_existing_private_producer(repeat('b',64),'two','e2',1,0,'current',0)->>'report_seq')::int;""")
        if output!='1' or waiter.poll() is not None:
            raise RuntimeError('disjoint row did not finish independently')
        _,errors=held.communicate('COMMIT;\n',timeout=5)
        if held.returncode:
            raise RuntimeError('fixture writer failed: '+errors)
        result,errors=waiter.communicate(timeout=5)
        if waiter.returncode or result.strip()!='t':
            raise RuntimeError('expected stale observation rejection after lock release: '+errors)
        print('same-row waited; disjoint row committed; stale report refused after committed ACK')
    finally:
        for process in (held,waiter):
            if process is not None and process.poll() is None:
                process.terminate()
                process.communicate(timeout=5)

if __name__=='__main__':
    prove(*sys.argv[1:])
