"""Chronological reference bank for the optional personal talking-head track.

This module never opens an outcome table during prediction, keeps all personal records
strictly separate from the general SQLite ledger, and remains stdlib-importable (-S).
"""
from __future__ import annotations

import datetime
import json
import math
import os
from pathlib import Path
import re
from statistics import mean
import tempfile

from . import media49 as m
from . import account

DIR = Path(__file__).resolve().parent
DATA = DIR.parent / "personal-data"
MODEL = "d3835ffbbd4a1bb3e777f0ca217b5007907f5171dd5d17c4236b95b2af8f908e"
RULES = json.loads((DIR / "rubric.json").read_bytes())
HX_RULES = json.loads((DIR / "rubric_huaguxi.json").read_bytes())
HX_KEYS = ("warmth", "edge_ctr", "motion_mean", "edge_top")
VERSION = "personal-v0.9.0"
TALK_MODES = ("F1y", "noQ", "M4e")
HX_MODES = ("HX-F1", "HX-M5")
CLOUD_MODES = ("F1y", "HX-F1")
MODES = TALK_MODES + HX_MODES
# Shrinkage factors: talk (F1y/noQ=0.65, M4e=0.60); huaguxi experimental (HX-F1=0.55, HX-M5=0.45).
SHRINK = {"F1y": 0.65, "noQ": 0.65, "M4e": 0.60, "HX-F1": 0.55, "HX-M5": 0.45}
TRACKS = {
    "talk": dict(
        name="真人口播",
        badge="已回放 · 两个账号",
        status="tested",
        modes=list(TALK_MODES),
        default_mode="M4e",
        desc="对镜讲述",
    ),
    "animation": dict(
        name="代码动画", badge="已回放 · 单个账号", status="tested",
        modes=["M4e"], default_mode="M4e", desc="角色与图形叙事",
    ),
    "huaguxi": dict(
        name="戏曲歌唱",
        badge="实验版 · 单作者",
        status="experimental_single",
        modes=list(HX_MODES),
        default_mode="HX-M5",
        desc="演唱与表演",
    ),
    "lifestyle": dict(
        name="生活",
        badge="探索中 · 启用自检",
        status="exploring",
        modes=["M4e", "noQ"],
        default_mode="M4e",
        desc="记录日常点滴",
    ),
    "other": dict(
        name="其他通用",
        badge="保守基线",
        status="exploring",
        modes=["M4e"],
        default_mode="M4e",
        desc="各类题材",
    ),
}
VALID_TRACKS = tuple(TRACKS.keys())
# Retain v0.8.9 history and locked tickets in their original identity space.
RECIPE = m.canonical_sha256(["personal-v0.8.9", RULES, HX_RULES, m.PROMPT_TEXT_EXACT, MODEL, "gemini-decision-1", 1.0, 0.65, 0.65, 0.60, 0.55, 0.45])


def validate_track_mode(track: str | None, mode: str) -> tuple[str, str]:
    clean_track = str(track or "talk").strip()
    require(clean_track in VALID_TRACKS, "不支持的内容赛道，请从 talk、animation、huaguxi、lifestyle、other 中选择")
    require(mode in MODES, "建库模式仅支持 M4e、noQ、F1y、HX-M5 或 HX-F1")
    allowed = TRACKS[clean_track]["modes"]
    require(mode in allowed, f"赛道 {clean_track} 不支持主模式 {mode}（仅支持 {'、'.join(allowed)}）")
    return clean_track, mode


def public_tracks() -> list[dict]:
    return [dict(id=tid, **meta) for tid, meta in TRACKS.items()]

_HYPOTHESIS_QUESTIONS = {
    "t2_r1_muffled_or_no_speech": "可验证问题：把背景音关掉只听前 2 秒，第一句话每个字都能听清吗？若偏闷，可试做一版提高人声清晰度的对照。",
    "t2_r2_clutter_or_generic_shelf": "可验证问题：停在第一帧缩略图，陌生人半秒内能否只看到一个焦点，而不是杂乱货架或密集界面？",
    "t2_r3_weak_or_blended_text": "可验证问题：静音看半秒，屏幕上的核心文字是否足够大且与背景分开？",
    "t2_r4_template_or_empty_opener": "可验证问题：前 2 秒是否已经说出具体话题或切入点，还是仍在寒暄过渡？可试对比去掉寒暄的版本。",
    "t2_g1_human_presence_or_focal_pop": "可验证问题：查看 0.04s 与 0.80s 两帧，画面里是否存在人物直视互动或明显视觉转场？若没有，下一条可试做一版对照再看实际跳出率。",
    "t2_g2_vocal_punch_and_clarity": "可验证问题：与你历史低跳出旧片并排试听，这条第一句的语态节奏与清晰度是否同样在线？",
    "t2_g3_specific_payoff_promise": "可验证问题：陌生人听完前 2 秒，能说出第 3 秒将会揭晓什么具体内容或对比吗？",
    "t2_g4_figure_ground_contrast": "可验证问题：把首帧缩小到手机双列宽度，主体和背景的明暗反差是否能一眼分开？",
    "t2_g5_fresh_scroll_stop_grip": "可验证问题：和自己近 3 条旧片开头并排看，这条前 2 秒是否有足够的新鲜感或区分度？",
}
_YAMNET_CACHE: dict[str, tuple[int, int, bool]] = {}


def require(test, msg: str = "数据不完整，请核对个人库") -> None:
    if not test:
        raise ValueError(msg)


def write_once(f: Path, obj: dict) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(dict(payload=obj, sha256=m.canonical_sha256(obj)), ensure_ascii=False, allow_nan=False).encode()
    with f.open("xb") as out:
        out.write(data)


def load(f: Path) -> dict:
    d = json.loads(f.read_bytes())
    require(isinstance(d, dict) and "payload" in d and "sha256" in d)
    require(m.canonical_sha256(d["payload"]) == d["sha256"])
    require(d["payload"].get("recipe") == RECIPE, "版本变化，请重建历史库")
    return d["payload"]


def value(x, lo: float, hi: float) -> float:
    require(type(x) in (float, int) and math.isfinite(x) and lo <= x <= hi)
    return float(x)


def summary_q(q: dict) -> float:
    sg = RULES["signs_q9"]
    maxq = RULES["max_q9"]
    require(isinstance(q, dict) and set(q) == set(sg))
    return mean(value(q[k], 0, maxq[k]) * sg[k] / maxq[k] for k in sg)


def validate_hx(hx: dict) -> dict[str, float]:
    require(isinstance(hx, dict) and set(hx) >= set(HX_KEYS), "缺少戏曲视觉 4 项特征")
    return dict(
        warmth=value(hx["warmth"], -255.0, 255.0),
        edge_ctr=value(hx["edge_ctr"], 0.0, 510.0),
        motion_mean=value(hx["motion_mean"], 0.0, 255.0),
        edge_top=value(hx["edge_top"], 0.0, 510.0),
    )


def summary_hx_q(hq: dict) -> float:
    obs = set(HX_RULES["observe_keys"])
    require(isinstance(hq, dict) and set(hq) == obs, "戏曲观察答卷字段不完整")
    for k in obs:
        value(hq[k], 0.0, 2.0)
    return sum(float(sg) * float(hq[k]) for k, sg in HX_RULES["core6_signs"].items())


def validate(rows: list[dict]) -> list[dict]:
    require(isinstance(rows, list) and len(rows) <= 120, "此研究预览支持最多 120 条同号同类参照")
    for k in ("src", "op", "vis"):
        pat = "[0-9a-f]{64}" if k != "vis" else "[0-9a-f]{16}"
        require(all(isinstance(r, dict) and isinstance(r.get(k), str) and re.fullmatch(pat, r[k]) for r in rows))
        require(len({r[k] for r in rows}) == len(rows), "库中存在重复文件或相同开头画面，请分组后保留一条")
    for r in rows:
        value(r.get("y"), 0, 100)
        value(r.get("a"), -130, 1)
        value(r.get("x"), 0, 129)
        if "mem" in r:
            grid = r["mem"]
            require(isinstance(grid,list) and len(grid)==8)
            for line in grid:
                require(isinstance(line,list) and len(line)==8)
                for cell in line:
                    require(isinstance(cell,list) and len(cell)==5)
                    for number in cell:
                        value(number,0,255)
        if "speech" in r:
            require("e" in r and isinstance(r["speech"],list) and len(r["speech"])==2)
            for p in r["speech"]:
                value(p,0,1)
        if "e" in r:
            ev = r["e"]
            require(isinstance(ev, list) and len(ev) == 1024 and abs(sum(value(v, -1, 1) ** 2 for v in ev) - 1.0) < 0.001)
        if "q" in r:
            summary_q(r["q"])
        if "hx" in r:
            validate_hx(r["hx"])
        if "hq" in r:
            summary_hx_q(r["hq"])
        if "hb" in r:
            value(r["hb"], 0.0, 100.0)
    return rows


def yamnet_status() -> tuple[bool, bool]:
    """Return (exists, sha256_matches_MODEL) with mtime/size memoization."""
    p = DATA / "yamnet.onnx"
    if not p.is_file():
        return (False, False)
    st = p.stat()
    key = str(p.resolve())
    cached = _YAMNET_CACHE.get(key)
    if cached and cached[0] == st.st_size and cached[1] == st.st_mtime_ns:
        return (True, cached[2])
    ok = m.sha256_file(p) == MODEL
    _YAMNET_CACHE[key] = (st.st_size, st.st_mtime_ns, ok)
    return (True, ok)


def bank_meta() -> dict:
    """Return full validated payload header + rows, or empty skeleton."""
    f = DATA / "history.json"
    if not f.exists():
        return dict(rows=[], window="", mode="", track="talk", created="")
    d = load(f)
    rows = validate(d["rows"])
    inferred_mode = "F1y" if full(rows) else ("HX-F1" if has_hx_full(rows) else ("noQ" if has_embeddings(rows) else ("HX-M5" if has_hx(rows) else "M4e")))
    mode = str(d.get("mode") or inferred_mode)
    raw_track = str(d.get("track") or ("huaguxi" if mode in HX_MODES else "talk")).strip()
    track = raw_track if raw_track in VALID_TRACKS else "talk"
    return dict(
        rows=rows,
        window=str(d.get("window") or "user supplied historical"),
        mode=mode,
        track=track,
        created=str(d.get("created") or ""),
    )


def bank() -> list[dict]:
    return bank_meta()["rows"]


def has_embeddings(rows: list[dict]) -> bool:
    return len(rows) > 0 and all("e" in r for r in rows)


def full(rows: list[dict]) -> bool:
    return len(rows) > 0 and all("q" in r and "e" in r for r in rows)


def has_hx(rows: list[dict]) -> bool:
    return len(rows) > 0 and all("hx" in r for r in rows)


def has_hx_full(rows: list[dict]) -> bool:
    return len(rows) > 0 and all("hx" in r and "hq" in r and "hb" in r for r in rows)


def _resolve_key(api_key: str | None) -> str:
    k = (api_key or "").strip() if isinstance(api_key, str) else ""
    if k:
        return k
    return os.environ.get("GEMINI_API_KEY", "").strip()


def ready(rows: list[dict], mode: str = "F1y", api_key: str | None = None, *, for_build: bool = False) -> str:
    if mode == "M4e":
        if for_build:
            return ""
        return "" if len(rows) >= 5 else "至少准备 5 条同号同类有声历史"
    if mode == "noQ":
        if not for_build and not has_embeddings(rows):
            return "声学近邻模式需要每条历史的声音向量（用 --mode noQ 或 F1y 建库）"
        ex, ok = yamnet_status()
        if not ex:
            return "本机缺少 personal-data 目录下的 yamnet.onnx 模型"
        if not ok:
            return "yamnet.onnx 的 SHA-256 校验未通过，请核对官方权重文件"
        try:
            import numpy  # noqa: F401
            import onnxruntime  # noqa: F401
        except ImportError:
            return "请先运行 install-audio-pack.cmd 安装 numpy 与 onnxruntime"
        return ""
    if mode == "F1y":
        if not for_build and not full(rows):
            return "完整模式需要每条历史的问卷和声音向量"
        ex, ok = yamnet_status()
        if not ex:
            return "本机缺少 personal-data 目录下的 yamnet.onnx 模型"
        if not ok:
            return "yamnet.onnx 的 SHA-256 校验未通过，请核对官方权重文件"
        try:
            import numpy  # noqa: F401
            import onnxruntime  # noqa: F401
            from google import genai  # noqa: F401
        except ImportError:
            return "请先运行 install-audio-pack.cmd 安装扩展依赖（含 google-genai）"
        if not _resolve_key(api_key):
            return "尚未配置临时 Gemini Key（可在当前向导、主界面右上角填入，或用 start-personal-ai.cmd 启动）"
        return ""
    if mode == "HX-M5":
        if for_build:
            return ""
        if len(rows) < 5:
            return "至少准备 5 条同号同类历史"
        return "" if has_hx(rows) else "戏曲离线模式需要用 HX-M5 或 HX-F1 建库以提取 4 项视觉特征"
    if mode == "HX-F1":
        if not for_build and not has_hx_full(rows):
            return "戏曲完整模式需要每条历史的 4 项视觉特征与 13 题观察答卷"
        try:
            from google import genai  # noqa: F401
        except ImportError:
            return "请先运行 install-audio-pack.cmd 安装 google-genai（HX-F1 无需 yamnet.onnx）"
        if not _resolve_key(api_key):
            return "尚未配置临时 Gemini Key（可在当前向导、主界面右上角填入，或用 start-personal-ai.cmd 启动）"
        return ""
    return "不支持的试映模式"


def score_detail(train: list[dict], f: dict, mode: str) -> dict:
    """Return prediction plus exact additive formula contributions (sum + clamp_delta == pred - avg)."""
    require(len(train) >= 5, "至少准备 5 条同号同类有声历史")
    require(mode in MODES, "不支持的试映模式")
    require(not any(r[k] == f[k] for r in train for k in ("op", "src", "vis")), "与参照重复，已停止")
    require("y" not in f, "预测端禁止读取本条答案")
    y = [r["y"] for r in train]
    a_col = [r["a"] for r in train]
    x_col = [r["x"] for r in train]
    if mode in ("F1y", "noQ"):
        import numpy as np
        kt, kq = m.krr_predict_loo_and_query(
            np.array([r["e"] for r in train], float),
            np.array(y, float),
            np.array(f["e"], float),
            1.0,
        )
        if mode == "F1y":
            q_col = [summary_q(r["q"]) for r in train]
            q_val = summary_q(f["q"])
            meta = [
                ("q9", "九项观察均值（公式项）", q_col, q_val, 1.0, ""),
                ("yamnet", "声音相似度核回归（YAMNet）", kt, kq, 1.0, "%"),
                ("rms1", "首秒响度（0–1s）", a_col, f["a"], -1.0, " dBFS"),
                ("x2", "首幅画面对比度（64×36）", x_col, f["x"], -1.0, ""),
            ]
        else:
            meta = [
                ("yamnet", "声音相似度核回归（YAMNet）", kt, kq, 1.0, "%"),
                ("rms1", "首秒响度（0–1s）", a_col, f["a"], -1.0, " dBFS"),
                ("x2", "首幅画面对比度（64×36）", x_col, f["x"], -1.0, ""),
            ]
    elif mode in HX_MODES:
        require(has_hx(train) and "hx" in f, "缺少戏曲视觉 4 项特征")
        w_col = [r["hx"]["warmth"] for r in train]
        ec_col = [r["hx"]["edge_ctr"] for r in train]
        mt_col = [r["hx"]["motion_mean"] for r in train]
        et_col = [r["hx"]["edge_top"] for r in train]
        fhx = f["hx"]
        meta = [
            ("warmth", "画面暖色调（R 减 B）", w_col, fhx["warmth"], -1.0, ""),
            ("edge_ctr", "中心画面复杂度", ec_col, fhx["edge_ctr"], 1.0, ""),
            ("motion_mean", "首 2 秒画面动态幅度", mt_col, fhx["motion_mean"], 1.0, ""),
            ("edge_top", "顶部标题区纹理密度", et_col, fhx["edge_top"], -1.0, ""),
        ]
        if mode == "HX-F1":
            require(has_hx_full(train) and "hq" in f and "hb" in f, "缺少戏曲 13 题观察答卷")
            qc_col = [summary_hx_q(r["hq"]) for r in train]
            hb_col = [float(r["hb"]) for r in train]
            meta.append(("hx_core6", "六项核心画质与标题观察", qc_col, summary_hx_q(f["hq"]), 1.0, ""))
            meta.append(("hx_bare", "模型 2 秒综合跳出档位", hb_col, float(f["hb"]), 1.0, "%"))
    else:
        meta = [
            ("rms1", "首秒响度（0–1s）", a_col, f["a"], -1.0, " dBFS"),
            ("x2", "首幅画面对比度（64×36）", x_col, f["x"], -1.0, ""),
        ]
    dec = m.unit_z_decompose(
        [c[2] for c in meta],
        y,
        [c[3] for c in meta],
        [c[4] for c in meta],
        SHRINK[mode],
    )
    require(math.isfinite(dec["pred"]))
    contributions = []
    for (key, label, col, qv, _sg, unit), delta, active in zip(meta, dec["contribs"], dec["active_mask"]):
        contributions.append(dict(
            key=key,
            label=label,
            delta_pp=float(delta),
            raw_val=float(qv),
            ref_mean=float(mean(col)),
            unit=unit,
            active=bool(active),
        ))
    return dict(
        pred=float(dec["pred"]),
        raw_pred=float(dec["raw_pred"]),
        avg=float(dec["ym"]),
        clamp_delta_pp=float(dec["clamp_delta"]),
        contributions=contributions,
        combined_sd=float(dec.get("combined_sd", 0.0)),
        sensitivity_pp_per_01sd=float(dec.get("sensitivity_pp_per_01sd", 0.0)),
        ill_conditioned=bool(dec.get("ill_conditioned", False)),
        degenerate_zero_signal=bool(dec.get("degenerate_zero_signal", False)),
    )


def score(train: list[dict], f: dict, mode: str) -> float:
    return float(score_detail(train, f, mode)["pred"])


def nearest_neighbors(train: list[dict], f: dict, orig_indices: list[int] | None = None, k: int = 3) -> list[dict]:
    """Return top-k most acoustically similar rows inside `train` (centered cosine, zero query leakage)."""
    if "e" not in f or not has_embeddings(train) or len(train) < 2:
        return []
    import numpy as np
    E = np.array([r["e"] for r in train], float)
    eq = np.array(f["e"], float)
    mu = E.mean(axis=0, keepdims=True)
    Ec = E - mu
    ec = eq - mu[0]
    Ec = Ec / np.maximum(np.linalg.norm(Ec, axis=1, keepdims=True), 1e-10)
    ec = ec / max(float(np.linalg.norm(ec)), 1e-10)
    sims = Ec @ ec
    order = np.argsort(-sims, kind="stable")[: max(1, min(k, len(train)))]
    out = []
    for pos in order:
        i = int(pos)
        idx = int(orig_indices[i]) if orig_indices and i < len(orig_indices) else (i + 1)
        r = train[i]
        out.append(dict(idx=idx, sim=round(float(sims[i]), 3), y=round(float(r["y"]), 2), a=round(float(r["a"]), 1)))
    return out


def _spearman(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 3:
        return 0.0

    def _ranks(vals: list[float]) -> list[float]:
        order = sorted(range(n), key=lambda i: vals[i])
        rk = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and vals[order[j + 1]] == vals[order[i]]:
                j += 1
            avg_r = 0.5 * (i + j)
            for k in range(i, j + 1):
                rk[order[k]] = avg_r
            i = j + 1
        return rk

    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = mean(rx), mean(ry)
    vx = sum((a - mx) ** 2 for a in rx)
    vy = sum((b - my) ** 2 for b in ry)
    if vx <= 1e-12 or vy <= 1e-12:
        return 0.0
    return sum((a - mx) * (b - my) for a, b in zip(rx, ry)) / math.sqrt(vx * vy)


def regime_shift_check(y_vals: list[float], k_rec: int = 5, t_thr: float = 2.0, zero_var_step_pp: float = 5.0) -> dict:
    """Empirical full-bank recent-level drift hint comparing latest k_rec vs earlier history (Welch SE + zero-variance step)."""
    n = len(y_vals)
    if n < k_rec + 7:
        return dict(
            checked=False, shifted=False, t_stat=0.0, recent5_mean=None, earlier_mean=None,
            delta_pp=0.0, direction="stable", zero_variance_step=False, scope="full_bank_heuristic", message="",
        )
    rec = [float(v) for v in y_vals[-k_rec:]]
    old = [float(v) for v in y_vals[:-k_rec]]
    mr, mo = mean(rec), mean(old)
    delta = mr - mo
    direction = "up" if delta > 0 else ("down" if delta < 0 else "stable")
    var_o = sum((v - mo) ** 2 for v in old) / max(1, len(old) - 1)
    var_r = sum((v - mr) ** 2 for v in rec) / max(1, len(rec) - 1)
    se = math.sqrt(max(var_o, 0.0) / len(old) + max(var_r, 0.0) / len(rec))
    if se <= 1e-6:
        shifted = abs(delta) >= float(zero_var_step_pp)
        msg = ""
        if shifted:
            trend = "升高" if delta > 0 else "下降"
            msg = (
                f"近期水位经验漂移提示（全库状态，不改写主票）：最近 {k_rec} 条均值 {mr:.1f}% 较更早 {len(old)} 条均值 {mo:.1f}% "
                f"{trend} {abs(delta):.1f} 点（两组内几乎无波动）。请结合近期参考水位复看，勿单看历史总均值。"
            )
        return dict(
            checked=True,
            shifted=shifted,
            t_stat=None if shifted else 0.0,
            recent5_mean=round(mr, 2),
            earlier_mean=round(mo, 2),
            delta_pp=round(delta, 2),
            direction=direction if shifted else "stable",
            zero_variance_step=shifted,
            scope="full_bank_heuristic",
            message=msg,
        )
    t_stat = delta / se
    shifted = abs(t_stat) >= t_thr
    msg = ""
    if shifted:
        trend = "升高" if delta > 0 else "下降"
        msg = (
            f"近期水位经验漂移提示（全库状态，不改写主票）：最近 {k_rec} 条均值 {mr:.1f}% 较更早 {len(old)} 条均值 {mo:.1f}% "
            f"{trend} {abs(delta):.1f} 点（参考差值比 {t_stat:+.2f}）。若账号近期换了题材或风格，请结合近期水位参考值。"
        )
    return dict(
        checked=True,
        shifted=shifted,
        t_stat=round(t_stat, 2),
        recent5_mean=round(mr, 2),
        earlier_mean=round(mo, 2),
        delta_pp=round(delta, 2),
        direction=direction if shifted else "stable",
        zero_variance_step=False,
        scope="full_bank_heuristic",
        message=msg,
    )


def fit_diagnostic(rows: list[dict], mode: str, track: str = "talk") -> dict:
    """Empirical direction & stability self-check (handles constant features and near-collinear cancelling columns)."""
    n = len(rows)
    if n < 8 or mode not in MODES:
        return dict(
            status="too_small",
            n=n,
            mode=mode,
            track=track,
            rho=None,
            mae=None,
            baseline_mae=None,
            past_mae=None,
            ill_conditioned=False,
            recommended_mode=None,
            recommended_note="",
            message=f"当前仅 {n} 条历史，方向检查需至少 8 条（10 条以上启用反号经验预警）。",
        )
    ys = [float(r["y"]) for r in rows]
    total_y = sum(ys)
    loo_means = [(total_y - ys[i]) / (n - 1) for i in range(n)]
    base_mae = mean(abs(lm - y) for lm, y in zip(loo_means, ys))

    def _loo_eval(md: str) -> dict | None:
        try:
            preds = []
            ill_n = 0
            degen_n = 0
            min_csd = 999.0
            for i in range(n):
                tr = rows[:i] + rows[i + 1 :]
                f0 = {k: v for k, v in rows[i].items() if k != "y"}
                det = score_detail(tr, f0, account.ranking_mode(rows, track, md))
                preds.append(det["pred"])
                if det.get("ill_conditioned"):
                    ill_n += 1
                if det.get("degenerate_zero_signal"):
                    degen_n += 1
                if not det.get("degenerate_zero_signal"):
                    min_csd = min(min_csd, float(det.get("combined_sd", 0.0)))
            max_dev = max(abs(p - lm) for p, lm in zip(preds, loo_means))
            mae_v = mean(abs(p - y) for p, y in zip(preds, ys))
            unident = (degen_n == n) or (max_dev < 1e-6)
            rho_v = None if unident else _spearman(preds, ys)
            # Forward past-only MAE (from index 5 onward) for leakage-free companion check
            past_errs = []
            simulation = account.Session()
            use_account = account.available(rows, md) and track != "other"
            for i in range(5, n):
                f0 = {k: v for k, v in rows[i].items() if k != "y"}
                adjusted = simulation.forecast(rows[:i], f0, track, md, None) if use_account else None
                pred = adjusted["pred"] if adjusted else score(rows[:i], f0, md)
                past_errs.append(abs(pred - ys[i]))
            past_mae_v = mean(past_errs) if past_errs else None
            return dict(
                rho=rho_v, mae=mae_v, past_mae=past_mae_v,
                unidentifiable=unident, ill_conditioned=(ill_n > 0),
                min_combined_sd=0.0 if min_csd >= 998.0 else round(min_csd, 6),
            )
        except Exception:
            return None

    cur = _loo_eval(mode)
    if cur is None:
        return dict(
            status="too_small", n=n, mode=mode, track=track, rho=None, mae=None,
            baseline_mae=round(base_mae, 3), past_mae=None, ill_conditioned=False,
            recommended_mode=None, recommended_note="", message="",
        )

    mae = cur["mae"]
    rho = cur["rho"]
    past_mae = cur["past_mae"]

    # Check other available offline modes in the same bank (must be well-conditioned & identifiable)
    rec_mode = None
    best_rho = -2.0 if rho is None else rho
    for cand in ("M4e", "HX-M5", "noQ"):
        if cand == mode:
            continue
        if cand == "HX-M5" and not has_hx(rows):
            continue
        if cand == "noQ" and not has_embeddings(rows):
            continue
        st = _loo_eval(cand)
        if st and not st["unidentifiable"] and not st["ill_conditioned"] and st["rho"] is not None:
            if st["rho"] >= max(0.15, best_rho + 0.15) and st["mae"] < mae:
                best_rho = st["rho"]
                rec_mode = cand

    rec_note = (
        f"同库离线对比中 {rec_mode} 方向更贴合（仍需在新一批独立作品上验证，不能仅凭同库证明有效）。"
        if rec_mode
        else ""
    )

    if cur["unidentifiable"]:
        status = "unidentifiable"
        msg = f"特征无变化，方向不可辨识：本库 {n} 条中 {mode} 退化为留一均值（MAE {mae:.2f}，均值基线 {base_mae:.2f}），无法判断赛道是否适配。{rec_note}"
    elif cur["ill_conditioned"]:
        status = "caution"
        msg = (
            f"数值稳定性提示（经验规则）：本库 {n} 条中 {mode} 特征高度共线抵消（最小合成标准差 {cur['min_combined_sd']:.4f}），"
            f"微小波动可能导致预测剧烈跳变，暂不建议直接采信。{rec_note}"
        )
    elif n >= 10 and (rho < -0.10 or mae > base_mae + 1.0):
        status = "mismatch"
        msg = (
            f"错赛道或反号经验预警：本库 {n} 条留一相关系数为 {rho:+.2f}（MAE {mae:.2f}，均值基线 {base_mae:.2f}）。"
            f"说明本号规律可能与当前赛道包不一致，暂不建议直接采信此分选片。{rec_note or '建议核对内容赛道或改用其他模式。'}"
        )
    elif n < 10 or rho < 0.15 or mae > base_mae + 0.3:
        status = "caution"
        msg = f"方向信号偏弱（经验规则）：本库 {n} 条留一相关系数为 {rho:+.2f}（MAE {mae:.2f}，均值基线 {base_mae:.2f}）。建议继续积累样本或结合人眼复看。{rec_note}"
    else:
        status = "ok"
        msg = f"方向自检通过（经验规则）：本库 {n} 条留一相关系数 {rho:+.2f}（MAE {mae:.2f}，均值基线 {base_mae:.2f}）。"

    return dict(
        status=status,
        n=n,
        mode=mode,
        track=track,
        rho=None if rho is None else round(rho, 3),
        mae=round(mae, 3),
        baseline_mae=round(base_mae, 3),
        past_mae=None if past_mae is None else round(past_mae, 3),
        ill_conditioned=cur["ill_conditioned"],
        min_combined_sd=cur["min_combined_sd"],
        recommended_mode=rec_mode,
        recommended_note=rec_note,
        message=msg.strip(),
    )


def diagnose_structured(train: list[dict], f: dict) -> list[dict]:
    """Return verifiable editing hypotheses separated from formula contributions (fold-only best group)."""
    items = []
    if "q" in f and full(train):
        best = sorted(train, key=lambda a: a["y"])[: min(8, len(train) // 2)]
        for k, sg in RULES["signs_q9"].items():
            mu = mean(t["q"][k] for t in best)
            gap = sg * (f["q"][k] - mu) / RULES["max_q9"][k]
            if gap > 0.06:
                items.append((
                    gap,
                    dict(
                        key=k,
                        label=RULES["q9_labels_zh"][k],
                        score=round(float(f["q"][k]), 2),
                        low_jump_mean=round(float(mu), 2),
                        question=_HYPOTHESIS_QUESTIONS[k],
                        evidence_window="0.00–2.00s（整段聚合，无帧级时序定位）",
                        kind="verifiable_hypothesis",
                    ),
                ))
        return [v for _, v in sorted(items, key=lambda pair: pair[0], reverse=True)[:2]]
    if "hq" in f and has_hx_full(train):
        best = sorted(train, key=lambda a: a["y"])[: min(8, len(train) // 2)]
        for k, spec in HX_RULES["hypotheses"].items():
            sg = float(spec["sign"])
            mu = mean(t["hq"][k] for t in best)
            gap = sg * (f["hq"][k] - mu) / 2.0
            if gap > 0.08:
                items.append((
                    gap,
                    dict(
                        key=k,
                        label=spec["label"],
                        score=round(float(f["hq"][k]), 2),
                        low_jump_mean=round(float(mu), 2),
                        question=spec["question"],
                        evidence_window="0.00–2.00s（整段聚合，无帧级时序定位）",
                        kind="verifiable_hypothesis",
                    ),
                ))
        return [v for _, v in sorted(items, key=lambda pair: pair[0], reverse=True)[:3]]
    return []


def diagnose(train: list[dict], f: dict) -> list[str]:
    return [
        f"{it['label']} · 本条 {it['score']:.2f} / 低跳出组 {it['low_jump_mean']:.2f}（{it['evidence_window']}）。{it['question']}"
        for it in diagnose_structured(train, f)
    ]


def receipt(train: list[dict], f: dict, mode: str, orig_indices: list[int] | None = None) -> dict:
    det = score_detail(train, f, mode)
    hyps = diagnose_structured(train, f) if mode in ("F1y", "HX-F1") else []
    shift = regime_shift_check([r["y"] for r in train])
    rec_pred = None
    if shift["shifted"] and shift["recent5_mean"] is not None:
        rec_pred = round(max(0.0, min(100.0, det["pred"] + (shift["recent5_mean"] - det["avg"]))), 4)
    stability_warning = (
        "特征高度共线抵消（合成标准差偏小），微小波动可能导致预测剧烈跳变，建议结合人工复看或弃权。"
        if det.get("ill_conditioned")
        else ""
    )
    return dict(
        mode=mode,
        n=len(train),
        pred=det["pred"],
        raw_pred=det["raw_pred"],
        avg=det["avg"],
        clamp_delta_pp=det["clamp_delta_pp"],
        contributions=det["contributions"],
        contributions_note="以上为数学公式对本条估值的精确拆分（各项相加 + 边界截断项 = 估计值 − 历史均值），不是观众离开的因果原因。",
        combined_sd=det.get("combined_sd", 0.0),
        sensitivity_pp_per_01sd=det.get("sensitivity_pp_per_01sd", 0.0),
        ill_conditioned=det.get("ill_conditioned", False),
        stability_warning=stability_warning,
        a=f["a"],
        x=f["x"],
        am=mean(r["a"] for r in train),
        xm=mean(r["x"] for r in train),
        hx=f.get("hx"),
        op=f["op"],
        hypotheses=hyps,
        hints=[f"{it['label']} · 本条 {it['score']:.2f} / 低跳出组 {it['low_jump_mean']:.2f}。{it['question']}" for it in hyps],
        neighbors=nearest_neighbors(train, f, orig_indices=orig_indices, k=3) if mode in ("F1y", "noQ") else [],
        level_shift=shift,
        recent_anchored_pred=rec_pred,
    )


def replay(rows: list[dict], mode: str, kind: str = "past", split: int = 16, *, window: str = "", track: str = "talk") -> dict:
    """Replay bank under 'past' (default, earlier only), 'hold' (fixed prefix), or 'loo' (research only)."""
    require(mode in MODES, "不支持的回放模式")
    require(kind in ("loo", "past", "hold"))
    if mode == "F1y":
        require(full(rows), "完整模式需要每条历史的问卷和声音向量")
    elif mode == "noQ":
        require(has_embeddings(rows), "声学近邻模式需要每条历史的声音向量")
    elif mode == "HX-M5":
        require(has_hx(rows), "戏曲离线模式需要每条历史的 4 项视觉特征")
    elif mode == "HX-F1":
        require(has_hx_full(rows), "戏曲完整模式需要每条历史的 4 项视觉特征与 13 题观察答卷")
    if kind == "hold":
        require(5 <= split < len(rows), "分界需要至少 5 条历史，且留有测试片")
    peer_mode = "HX-M5" if mode in HX_MODES else "M4e"
    out = []
    m4e_errs = []
    r5_errs = []
    win_m4e = 0
    tie_m4e = 0
    session = account.Session()
    frozen = []
    eligible = account.available(rows,mode) and track != "other"
    peer_eligible = account.available(rows,peer_mode) and track != "other" and kind != "loo"
    for i, r in enumerate(rows):
        if kind == "loo":
            train = rows[:i] + rows[i + 1 :]
            orig_idx = [j + 1 for j in range(len(rows)) if j != i]
        elif kind == "past":
            train = rows[:i]
            orig_idx = list(range(1, i + 1))
        else:
            if i < split:
                continue
            train = rows[:split]
            orig_idx = list(range(1, split + 1))
        if len(train) < 5:
            continue
        f = {k: v for k, v in r.items() if k != "y"}
        z = receipt(train, f, mode, orig_indices=orig_idx)
        if eligible and kind != "loo":
            account.apply(z,train,f,track,session)
            if kind == "past":
                fixed = session.forecast(rows[:5],f,track,mode,0.)
                frozen.append(abs(fixed["pred"]-r["y"]))
        err = abs(z["pred"] - r["y"])
        r5_pred = mean(tr["y"] for tr in train[-5:])
        r5_err = abs(r5_pred - r["y"])
        r5_errs.append(r5_err)
        if mode == peer_mode:
            m4e_pred = z["pred"]
        elif peer_eligible:
            m4e_pred = session.forecast(train,f,track,peer_mode,None)["pred"]
        else:
            m4e_pred = score(train, f, peer_mode)
        m4e_err = abs(m4e_pred - r["y"])
        m4e_errs.append(m4e_err)
        if err < m4e_err - 1e-12:
            win_m4e += 1
        elif abs(err - m4e_err) <= 1e-12:
            tie_m4e += 1
        z.update(idx=i + 1, y=r["y"], error=err, recent5_pred=r5_pred, m4e_pred=m4e_pred, m4e_error=m4e_err)
        out.append(z)
    require(out, "至少需要 6 条同账号历史才能回放")
    ref_counts = [z["n"] for z in out]
    return dict(
        rows=out,
        mae=mean(z["error"] for z in out),
        within=sum(z["error"] <= 3 for z in out),
        baseline=mean(abs(z["avg"] - z["y"]) for z in out),
        recent5_mae=mean(r5_errs),
        recent5_within=sum(e <= 3 for e in r5_errs),
        m4e_mae=mean(m4e_errs),
        m4e_within=sum(e <= 3 for e in m4e_errs),
        offline_peer_mode=peer_mode,
        win_vs_m4e=win_m4e,
        tie_vs_m4e=tie_m4e,
        win_vs_recent5=sum(z["error"] < re - 1e-12 for z, re in zip(out, r5_errs)),
        ref_n_range=[min(ref_counts), max(ref_counts)],
        window=window or "user supplied historical",
        track=track,
        n=len(out),
        total_bank=len(rows),
        account_loop=(dict(n=len(out),recipe=account.RECIPE,mae=mean(z["error"] for z in out),
                           raw_mae=mean(abs(z["account_loop"]["raw"]-z["y"]) for z in out),
                           frozen_mae=mean(frozen),mean_mae=mean(abs(z["avg"]-z["y"]) for z in out),
                           recent5_mae=mean(r5_errs)) if frozen else None),
        kind=kind,
        mode=mode,
        fit_diagnostic=fit_diagnostic(rows, mode, track=track),
        level_shift=regime_shift_check([r["y"] for r in rows]),
    )


def describe(loc: dict) -> dict:
    require(
        loc["audio_status"] == "ok" and loc["rms_db_s1"] is not None and loc["rms_db_s1"] > -119,
        "首秒缺少有效声音，口播公式不出数，请用通用放映厅",
    )
    return dict(
        src=loc["source_sha256"],
        op=loc["opening_sha256"],
        vis=loc["video_sha16"],
        a=loc["rms_db_s1"],
        x=loc["x2_contrast"],
        **({"mem":loc["mem"]} if "mem" in loc else {}),
    )


def embed_only(video: Path, d: Path, f: dict) -> dict:
    """Compute local YAMNet 2-window embedding with zero external network calls."""
    model = DATA / "yamnet.onnx"
    require(model.is_file(), "本机缺少 personal-data 目录下的 yamnet.onnx 模型")
    require(m.sha256_file(model) == MODEL, "声音模型校验失败")
    loc = m.extract_local_2s(video, d, False)
    require(f == describe(loc), "输入发生变化，停止请求")
    speech = []
    vec = m.yamnet_embed_2w(loc["w1_bytes"], loc["w2_bytes"], False, model, speech_out=speech)
    require(len(vec) == 1024 and abs(float(vec @ vec) - 1.0) < 0.001)
    return dict(f, e=vec.tolist(), **({"speech":speech} if speech else {}))


def complete(video: Path, d: Path, f: dict, grant: bool, api_key: str | None = None) -> dict:
    require(grant is True, "未获本次授权")
    model = DATA / "yamnet.onnx"
    require(model.is_file(), "本机缺少 personal-data 目录下的 yamnet.onnx 模型")
    require(m.sha256_file(model) == MODEL, "声音模型校验失败")
    loc = m.extract_local_2s(video, d, True)
    require(f == describe(loc), "输入发生变化，停止请求")
    speech = []
    vec = m.yamnet_embed_2w(loc["w1_bytes"], loc["w2_bytes"], False, model, speech_out=speech)
    require(len(vec) == 1024 and abs(float(vec @ vec) - 1.0) < 0.001)
    key = _resolve_key(api_key)
    require(key, "尚未配置临时 Gemini Key")
    # Never pass filenames, history or outcomes to the remote service.
    try:
        ans = m.call_t2_rubric(key, loc["clip_path"], loc["frames"], RULES["q10_questions"])
    except Exception:
        raise ValueError("问卷未成功，可能已计费。未自动重试或换算法") from None
    q = {k: ans[k] for k in RULES["signs_q9"]}
    summary_q(q)
    return dict(f, e=vec.tolist(), q=q, inputs=[m.sha256_file(z) for z in [loc["clip_path"], *loc["frames"]]], **({"speech":speech} if speech else {}))


def describe_hx(video: Path, loc: dict) -> dict:
    """Describe one clip for Huaguxi/performance modes (allows silent intro while keeping strict 2s boundary)."""
    a_val = float(loc["rms_db_s1"]) if (loc["audio_status"] == "ok" and loc["rms_db_s1"] is not None) else -120.0
    hx = validate_hx(m.extract_hx_visual_2s(video))
    return dict(
        src=loc["source_sha256"],
        op=loc["opening_sha256"],
        vis=loc["video_sha16"],
        a=a_val,
        x=loc["x2_contrast"],
        hx=hx,
        **({"mem":loc["mem"]} if "mem" in loc else {}),
    )


def complete_hx(video: Path, d: Path, f: dict, grant: bool, api_key: str | None = None) -> dict:
    """Run 13-question Huaguxi rubric via gemini-decision-1 (no yamnet.onnx required)."""
    require(grant is True, "未获本次授权")
    loc = m.extract_local_2s(video, d, True)
    require(f["src"] == loc["source_sha256"] and f["op"] == loc["opening_sha256"], "输入发生变化，停止请求")
    key = _resolve_key(api_key)
    require(key, "尚未配置临时 Gemini Key")
    try:
        ans = m.call_t2_rubric(key, loc["clip_path"], loc["frames"], HX_RULES["questions"])
    except Exception:
        raise ValueError("戏曲观察问卷未成功，可能已计费。未自动重试或换算法") from None
    hq = {k: float(ans[k]) for k in HX_RULES["observe_keys"]}
    summary_hx_q(hq)
    hb = max(0.0, min(100.0, float(ans["hx_jump_2s_bin"]) * 5.0))
    return dict(f, hq=hq, hb=round(hb, 4), inputs=[m.sha256_file(z) for z in [loc["clip_path"], *loc["frames"]]])


def submit(video: Path, rows: list[dict], mode: str, grant: bool = False, api_key: str | None = None, *, meta=None) -> dict:
    require(mode in MODES, "不支持的试映模式")
    with tempfile.TemporaryDirectory() as td:
        loc = m.extract_local_2s(video, Path(td))
        f = describe_hx(video, loc) if mode in HX_MODES else describe(loc)
        exact = [i for i, r in enumerate(rows) if r["src"] == f["src"]]
        if exact:
            i = exact[0]
            row = rows[i]
            require(len(rows) >= 6, "这条是库里的旧片。需要另外 5 条做参照，请补到 6 条，或直接试一条新片。")
            tr = rows[:i] + rows[i + 1 :]
            orig_idx = [j + 1 for j in range(len(rows)) if j != i]
            require(f["op"] == row["op"], "当前解码与建库版本不同，请核对环境")
            if mode == "F1y":
                require(full(rows), "完整模式需要每条历史的问卷和声音向量")
                f.update(q=row["q"], e=row["e"])
            elif mode == "noQ":
                require(has_embeddings(rows), "声学近邻模式需要每条历史的声音向量")
                f.update(e=row["e"])
            elif mode == "HX-M5":
                require(has_hx(rows), "戏曲离线模式需要每条历史的 4 项视觉特征")
                f["hx"] = row["hx"]
            elif mode == "HX-F1":
                require(has_hx_full(rows), "戏曲完整模式需要每条历史的 4 项视觉特征与 13 题观察答卷")
                f.update(hx=row["hx"], hq=row["hq"], hb=row["hb"])
            res = receipt(tr, f, mode, orig_indices=orig_idx)
            return dict(res, historical=True, idx=i + 1, y=row["y"], error=abs(res["pred"] - row["y"]))
        require(len(rows) >= 5, "请先建立本机个人库")
        require(not any(r["op"] == f["op"] or r["vis"] == f["vis"] for r in rows), "开头与历史片重复，已拦截。请用原文件回放")
        bank_sha = m.canonical_sha256(rows)
        if meta is None and account.available(rows, mode):
            meta = bank_meta()
        if meta is not None:
            from . import feedback
            require(meta["rows"] == rows, "旧片库已变化，请刷新")
            validate_track_mode(meta["track"], mode)
            scope = feedback._scope(meta, bank_sha)
        def check_scope(result):
            if meta is not None:
                require(result.get("scope_sha", scope) == scope, "这张票来自另一批历史或赛道，请使用原来的库查看。")
                if account.available(rows,mode) and meta["track"] != "other":
                    require(result.get("scope_sha") == scope and "account_loop" in result,
                            "这是旧版票据，请保留原票，在独立目录使用新版。")
        name = f"{f['op']}-{mode}-{bank_sha[:12]}.json"
        store = DATA / "tickets" / name
        legacy_store = DATA / "tickets" / f"{f['op']}-{mode}.json"
        ignored_stale: list[str] = []
        if store.exists():
            saved = load(store)
            require(saved["f"]["src"] == f["src"], "开头和此前封存的版本相同，请核对原片")
            require(saved.get("bank") == bank_sha, "历史库摘要不匹配，旧库票据不可作为当前库结果")
            out = dict(saved["result"], existing=True, bank_sha=bank_sha)
            check_scope(out)
            out.setdefault("op", saved["f"]["op"])
            return out
        if legacy_store.exists():
            try:
                old_saved = load(legacy_store)
                if old_saved.get("bank") == bank_sha and old_saved["f"]["src"] == f["src"]:
                    out = dict(old_saved["result"], existing=True, bank_sha=bank_sha)
                    check_scope(out)
                    out.setdefault("op", old_saved["f"]["op"])
                    return out
                ignored_stale.append(legacy_store.name)
            except Exception:
                ignored_stale.append(legacy_store.name)
        if mode == "F1y":
            msg = ready(rows, "F1y", api_key=api_key)
            require(not msg, msg)
            f = complete(video, Path(td), f, grant, api_key=api_key)
        elif mode == "noQ":
            msg = ready(rows, "noQ")
            require(not msg, msg)
            f = embed_only(video, Path(td), f)
        elif mode == "HX-F1":
            msg = ready(rows, "HX-F1", api_key=api_key)
            require(not msg, msg)
            f = complete_hx(video, Path(td), f, grant, api_key=api_key)
        train = rows
        if meta and meta["track"] != "other" and account.available(rows,mode):
            from .live80 import settled
            additions = settled(meta, mode, exclude=f)
            require(account.available([f],mode), "新片开场特征不完整，请检查本机模型与解码环境。")
            train = rows+additions
        answer = receipt(train, f, mode, orig_indices=list(range(1,len(train)+1)))
        if meta:
            answer["scope_sha"] = scope
            account.apply(answer,train,f,meta["track"])
        if "account_loop" in answer:
            from .evidence import compare
            initial = account.Session().forecast(rows,f,meta["track"],mode,None)
            answer["account_loop"]["controls"] = account.check_controls(dict(
                initial=initial["pred"], recent5=mean(r["y"] for r in train[-5:]),
                mean=mean(r["y"] for r in train), added=len(train)-len(rows)))
            answer["audience_review"] = compare(train,f,meta["track"],mode)
            rank_mode = account.ranking_mode(rows,meta["track"],mode)
            if rank_mode != mode:
                rank = score_detail(train,f,rank_mode)
                answer["account_loop"].update(rank_mode=rank_mode, rank_score=rank["pred"],
                    rank_unstable=bool(rank["ill_conditioned"] or rank["combined_sd"] == 0))
            answer["hints"] = answer["audience_review"]["questions"]
            answer["reference_sha"] = m.canonical_sha256([account.RECIPE,meta["track"],train])
        result = dict(
            answer,
            historical=False,
            ticket=name,
            bank_sha=bank_sha,
            ignored_stale_tickets=ignored_stale,
            created=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        )
        write_once(store, dict(recipe=RECIPE, bank=bank_sha, f=f, result=result))
        return result


def dual_head_pk(
    candidates: list[dict],
    *,
    risk_margin_pp: float = 1.5,
    best_margin_pp: float = 1.5,
    track: str | None = None,
    primary_mode: str | None = None,
    bank_sha: str | None = None,
) -> dict:
    """Dual-head PK over 2–8 distinct candidate clips with explicit conflict abstention (52-E).

    - Never recommends the SAME candidate as both 'best to publish' and 'highest risk to rework'.
    - Never silently discards HX modes when mixed with Talk modes unless `track` or `primary_mode` is explicitly chosen.
    - Always preserves all raw mode rankings and original scores.
    """
    require(isinstance(candidates, list) and 2 <= len(candidates) <= 8, "双头 PK 支持 2 至 8 条不同候选开头")
    require(type(risk_margin_pp) in (int, float) and math.isfinite(risk_margin_pp) and risk_margin_pp >= 0, "排雷弃权阈值无效")
    require(type(best_margin_pp) in (int, float) and math.isfinite(best_margin_pp) and best_margin_pp >= 0, "挑优弃权阈值无效")
    if track is not None:
        require(str(track) in VALID_TRACKS, "不支持的内容赛道")
    if primary_mode is not None:
        require(str(primary_mode) in MODES, "不支持的主对比模式")

    seen_ids: set[str] = set()
    seen_ops: set[str] = set()
    clean: list[dict] = []
    for idx, item in enumerate(candidates):
        require(isinstance(item, dict), "候选条目格式无效")
        cid = str(item.get("id") or item.get("label") or "").strip()[:80]
        require(bool(cid), f"第 {idx + 1} 条候选缺少名称")
        require(cid not in seen_ids, "候选名称重复，请区分后再比")
        seen_ids.add(cid)
        op = item.get("op") or item.get("opening")
        op_s = str(op).strip().lower() if op is not None else ""
        if op_s:
            for prev in seen_ops:
                if op_s == prev or (min(len(op_s), len(prev)) >= 8 and (op_s.startswith(prev) or prev.startswith(op_s))):
                    raise ValueError("检测到重复或前缀冲突的开头指纹，拒绝把同开头计作多条候选")
            seen_ops.add(op_s)
        raw_scores = item.get("scores")
        require(isinstance(raw_scores, dict) and raw_scores, "候选缺少有效分值")
        sc: dict[str, float] = {}
        for mk, mv in raw_scores.items():
            if mk in MODES and mv is not None:
                sc[mk] = value(mv, 0, 100)
        require(bool(sc), "候选缺少可比模式分值")
        clean.append(dict(id=cid, op=op_s or None, scores=sc))

    shared_all = [md for md in MODES if all(md in c["scores"] for c in clean)]
    require(bool(shared_all), "所有候选至少需要拥有 1 个共同的试映模式（如都跑过 M4e、noQ、F1y、HX-M5 或 HX-F1）")

    def _pick(mode_name: str, *, highest: bool, margin: float) -> dict:
        vals = sorted({round(c["scores"][mode_name], 4) for c in clean}, reverse=highest)
        top_v = vals[0]
        tied_ids = sorted(c["id"] for c in clean if round(c["scores"][mode_name], 4) == top_v)
        gap = round(abs(top_v - vals[1]), 4) if len(vals) >= 2 else 0.0
        abstain = False
        reason = None
        if len(tied_ids) > 1:
            abstain = True
            reason = "top_tie" if highest else "bottom_tie"
        elif gap < float(margin) - 1e-9:
            abstain = True
            reason = "below_margin"
        ranking = sorted(
            [dict(id=c["id"], pred_pct=round(c["scores"][mode_name], 2)) for c in clean],
            key=lambda r: (-r["pred_pct"], r["id"]) if highest else (r["pred_pct"], r["id"]),
        )
        return dict(
            mode=mode_name,
            pick=None if abstain else tied_ids[0],
            tied_ids=tied_ids,
            score_pct=round(top_v, 2),
            gap_pp=round(gap, 2),
            margin_pp=float(margin),
            abstain=abstain,
            abstain_reason=reason,
            ranking=ranking,
        )

    raw_by_mode = {
        md: dict(
            best=_pick(md, highest=False, margin=float(best_margin_pp)),
            risk=_pick(md, highest=True, margin=float(risk_margin_pp)),
        )
        for md in shared_all
    }

    # Determine active scope
    shared = list(shared_all)
    if primary_mode is not None:
        require(primary_mode in shared_all, f"并非所有候选都包含指定主模式 {primary_mode}")
        shared = [primary_mode]
    elif track is not None:
        allowed_m = TRACKS[track]["modes"]
        scoped = [md for md in shared_all if md in allowed_m]
        require(bool(scoped), f"所选赛道 {track} 与候选共同模式无交集")
        shared = scoped

    has_talk = any(md in TALK_MODES for md in shared)
    has_hx_m = any(md in HX_MODES for md in shared)

    # 52-E: Mixed talk + HX modes without explicit track/primary_mode -> NEVER silently prefer talk!
    if has_talk and has_hx_m:
        talk_risk_m = "F1y" if "F1y" in shared else ("M4e" if "M4e" in shared else "noQ")
        hx_m = "HX-F1" if "HX-F1" in shared else "HX-M5"
        r_talk = raw_by_mode[talk_risk_m]["risk"]
        b_talk = raw_by_mode[talk_risk_m]["best"]
        r_hx = raw_by_mode[hx_m]["risk"]
        b_hx = raw_by_mode[hx_m]["best"]
        note = (
            f"判断冲突，暂不推荐：候选同时包含不同赛道体系模式（{'、'.join(shared)}）且未指定主赛道/主模式，"
            f"系统不会静默优先口播或戏曲；已保留全部原始分数，请先明确本次赛道主方法。"
        )
        return dict(
            schema="personal-dual-head-pk-v2",
            n_candidates=len(clean),
            shared_modes=shared,
            all_shared_modes=shared_all,
            track=track,
            primary_mode=primary_mode,
            bank_sha=bank_sha,
            same_mode_fallback=False,
            conflict=True,
            conflict_reason="cross_track_mode_conflict",
            verdict="conflict_abstain",
            risk_head=dict(r_talk, mode="conflict", pick=None, abstain=True, abstain_reason="cross_track_conflict"),
            best_head=dict(b_talk, mode="conflict", pick=None, abstain=True, abstain_reason="cross_track_conflict"),
            raw_risk_head=dict(talk=r_talk, huaguxi=r_hx),
            raw_best_head=dict(talk=b_talk, huaguxi=b_hx),
            raw_by_mode=raw_by_mode,
            note=note,
            disclaimer="仅用于不同开头间的诊断排序（排雷/挑优），不构成同母片微剪的因果胜率保证。",
        )

    if has_talk:
        risk_mode = "F1y" if "F1y" in shared else ("M4e" if "M4e" in shared else "noQ")
        best_mode = "noQ" if "noQ" in shared else ("F1y" if "F1y" in shared else "M4e")
    else:
        risk_mode = "HX-F1" if "HX-F1" in shared else "HX-M5"
        best_mode = risk_mode

    raw_risk = raw_by_mode[risk_mode]["risk"]
    raw_best = raw_by_mode[best_mode]["best"]
    same_mode = risk_mode == best_mode

    # 52-E: Same candidate picked as BOTH best AND risk -> explicit conflict abstention, preserving raw scores!
    if (not raw_risk["abstain"]) and (not raw_best["abstain"]) and raw_risk["pick"] == raw_best["pick"]:
        note = (
            f"判断冲突，暂不推荐：排雷头（{risk_mode}）与挑优头（{best_mode}）同时选中了「{raw_risk['pick']}」，"
            f"两套方法方向相反，已保留原始分数供人工复看开头。"
        )
        return dict(
            schema="personal-dual-head-pk-v2",
            n_candidates=len(clean),
            shared_modes=shared,
            all_shared_modes=shared_all,
            track=track,
            primary_mode=primary_mode,
            bank_sha=bank_sha,
            same_mode_fallback=same_mode,
            conflict=True,
            conflict_reason="same_candidate_both_heads",
            verdict="conflict_abstain",
            risk_head=dict(raw_risk, pick=None, abstain=True, abstain_reason="head_conflict"),
            best_head=dict(raw_best, pick=None, abstain=True, abstain_reason="head_conflict"),
            raw_risk_head=raw_risk,
            raw_best_head=raw_best,
            raw_by_mode=raw_by_mode,
            note=note,
            disclaimer="仅用于不同开头间的诊断排序（排雷/挑优），不构成同母片微剪的因果胜率保证。",
        )

    note = (
        f"当前仅共有 {shared[0]} 模式，排雷头与挑优头均回退至 {risk_mode}；如同时跑过 F1y 与 noQ 会自动分头裁决。"
        if same_mode
        else f"已分头裁决：排雷头采用 {risk_mode}，挑优头采用 {best_mode}（基于单作者历史快照回放差异设定的研究启发式，非通用承诺）。"
    )
    return dict(
        schema="personal-dual-head-pk-v2",
        n_candidates=len(clean),
        shared_modes=shared,
        all_shared_modes=shared_all,
        track=track,
        primary_mode=primary_mode,
        bank_sha=bank_sha,
        same_mode_fallback=same_mode,
        conflict=False,
        conflict_reason=None,
        verdict="decided" if (not raw_risk["abstain"] or not raw_best["abstain"]) else "abstain",
        risk_head=raw_risk,
        best_head=raw_best,
        raw_risk_head=raw_risk,
        raw_best_head=raw_best,
        raw_by_mode=raw_by_mode,
        note=note,
        disclaimer="仅用于不同开头间的诊断排序（排雷/挑优），不构成同母片微剪的因果胜率保证。",
    )
