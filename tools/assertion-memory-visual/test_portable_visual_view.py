"""Exercise portable Visual entry queries with exact packed assets over HTTP."""
import http.client
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
from threading import Thread
import unittest
from urllib.parse import urlencode

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location('portable_origin', HERE / 'asset-origin.py')
origin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(origin)


class PortableView(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        stage = root / 'stage'
        stage.mkdir()
        subprocess.run(['node','--input-type=module','-e',"""
            import {versionableBundle} from './bundle.mjs';
            import {writeFile,mkdir} from 'node:fs/promises';
            const dir=process.argv[1];
            for (const [name,body] of Object.entries(await versionableBundle('.'))) {
              if (name.startsWith('assets/')) await mkdir(dir+'/assets',{recursive:true});
              await writeFile(dir+'/'+name,body);
            }
        """, str(stage)], cwd=HERE, check=True)
        files={str(file.relative_to(stage)): origin.digest(file.read_bytes())
               for file in stage.rglob('*') if file.is_file()}
        raw=json.dumps(dict(sorted(files.items())),separators=(',',':')).encode()+b'\n'
        cls.release=origin.digest(raw)
        (stage/'manifest.json').write_bytes(raw)
        releases=root/'releases';releases.mkdir()
        stage.rename(releases/cls.release)
        (root/'current').symlink_to(releases/cls.release)
        cls.asset=next(name for name in files if name.endswith('.css'))
        cls.server=origin.make_server(root,None,port=0,portable_static=True)
        Thread(target=cls.server.serve_forever,daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)

    def get(self, path, method='GET'):
        connection=http.client.HTTPConnection(*self.server.server_address,timeout=3)
        try:
            connection.request(method,path)
            response=connection.getresponse()
            return response.status,dict(response.getheaders()),response.read()
        finally:
            connection.close()

    def test_default_and_kaeru_serve_identical_packed_shell(self):
        code,headers,baseline=self.get('/visual')
        self.assertEqual(code,200)
        self.assertIn(f'/visual/{self.release}/{self.asset}'.encode(),baseline)
        for path in ('/visual/','/visual?view=kaeru','/visual/?view=kaeru','/visual?layout=connections'):
            with self.subTest(path=path):
                status,hdr,body=self.get(path)
                self.assertEqual((status,body),(200,baseline))
                self.assertEqual(hdr['Content-Security-Policy'],headers['Content-Security-Policy'])
                self.assertEqual(self.get(path,'HEAD')[::2],(200,b''))
        self.assertEqual(self.get(f'/visual/{self.release}/{self.asset}')[0],200)
        self.assertEqual(self.get('/healthz')[::2],(200,b'ok\n'))

    def test_exact_queue_deep_links_keep_the_canonical_packed_shell(self):
        expected=self.get('/visual')[2]
        params={'kind':'node','id':'thought-version:t%2Fid:17','mode':'current','history':'1'}
        for extra in ({},{'view':'kaeru'},{'layout':'connections'}):
            with self.subTest(extra=extra):
                self.assertEqual(self.get('/visual/?'+urlencode({**params,**extra}))[::2],(200,expected))
                active={k:v for k,v in params.items() if k!='history'}
                self.assertEqual(self.get('/visual/?'+urlencode({**active,**extra}))[::2],(200,expected))

    def test_unrelated_queries_and_malformed_selectors_are_rejected(self):
        good='kind=node&id=thought-version%3At%252Fid%3A17&mode=current&history=1'
        for path in ('/healthz?view=kaeru',f'/visual/{self.release}/{self.asset}?view=kaeru',
                     '/visual?','/visual?view=other','/visual?view=kaeru&view=kaeru',
                     '/visual?view=%6Baeru','/visual?view=kaeru&unused=1','/visual?layout=unknown','/visual?layout=connections&view=kaeru','/visual/%3Fview=kaeru',
                     '/visual?kind=node&mode=current&history=1','/visual?'+good+'#fragment',
                     '/visual?'+good.replace('%252F','%2F'),'/visual?'+good.replace('t%252Fid','%250A'),
                     '/visual?'+good.replace('history=1','history=0'),'/visual?'+good+'&kind=node'):
            with self.subTest(path=path):
                self.assertEqual(self.get(path)[0],404)
