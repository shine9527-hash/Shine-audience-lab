"""Account-specific local estimates. No assets, parameters or identifiers from a creator ship here.

Only a prefix of earlier labels is used. A Session is scoped to one ordered bank;
it keeps only summaries for re-use while replaying this bank.
"""
from math import sqrt, isfinite
from statistics import median

RECIPE = "r80"


def check_controls(c):
    if (type(c) is not dict or set(c) != {"initial", "recent5", "mean", "added"}
            or type(c["added"]) is not int or not 0 <= c["added"] <= 115
            or not all(type(c[k]) in (float,int) and isfinite(c[k]) and 0 <= c[k] <= 100
                       for k in ("initial","recent5","mean"))):
        raise ValueError("发前对照记录无效")
    return c.copy()


def trials(records, mode):
    """Only precommitted controls on settled tickets. Include ties and unchanged estimates."""
    complete = [r for r in records if r["mode"] == mode and r["status"] == "settled"]
    paired = [(r,check_controls(r["controls"])) for r in complete if "controls" in r]
    def compare(rows):
        result = {"n":len(rows)}
        if rows:
            errors = [abs(r["pred"]-r["actual_pct"]) for r,_ in rows]
            result["mae"] = avg(errors)
            for k in ("initial","mean","recent5"):
                ref = [abs(c[k]-r["actual_pct"]) for r,c in rows]
                result[k] = dict(mae=avg(ref),gain_pp=avg(ref)-avg(errors),
                                 wins=sum(a < b-1e-9 for a,b in zip(errors,ref)),
                                 ties=sum(abs(a-b)<=1e-9 for a,b in zip(errors,ref)))
        return result
    return dict(all=compare(paired), after_update=compare([(r,c) for r,c in paired if c["added"]]),
                unpaired=len(complete)-len(paired))


def avg(v):
    return sum(v) / len(v)


def dot(x, y):
    return sum(a*b for a, b in zip(x, y))


def sd(v):
    m = avg(v)
    return sqrt(sum((x-m)**2 for x in v) / len(v))


def clip(x, low=0., high=100.):
    return min(high, max(low, x))


def distance(a, b):
    rgb = edges = 0.
    for aa, bb in zip(a, b):
        for p, q in zip(aa, bb):
            rgb += abs(p[0]-q[0])+abs(p[1]-q[1])+abs(p[2]-q[2])
            edges += abs(p[3]-q[3])+abs(p[4]-q[4])
    return (rgb / 192 + edges / 64) / 255


def recency(d):
    """Rank the last three thumbnails against the full prefix, accounting for ties."""
    return sum(w * sum((a > b) - (a < b) for a in d) for w, b in
               zip((3, 2, 1), reversed(d))) / (6*len(d))


def dynamic(h, f):
    """Shrink slope towards half the original signal. Estimate level from recent residuals."""
    n = len(h)
    y = [r['y'] for r in h]
    q = [0.]*(n+1)
    for key in ('a', 'x'):
        v = [r[key] for r in h]
        m, s = avg(v), sd(v)
        if s > 1e-6:
            q = [z - clip((r-m)/s, -3.5, 3.5) for z,r in zip(q, v+[f[key]])]
    m = avg(q[:n])
    s = sd(q[:n])
    scale = .60*sd(y)/s if s > 1e-6 else 0.
    level = avg(y)
    q = [clip(level+(a-m)*scale) for a in q]
    dq = [b-a for a,b in zip(q,q[1:n])]
    dy = [b-a for a,b in zip(y,y[1:])]
    pen = 5*max(1.,sd(q[:n])**2)
    slope = clip((dot(dq,dy)+pen)/(dot(dq,dq)+2*pen),0.,1.25)
    w = [2**((i+1-n)/5) for i in range(n)]
    return clip(dot(w,[a+(q[-1]-b)*slope for a,b in zip(y,q)])/sum(w))


def voice(h,f):
    """Speech presence proxy, not a transcript or a demographic inference."""
    y = [r['y'] for r in h]
    def value(index):
        def group(r):
            a = r['speech']
            return (a[0] if index == 0 else avg(a)) > .5
        query = group(f)
        group_y = [r['y'] for r in h if group(r)==query]
        return (sum(group_y)+3*avg(y))/(3+len(group_y))
    return (value(0)+value(1))/2


def available(rows,mode):
    return bool(rows) and mode in ('M4e','noQ','HX-M5') and all(
        'mem' in r and (mode != 'noQ' or ('e' in r and 'speech' in r)) for r in rows)


def ranking_mode(rows, track, mode):
    # Lifestyle audio neighbours can improve level estimates yet reverse decisions.
    if track == "lifestyle" and mode == "noQ" and available(rows,mode):
        return "M4e"
    return mode


class Session:
    def __init__(self):
        self.past = {}

    def alternatives(self, h, f, *, audio=True):
        if 'y' in f:
            raise ValueError('试映时不能提供本片成绩')
        y = [r['y'] for r in h]
        n = len(h)
        if n < 5:
            raise ValueError('至少需要五条旧片')
        d = [distance(r['mem'],f['mem']) for r in h]
        key = recency(d)
        base = dynamic(h,f)
        for i in range(5,n):
            if i not in self.past:
                prefix = h[:i]
                ranks = [distance(r['mem'],h[i]['mem']) for r in prefix]
                self.past[i] = (recency(ranks), y[i]-dynamic(prefix,h[i]))
        u = [self.past[i][0] for i in range(5,n)]
        e = [self.past[i][1] for i in range(5,n)]
        shift = key*clip(dot(u,e)/(1.25+dot(u,u)),0.,sd(y)/2)
        out = dict(memory=clip(base+shift),dynamic=base,avg=avg(y),median=median(y),
                   recent=avg(y[-5:]),ema=dot(y,[2**((i+1-n)/5) for i in range(n)]) /
                   sum(2**((i+1-n)/5) for i in range(n)))
        def near(dist):
            return median(y[i] for i in sorted(range(n),key=dist.__getitem__)[:5])
        out['picture'] = near(d)
        if audio and all('speech' in r and 'e' in r for r in h+[f]):
            out['voice'] = voice(h,f)
            sound = [max(0.,1-dot(r['e'],f['e'])) for r in h]
            image_scale, audio_scale = max(1e-8, avg(d)), max(1e-8, avg(sound))
            mixed = [a/image_scale+b/audio_scale for a,b in zip(d,sound)]
            out['joint'] = near(mixed)
            out['mix'] = (out['voice']+out['joint'])/2
        return out

    def forecast(self, h, f, track, mode, raw):
        if track not in ('talk','animation','lifestyle','huaguxi') or not available(h+[f],mode):
            return None
        z = self.alternatives(h, f, audio=mode == 'noQ')
        spread = sd([r['y'] for r in h])
        # Smooth transition between 2 and 3 times our 3-point research target.
        # Development choice, not a platform constant.
        w = clip((spread-6)/3,0.,1.)
        if track == 'talk':
            if mode == 'noQ' and 'mix' in z and w > 0:
                val = (1-w)*z['memory'] + w*z['mix']
                name,why = '相似开场', '结合开场画面、声音相似度和人声出现时机，参考同号旧片。'
            else:
                val = (1-w)*z['memory'] + w*z['ema']
                name,why = '近期口播', '参考本号近期表现。旧片波动大时，减少声画特征对结果的影响。'
        elif track == 'huaguxi':
            val = (z['picture'] + z['avg'])/2
            name,why = '相似画面', '对照五条首帧相近的表演和本号平均表现。'
        elif track == 'animation':
            val = (z['memory']+z['recent'])/2
            name,why = '动画开场', '将最近五条与首帧相似程度、声画变化一起参考。'
        elif mode == 'noQ' and 'mix' in z:
            val = z['mix']
            name,why = '相似生活片', '参考五条声画相近的旧片，以及同样有或没有人声的开场。'
        else:
            val = (z['ema']+z['picture'])/2
            name,why = '近期生活片', '对照五条画面相近的开场，同时参考最近的账号表现。'
        return dict(pred=clip(val),name=name,reason=why,raw=raw,n=len(h),recipe=RECIPE)


def apply(receipt, history, query, track, session=None):
    result = (session or Session()).forecast(history, query, track, receipt['mode'],receipt['pred'])
    if result is None:
        return receipt
    delta = result['pred']-receipt['pred']
    receipt['pred'] = result['pred']
    receipt['account_loop'] = result
    receipt['raw_pred'] += delta
    receipt['contributions'].append(dict(key='account',label='同号旧片修正',delta_pp=delta,
                                          raw_val=result['raw'],ref_mean=receipt['avg'],unit='%',active=True))
    receipt['recent_anchored_pred'] = None
    return receipt
