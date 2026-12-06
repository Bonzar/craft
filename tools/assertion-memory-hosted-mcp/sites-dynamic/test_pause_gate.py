import unittest

from package_release import build, digest, wire
from prepare_test_pause import prepare, ANCHOR, ENTRY


class RefreshExistingTest(unittest.TestCase):
    def test_exact_owner_wrapper_can_refresh_modules_without_editing_entry(self):
        site='https://fixture.owner.chatgpt.site'
        gw='https://fixture.owner.apigw.yandexcloud.net/memory-visual-test-pause'
        proj='synthetic-test-project'
        acl='a'*64
        tag='assertion-memory-v1.2.3'
        sha='f'*40
        test=dict(lane='test',owner_only=True,include_effects=True,effects_timeout_ms=1234,
            project_id_sha256=digest(proj.encode()),site_origin_sha256=digest(site.encode()),
            access_identity_sha256=acl)
        prod={**test,'lane':'prod','project_id_sha256':'b'*64,'site_origin_sha256':'c'*64}
        files={'native-pause.mjs':b'exact module','v25-bind.mjs':b'exact binding'}
        raw,_=build(tag,sha,b'worker',{'test':test,'prod':prod},test_pause=files)
        def stage(entry,refresh=False,**kwargs):
            return prepare(raw,archive_sha256=digest(raw),tag=tag,release_sha=sha,
                 observed_acl_sha256=kwargs.get('acl',acl),observed_entry_sha256=digest(entry),
                 hosting_bytes=wire({'project_id':proj}),entry_bytes=entry,origin=site,
                 gateway=kwargs.get('gateway',gw),refresh_existing=refresh)
        entry=stage(ANCHOR)[ENTRY]
        self.assertEqual(stage(entry,True),files)
        for edited in (ANCHOR,entry+entry,entry.replace(b'matchesEnrolledOwner,',b'otherOwner,')):
            with self.assertRaises(ValueError): stage(edited,True)
        with self.assertRaises(ValueError): stage(entry,True,acl='d'*64)
        with self.assertRaises(ValueError): stage(entry,True,gateway=gw.replace('fixture','other'))
