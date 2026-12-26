"""Checkpointable forward-only paper portfolios. No exchange credentials or real orders."""
import concurrent.futures, hashlib, math, time
from engine import Quote, feature

NAMES=('rule','ml','random','llm','hybrid')
CAPITAL=1000.
FEE=.001
SLIP=.0001
INTERVAL=5000
MAX_HOLD=30000

def initial():
    return {'recent':[], 'training':[], 'weights':None, 'last_ts':0, 'quote_count':0,
            'covered_ms':0,'gap_count':0,'ai_blocked':False,'ai_calls':0,'input_tokens':0,
            'output_tokens':0,'unknown_cost_calls':0,'recorded_cost_usd':0.,'ai_failures':0,
            'portfolios':{n:{'cash':CAPITAL,'qty':0.,'entry':None,'pending':None,'peak':CAPITAL,
                'equity':CAPITAL,'drawdown':0.,'trades':0,'wins':0,'fees':0.,'pnl':0.,'expired':0} for n in NAMES}}

def trade(p,q,action,reason,name,out):
    if action=='BUY' and not p['qty']:
        px=q.ask*(1+SLIP); qty=min(p['cash'],CAPITAL*.1)/(px*(1+FEE))
        if qty<=0:return
        fee=qty*px*FEE; cost=qty*px+fee
        p['cash']-=cost; p['qty']=qty; p['entry']={'ts':q.ts,'px':px,'cost':cost,'fee':fee}
    elif action=='SELL' and p['qty']:
        e=p['entry']; qty=p['qty']; px=q.bid*(1-SLIP); fee=qty*px*FEE
        proceeds=qty*px-fee; pnl=proceeds-e['cost']
        p['cash']+=proceeds; p['qty']=0.; p['entry']=None; p['trades']+=1; p['wins']+=int(pnl>0)
        p['fees']+=fee+e['fee']; p['pnl']+=pnl
        out.append({'strategy':name,'entry_ts':e['ts'],'exit_ts':q.ts,'entry':e['px'],'exit':px,'quantity':qty,'fees':fee+e['fee'],'pnl':pnl,'reason':reason})

def queue(p,q,action,at=None,expires=None):
    if action=='HOLD' or p['pending'] or (action=='BUY' and p['qty']) or (action=='SELL' and not p['qty']):return
    p['pending']={'action':action,'at':at if at is not None else q.ts+100,'expires':expires if expires is not None else q.ts+INTERVAL+1000}

def advance(s,q,closed,allow_decisions=True):
    if not (0<q.bid<=q.ask and math.isfinite(q.bid) and math.isfinite(q.ask)) or q.ts<=s['last_ts']:raise ValueError('Invalid forward quote')
    delta=q.ts-s['last_ts'] if s['last_ts'] else 0
    gap=delta>8000
    if gap:s['gap_count']+=1; s['recent']=[]
    elif delta:s['covered_ms']+=delta
    s['last_ts']=q.ts;s['quote_count']+=1
    s['recent']=(s['recent']+[[q.ts,q.bid,q.ask]])[-5:]
    obs=[Quote(*x) for x in s['recent']]
    for name,p in s['portfolios'].items():
        if gap or not allow_decisions:
            if p['pending']:p['expired']+=1;p['pending']=None
            if p['qty']:trade(p,q,'SELL','gap_recovery' if gap else 'end_of_session',name,closed)
        if p['qty'] and q.ts-p['entry']['ts']>=MAX_HOLD:
            p['pending']=None;trade(p,q,'SELL','max_hold',name,closed)
        pending=p['pending']
        if pending and q.ts>=pending['at']:
            p['pending']=None
            if q.ts<=pending['expires']:trade(p,q,pending['action'],'signal',name,closed)
            else:p['expired']+=1
        p['equity']=p['cash']+p['qty']*q.bid*(1-SLIP)*(1-FEE)
        p['peak']=max(p['peak'],p['equity'])
        p['drawdown']=max(p['drawdown'],100*(p['peak']-p['equity'])/p['peak'])
    # Train on first 100 real observations, then freeze. Never use future evaluation data.
    if s['weights'] is None:
        s['training'].append([q.ts,q.bid,q.ask])
        if len(s['training'])>=100:
            training=[Quote(*x) for x in s['training']]
            rows=[([1.]+feature(training,i),float(training[i+1].mid>training[i].mid)) for i in range(4,99) if all(training[j].ts-training[j-1].ts<=8000 for j in range(i-3,i+2))]
            if len(rows)<10:s['training']=s['training'][-90:];return None
            w=[0.]*4
            for _ in range(30):
                for x,y in rows:
                    z=max(-20,min(20,sum(a*b for a,b in zip(w,x))))
                    p=1/(1+math.exp(-z))
                    for j in range(4):w[j]+=.01*(y-p)*max(-5,min(5,x[j]))
            s['weights']=w;s['training']=[]
        return None
    if len(obs)<5 or not allow_decisions:return None
    x=feature(obs,4)
    rule='BUY' if x[1]>.25 and x[2]>0 else ('SELL' if x[1]<-.20 else 'HOLD')
    score=1/(1+math.exp(-max(-20,min(20,sum(a*b for a,b in zip(s['weights'],[1]+x))))))
    ml='BUY' if score>.55 else ('SELL' if score<.45 else 'HOLD')
    random=['BUY','HOLD','SELL'][int(hashlib.sha256(f"42:{s['quote_count']}".encode()).hexdigest()[:8],16)%3]
    for n,a in [('rule',rule),('ml',ml),('random',random)]:queue(s['portfolios'][n],q,a)
    return {'symbol':'BTCUSDT','return_1_per_mille':round(x[0],5),'return_3_per_mille':round(x[1],5),
            'mean_distance_per_mille':round(x[2],5),'spread_bps':round((q.ask-q.bid)/q.mid*10000,4),
            'mode':'paper','position':'long' if s['portfolios']['llm']['qty'] else 'flat'},rule

def absorb_ai(s,res):
    if res.get('called'):
        s['ai_calls']+=1;s['input_tokens']+=int(res.get('input',0));s['output_tokens']+=int(res.get('output',0))
        s['unknown_cost_calls']+=int(res.get('cost') is None);s['recorded_cost_usd']+=float(res.get('cost') or 0)
    if res.get('reason')!='valid':s['ai_failures']+=1
    if res.get('block'):s['ai_blocked']=True

def batch(s, get_quote, infer, allow_ai, deadline_ms, final=False):
    if not s:s=initial()
    started=time.monotonic(); deadline=min(started+48,started+max(0,(deadline_ms-int(time.time()*1000))/1000))
    quotes=[];trades=[];logs=[];future=None; ai_origin=None; used=False; executor=concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        while time.monotonic()+2<deadline:
            begin=time.monotonic()
            try:q=get_quote()
            except Exception as e:
                logs.append({'type':'market_error','error_type':type(e).__name__});break
            if q.ts>=deadline_ms:break
            quotes.append([q.ts,q.bid,q.ask])
            decision=advance(s,q,trades,allow_decisions=not final)
            if future is not None and future.done():
                res=future.result();absorb_ai(s,res);logs.append(res)
                orig,rule=ai_origin; action=res.get('action','HOLD')
                # Response may not execute on quote captured before it finished.
                ready=res.get('completed_ms',q.ts)
                if res.get('reason')=='valid' and ready<=q.ts and q.ts-orig<=15000 and not final:
                    queue(s['portfolios']['llm'],q,action,at=q.ts+100,expires=orig+20000)
                    queue(s['portfolios']['hybrid'],q,action if action==rule else 'HOLD',at=q.ts+100,expires=orig+20000)
                future=None
            if allow_ai and not used and not s['ai_blocked'] and decision and time.monotonic()+18<deadline and not final:
                snapshot,rule=decision;used=True;ai_origin=(q.ts,rule);future=executor.submit(infer,snapshot)
            delay=min(max(0,5-(time.monotonic()-begin)),max(0,deadline-time.monotonic()))
            if delay:time.sleep(delay)
        if future is not None:
            if future.done():
                res=future.result();absorb_ai(s,res);logs.append(res)
            else:
                # Budget already reserved; never repeat the slot. Do not fill after the batch.
                logs.append({'called':False,'reason':'response_not_available_before_checkpoint'})
        return {'state':s,'quotes':quotes,'trades':trades,'logs':logs,'ai_attempted':used}
    finally:executor.shutdown(wait=False,cancel_futures=True)
