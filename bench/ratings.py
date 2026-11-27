"""Regularized Bradley–Terry Elo, deal-cluster bootstrap, fixed random seed."""
import math
import random
from collections import defaultdict
from typing import Any

def fit(games: list[dict[str, Any]], names: list[str], anchor: str | None, ridge: float = .01) -> dict[str, float]:
    if not games or not names or (anchor is not None and anchor not in names):
        raise ValueError('nonempty connected games and known anchor required')
    graph = {n:set() for n in names}
    for g in games:
        graph[g['a']].add(g['b']); graph[g['b']].add(g['a'])
        if g['a']==g['b'] or not 0 <= g['score'] <= 1:
            raise ValueError('invalid rating game')
    reached, todo = set(), [names[0] if anchor is None else anchor]
    while todo:
        n=todo.pop()
        if n not in reached:
            reached.add(n); todo.extend(graph[n]-reached)
    if reached != set(names):
        raise ValueError('disconnected comparison graph')
    beta = {n:0.0 for n in names}
    for _ in range(1000):
        largest=0.0
        for n in names:
            if n==anchor: continue
            grad, hess = -ridge*beta[n], ridge
            for g in games:
                if n not in (g['a'],g['b']): continue
                other = g['b'] if n==g['a'] else g['a']
                y = g['score'] if n==g['a'] else 1-g['score']
                p = 1/(1+math.exp(max(-40,min(40,beta[other]-beta[n]))))
                grad += y-p; hess += p*(1-p)
            delta=max(-1,min(1,grad/hess)); beta[n]+=delta; largest=max(largest,abs(delta))
        if anchor is None:
            mean=sum(beta.values())/len(beta)
            beta={n:v-mean for n,v in beta.items()}
        if largest<1e-8: break
    return {n:1000+beta[n]*400/math.log(10) for n in names}

def rate(games: list[dict[str, Any]], anchor: str | None = None, bootstrap: int = 1000, seed: int = 0) -> dict[str, Any]:
    names=sorted({g[k] for g in games for k in ('a','b')})
    point=fit(games,names,anchor)
    clusters=defaultdict(list)
    for g in games: clusters[g['deal']].append(g)
    if len(clusters)<2: raise ValueError('at least two independent deals required for CI')
    rng=random.Random(seed); keys=list(clusters); samples={n:[] for n in names}; rejected=0
    for _ in range(bootstrap):
        sample=[g for _ in keys for g in clusters[rng.choice(keys)]]
        try: values=fit(sample,names,anchor)
        except ValueError: rejected+=1; continue
        for n in names: samples[n].append(values[n])
    if not samples[names[0]]: raise ValueError('no connected bootstrap samples')
    def quantile(v: list[float], q: float) -> float:
        s=sorted(v); t=q*(len(s)-1); i=int(t)
        return s[i]+(s[min(i+1,len(s)-1)]-s[i])*(t-i)
    return {'method':f'BT logistic; ridge=.01; reference={anchor or "pool mean"}=1000; resample whole paired deals',
            'independent_deals':len(keys),'bootstrap':bootstrap,'disconnected_resamples':rejected,
            'ratings':{n:{'elo':point[n],'ci90':[quantile(samples[n],.05),quantile(samples[n],.95)]} for n in names}}
