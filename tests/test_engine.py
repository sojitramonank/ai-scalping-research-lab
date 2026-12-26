import sys, unittest
sys.path.insert(0,'worker')
from engine import Quote,simulate,fit
from server import config
class SimulationTests(unittest.TestCase):
    def setUp(self): self.q=[Quote(i*1000,100+i*.2,100.02+i*.2) for i in range(120)];self.c=config({'fee_bps':10,'slippage_bps':1,'decision_sec':5,'capital':1000})
    def test_reproducible(self):self.assertEqual(simulate(self.q,self.c),simulate(self.q,self.c))
    def test_no_negative_balance_and_closed_trades(self):
        r=simulate(self.q,self.c)
        for m in r['metrics']:self.assertGreater(m['ending_equity'],0);self.assertAlmostEqual(m['ending_equity']-1000,m['net_pnl_usdt'],places=5)
        for t in r['trades']:self.assertLessEqual(t['entry_ts'],t['exit_ts']);self.assertGreater(t['fees'],0);self.assertGreaterEqual(t['entry_ts'],r['eval_start_ms']+1)
    def test_invalid_input(self):
        with self.assertRaises(ValueError):simulate(self.q[:5],self.c)
        with self.assertRaises(ValueError):simulate(self.q[::-1],self.c)
        with self.assertRaises(ValueError):config({'symbol':'INVALID'})
    def test_training_no_future(self):self.assertEqual(fit(self.q,40),fit(self.q[:40]+[Quote(41000,1,1)],40))
    def test_increased_cost(self):
        low=simulate(self.q,config({'fee_bps':0,'slippage_bps':0})); high=simulate(self.q,config({'fee_bps':50,'slippage_bps':20}));self.assertLessEqual(high['metrics'][0]['net_pnl_usdt'],low['metrics'][0]['net_pnl_usdt'])
    def test_ai_counts(self):
        r=simulate(self.q,self.c,lambda x:{'called':True,'action':'HOLD','cost':0,'input':30,'output':1,'model':'test'})
        self.assertGreater(r['ai_usage']['calls'],0);self.assertEqual(r['metrics'][3]['trade_count'],0)
if __name__=='__main__':unittest.main()
