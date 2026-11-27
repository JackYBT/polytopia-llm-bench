"""Cost-aware paired-deal scheduler. Outcome-independent seed cycle, then overlap.
All outcomes remain; budget/failure stops never become model losses.
"""
import math
import numpy as np
K=400/math.log(10)

def posterior(n,records,prior_elo=200):
    prior=(K/prior_elo)**2;x=np.zeros(n)
    a=np.array([r[0]for r in records],dtype=int);b=np.array([r[1]for r in records],dtype=int)
    y=np.array([r[2]for r in records])
    for _ in range(30):
        p=1/(1+np.exp(np.clip(x[b]-x[a],-30,30)));w=p*(1-p)
        h=np.diag(np.bincount(a,weights=w,minlength=n)+np.bincount(b,weights=w,minlength=n)+prior)
        np.add.at(h,(a,b),-w);np.add.at(h,(b,a),-w)
        grad=np.bincount(a,weights=y-p,minlength=n)-np.bincount(b,weights=y-p,minlength=n)-prior*x
        step=np.linalg.solve(h,grad);x+=step;x-=x.mean()
        if max(abs(step))<1e-7:break
    # Inflate game likelihood variance for paired outcomes; rho=.3 is a scenario,
    # not an estimate from the sparse campaign. Proper prior remains explicit.
    cov=np.linalg.inv((h-prior*np.eye(n))/1.3+prior*np.eye(n))
    center=np.eye(n)-np.ones((n,n))/n
    return x*K,center@cov@center*K*K

class AdaptiveSchedule:
    def __init__(self,side_costs,api_budget,*,dispatch_buffer=3,prior_elo=200,seed_order=None):
        self.cost=np.array(side_costs);self.n=len(side_costs);self.budget=float(api_budget)
        self.buffer=dispatch_buffer;self.prior=prior_elo;self.spent=0;self.records=[];self.deals=[]
        order=seed_order or list(range(self.n))
        if sorted(order)!=list(range(self.n)):raise ValueError('seed cycle must cover every roster model')
        self.seed=[tuple(sorted((order[i],order[(i+1)%self.n])))for i in range(self.n)]
        if sum(self.quote(*pair)for pair in self.seed)+self.buffer>self.budget:raise ValueError('budget cannot seed all eight models')

    def quote(self,a,b):return 2*(self.cost[a]+self.cost[b])

    def next_pair(self):
        if len(self.deals)<len(self.seed):return self.seed[len(self.deals)]
        mean,cov=posterior(self.n,self.records,self.prior);counts=np.zeros(self.n)
        pair_counts={}
        for a,b,_,_ in self.deals:counts[a]+=2;counts[b]+=2;pair_counts[a,b]=pair_counts.get((a,b),0)+1
        # Early seeding cannot permanently lock an expensive model out after
        # one lucky/unlucky pair. Seek8games/model before purely active selection.
        under=[i for i in range(self.n)if counts[i]<8]
        if under:
            minimum=min(counts[i]for i in under);candidates=[]
            for a in under:
                if counts[a]!=minimum:continue
                for b in range(self.n):
                    if a==b or self.spent+self.quote(a,b)+self.buffer>self.budget:continue
                    gap=abs(mean[a]-mean[b]);variance=max(1,cov[a,a]+cov[b,b]-2*cov[a,b])
                    value=math.log1p(variance/(K*K))/(self.quote(a,b)*(1+gap/400))
                    candidates.append((value,*sorted((a,b))))
            if candidates:
                _,a,b=max(candidates);return a,b
        options=[]
        order=np.argsort(mean);positions={int(a):i for i,a in enumerate(order)}
        for a in range(self.n):
            for b in range(a+1,self.n):
                quote=self.quote(a,b)
                if self.spent+quote+self.buffer>self.budget:continue
                gap=mean[a]-mean[b];variance=max(1e-8,cov[a,a]+cov[b,b]-2*cov[a,b])
                probability=.5*(1+math.erf(gap/math.sqrt(2*variance)))
                if pair_counts.get((a,b),0)>=2 and max(probability,1-probability)>=.95:continue
                p=1/(1+10**(-gap/400));information=2*p*(1-p)*variance/(K*K)
                overlap=math.exp(-gap*gap/(2*variance))
                adjacency=1/(1+abs(positions[a]-positions[b]))
                exposure=math.sqrt((1+len(self.records))/(1+counts[a]+counts[b]))
                score=math.log1p(information)*overlap*adjacency*exposure/quote
                # Same pair cap avoids spending the campaign on one cheap tie.
                if pair_counts.get((a,b),0)>=8:continue
                options.append((score,a,b))
        if not options:return None
        _,a,b=max(options);return a,b

    def add_deal(self,a,b,scores,*,cost=None):
        if len(scores)!=2 or any(s not in (0,.5,1)for s in scores):raise ValueError('two rated mirrored outcomes required')
        paid=self.quote(a,b)if cost is None else float(cost)
        if paid<0 or self.spent+paid>self.budget:raise ValueError('deal exceeds recorded API envelope')
        self.spent+=paid;self.deals.append((a,b,tuple(scores),paid))
        self.records.extend((a,b,s)for s in scores)

    def estimate(self):
        mean,cov=posterior(self.n,self.records,self.prior)
        return {'elo_centered':mean.tolist(),'model_based90_halfwidth':(1.645*np.sqrt(np.maximum(0,np.diag(cov)))).tolist(),
                'prior_sd_elo':self.prior,'mirror_variance_factor':1.3,'api_spent':self.spent,'games':len(self.records),
                'note':'approximate Bayesian BT intervals, not frequentist bootstrap confidence intervals'}

def connected(n,records):
    seen={0}
    for _ in range(n):
        for a,b,*_ in records:
            if a in seen or b in seen:seen|={a,b}
    return len(seen)==n

def paired_bootstrap(schedule,replicates=300,seed=817):
    """Descriptive paired-deal bootstrap; never drop disconnected replicates.
    With adaptive designs these are not anytime-valid confidence sequences.
    Proper-prior sensitivity and synthetic coverage must accompany publication.
    """
    rng=np.random.default_rng(seed);draws=[];unidentified=0
    for _ in range(replicates):
        selected=[schedule.deals[int(i)]for i in rng.integers(0,len(schedule.deals),len(schedule.deals))]
        records=[(a,b,s)for a,b,scores,_ in selected for s in scores]
        if not connected(schedule.n,records):unidentified+=1;draws.append(None);continue
        draws.append(posterior(schedule.n,records,schedule.prior)[0])
    # If >=5% replicates are unidentifiable,90% two-sided bounds cannot be
    # represented with finite endpoints. No silent dropping/zero-filling.
    if unidentified>=.05*replicates:intervals=[{'lower':None,'upper':None,'unbounded':True}for _ in range(schedule.n)]
    else:
        array=np.array([x for x in draws if x is not None])
        intervals=[{'lower':float(np.quantile(array[:,i],.05)),'upper':float(np.quantile(array[:,i],.95)),'unbounded':False}for i in range(schedule.n)]
    return {'method':'descriptive regularized paired-deal bootstrap; not anytime-valid','intervals':intervals,
            'disconnected_replicates':unidentified,'replicates':replicates,'prior_sd_elo':schedule.prior}
