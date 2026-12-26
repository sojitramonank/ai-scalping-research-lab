import os, pathlib, sys, unittest
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'worker'))
import server
BASE={'AI_PROVIDER':'proxy','AI_PROXY_BASE_URL':'https://proxy.example.invalid','AI_PROXY_MODEL':'test-model','AI_PROXY_API_KEY':'test-only','AI_PROXY_FREE_CONFIRMED':'true','AI_PROXY_MIN_INTERVAL_SEC':'10'}
class ProxyTests(unittest.TestCase):
    def test_fail_closed_without_attestation(self):
        with patch.dict(os.environ,BASE|{'AI_PROXY_FREE_CONFIRMED':'false'},clear=False):
            self.assertFalse(server.ai_ready())
    def test_fail_closed_without_limit(self):
        with patch.dict(os.environ,BASE|{'AI_PROXY_MIN_INTERVAL_SEC':''},clear=False):
            self.assertFalse(server.ai_ready())
    def test_proxy_model_discovery(self):
        with patch.dict(os.environ,BASE,clear=False), patch.object(server,'request',return_value={'data':[{'id':'other'}]}) as req:
            with self.assertRaises(ValueError):server.make_ai('test','test')
            self.assertEqual(req.call_args.args[0],'https://proxy.example.invalid/v1/models')
    def test_proxy_unmetered_cost_and_cap(self):
        def reply(url,headers=None,data=None,timeout=12):
            if url.endswith('/models'): return {'data':[{'id':'test-model'}]}
            if '/ai_request_reservations?select=slot' in url:return []
            if url.endswith('/ai_request_reservations'): return [{}]
            if url.endswith('/chat/completions'):
                self.assertEqual(data['model'],'test-model')
                self.assertNotIn('provider',data)
                return {'choices':[{'message':{'content':'HOLD'}}],'usage':{'prompt_tokens':8,'completion_tokens':1}}
            raise AssertionError(url)
        with patch.dict(os.environ,BASE,clear=False),patch.object(server,'request',side_effect=reply),patch.object(server.time,'sleep'):
            run=server.make_ai('test','test')
            for _ in range(8):
                r=run({'mode':'paper'});self.assertTrue(r['called']);self.assertIsNone(r['cost']);self.assertEqual(r['cost_source'],'owner_attested_free_unmetered')
            self.assertEqual(run({})['reason'],'per_run_cap')
    def test_nonzero_advertised_pricing_rejected(self):
        with patch.dict(os.environ,BASE,clear=False),patch.object(server,'request',return_value={'data':[{'id':'test-model','pricing':{'prompt':'0.01'}}]}):
            with self.assertRaises(ValueError):server.make_ai('test','test')
