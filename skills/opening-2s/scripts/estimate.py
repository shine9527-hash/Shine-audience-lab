"""Experimental, local. All numbers are on a 0–100 percentage scale."""
from statistics import median

def bounded(z):
    return max(0.0,min(100.0,z))

def estimate(x, weights):
    if not len(x)==len(weights['mean'])==len(weights['scale'])==len(weights['coef'])==4:
        raise ValueError("特征维度不符")
    z=[(v-m)/s for v,m,s in zip(x,weights['mean'],weights['scale'])]
    pred=weights['bias']+sum(max(-2,min(2,a))*c for a,c in zip(z,weights['coef']))
    return round(bounded(pred),1), any(abs(a)>2 for a in z)

def calibration(raw, past):
    """past is one (frozen raw forecast, original outcome) per comparable opening."""
    n=len(past)
    base=median(y for _,y in past) if n else None
    residual=median(y-p for p,y in past) if n else 0
    shift=max(-8,min(8,n/(n+5)*residual))
    return round(bounded(raw+shift),1),base
