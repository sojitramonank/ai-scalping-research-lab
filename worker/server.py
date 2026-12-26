"""Bounded Render web service. Uses signed owner access token and RLS; no admin keys."""
import datetime, json, os, time, threading, urllib.request, urllib.parse, urllib.error, hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from engine import Quote, simulate

SUPA=os.getenv('SUPABASE_URL','').rstrip('/'); KEY=os.getenv('SUPABASE_PUBLISHABLE_KEY',''); OWNER=os.getenv('OWNER_EMAIL','').lower(); ORIGIN=os.getenv('DASHBOARD_ORIGIN',''); LOCK=threading.Lock()
BASE='https://data-api.binance.vision'; MODEL=os.getenv('OPENROUTER_FREE_MODEL',''); OR_KEY=os.getenv('OPENROUTER_API_KEY','')
def request(url, headers=None, data=None, timeout=12):
    req=urllib.request.Request(url, data=json.dumps(data, allow_nan=False).encode() if data is not None else None, headers={'Accept':'application/json',**({'Content-Type':'application/json'} if data is not None else {}),**(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r: return json.loads(r.read())
def auth_headers(token): return {'apikey':KEY,'Authorization':'Bearer '+token}
def auth(token):
    if not SUPA or not KEY or not OWNER: raise ValueError('Worker is not configured')
    if not token: raise PermissionError('Sign in required')
    try:
        user=request(SUPA+'/auth/v1/user',auth_headers(token)); rows=request(SUPA+'/rest/v1/lab_owners?select=email',auth_headers(token))
    except urllib.error.HTTPError: raise PermissionError('Invalid session')
    if user.get('email','').lower()!=OWNER or not user.get('email_confirmed_at') or not rows: raise PermissionError('Owner access required')
    return user['id']
def config(raw):
    c={'symbol':raw.get('symbol','BTCUSDT'),'mode':raw.get('mode','historical'),'capital':float(raw.get('capital',1000)), 'fee_bps':float(raw.get('fee_bps',10)),'slippage_bps':float(raw.get('slippage_bps',1)),'spread_bps':float(raw.get('spread_bps',2)),'decision_sec':int(raw.get('decision_sec',5)),'max_hold_sec':int(raw.get('max_hold_sec',30)),'execution_delay_ms':int(raw.get('execution_delay_ms',100)),'seed':int(raw.get('seed',42)),'ai':raw.get('ai',False) is True}
    if c['symbol'] not in ('BTCUSDT','ETHUSDT') or c['mode'] not in ('historical','live') or c['decision_sec'] not in (1,5,15,60): raise ValueError('Unsupported market or interval')
    if not all(lo<=c[k]<=hi for k,lo,hi in [('capital',100,100000),('fee_bps',0,100),('slippage_bps',0,100),('spread_bps',0,100),('max_hold_sec',5,300),('execution_delay_ms',0,10000),('seed',0,2**31-1)]): raise ValueError('Invalid experiment bounds')
    return c
def collect_kraken(c):
    # Independent public exchange dataset, not a retry of the blocked Binance source.
    pair={'BTCUSDT':'XBTUSDT','ETHUSDT':'ETHUSDT'}[c['symbol']]
    def public(endpoint,**params):
        r=request('https://api.kraken.com/0/public/'+endpoint+'?'+urllib.parse.urlencode({'pair':pair,**params}))
        if r.get('error'): raise ValueError('Kraken market-data request rejected')
        result=r.get('result') or {}
        return next((v for k,v in result.items() if k!='last'),None)
    if c['mode']=='historical':
        # Last observed trade of each completed second; never fill missing seconds.
        raw=public('Trades',count=1000); now=int(time.time()); bins={}
        for a in sorted(raw or [],key=lambda x:float(x[2])):
            second=int(float(a[2]))
            if second<now: bins[second]=float(a[0])
        spread=c['spread_bps']/20000
        qs=[Quote(ts*1000+999,px*(1-spread),px*(1+spread)) for ts,px in sorted(bins.items())][-300:]
        if len(qs)<12: raise ValueError('Kraken returned fewer than 12 distinct observed seconds')
        return qs,'Kraken public trades; last trade per observed second (irregular gaps; estimated spread, not exchange candles)'
    qs=[]
    for i in range(12):
        if i: time.sleep(2)
        a=public('Ticker')
        if not a:raise ValueError('Kraken ticker response empty')
        qs.append(Quote(int(time.time()*1000),float(a['b'][0]),float(a['a'][0])))
    return qs,'Kraken top-of-book REST snapshots; captured then replayed (not continuous forward trading)'
def collect(c):
    provider=os.getenv('MARKET_DATA_PROVIDER','binance')
    if provider=='kraken':return collect_kraken(c)
    if provider!='binance':raise ValueError('Unsupported market data provider')
    sym=c['symbol']; qs=[]
    if c['mode']=='historical':
        payload=request(BASE+'/api/v3/klines?'+urllib.parse.urlencode({'symbol':sym,'interval':'1s','limit':301})); now=int(time.time()*1000); spread=c['spread_bps']/20000
        for a in payload:
            ts=int(a[6]); px=float(a[4]);
            if ts<now: qs.append(Quote(ts,px*(1-spread),px*(1+spread)))
        return qs[-300:], 'Binance public 1s candle close; estimated spread (not historical quotes)'
    for i in range(12):
        if i: time.sleep(2)
        a=request(BASE+'/api/v3/ticker/bookTicker?symbol='+sym); qs.append(Quote(int(time.time()*1000),float(a['bidPrice']),float(a['askPrice'])))
    return qs,'Binance top-of-book REST snapshots; captured then replayed (not continuous forward trading)'
def provider_config():
    if os.getenv('AI_PROVIDER','openrouter') == 'proxy':
        base=os.getenv('AI_PROXY_BASE_URL','').rstrip('/')
        model=os.getenv('AI_PROXY_MODEL',''); key=os.getenv('AI_PROXY_API_KEY','')
        try: interval=float(os.getenv('AI_PROXY_MIN_INTERVAL_SEC',''))
        except ValueError: interval=0
        url=urllib.parse.urlsplit(base)
        if url.scheme!='https' or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError('Proxy requires a valid HTTPS base URL')
        if os.getenv('AI_PROXY_FREE_CONFIRMED')!='true' or not key or not model or not 0<interval<=120:
            raise ValueError('Proxy disabled: verify free-only configuration, exact model, key and rate limit')
        return {'kind':'proxy','base':base if base.endswith('/v1') else base+'/v1','model':model,'key':key,'interval':max(3.1,interval)}
    if os.getenv('AI_PROVIDER','openrouter')!='openrouter':
        raise ValueError('Unsupported AI provider')
    if not OR_KEY or not MODEL.endswith(':free'):
        raise ValueError('Explicit free OpenRouter model and API key required')
    return {'kind':'openrouter','base':'https://openrouter.ai/api/v1','model':MODEL,'key':OR_KEY,'interval':3.1}
def ai_ready():
    try: provider_config(); return True
    except ValueError: return False
def make_ai(uid,token):
    p=provider_config(); model=p['model']; provider_headers={'Authorization':'Bearer '+p['key']}
    models=request(p['base']+'/models',provider_headers)['data']
    matches=[m for m in models if m.get('id')==model]
    if not matches: raise ValueError('Configured model not found in provider model list')
    if p['kind']=='openrouter' and any(float(matches[0]['pricing'].get(k,1))!=0 for k in ('prompt','completion')):
        raise ValueError('Model is not confirmed free')
    if p['kind']=='proxy' and isinstance(matches[0].get('pricing'),dict):
        if any(float(matches[0]['pricing'][k])!=0 for k in ('prompt','completion') if k in matches[0]['pricing']):
            raise ValueError('Proxy advertises nonzero price')
    local=0; last=0.
    def infer(snapshot):
        nonlocal local,last
        def hold(reason,called=False): return {'action':'HOLD','called':called,'reason':reason,'model':model,'provider':p['kind']}
        if local>=8: return hold('per_run_cap')
        day=datetime.datetime.now(datetime.timezone.utc).date().isoformat(); headers={**auth_headers(token),'Prefer':'return=representation'}
        existing=request(SUPA+'/rest/v1/ai_request_reservations?select=slot&day=eq.'+day,headers); used={r['slot'] for r in existing}; slot=next((s for s in range(1,51) if s not in used),None)
        if slot is None:return hold('daily_quota')
        try: request(SUPA+'/rest/v1/ai_request_reservations',headers,{'owner_id':uid,'day':day,'slot':slot})
        except urllib.error.HTTPError:return hold('quota_reservation_failed')
        local+=1; time.sleep(max(0,p['interval']-(time.monotonic()-last))); last=time.monotonic()
        try:
            payload={'model':model,'messages':[{'role':'system','content':'Paper research only. Given a numerical market snapshot, return a single word BUY, SELL, or HOLD. No real trading. HOLD if uncertain.'},{'role':'user','content':json.dumps(snapshot,separators=(',',':'))}], 'max_tokens':80,'temperature':0}
            if p['kind']=='openrouter': payload['provider']={'allow_fallbacks':False}
            r=request(p['base']+'/chat/completions',provider_headers,payload,timeout=12)
            usage=r.get('usage') or {}; action=(r['choices'][0]['message']['content'] or '').strip().upper(); cost=usage.get('cost')
            if cost is not None: cost=float(cost)
            if (cost is not None and cost!=0) or (p['kind']=='openrouter' and cost is None):
                local=8
            return {'action':action if action in ('BUY','SELL','HOLD') else 'HOLD','called':True,'model':model,'provider':p['kind'],'input':usage.get('prompt_tokens') or 0,'output':usage.get('completion_tokens') or 0,'cost':cost,'cost_source':'provider_reported' if cost is not None else ('owner_attested_free_unmetered' if p['kind']=='proxy' else 'unknown'),'reason':'valid' if action in ('BUY','SELL','HOLD') else 'invalid_output'}
        except Exception:
            local=8; return hold('request_failed',True)|{'cost':None}
    return infer
def forward_quote():
    r=request('https://api.kraken.com/0/public/Ticker?pair=XBTUSDT',timeout=4)
    if r.get('error'): raise ValueError('Kraken ticker rejected')
    a=next(iter(r['result'].values()))
    return Quote(int(time.time()*1000),float(a['b'][0]),float(a['a'][0]))

def forward_infer(snapshot):
    started=time.monotonic();called=False; model='unknown'
    try:
        p=provider_config();model=p['model'];headers={'Authorization':'Bearer '+p['key']}
        matches=[m for m in request(p['base']+'/models',headers,timeout=4)['data'] if m.get('id')==model]
        if not matches: raise ValueError('Model unavailable')
        pricing=matches[0].get('pricing') or {}
        if (p['kind']=='openrouter' and any(float(pricing.get(k,1))!=0 for k in ('prompt','completion'))) or any(float(pricing[k])!=0 for k in ('prompt','completion') if k in pricing):
            return {'called':False,'action':'HOLD','reason':'nonzero_price','block':True,'model':model}
        payload={'model':model,'messages':[{'role':'system','content':'Paper research only. Return a single word BUY, SELL or HOLD based on the numerical snapshot. HOLD if uncertain.'},{'role':'user','content':json.dumps(snapshot,separators=(',',':'))}],'max_tokens':80,'temperature':0}
        if p['kind']=='openrouter':payload['provider']={'allow_fallbacks':False}
        called=True
        r=request(p['base']+'/chat/completions',headers,payload,timeout=10)
        usage=r.get('usage') or {}; cost=usage.get('cost');cost=float(cost) if cost is not None else None
        action=(r['choices'][0]['message']['content'] or '').strip().upper();valid=action in ('BUY','SELL','HOLD')
        block=(cost is not None and cost!=0) or (p['kind']=='openrouter' and cost is None)
        return {'called':True,'action':action if valid and not block else 'HOLD','reason':'billing_block' if block else ('valid' if valid else 'invalid_output'),'block':block,'model':model,'input':int(usage.get('prompt_tokens') or 0),'output':int(usage.get('completion_tokens') or 0),'cost':cost,'completed_ms':int(time.time()*1000),'latency_ms':round((time.monotonic()-started)*1000)}
    except Exception as e:
        return {'called':called,'action':'HOLD','reason':'request_failed','model':model,'error_type':type(e).__name__,'upstream_status':e.code if isinstance(e,urllib.error.HTTPError) else None,'cost':None,'completed_ms':int(time.time()*1000),'latency_ms':round((time.monotonic()-started)*1000)}

class Handler(BaseHTTPRequestHandler):
    def send_headers(self,code):
        self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Cache-Control','no-store'); self.send_header('Vary','Origin');
        if ORIGIN and self.headers.get('Origin')==ORIGIN: self.send_header('Access-Control-Allow-Origin',ORIGIN)
        self.send_header('Access-Control-Allow-Headers','authorization,content-type'); self.send_header('Access-Control-Allow-Methods','POST,GET,OPTIONS'); self.end_headers()
    def send(self,code,payload): self.send_headers(code); self.wfile.write(json.dumps(payload,allow_nan=False).encode())
    def do_OPTIONS(self): self.send_headers(204)
    def do_GET(self):
        if self.path=='/health':self.send(200,{'status':'ok','mode':'paper','auth_configured':bool(SUPA and KEY and OWNER),'ai_configured':ai_ready()})
        else:self.send(404,{'error':'Not found'})
    def do_POST(self):
        if self.path=='/forward-tick':
            secret=os.getenv('FORWARD_SCHEDULER_SECRET','')
            if not secret or not hmac.compare_digest(self.headers.get('Authorization',''),'Bearer '+secret):return self.send(403,{'error':'Forbidden'})
            if not LOCK.acquire(blocking=False):return self.send(409,{'error':'Busy'})
            try:
                from forward import batch
                size=int(self.headers.get('Content-Length','0'))
                if not 0<size<100000:raise ValueError('Invalid size')
                raw=json.loads(self.rfile.read(size))
                deadline=int(raw['deadline_ms']); now=int(time.time()*1000)
                if not now<deadline<=now+65000:return self.send(409,{'error':'Expired or invalid batch'})
                result=batch(raw.get('state') or {},forward_quote,forward_infer,raw.get('allow_ai') is True,deadline,raw.get('final') is True)
                return self.send(200,{'batch_id':raw['batch_id'],**result})
            except Exception as e:
                print('Forward batch failed: '+type(e).__name__,flush=True);return self.send(502,{'error':'Forward batch failed'})
            finally:LOCK.release()
        if self.path!='/run':return self.send(404,{'error':'Not found'})
        if not LOCK.acquire(blocking=False):return self.send(409,{'error':'An experiment is running; retry later'})
        stage='authentication'
        try:
            token=self.headers.get('Authorization','').removeprefix('Bearer '); uid=auth(token); stage='configuration'; size=int(self.headers.get('Content-Length','0'))
            if not 0<size<16000: raise ValueError('Invalid request size')
            c=config(json.loads(self.rfile.read(size))); stage='provider_discovery'; infer=make_ai(uid,token) if c['ai'] else None
            stage='market_data'; qs,source=collect(c); stage='simulation'; result=simulate(qs,c,infer); result['source']=source; result['engine_version']='pilot-0.1'; result['note']='Paper simulation, not investment results. No real orders. Live capture is replayed.'
            stage='database_persistence'
            rows=request(SUPA+'/rest/v1/experiment_runs',{**auth_headers(token),'Prefer':'return=representation'},{'owner_id':uid,'mode':c['mode'],'symbol':c['symbol'],'config':c,'result':result,'status':'complete'}); self.send(200,rows[0])
        except PermissionError as e:self.send(403,{'error':str(e)})
        except (ValueError,TypeError,KeyError,json.JSONDecodeError) as e:self.send(400,{'error':str(e)})
        except Exception as e:
            info={'stage':stage,'type':type(e).__name__}
            if isinstance(e,urllib.error.HTTPError):info['upstream_status']=e.code
            print('Experiment upstream failure: '+json.dumps(info),flush=True)
            self.send(502,{'error':'Experiment failed at '+stage+' ('+info['type']+(', HTTP '+str(info['upstream_status']) if 'upstream_status' in info else '')+'); no synthetic data substituted',**info})
        finally:LOCK.release()
    def log_message(self,format,*args): print(format%args,flush=True)
if __name__=='__main__':ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','8000'))),Handler).serve_forever()
