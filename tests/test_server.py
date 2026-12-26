import sys, pathlib, threading, urllib.request, urllib.error, json, unittest
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'worker'))
import server
from unittest.mock import patch
class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http=server.ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        cls.thread=threading.Thread(target=cls.http.serve_forever,daemon=True);cls.thread.start()
        cls.base='http://127.0.0.1:'+str(cls.http.server_port)
    @classmethod
    def tearDownClass(cls): cls.http.shutdown();cls.http.server_close()
    def test_health(self):
        with urllib.request.urlopen(self.base+'/health') as r:
            self.assertEqual(r.status,200); self.assertEqual(json.load(r)['mode'],'paper')
    def test_preflight(self):
        with urllib.request.urlopen(urllib.request.Request(self.base+'/run',method='OPTIONS')) as r:
            self.assertEqual(r.status,204)
    def test_unauthenticated_run_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(urllib.request.Request(self.base+'/run',data=b'{}',method='POST'))
        self.assertIn(e.exception.code,(400,403))
    def test_error_stage_without_sensitive_data(self):
        with patch.object(server,'auth',return_value='test-owner'),patch.object(server,'collect',side_effect=urllib.error.HTTPError('https://example.invalid/private?secret=test',451,'unavailable',{},None)):
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(urllib.request.Request(self.base+'/run',data=b'{}',method='POST'))
            with e.exception as response: result=json.load(response)
            self.assertEqual(result['stage'],'market_data');self.assertEqual(result['upstream_status'],451)
            self.assertNotIn('secret',json.dumps(result))
