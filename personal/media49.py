"""Local media and scoring primitives for the optional personal talking-head track (no user records)."""
from __future__ import annotations

import array
import base64
import hashlib
import json
import math
import pathlib
import shutil
import statistics
import subprocess
import sys

PROMPT_TEXT_EXACT = (
    "这是一条抖音真人口播/生活种草 Vlog 短视频严格截断的前 2 秒（[0, 2.000s)）"
    "原生音视频片段与 3 张关键帧（约 0.04s / 0.8s / 1.6s）。请严格依据画面与原声作答。"
)
TARGET_RMS = 10.0 ** (-25.2 / 20.0)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for ch in iter(lambda: f.read(1 << 20), b""):
            h.update(ch)
    return h.hexdigest()


def canonical_sha256(obj: object) -> str:
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def run_bin(name: str, *args: str) -> bytes:
    exe = shutil.which(name)
    if not exe:
        raise RuntimeError(f"未找到 {name}，请先安装 FFmpeg 并加入系统 PATH。")
    try:
        return subprocess.run([exe, "-v", "error", *args], capture_output=True, check=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        raise ValueError(f"本地媒体处理失败（{name}）") from None


def _extract_aligned_pcm_2s(video: pathlib.Path, a_idx: int, a_rel_s: float, opts: tuple[str, ...]) -> bytes:
    """Extract 32,000 samples (2.000s @ 16kHz mono s16le) aligned to video display t=0 without erasing audio offset."""
    if not math.isfinite(a_rel_s) or a_rel_s >= 2.0:
        return b"\0" * 64000
    lead_samples = max(0, int(round(a_rel_s * 16000.0)))
    # Decode directly with media.py-compatible atrim/aresample for zero-offset tracks;
    # for delayed tracks (a_rel_s > 0), keep display [0, 2.0) first (NOT end=2-a_rel_s, which
    # truncates at display time 2-a_rel_s before PTS-STARTPTS!), then cap to (32000 - lead) and prepend silence.
    if abs(a_rel_s) < 0.000001:
        raw = run_bin(
            "ffmpeg", "-nostdin", *opts, "-i", str(video), "-map", f"0:{a_idx}",
            "-af", "atrim=start=0:end=2,aresample=16000:first_pts=0,atrim=end_sample=32000",
            "-ac", "1", "-f", "s16le", "-",
        )
        return raw[:64000].ljust(64000, b"\0")
    if a_rel_s > 0.0:
        need_samples = max(0, 32000 - lead_samples)
        if need_samples == 0:
            return b"\0" * 64000
        raw = run_bin(
            "ffmpeg", "-nostdin", *opts, "-i", str(video), "-map", f"0:{a_idx}",
            "-af", f"atrim=start=0:end=2,asetpts=PTS-STARTPTS,aresample=16000:first_pts=0,atrim=end_sample={need_samples}",
            "-ac", "1", "-f", "s16le", "-",
        )
        body = raw[: need_samples * 2].ljust(need_samples * 2, b"\0")
        return (b"\0" * (lead_samples * 2) + body)[:64000]
    # Audio starts before video (a_rel_s < 0): trim to [0, 2) on shared display timeline.
    raw = run_bin(
        "ffmpeg", "-nostdin", *opts, "-i", str(video), "-map", f"0:{a_idx}",
        "-af", "atrim=start=0:end=2,aresample=16000:first_pts=0,atrim=end_sample=32000",
        "-ac", "1", "-f", "s16le", "-",
    )
    return raw[:64000].ljust(64000, b"\0")


def _first_frame_grid(video: pathlib.Path, v_idx: int, opts: tuple[str, ...]) -> list[list[list[float]]]:
    """Local-only 8x8 grid of mean RGB and within-cell vertical/horizontal luma differences."""
    raw = run_bin(
        "ffmpeg", "-nostdin", "-threads", "2", "-filter_threads", "1", *opts,
        "-t", "1", "-i", str(video), "-map", f"0:{v_idx}", "-an",
        "-vf", "scale=64:64:flags=area,format=rgb24", "-frames:v", "1", "-f", "rawvideo", "pipe:1",
    )
    if len(raw) != 64 * 64 * 3:
        raise ValueError("首帧画面不完整。")
    # Thousandths keep the 0.299/0.587/0.114 gradients exact without requiring NumPy.
    luma = [299 * raw[i] + 587 * raw[i + 1] + 114 * raw[i + 2] for i in range(0, len(raw), 3)]
    grid = []
    for y in range(0, 64, 8):
        row = []
        for x in range(0, 64, 8):
            pixels = [(y + dy) * 64 + x + dx for dy in range(8) for dx in range(8)]
            rgb = [sum(raw[3 * p + c] for p in pixels) / 64 for c in range(3)]
            vertical = sum(abs(luma[p + 64] - luma[p]) for p in pixels[:-8])
            horizontal = sum(abs(luma[p + 1] - luma[p]) for p in pixels if p % 8 != 7)
            row.append(rgb + [round(vertical / 56000, 6), round(horizontal / 56000, 6)])
        grid.append(row)
    return grid


def extract_local_2s(video: pathlib.Path, workdir: pathlib.Path, need_api: bool = False) -> dict:
    """Strictly verify timeline & trim [0, 2.000s) aligned to video display t=0 BEFORE downsampling/resampling."""
    path = pathlib.Path(video).resolve(strict=True)
    if not path.is_file() or path.suffix.lower() not in {".mp4", ".mov", ".mkv", ".webm"}:
        raise ValueError("仅接受本地 MP4、MOV、MKV、WebM 视频文件。")
    src_sha = sha256_file(path)
    opts = ("-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,webm")
    info = json.loads(run_bin(
        "ffprobe", *opts,
        "-show_entries", "format=start_time:stream=index,codec_type,start_time:stream_disposition=attached_pic",
        "-of", "json", str(path),
    ))
    streams = info.get("streams", [])
    vids = [s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")]
    auds = [s for s in streams if s.get("codec_type") == "audio"]
    if len(vids) != 1:
        raise ValueError(f"要求单视频画面轨（当前检测到 {len(vids)} 条）。")
    if len(auds) > 1:
        raise ValueError(f"要求至多 1 条音轨（当前检测到 {len(auds)} 条）。")
    fmt_start = float((info.get("format") or {}).get("start_time") or 0.0)
    v_start = float(vids[0].get("start_time") or 0.0)
    # Match media.py's 0.001s tolerance for harmless phone/container start_time rounding.
    if not (math.isfinite(fmt_start) and math.isfinite(v_start)) or abs(v_start) > 0.001:
        raise ValueError(f"视频画面起始时间需接近 0s（当前 start_time={v_start:.4f}s）。")
    v_idx = int(vids[0]["index"])

    fr_info = json.loads(run_bin(
        "ffprobe", *opts, "-select_streams", str(v_idx), "-read_intervals", "%+5.0",
        "-show_entries", "frame=best_effort_timestamp_time,duration_time", "-of", "json", str(path),
    ))
    frames_meta = fr_info.get("frames") or []
    edge = 0.0
    for fm in frames_meta:
        t = float(fm["best_effort_timestamp_time"])
        if t >= 2.0:
            break
        d = float(fm.get("duration_time") or 0.0)
        if not math.isfinite(t + d) or d <= 0 or t < 0 or abs(t - edge) > 0.01:
            raise ValueError("画面时间线不连续或帧时长不可核。")
        edge = t + d
    if edge < 1.9995:
        raise ValueError(f"视频画面未覆盖完整 2.000 秒（仅 {edge:.3f}s），拒绝出具正式预测。")

    # Exact media.py 64x36 grayscale 16-frame sampling after [0, 2) trim
    pix = run_bin(
        "ffmpeg", "-nostdin", *opts, "-i", str(path), "-map", f"0:{v_idx}",
        "-vf", "trim=start=0:end=2,fps=8,scale=64:36:flags=area,format=gray",
        "-frames:v", "16", "-f", "rawvideo", "-",
    )
    size = 64 * 36
    if len(pix) != size * 16:
        raise ValueError("视频前 2 秒取样帧不足（需完整 16 帧）。")
    x2_contrast = float(statistics.pstdev(pix[:size]))
    mem = _first_frame_grid(path, v_idx, opts)

    has_audio_track = bool(auds)
    a_rel_s = 0.0
    if has_audio_track:
        a_idx = int(auds[0]["index"])
        a_raw_st = auds[0].get("start_time")
        a_start = float(a_raw_st) if a_raw_st not in (None, "N/A") else 0.0
        # Also verify first audio packet PTS in case container omits stream start_time
        pkt = json.loads(run_bin(
            "ffprobe", *opts, "-select_streams", str(a_idx), "-read_intervals", "%+0.1",
            "-show_entries", "packet=pts_time", "-of", "json", str(path),
        )).get("packets") or []
        if pkt and pkt[0].get("pts_time") not in (None, "N/A"):
            p0 = float(pkt[0]["pts_time"])
            if math.isfinite(p0) and p0 > 0.01 and abs(a_start) <= 0.002:
                a_start = p0
        a_rel_s = a_start - v_start
        pcm12 = _extract_aligned_pcm_2s(path, a_idx, a_rel_s, opts)
    else:
        pcm12 = b"\0" * 64000

    if sha256_file(path) != src_sha:
        raise ValueError("取样期间视频母片内容发生变化。")

    w1_b = pcm12[:32000]
    w2_b = pcm12[32000:]
    a1 = array.array("h", w1_b)
    a2 = array.array("h", w2_b)
    if sys.byteorder != "little":
        a1.byteswap()
        a2.byteswap()
    rms1_lin = math.sqrt(sum(v * v for v in a1) / len(a1)) / 32768.0
    rms2_lin = math.sqrt(sum(v * v for v in a2) / len(a2)) / 32768.0
    if not has_audio_track:
        audio_status = "no_track"
        rms_db_s1 = None
    elif rms1_lin < 1e-6 and rms2_lin < 1e-6:
        audio_status = "silent_in_window"
        rms_db_s1 = None
    else:
        audio_status = "ok"
        rms_db_s1 = 20.0 * math.log10(max(rms1_lin, 1e-6))

    clip_p, frames = None, []
    if need_api:
        workdir.mkdir(parents=True, exist_ok=True)
        clip_p, frames = research_inputs(path, workdir, v_idx, a_idx if auds else None, a_rel_s=a_rel_s)
    opening_full = sha256_bytes(pix + pcm12)
    return {
        "source_sha256": src_sha,
        "opening_sha256": opening_full,
        "opening_sha16": opening_full[:16],
        "video_sha16": sha256_bytes(pix)[:16],
        "audio_sha16": sha256_bytes(pcm12)[:16],
        "has_audio": has_audio_track,
        "audio_status": audio_status,
        "audio_offset_s": round(a_rel_s, 4),
        "rms_db_s1": rms_db_s1,
        "x2_contrast": x2_contrast,
        "mem": mem,
        "w1_bytes": w1_b,
        "w2_bytes": w2_b,
        "clip_path": clip_p,
        "frames": frames,
    }


def call_t2_rubric(api_key: str, clip_p: pathlib.Path, frames: list[pathlib.Path], questions: dict) -> dict[str, float]:
    from google import genai
    client = genai.Client(
        api_key=api_key,
        http_options={
            "api_version": "v1beta",
            "timeout": 90000,
            "base_url": "https://generativelanguage.googleapis.com",
            "retry_options": {"attempts": 1},
        },
    )
    inp = [{"type": "video", "data": base64.b64encode(clip_p.read_bytes()).decode("ascii"), "mime_type": "video/mp4"}]
    for fp in frames:
        inp.append({"type": "image", "data": base64.b64encode(fp.read_bytes()).decode("ascii"), "mime_type": "image/jpeg"})
    inp.append({"type": "text", "text": PROMPT_TEXT_EXACT})
    resp = client.decisions.create(model="gemini-decision-1", input=inp, questions=questions)
    answers = getattr(resp, "answers", None) or {}
    out: dict[str, float] = {}
    for k, qdef in questions.items():
        if k not in answers:
            raise ValueError(f"云端返回缺少题目 {k}（已拒收，不自动重试）。")
        raw_sc = getattr(answers[k], "score", None)
        if raw_sc is None or isinstance(raw_sc, bool):
            raise ValueError(f"题目 {k} 分值缺失或类型错误：{raw_sc!r}")
        if type(raw_sc) not in (int, float):
            raise ValueError("题目返回类型无效")
        sc = float(raw_sc)
        hi = float(len(qdef["criteria"]) - 1)
        if not math.isfinite(sc) or sc < -1e-6 or sc > hi + 1e-6:
            raise ValueError(f"题目 {k} 分值越界（{sc}，允许 [0, {hi}]），已拒收而非静默夹紧。")
        out[k] = round(max(0.0, min(hi, sc)), 6)
    return out


def yamnet_embed_2w(w1_b: bytes, w2_b: bytes, rms_norm: bool, yam_path: pathlib.Path,
                    *, speech_out: list[float] | None = None):
    """Optionally collect the mean Speech score for each second from the same two inferences."""
    import numpy as np
    import onnxruntime as ort
    ort.disable_telemetry_events()
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1
    sess = ort.InferenceSession(str(yam_path), opts, providers=["CPUExecutionProvider"])
    in_name = sess.get_inputs()[0].name
    vecs = []
    speech = []
    for wb in (w1_b, w2_b):
        w = np.frombuffer(wb, dtype="<i2").astype(np.float32) / 32768.0
        if rms_norm:
            r = float(np.sqrt(np.mean(w * w)))
            if r > 1e-6:
                w = np.clip(w * (TARGET_RMS / r), -1.0, 1.0)
        scores, emb, _ = sess.run(None, {in_name: w})
        if speech_out is not None and scores is not None:
            probability = float(scores.mean(axis=0)[0])
            if not 0.0 <= probability <= 1.0:
                raise ValueError("人声概率越界。")
            speech.append(probability)
        v = emb.mean(axis=0).astype(np.float64)
        vecs.append(v / max(float(np.linalg.norm(v)), 1e-10))
    u = vecs[0] + vecs[1]
    # Older embedding-only runtimes may omit scores. Never emit a partial window pair.
    if speech_out is not None and len(speech) == 2:
        speech_out.extend(speech)
    return u / max(float(np.linalg.norm(u)), 1e-10)


def krr_predict_loo_and_query(E_ref, y_ref, e_q, lam: float = 1.0):
    import numpy as np

    def unit_r(X):
        return X / np.maximum(np.linalg.norm(X, axis=-1, keepdims=True), 1e-10)

    n = len(y_ref)
    p_tr = np.zeros(n)
    for k in range(n):
        sub = np.delete(np.arange(n), k)
        mu = E_ref[sub].mean(axis=0, keepdims=True)
        Es = unit_r(E_ref[sub] - mu)
        eq = unit_r(E_ref[k : k + 1] - mu)
        ym = float(y_ref[sub].mean())
        a = np.linalg.solve(Es @ Es.T + lam * np.eye(n - 1), y_ref[sub] - ym)
        p_tr[k] = ym + float(((eq @ Es.T) @ a).item())
    mu = E_ref.mean(axis=0, keepdims=True)
    Et = unit_r(E_ref - mu)
    eq = unit_r(e_q[None, :] - mu)
    ym = float(y_ref.mean())
    a = np.linalg.solve(Et @ Et.T + lam * np.eye(n), y_ref - ym)
    p_q = ym + float(((eq @ Et.T) @ a).item())
    return p_tr.tolist(), p_q


def unit_z_decompose(cols_tr: list[list[float]], y_tr: list[float], x_q: list[float], signs: list[float], shrink: float) -> dict:
    """Exact linear contribution decomposition for unit-variance signed z-score combination.

    Guarantees: `ym + sum(contribs) + clamp_delta == pred` (to float precision).
    """
    n = len(y_tr)
    if n == 0 or not all(math.isfinite(float(v)) for v in y_tr):
        raise ValueError("y_tr 为空或包含非有限值。")
    ym = sum(float(v) for v in y_tr) / n
    ys = math.sqrt(sum((float(v) - ym) ** 2 for v in y_tr) / n)
    m_cols = len(cols_tr)
    if ys < 1e-6 or not math.isfinite(shrink):
        clamped = max(0.0, min(100.0, ym))
        return dict(pred=clamped, raw_pred=ym, ym=ym, contribs=[0.0] * m_cols, clamp_delta=clamped - ym, active_mask=[False] * m_cols)
    active = []
    active_mask = [False] * m_cols
    for j, col in enumerate(cols_tr):
        if len(col) != n or not all(math.isfinite(float(v)) for v in col) or not math.isfinite(float(x_q[j])):
            continue
        mu = sum(float(v) for v in col) / n
        sd = math.sqrt(sum((float(v) - mu) ** 2 for v in col) / n)
        if sd < 1e-6:
            continue
        sg = float(signs[j])
        if not math.isfinite(sg) or sg == 0.0:
            continue
        active.append((j, col, mu, sd, sg, float(x_q[j])))
        active_mask[j] = True
    if not active:
        clamped = max(0.0, min(100.0, ym))
        return dict(
            pred=clamped, raw_pred=ym, ym=ym, contribs=[0.0] * m_cols,
            clamp_delta=clamped - ym, active_mask=active_mask,
            combined_sd=0.0, sensitivity_pp_per_01sd=0.0, ill_conditioned=False, degenerate_zero_signal=True,
        )
    d = len(active)
    s_tr = [0.0] * n
    s_q = 0.0
    u_means: dict[int, float] = {}
    u_qs: dict[int, float] = {}
    for j, col, mu, sd, sg, qv in active:
        u_sum = 0.0
        for i in range(n):
            u = max(-3.5, min(3.5, (float(col[i]) - mu) / sd)) * sg
            s_tr[i] += u / d
            u_sum += u
        uq = max(-3.5, min(3.5, (qv - mu) / sd)) * sg
        s_q += uq / d
        u_means[j] = u_sum / n
        u_qs[j] = uq
    sm = sum(s_tr) / n
    ss = math.sqrt(sum((v - sm) ** 2 for v in s_tr) / n)
    if ss < 1e-6:
        clamped = max(0.0, min(100.0, ym))
        return dict(
            pred=clamped, raw_pred=ym, ym=ym, contribs=[0.0] * m_cols,
            clamp_delta=clamped - ym, active_mask=active_mask,
            combined_sd=round(float(ss), 6), sensitivity_pp_per_01sd=0.0, ill_conditioned=False, degenerate_zero_signal=True,
        )
    scale = float(shrink) * ys / ss
    contribs = [0.0] * m_cols
    for j, *_ in active:
        contribs[j] = scale * (u_qs[j] - u_means[j]) / d
    raw_pred = ym + scale * (s_q - sm)
    pred = max(0.0, min(100.0, raw_pred))
    sens_01sd = abs(scale) * 0.1 / d
    ill_cond = (d >= 2 and (ss < 0.15 or sens_01sd > 5.0))
    return dict(
        pred=pred, raw_pred=raw_pred, ym=ym, contribs=contribs,
        clamp_delta=pred - raw_pred, active_mask=active_mask,
        combined_sd=round(float(ss), 6),
        sensitivity_pp_per_01sd=round(float(sens_01sd), 4),
        ill_conditioned=bool(ill_cond),
        degenerate_zero_signal=False,
    )


def unit_z_predict(cols_tr: list[list[float]], y_tr: list[float], x_q: list[float], signs: list[float], shrink: float) -> float:
    """Robust unit-variance signed z-score combination. Safely returns ym on degenerate/mirror columns."""
    return float(unit_z_decompose(cols_tr, y_tr, x_q, signs, shrink)["pred"])


def research_inputs(src, folder, vi, ai, a_rel_s: float = 0.0):
    """Make the same intermediate as the original single-pass bundle, then encode the clip separately."""
    base = folder / "blind.mp4"
    clip = folder / "sample.mp4"
    vf = "trim=start=0:end=2.0,select='lt(t\\,1.9999)',setpts=PTS-STARTPTS,scale='min(720,iw)':-2"
    args = ["-nostdin", "-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,webm", "-i", str(src), "-map", f"0:{vi}"]
    if ai is not None:
        if math.isfinite(a_rel_s) and a_rel_s >= 2.0:
            af = "volume=0,aresample=16000:first_pts=0,apad,atrim=end_sample=32000,asetpts=PTS-STARTPTS"
        elif math.isfinite(a_rel_s) and a_rel_s > 0.002:
            lead_samples = max(0, int(round(a_rel_s * 16000.0)))
            need_samples = max(0, 32000 - lead_samples)
            af = (
                f"atrim=start=0:end=2,asetpts=PTS-STARTPTS,aresample=16000:first_pts=0,"
                f"atrim=end_sample={need_samples},adelay={lead_samples}S:all=1,apad,"
                f"atrim=end_sample=32000,asetpts=PTS-STARTPTS"
            )
        else:
            # Preserve exact R49.1 filter chain on zero-offset clips for byte-identical replay.
            af = "atrim=start=0:end=2,aresample=16000:first_pts=0,atrim=end_sample=32000,asetpts=PTS-STARTPTS"
        args += ["-map", f"0:{ai}", "-af", af, "-ac", "1", "-ar", "16000", "-c:a", "aac", "-b:a", "128k"]

    def encode(precision):
        run_bin(
            "ffmpeg", *args, "-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn", "-vf", vf,
            "-fps_mode", "passthrough", *precision,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p", str(base),
        )

    encode([])
    check = json.loads(run_bin("ffprobe", "-select_streams", "v:0", "-show_entries", "frame=best_effort_timestamp_time", "-of", "json", str(base)))
    if any(float(v["best_effort_timestamp_time"]) >= 2.0 for v in check["frames"]):
        base = folder / "blind_exact.mp4"
        encode(["-enc_time_base", "1/90000", "-video_track_timescale", "90000"])
    run_bin(
        "ffmpeg", "-nostdin", "-i", str(base), "-vf", "scale=480:-2", "-c:v", "libx264", "-crf", "27",
        "-preset", "veryfast", "-c:a", "copy", "-movflags", "+faststart", str(clip),
    )

    def pts(f):
        z = json.loads(run_bin("ffprobe", "-select_streams", "v:0", "-show_entries", "frame=best_effort_timestamp_time", "-of", "json", str(f)))
        pp = [float(v["best_effort_timestamp_time"]) for v in z["frames"]]
        if not pp or not all(0 <= v < 2 for v in pp):
            raise ValueError("时间窗异常，未发出请求")
        return pp

    times = pts(base)
    try:
        pts(clip)
    except ValueError:
        clip = folder / "sample_pts.mp4"
        run_bin(
            "ffmpeg", "-nostdin", "-i", str(base), "-vf", "scale=480:-2", "-c:v", "libx264", "-crf", "27",
            "-preset", "veryfast", "-fps_mode", "passthrough", "-enc_time_base", "1/90000", "-video_track_timescale", "90000",
            "-c:a", "copy", "-movflags", "+faststart", str(clip),
        )
        pts(clip)
    frames = []
    for i, t in enumerate((0.04, 0.80, 1.60)):
        target = max((x for x in times if x <= t + 0.0001), default=times[0])
        img = folder / f"frame{i}.jpg"
        run_bin(
            "ffmpeg", "-nostdin", "-i", str(base), "-vf", f"select='gte(t\\,{target - 0.0005:.6f})',scale='min(720,iw)':-2",
            "-frames:v", "1", "-q:v", "3", str(img),
        )
        frames.append(img)
    return clip, frames


def extract_hx_visual_2s(video: pathlib.Path, v_idx: int | None = None) -> dict[str, float]:
    """Extract 4 performance-track opening [0, 2.000s) visual scalars (exact NumPy/stdlib parity).

    Uses exact integer row-luminance thresholding (299*R + 587*G + 114*B >= 12000*w) in BOTH
    NumPy (float64) and pure-Python paths so boundary pixels (11.999 / 12.000 / 12.001) never diverge.
    """
    w, h = 180, 320
    opts = ["-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,webm"]
    map_spec = f"0:{v_idx}" if v_idx is not None else "0:v:0"
    vf = f"trim=start=0:end=2.0,select='lt(t\\,2.0)',fps=2.5,scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black"
    raw = run_bin(
        "ffmpeg", "-nostdin", *opts, "-i", str(video),
        "-map", map_spec, "-vf", vf, "-frames:v", "5",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    )
    frame_bytes = w * h * 3
    nfr = len(raw) // frame_bytes
    if nfr < 2:
        raise ValueError("有效开头画面帧数不足，无法提取 4 项视觉特征")
    raw = raw[: nfr * frame_bytes]
    thresh_row = 12000 * w
    try:
        import numpy as np  # type: ignore

        u8 = np.frombuffer(raw, dtype=np.uint8).reshape(nfr, h, w, 3)
        g0_int = u8[0, :, :, 0].astype(np.int64) * 299 + u8[0, :, :, 1].astype(np.int64) * 587 + u8[0, :, :, 2].astype(np.int64) * 114
        act = np.where(g0_int.sum(axis=1) >= thresh_row)[0]
        y0, y1 = (int(act[0]), int(act[-1]) + 1) if len(act) >= 40 else (0, h)
        arr = u8.astype(np.float64)
        r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
        gray = (299.0 * r + 587.0 * g + 114.0 * b) / 1000.0
        ga = gray[:, y0:y1, :]
        warmth = float(np.mean(r[:, y0:y1, :] - b[:, y0:y1, :]))
        motion = float(np.mean([np.mean(np.abs(ga[k + 1] - ga[k])) for k in range(nfr - 1)]))
        em0 = np.abs(ga[0][:, 2:] - ga[0][:, :-2])[1:-1, :] + np.abs(ga[0][2:, :] - ga[0][:-2, :])[:, 1:-1]
        eh = em0.shape[0]
        e_top = float(np.mean(em0[: int(eh * 0.25), :]))
        e_ctr = float(np.mean(em0[int(eh * 0.25) : int(eh * 0.65), int(w * 0.2) : int(w * 0.8)]))
        return {
            "warmth": round(warmth, 4),
            "edge_ctr": round(e_ctr, 4),
            "motion_mean": round(motion, 4),
            "edge_top": round(e_top, 4),
        }
    except ImportError:
        pass

    # Pure-Python fallback (exact integer active-row threshold + float64 parity under -S)
    mv = memoryview(raw)
    grays: list[list[float]] = []
    g0_row_sums: list[int] = []
    for k in range(nfr):
        off = k * frame_bytes
        fr = mv[off : off + frame_bytes]
        if k == 0:
            g0_int = [299 * fr[i] + 587 * fr[i + 1] + 114 * fr[i + 2] for i in range(0, frame_bytes, 3)]
            g0_row_sums = [sum(g0_int[y * w : (y + 1) * w]) for y in range(h)]
            grays.append([v / 1000.0 for v in g0_int])
        else:
            grays.append([(299 * fr[i] + 587 * fr[i + 1] + 114 * fr[i + 2]) / 1000.0 for i in range(0, frame_bytes, 3)])
    g0 = grays[0]
    act_rows = [y for y in range(h) if g0_row_sums[y] >= thresh_row]
    y0, y1 = (act_rows[0], act_rows[-1] + 1) if len(act_rows) >= 40 else (0, h)
    ah = y1 - y0
    pix_n = ah * w
    warm_sum = 0.0
    for k in range(nfr):
        base = k * frame_bytes + y0 * w * 3
        span = mv[base : base + pix_n * 3]
        warm_sum += sum(span[0::3]) - sum(span[2::3])
    warmth = warm_sum / (nfr * pix_n)
    mot_sum = 0.0
    s0, s1 = y0 * w, y1 * w
    for k in range(nfr - 1):
        a, b_fr = grays[k], grays[k + 1]
        mot_sum += sum(abs(b_fr[i] - a[i]) for i in range(s0, s1)) / pix_n
    motion = mot_sum / (nfr - 1)
    eh = ah - 2
    ew = w - 2
    top_end = int(eh * 0.25)
    ctr_end = int(eh * 0.65)
    x0, x1 = int(w * 0.2), int(w * 0.8)
    top_sum = ctr_sum = 0.0
    for dy in range(eh):
        if dy >= ctr_end:
            break
        yy = y0 + dy + 1
        row_c = yy * w
        row_u = (yy - 1) * w
        row_d = (yy + 1) * w
        if dy < top_end:
            for dx in range(ew):
                cx = dx + 1
                top_sum += abs(g0[row_c + cx + 1] - g0[row_c + cx - 1]) + abs(g0[row_d + cx] - g0[row_u + cx])
        else:
            for dx in range(x0, x1):
                cx = dx + 1
                ctr_sum += abs(g0[row_c + cx + 1] - g0[row_c + cx - 1]) + abs(g0[row_d + cx] - g0[row_u + cx])
    e_top = top_sum / max(1, top_end * ew)
    e_ctr = ctr_sum / max(1, (ctr_end - top_end) * (x1 - x0))
    return {
        "warmth": round(warmth, 4),
        "edge_ctr": round(e_ctr, 4),
        "motion_mean": round(motion, 4),
        "edge_top": round(e_top, 4),
    }
