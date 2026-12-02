src=open('paper_eval.py').read().split('if __name__')[0].replace('sys.argv[1] if len(sys.argv) > 1 else "bidmc_data.mat"','"bidmc_data.mat"')
exec(src)
import numpy as np, itertools, json
SOS_AP=butter(2,[0.08,1.0],btype='band',fs=FS_CSI,output='sos')
cache={}
rng=np.random.default_rng(11)
for ri in range(53):
  rec=data[ri]; t,A,m=simulate(rec,rng,25,env_mm_s=1.0); X=preprocess(A)
  sb=pc1(sosfiltfilt(SOS_AP,X,axis=0))
  br=np.sort(np.asarray(rec.ref.breaths.ann1,float))/125
  cache[ri]=(sb,br,int(t[-1]))
def runs(v):
  ev,st=[],None
  for i,x in enumerate(v):
    if x and st is None: st=i
    if not x and st is not None: ev.append((st,i)); st=None
  if st is not None: ev.append((st,len(v)))
  return ev
def evaluate(recs,win,thr,mind):
  tp=fn=fp=0; hrs=0; lat=[]
  for ri in recs:
    sb,br,T=cache[ri]
    e2=np.convolve(sb**2,np.ones(int(win*FS_CSI))/(win*FS_CSI),mode='full')[:len(sb)]; env=np.sqrt(e2)
    det=[];gt=[]
    for s in range(70,T):
      ref=np.median(env[(s-60)*FS_CSI:(s-win)*FS_CSI]); det.append(env[s*FS_CSI]<thr*ref)
      past=br[br<=s]; gt.append(len(past)>0 and s-past[-1]>=10)
    det=np.array(det); gt=np.array(gt)
    de=[d for d in runs(det) if d[1]-d[0]>=mind]; ge=runs(gt)
    for g0,g1 in ge:
      h=[d for d in de if d[0]<g1+3 and d[1]>g0-10]
      if h: tp+=1; lat.append(max(0,h[0][0]-(g0-10)))
      else: fn+=1
    for d0,d1 in de:
      if not any(d0<g1+3 and d1>g0-10 for g0,g1 in ge): fp+=1
    hrs+=len(det)/3600
  sens=tp/max(tp+fn,1); prec=tp/max(tp+fp,1)
  return dict(tp=tp,fn=fn,fp=fp,sens=sens,prec=prec,fa_per_h=fp/hrs,f1=2*sens*prec/max(sens+prec,1e-9),lat=float(np.mean(lat)) if lat else None,hours=hrs)
train=list(range(0,53,2)); test=list(range(1,53,2))
best=None
for win,thr,mind in itertools.product((4,6,8,10),(0.25,0.35,0.5,0.65),(1,2,4)):
  r=evaluate(train,win,thr,mind)
  if best is None or r['f1']>best[0]['f1']: best=(r,(win,thr,mind))
print('train best',best)
w,th,md=best[1]
te=evaluate(test,w,th,md); al=evaluate(list(range(53)),w,th,md)
print('test',te); print('all',al)
json.dump(dict(params=dict(win_s=w,thr=th,min_dur_s=md),train=best[0],test=te,all=al),open('apnea_results.json','w'),indent=1)
# 2-fold cross-validation, swap
def tune(recs):
  b=None
  for win,thr,mind in itertools.product((4,6,8,10),(0.25,0.35,0.5,0.65),(1,2,4)):
    r=evaluate(recs,win,thr,mind)
    if b is None or r['f1']>b[0]['f1']: b=(r,(win,thr,mind))
  return b[1]
pA=tune(train); pB=tune(test)
rA=evaluate(test,*pA); rB=evaluate(train,*pB)
tp=rA['tp']+rB['tp']; fn=rA['fn']+rB['fn']; fp=rA['fp']+rB['fp']; h=rA['hours']+rB['hours']
cv=dict(paramsA=pA,paramsB=pB,tp=tp,fn=fn,fp=fp,sens=tp/(tp+fn),prec=tp/max(tp+fp,1),fa_per_h=fp/h,hours=h)
print('2fold CV',cv)
d=json.load(open('apnea_results.json')); d['cv2']=cv; json.dump(d,open('apnea_results.json','w'),indent=1)
