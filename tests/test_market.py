import os, pathlib, sys, unittest
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'worker'))
import server
class MarketTests(unittest.TestCase):
    def test_kraken_observed_seconds_only(self):
        trades=[[str(100+i),'1',1000+3*i+.2] for i in range(15)]
        trades.extend([['200','1',1000+.8],['500','1',2000+.1]])
        with patch.dict(os.environ,{'MARKET_DATA_PROVIDER':'kraken'}),patch.object(server,'request',return_value={'error':[],'result':{'XBTUSDT':trades,'last':'x'}}) as req,patch.object(server.time,'time',return_value=2000.2):
            q,src=server.collect(server.config({}))
            self.assertEqual(len(q),15);self.assertAlmostEqual(q[0].mid,200);self.assertEqual(q[1].ts-q[0].ts,3000)
            self.assertIn('irregular gaps',src);self.assertIn('api.kraken.com',req.call_args.args[0])
    def test_kraken_errors_fail_closed(self):
        with patch.dict(os.environ,{'MARKET_DATA_PROVIDER':'kraken'}),patch.object(server,'request',return_value={'error':['test']}):
            with self.assertRaises(ValueError):server.collect(server.config({}))
