import json,re,urllib.request,urllib.parse,time,concurrent.futures,threading,html,sys
UA='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36'
TARGETS='data/dm_targets.json'
OUT='data/dm_results.json'
def norm(s): return re.sub(r'[^\u4e00-\u9fffA-Za-z0-9]+','',s or '').lower()
def tokens(s):
 parts=[p.strip() for p in re.split(r'[\s·:：,，。.!！?？《》〈〉“”"\'()（）\[\]【】/\\|_\-—]+',s or '') if p.strip()]
 gen={'全剧','选段','唱段','片段','视频','在线播放','电影版','电视剧','高清','修复版','超清','完整版','全集','录音','音频','版','在线','播放','实况','演出','选曲'}
 return [p for p in parts if p not in gen and len(p)>=2]
def search(q):
 url='https://api.dailymotion.com/videos?'+urllib.parse.urlencode({'search':q,'fields':'id,title,duration,url','limit':12})
 for att in range(3):
  try:
   req=urllib.request.Request(url,headers={'User-Agent':UA})
   with urllib.request.urlopen(req,timeout=25) as r: return json.load(r).get('list',[])
  except Exception:
   time.sleep(1.5*(att+1))
 return []
def one(it):
 q=it['query']; toks=tokens(q)
 if not toks: return None
 res=search(q)
 cands=[]
 nq=norm(q)
 for r in res:
  nt=norm(r.get('title',''))
  if not nt: continue
  exact=nq in nt if nq else False
  hit=[x for x in toks if norm(x) in nt]
  cov=len(hit)/len(toks)
  if exact or (cov>=0.6 and len(hit)>=1):
   cands.append({'score':1.0 if exact else round(cov,2),'id':r.get('id'),'title':r.get('title'),'duration':r.get('duration'),'url':r.get('url')})
 if not cands: return None
 cands.sort(key=lambda x:(-x['score'], abs((x.get('duration') or 0)-0)))
 return {'dst':it['dst'],'query':q,'results':cands[:5]}
items=json.load(open(TARGETS,encoding='utf-8'))['items']
print('START',len(items),flush=True)
out=[]; lock=threading.Lock(); cnt=[0]
def task(it):
 r=one(it)
 with lock:
  if r: out.append(r)
  cnt[0]+=1
  if cnt[0]%100==0 or cnt[0]==len(items): print('progress',cnt[0],'/',len(items),'matches',len(out),flush=True)
with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
 list(ex.map(task,items))
json.dump(out,open(OUT,'w',encoding='utf-8'),ensure_ascii=False,indent=1)
print('DONE matches',len(out),flush=True)
