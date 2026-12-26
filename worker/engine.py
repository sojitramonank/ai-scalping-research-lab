"""Reproducible long/flat spot simulation. Market-only, no exchange credentials."""
import math, random, time
from dataclasses import dataclass

@dataclass(frozen=True)
class Quote:
    ts: int  # milliseconds UTC
    bid: float
    ask: float
    @property
    def mid(self): return (self.bid + self.ask) / 2

def feature(q, i):
    m=q[i].mid
    return [(m/q[i-1].mid-1)*1000, (m/q[i-3].mid-1)*1000, (m/(sum(x.mid for x in q[i-4:i+1])/5)-1)*1000]

def fit(q, end):
    # Supervised logistic regression; uses labels strictly before common evaluation start.
    w=[0.0]*4
    rows=[([1.0]+feature(q,i),float(q[i+1].mid>q[i].mid)) for i in range(4,end-1)]
    for _ in range(30):
        for x,y in rows:
            z=max(-20,min(20,sum(a*b for a,b in zip(w,x))))
            p=1/(1+math.exp(-z))
            for j in range(4): w[j]+=0.01*(y-p)*max(-5,min(5,x[j]))
    return w

def simulate(quotes, config, ai=None):
    if len(quotes)<12: raise ValueError('At least 12 observations required')
    if any(not (math.isfinite(q.bid) and math.isfinite(q.ask) and 0<q.bid<=q.ask) for q in quotes): raise ValueError('Invalid quote')
    if any(a.ts>=b.ts for a,b in zip(quotes,quotes[1:])): raise ValueError('Timestamps must increase strictly')
    initial=float(config['capital']); fee=float(config['fee_bps'])/1e4; slip=float(config['slippage_bps'])/1e4
    interval=int(config['decision_sec'])*1000; maxhold=int(config['max_hold_sec'])*1000
    extra_delay=int(config['execution_delay_ms']); seed=int(config['seed']); start=max(5,len(quotes)//3); w=fit(quotes,start)
    names=['rule','ml','random']+(['llm','hybrid'] if ai else [])
    rng=random.Random(seed); states={n:{'cash':initial,'qty':0.,'entry':None,'pending':None,'trades':[],'signals':0,'expired':0,'equity':[],'max_drawdown_pct':0.,'peak':initial} for n in names}
    logs=[]; next_decision=quotes[start].ts; inference_total=0; inference_unknown=0; latencies=[]; tokens_in=tokens_out=0
    def execute(n,s,q,action,reason):
        if action=='BUY' and not s['qty']:
            px=q.ask*(1+slip); amount=min(s['cash'],initial*.10); qty=amount/(px*(1+fee)); gross=qty*px; cost=gross*fee
            s['cash']-=gross+cost; s['qty']=qty; s['entry']={'time':q.ts,'price':px,'fee':cost,'cost':gross+cost}
        elif action=='SELL' and s['qty']:
            px=q.bid*(1-slip); gross=s['qty']*px; cost=gross*fee; proceeds=gross-cost; entry=s['entry']
            s['cash']+=proceeds; s['trades'].append({'strategy':n,'entry_ts':entry['time'],'exit_ts':q.ts,'entry':entry['price'],'exit':px,'quantity':s['qty'],'fees':entry['fee']+cost,'pnl':proceeds-entry['cost'],'reason':reason}); s['qty']=0.; s['entry']=None
    for i in range(start,len(quotes)):
        q=quotes[i]
        for n,s in states.items():
            p=s['pending']
            if p and q.ts>=p['at']:
                s['pending']=None
                if q.ts<=p['expires']: execute(n,s,q,p['action'],'signal')
                else: s['expired']+=1
            if s['qty'] and q.ts-s['entry']['time']>=maxhold:
                execute(n,s,q,'SELL','max_hold'); s['pending']=None
        if i<len(quotes)-1 and q.ts>=next_decision:
            next_decision=q.ts+interval
            x=feature(quotes,i); rule='BUY' if x[1]>0.25 and x[2]>0 else ('SELL' if x[1]<-0.20 else 'HOLD')
            score=1/(1+math.exp(-max(-20,min(20,sum(a*b for a,b in zip(w,[1]+x)))))); ml='BUY' if score>.55 else ('SELL' if score<.45 else 'HOLD')
            actions={'rule':rule,'ml':ml,'random':rng.choice(['BUY','HOLD','SELL'])}; decision_delays={}
            if ai:
                t=time.monotonic(); res=ai({'symbol':config['symbol'],'return_1_per_mille':round(x[0],5),'return_3_per_mille':round(x[1],5),'mean_distance_per_mille':round(x[2],5),'spread_bps':round((q.ask-q.bid)/q.mid*10000,4),'mode':'paper','position':'long' if states['llm']['qty'] else 'flat'})
                delay=round((time.monotonic()-t)*1000); action=res.get('action','HOLD'); action=action if action in ['BUY','SELL','HOLD'] else 'HOLD'; actions['llm']=action; actions['hybrid']=rule if action==rule else 'HOLD'; decision_delays={'llm':delay,'hybrid':delay};
                if res.get('called'):
                    latencies.append(delay); tokens_in+=res.get('input',0); tokens_out+=res.get('output',0); cost=res.get('cost'); inference_unknown+=int(cost is None); inference_total+=float(cost or 0)
                logs.append({'ts':q.ts,'model':res.get('model'),'action':action,'latency_ms':delay,**{k:v for k,v in res.items() if k!='action'}})
            for n,action in actions.items():
                s=states[n]
                if action=='HOLD' or s['pending'] or (action=='BUY' and s['qty']) or (action=='SELL' and not s['qty']): continue
                s['signals']+=1; at=q.ts+max(1,extra_delay+decision_delays.get(n,0)); s['pending']={'at':at,'expires':q.ts+interval,'action':action}
        if i==len(quotes)-1:
            for n,s in states.items(): execute(n,s,q,'SELL','end_of_run'); s['pending']=None
        for s in states.values():
            equity=s['cash']+s['qty']*q.bid*(1-slip)*(1-fee); s['equity'].append([q.ts,round(equity,6)]); s['peak']=max(s['peak'],equity); s['max_drawdown_pct']=max(s['max_drawdown_pct'],100*(s['peak']-equity)/s['peak'])
    results=[]; trades=[]
    for n,s in states.items():
        t=s['trades']; gain=sum(max(0,v['pnl']) for v in t); loss=-sum(min(0,v['pnl']) for v in t); trades.extend(t)
        results.append({'strategy':n,'net_pnl_usdt':round(s['cash']-initial,6),'ending_equity':round(s['cash'],6),'trade_count':len(t),'win_rate':sum(v['pnl']>0 for v in t)/len(t)*100 if t else None,'fees_usdt':round(sum(v['fees'] for v in t),6),'max_drawdown_pct':round(s['max_drawdown_pct'],5),'profit_factor':round(gain/loss,4) if loss else None,'signals':s['signals'],'expired_signals':s['expired'],'equity':s['equity']})
    return {'metrics':results,'trades':trades,'ai_logs':logs,'ai_usage':{'calls':len(latencies),'input_tokens':tokens_in,'output_tokens':tokens_out,'recorded_cost_usd':inference_total,'unknown_cost_calls':inference_unknown,'latency_ms':latencies},'quote_count':len(quotes),'eval_start_ms':quotes[start].ts,'first_ts':quotes[0].ts,'last_ts':quotes[-1].ts,'execution_model':'next available observation after decision + delay; bid/ask plus configured slippage; end-of-run liquidation', 'ai_cost_attribution':'shared LLM decision stream; trading P&L excludes inference USD separately reported','training_observations':start,'quotes':[[q.ts,q.bid,q.ask] for q in quotes]}
