"""Pure-Stdlib Fast-Brain Causal Retention X-Ray (`gemini-decision-1` v1beta) + Dual-Brain AND Gate (v2.0.0).

Zero third-party Python dependencies (pure Python stdlib + FFmpeg/FFprobe).
- Physically truncates strictly causal prefixes [0..t_sec) with stripped metadata so the model NEVER sees
  future seconds beyond t_sec.
- Injects a pure-FFmpeg 5-frame horizontal motion strip for <=6.0s checkpoints (or short profiles) to cure
  1-FPS micro-motion blindness without requiring Pillow.
- Calls Google Gemini Decisions API (`POST /v1beta/decisions`, `gemini-decision-1`, 0 output tokens,
  zero silent retries) via pure stdlib urllib with API key sent in request header (never in URL).
- Provides `combine_dual_brain_gate(...)` to fuse Fast Brain (Jev causal curve) + Slow Brain
  (Shine 0-2s shortboard + 2-5s continuity diagnosis) into one explicit AND-gate verdict.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
import pathlib
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any

DECISION_MODEL_ID = "gemini-decision-1"
DECISION_API_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
PRICE_PER_1M_INPUT_USD = 0.10

PROFILE_DEFAULT_CPS: dict[str, list[float]] = {
    "universal_short": [2.0, 3.5, 5.0],
    "narrative_drama": [2.0, 3.5, 5.0, 7.0, 9.0, 10.5],
    "long_form": [4.0, 8.0, 12.0, 20.0, 35.0],
}


def _find_bin(name: str) -> str:
    p = shutil.which(name)
    if p:
        return p
    raise RuntimeError(f"未找到 {name}，请先安装 FFmpeg 并加入 PATH。")


def probe_video_info(mp4_path: pathlib.Path) -> dict[str, Any]:
    ffprobe = _find_bin("ffprobe")
    src = pathlib.Path(mp4_path).resolve(strict=True)
    raw = subprocess.check_output(
        [
            ffprobe, "-protocol_whitelist", "file", "-v", "error",
            "-show_entries", "format=duration:stream=codec_type",
            "-of", "json", str(src),
        ],
        timeout=30,
    ).decode("utf-8")
    meta = json.loads(raw)
    dur = float(((meta.get("format") or {}).get("duration")) or 0.0)
    streams = meta.get("streams") or []
    has_audio = any(str(s.get("codec_type") or "") == "audio" for s in streams)
    return {"duration_s": round(dur, 3), "has_audio": has_audio}


def resolve_checkpoints(duration_s: float, profile: str = "universal_short", checkpoints: list[float] | None = None) -> list[float]:
    if profile not in PROFILE_DEFAULT_CPS:
        raise ValueError(f"不支持的 profile：{profile}（可选：{', '.join(PROFILE_DEFAULT_CPS)}）。")
    if not math.isfinite(float(duration_s)) or duration_s < 0.95:
        raise ValueError(f"视频时长过短（{duration_s:.2f}s < 0.95s），无法做因果切点扫描。")
    max_valid = round(duration_s - 0.15, 2)
    raw_cps = list(checkpoints) if checkpoints else list(PROFILE_DEFAULT_CPS[profile])
    clean: list[float] = []
    for t in raw_cps:
        ft = round(float(t), 2)
        if not math.isfinite(ft) or ft < 0.8:
            raise ValueError(f"无效切点秒数：{t}（需 >= 0.8s）。")
        if ft <= max_valid:
            clean.append(ft)
    if not clean:
        clean = [max_valid]
    dedup = sorted(set(clean))
    if len(dedup) > 12:
        raise ValueError("单次因果扫描最多支持 12 个切点，避免过度调用。")
    return dedup


def resolve_scope_checkpoints(
    duration_s: float,
    *,
    profile: str = "universal_short",
    scan_scope: str = "5s",
) -> list[float]:
    """Resolve causal checkpoints for web UI scan scopes ('5s' or 'full')."""
    if scan_scope not in ("5s", "full"):
        raise ValueError("scan_scope 仅支持 '5s'（前 5 秒极速扫描）或 'full'（全片逐秒 X 光）。")
    if not math.isfinite(float(duration_s)) or duration_s < 0.95:
        raise ValueError(f"视频时长过短（{duration_s:.2f}s < 0.95s），无法做因果切点扫描。")
    if scan_scope == "5s":
        return resolve_checkpoints(duration_s, profile=profile, checkpoints=[2.0, 3.5, 5.0])
    # Full-video adaptive checkpoints (covers actual full video up to 180s; explicit coverage reported in output)
    cap_end = min(round(duration_s - 0.2, 1), 180.0)
    if cap_end < 0.8:
        cap_end = round(duration_s - 0.15, 2)
    if profile == "long_form":
        if cap_end <= 60.0:
            base = [4.0, 8.0, 12.0, 20.0, 35.0, 50.0]
            raw = [t for t in base if t <= cap_end]
            if not raw or cap_end - raw[-1] >= 4.0:
                raw.append(round(cap_end, 1))
        else:
            raw = [4.0, 10.0, 20.0]
            for k in range(1, 6):
                raw.append(round(20.0 + (cap_end - 20.0) * (k / 5.0), 1))
        return resolve_checkpoints(duration_s, profile=profile, checkpoints=raw[:8])
    if cap_end <= 6.2:
        return resolve_checkpoints(duration_s, profile=profile, checkpoints=[2.0, 3.5, 5.0, round(cap_end, 1)])
    if cap_end <= 18.0:
        step = max(2.0, round((cap_end - 5.0) / 4.0, 1))
        raw = [2.0, 3.5, 5.0]
        cur = 5.0 + step
        while cur < cap_end - 0.8 and len(raw) < 7:
            raw.append(round(cur, 1))
            cur += step
        raw.append(round(cap_end, 1))
        return resolve_checkpoints(duration_s, profile=profile, checkpoints=raw[:8])
    # >18s clip: keep dense 2.0/3.5/5.0 opening plus 4 evenly spaced full-body checkpoints up to cap_end
    raw = [2.0, 3.5, 5.0]
    for k in range(1, 5):
        raw.append(round(5.0 + (cap_end - 5.0) * (k / 4.0), 1))
    return resolve_checkpoints(duration_s, profile=profile, checkpoints=raw[:8])


def build_demo_xray_sample() -> dict[str, Any]:
    """Zero-cost interactive demo payload showing how Jev X-Ray spots a mid-video drop valley.

    Computes `stay_intent_100` using the exact same formula as `analyze_video_xray` and pairs it
    with a matching demo slow-brain 2-5s card so the Dual-Brain banner is 100% self-consistent.
    Explicitly marked `is_demo_sample: True` and never written to the official 24h ledger.
    """
    raw_pts = [
        (2.0, True, 0.68, 0.72, 0.22, 2.7),
        (3.5, True, 0.71, 0.74, 0.20, 2.8),
        (5.0, True, 0.65, 0.68, 0.27, 2.6),
        (8.0, False, 0.40, 0.42, 0.68, 1.6),
        (10.5, False, 0.52, 0.56, 0.45, 2.1),
        (13.0, False, 0.84, 0.82, 0.14, 3.3),
    ]
    curve: list[dict[str, Any]] = []
    for idx, (t_sec, has_strip, keep, cur, drag, sc) in enumerate(raw_pts):
        stay = round(max(0.0, min(100.0, (0.35 * keep + 0.25 * cur + 0.25 * (sc / 4.0) + 0.15 * (1.0 - drag)) * 100.0)), 1)
        delta = round(stay - curve[idx - 1]["stay_intent_100"], 1) if idx > 0 else 0.0
        curve.append({
            "t_sec": t_sec,
            "has_motion_strip": has_strip,
            "stay_intent_100": stay,
            "delta_stay_100": delta,
            "p_keep_watching_next_5s": keep,
            "p_clear_curiosity_pull": cur,
            "p_pacing_drag_or_stall": drag,
            "watch_intent_score_0_4": sc,
        })
    weakest = min(curve, key=lambda p: p["stay_intent_100"])
    avg_stay = round(sum(p["stay_intent_100"] for p in curve) / len(curve), 1)
    drop_valleys = [
        {"t_sec": p["t_sec"], "stay_intent_100": p["stay_intent_100"], "delta_stay_100": p["delta_stay_100"], "p_drag": p["p_pacing_drag_or_stall"]}
        for p in curve
        if p["delta_stay_100"] <= -12.0 or p["stay_intent_100"] < 45.0
    ]
    xray = {
        "schema": "shine-jev-xray-v1",
        "dry_run": False,
        "is_demo_sample": True,
        "label": "示例 · 中段切静态战绩页导致 8.0s 断崖掉人",
        "profile": "universal_short",
        "scan_scope": "full",
        "engine_id": DECISION_MODEL_ID,
        "destination_host": "local-demo-sample",
        "duration_s": 15.2,
        "source_has_audio": True,
        "strip_frames": 5,
        "avg_stay_intent_100": avg_stay,
        "weakest_point": {
            "t_sec": weakest["t_sec"],
            "stay_intent_100": weakest["stay_intent_100"],
            "p_drag": weakest["p_pacing_drag_or_stall"],
        },
        "drop_valleys": drop_valleys,
        "total_cost_usd": 0.0,
        "outbound_calls": 0,
        "curve": curve,
        "disclaimer": (
            "【免费交互示例 · 未发起云端请求】演示前 5 秒绿灯过关、但 8.0s 跌破警戒线时，逐秒 X 光如何精准定位掉崖秒点并给出单点精修建议。"
            "意愿分（0–100）仅作相对走势参考，不代表平台真实留存百分比；放入本地视频并配置 Gemini 密钥即可扫描你自己的片子。"
        ),
    }
    demo_slow_5s = {
        "continuity_5s": {
            "score": {"overall_10": 7.4, "tier": "ready", "label": "前5秒承接扎实"},
            "one_line_fix_2_5s": "",
        }
    }
    dual = combine_dual_brain_gate(xray_result=xray, score_5s_result=demo_slow_5s)
    xray["dual_brain"] = dual
    return xray


def build_prefix_questions(t_sec: float, *, profile: str = "universal_short", has_strip: bool = False, has_audio: bool = True) -> dict[str, Any]:
    if profile not in PROFILE_DEFAULT_CPS:
        raise ValueError(f"不支持的 profile：{profile}。")
    strip_note = (
        " (The attached 5-frame horizontal image strip shows the exact frame-by-frame motion of the final 2 seconds "
        "so you can judge micro-motion and readability clearly.)"
        if has_strip else ""
    )
    aud_note = "with sound" if has_audio else "with NO audio track (judge visuals and on-screen text only; do not invent sound)"

    if profile == "universal_short":
        return {
            "p_keep_watching_next_5s": {
                "type": "choice",
                "instructions": (
                    f"You are an ordinary mobile viewer scrolling short videos. You have just watched the first {t_sec:.1f} seconds "
                    f"of a knowledge/creator/explainer/general short video {aud_note}.{strip_note} Right at second {t_sec:.1f}, "
                    "would you keep watching instead of swiping away? Judge fairly across talking-head, UI/data demo, and graphic formats "
                    "(do NOT penalize clean data dashboards or real live experiments as ads; DO penalize unreadable tiny text, static drag, hollow buzzwords, or pushy sales/course pitching)."
                ),
                "criteria": {
                    "yes": "Yes! Readable on a phone screen with crisp pacing; sparks genuine curiosity via a concrete question, contrast, or live demonstration.",
                    "no": "No—cluttered/unreadable tiny text, slow static drag, vague buzzwords without proof, or triggers strong course-pitch/ad defensiveness; I swipe away.",
                },
            },
            "p_clear_curiosity_pull": {
                "type": "choice",
                "instructions": (
                    f"By second {t_sec:.1f}, does the video deliver a concrete curiosity hook or visible evidence progression "
                    "(a sharp relatable problem, visual contrast, real test/metric, or direct payoff of the opening claim) rather than vague labels, repetition, or premature pitching?{strip_note}"
                ),
                "criteria": {
                    "yes": "Yes! Concrete problem, visible test/evidence, or clear same-metric progression pulls me directly into the next second.",
                    "no": "No—stays abstract/vague, repeats the opening premise without advancing proof, dumps empty jargon labels, or switches early into boasting/pitching.",
                },
            },
            "p_pacing_drag_or_stall": {
                "type": "choice",
                "instructions": (
                    f"In the final 1.5–2.0 seconds up to second {t_sec:.1f}"
                    + (" (check the 5-frame motion strip closely!)" if has_strip else "")
                    + ", did the video suffer from unreadable dense small text, visual stall/repetition without new information, or sluggish pacing?"
                ),
                "criteria": {
                    "yes": "Yes, noticeable visual clutter/tiny unreadable text, static stall, repetitive loop without new info, or dragging pace right here.",
                    "no": "No, clean mobile readability, brisk rhythm, and clear forward momentum right up to this second.",
                },
            },
            "watch_intent_score_0_4": {
                "type": "score",
                "instructions": (
                    f"Rate real mobile-viewer retention pull at second {t_sec:.1f} (0–4) for a general/knowledge/explainer short video. "
                    "Reward 1-glance phone readability, authentic experiment/evidence momentum, and tight pacing; "
                    "penalize unreadable small text, hollow jargon without proof, repetitive stalling, or pushy ad/course-pitch tone."
                ),
                "criteria": [
                    "0: Immediate swipe-away; unreadable clutter, dead stall, or obvious hollow ad/pitch.",
                    "1: Weak hold; dense/murky visuals, abstract jargon without proof, or strong sales defensiveness.",
                    "2: Moderate hold; clean and understandable, but repetitive or slow to show concrete proof.",
                    "3: Strong hold; crisp mobile clarity, authentic curiosity/experiment hook, and concrete forward payoff.",
                    "4: Top-tier breakout hold; effortless 1-glance clarity, tight pacing, and unmistakable proof/contrast.",
                ],
            },
        }

    if profile == "narrative_drama":
        return {
            "p_keep_watching_next_5s": {
                "type": "choice",
                "instructions": (
                    f"You are an ordinary mobile viewer scrolling fast. You have just watched the first {t_sec:.1f} seconds "
                    f"of a short story/emotion/animation video {aud_note}.{strip_note} Right at second {t_sec:.1f}, would your thumb STOP and keep watching?"
                ),
                "criteria": {
                    "yes": "Yes! Visually clear, expressive, or emotionally intriguing right away; relatable human moment that makes me stay.",
                    "no": "No—too dark/muddy, static/slow, confusing, stiff, or emotionally flat; I swipe away immediately.",
                },
            },
            "p_clear_curiosity_pull": {
                "type": "choice",
                "instructions": (
                    f"By second {t_sec:.1f}, does the visual action deliver an instantly understandable, relatable emotion, character beat, or visual twist?{strip_note}"
                ),
                "criteria": {
                    "yes": "Yes! Crystal-clear physical action/emotion or curiosity beat that pulls me into the next second.",
                    "no": "No—vague setup, static text card feel, or unclear silhouettes/motion.",
                },
            },
            "p_pacing_drag_or_stall": {
                "type": "choice",
                "instructions": (
                    f"In the final 1.5–2.0 seconds up to second {t_sec:.1f}, did the motion stall, cut jarringly, repeat passively, or drag?"
                ),
                "criteria": {
                    "yes": "Yes, noticeable visual stall, awkward cut, stiff motion, or dragging pause right here.",
                    "no": "No, fluid expressive motion, clear framing, and strong progression right up to this second.",
                },
            },
            "watch_intent_score_0_4": {
                "type": "score",
                "instructions": f"Rate true mobile-viewer retention pull at second {t_sec:.1f} (0–4) for a narrative/emotion short.",
                "criteria": [
                    "0: Immediate swipe-away; confusing, ugly, or dead static.",
                    "1: Weak hold; murky, stiff, or generic setup.",
                    "2: Passable craft, moderate hold, lacks unmistakable hook.",
                    "3: Strong hold; clear physical acting and relatable emotion.",
                    "4: Breakout hold; effortless 1-glance clarity, emotional pull, and replay urge.",
                ],
            },
        }

    return {
        "p_keep_watching_next_5s": {
            "type": "choice",
            "instructions": (
                f"You are a mobile viewer who has just watched the first {t_sec:.1f} seconds of this video {aud_note}.{strip_note} "
                "Right now, at the exact end of this clip, would you keep watching the next 5 seconds instead of swiping away?"
            ),
            "criteria": {
                "yes": "Yes, I am hooked by what I just saw/heard and want to keep watching.",
                "no": "No, the pacing feels slow, confusing, repetitive, or low-stakes right now—I would swipe away.",
            },
        },
        "p_clear_curiosity_pull": {
            "type": "choice",
            "instructions": (
                f"By second {t_sec:.1f}, has the video planted a concrete unresolved curiosity gap or clear evidence progression pulling you forward?"
            ),
            "criteria": {
                "yes": "Yes, there is a clear active curiosity gap or stakes pulling me forward right now.",
                "no": "No, it feels mostly like slow background setup, vague exposition, or already-settled explanation.",
            },
        },
        "p_pacing_drag_or_stall": {
            "type": "choice",
            "instructions": (
                f"In the last 2–4 seconds leading up to second {t_sec:.1f}, did the momentum drag, stall, feel overly wordy, or lose visual clarity?"
            ),
            "criteria": {
                "yes": "Yes, momentum noticeably dipped, dragged, or felt like slow exposition right here.",
                "no": "No, visual and audio progression stayed brisk, vivid, and gripping right up to this moment.",
            },
        },
        "watch_intent_score_0_4": {
            "type": "score",
            "instructions": f"Rate your overall urge to stay glued to the screen at the {t_sec:.1f}-second mark (0–4).",
            "criteria": [
                "0: Immediate swipe-away; boring, confusing, or off-putting.",
                "1: Weak hold; mostly background setup, thumb hovering to leave.",
                "2: Moderate hold; pleasant craft but low urgency to see the next second.",
                "3: Strong hold; genuinely curious and engaged by progression.",
                "4: Locked-in binge urge; impossible to swipe away right now.",
            ],
        },
    }


def make_causal_prefix_mp4(src_mp4: pathlib.Path, t_sec: float, dst_mp4: pathlib.Path, *, fps: int = 12, has_audio: bool = True) -> None:
    ffmpeg = _find_bin("ffmpeg")
    opts = ("-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,webm")
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostdin", *opts,
        "-i", str(src_mp4), "-t", f"{t_sec:.3f}",
        "-vf", f"setpts=PTS-STARTPTS,scale='min(720,iw)':-2,fps={fps},format=yuv420p",
        "-map", "0:v:0",
    ]
    if has_audio:
        cmd.extend(["-map", "0:a:0?", "-af", "asetpts=PTS-STARTPTS", "-c:a", "aac", "-b:a", "96k", "-ac", "1", "-ar", "24000"])
    else:
        cmd.append("-an")
    cmd.extend([
        "-map_metadata", "-1", "-map_chapters", "-1",
        "-metadata", "title=", "-metadata", "comment=", "-metadata", "encoder=",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
        "-movflags", "+faststart", str(dst_mp4),
    ])
    subprocess.run(cmd, check=True, timeout=60)


def make_motion_strip_jpg(src_mp4: pathlib.Path, t_end: float, dst_jpg: pathlib.Path, *, window_s: float = 2.0, n_frames: int = 5) -> pathlib.Path | None:
    """Pure-FFmpeg 5-frame horizontal motion strip covering [max(0, t_end - window_s), t_end] (0 Pillow dep!)."""
    ffmpeg = _find_bin("ffmpeg")
    t_start = max(0.0, t_end - window_s)
    span = max(0.25, t_end - t_start)
    fps_val = n_frames / span
    opts = ("-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,webm")
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostdin", *opts,
        "-ss", f"{t_start:.3f}", "-t", f"{span:.3f}", "-i", str(src_mp4),
        "-vf", f"fps={fps_val:.4f},scale=-2:240:flags=lanczos,tile={n_frames}x1:padding=4:color=0x101012",
        "-frames:v", "1", "-q:v", "3", str(dst_jpg),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if r.returncode == 0 and dst_jpg.is_file() and dst_jpg.stat().st_size > 0:
        return dst_jpg
    return None


def _parse_finite_float(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        fv = float(v)
    except (TypeError, ValueError):
        return None
    return fv if math.isfinite(fv) else None


def _extract_answer_val(ans: dict[str, Any] | None, *, q_type: str = "binary", max_score: float = 4.0) -> float | None:
    """Strictly parse a single Gemini Decisions probe answer; return None on empty/missing/out-of-range."""
    if not isinstance(ans, dict) or not ans:
        return None
    if q_type == "score":
        for k in ("expected_score", "expectedScore", "expected_value", "expectedValue", "score"):
            fv = _parse_finite_float(ans.get(k))
            if fv is not None:
                if 0.0 <= fv <= max_score:
                    return round(fv, 3)
                return None
        probs = ans.get("probabilities")
        if isinstance(probs, dict) and probs:
            total_p = 0.0
            exp = 0.0
            for lv, pr in probs.items():
                if not str(lv).isdigit():
                    return None
                lv_i = int(str(lv))
                pv = _parse_finite_float(pr)
                if pv is None or pv < 0.0 or pv > 1.0 or lv_i < 0 or lv_i > int(max_score):
                    return None
                total_p += pv
                exp += lv_i * pv
            if 0.5 <= total_p <= 1.05:
                norm_exp = exp / total_p if total_p > 0 else 0.0
                if 0.0 <= norm_exp <= max_score:
                    return round(norm_exp, 3)
        return None

    # Binary probability probe (valid range [0.0, 1.0])
    for k in ("yes_probability", "yesProbability"):
        fv = _parse_finite_float(ans.get(k))
        if fv is not None:
            if 0.0 <= fv <= 1.0:
                return round(fv, 4)
            return None
    probs = ans.get("probabilities")
    if isinstance(probs, dict) and probs and "yes" in probs:
        py = _parse_finite_float(probs.get("yes"))
        if py is None or py < 0.0 or py > 1.0:
            return None
        if "no" in probs:
            pn = _parse_finite_float(probs.get("no"))
            if pn is None or pn < 0.0 or pn > 1.0:
                return None
            tot = py + pn
            if not (0.5 <= tot <= 1.05):
                return None
            return round(py / tot, 4)
        return round(py, 4)
    return None


def call_gemini_decision_stdlib(
    api_key: str,
    inputs: list[dict[str, Any]],
    questions: dict[str, Any],
    *,
    model: str = DECISION_MODEL_ID,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Zero-dependency pure-stdlib POST to Gemini Decisions v1beta (0 output tokens, zero retries)."""
    key = str(api_key or "").strip()
    if not key:
        raise ValueError("未提供 GEMINI_API_KEY。")
    payload = {
        "model": model,
        "input": inputs,
        "questions": questions,
    }
    req = urllib.request.Request(
        DECISION_API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": key,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", errors="ignore")[:240]
        except Exception:
            pass
        if e.code in (401, 403):
            raise ValueError("GEMINI_API_KEY 无效或未开通 gemini-decision-1 (v1beta) 权限。") from None
        if e.code == 404:
            raise ValueError("未找到 gemini-decision-1 (v1beta) 端点，请确认账号已开通。") from None
        raise RuntimeError(f"Gemini Decisions 接口返回 HTTP {e.code}：{detail}") from None


def analyze_video_xray(
    mp4_path: pathlib.Path,
    *,
    api_key: str = "",
    profile: str = "universal_short",
    checkpoints: list[float] | None = None,
    use_motion_strip: bool = True,
    dry_run: bool = False,
    label: str = "",
    timeout: float = 60.0,
) -> dict[str, Any]:
    src = pathlib.Path(mp4_path).resolve(strict=True)
    video_sha = hashlib.sha256(src.read_bytes()).hexdigest()
    info = probe_video_info(src)
    dur_s = float(info["duration_s"])
    has_audio = bool(info["has_audio"])
    valid_cps = resolve_checkpoints(dur_s, profile=profile, checkpoints=checkpoints)
    eff_label = str(label or src.stem).strip()

    covered_until = max(valid_cps)
    uncovered_tail = round(max(0.0, dur_s - covered_until), 2)
    coverage_info = {
        "covered_until_s": covered_until,
        "duration_s": dur_s,
        "uncovered_tail_s": uncovered_tail,
        "is_full_coverage": uncovered_tail <= 1.5,
    }

    if dry_run:
        est_cost = round(len(valid_cps) * 0.00025, 6)
        tail_note = f"（已覆盖至 {covered_until:.1f}s，未覆盖尾部 {uncovered_tail:.1f}s）" if uncovered_tail > 1.5 else f"（已覆盖至 {covered_until:.1f}s / 全长 {dur_s:.1f}s）"
        return {
            "schema": "shine-jev-xray-v1",
            "dry_run": True,
            "label": eff_label,
            "profile": profile,
            "engine_id": DECISION_MODEL_ID,
            "destination_host": "generativelanguage.googleapis.com",
            "video_sha256": video_sha,
            "duration_s": dur_s,
            "source_has_audio": has_audio,
            "checkpoints_s": valid_cps,
            "coverage": coverage_info,
            "max_requests": len(valid_cps),
            "estimated_cost_usd": est_cost,
            "outbound_calls": 0,
            "notice": (
                f"预检完成（未发起请求）：将向 generativelanguage.googleapis.com 发送 {len(valid_cps)} 个严格因果截断转码前缀"
                f"（{', '.join(f'{t:.1f}s' for t in valid_cps)}）{tail_note}，最多 {len(valid_cps)} 次请求、无自动重试、估算约 ${est_cost:.5f}。"
                "请传入 --consent jev-xray-once 确认执行。"
            ),
        }

    if not str(api_key or "").strip():
        raise ValueError("未提供 GEMINI_API_KEY（已拦截，未执行切片或外发请求）。")

    fps = 15 if profile in ("universal_short", "narrative_drama") else 12
    with tempfile.TemporaryDirectory(prefix="shine_jev_") as tmp:
        td = pathlib.Path(tmp)
        clips: list[tuple[float, pathlib.Path, pathlib.Path | None]] = []
        for idx, t_sec in enumerate(valid_cps):
            dst = td / f"p_{idx:02d}_{int(round(t_sec * 10)):04d}.mp4"
            make_causal_prefix_mp4(src, t_sec, dst, fps=fps, has_audio=has_audio)
            strip_p = None
            if use_motion_strip and (profile in ("universal_short", "narrative_drama") or t_sec <= 6.0):
                # Slice motion strip strictly from already-truncated causal prefix `dst` (zero future-frame access!)
                strip_p = make_motion_strip_jpg(dst, t_sec, td / f"s_{idx:02d}.jpg", window_s=2.0, n_frames=5)
            clips.append((t_sec, dst, strip_p))

        def _probe_one(item: tuple[float, pathlib.Path, pathlib.Path | None]) -> dict[str, Any]:
            t_sec, cp_mp4, st_jpg = item
            inps: list[dict[str, Any]] = [
                {"type": "video", "data": base64.b64encode(cp_mp4.read_bytes()).decode("ascii"), "mime_type": "video/mp4"}
            ]
            has_st = bool(st_jpg and st_jpg.is_file())
            if has_st and st_jpg is not None:
                inps.append({"type": "image", "data": base64.b64encode(st_jpg.read_bytes()).decode("ascii"), "mime_type": "image/jpeg"})
            t0 = time.time()
            qs = build_prefix_questions(t_sec, profile=profile, has_strip=has_st, has_audio=has_audio)
            res = call_gemini_decision_stdlib(api_key, inps, qs, timeout=timeout)
            dt = round(time.time() - t0, 2)
            usage = res.get("usage") if isinstance(res.get("usage"), dict) else {}
            in_tok = int(usage.get("total_input_tokens") or usage.get("totalInputTokens") or 0)
            cost = round((in_tok / 1_000_000.0) * PRICE_PER_1M_INPUT_USD, 6)
            answers = res.get("answers") if isinstance(res.get("answers"), dict) else {}
            pt: dict[str, Any] = {
                "t_sec": t_sec,
                "has_motion_strip": has_st,
                "elapsed_s": dt,
                "input_tokens": in_tok,
                "cost_usd": cost,
            }
            missing_probes: list[str] = []
            for k, qspec in qs.items():
                q_t = "score" if isinstance(qspec, dict) and qspec.get("type") == "score" else "binary"
                val = _extract_answer_val(answers.get(k), q_type=q_t)
                pt[k] = val
                if val is None:
                    missing_probes.append(k)
            if missing_probes:
                pt["status"] = "invalid"
                pt["valid"] = False
                pt["missing_probes"] = missing_probes
                pt["invalid_reason"] = f"未取得有效判断（缺失或异常探针：{', '.join(missing_probes)}）"
                pt["stay_intent_100"] = None
                pt["delta_stay_100"] = None
            else:
                keep = float(pt["p_keep_watching_next_5s"])
                cur = float(pt["p_clear_curiosity_pull"])
                drag = float(pt["p_pacing_drag_or_stall"])
                sc = float(pt["watch_intent_score_0_4"]) / 4.0
                pt["status"] = "ok"
                pt["valid"] = True
                pt["stay_intent_100"] = round(max(0.0, min(100.0, (0.35 * keep + 0.25 * cur + 0.25 * sc + 0.15 * (1.0 - drag)) * 100.0)), 1)
            return pt

        with ThreadPoolExecutor(max_workers=2) as pool:
            points = list(pool.map(_probe_one, clips))
        points.sort(key=lambda x: x["t_sec"])

    valid_points = [p for p in points if p.get("valid") and p.get("stay_intent_100") is not None]
    invalid_points = [p for p in points if not p.get("valid")]
    prev_valid_stay: float | None = None
    for p in points:
        if p.get("valid") and p.get("stay_intent_100") is not None:
            p["delta_stay_100"] = round(float(p["stay_intent_100"]) - prev_valid_stay, 1) if prev_valid_stay is not None else 0.0
            prev_valid_stay = float(p["stay_intent_100"])
        else:
            p["delta_stay_100"] = None

    if valid_points:
        weakest_p = min(valid_points, key=lambda x: float(x["stay_intent_100"]))
        weakest: dict[str, Any] | None = {
            "t_sec": weakest_p["t_sec"],
            "stay_intent_100": weakest_p["stay_intent_100"],
            "p_drag": weakest_p.get("p_pacing_drag_or_stall"),
        }
        avg_stay: float | None = round(sum(float(p["stay_intent_100"]) for p in valid_points) / len(valid_points), 1)
        drop_valleys = [
            {"t_sec": p["t_sec"], "stay_intent_100": p["stay_intent_100"], "delta_stay_100": p["delta_stay_100"], "p_drag": p.get("p_pacing_drag_or_stall")}
            for p in valid_points
            if float(p["delta_stay_100"]) <= -12.0 or float(p["stay_intent_100"]) < 45.0
        ]
        overall_status = "ok" if not invalid_points else "partial"
    else:
        weakest = None
        avg_stay = None
        drop_valleys = []
        overall_status = "inconclusive"

    tot_cost = round(sum(p["cost_usd"] for p in points), 6)
    return {
        "schema": "shine-jev-xray-v1",
        "dry_run": False,
        "status": overall_status,
        "label": eff_label,
        "profile": profile,
        "engine_id": DECISION_MODEL_ID,
        "destination_host": "generativelanguage.googleapis.com",
        "video_sha256": video_sha,
        "duration_s": dur_s,
        "source_has_audio": has_audio,
        "coverage": coverage_info,
        "valid_points_count": len(valid_points),
        "invalid_points_count": len(invalid_points),
        "strip_frames": 5 if use_motion_strip else 0,
        "avg_stay_intent_100": avg_stay,
        "weakest_point": weakest,
        "drop_valleys": drop_valleys,
        "total_cost_usd": tot_cost,
        "outbound_calls": len(points),
        "curve": points,
        "disclaimer": (
            "Jev stay_intent_100（0–100）为因果截断相对留存意愿信号，用于同赛道横向排序与定位片中掉人谷底秒点，"
            "不是平台真实留存率百分比保证，也不改写 24–25h 官方账本。"
        ),
    }


def combine_dual_brain_gate(
    *,
    xray_result: dict[str, Any],
    score_2s_result: dict[str, Any] | None = None,
    score_5s_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministic Fast+Slow Dual-Brain AND Gate (0 API calls).

    - Fast Brain (Jev causal X-Ray): catches 0-2s visual/pacing collapse (`stay_2s < 45` or
      `p_drag >= 0.75 & stay_2s < 55`) and mid-video steep drop valleys.
    - Slow Brain (Shine 0-2s shortboard + 2-5s continuity): catches early pitching, hollow buzzwords,
      and missing same-metric payoff (`tier == 'rewrite'` or `shortboard_alert_2s.tier == 'critical'`).
    """
    if not isinstance(xray_result, dict) or not isinstance(xray_result.get("curve"), list) or not xray_result["curve"]:
        raise ValueError("缺少有效的快脑 X-Ray 曲线数据（xray_result.curve）。")

    curve = sorted(xray_result["curve"], key=lambda p: float(p.get("t_sec", 0.0)))
    valid_curve = [p for p in curve if p.get("status") != "invalid" and p.get("stay_intent_100") is not None]
    valleys = list(xray_result.get("drop_valleys") or [])

    fast_reasons: list[str] = []
    if not valid_curve:
        fast_tier, fast_tone = "inconclusive", "gray"
        stay_2s: float | None = None
        keep_2s: float | None = None
        drag_2s: float | None = None
        weakest = None
        fast_reasons.append("快脑未取得有效判断（模型返回空答、缺题或字段越界），已自动排除，未触发重试与加费。")
    else:
        pt_open = valid_curve[0]
        t_open = float(pt_open.get("t_sec", 2.0))
        stay_2s = float(pt_open["stay_intent_100"])
        keep_2s = float(pt_open.get("p_keep_watching_next_5s", 0.5))
        drag_2s = float(pt_open.get("p_pacing_drag_or_stall", 0.5))
        weakest = xray_result.get("weakest_point") or min(valid_curve, key=lambda p: float(p["stay_intent_100"]))
        if len(valid_curve) < len(curve):
            fast_reasons.append(f"注意：有 {len(curve) - len(valid_curve)} 个切点未取得有效判断，已排除出掉崖与均值统计。")
        if stay_2s < 45.0 or (drag_2s >= 0.75 and stay_2s < 55.0):
            fast_tier, fast_tone = "rewrite", "red"
            fast_reasons.append(f"快脑 {t_open:.1f}s 红灯拦杀：意愿分仅 {stay_2s:.1f}（停看概率 k={keep_2s:.2f}，拖沓/密字风险 drag={drag_2s:.2f}）。")
            if valleys:
                v_txt = "、".join(f"{float(v['t_sec']):.1f}s({float(v['stay_intent_100']):.1f})" for v in valleys[:3])
                fast_reasons.append(f"检测到掉人谷底秒点：{v_txt}。")
        elif stay_2s < 60.0 or float(weakest.get("stay_intent_100", 60.0)) < 50.0 or bool(valleys):
            fast_tier, fast_tone = "tweak", "yellow"
            if valleys:
                v_txt = "、".join(f"{float(v['t_sec']):.1f}s（意愿分 {float(v['stay_intent_100']):.1f}）" for v in valleys[:3])
                fast_reasons.append(f"快脑检出掉人谷底：{v_txt}。")
            else:
                fast_reasons.append(
                    f"快脑提示局部偏弱：最弱点在 {float(weakest.get('t_sec', 0.0)):.1f}s（意愿分 {float(weakest.get('stay_intent_100', 0.0)):.1f}）。"
                )
        else:
            fast_tier, fast_tone = "ready", "green"
            avg_v = xray_result.get("avg_stay_intent_100")
            avg_f = float(avg_v) if avg_v is not None else stay_2s
            fast_reasons.append(f"快脑前段稳健：{t_open:.1f}s 意愿分 {stay_2s:.1f}（k={keep_2s:.2f}），均值 {avg_f:.1f}。")

    # Slow Brain extraction (supports both direct agent_bridge output and raw sub-cards)
    sb_2s = ((score_2s_result or {}).get("prediction") or {}).get("shortboard_alert_2s") if isinstance(score_2s_result, dict) else None
    c5 = (score_5s_result or {}).get("continuity_5s") if isinstance(score_5s_result, dict) else None
    if c5 is None and isinstance(score_5s_result, dict) and "score" in score_5s_result:
        c5 = score_5s_result
    c5_score = (c5 or {}).get("score") if isinstance(c5, dict) else None

    slow_reasons: list[str] = []
    slow_tier, slow_tone = "ready", "green"
    if isinstance(sb_2s, dict) and sb_2s.get("tier") == "critical":
        slow_tier, slow_tone = "rewrite", "red"
        slow_reasons.append(f"慢脑 0–2s 红灯：{sb_2s.get('headline') or '命中多项高危短板'}")
    elif isinstance(sb_2s, dict) and sb_2s.get("tier") == "warn":
        slow_tier, slow_tone = "tweak", "yellow"
        slow_reasons.append(f"慢脑 0–2s 黄灯：{sb_2s.get('headline') or '存在视觉/节奏短板'}")

    if isinstance(c5_score, dict):
        t5 = str(c5_score.get("tier") or "")
        ov5 = float(c5_score.get("overall_10") or 0.0)
        hl5 = str((c5 or {}).get("verdict_headline") or c5_score.get("label") or "")
        if t5 == "rewrite":
            slow_tier, slow_tone = "rewrite", "red"
            slow_reasons.append(f"慢脑 2–5s 红灯拦杀（{ov5:.1f}/10）：{hl5}")
        elif t5 == "tweak":
            if slow_tier != "rewrite":
                slow_tier, slow_tone = "tweak", "yellow"
            slow_reasons.append(f"慢脑 2–5s 微调提醒（{ov5:.1f}/10）：{hl5}")
        else:
            slow_reasons.append(f"慢脑 2–5s 过线（{ov5:.1f}/10）：{hl5}")
    elif not slow_reasons:
        slow_tier, slow_tone = "tweak", "yellow"
        slow_reasons.append("未提供慢脑 2–5s 续看诊断，仅基于快脑曲线评估。")

    # Strict AND Gate fusion
    blocked_by: list[str] = []
    if fast_tier == "rewrite":
        blocked_by.append("fast_brain_jev_xray")
    if slow_tier == "rewrite":
        blocked_by.append("slow_brain_audience_diagnosis")

    action_tips: list[str] = []
    if isinstance(score_2s_result, dict):
        tip2 = str(((score_2s_result.get("audience_card") or {}).get("one_line_edit_tip")) or "").strip()
        if tip2:
            action_tips.append(f"[0–2s] {tip2}")
    if isinstance(c5, dict):
        tip5 = str(c5.get("one_line_fix_2_5s") or "").strip()
        if tip5:
            action_tips.append(f"[2–5s] {tip5}")
    worst_v = min(valleys, key=lambda v: float(v.get("stay_intent_100", 100.0))) if valleys else None
    if worst_v is not None:
        w_stay = float(worst_v.get("stay_intent_100", 0.0))
        w_t = float(worst_v.get("t_sec", 0.0))
        w_tag = f"掉崖秒点 {w_t:.1f}s" if w_stay < 45.0 else f"明显回落 {w_t:.1f}s"
        action_tips.append(f"[{w_tag}] 重点压缩或替换该秒点前后的静态/拖沓画面（当前意愿分 {w_stay:.1f}）。")

    if blocked_by:
        overall_tier, overall_tone = "rewrite", "red"
        headline = "🔴 双脑红灯拦截：建议先修掉致命短板再发"
    elif fast_tier == "inconclusive":
        overall_tier, overall_tone = "inconclusive", "gray"
        headline = "⚪ 快脑未取得有效判断（模型返回空答或字段异常），请勿据此评级或改片"
    elif fast_tier == "tweak" or slow_tier == "tweak":
        overall_tier, overall_tone = "tweak", "yellow"
        fix_n = max(1, len(action_tips))
        if worst_v is not None:
            v_stay = float(worst_v.get("stay_intent_100", 0.0))
            v_t = float(worst_v.get("t_sec", 0.0))
            v_delta = float(worst_v.get("delta_stay_100", 0.0))
            if v_stay < 45.0:
                headline = f"🟡 前段过关，但 {v_t:.1f}s 跌破 45 掉崖警戒线（建议精修 {fix_n} 处）"
            else:
                headline = f"🟡 整体过关，但 {v_t:.1f}s 出现明显回落（{v_stay:.1f}，较前点 {v_delta:+.1f}，建议精修 {fix_n} 处）"
        else:
            headline = f"🟡 整体过底线，但仍有明确可提效单点（建议精修 {fix_n} 处）"
    else:
        overall_tier, overall_tone = "ready", "green"
        headline = "🟢 双脑全绿放行：开头与 2–5s 承接扎实"

    return {
        "schema": "shine-dual-brain-gate-v1",
        "overall_tier": overall_tier,
        "overall_tone": overall_tone,
        "verdict_headline": headline,
        "blocked_by": blocked_by,
        "fast_brain": {
            "engine_id": xray_result.get("engine_id", DECISION_MODEL_ID),
            "profile": xray_result.get("profile", "universal_short"),
            "tier": fast_tier,
            "tone": fast_tone,
            "stay_2s_100": stay_2s,
            "keep_2s_prob": keep_2s,
            "drag_2s_prob": drag_2s,
            "avg_stay_100": xray_result.get("avg_stay_intent_100"),
            "weakest_point": weakest,
            "drop_valleys": valleys,
            "reasons": fast_reasons,
        },
        "slow_brain": {
            "tier": slow_tier,
            "tone": slow_tone,
            "predicted_2s_pct": ((score_2s_result or {}).get("prediction") or {}).get("predicted_pct") if isinstance(score_2s_result, dict) else None,
            "continuity_5s_10": (c5_score or {}).get("overall_10") if isinstance(c5_score, dict) else None,
            "reasons": slow_reasons,
        },
        "priority_actions": action_tips,
        "shot_revision_brief": (score_5s_result or score_2s_result or {}).get("shot_revision_brief") if isinstance(score_5s_result or score_2s_result, dict) else None,
        "outbound_calls": 0,
        "disclaimer": (
            "快慢双脑 AND 门综合 Jev 因果留存曲线（相对意愿信号，非真实平台%）与 Shine 慢脑归因诊断，用于发前防翻车与精准改镜，"
            "不替代最终 24–25h 真实发布回流校准。"
        ),
    }
