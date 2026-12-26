import pathlib,sys,unittest
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'worker'))
from engine import Quote
from forward import initial,advance,queue,absorb_ai

class ForwardTests(unittest.TestCase):
    def test_no_future_training_and_resume(self):
        s=initial(); trades=[]
        for i in range(100):advance(s,Quote(1000+i*5000,100+i*.01,100.02+i*.01),trades)
        self.assertIsNotNone(s['weights'])
        self.assertEqual(trades,[])
        self.assertEqual(s['quote_count'],100)
        weights=s['weights'][:]
        advance(s,Quote(501000,101,101.02),trades)
        self.assertEqual(s['weights'],weights)
    def test_gap_prevents_pending_execution(self):
        s=initial();trades=[];s['weights']=[0]*4
        advance(s,Quote(1000,100,101),trades)
        queue(s['portfolios']['rule'],Quote(1000,100,101),'BUY')
        advance(s,Quote(21000,100,101),trades)
        self.assertEqual(s['portfolios']['rule']['qty'],0)
        self.assertEqual(s['portfolios']['rule']['expired'],1)
        self.assertEqual(s['gap_count'],1)
        self.assertEqual(s['covered_ms'],0)
    def test_fill_next_quote_and_gap_exit(self):
        s=initial();trades=[];s['weights']=[0]*4
        q=Quote(1000,100,101);advance(s,q,trades);queue(s['portfolios']['rule'],q,'BUY')
        advance(s,Quote(6000,100,101),trades)
        self.assertGreater(s['portfolios']['rule']['qty'],0)
        advance(s,Quote(30000,99,100),trades)
        self.assertEqual(trades[0]['reason'],'gap_recovery')
        self.assertLess(trades[0]['pnl'],0)
    def test_unknown_billing_and_block(self):
        s=initial();absorb_ai(s,{'called':True,'reason':'valid','input':4,'output':1,'cost':None})
        self.assertEqual(s['unknown_cost_calls'],1)
        absorb_ai(s,{'called':False,'reason':'nonzero_price','block':True})
        self.assertTrue(s['ai_blocked'])
