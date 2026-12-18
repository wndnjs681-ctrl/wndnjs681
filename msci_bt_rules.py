import sys
import json, itertools, collections
S=json.load(open('output/msci/bt_snap.json'))
from msci_names import MAP
nm=S['names']; ATV=S['atv']
EV=json.load(open('output/msci/events.json')); ev={e['rv']:e for e in EV}
allrv=[e['rv'] for e in EV]
def acts(rv,k):
    return {MAP[s] for s in (ev.get(rv,{}).get(k) or []) if MAP.get(s) and MAP[s][-1]=='0'}
hist=collections.defaultdict(list)
for rv in allrv:
    for k in ('in','out'):
        for c in acts(rv,k): hist[c].append((rv,k))
rvs=[rv for rv in S['snaps'] if rv>='2014-11']
top40=set()
for rv in rvs: top40|={c for c,_ in S['snaps'][rv][:40]}
def status(c,rv):
    h=hist.get(c)
    if h:
        before=[k for r,k in h if r<rv]; after=[k for r,k in h if r>=rv]
        if before: return before[-1]=='in'
        return after[0]=='out'
    return None
def run(N,A,D,L,detail=False):
    T=collections.Counter(); rows=[]
    for rv in rvs:
        if rv not in ev or ev[rv].get('in') is None and rv not in ev: pass
        sn=S['snaps'][rv]; mc=dict(sn); cut=sn[N-1][1]
        atv={}
        for c,v in ATV[rv].items():
            k=c if c[-1]=='0' or c[:5]+'0' not in mc else c[:5]+'0'; atv[k]=atv.get(k,0)+v
        ai,ao=acts(rv,'in'),acts(rv,'out')
        pi=set(); po=set()
        for c,v in sn:
            st=status(c,rv)
            mem = st if st is not None else (c in top40)
            if not mem and v>=A*cut and atv.get(c,0)>=L: pi.add(c)
            if st is True and v<D*cut: po.add(c)
        T['ti']+=len(pi&ai);T['fi']+=len(pi-ai);T['ni']+=len(ai-pi)
        T['to']+=len(po&ao);T['fo']+=len(po-ao);T['no']+=len(ao-po)
        if detail: rows.append((rv,cut,pi&ai,ai-pi,pi-ai,po&ao,ao-po,po-ao,mc,atv))
    pr=lambda t,f:t/(t+f) if t+f else 0
    pi_,ri_=pr(T['ti'],T['fi']),pr(T['ti'],T['ni']); po_,ro_=pr(T['to'],T['fo']),pr(T['to'],T['no'])
    f1=lambda p,r:2*p*r/(p+r) if p+r else 0
    return round((f1(pi_,ri_)+f1(po_,ro_))/2,3), dict(T), (round(pi_,2),round(ri_,2),round(po_,2),round(ro_,2)), rows
if __name__=='__main__' and 'export' not in sys.argv:
    res=[]
    for N,A,D,L in itertools.product((50,60,70,80,90,100,110),(0.8,1.0,1.2,1.5,1.8),(0.4,0.5,0.6,0.67,0.8,1.0),(0,30,60,100)):
        sc,T,p,_=run(N,A,D,L); res.append((sc,N,A,D,L,T,p))
    res.sort(key=lambda x:-x[0])
    for r in res[:10]: print(r)


def export():
    """사례 표(CSV) — 컷오프 = 회사 전체 시총 100위(N=100), 비율 = 시총 ÷ 컷오프"""
    import csv
    B = json.load(open('output/msci/backtest.json'))
    cols = ["rv", "ann", "k", "n", "c", "en", "rank", "mc", "ratio", "atv", "pre20", "c2a", "a2e", "e1", "post20", "post60", "pref"]
    with open('output/msci/backtest_cases.csv', 'w', newline='', encoding='utf-8-sig') as fp:
        w = csv.writer(fp); w.writerow(cols)
        for c in B['cases']:
            sn = S['snaps'].get(c['rv']); r = None
            if sn and c.get('mc'):
                r = round(c['mc'] / sn[99][1], 2)
            w.writerow([c.get(k) if k != 'ratio' else r for k in cols])


if __name__ == '__main__' and 'export' in sys.argv:
    export()
