"""Zero-API deterministic post-watch physical fact verification & bidirectional PK reconciler.

Design principles (strictly offline, stdlib + local FFmpeg only, zero model API calls):
1. First-watch prompt isolation: this module runs strictly AFTER both forward (A->B) and
   reverse (B->A) natural blind passes have returned. Never inject technical statistics into
   first-watch prompts.
2. Explicit 3-state probe outputs: every physical probe returns `verified`, `refuted`, or
   `inconclusive` with transparent metrics, strict `[0.0, window_sec)` window bounds, sanitized
   error categories, and strict honesty boundaries (never claims open-set semantic object
   recognition or vocal separation under loud accompaniment).
3. Lossless bidirectional preservation: retains both passes' observations and edit tips
   (`pass_observations`, `edit_tips_by_pass`), performs subject-scoped clause attribution so
   cross-side comparison sentences never pollute the opposite side, detects opposite-polarity
   conflicts strictly per video side (A vs A, B vs B), pauses only the affected edit-tip
   clauses, and applies a conservative structured 3-condition AND downgrade gate
   (`decided` -> `decided_needs_fact_review`, `official_recommendation = False`) without ever
   force-flipping the winner.
"""
from __future__ import annotations

import array
from fractions import Fraction
import hashlib
import json
import math
import pathlib
import re
import shutil
import statistics
import subprocess
import tempfile
from typing import Any

# Explicit sentinel indicating that a caller requested separate native-sample-rate audio probing
# on an audible source, and local native WAV extraction failed. Probes MUST return `inconclusive`
# (`native_audio_probe_unavailable`) and NEVER fall back to probing a 16kHz AAC model slice!
NATIVE_AUDIO_PROBE_FAILED = "__NATIVE_AUDIO_PROBE_FAILED__"


def compute_audio_probe_fingerprint(
    probe_media: str | pathlib.Path | bytes | bytearray | None,
) -> str:
    """Canonical fingerprint for local native audio probe media (`""` if absent, sentinel if failed, else SHA-256)."""
    if probe_media is None:
        return ""
    if probe_media == NATIVE_AUDIO_PROBE_FAILED:
        return NATIVE_AUDIO_PROBE_FAILED
    if isinstance(probe_media, (bytes, bytearray)):
        return hashlib.sha256(bytes(probe_media)).hexdigest()
    try:
        p = pathlib.Path(probe_media)
        if p.is_file():
            return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        pass
    return ""

# ---------------------------------------------------------------------------
# Internal FFmpeg / FFprobe Pure-Stdlib Helpers
# ---------------------------------------------------------------------------

_FFMPEG_TIMEOUT = 25


def _to_fraction(val: float | int | str | Fraction) -> Fraction:
    if isinstance(val, Fraction):
        return val
    if isinstance(val, int):
        return Fraction(val, 1)
    return Fraction(str(val).strip())


def _parse_rate_frac(rate_str: Any) -> Fraction | None:
    s = str(rate_str or "").strip()
    if not s or s in ("0/0", "N/A"):
        return None
    if "/" in s:
        a, b = s.split("/", 1)
        try:
            fa, fb = Fraction(a.strip()), Fraction(b.strip())
            return fa / fb if fa > 0 and fb > 0 else None
        except (ValueError, ZeroDivisionError):
            return None
    try:
        f = Fraction(s)
        return f if f > 0 else None
    except (ValueError, ZeroDivisionError):
        return None


def _fmt_pts_display(pts_raw: float | Fraction, *boundaries: float | Fraction) -> float:
    """Round PTS to 3dp for clean display UNLESS rounding would cross a half-open boundary
    (e.g. 1.9996s -> 2.000s, 1.9999996s -> 2.000000s, or 3.4999996s -> 3.500000s), in which
    case escalate precision (6, 7, 9 dp, then exact float) so display stays on the true side.
    """
    pf = _to_fraction(pts_raw)
    bf = [_to_fraction(b) for b in boundaries]
    fv = float(pf)
    for nd in (3, 6, 7, 9):
        cand = round(fv, nd)
        cf = Fraction(str(cand))
        crossed = any((pf < b <= cf) or (pf >= b > cf) for b in bf)
        if not crossed:
            return cand
    return fv


def _find_bin(name: str) -> str | None:
    return shutil.which(name)


def _guess_suffix(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if len(data) >= 12 and data[:4] in (b"RIFF", b"RF64") and data[8:12] == b"WAVE":
        return ".wav"
    if data.startswith(b"RIFF") and len(data) >= 12 and data[8:12] == b"WEBP":
        return ".webp"
    return ".mp4"


class _MediaContext:
    """Resolve a path or raw bytes into a local readable file path with automatic cleanup.

    Gracefully catches local I/O errors (e.g. read-only temp dir) so a post-watch local probe
    failure NEVER crashes a response after upstream model calls already completed.
    """

    def __init__(self, media: str | pathlib.Path | bytes | bytearray | None) -> None:
        self._media = media
        self._td: tempfile.TemporaryDirectory[str] | None = None
        self.path: pathlib.Path | None = None
        self.is_image_hint: bool = False
        self.is_audio_hint: bool = False
        self.io_error_category: str = ""

    def __enter__(self) -> _MediaContext:
        m = self._media
        if m is None:
            return self
        if isinstance(m, (bytes, bytearray)):
            raw = bytes(m)
            if len(raw) < 16:
                return self
            suf = _guess_suffix(raw)
            try:
                self._td = tempfile.TemporaryDirectory(prefix="shine_fv_")
                p = pathlib.Path(self._td.name) / f"media{suf}"
                p.write_bytes(raw)
                self.path = p
                self.is_image_hint = suf in (".jpg", ".png", ".webp")
                self.is_audio_hint = suf == ".wav"
            except OSError:
                self.path = None
                self.io_error_category = "local_temp_io_error"
                if self._td is not None:
                    try:
                        self._td.cleanup()
                    except OSError:
                        pass
                    self._td = None
            return self
        try:
            p = pathlib.Path(m)
            if p.is_file() and p.stat().st_size >= 16:
                self.path = p
                suf = p.suffix.lower()
                self.is_image_hint = suf in (".jpg", ".jpeg", ".png", ".webp", ".bmp")
                self.is_audio_hint = suf in (".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg")
        except (OSError, TypeError, ValueError):
            self.path = None
            self.io_error_category = "local_path_io_error"
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._td is not None:
            try:
                self._td.cleanup()
            except OSError:
                pass
            self._td = None


def _run_cmd_checked(args: list[str], *, timeout: int = _FFMPEG_TIMEOUT) -> tuple[bytes | None, str]:
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            check=True,
            timeout=timeout,
        )
        return proc.stdout, ""
    except subprocess.TimeoutExpired:
        return None, "subprocess_timeout"
    except subprocess.SubprocessError:
        return None, "subprocess_failed"
    except OSError:
        return None, "subprocess_os_error"


def _run_cmd(args: list[str], *, timeout: int = _FFMPEG_TIMEOUT) -> bytes | None:
    out, _ = _run_cmd_checked(args, timeout=timeout)
    return out


def _ffprobe_video_meta(
    path: pathlib.Path,
    *,
    include_frames: bool = True,
    window_sec: float | None = None,
) -> dict[str, Any] | None:
    ffprobe = _find_bin("ffprobe")
    if not ffprobe:
        return None
    cmd = [
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height,codec_name,time_base,r_frame_rate,avg_frame_rate,nb_frames,duration,duration_ts",
    ]
    if include_frames:
        if window_sec is not None and window_sec > 0:
            cmd += ["-read_intervals", f"%+{float(window_sec) + 0.35:.2f}"]
        cmd += ["-show_entries", "frame=pts,best_effort_timestamp,pts_time,best_effort_timestamp_time"]
    cmd += ["-of", "json", str(path)]
    out = _run_cmd(cmd)
    if not out:
        return None
    try:
        data = json.loads(out.decode("utf-8", errors="replace"))
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    streams = data.get("streams") or []
    if not streams or not isinstance(streams, list) or not isinstance(streams[0], dict):
        return None
    st = streams[0]
    w = int(st.get("width") or 0)
    h = int(st.get("height") or 0)
    if w <= 0 or h <= 0:
        return None
    fps_frac = _parse_rate_frac(st.get("avg_frame_rate")) or _parse_rate_frac(st.get("r_frame_rate")) or Fraction(15, 1)
    fps = float(fps_frac)
    tb_frac = _parse_rate_frac(st.get("time_base"))
    frames_pts_frac: list[Fraction] = []
    for i, fr in enumerate(data.get("frames") or []):
        t_frac: Fraction | None = None
        if isinstance(fr, dict):
            # Prefer exact integer pts * stream time_base (avoids FFprobe 6dp pts_time rounding on 100ns/fine timebases!)
            pts_int = fr.get("pts")
            if pts_int is None:
                pts_int = fr.get("best_effort_timestamp")
            if pts_int is not None and tb_frac is not None:
                try:
                    t_frac = Fraction(int(pts_int), 1) * tb_frac
                except (TypeError, ValueError):
                    t_frac = None
            if t_frac is None:
                t_raw = fr.get("pts_time")
                if t_raw is None:
                    t_raw = fr.get("best_effort_timestamp_time")
                if t_raw is not None:
                    try:
                        t_frac = Fraction(str(t_raw).strip())
                    except (TypeError, ValueError):
                        t_frac = None
        if t_frac is None:
            t_frac = Fraction(i, 1) / fps_frac
        frames_pts_frac.append(t_frac)
    dur_frac = Fraction(0, 1)
    dur_ts = st.get("duration_ts")
    if dur_ts is not None and tb_frac is not None:
        try:
            df = Fraction(int(dur_ts), 1) * tb_frac
            if df > 0:
                dur_frac = df
        except (TypeError, ValueError):
            pass
    if dur_frac <= 0 and st.get("duration") is not None:
        try:
            df = Fraction(str(st.get("duration")).strip())
            if df > 0:
                dur_frac = df
        except (TypeError, ValueError):
            pass
    return {
        "width": w,
        "height": h,
        "codec_name": str(st.get("codec_name") or "").lower(),
        "fps": fps,
        "fps_frac": fps_frac,
        "time_base_frac": tb_frac,
        "duration": float(dur_frac),
        "duration_frac": dur_frac,
        "frames_pts": [float(x) for x in frames_pts_frac],
        "frames_pts_frac": frames_pts_frac,
    }


def _parse_rate(rate_str: Any) -> float:
    s = str(rate_str or "").strip()
    if not s or s in ("0/0", "N/A"):
        return 0.0
    if "/" in s:
        a, b = s.split("/", 1)
        try:
            na, nb = float(a), float(b)
            return na / nb if nb > 0 and na > 0 else 0.0
        except ValueError:
            return 0.0
    try:
        v = float(s)
        return v if v > 0 and math.isfinite(v) else 0.0
    except ValueError:
        return 0.0


def _decode_gray_frames(
    path: pathlib.Path,
    *,
    scale_w: int,
    scale_h: int,
    window_sec: float | None = None,
    flags: str = "area",
    fps_filter: float | None = None,
    passthrough: bool = False,
    max_frames: int | None = None,
) -> bytes | None:
    ffmpeg = _find_bin("ffmpeg")
    if not ffmpeg:
        return None
    vf_parts: list[str] = []
    if fps_filter is not None and fps_filter > 0:
        vf_parts.append(f"fps={fps_filter}")
    vf_parts.append(f"scale={scale_w}:{scale_h}:flags={flags}")
    vf_parts.append("format=gray")
    if passthrough:
        base_cmd = [ffmpeg, "-nostdin", "-v", "error", "-i", str(path), "-map", "0:v:0", "-an"]
        tail = ["-vf", ",".join(vf_parts)]
        if max_frames is not None and max_frames > 0:
            tail += ["-frames:v", str(int(max_frames))]
        tail += ["-c:v", "rawvideo", "-f", "rawvideo", "pipe:1"]
        out = _run_cmd(base_cmd + ["-fps_mode", "passthrough"] + tail)
        if out is None:
            out = _run_cmd(base_cmd + ["-vsync", "0"] + tail)
        return out
    cmd = [ffmpeg, "-nostdin", "-v", "error", "-i", str(path), "-map", "0:v:0"]
    if window_sec is not None and window_sec > 0:
        # Decode a slight buffer for container timestamp rounding; callers strictly filter pts < window_sec!
        cmd += ["-t", f"{window_sec + 0.08:.3f}"]
    cmd += ["-an", "-vf", ",".join(vf_parts)]
    if max_frames is not None and max_frames > 0:
        cmd += ["-frames:v", str(int(max_frames))]
    cmd += ["-c:v", "rawvideo", "-f", "rawvideo", "pipe:1"]
    return _run_cmd(cmd)


def _mean_std_u8(buf: bytes | bytearray | memoryview) -> tuple[float, float]:
    n = len(buf)
    if n == 0:
        return 0.0, 0.0
    total = sum(buf)
    mean = total / n
    if n >= 512:
        counts = [0] * 256
        for b in buf:
            counts[b] += 1
        var = sum(c * ((v - mean) ** 2) for v, c in enumerate(counts) if c) / n
        return mean, math.sqrt(var)
    var = sum((b - mean) ** 2 for b in buf) / n
    return mean, math.sqrt(var)


def _rect_pixels(frame: memoryview, w: int, x0: int, y0: int, x1: int, y1: int) -> bytearray:
    out = bytearray((x1 - x0) * (y1 - y0))
    rw = x1 - x0
    pos = 0
    for y in range(y0, y1):
        row_start = y * w + x0
        out[pos:pos + rw] = frame[row_start:row_start + rw]
        pos += rw
    return out


# ---------------------------------------------------------------------------
# Probe 1: Full-Frame + Inset Sub-Region Black Flash Probe
# ---------------------------------------------------------------------------

def probe_black_flash(
    video_path_or_bytes: str | pathlib.Path | bytes | bytearray | None,
    window_sec: float = 5.0,
) -> dict[str, Any]:
    """Detect (a) transient full-frame solid dark frames (mean < 14 and std < 4.0, strictly in
    [0.20, window_sec)) AND (b) spatial sub-region / inset flat-box flashes where a previously
    textured region (prev_std > 20) collapses for >=1 frame to uniform dark (cur_std < 3.0 and
    cur_mean < 35). Strictly distinguishes dark-mode UI (high texture std >= 25) and continuous
    all-black screens from transient black flashes, and returns `inconclusive` if zero frames exist
    after the 0.20s opening fade-in window.
    """
    base: dict[str, Any] = {
        "probe": "black_flash",
        "status": "inconclusive",
        "has_black_flash": False,
        "continuous_black_screen": False,
        "full_frame_flashes": [],
        "inset_flashes": [],
        "dark_ui_detected": False,
        "frame_count": 0,
        "inspected_post_fade_frames": 0,
        "duration_s": 0.0,
        "window_sec": float(window_sec),
        "error_category": "",
        "reason": "",
    }
    if not _find_bin("ffmpeg") or not _find_bin("ffprobe"):
        base["reason"] = "ffmpeg_unavailable"
        base["error_category"] = "ffmpeg_unavailable"
        return base

    try:
        with _MediaContext(video_path_or_bytes) as ctx:
            if ctx.io_error_category:
                base["reason"] = ctx.io_error_category
                base["error_category"] = ctx.io_error_category
                return base
            if ctx.path is None or ctx.is_audio_hint:
                base["reason"] = "media_missing_or_non_video"
                return base
            meta = _ffprobe_video_meta(ctx.path, include_frames=True, window_sec=window_sec)
            if not meta:
                base["reason"] = "media_decode_failed"
                base["error_category"] = "media_decode_failed"
                return base
            is_single_img = ctx.is_image_hint or (
                meta["codec_name"] in ("mjpeg", "png", "webp", "bmp") and len(meta["frames_pts"]) <= 1
            )
            if is_single_img:
                base["reason"] = "single_image_no_temporal_flash"
                return base

            # 16x24 micro-grid on 64x96 (4x4 pixels/block, point-sampled to avoid border bleed)
            probed_pts = meta.get("frames_pts") or []
            if len(probed_pts) < 2:
                base["reason"] = "too_few_frames"
                return base
            gw, gh = 16, 24
            bw, bh = 4, 4
            sw, sh = gw * bw, gh * bh  # 64 x 96
            raw = _decode_gray_frames(
                ctx.path,
                scale_w=sw,
                scale_h=sh,
                flags="neighbor",
                passthrough=True,
                max_frames=len(probed_pts),
            )
            if not raw:
                base["reason"] = "frame_decode_failed"
                base["error_category"] = "frame_decode_failed"
                return base
            fsz = sw * sh
            n_frames = len(raw) // fsz
            if n_frames < 2:
                base["reason"] = "too_few_frames"
                return base
            if n_frames != len(probed_pts):
                base["status"] = "inconclusive"
                base["reason"] = f"frame_pts_mismatch(decoded={n_frames},probed={len(probed_pts)})"
                return base

            mv = memoryview(raw)
            pts_frac_list = meta.get("frames_pts_frac") or [_to_fraction(x) for x in probed_pts]
            # Strict exact rational half-open window [0, window_sec): ZERO float/timebase rounding error!
            win_frac = _to_fraction(window_sec)
            fade_frac = Fraction(1, 5)
            valid_indices = [i for i in range(n_frames) if 0 <= pts_frac_list[i] < win_frac]
            if len(valid_indices) < 2:
                base["frame_count"] = len(valid_indices)
                base["reason"] = "insufficient_frames_within_window"
                return base

            n_use = len(valid_indices)
            base["frame_count"] = n_use
            base["duration_s"] = round(float(pts_frac_list[valid_indices[-1]]), 3)

            frames = [mv[i * fsz:(i + 1) * fsz] for i in valid_indices]
            pts_use = [pts_frac_list[i] for i in valid_indices]

            post_fade_idxs = [idx for idx, t in enumerate(pts_use) if t >= fade_frac]
            base["inspected_post_fade_frames"] = len(post_fade_idxs)
            if len(post_fade_idxs) < 2:
                # Require >= 2 post-fade frames to distinguish continuous black from transient flash or refute flashes!
                base["status"] = "inconclusive"
                base["reason"] = (
                    "no_frames_after_opening_fade_window"
                    if not post_fade_idxs
                    else "insufficient_post_fade_frames"
                )
                return base
            if pts_use[post_fade_idxs[-1]] - pts_use[post_fade_idxs[0]] <= 0:
                base["status"] = "inconclusive"
                base["reason"] = "insufficient_post_fade_temporal_span"
                return base

            # Pass A: Full-frame stats & dark-UI detection (fast mean gate skips std histogram on bright frames)
            full_dark_candidates: list[dict[str, Any]] = []
            frame_means: list[float] = []
            frame_stds: list[float] = []
            dark_ui_frames = 0
            non_dark_post_fade = 0
            for idx, fr in enumerate(frames):
                mn = sum(fr) / fsz
                sd = _mean_std_u8(fr)[1] if mn < 65.0 else 99.0
                frame_means.append(mn)
                frame_stds.append(sd)
                t = pts_use[idx]
                if t >= fade_frac:
                    if mn < 14.0 and sd < 4.0:
                        full_dark_candidates.append({
                            "frame": valid_indices[idx],
                            "pts_s": _fmt_pts_display(t, fade_frac, win_frac),
                            "mean": round(mn, 2),
                            "std": round(sd, 2),
                        })
                    else:
                        non_dark_post_fade += 1
                        if mn < 60.0 and sd >= 25.0:
                            dark_ui_frames += 1

            # Distinguish continuous solid black screen (100% of post-0.2s frames dark & 0 bright frames)
            # from transient full-frame black flash events.
            all_frames_dark = all(m < 14.0 and s < 4.0 for m, s in zip(frame_means, frame_stds))
            if full_dark_candidates and non_dark_post_fade == 0 and all_frames_dark and len(post_fade_idxs) >= 2:
                base["continuous_black_screen"] = True
                base["has_black_flash"] = False
                base["status"] = "inconclusive"
                base["reason"] = "continuous_black_screen_not_transient_flash"
                return base

            full_flashes = full_dark_candidates

            # Pass B: Micro-block (16x24 on 64x96) fast filter -> exact sub-region flat-box flash detection
            blk_px = bw * bh  # 16
            dark_sum_lim = int(36.0 * blk_px)
            blk_mean = [[0.0] * (gw * gh) for _ in range(n_use)]
            blk_min = [[0] * (gw * gh) for _ in range(n_use)]
            blk_max = [[255] * (gw * gh) for _ in range(n_use)]
            for idx, fr in enumerate(frames):
                bm = blk_mean[idx]
                bmn = blk_min[idx]
                bmx = blk_max[idx]
                for gy in range(gh):
                    y0 = gy * bh
                    row_base = gy * gw
                    r0 = y0 * sw
                    r1 = r0 + sw
                    r2 = r1 + sw
                    r3 = r2 + sw
                    for gx in range(gw):
                        x0 = gx * bw
                        s0 = fr[r0 + x0:r0 + x0 + bw]
                        s1 = fr[r1 + x0:r1 + x0 + bw]
                        s2 = fr[r2 + x0:r2 + x0 + bw]
                        s3 = fr[r3 + x0:r3 + x0 + bw]
                        s_val = sum(s0) + sum(s1) + sum(s2) + sum(s3)
                        bi = row_base + gx
                        bm[bi] = s_val / blk_px
                        if s_val < dark_sum_lim:
                            bmn[bi] = min(min(s0), min(s1), min(s2), min(s3))
                            bmx[bi] = max(max(s0), max(s1), max(s2), max(s3))

            win_shapes = ((4, 2), (3, 2))
            full_flash_frames = {x["frame"] for x in full_flashes}
            inset_flashes: list[dict[str, Any]] = []

            for idx in range(1, n_use):
                t = pts_use[idx]
                if t < fade_frac or valid_indices[idx] in full_flash_frames:
                    continue
                bm = blk_mean[idx]
                bmn = blk_min[idx]
                bmx = blk_max[idx]
                best_hit: dict[str, Any] | None = None

                for ww, wh in win_shapes:
                    if best_hit is not None:
                        break
                    for gy in range(0, gh - wh + 1):
                        for gx in range(0, gw - ww + 1):
                            w_lo = 255
                            w_hi = 0
                            w_sum = 0.0
                            ok = True
                            for dy in range(wh):
                                rb = (gy + dy) * gw + gx
                                for dx in range(ww):
                                    bi = rb + dx
                                    if bm[bi] >= 36.0 or (bmx[bi] - bmn[bi]) > 22:
                                        ok = False
                                        break
                                    w_sum += bm[bi]
                                    if bmn[bi] < w_lo:
                                        w_lo = bmn[bi]
                                    if bmx[bi] > w_hi:
                                        w_hi = bmx[bi]
                                if not ok:
                                    break
                            if not ok:
                                continue
                            if (w_sum / (ww * wh)) >= 35.0 or (w_hi - w_lo) > 24:
                                continue

                            # Exact Popoviciu bound: std <= (max - min) / 2, so prev_sd > 20.0 is impossible
                            # unless at least one of the prior 5 frames has window range (p_hi - p_lo) > 40.
                            may_have_prev_tex = False
                            for back in range(1, min(6, idx) + 1):
                                p_bmn = blk_min[idx - back]
                                p_bmx = blk_max[idx - back]
                                p_lo = 255
                                p_hi = 0
                                for dy in range(wh):
                                    rb = (gy + dy) * gw + gx
                                    for dx in range(ww):
                                        bi = rb + dx
                                        if p_bmn[bi] < p_lo:
                                            p_lo = p_bmn[bi]
                                        if p_bmx[bi] > p_hi:
                                            p_hi = p_bmx[bi]
                                if (p_hi - p_lo) > 40:
                                    may_have_prev_tex = True
                                    break
                            if not may_have_prev_tex:
                                continue

                            x0, y0, x1, y1 = gx * bw, gy * bh, (gx + ww) * bw, (gy + wh) * bh
                            cur_px = _rect_pixels(frames[idx], sw, x0, y0, x1, y1)
                            cur_mn, cur_sd = _mean_std_u8(cur_px)
                            if not (cur_sd < 3.0 and cur_mn < 35.0):
                                continue

                            prev_sd = 0.0
                            prev_mn = 0.0
                            run_start = idx
                            for back in range(1, min(6, idx) + 1):
                                p_px = _rect_pixels(frames[idx - back], sw, x0, y0, x1, y1)
                                pmn, psd = _mean_std_u8(p_px)
                                if psd < 3.0 and pmn < 35.0:
                                    run_start = idx - back
                                    continue
                                prev_mn, prev_sd = pmn, psd
                                break
                            if prev_sd <= 20.0:
                                continue

                            recovery_seen = False
                            for fwd_step in range(1, min(6, n_use - idx)):
                                n_px = _rect_pixels(frames[idx + fwd_step], sw, x0, y0, x1, y1)
                                nmn, nsd = _mean_std_u8(n_px)
                                if nsd > 15.0 or nmn > cur_mn + 35.0:
                                    recovery_seen = True
                                    break

                            bright_sides = 0
                            if gy > 0:
                                top_m = sum(bm[(gy - 1) * gw + gx + d] for d in range(ww)) / ww
                                if top_m > 55.0:
                                    bright_sides += 1
                            if gy + wh < gh:
                                bot_m = sum(bm[(gy + wh) * gw + gx + d] for d in range(ww)) / ww
                                if bot_m > 55.0:
                                    bright_sides += 1
                            if gx > 0:
                                lft_m = sum(bm[(gy + d) * gw + (gx - 1)] for d in range(wh)) / wh
                                if lft_m > 55.0:
                                    bright_sides += 1
                            if gx + ww < gw:
                                rgt_m = sum(bm[(gy + d) * gw + (gx + ww)] for d in range(wh)) / wh
                                if rgt_m > 55.0:
                                    bright_sides += 1

                            framed_on_light = bright_sides >= 3
                            end_on_light = (idx >= n_use - 2) and frame_means[idx] > 85.0
                            if not (recovery_seen or framed_on_light or end_on_light):
                                continue
                            if frame_means[idx] < 85.0 and not framed_on_light:
                                fast_rec = False
                                for fwd_step in range(1, min(3, n_use - idx)):
                                    n_px = _rect_pixels(frames[idx + fwd_step], sw, x0, y0, x1, y1)
                                    nmn, nsd = _mean_std_u8(n_px)
                                    if nsd > 35.0 and nmn > 60.0 and abs(nmn - prev_mn) < 25.0:
                                        fast_rec = True
                                        break
                                if not (fast_rec and prev_sd > 35.0 and prev_mn > 60.0 and cur_mn < 16.0):
                                    continue

                            score = prev_sd - cur_sd + (20.0 if framed_on_light else 0.0)
                            cand = {
                                "frame": valid_indices[idx],
                                "pts_s": _fmt_pts_display(t, fade_frac, win_frac),
                                "run_start_frame": valid_indices[run_start],
                                "bbox_norm": [
                                    round(x0 / sw, 3),
                                    round(y0 / sh, 3),
                                    round(x1 / sw, 3),
                                    round(y1 / sh, 3),
                                ],
                                "mean": round(cur_mn, 2),
                                "std": round(cur_sd, 2),
                                "prev_std": round(prev_sd, 2),
                                "framed_on_light": framed_on_light,
                                "recovery_seen": recovery_seen,
                                "_score": score,
                            }
                            if best_hit is None or cand["_score"] > best_hit["_score"]:
                                best_hit = cand

                if best_hit is not None:
                    best_hit.pop("_score", None)
                    inset_flashes.append(best_hit)

            has_flash = bool(full_flashes or inset_flashes)
            base["full_frame_flashes"] = full_flashes
            base["inset_flashes"] = inset_flashes
            base["has_black_flash"] = has_flash
            base["dark_ui_detected"] = bool((not has_flash) and dark_ui_frames >= 3)
            if has_flash:
                base["status"] = "verified"
                first_ev = full_flashes[0] if full_flashes else inset_flashes[0]
                kind = "full_frame_black_flash" if full_flashes else "inset_black_flash"
                base["reason"] = f"{kind}@{first_ev['pts_s']:.3f}s(mean={first_ev['mean']},std={first_ev['std']})"
            else:
                base["status"] = "refuted"
                base["reason"] = (
                    "dark_ui_high_texture_no_black_flash" if base["dark_ui_detected"] else "no_black_flash_detected"
                )
            return base
    except OSError:
        base["status"] = "inconclusive"
        base["error_category"] = "local_probe_io_error"
        base["reason"] = "local_probe_io_error"
        return base


# ---------------------------------------------------------------------------
# Probe 2: Per-Frame Letterbox / Pillarbox Border Probe
# ---------------------------------------------------------------------------

def _scan_single_panel_letterbox(
    gray: memoryview,
    w: int,
    h: int,
    *,
    is_strip_tile: bool = False,
) -> dict[str, Any]:
    x_lo = int(round(w * 0.12))
    x_hi = max(x_lo + 1, int(round(w * 0.88)))
    y_lo = int(round(h * 0.12))
    y_hi = max(y_lo + 1, int(round(h * 0.88)))

    def _is_black_row(y: int) -> bool:
        seg = gray[y * w + x_lo:y * w + x_hi]
        mn, sd = _mean_std_u8(seg)
        return mn < 12.0 and sd < 1.5

    def _is_black_col(x: int) -> bool:
        col = bytearray(y_hi - y_lo)
        for i, y in enumerate(range(y_lo, y_hi)):
            col[i] = gray[y * w + x]
        mn, sd = _mean_std_u8(col)
        return mn < 12.0 and sd < 1.5

    top = 0
    for y in range(h // 2):
        if _is_black_row(y):
            top += 1
        else:
            break
    bot = 0
    for y in range(h - 1, h // 2 - 1, -1):
        if _is_black_row(y):
            bot += 1
        else:
            break

    left = 0
    right = 0
    if not is_strip_tile:
        for x in range(w // 2):
            if _is_black_col(x):
                left += 1
            else:
                break
        for x in range(w - 1, w // 2 - 1, -1):
            if _is_black_col(x):
                right += 1
            else:
                break

    # Require a valid non-black center content region before confirming letterbox!
    # A solid black frame (mean < 14 and std < 4.0 in the remaining interior) cannot be distinguished
    # from a full black screen and MUST NOT be verified as letterbox.
    cx0 = min(w - 1, left)
    cx1 = max(cx0 + 1, w - right)
    cy0 = min(h - 1, top)
    cy1 = max(cy0 + 1, h - bot)
    rem_w_ratio = (cx1 - cx0) / max(1, w)
    rem_h_ratio = (cy1 - cy0) / max(1, h)

    if rem_w_ratio < 0.10 or rem_h_ratio < 0.10:
        is_solid_black = True
        center_mean, center_std = 0.0, 0.0
    else:
        center_px = _rect_pixels(gray, w, cx0, cy0, cx1, cy1)
        center_mean, center_std = _mean_std_u8(center_px)
        is_solid_black = (center_mean < 14.0 and center_std < 4.0)

    tb_ratio = (top + bot) / max(1, h)
    lr_ratio = (left + right) / max(1, w)
    has_tb = (tb_ratio >= 0.06 and top >= 4 and bot >= 4) or (top / max(1, h) >= 0.08) or (bot / max(1, h) >= 0.08)
    has_lr = (lr_ratio >= 0.06 and left >= 4 and right >= 4) or (left / max(1, w) >= 0.08) or (right / max(1, w) >= 0.08)

    return {
        "top_px": top,
        "bot_px": bot,
        "left_px": left,
        "right_px": right,
        "tb_ratio": round(tb_ratio, 4),
        "lr_ratio": round(lr_ratio, 4),
        "center_mean": round(center_mean, 2),
        "center_std": round(center_std, 2),
        "is_solid_black": bool(is_solid_black),
        "has_letterbox": bool((not is_solid_black) and (has_tb or has_lr)),
    }


def probe_letterbox(
    media_path_or_bytes: str | pathlib.Path | bytes | bytearray | None,
    window_sec: float = 2.0,
    *,
    strip_layout: str = "auto",
    strip_has_pad: bool = False,
) -> dict[str, Any]:
    """Per-frame border scan (top/bot/left/right contiguous rows/cols with mean < 12 and std < 1.5).
    Supports video clips, 6x1 horizontal contact strips, 5x2 10-tile contact strips (1080x768),
    and single images. Requires valid non-black center content (solid black frames return
    `inconclusive`), and distinguishes `none`, `partial_frames`, and `full_duration`.
    """
    base: dict[str, Any] = {
        "probe": "letterbox",
        "status": "inconclusive",
        "coverage": "unknown",
        "has_letterbox": False,
        "strip_layout_used": "video",
        "frame_count": 0,
        "letterbox_frame_indices": [],
        "fullscreen_frame_indices": [],
        "solid_black_frame_indices": [],
        "max_tb_ratio": 0.0,
        "max_lr_ratio": 0.0,
        "per_frame": [],
        "error_category": "",
        "reason": "",
    }
    if not _find_bin("ffmpeg") or not _find_bin("ffprobe"):
        base["reason"] = "ffmpeg_unavailable"
        base["error_category"] = "ffmpeg_unavailable"
        return base

    try:
        with _MediaContext(media_path_or_bytes) as ctx:
            if ctx.io_error_category:
                base["reason"] = ctx.io_error_category
                base["error_category"] = ctx.io_error_category
                return base
            if ctx.path is None or ctx.is_audio_hint:
                base["reason"] = "media_missing_or_non_visual"
                return base
            meta = _ffprobe_video_meta(ctx.path, include_frames=False)
            if not meta:
                base["reason"] = "media_decode_failed"
                base["error_category"] = "media_decode_failed"
                return base
            w, h = meta["width"], meta["height"]
            is_image = ctx.is_image_hint or meta["codec_name"] in ("mjpeg", "png", "webp", "bmp")

            per_frame: list[dict[str, Any]] = []
            if is_image:
                tw, th = w, h
                if tw > 1920:
                    scale = 1920.0 / tw
                    tw, th = 1920, max(16, int(round(th * scale)))
                raw = _decode_gray_frames(ctx.path, scale_w=tw, scale_h=th, window_sec=None, flags="area")
                if not raw or len(raw) < tw * th:
                    base["reason"] = "image_decode_failed"
                    base["error_category"] = "image_decode_failed"
                    return base
                mv = memoryview(raw[:tw * th])

                layout = str(strip_layout or "auto").strip().lower()
                if layout == "auto":
                    if tw / max(1, th) >= 2.6 and tw >= 480:
                        layout = "6x1"
                    elif (
                        tw >= 500
                        and th >= 300
                        and (tw % 5 == 0)
                        and (th % 2 == 0)
                        and 1.25 <= (tw / max(1, th)) <= 1.60
                        and 0.48 <= ((tw / 5.0) / max(1.0, th / 2.0)) <= 0.65
                    ):
                        layout = "5x2"
                    else:
                        layout = "single"
                base["strip_layout_used"] = layout

                if layout == "6x1":
                    for i in range(6):
                        x0 = int(round(i * tw / 6))
                        x1 = int(round((i + 1) * tw / 6))
                        pw = x1 - x0
                        if pw < 16:
                            continue
                        tile = _rect_pixels(mv, tw, x0, 0, x1, th)
                        st = _scan_single_panel_letterbox(memoryview(tile), pw, th, is_strip_tile=True)
                        st["frame_1idx"] = i + 1
                        per_frame.append(st)
                elif layout == "5x2":
                    idx_1 = 0
                    for row_i in range(2):
                        y0 = int(round(row_i * th / 2))
                        y1 = int(round((row_i + 1) * th / 2))
                        ph = y1 - y0
                        for col_i in range(5):
                            x0 = int(round(col_i * tw / 5))
                            x1 = int(round((col_i + 1) * tw / 5))
                            pw = x1 - x0
                            if pw < 16 or ph < 16:
                                continue
                            idx_1 += 1
                            tile = _rect_pixels(mv, tw, x0, y0, x1, y1)
                            st = _scan_single_panel_letterbox(memoryview(tile), pw, ph, is_strip_tile=True)
                            st["frame_1idx"] = idx_1
                            per_frame.append(st)
                else:
                    st = _scan_single_panel_letterbox(mv, tw, th, is_strip_tile=False)
                    st["frame_1idx"] = 1
                    per_frame.append(st)
            else:
                base["strip_layout_used"] = "video"
                sample_fps = max(1.0, min(3.0, 6.0 / max(0.5, float(window_sec))))
                if h > 480:
                    scale = 480.0 / h
                    tw, th = max(16, int(round(w * scale))), 480
                else:
                    tw, th = w, h
                raw = _decode_gray_frames(
                    ctx.path, scale_w=tw, scale_h=th, window_sec=window_sec, flags="area", fps_filter=sample_fps
                )
                if not raw:
                    base["reason"] = "video_decode_failed"
                    base["error_category"] = "video_decode_failed"
                    return base
                fsz = tw * th
                nf = len(raw) // fsz
                if nf == 0:
                    base["reason"] = "zero_frames_decoded"
                    return base
                # Keep strictly within [0, window_sec) expected frame budget
                max_expected = max(1, int(math.floor(float(window_sec) * sample_fps + 0.5)))
                mv = memoryview(raw)
                for i in range(min(nf, max_expected, 18)):
                    fr = mv[i * fsz:(i + 1) * fsz]
                    st = _scan_single_panel_letterbox(fr, tw, th, is_strip_tile=False)
                    st["frame_1idx"] = i + 1
                    per_frame.append(st)

            if not per_frame:
                base["reason"] = "no_panels_analyzed"
                return base

            solid_idx = [p["frame_1idx"] for p in per_frame if p["is_solid_black"]]
            non_black = [p for p in per_frame if not p["is_solid_black"]]
            lb_idx = [p["frame_1idx"] for p in non_black if p["has_letterbox"]]
            fs_idx = [p["frame_1idx"] for p in non_black if not p["has_letterbox"]]

            base["frame_count"] = len(per_frame)
            base["letterbox_frame_indices"] = lb_idx
            base["fullscreen_frame_indices"] = fs_idx
            base["solid_black_frame_indices"] = solid_idx
            base["per_frame"] = per_frame

            # If ALL frames are solid black (no non-black interior content), return inconclusive!
            if not non_black:
                base["coverage"] = "solid_black_unverifiable"
                base["has_letterbox"] = False
                base["status"] = "inconclusive"
                base["reason"] = "solid_black_frames_cannot_distinguish_letterbox"
                return base

            base["max_tb_ratio"] = round(max(p["tb_ratio"] for p in non_black), 4)
            base["max_lr_ratio"] = round(max(p["lr_ratio"] for p in non_black), 4)

            # If preprocessed strip used black pad and ALL tiles have identical bar geometry,
            # mark inconclusive so preprocessing pad is never mistaken for native letterbox.
            if strip_has_pad and len(lb_idx) == len(non_black) and len(non_black) > 1:
                tb_set = {round(p["tb_ratio"], 2) for p in non_black}
                lr_set = {round(p["lr_ratio"], 2) for p in non_black}
                if len(tb_set) == 1 and len(lr_set) == 1:
                    base["coverage"] = "preprocessed_pad_ambiguous"
                    base["has_letterbox"] = False
                    base["status"] = "inconclusive"
                    base["reason"] = "uniform_strip_pad_cannot_verify_native_letterbox"
                    return base

            if len(lb_idx) == 0:
                base["coverage"] = "none"
                base["has_letterbox"] = False
                base["status"] = "refuted"
                base["reason"] = "no_letterbox_on_any_frame"
            elif len(lb_idx) < len(non_black):
                base["coverage"] = "partial_frames"
                base["has_letterbox"] = True
                base["status"] = "verified"
                base["reason"] = f"partial_frames({lb_idx}_of_{len(per_frame)},max_tb={base['max_tb_ratio']:.2f})"
            else:
                base["coverage"] = "full_duration"
                base["has_letterbox"] = True
                base["status"] = "verified"
                base["reason"] = f"full_duration(max_tb={base['max_tb_ratio']:.2f},max_lr={base['max_lr_ratio']:.2f})"
            return base
    except OSError:
        base["status"] = "inconclusive"
        base["error_category"] = "local_probe_io_error"
        base["reason"] = "local_probe_io_error"
        return base


# ---------------------------------------------------------------------------
# Probe 3: Hard Shot-Cut + Tail-Window Absence-Claim Probe
# ---------------------------------------------------------------------------

_ABSENCE_TARGET_RE = (
    r"(?:产品|商品|主体|实物|物品|道具|主角|人物|人脸|正脸|画面主体|关键画面|核心画面|"
    r"切镜|切换|转场|镜头切换|画面变化)"
)
_ABSENCE_VERB_NEG_RE = r"(?:未|没有|没)(?:出现|露出|露|展示|呈现|给到|亮出)"
_ABSENCE_CLAIM_PATTERN = (
    rf"(?:无产品露出|没有产品|没露.{{0,4}}(?:产品|商品)|"
    rf"未露(?:出)?.{{0,2}}{_ABSENCE_TARGET_RE}|"
    rf"(?:未|没有|没)出现.{{0,2}}{_ABSENCE_TARGET_RE}|"
    rf"{_ABSENCE_TARGET_RE}(?:全程|一直|始终|完全|仍|还|都|也|并|均|\s){{0,3}}(?:{_ABSENCE_VERB_NEG_RE}|无露出|未露)|"
    rf"全程未切|无切镜|没有切镜|未切镜|没切镜|全程静止|一镜到底|全程一镜|单镜头到底|无变化|画面没变)"
)
_ABSENCE_CLAIM_RE = re.compile(_ABSENCE_CLAIM_PATTERN)


def probe_shot_cuts(
    video_path_or_bytes: str | pathlib.Path | bytes | bytearray | None,
    window_sec: float = 2.0,
    *,
    absence_claim_text: str = "",
    is_absence_claim: bool = False,
) -> dict[str, Any]:
    """Detect hard shot cuts via downscaled grayscale frame-to-frame MAD strictly inside
    `[0.0, window_sec)`. Flags tail-window hard cuts (`[1.2s, 2.0s)` for 2s; `[3.5s, 5.0s)` for 5s)
    with exact pre/post keyframe timestamps when paired with a unilateral absence/static claim.
    NEVER claims semantic object detection — sets `needs_human_frame_glance=True` honestly.
    """
    tail_start = 1.2 if window_sec <= 2.5 else 3.5
    base: dict[str, Any] = {
        "probe": "shot_cuts",
        "status": "inconclusive",
        "has_hard_cut": False,
        "cuts": [],
        "tail_cuts": [],
        "tail_window_s": [tail_start, round(float(window_sec), 2)],
        "median_mad": 0.0,
        "max_mad": 0.0,
        "frame_count": 0,
        "absence_claim_matched": bool(is_absence_claim or _ABSENCE_CLAIM_RE.search(absence_claim_text or "")),
        "unverified_absence_after_tail_cut": False,
        "needs_human_frame_glance": False,
        "semantic_object_detected": False,
        "glance_timestamps_s": {},
        "honesty_note": "",
        "error_category": "",
        "reason": "",
    }
    if not _find_bin("ffmpeg") or not _find_bin("ffprobe"):
        base["reason"] = "ffmpeg_unavailable"
        base["error_category"] = "ffmpeg_unavailable"
        return base

    try:
        with _MediaContext(video_path_or_bytes) as ctx:
            if ctx.io_error_category:
                base["reason"] = ctx.io_error_category
                base["error_category"] = ctx.io_error_category
                return base
            if ctx.path is None or ctx.is_audio_hint or ctx.is_image_hint:
                base["reason"] = "media_missing_or_non_video"
                return base
            meta = _ffprobe_video_meta(ctx.path, include_frames=True, window_sec=window_sec)
            if not meta:
                base["reason"] = "media_decode_failed"
                base["error_category"] = "media_decode_failed"
                return base
            if meta["codec_name"] in ("mjpeg", "png", "webp", "bmp") and len(meta["frames_pts"]) <= 1:
                base["reason"] = "single_image_no_shot_cuts"
                return base

            probed_pts = meta.get("frames_pts") or []
            if len(probed_pts) < 2:
                base["reason"] = "too_few_frames"
                return base
            if meta["height"] >= meta["width"]:
                sw, sh = 120, 214
            else:
                sw, sh = 214, 120
            raw = _decode_gray_frames(
                ctx.path,
                scale_w=sw,
                scale_h=sh,
                flags="area",
                passthrough=True,
                max_frames=len(probed_pts),
            )
            if not raw:
                base["reason"] = "frame_decode_failed"
                base["error_category"] = "frame_decode_failed"
                return base
            fsz = sw * sh
            nf = len(raw) // fsz
            if nf < 2:
                base["reason"] = "too_few_frames"
                return base
            if nf != len(probed_pts):
                base["status"] = "inconclusive"
                base["reason"] = f"frame_pts_mismatch(decoded={nf},probed={len(probed_pts)})"
                return base

            pts_frac_list = meta.get("frames_pts_frac") or [_to_fraction(x) for x in probed_pts]
            # Strict exact rational half-open window [0, window_sec): ZERO float/timebase rounding error!
            win_frac = _to_fraction(window_sec)
            fade_frac = Fraction(1, 5)
            dedup_gap_frac = Fraction(3, 20)  # exact 0.15s = 150000us!
            tail_start_frac = Fraction(6, 5) if win_frac <= Fraction(5, 2) else Fraction(7, 2)
            valid = [i for i in range(nf) if 0 <= pts_frac_list[i] < win_frac]
            if len(valid) < 2:
                base["frame_count"] = len(valid)
                base["reason"] = "insufficient_frames_within_window"
                return base
            base["frame_count"] = len(valid)

            mv = memoryview(raw)
            mads: list[tuple[int, Fraction, float]] = []
            for k in range(1, len(valid)):
                i_prev, i_cur = valid[k - 1], valid[k]
                p_buf = mv[i_prev * fsz:(i_prev + 1) * fsz:2]
                c_buf = mv[i_cur * fsz:(i_cur + 1) * fsz:2]
                mad = sum(abs(a - b) for a, b in zip(p_buf, c_buf)) / len(p_buf)
                mads.append((i_cur, pts_frac_list[i_cur], mad))

            if not mads:
                base["reason"] = "no_frame_pairs"
                return base

            mad_vals = [x[2] for x in mads]
            med_mad = float(statistics.median(mad_vals))
            max_mad = max(mad_vals)
            base["median_mad"] = round(med_mad, 2)
            base["max_mad"] = round(max_mad, 2)

            raw_cuts: list[dict[str, Any]] = []
            short_clip = len(mads) <= 10
            for f_idx, pts_f, mad in mads:
                if pts_f < fade_frac or pts_f >= win_frac:
                    continue
                is_cut = (mad >= 45.0 and mad >= 2.5 * max(med_mad, 1.0)) or (
                    short_clip and mad >= 55.0 and mad >= 1.8 * max(med_mad, 1.0)
                )
                if is_cut:
                    raw_cuts.append({
                        "frame": f_idx,
                        "_pts_frac": pts_f,
                        "pts_s": _fmt_pts_display(pts_f, fade_frac, tail_start_frac, win_frac),
                        "mad": round(mad, 2),
                    })

            # Exact rational 150ms dedup: 149999us < 3/20 (deduped), 150000us == 3/20 (preserved!)
            cuts_internal: list[dict[str, Any]] = []
            for c in raw_cuts:
                if cuts_internal and (c["_pts_frac"] - cuts_internal[-1]["_pts_frac"]) < dedup_gap_frac:
                    if c["mad"] > cuts_internal[-1]["mad"]:
                        cuts_internal[-1] = c
                else:
                    cuts_internal.append(c)

            # Classify tail cuts strictly on EXACT rational PTS before stripping internal key!
            tail_cuts_internal = [c for c in cuts_internal if tail_start_frac <= c["_pts_frac"] < win_frac]
            cuts = [{k: v for k, v in c.items() if k != "_pts_frac"} for c in cuts_internal]
            tail_cuts = [{k: v for k, v in c.items() if k != "_pts_frac"} for c in tail_cuts_internal]
            base["cuts"] = cuts
            base["tail_cuts"] = tail_cuts
            base["has_hard_cut"] = bool(cuts)

            if tail_cuts_internal and base["absence_claim_matched"]:
                tc_raw = tail_cuts_internal[0]
                tc_frac = tc_raw["_pts_frac"]
                tc_pts = float(tc_frac)
                tc_disp = tc_raw["pts_s"]
                last_pts_frac = pts_frac_list[valid[-1]]
                pre_ts = round(max(0.0, tc_pts - 0.133), 3)
                post_ts = _fmt_pts_display(min(last_pts_frac, tc_frac + Fraction(267, 1000)), win_frac)
                base["unverified_absence_after_tail_cut"] = True
                base["needs_human_frame_glance"] = True
                base["glance_timestamps_s"] = {
                    "pre_cut_ts_s": pre_ts,
                    "cut_ts_s": tc_disp,
                    "post_cut_ts_s": post_ts,
                }
                base["honesty_note"] = (
                    "像素硬切探针仅检出尾段画面突变，无法语义识别具体产品或物体；"
                    f"请人工速览 {pre_ts:.2f}s / {tc_pts:.2f}s / {post_ts:.2f}s 关键帧核实。"
                )

            if cuts:
                base["status"] = "verified"
                base["reason"] = f"hard_cut@{cuts[0]['pts_s']:g}s(mad={cuts[0]['mad']},med={base['median_mad']})"
            else:
                base["status"] = "refuted"
                base["reason"] = f"no_hard_cut(max_mad={base['max_mad']},med={base['median_mad']})"
            return base
    except OSError:
        base["status"] = "inconclusive"
        base["error_category"] = "local_probe_io_error"
        base["reason"] = "local_probe_io_error"
        return base


# ---------------------------------------------------------------------------
# Probe 4: Audio Onset / Silence / Transient Probe (Physical State vs Claim Truth)
# ---------------------------------------------------------------------------

_ZH_NUM_FRAC_MAP: dict[str, Fraction] = {
    "零": Fraction(0), "〇": Fraction(0), "半": Fraction(1, 2),
    "一": Fraction(1), "二": Fraction(2), "两": Fraction(2), "三": Fraction(3), "四": Fraction(4),
    "五": Fraction(5), "六": Fraction(6), "七": Fraction(7), "八": Fraction(8), "九": Fraction(9), "十": Fraction(10),
}
_ZH_NUM_MAP: dict[str, float] = {k: float(v) for k, v in _ZH_NUM_FRAC_MAP.items()}
_SILENCE_TERM = r"(?:静音|无声|没声音|没有声音|空白)"
_NUM_SEC_TOK = r"(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十]+点[零〇一二三四五六七八九]|[零〇半一二两三四五六七八九十])"
_SPAN_LEAD_PREFIX = r"(?:开头|开场|前面|前|首|起初|最初)\s*(?:的)?\s*(?:第)?"
_SPAN_BRIDGE = r"(?:内|之内|中|里|是|为|都|均|几乎|基本|完全|纯|一直|保持|接近|处于|\s){0,10}"
_APPROX_SPAN_RE = re.compile(
    rf"(?:(?:大约|大概|约|差不多)\s*(?:{_SPAN_LEAD_PREFIX})?\s*{_NUM_SEC_TOK}\s*秒|"
    rf"{_SPAN_LEAD_PREFIX}\s*{_NUM_SEC_TOK}\s*秒(?:钟)?(?:半)?\s*(?:左右|上下|大约|大概|约|差不多))"
)
_SPAN_SILENCE_CLAIM_RE = re.compile(
    rf"(?:(?:{_SPAN_LEAD_PREFIX}|(?:全程|全片))\s*({_NUM_SEC_TOK})\s*秒(?:钟)?(半)?{_SPAN_BRIDGE}{_SILENCE_TERM}"
    rf"|静(?:音)?\s*({_NUM_SEC_TOK})\s*秒(?:钟)?(半)?"
    rf"|{_SILENCE_TERM}\s*({_NUM_SEC_TOK})\s*秒(?:钟)?(半)?)"
)
_INDEFINITE_SPAN_RE = re.compile(
    r"(?:(?:前(?:面)?|开头|开场|首|起初|最初)\s*(?:的)?\s*(?:好?几|数|多|若干|一小段|一段|半天|片刻)|前\s*[^\d零〇半一二两三四五六七八九十\s]{1,3}\s*秒)"
)
_ORDINAL_NON_FIRST_SEC_RE = re.compile(
    r"第\s*(?:[2-9]\d*|1\d+|0*[2-9]|1\.\d+|[2-9]\.\d+|二|两|三|四|五|六|七|八|九|十|末|后|尾)\s*秒"
)
_SUBWINDOW_SEC_CUE_RE = re.compile(
    r"(?:开头|开场|前面|前|首|第|起初|最初|半|几|\d)[^\n，,。；;！？!]{0,12}秒"
)
_FULL_SILENCE_CLAIM_RE = re.compile(
    rf"(?:(?:全程|全片)\s*{_SPAN_BRIDGE}{_SILENCE_TERM}|完全\s*(?:静音|无声)|无声画面)"
)


def _ffprobe_media_duration_frac(path: pathlib.Path) -> Fraction:
    """Return exact rational `Fraction` duration (seconds) of primary video stream `v:0`
    (falling back to `v:0` frame PTS + frame duration, then container format duration if no
    video stream exists). Never uses `max(all_streams)` and never uses float epsilon.
    """
    ffprobe = _find_bin("ffprobe")
    if not ffprobe:
        return Fraction(0)
    raw_v0 = _run_cmd([
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=duration,duration_ts,time_base,avg_frame_rate,r_frame_rate",
        "-of", "json", str(path),
    ])
    has_v0 = False
    if raw_v0:
        try:
            d = json.loads(raw_v0.decode("utf-8", errors="replace"))
            streams = (d.get("streams") or []) if isinstance(d, dict) else []
            if streams and isinstance(streams[0], dict):
                has_v0 = True
                st = streams[0]
                dur_ts = st.get("duration_ts")
                tb_frac = _parse_rate_frac(st.get("time_base"))
                if dur_ts is not None and tb_frac is not None:
                    try:
                        vf = Fraction(int(dur_ts), 1) * tb_frac
                        if vf > 0:
                            return vf
                    except (ValueError, TypeError):
                        pass
                if st.get("duration") is not None:
                    vf = Fraction(str(st["duration"]).strip())
                    if vf > 0:
                        return vf
        except (ValueError, TypeError):
            pass
    if has_v0:
        vmeta = _ffprobe_video_meta(path, include_frames=True, window_sec=None)
        if vmeta:
            df = vmeta.get("duration_frac")
            if isinstance(df, Fraction) and df > 0:
                return df
            fpts = vmeta.get("frames_pts_frac")
            if fpts:
                fps_f = vmeta.get("fps_frac") or Fraction(15, 1)
                return fpts[-1] + (Fraction(1, 1) / fps_f if fps_f > 0 else Fraction(0))
    raw_fmt = _run_cmd([
        ffprobe, "-v", "error",
        "-show_entries", "format=duration",
        "-of", "json", str(path),
    ])
    if raw_fmt:
        try:
            d = json.loads(raw_fmt.decode("utf-8", errors="replace"))
            fmt_d = (d.get("format") or {}).get("duration") if isinstance(d, dict) else None
            if fmt_d is not None:
                vf = Fraction(str(fmt_d).strip())
                if vf > 0:
                    return vf
        except (ValueError, TypeError):
            pass
    return Fraction(0)


def _ffprobe_media_duration(path: pathlib.Path) -> float:
    return float(_ffprobe_media_duration_frac(path))


def _parse_zh_or_num_sec_frac(token: str | None, half_suffix: str | None = None) -> Fraction | None:
    s = str(token or "").strip()
    if not s:
        return None
    val: Fraction | None = None
    try:
        vf = Fraction(s)
        if vf > 0:
            val = vf
    except (ValueError, ZeroDivisionError):
        if "点" in s:
            parts = s.split("点", 1)
            ip = _ZH_NUM_FRAC_MAP.get(parts[0])
            fp = _ZH_NUM_FRAC_MAP.get(parts[1])
            if ip is not None and fp is not None and fp < 10:
                val = ip + fp / 10
        elif s in _ZH_NUM_FRAC_MAP:
            val = _ZH_NUM_FRAC_MAP[s]
        elif len(s) == 2 and s[0] == "十" and s[1] in _ZH_NUM_FRAC_MAP:
            val = Fraction(10) + _ZH_NUM_FRAC_MAP[s[1]]
    if val is None or val <= 0:
        return None
    if half_suffix == "半":
        val += Fraction(1, 2)
    return val


def _parse_zh_or_num_sec(token: str | None, half_suffix: str | None = None) -> float | None:
    f = _parse_zh_or_num_sec_frac(token, half_suffix)
    return float(f) if f is not None else None


def _parse_claimed_silence_sec_frac(claim_text: str, window_sec: float | Fraction) -> tuple[Fraction | None, bool]:
    """Return exact rational `(claimed_silence_duration_frac | None, is_full_window_claim)`.

    - Rejects approximate/indefinite/non-first ordinal qualifiers FIRST -> `(None, False)`.
    - Parses explicit decimal/Chinese spans directly to `Fraction` (ZERO binary float error!).
    - NEVER clamps down to `window_sec` and NEVER widens sub-window phrases.
    """
    s = str(claim_text or "").strip()
    if not s:
        return None, False
    if _APPROX_SPAN_RE.search(s) or _INDEFINITE_SPAN_RE.search(s) or _ORDINAL_NON_FIRST_SEC_RE.search(s):
        return None, False
    m = _SPAN_SILENCE_CLAIM_RE.search(s)
    if m:
        raw_tok = m.group(1) or m.group(3) or m.group(5)
        raw_half = m.group(2) or m.group(4) or m.group(6)
        sec_f = _parse_zh_or_num_sec_frac(raw_tok, raw_half)
        if sec_f is not None and sec_f > 0:
            return sec_f, False
    # Hard anti-widening invariant: ANY positional/sub-window second phrase that failed explicit
    # parsing MUST return (None, False) -> inconclusive; NEVER silently widen to full window_sec!
    if _SUBWINDOW_SEC_CUE_RE.search(s):
        return None, False
    if _FULL_SILENCE_CLAIM_RE.search(s):
        return _to_fraction(window_sec), True
    return None, False


def _parse_claimed_silence_sec(claim_text: str, window_sec: float) -> tuple[float | None, bool]:
    f, is_full = _parse_claimed_silence_sec_frac(claim_text, window_sec)
    return (float(f) if f is not None else None), is_full


def probe_audio_onset(
    media_path_or_bytes: str | pathlib.Path | bytes | bytearray | None,
    window_sec: float = 2.0,
    *,
    claim_kind: str = "auto",
    claim_text: str = "",
) -> dict[str, Any]:
    """20ms/100ms native-sample-rate mono PCM RMS probe separating physical audio state from claim truth.
    - Corrupt ffprobe JSON / I/O errors ALWAYS return `inconclusive`.
    - No-audio stream refutes sound/noise/transient/vocal claims (NEVER verifies them!).
    - Silence claims verify against the explicitly claimed time span (e.g. '前1秒静音' vs '前2秒静音'/'全程静音').
    - Transient 0-40ms checks peak effective energy across BOTH 0-20ms and 20-40ms bins.
    - Mandatory honesty boundary: when accompaniment is loud (`median_rms > 3000`),
      vocal-vs-instrumental claims MUST return `inconclusive`!
    """
    base: dict[str, Any] = {
        "probe": "audio_onset",
        "status": "inconclusive",
        "has_audio_stream": False,
        "audio_state": "unknown",
        "median_rms": 0.0,
        "max_rms": 0.0,
        "silent_lead_sec": 0.0,
        "first_active_s": None,
        "transient_0_40ms": False,
        "rms_0_20ms": 0.0,
        "rms_20_40ms": 0.0,
        "loud_accompaniment_masking": False,
        "vocal_vs_instrumental_status": "inconclusive",
        "claimed_silence_sec": None,
        "actual_duration_s": 0.0,
        "bins_100ms": [],
        "bins_20ms_0_200ms": [],
        "honesty_note": "",
        "error_category": "",
        "reason": "",
    }
    if media_path_or_bytes == NATIVE_AUDIO_PROBE_FAILED:
        base["status"] = "inconclusive"
        base["error_category"] = "native_audio_probe_unavailable"
        base["reason"] = "native_audio_probe_unavailable"
        return base
    ffmpeg = _find_bin("ffmpeg")
    ffprobe = _find_bin("ffprobe")
    if not ffmpeg or not ffprobe:
        base["reason"] = "ffmpeg_unavailable"
        base["error_category"] = "ffmpeg_unavailable"
        return base

    try:
        with _MediaContext(media_path_or_bytes) as ctx:
            if ctx.io_error_category:
                base["reason"] = ctx.io_error_category
                base["error_category"] = ctx.io_error_category
                return base
            if ctx.path is None or ctx.is_image_hint:
                base["reason"] = "media_missing_or_image_only"
                return base
            a_info, err_cat = _run_cmd_checked([
                ffprobe, "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=codec_name,sample_rate,channels,duration,duration_ts,time_base,nb_samples",
                "-of", "json", str(ctx.path),
            ])
            if not a_info:
                base["reason"] = "ffprobe_failed"
                base["error_category"] = err_cat or "ffprobe_failed"
                return base
            try:
                parsed = json.loads(a_info.decode("utf-8", errors="replace"))
            except (ValueError, TypeError):
                # Corrupt JSON MUST return inconclusive — NEVER treat as verified no-audio!
                base["reason"] = "ffprobe_json_corrupt"
                base["error_category"] = "ffprobe_json_corrupt"
                return base
            if not isinstance(parsed, dict) or not isinstance(parsed.get("streams"), list):
                base["reason"] = "ffprobe_schema_invalid"
                base["error_category"] = "ffprobe_schema_invalid"
                return base

            a_streams = parsed["streams"]
            if not a_streams:
                base["has_audio_stream"] = False
                base["audio_state"] = "no_audio_stream"
                base["vocal_vs_instrumental_status"] = "refuted"
                if claim_kind in ("transient", "audio_noise", "vocal_vs_instrumental"):
                    base["status"] = "refuted"
                    base["reason"] = "no_audio_stream_refutes_sound_claim"
                    return base
                media_dur_frac = _ffprobe_media_duration_frac(ctx.path)
                media_dur = float(media_dur_frac)
                base["actual_duration_s"] = round(media_dur, 6)
                if claim_kind == "silence_vs_sound":
                    claimed_frac, _ = _parse_claimed_silence_sec_frac(claim_text, window_sec)
                    if claimed_frac is None:
                        base["claimed_silence_sec"] = None
                        base["status"] = "inconclusive"
                        base["reason"] = (
                            "ordinal_non_prefix_interval"
                            if _ORDINAL_NON_FIRST_SEC_RE.search(str(claim_text or ""))
                            else "unparseable_silence_span"
                        )
                        return base
                    claimed_sec = float(claimed_frac)
                    base["claimed_silence_sec"] = claimed_sec
                    win_frac = _to_fraction(window_sec)
                    if claimed_frac > win_frac:
                        eff_dur = min(media_dur, float(win_frac)) if media_dur > 0 else float(win_frac)
                        base["actual_duration_s"] = round(eff_dur, 6)
                        base["audio_state"] = "claimed_span_exceeds_window"
                        base["status"] = "inconclusive"
                        base["reason"] = (
                            f"insufficient_media_coverage:claimed_span_exceeds_window"
                            f"(actual={eff_dur:.6f}s,claimed={claimed_sec:g}s,window={float(win_frac):g}s)"
                        )
                        return base
                    eff_media_dur_frac = min(media_dur_frac, win_frac) if media_dur_frac > 0 else media_dur_frac
                    # Exact rational v:0 stream coverage within [0, window_sec]: ZERO float epsilon forgiveness!
                    if eff_media_dur_frac <= 0 or eff_media_dur_frac < claimed_frac:
                        base["actual_duration_s"] = round(float(eff_media_dur_frac), 6) if eff_media_dur_frac > 0 else base["actual_duration_s"]
                        base["status"] = "inconclusive"
                        base["reason"] = f"insufficient_media_coverage(actual={float(eff_media_dur_frac):.6f}s,claimed={claimed_sec:g}s)"
                        return base
                base["status"] = "verified"
                base["reason"] = "no_audio_stream_true_silence"
                return base

            base["has_audio_stream"] = True
            native_audio_dur_frac: Fraction | None = None
            st0 = a_streams[0] if isinstance(a_streams[0], dict) else {}
            sr_frac = _parse_rate_frac(st0.get("sample_rate"))
            tb_frac = _parse_rate_frac(st0.get("time_base"))
            nb_samp_raw = st0.get("nb_samples")
            dur_ts_raw = st0.get("duration_ts")
            dur_raw = st0.get("duration")
            if nb_samp_raw is not None and sr_frac is not None:
                try:
                    vf = Fraction(int(nb_samp_raw), 1) / sr_frac
                    if vf > 0:
                        native_audio_dur_frac = vf
                except (ValueError, TypeError, ZeroDivisionError):
                    pass
            if native_audio_dur_frac is None and dur_ts_raw is not None and tb_frac is not None:
                try:
                    vf = Fraction(int(dur_ts_raw), 1) * tb_frac
                    if vf > 0:
                        native_audio_dur_frac = vf
                except (ValueError, TypeError):
                    pass
            if native_audio_dur_frac is None and dur_raw is not None:
                try:
                    vf = Fraction(str(dur_raw).strip())
                    if vf > 0:
                        native_audio_dur_frac = vf
                except (ValueError, TypeError):
                    pass
            # Decode at NATIVE stream sample rate (NO `-ar 16000` FIR resampling!) so out-of-window
            # samples NEVER pre-ring backward across exact silence boundaries (e.g. 48kHz @ 96024).
            native_sr = int(sr_frac) if (sr_frac is not None and sr_frac.denominator == 1 and int(sr_frac) >= 8000) else 16000
            decode_cmd = [
                ffmpeg, "-nostdin", "-v", "error", "-i", str(ctx.path), "-map", "0:a:0",
                "-vn", "-ac", "1",
            ]
            if sr_frac is None or sr_frac.denominator != 1 or int(sr_frac) < 8000:
                decode_cmd += ["-ar", str(native_sr)]
            decode_cmd += ["-t", f"{max(0.2, float(window_sec)):.6f}", "-f", "s16le", "pipe:1"]
            pcm, pcm_err = _run_cmd_checked(decode_cmd)
            min_pcm_bytes = max(640, (native_sr // 50) * 2)
            if not pcm or len(pcm) < min_pcm_bytes:
                base["reason"] = "pcm_decode_failed"
                base["error_category"] = pcm_err or "pcm_decode_failed"
                return base
            n_samples = len(pcm) // 2
            samples = array.array("h")
            samples.frombytes(pcm[:n_samples * 2])

            def _seg_rms(arr: array.array, start: int, end: int) -> float:
                seg = arr[start:end]
                if not seg:
                    return 0.0
                return math.sqrt(sum(x * x for x in seg) / len(seg))

            step_100ms = max(1, native_sr // 10)
            min_100ms = max(1, step_100ms // 4)
            step_20ms = max(1, native_sr // 50)
            min_20ms = max(1, step_20ms // 4)

            bins_100: list[dict[str, Any]] = []
            for idx in range(0, len(samples), step_100ms):
                end = min(len(samples), idx + step_100ms)
                if end - idx < min_100ms:
                    continue
                r = _seg_rms(samples, idx, end)
                bins_100.append({"t0_s": round(idx / float(native_sr), 2), "rms": round(r, 1)})

            bins_20: list[dict[str, Any]] = []
            for idx in range(0, min(len(samples), step_20ms * 10), step_20ms):
                end = min(len(samples), idx + step_20ms)
                if end - idx < min_20ms:
                    continue
                r = _seg_rms(samples, idx, end)
                pk = max(abs(x) for x in samples[idx:end])
                bins_20.append({"t0_ms": int(round(idx * 1000.0 / float(native_sr))), "rms": round(r, 1), "peak": int(pk)})

            if not bins_100:
                base["reason"] = "no_audio_bins"
                return base

            rms_vals = [b["rms"] for b in bins_100]
            med_rms = float(statistics.median(rms_vals))
            max_rms = max(rms_vals)
            silent_lead = 0
            for b in bins_100:
                if b["rms"] < 80.0:
                    silent_lead += 1
                else:
                    break
            first_active = next((b["t0_s"] for b in bins_100 if b["rms"] > 500.0), None)

            rms_0_20 = bins_20[0]["rms"] if len(bins_20) > 0 else 0.0
            rms_20_40 = bins_20[1]["rms"] if len(bins_20) > 1 else 0.0
            rms_40_80 = max((b["rms"] for b in bins_20[2:4]), default=0.0)
            rms_60_120 = max((b["rms"] for b in bins_20[3:6]), default=0.0)
            # Evaluate peak effective energy across BOTH 0-20ms and 20-40ms bins!
            rms_0_40_max = max(rms_0_20, rms_20_40)
            transient_0_40 = bool(
                rms_0_40_max >= 15.0
                and (
                    rms_0_40_max > 3.0 * max(rms_40_80, 1.0)
                    or (rms_0_40_max < 400.0 and rms_40_80 < 50.0)
                    or (rms_0_40_max > 3.0 * max(rms_60_120, 1.0) and rms_40_80 < 0.5 * rms_0_40_max)
                )
            )

            loud_masking = med_rms > 3000.0
            actual_duration_s = round(len(samples) / float(native_sr), 6)
            base["actual_duration_s"] = actual_duration_s
            base["median_rms"] = round(med_rms, 1)
            base["max_rms"] = round(max_rms, 1)
            base["silent_lead_sec"] = round(silent_lead * 0.1, 2)
            base["first_active_s"] = first_active
            base["transient_0_40ms"] = transient_0_40
            base["rms_0_20ms"] = rms_0_20
            base["rms_20_40ms"] = rms_20_40
            base["loud_accompaniment_masking"] = loud_masking
            base["bins_100ms"] = bins_100
            base["bins_20ms_0_200ms"] = bins_20

            # Claim-specific evaluation: EXACT native-sample-rate rational slicing (ZERO resampling bleed)!
            if claim_kind == "silence_vs_sound":
                claimed_frac, is_full_claim = _parse_claimed_silence_sec_frac(claim_text, window_sec)
                if claimed_frac is None:
                    base["claimed_silence_sec"] = None
                    base["audio_state"] = "unknown_silence_span"
                    base["status"] = "inconclusive"
                    base["reason"] = (
                        "ordinal_non_prefix_interval"
                        if _ORDINAL_NON_FIRST_SEC_RE.search(str(claim_text or ""))
                        else "unparseable_silence_span"
                    )
                    return base
                claimed_sec = float(claimed_frac)
                base["claimed_silence_sec"] = claimed_sec
                # P1-RC10-04: Enforce over-window silence contract BEFORE active-sound RMS refutation!
                win_frac = _to_fraction(window_sec)
                eff_native_dur_frac = min(native_audio_dur_frac, win_frac) if native_audio_dur_frac is not None else None
                if claimed_frac > win_frac:
                    eff_dur = min(actual_duration_s, float(eff_native_dur_frac)) if eff_native_dur_frac is not None else actual_duration_s
                    base["actual_duration_s"] = round(eff_dur, 6)
                    base["audio_state"] = "claimed_span_exceeds_window"
                    base["status"] = "inconclusive"
                    base["reason"] = (
                        f"insufficient_audio_coverage:claimed_span_exceeds_window"
                        f"(actual={eff_dur:.6f}s,claimed={claimed_sec:g}s,window={float(win_frac):g}s)"
                    )
                    return base
                # Exact integer ceiling of (claimed_frac * native_sr): ZERO resampling & ZERO float error!
                prod = claimed_frac * native_sr
                claimed_samples = (prod.numerator + prod.denominator - 1) // prod.denominator
                target_len = min(len(samples), claimed_samples)
                sub_bins: list[tuple[float, float]] = []
                for s_i in range(0, target_len, step_20ms):
                    s_end = min(target_len, s_i + step_20ms)
                    if s_end > s_i:
                        sub_bins.append((round(s_i / float(native_sr), 4), round(_seg_rms(samples, s_i, s_end), 1)))
                claimed_first_active = next((t0 for t0, r in sub_bins if r > 500.0), None)
                claimed_max_rms = max((r for _, r in sub_bins), default=0.0)
                if claimed_first_active is not None or claimed_max_rms > 500.0:
                    base["audio_state"] = "loud_accompaniment" if loud_masking else ("active_sound" if is_full_claim else "active_from_start")
                    base["status"] = "refuted"
                    base["reason"] = f"active_sound@{claimed_first_active}s_refutes_claimed_{claimed_sec:g}s_silence(max_rms={round(claimed_max_rms, 1)})"
                    return base
                # Exact rational coverage on BOTH decoded native PCM AND ffprobe native stream duration!
                native_short = eff_native_dur_frac is not None and eff_native_dur_frac < claimed_frac
                if len(samples) < claimed_samples or native_short:
                    eff_dur = min(actual_duration_s, float(eff_native_dur_frac)) if eff_native_dur_frac is not None else actual_duration_s
                    base["actual_duration_s"] = round(eff_dur, 6)
                    base["audio_state"] = "truncated_audio_stream"
                    base["status"] = "inconclusive"
                    base["reason"] = f"insufficient_audio_coverage(actual={eff_dur:.6f}s,claimed={claimed_sec:g}s)"
                    return base
                if claimed_max_rms < 80.0:
                    base["audio_state"] = "delayed_onset" if (first_active is not None and not is_full_claim) else "true_silence"
                    base["status"] = "verified"
                    base["reason"] = f"silent_interval_0_{claimed_sec:g}s_verified(max_rms={round(claimed_max_rms, 1)})"
                    return base
                base["audio_state"] = "low_or_mixed_energy"
                base["status"] = "inconclusive"
                base["reason"] = f"ambiguous_energy_in_0_{claimed_sec:g}s(max_rms={round(claimed_max_rms, 1)})"
                return base

            if claim_kind in ("transient", "audio_noise"):
                if max_rms < 80.0:
                    base["audio_state"] = "true_silence"
                    base["status"] = "refuted"
                    base["reason"] = f"true_silence_refutes_noise(max_rms={base['max_rms']})"
                elif transient_0_40:
                    base["audio_state"] = "onset_transient_0_40ms"
                    base["status"] = "verified"
                    base["reason"] = f"transient_0_40ms(rms_0_20={rms_0_20},rms_20_40={rms_20_40})"
                else:
                    base["audio_state"] = "no_isolated_0_40ms_transient"
                    base["status"] = "inconclusive"
                    base["reason"] = f"no_isolated_transient(rms_0_20={rms_0_20},rms_20_40={rms_20_40})"
                return base

            if loud_masking:
                base["audio_state"] = "loud_accompaniment"
                base["vocal_vs_instrumental_status"] = "inconclusive"
                base["honesty_note"] = (
                    f"背景伴奏能量高（median_rms={base['median_rms']} > 3000），"
                    "纯 RMS/能量探针无法分辨伴奏中是否混入微弱人声或哼唱，诚实返回 inconclusive。"
                )
                base["status"] = "inconclusive"
                base["reason"] = f"loud_accompaniment_masks_vocal_check(median_rms={base['median_rms']})"
                return base

            if max_rms < 80.0:
                base["audio_state"] = "true_silence"
                base["vocal_vs_instrumental_status"] = "refuted"
                base["status"] = "verified" if claim_kind == "auto" else "refuted"
                base["reason"] = f"true_silence(max_rms={base['max_rms']})"
            elif claim_kind == "vocal_vs_instrumental":
                base["audio_state"] = "active_sound_moderate"
                base["vocal_vs_instrumental_status"] = "inconclusive"
                base["status"] = "inconclusive"
                base["honesty_note"] = "纯 PCM 能量探针可测静音与起音时间，但无法在有声伴奏中语义区分人声与器乐，返回 inconclusive。"
                base["reason"] = f"moderate_audio_vocal_inconclusive(median_rms={base['median_rms']})"
            elif silent_lead >= 5 and max_rms > 500.0:
                base["audio_state"] = "delayed_onset"
                base["status"] = "verified"
                base["reason"] = f"silent_lead_{base['silent_lead_sec']}s_then_active@{first_active}s"
            elif first_active is not None and first_active <= 0.1 and med_rms > 500.0:
                base["audio_state"] = "active_from_start"
                base["status"] = "verified"
                base["reason"] = f"active_sound_from_0s(median_rms={base['median_rms']})"
            else:
                base["audio_state"] = "low_or_mixed_energy"
                base["status"] = "inconclusive"
                base["reason"] = f"ambiguous_energy(median_rms={base['median_rms']},max_rms={base['max_rms']})"
            return base
    except OSError:
        base["status"] = "inconclusive"
        base["error_category"] = "local_probe_io_error"
        base["reason"] = "local_probe_io_error"
        return base


# ---------------------------------------------------------------------------
# Subject-Scoped Text Attribution, Polarity Conflicts & Clause-Scoped Tips
# ---------------------------------------------------------------------------

_CLAUSE_SPLIT_RE = re.compile(r"[，,。；;！？!\n]+")
_ACTION_VERB_LA = r"(?=删|去|砍|改|修|补|提|保|放|拉|推|切|留|换|减|加|避|别|核|调|压|降|增|弱|强|缩|扩|清|除)"
_TIP_CLAUSE_SPLIT_RE = re.compile(
    rf"[，,。；;！？!\n、]+|(?:并且|而且|同时|以及|另外|然后|接着|顺便|外加|并(?!未|没|不|非|无|且)|且|再{_ACTION_VERB_LA}|和{_ACTION_VERB_LA}|后{_ACTION_VERB_LA})"
)
# Single shared contrast-marker grammar (multi-char FIRST; prevents splitting inside 反而/然而/从而/进而/而且)
_SHARED_CONTRAST_HEAD_RE_SRC = (
    r"(?:相比之下|但是|不过|然而|反观|反而|而是|反之|但|(?<![反然从进])而(?!且)|却)"
)
_CONTRAST_SPLIT_RE = re.compile(
    r"(?<=.)[\s\u3000]*(?="
    r"(?<!不)(?:相比之下|但是|不过|然而|反观|反而|而是|反之|但|(?<![反然从进])而(?!且))"
    r"|却(?=[\s\u3000]*(?:另一|对方|对手|候选|开头|片段|视频|作品|版本|方案|第一|第二|第\s*[12]|[AB](?![A-Za-z0-9])))"
    r")"
)
_SWITCH_HEAD_ONLY_RE = re.compile(rf"^{_SHARED_CONTRAST_HEAD_RE_SRC}[\s\u3000]*$")
_MID_SWITCH_SPLIT_RE = re.compile(r"(?<=.)[\s\u3000]*(?=(?:另一(?:条|侧|个|版|段|边)|对方|对手))")
_SHARED_CONCESSION_RE = re.compile(
    r"^(?:虽然|不过|但是|但)?(?:"
    r"(?:两条|两片|两者|两个|双方|两版|均)(?:均|都|同样|同为|各有)"
    r"|(?:(?:开头|候选|片段|视频|作品|版本|方案)?\s*[AB1]\s*(?:片)?\s*(?:和|与|跟|及|、)\s*(?:开头|候选|片段|视频|作品|版本|方案)?\s*[AB2]\s*(?:片)?)(?:均|都|同样|同为|各有)"
    r"|(?:(?:第一|第\s*1)\s*(?:条|个|版|片)\s*(?:和|与|跟|及|、)\s*(?:第二|第\s*2)\s*(?:条|个|版|片))(?:均|都|同样|同为|各有)"
    r")"
)
_OTHER_SUBJECT_SWITCH_RE = re.compile(r"(?:另一条|另一侧|另一个|另一版|另一段|另一边|对方|对手|反观|相比之下)")

# Unified negation-scope parser (shared across ALL defect extraction, diff_reason adjudication & Condition 3)
_NEG_SCOPE_STOP_RE = re.compile(r"(?:但是|但|却|然而|不过|反而|而是|(?<![反然从进])而(?!且))")
_NEG_TRIGGER_RE = re.compile(
    r"(?:未见|未发现|没发现|没见到|看不到|没看到|看不出|没看出|并不|不存在|不见|不含|不带|不会|不再|不算|不像|并非|不是|"
    r"没有丝毫|丝毫没(?:有)?|并无|绝非|没有|没|无|未|不|非|零|告别|少了|毫无|已消除|消除了|清除了|已去掉|已去除)"
)
_HEDGE_NEG_TRIGGER_RE = re.compile(
    r"(?:未见|未发现|没发现|没见到|看不到|没看到|看不出|没看出|并不算|并不|不存在|不见得|不见|不含|不带|不会|不再|不算|不像|并非|不是|"
    r"谈不上|算不上|算不得|称不上|说不上|未必|不一定|难言|难称|不足以|不够|欠缺|缺乏|远不如|远远不如|很难说|"
    r"没有丝毫|丝毫没(?:有)?|并无|绝非|没有|没|无|未|不|非|零|告别|少了|毫无|已消除|消除了|清除了|已去掉|已去除)"
)
_NEG_INTERVENING_RE = re.compile(
    r"^(?:[\s\u3000,，、]*(?:明显|显著|可见|任何|什么|多少|多余|突然|突兀|额外|出现|发生|存在|看到|看见|听到|听见|"
    r"发现|见到|感到|觉得|产生|残留|留下|留有|留|带有|夹杂|混入|上下|左右|大面积|大片|轻微|严重|短暂|瞬间|"
    r"丝毫|一丝|一点|半点|半字|过|到|太|很|更|特别|完全|真正|实质|纯|的|地|着|了|有|是|也|都|口播|画面|音频|背景))*[\s\u3000,，、]*$"
)
_POST_DEFECT_NEG_RE = re.compile(
    r"^[\s\u3000]*(?:也|都|并|仍|一直|全程|完全|彻底)?(?:未出现|没出现|没有出现|未发生|没发生|没有发生|不存在|已消除|已去除|已去掉|消失了|不见了)"
)


def _split_mid_contrast_clauses(text: str) -> list[str]:
    """Split a clause on mid-sentence contrast markers and subject-switch phrases,
    tolerating arbitrary spaces, full-width spaces, and newlines around connectors.
    """
    out: list[str] = []
    for ch in _CONTRAST_SPLIT_RE.split(text or ""):
        ch_s = ch.strip()
        if not ch_s:
            continue
        # Only split before mid-chunk `另一条`/`对方` when NOT preceded solely by a contrast word ("但 另一条...")
        sub_parts: list[str] = []
        last = 0
        for m in _MID_SWITCH_SPLIT_RE.finditer(ch_s):
            prefix = ch_s[last:m.start()]
            if prefix.strip() and not _SWITCH_HEAD_ONLY_RE.fullmatch(prefix.strip()):
                sub_parts.append(prefix.strip())
                last = m.end()
        tail = ch_s[last:].strip()
        if tail:
            sub_parts.append(tail)
        out.extend(sub_parts)
    return out


def _is_negated_at(
    clause: str,
    match_start: int,
    *,
    match_end: int | None = None,
    include_hedges: bool = False,
) -> bool:
    """Return True if a defect/claim token at `[match_start, match_end)` lies inside a pre- or
    post-negation scope within the current clause (stopping at contrast markers like '但'/'却'/'然而'/'不过').
    """
    if match_end is not None and _POST_DEFECT_NEG_RE.match(clause[match_end:]):
        return True
    prefix = clause[:match_start]
    stops = list(_NEG_SCOPE_STOP_RE.finditer(prefix))
    if stops:
        prefix = prefix[stops[-1].end():]
    if not prefix:
        return False
    window = prefix[-28:]
    trig_re = _HEDGE_NEG_TRIGGER_RE if include_hedges else _NEG_TRIGGER_RE
    for m in trig_re.finditer(window):
        between = window[m.end():]
        if len(between) <= 18 and _NEG_INTERVENING_RE.fullmatch(between):
            pre_tok = window[:m.start()]
            if m.group(0) in ("不", "不是") and re.match(r"^[\s\u3000]*(?:仅|只|光|单)", between):
                continue
            if re.search(r"无(?:法|论)$", pre_tok + m.group(0)):
                continue
            return True
    return False


_NEG_BLACK_RE = re.compile(r"(?:无|没有|没|不|非|告别|零|少了|减少|避免|毫无|已消除|消除了|清除了)\s*(?:任何|明显|出现)?(?:黑屏停顿|黑屏空拍|黑屏断档|黑屏过渡|黑屏|闪黑|黑帧|全黑)")
_POS_BLACK_RE = re.compile(r"(?:黑屏断档|黑屏空拍|黑屏过渡|黑屏停顿|样例窗黑屏|原片窗黑屏|小窗黑屏|黑屏|闪黑|黑帧|全黑屏)")

_NEG_LETTERBOX_RE = re.compile(r"(?:无|没有|没|零|不留|非|少了|避免|毫无|已消除|消除了)\s*(?:任何|明显|上下|左右)?(?:黑边|留边)")
_POS_LETTERBOX_RE = re.compile(r"(?:黑边|留边)")
_FULLSCREEN_NO_LB_RE = re.compile(
    r"(?:零黑边|无黑边|没有黑边|没黑边|无上下黑边|不留黑边|全屏\s*9[:：]16|9[:：]16\s*满画幅|满屏铺满|全屏铺满|全程满屏|全程全屏)"
)

_NEG_NOISE_RE = re.compile(r"(?:无|没有|没|零|少了|避免|毫无|已消除|消除了|清除了)\s*(?:任何|明显)?(?:杂音|破音|爆音|卡音|底噪|电流声)")
_POS_NOISE_RE = re.compile(r"(?:半字杂音|口播杂音|杂音|破音|爆音|卡音|起音残留|电流声)")

_VIEWER_MUTE_RE = re.compile(r"静音(?:通勤|刷屏|状态|下|用户|观众|也能|可读|看|模式|环境|党|者)")
_NEG_SILENCE_RE = re.compile(r"(?:非|不是|并非|不|无|没有)\s*(?:完全|真正)?(?:静音|无声)")
_POS_SILENCE_RE = re.compile(
    rf"(?:(?:{_SPAN_LEAD_PREFIX}|(?:全程|全片))\s*{_NUM_SEC_TOK}\s*秒(?:钟)?(半)?{_SPAN_BRIDGE}{_SILENCE_TERM}|静(?:音)?\s*{_NUM_SEC_TOK}\s*秒(?:钟)?(半)?后?|"
    rf"(?:全程|全片)\s*{_SPAN_BRIDGE}{_SILENCE_TERM}|完全\s*(?:静音|无声)|无声画面)"
)
_POS_SILENCE_BROAD_RE = re.compile(
    rf"(?:(?:{_SPAN_LEAD_PREFIX}|(?:全程|全片))\s*{_NUM_SEC_TOK}\s*秒(?:钟)?(半)?{_SPAN_BRIDGE}{_SILENCE_TERM}|静(?:音)?\s*{_NUM_SEC_TOK}\s*秒(?:钟)?(半)?|"
    rf"(?:全程|全片)\s*{_SPAN_BRIDGE}{_SILENCE_TERM}|完全\s*(?:静音|无声)|无声画面|静音|无声|没声音|没有声音)"
)

_NEG_GLITCH_RE = re.compile(r"(?:无|没有|没|不|少了)\s*(?:任何|明显)?(?:卡顿|花屏|绿屏|穿模|闪烁)")
_POS_GLITCH_RE = re.compile(r"(?:卡顿|花屏|绿屏|穿模|画面闪烁)")

_NO_VOCAL_RE = re.compile(
    rf"(?:纯器乐|纯伴奏|纯音乐(?:前奏)?|未开唱|尚未开口|人声尚未|无人声|无口播|无旁白|无人说话|没有说话|"
    rf"{_SPAN_LEAD_PREFIX}\s*{_NUM_SEC_TOK}\s*秒(?:钟)?(半)?{_SPAN_BRIDGE}{_SILENCE_TERM}|(?:全程|全片)\s*{_SPAN_BRIDGE}{_SILENCE_TERM})"
)
_STRIP_NEG_VOCAL_RE = re.compile(
    r"(?:均)?(?:无|没有|未|不|非)(?:任何)?(?:旁白|口播|对白|人声|说话|开唱|唱词|哼唱){1,3}(?:入戏)?|人声\s*BGM"
)
_HAS_VOCAL_RE = re.compile(
    r"(?:直接开唱|亮嗓开唱|立即开唱|马上开唱|开口唱|入词|出短促.{0,4}声|短促.{0,4}嗯|伴随哼唱|人声哼唱|前奏哼唱|有哼唱|轻唱|独唱|"
    r"人声口播|清晰.{0,4}口播|清晰.{0,4}女声|清晰.{0,4}男声|有口播|有旁白|有人声|旁白解说|说话声|有人说话|开口说话|开口就问|原声吐槽|原声说|慢节奏哼唱|轻哼)"
)

# Single shared auditory-claim detector (sole source of truth for BOTH pk_fact_verify AND mm_engine!)
_VISUAL_SUBTITLE_QUOTE_RE = re.compile(
    r"(?:(?:字幕|屏显|屏幕文字|画面文字|花字|文案|标题栏?|弹窗文字|弹幕|招牌上?)(?:上|里|中)?"
    r"(?:(?:写着|写有|写|显示|打出|弹出|内容|文字|标注|标着|打着)\s*[：:]?\s*|[：:]\s*|(?=[“‘\"'「『《]))"
    r"|\b(?:caption|subtitle|on-screen text)\s+(?:reads|says|shows)\s*[:：]?\s*(?=[“‘\"']))"
    r"(?:"
    r"“[^”]{1,12}”"
    r"|‘[^’]{1,12}’"
    r"|\"[^\"]{1,12}\""
    r"|'[^']{1,12}'"
    r"|「[^」]{1,12}」"
    r"|『[^』]{1,12}』"
    r"|《[^》]{1,12}》"
    r"|(?:原声大碟|原声带|音乐节(?:门票|海报|现场)?)(?=$|[\s，。！？；：,.;!?])"
    r")",
    re.IGNORECASE,
)
_ZH_SOUND_SUFFIX_RE = re.compile(r"[\u4e00-\u9fff]{1,3}声(?![明誉称势望援波])")
_SHARED_AUDITORY_CLAIM_RE = re.compile(
    r"(?:短促.{0,4}(?:嗯|呃|啊|哦|唉)|[“‘\"'「『](?:嗯|呃|啊|哦)[”’\"'」』]|(?:开头|首秒|前\s*\d|一声|一个|出的|带的|的)\s*(?:嗯|呃)(?=$|[\s，,。；;！？!])|"
    r"嗯哼|(?:嗯|呃)声|咳(?:嗽)?|清嗓|喘气|气口|换气|齿音|叹气|打嗝|咂嘴|尖叫|喊叫|嘶吼|呐喊|鼓掌|拍手|"
    r"有人在唱|在唱|唱歌|开唱|开口唱|唱词|唱腔|演唱|哼唱|唱得|轻唱|独唱|清唱|合唱|伴唱|主唱|轻哼|亮嗓|入词|"
    r"有人在交谈|交谈|对话|独白|谈话|发言|解说|讲解|朗读|诵读|对白|台词|旁白|配音|口播|念白|画外音|人声|说话|讲话|语音|念得|读得|背稿|念稿|嘴瓢|结巴|洗脑|唠叨|"
    r"语气|语速|语调|腔调|口音|方言|普通话|口吻|声线|起音|咬字|吐字|叫卖|吆喝|嗓子|嗓门|嗓音|夹子音|播音腔|播报腔|广告腔|配音腔|"
    r"喊话|呼喊|喧哗|吵闹|太吵|刺耳|嘶哑|沙哑|清脆|洪亮|低沉|响亮|颤音|喊半价|喊着|讲到|说得太[快慢急]|讲得太[快慢急]|"
    r"杂音|噪音|噪声|爆音|破音|卡音|炸麦|喷麦|电流|滋滋|嗡嗡|吱吱|咔嚓|轰隆|叮咚|底噪|环境音|白噪音|收音|麦克风|降噪|消音|"
    r"音乐|配乐|背景音乐|背景音|伴奏|前奏|间奏|尾奏|副歌|和弦|旋律|曲子|乐曲|乐器|纯器乐|bgm|音效|声效|音律|尾音|鼓点|节拍|节奏感|卡点|"
    r"钢琴|吉他|贝斯|提琴|萨克斯|笛子|长笛|唢呐|二胡|古筝|琵琶|架子鼓|军鼓|管弦|交响|电音|说唱|"
    r"犬吠|犬叫|狗叫|猫叫|鸟叫|汽笛|警笛|哨子|一响|响起|响了|"
    r"静音|无声|没声音|没有声音|音量|分贝|音质|音色|音轨|声轨|音频|声响|声浪|声场|混音|低音炮|低频|中频|高频|重低音|低音|高音|轰鸣|震耳|欲聋|"
    r"调[小大低高].{0,6}(?:声|音|话|白|唱|乐)|"
    r"原声|声音|听见|听到|听出|听得[出清到见]|听感|听着|听起来|听不出|听不清|听不下|传来|耳[朵边膜]|回音|回响|混响|啸叫)"
    r"|\b(?:hear|heard|hearing|sound|sounds|sounding|audio|voice|voiceover|narrator|narration|music|musical|song|songs|tune|tunes|"
    r"backing\s+track|soundtrack|piano|guitar|violin|cello|sax|saxophone|flute|drum|drums|bass|treble|low[- ]?freq(?:uency)?|high[- ]?freq(?:uency)?|"
    r"intro|chord|melody|rhythm|beat|beats|bgm|reverb|echo|roar|roaring|deafening|loud|loudness|noise|noisy|acoustic|mix|mixing|"
    r"singing|spoken|speech|chatter|tone|accent|dialect|muted?|siren|blares?|buzz(?:ing)?|hiss(?:ing)?|static|chime|whistle|bark(?:ing)?|"
    r"(?:whisper|shout|yell|laugh|scream|sigh|giggl)(?:s|ed|ing|e)?|applause|laughter)\b",
    re.IGNORECASE,
)


def stash_visual_subtitle_quotes(text: str) -> tuple[str, list[str]]:
    """Mask literal quoted on-screen subtitle spans with Private-Use-Area sentinels so
    clause splitting, label normalization, and cache swaps NEVER mutate literal on-screen text.
    """
    s = str(text or "")
    if not s:
        return "", []
    stash: list[str] = []

    def _rep(m: re.Match[str]) -> str:
        tok = f"\uE000{chr(0xE010 + len(stash))}\uE001"
        stash.append(m.group(0))
        return tok

    return _VISUAL_SUBTITLE_QUOTE_RE.sub(_rep, s), stash


def restore_visual_subtitle_quotes(text: str, stash: list[str]) -> str:
    """Restore literal quoted on-screen subtitle spans previously masked by `stash_visual_subtitle_quotes`."""
    out = str(text or "")
    for idx, val in enumerate(stash):
        out = out.replace(f"\uE000{chr(0xE010 + idx)}\uE001", val)
    return out


def strip_visual_subtitle_quotes(text: str) -> str:
    """Remove short literal quoted on-screen subtitle text (all Chinese & ASCII quote pairs, <=12 chars)."""
    return _VISUAL_SUBTITLE_QUOTE_RE.sub("", str(text or ""))


def has_auditory_claim(text: str) -> bool:
    """Single shared auditory-claim detector (sole source of truth for BOTH `pk_fact_verify` & `mm_engine`)."""
    s = str(text or "").strip()
    if not s:
        return False
    masked = strip_visual_subtitle_quotes(s)
    if not masked.strip():
        return False
    return bool(
        _SHARED_AUDITORY_CLAIM_RE.search(masked)
        or _ZH_SOUND_SUFFIX_RE.search(masked)
        or _HAS_VOCAL_RE.search(masked)
        or _POS_NOISE_RE.search(masked)
        or _NO_VOCAL_RE.search(masked)
    )

_STATIC_RE = re.compile(r"(?:全程静止|全程静态|一动不动|无切镜|没有切镜|一镜到底|单一连续镜头|未切镜)")
_NEG_STATIC_RE = re.compile(r"(?:并非|不是|非)\s*(?:静止|静态)")
_DYNAMIC_CUT_RE = re.compile(
    r"(?:果断切镜|干脆切镜|多次切镜|频繁切镜|三连快切|快切|连续切镜|多镜头切换|双镜头推进|切镜转场)"
)

_SHOT_TRANSITION_RE = re.compile(
    r"([^，,。；;！？!/\n]{2,18}?)\s*(?:切到?|切换(?:为|至|到)?|转场(?:至|到)?|转(?:为|至)|→|->)\s*([^，,。；;！？!/\n]{2,18})"
)
_SHOT_INDOOR_PERSON_RE = re.compile(
    r"(?:大堂|室内|走廊|房间|女子|美女|人物|走过|走动|人像|正脸|自拍|试衣间|床边|主播|女生|男生|笑脸)"
)
_SHOT_OUTDOOR_WIDE_RE = re.compile(
    r"(?:外景|远景|空镜|建筑|外观|全景|大楼|雪道|街景|海景|草坪|酒店远景|高空)"
)
_SHOT_CLOSEUP_OBJ_RE = re.compile(
    r"(?:特写|产品|道具|梳子|雪镜|手机|卡片|屏幕|文字|膏体|碗)"
)

_COMPARE_BI_RE = re.compile(r"^(?P<lhs>.+?)\s*比\s*(?P<rhs>.+)$")
_COMPARATIVE_LESS_RE = re.compile(r"(?:少了|少于|没有|弱于|低于|优于)")


def _strip_matches(text: str, pat: re.Pattern[str]) -> str:
    return pat.sub(" ", text or "")


def _has_unnegated_match(
    clause: str,
    pat: re.Pattern[str],
    neg_pat: re.Pattern[str] | None = None,
    *,
    use_neg_scope: bool = True,
    include_hedges: bool = False,
) -> bool:
    for m in pat.finditer(clause or ""):
        if use_neg_scope and _is_negated_at(clause, m.start(), match_end=m.end(), include_hedges=include_hedges):
            continue
        if neg_pat is not None and any(nm.start() <= m.start() < nm.end() for nm in neg_pat.finditer(clause)):
            continue
        return True
    return False


def _find_negated_mention(text: str, pat: re.Pattern[str], *, include_hedges: bool = False) -> str:
    masked = strip_visual_subtitle_quotes(text)
    for raw_clause in _CLAUSE_SPLIT_RE.split(masked):
        for sub in _split_mid_contrast_clauses(raw_clause):
            for m in pat.finditer(sub):
                if _is_negated_at(sub, m.start(), match_end=m.end(), include_hedges=include_hedges):
                    return sub
    return ""


def _find_positive_clause(
    text: str,
    pos_pat: re.Pattern[str],
    neg_pat: re.Pattern[str] | None = None,
    *,
    use_neg_scope: bool = True,
) -> str:
    masked = strip_visual_subtitle_quotes(text)
    for raw_clause in _CLAUSE_SPLIT_RE.split(masked):
        c = raw_clause.strip()
        if not c:
            continue
        for sub in _split_mid_contrast_clauses(c):
            if _has_unnegated_match(sub, pos_pat, neg_pat, use_neg_scope=use_neg_scope):
                return sub
    return ""


# Unified single-source-of-truth candidate label grammar (shared with loop_memory._swap_pk_payload!)
_FIRST_POS_RE = r"(?:(?:第一|第\s*1|首)\s*(?:条|个|版|片|段)|(?:候选|开头|片段|视频|作品|版本|方案)\s*1)"
_SECOND_POS_RE = r"(?:(?:第二|第\s*2|次)\s*(?:条|个|版|片|段)|(?:候选|开头|片段|视频|作品|版本|方案)\s*2)"
_CAND_PREFIX_RE = r"(?:候选|片段|开头|视频|作品|版本|方案|偏选|推荐)"
_LABEL_NO_TECH_SUFFIX = r"(?![A-Za-z0-9/→_站级类档款型区套面端]|[-—–][A-Za-z0-9])"
_LABEL_A_RE = (
    rf"(?:{_CAND_PREFIX_RE}\s*A{_LABEL_NO_TECH_SUFFIX}"
    rf"|(?<![A-Za-z0-9/→_—–-])A(?![A-Za-z0-9/→_站级类档款型区套面端]|\s+[a-z]|[-—–][A-Za-z0-9]))"
)
_LABEL_B_RE = (
    rf"(?:{_CAND_PREFIX_RE}\s*B{_LABEL_NO_TECH_SUFFIX}"
    rf"|(?<![A-Za-z0-9/→_—–-])B(?![A-Za-z0-9/→_站级类档款型区套面端]|\s+[a-z]|[-—–][A-Za-z0-9]))"
)
_FLIP_AB_LABEL_RE = re.compile(
    rf"({_CAND_PREFIX_RE}\s*)([AB]){_LABEL_NO_TECH_SUFFIX}"
    rf"|(?<![A-Za-z0-9/→_—–-])([AB])(?![A-Za-z0-9/→_站级类档款型区套面端]|\s+[a-z]|[-—–][A-Za-z0-9])"
)


def flip_ab_candidate_labels(text: str) -> str:
    """Single-pass involutive A<->B label flipper sharing the exact candidate-label grammar
    as `_side_token_patterns`, while keeping literal quoted visual subtitle text immutable.
    Flips `'候选B-无产品露出'`, `'候选 B-无产品露出'`, `'B-无产品露出'`,
    `'A:有黑边'`, `'候选A—有黑边'`, `'开头A片'`, `'B无产品露出'` cleanly while preserving
    `AI`, `API`, `AB`, `A/B`, `A-B`, `B-A`, `A-roll`, `B-roll`, `AAC`, `MP4`, `B站`, `A级`, `'A good...'`
    and literal subtitle quotes such as `'字幕写着“选A送B”'`.
    """
    s = str(text or "")
    if not s:
        return ""
    masked, stash = stash_visual_subtitle_quotes(s)
    flipped = _FLIP_AB_LABEL_RE.sub(
        lambda m: (
            (m.group(1) or "") + ("B" if m.group(2) == "A" else "A")
            if m.group(2) is not None
            else ("B" if m.group(3) == "A" else "A")
        ),
        masked,
    )
    return restore_visual_subtitle_quotes(flipped, stash)


def _side_token_patterns(
    side: str, id_a: str, id_b: str, *, pass_order: str | None
) -> tuple[re.Pattern[str], re.Pattern[str], str, str]:
    a_parts = [_LABEL_A_RE]
    b_parts = [_LABEL_B_RE]
    if id_a and id_a not in ("A", "B"):
        a_parts.append(re.escape(id_a))
    if id_b and id_b not in ("A", "B"):
        b_parts.append(re.escape(id_b))
    if pass_order == "ab":
        a_parts.append(_FIRST_POS_RE)
        b_parts.append(_SECOND_POS_RE)
    elif pass_order == "ba":
        a_parts.append(_SECOND_POS_RE)
        b_parts.append(_FIRST_POS_RE)
    pat_a = re.compile("|".join(a_parts))
    pat_b = re.compile("|".join(b_parts))
    other_side = "B" if side == "A" else "A"
    return (pat_a, pat_b, side, other_side) if side == "A" else (pat_b, pat_a, side, other_side)


_LINE_CONTINUATION_RE = re.compile(
    r"^(?:但是|但|然而|反观|不过|反之|相比之下|反而|而是|却|另一(?:条|侧|个|版|段|边)|对方|对手)"
)
_DANGLING_CONTRAST_NL_RE = re.compile(
    r"[\s\u3000]*(但是|但|然而|不过|反之|反观|相比之下|反而|而是|却)[\s\u3000]*\n+[\s\u3000]*"
)


def _segment_attributed_clauses(
    text: str,
    id_a: str,
    id_b: str,
    *,
    pass_order: str | None,
    default_side: str | None = None,
) -> list[tuple[str, str | None]]:
    """Unified anchor-aware clause splitter & side attributor shared by BOTH extraction and Condition 3.

    Returns list of `(clause_text, owner)` where `owner` is `'A'`, `'B'`, `'BOTH'`, or `None`.
    - Splits on punctuation AND mid-clause contrast/subject-switch markers (`但`, `然而`, `反观`, `另一条`, `对方`).
    - Preserves `anchor_side` across line breaks (`\\n`) when the next line continues with a contrast
      marker or anaphora (`但另一条...`, `另一条...`, `反观...`) or the previous line ended with a
      dangling contrast conjunction (`A无黑边 但\\n另一条有黑边`).
    - Maintains `anchor_side` (updated ONLY on explicit side mentions) separately from `active_side`,
      so repeated anaphora (`A无黑边，另一条有黑边，另一条还闪黑`) ALWAYS binds to `opposite(anchor_side)`
      and NEVER oscillates `A -> B -> A`.
    """
    if not text:
        return []
    # Mask visual subtitle quotes BEFORE sentence/clause splitting so internal punctuation
    # inside quoted on-screen text (e.g. 'B字幕写着“全程静音！”', 'B字幕写着“前1秒完全无声。”')
    # NEVER splits the quote open or leaks into acoustic/physical claim probes!
    text = strip_visual_subtitle_quotes(text)
    if not text.strip():
        return []
    pat_a, pat_b, _, _ = _side_token_patterns("A", id_a, id_b, pass_order=pass_order)
    out: list[tuple[str, str | None]] = []

    for sent in re.split(r"[。；;！？!]+", text):
        if not sent or not sent.strip():
            continue
        sent_norm = _DANGLING_CONTRAST_NL_RE.sub(r"\n\1", sent)
        lines = [ln.strip() for ln in re.split(r"\n+", sent_norm) if ln.strip()]
        anchor_side: str | None = default_side
        active_side: str | None = default_side
        for ln_idx, seg in enumerate(lines):
            if ln_idx > 0 and not _LINE_CONTINUATION_RE.match(seg):
                anchor_side = default_side
                active_side = default_side
            for raw_comma in re.split(r"[，,]+", seg):
                comma_s = raw_comma.strip()
                if not comma_s:
                    continue
                if _SHARED_CONCESSION_RE.search(comma_s):
                    active_side = None
                    out.append((comma_s, "BOTH"))
                    continue
                for s in _split_mid_contrast_clauses(comma_s):
                    if _SHARED_CONCESSION_RE.search(s):
                        active_side = None
                        out.append((s, "BOTH"))
                        continue
                    m_bi = _COMPARE_BI_RE.match(s)
                    if m_bi:
                        lhs, rhs = m_bi.group("lhs").strip(), m_bi.group("rhs").strip()
                        lhs_a, lhs_b = bool(pat_a.search(lhs)), bool(pat_b.search(lhs))
                        rhs_a, rhs_b = bool(pat_a.search(rhs)), bool(pat_b.search(rhs))
                        bare_lhs = bool(pat_a.fullmatch(lhs) or pat_b.fullmatch(lhs))
                        if bare_lhs and _COMPARATIVE_LESS_RE.search(rhs):
                            active_side = None
                            out.append((s, None))
                            continue
                        if lhs_a and not lhs_b and not bare_lhs:
                            anchor_side = "A"
                            active_side = "A"
                            out.append((lhs, "A"))
                        elif lhs_b and not lhs_a and not bare_lhs:
                            anchor_side = "B"
                            active_side = "B"
                            out.append((lhs, "B"))
                        elif lhs_a and not lhs_b:
                            anchor_side = "A"
                            active_side = "A"
                        elif lhs_b and not lhs_a:
                            anchor_side = "B"
                            active_side = "B"
                        if not bare_lhs:
                            if rhs_a and not rhs_b:
                                anchor_side = "A"
                                active_side = "A"
                                out.append((rhs, "A"))
                            elif rhs_b and not rhs_a:
                                anchor_side = "B"
                                active_side = "B"
                                out.append((rhs, "B"))
                        continue

                    has_a = bool(pat_a.search(s))
                    has_b = bool(pat_b.search(s))
                    has_switch = bool(_OTHER_SUBJECT_SWITCH_RE.search(s))
                    if has_a and not has_b:
                        anchor_side = "A"
                        active_side = "A"
                        out.append((s, "A"))
                    elif has_b and not has_a:
                        anchor_side = "B"
                        active_side = "B"
                        out.append((s, "B"))
                    elif has_a and has_b:
                        active_side = None
                        out.append((s, None))
                    elif has_switch:
                        # Non-oscillating anaphora: ALWAYS resolve to opposite(anchor_side), never flip anchor!
                        if anchor_side == "A":
                            active_side = "B"
                            out.append((s, "B"))
                        elif anchor_side == "B":
                            active_side = "A"
                            out.append((s, "A"))
                        else:
                            active_side = None
                            out.append((s, None))
                    elif s.startswith("比"):
                        # Leading comparative continuation ("比候选2纯宣传片报价略留人") without explicit lhs
                        out.append((s, active_side))
                    else:
                        out.append((s, active_side))
    return out


def _extract_side_attributed_clauses(
    text: str,
    side: str,
    id_a: str,
    id_b: str,
    *,
    pass_order: str | None,
    default_to_self: bool = False,
) -> str:
    """Strictly extract ONLY clauses attributed to `side` ('A' or 'B') using `_segment_attributed_clauses`."""
    if not text:
        return ""
    default_side = side if default_to_self else None
    segs = _segment_attributed_clauses(text, id_a, id_b, pass_order=pass_order, default_side=default_side)
    return "，".join(cl for cl, owner in segs if owner == side)


def _card_all_text(
    card: dict[str, Any],
    *,
    side: str | None = None,
    id_a: str = "A",
    id_b: str = "B",
    pass_order: str | None = None,
) -> str:
    parts: list[str] = []
    for k in (
        "summary", "seen_0_2s", "seen_0_1s", "seen_1_2s", "heard_0_2s",
        "felt_first_reaction", "waiting_for", "behavior_who_stays",
        "behavior_who_leaves", "leave_trigger", "one_line_edit_tip",
    ):
        v = str((card or {}).get(k) or "").strip()
        if not v:
            continue
        if side in ("A", "B"):
            scoped = _extract_side_attributed_clauses(
                v, side, id_a, id_b, pass_order=pass_order, default_to_self=True
            )
            if scoped:
                parts.append(scoped)
        else:
            parts.append(v)
    return "；".join(parts)


def _letterbox_polarity(text: str) -> str | None:
    if _find_positive_clause(text, _POS_LETTERBOX_RE, _NEG_LETTERBOX_RE):
        return "has_letterbox"
    if _FULLSCREEN_NO_LB_RE.search(text or "") or _find_negated_mention(text, _POS_LETTERBOX_RE):
        return "no_letterbox"
    return None


def _black_flash_polarity(text: str) -> str | None:
    if _find_positive_clause(text, _POS_BLACK_RE, _NEG_BLACK_RE):
        return "has_black_flash"
    if re.search(r"(?:画面连贯无黑|全程明亮)", text or "") or _find_negated_mention(text, _POS_BLACK_RE):
        return "no_black_flash"
    return None


def _audio_vocal_polarity(text: str) -> str | None:
    t = _strip_matches(text or "", _VIEWER_MUTE_RE)
    t_for_has = _strip_matches(t, _STRIP_NEG_VOCAL_RE)
    has_v = bool(_HAS_VOCAL_RE.search(t_for_has))
    no_v = bool(_NO_VOCAL_RE.search(t))
    if has_v:
        return "has_vocal"
    if no_v:
        return "no_vocal"
    return None


def _static_cut_polarity(text: str) -> str | None:
    cleaned = _strip_matches(text or "", _NEG_STATIC_RE)
    if _STATIC_RE.search(cleaned):
        return "static"
    if _DYNAMIC_CUT_RE.search(text or ""):
        return "dynamic_cut"
    return None


def _shot_bucket(seg: str) -> str | None:
    has_out = bool(_SHOT_OUTDOOR_WIDE_RE.search(seg))
    has_in = bool(_SHOT_INDOOR_PERSON_RE.search(seg))
    has_obj = bool(_SHOT_CLOSEUP_OBJ_RE.search(seg))
    if has_out and not has_in:
        return "outdoor_wide"
    if has_in and not has_out:
        return "indoor_person"
    if has_obj and not has_in and not has_out:
        return "closeup_object"
    if has_out:
        return "outdoor_wide"
    if has_in:
        return "indoor_person"
    return None


def _extract_shot_order(text: str) -> tuple[str, str, str] | None:
    for m in _SHOT_TRANSITION_RE.finditer(text or ""):
        left, right = m.group(1).strip(), m.group(2).strip()
        b_left, b_right = _shot_bucket(left), _shot_bucket(right)
        if b_left and b_right and b_left != b_right:
            return (b_left, b_right, m.group(0).strip())
    return None


def _detect_side_conflicts(
    text_ab: str,
    text_ba: str,
    *,
    side: str = "",
    side_reason_ab: str = "",
    side_reason_ba: str = "",
) -> list[dict[str, Any]]:
    """Detect opposite-polarity bidirectional factual conflicts strictly on ONE video side.
    Masks visual subtitle quotes (`字幕写着“...”`) uniformly before polarity extraction so
    on-screen caption text is NEVER treated as an acoustic/physical claim.
    """
    conflicts: list[dict[str, Any]] = []
    text_ab = strip_visual_subtitle_quotes(text_ab)
    text_ba = strip_visual_subtitle_quotes(text_ba)
    side_reason_ab = strip_visual_subtitle_quotes(side_reason_ab)
    side_reason_ba = strip_visual_subtitle_quotes(side_reason_ba)

    def _origin_tag(in_card: bool, in_reason: bool) -> str:
        if in_card and in_reason:
            return "both"
        return "diff_reason" if in_reason else "card"

    lb_ab, lb_ba = _letterbox_polarity(text_ab), _letterbox_polarity(text_ba)
    if lb_ab and lb_ba and lb_ab != lb_ba:
        q_ab = _find_positive_clause(
            text_ab,
            _POS_LETTERBOX_RE if lb_ab == "has_letterbox" else _FULLSCREEN_NO_LB_RE,
            _NEG_LETTERBOX_RE if lb_ab == "has_letterbox" else None,
        ) or text_ab[:80]
        q_ba = _find_positive_clause(
            text_ba,
            _POS_LETTERBOX_RE if lb_ba == "has_letterbox" else _FULLSCREEN_NO_LB_RE,
            _NEG_LETTERBOX_RE if lb_ba == "has_letterbox" else None,
        ) or text_ba[:80]
        in_r = bool(_letterbox_polarity(side_reason_ab) or _letterbox_polarity(side_reason_ba))
        conflicts.append({
            "side": side,
            "dimension": "letterbox",
            "origin_field": _origin_tag(True, in_r),
            "ab_polarity": lb_ab,
            "ba_polarity": lb_ba,
            "ab_quote": q_ab[:100],
            "ba_quote": q_ba[:100],
            "ab_raw_clause": q_ab[:100],
            "ba_raw_clause": q_ba[:100],
            "tech_status": "unprobed",
            "verified_pass": None,
            "evidence": {},
        })

    bf_ab, bf_ba = _black_flash_polarity(text_ab), _black_flash_polarity(text_ba)
    if bf_ab and bf_ba and bf_ab != bf_ba:
        q_ab = (
            _find_positive_clause(text_ab, _POS_BLACK_RE, _NEG_BLACK_RE)
            if bf_ab == "has_black_flash"
            else _find_positive_clause(text_ab, re.compile(r"(?:无黑屏|没有黑屏|不黑屏|零黑屏|画面连贯无黑|全程明亮)"))
        ) or text_ab[:80]
        q_ba = (
            _find_positive_clause(text_ba, _POS_BLACK_RE, _NEG_BLACK_RE)
            if bf_ba == "has_black_flash"
            else _find_positive_clause(text_ba, re.compile(r"(?:无黑屏|没有黑屏|不黑屏|零黑屏|画面连贯无黑|全程明亮)"))
        ) or text_ba[:80]
        in_r = bool(_black_flash_polarity(side_reason_ab) or _black_flash_polarity(side_reason_ba))
        conflicts.append({
            "side": side,
            "dimension": "black_flash",
            "origin_field": _origin_tag(True, in_r),
            "ab_polarity": bf_ab,
            "ba_polarity": bf_ba,
            "ab_quote": q_ab[:100],
            "ba_quote": q_ba[:100],
            "ab_raw_clause": q_ab[:100],
            "ba_raw_clause": q_ba[:100],
            "tech_status": "unprobed",
            "verified_pass": None,
            "evidence": {},
        })

    so_ab, so_ba = _extract_shot_order(text_ab), _extract_shot_order(text_ba)
    if so_ab and so_ba and so_ab[0] == so_ba[1] and so_ab[1] == so_ba[0]:
        in_r = bool(_PILLAR_DIFF_PATTERNS["shot_order"].search(side_reason_ab or "") or _PILLAR_DIFF_PATTERNS["shot_order"].search(side_reason_ba or ""))
        conflicts.append({
            "side": side,
            "dimension": "shot_order",
            "origin_field": _origin_tag(True, in_r),
            "ab_polarity": f"{so_ab[0]}_to_{so_ab[1]}",
            "ba_polarity": f"{so_ba[0]}_to_{so_ba[1]}",
            "ab_quote": so_ab[2][:100],
            "ba_quote": so_ba[2][:100],
            "ab_raw_clause": so_ab[2][:100],
            "ba_raw_clause": so_ba[2][:100],
            "tech_status": "unprobed",
            "verified_pass": None,
            "evidence": {},
        })

    av_ab, av_ba = _audio_vocal_polarity(text_ab), _audio_vocal_polarity(text_ba)
    if av_ab and av_ba and av_ab != av_ba:
        q_ab = _find_positive_clause(text_ab, _NO_VOCAL_RE if av_ab == "no_vocal" else _HAS_VOCAL_RE) or text_ab[:80]
        q_ba = _find_positive_clause(text_ba, _NO_VOCAL_RE if av_ba == "no_vocal" else _HAS_VOCAL_RE) or text_ba[:80]
        in_r = bool(_audio_vocal_polarity(side_reason_ab) or _audio_vocal_polarity(side_reason_ba))
        conflicts.append({
            "side": side,
            "dimension": "audio_silence_vs_vocal",
            "origin_field": _origin_tag(True, in_r),
            "ab_polarity": av_ab,
            "ba_polarity": av_ba,
            "ab_quote": q_ab[:100],
            "ba_quote": q_ba[:100],
            "ab_raw_clause": q_ab[:100],
            "ba_raw_clause": q_ba[:100],
            "tech_status": "unprobed",
            "verified_pass": None,
            "evidence": {},
        })

    sc_ab, sc_ba = _static_cut_polarity(text_ab), _static_cut_polarity(text_ba)
    if sc_ab and sc_ba and sc_ab != sc_ba:
        q_ab = _find_positive_clause(text_ab, _STATIC_RE if sc_ab == "static" else _DYNAMIC_CUT_RE) or text_ab[:80]
        q_ba = _find_positive_clause(text_ba, _STATIC_RE if sc_ba == "static" else _DYNAMIC_CUT_RE) or text_ba[:80]
        in_r = bool(_static_cut_polarity(side_reason_ab) or _static_cut_polarity(side_reason_ba))
        conflicts.append({
            "side": side,
            "dimension": "static_vs_cut",
            "origin_field": _origin_tag(True, in_r),
            "ab_polarity": sc_ab,
            "ba_polarity": sc_ba,
            "ab_quote": q_ab[:100],
            "ba_quote": q_ba[:100],
            "ab_raw_clause": q_ab[:100],
            "ba_raw_clause": q_ba[:100],
            "tech_status": "unprobed",
            "verified_pass": None,
            "evidence": {},
        })

    return conflicts


_CLEAN_DIM_LABELS: dict[str, str] = {
    "black_flash": "画面闪黑问题",
    "full_black_flash": "全屏闪黑问题",
    "inset_black_flash": "小窗闪黑问题",
    "letterbox": "画面黑边问题",
    "audio_noise": "开头音频杂音",
    "audio_silence": "开头静音段落",
    "visual_glitch": "画面异常闪烁",
    "absence_claim": "尾段画面变动待核",
}
_CLEAN_DIM_LABEL_SET: frozenset[str] = frozenset(_CLEAN_DIM_LABELS.values())


def _extract_atomic_quote(clause: str, dim: str) -> str:
    """Extract ONLY the atomic sub-clause(s) matching `dim` across all compound conjunctions
    (`并/再/和/然后/接着/顺便/以及/...`) so verified/glance badges NEVER leak unrelated clauses.
    Falls back to a clean dimension label when a mixed compound clause cannot be split cleanly.
    """
    s = str(clause or "").strip()
    if not s:
        return ""
    pat = _TIP_DIM_PATTERNS.get(dim)
    if pat is None:
        return s[:120]
    foreign_dims = [d for d in _TIP_DIM_PATTERNS if d != dim]
    parts = _split_tip_clauses(s)
    clean_parts: list[str] = []
    for p in parts:
        if not pat.search(p):
            continue
        # Reject any sub-clause that still drags along a foreign disputed dimension (e.g. absence_claim inside black_flash)
        if any(_TIP_DIM_PATTERNS[fd].search(p) for fd in foreign_dims if fd in ("absence_claim", "black_flash", "letterbox", "audio_noise", "audio_silence")):
            continue
        clean_parts.append(p)
    if clean_parts:
        return "，".join(clean_parts)[:120]
    # If original sentence has NO foreign dimension conflict, keep it; otherwise use clean dimension label
    if any(_TIP_DIM_PATTERNS[fd].search(s) for fd in foreign_dims if fd in ("absence_claim", "black_flash", "letterbox", "audio_noise", "audio_silence")):
        return _CLEAN_DIM_LABELS.get(dim, dim)
    return s[:120]


def _extract_unilateral_defects(
    text_ab: str,
    text_ba: str,
    *,
    side: str = "",
    side_reason_ab: str = "",
    side_reason_ba: str = "",
) -> list[dict[str, Any]]:
    """Extract unilateral concrete physical defects mentioned in ONLY ab OR ONLY ba
    (checking BOTH card observations AND side-attributed diff_reason for ALL defect types!).
    Masks visual subtitle quotes (`字幕写着“...”`) uniformly before claim extraction so quoted
    on-screen text is NEVER sent to acoustic/physical probes.
    Stores atomic `quote` (per-dimension) plus full `raw_quote`/`raw_clause` provenance.
    """
    alerts: list[dict[str, Any]] = []
    text_ab = strip_visual_subtitle_quotes(text_ab)
    text_ba = strip_visual_subtitle_quotes(text_ba)
    side_reason_ab = strip_visual_subtitle_quotes(side_reason_ab)
    side_reason_ba = strip_visual_subtitle_quotes(side_reason_ba)
    full_ab = "；".join(x for x in (text_ab, side_reason_ab) if x)
    full_ba = "；".join(x for x in (text_ba, side_reason_ba) if x)

    specs = (
        ("black_flash", "has_black_flash", _POS_BLACK_RE, _NEG_BLACK_RE),
        ("letterbox", "has_letterbox", _POS_LETTERBOX_RE, _NEG_LETTERBOX_RE),
        ("audio_noise", "has_noise", _POS_NOISE_RE, _NEG_NOISE_RE),
        ("audio_silence", "is_silent", _POS_SILENCE_RE, _NEG_SILENCE_RE),
        ("visual_glitch", "has_glitch", _POS_GLITCH_RE, _NEG_GLITCH_RE),
    )

    for claim_type, pol, pos_pat, neg_pat in specs:
        src_ab = _strip_matches(full_ab, _VIEWER_MUTE_RE) if claim_type == "audio_silence" else full_ab
        src_ba = _strip_matches(full_ba, _VIEWER_MUTE_RE) if claim_type == "audio_silence" else full_ba
        hit_ab = _find_positive_clause(src_ab, pos_pat, neg_pat)
        hit_ba = _find_positive_clause(src_ba, pos_pat, neg_pat)
        if bool(hit_ab) != bool(hit_ba):
            sp = "ab" if hit_ab else "ba"
            raw_q = (hit_ab or hit_ba)[:120]
            atomic_q = _extract_atomic_quote(raw_q, claim_type)
            card_src = _strip_matches(text_ab if sp == "ab" else text_ba, _VIEWER_MUTE_RE) if claim_type == "audio_silence" else (text_ab if sp == "ab" else text_ba)
            reason_src = _strip_matches(side_reason_ab if sp == "ab" else side_reason_ba, _VIEWER_MUTE_RE) if claim_type == "audio_silence" else (side_reason_ab if sp == "ab" else side_reason_ba)
            in_card = bool(_find_positive_clause(card_src, pos_pat, neg_pat))
            in_reason = bool(_find_positive_clause(reason_src, pos_pat, neg_pat))
            origin = "both" if (in_card and in_reason) else ("diff_reason" if in_reason else "card")
            alerts.append({
                "side": side,
                "claim_type": claim_type,
                "dimension": claim_type,
                "polarity": pol,
                "origin_field": origin,
                "raw_clause": raw_q,
                "raw_quote": raw_q,
                "quote": atomic_q,
                "source_pass": sp,
                "tech_status": "unprobed",
                "action": "keep_unverified",
                "evidence": {},
            })

    abs_ab = _find_positive_clause(full_ab, _ABSENCE_CLAIM_RE, use_neg_scope=False)
    abs_ba = _find_positive_clause(full_ba, _ABSENCE_CLAIM_RE, use_neg_scope=False)
    if abs_ab or abs_ba:
        src_pass = "both" if (abs_ab and abs_ba) else ("ab" if abs_ab else "ba")
        raw_q = (abs_ab or abs_ba)[:120]
        atomic_q = _extract_atomic_quote(raw_q, "absence_claim")
        in_card = bool(
            _find_positive_clause(text_ab, _ABSENCE_CLAIM_RE, use_neg_scope=False)
            or _find_positive_clause(text_ba, _ABSENCE_CLAIM_RE, use_neg_scope=False)
        )
        in_reason = bool(
            _find_positive_clause(side_reason_ab, _ABSENCE_CLAIM_RE, use_neg_scope=False)
            or _find_positive_clause(side_reason_ba, _ABSENCE_CLAIM_RE, use_neg_scope=False)
        )
        origin = "both" if (in_card and in_reason) else ("diff_reason" if in_reason else "card")
        alerts.append({
            "side": side,
            "claim_type": "absence_claim",
            "dimension": "absence_claim",
            "polarity": "absence",
            "origin_field": origin,
            "raw_clause": raw_q,
            "raw_quote": raw_q,
            "quote": atomic_q,
            "source_pass": src_pass,
            "tech_status": "unprobed",
            "action": "keep_unverified",
            "evidence": {},
        })

    return alerts


_TIP_DIM_PATTERNS: dict[str, re.Pattern[str]] = {
    "black_flash": re.compile(r"(?:黑屏|闪黑|黑帧|黑屏断档|黑屏空拍|黑屏过渡|样例窗黑屏|原片窗黑屏)"),
    "letterbox": re.compile(r"(?:黑边|留边|满屏|全屏|画幅)"),
    "shot_order": re.compile(r"(?:镜序|镜头顺序|切镜顺序|先.{0,6}切|远景空镜|宣传片|开场空镜|外景)"),
    "audio_silence_vs_vocal": re.compile(r"(?:开唱|哼唱|人声|纯伴奏|纯器乐|前奏|静音|起音|开口|口播)"),
    "audio_noise": re.compile(r"(?:杂音|破音|爆音|卡音|起音残留|电流声)"),
    "audio_silence": re.compile(r"(?:静音|无声|空拍无声)"),
    "static_vs_cut": re.compile(r"(?:静止|静态|切镜|一镜到底)"),
    "absence_claim": re.compile(_ABSENCE_CLAIM_PATTERN + r"|(?:产品露出|露出商品|补产品|切镜)"),
}


def _split_tip_clauses(tip: str) -> list[str]:
    if not tip:
        return []
    parts = [p.strip() for p in _TIP_CLAUSE_SPLIT_RE.split(tip) if p.strip()]
    return parts or [tip.strip()]


def _build_side_tip_policy(
    *,
    tip_ab: str,
    tip_ba: str,
    unilateral_alerts: list[dict[str, Any]],
    fact_conflicts: list[dict[str, Any]],
) -> tuple[dict[str, Any], str]:
    """Build clause-scoped tip_policy: pause ONLY clauses referencing unresolved conflicts or
    unverified tail-cut absence claims, suppress ONLY clauses referencing probe-refuted claims,
    and promote verified alerts. Keeps unrelated clauses strictly active.
    """
    paused_dims: dict[str, str] = {}
    refuted_by_pass: dict[str, set[str]] = {"ab": set(), "ba": set()}

    for c in fact_conflicts:
        dim = str(c.get("dimension") or "")
        st = str(c.get("tech_status") or "unprobed")
        vpass = c.get("verified_pass")
        if st in ("inconclusive", "unprobed"):
            paused_dims[dim] = f"unresolved_{dim}_conflict"
        elif st == "verified" and vpass in ("ab", "ba"):
            wrong_pass = "ba" if vpass == "ab" else "ab"
            refuted_by_pass[wrong_pass].add(dim)

    for a in unilateral_alerts:
        ct = str(a.get("claim_type") or "")
        st = str(a.get("tech_status") or "unprobed")
        sp = str(a.get("source_pass") or "")
        if st == "refuted" and sp in ("ab", "ba"):
            refuted_by_pass[sp].add(ct)
        elif a.get("flag") == "unverified_absence_after_tail_cut":
            paused_dims["absence_claim"] = "unverified_absence_after_tail_cut"

    active_tips: list[dict[str, Any]] = []
    paused_tips: list[dict[str, Any]] = []
    suppressed_tips: list[dict[str, Any]] = []

    kept_ab_clauses: list[str] = []
    kept_ba_clauses: list[str] = []
    seen_active_norm: set[str] = set()

    for sp, raw_tip in (("ab", tip_ab), ("ba", tip_ba)):
        if not raw_tip:
            continue
        # Pre-split fail-closed inventory: record which paused/refuted dimensions match the unsplit tip
        # so splitting can NEVER sever a multi-token phrase (e.g. '产品并未出现') and let it escape!
        raw_refuted_dims = [
            d for d in refuted_by_pass[sp] if d in _TIP_DIM_PATTERNS and _TIP_DIM_PATTERNS[d].search(raw_tip)
        ]
        raw_paused_dims = [
            d for d in paused_dims if d in _TIP_DIM_PATTERNS and _TIP_DIM_PATTERNS[d].search(raw_tip)
        ]
        clauses = _split_tip_clauses(raw_tip)
        kept_here: list[str] = []
        hit_suppressed_dims: set[str] = set()
        hit_paused_dims: set[str] = set()
        for cl in clauses:
            suppressed_dim = next(
                (d for d in refuted_by_pass[sp] if d in _TIP_DIM_PATTERNS and _TIP_DIM_PATTERNS[d].search(cl)),
                None,
            )
            if suppressed_dim is not None:
                hit_suppressed_dims.add(suppressed_dim)
                suppressed_tips.append({
                    "text": cl,
                    "source_pass": sp,
                    "status": "suppressed_refuted",
                    "dimension": suppressed_dim,
                    "reason": f"probe_refuted_{suppressed_dim}",
                })
                continue
            paused_dim = next(
                (d for d in paused_dims if d in _TIP_DIM_PATTERNS and _TIP_DIM_PATTERNS[d].search(cl)),
                None,
            )
            if paused_dim is not None:
                hit_paused_dims.add(paused_dim)
                paused_tips.append({
                    "text": cl,
                    "source_pass": sp,
                    "status": "paused_pending_verify",
                    "dimension": paused_dim,
                    "reason": paused_dims[paused_dim],
                })
                continue
            kept_here.append(cl)
        missed_paused = [d for d in raw_paused_dims if d not in hit_paused_dims and d not in hit_suppressed_dims]
        missed_refuted = [d for d in raw_refuted_dims if d not in hit_suppressed_dims and d not in hit_paused_dims]
        joined_compact = re.sub(r"[，,\s]+", "", "，".join(kept_here)) if kept_here else ""
        rejoin_paused = next(
            (d for d in paused_dims if d in _TIP_DIM_PATTERNS and joined_compact and _TIP_DIM_PATTERNS[d].search(joined_compact)),
            None,
        )
        rejoin_refuted = next(
            (d for d in refuted_by_pass[sp] if d in _TIP_DIM_PATTERNS and joined_compact and _TIP_DIM_PATTERNS[d].search(joined_compact)),
            None,
        )
        if missed_paused or rejoin_paused:
            fail_dim = missed_paused[0] if missed_paused else str(rejoin_paused)
            kept_here = []
            paused_tips.append({
                "text": raw_tip,
                "source_pass": sp,
                "status": "paused_pending_verify",
                "dimension": fail_dim,
                "reason": paused_dims[fail_dim],
            })
        elif missed_refuted or rejoin_refuted:
            fail_dim = missed_refuted[0] if missed_refuted else str(rejoin_refuted)
            kept_here = []
            suppressed_tips.append({
                "text": raw_tip,
                "source_pass": sp,
                "status": "suppressed_refuted",
                "dimension": fail_dim,
                "reason": f"probe_refuted_{fail_dim}",
            })
        if sp == "ab":
            kept_ab_clauses = kept_here
        else:
            kept_ba_clauses = kept_here
        if kept_here:
            joined = "，".join(kept_here)
            if raw_tip.endswith("。") and not joined.endswith("。"):
                joined += "。"
            norm = re.sub(r"[\s，,。；;！？!]+", "", joined)
            if norm and norm not in seen_active_norm:
                seen_active_norm.add(norm)
                active_tips.append({
                    "text": joined,
                    "source_pass": sp,
                    "status": "active",
                    "verified_by_probe": False,
                })

    def _norm_tip(s: str) -> str:
        return re.sub(r"[\s，,。；;！？!]+", "", str(s or ""))

    def _clause_is_blocked(cl: str, sp_val: str, blocked_norms: set[str]) -> bool:
        if any(d in _TIP_DIM_PATTERNS and _TIP_DIM_PATTERNS[d].search(cl) for d in paused_dims):
            return True
        if sp_val in ("ab", "ba") and any(
            d in _TIP_DIM_PATTERNS and _TIP_DIM_PATTERNS[d].search(cl) for d in refuted_by_pass[sp_val]
        ):
            return True
        cn = _norm_tip(cl)
        if not cn:
            return True
        for bn in blocked_norms:
            if len(bn) >= 3 and (cn == bn or bn in cn):
                return True
        return False

    blocked_norms: set[str] = {
        _norm_tip(x.get("text", ""))
        for x in (paused_tips + suppressed_tips)
        if _norm_tip(x.get("text", ""))
    }

    for a in unilateral_alerts:
        if a.get("tech_status") == "verified":
            ct = str(a.get("claim_type") or "")
            dim_key = "black_flash" if ct in ("full_black_flash", "inset_black_flash") else ct
            sp = str(a.get("source_pass") or "tech_probe")
            q = str(a.get("quote") or "").strip()
            raw_q = str(a.get("raw_quote") or a.get("raw_clause") or "").strip()
            ev = a.get("evidence") or {}
            pts = ev.get("pts_s")
            # P1-RC5-07: NEVER promote UI display fallback labels (`_CLEAN_DIM_LABELS`) or
            # unsplittable compound quotes entangled with a paused/suppressed claim into active_tips!
            is_display_fallback = bool(q in _CLEAN_DIM_LABEL_SET)
            inspect_txt = raw_q if (is_display_fallback or not q) else q
            atomic_parts: list[str] = []
            if inspect_txt:
                for cl in _split_tip_clauses(inspect_txt):
                    if _clause_is_blocked(cl, sp, blocked_norms):
                        continue
                    if dim_key in _TIP_DIM_PATTERNS:
                        if _TIP_DIM_PATTERNS[dim_key].search(cl):
                            atomic_parts.append(cl)
                    else:
                        atomic_parts.append(cl)
            if atomic_parts:
                label = "，".join(atomic_parts)
            elif is_display_fallback or (raw_q and _clause_is_blocked(raw_q, sp, blocked_norms)):
                continue
            elif sp == "tech_probe" and q and not _clause_is_blocked(q, sp, blocked_norms):
                label = q
            else:
                label = f"核查并修复 {ct}" + (f"（@{pts}s）" if pts is not None else "")
            norm = _norm_tip(label)
            if norm and norm not in seen_active_norm:
                seen_active_norm.add(norm)
                active_tips.insert(0, {
                    "text": label,
                    "source_pass": sp,
                    "status": "active",
                    "claim_type": ct,
                    "verified_by_probe": True,
                })
            else:
                for item in active_tips:
                    if norm and norm in _norm_tip(item["text"]):
                        item["verified_by_probe"] = True

    # Final post-check: guarantee ZERO overlap between active_tips and paused_tips/suppressed_tips
    final_active: list[dict[str, Any]] = []
    final_norms: set[str] = set()
    for item in active_tips:
        sp_val = str(item.get("source_pass") or "")
        raw_t = str(item.get("text") or "").strip()
        if not raw_t:
            continue
        clean_parts = [cl for cl in _split_tip_clauses(raw_t) if not _clause_is_blocked(cl, sp_val, blocked_norms)]
        if not clean_parts:
            continue
        clean_txt = "，".join(clean_parts)
        if raw_t.endswith("。") and not clean_txt.endswith("。"):
            clean_txt += "。"
        cn = _norm_tip(clean_txt)
        if not cn or cn in final_norms:
            continue
        final_norms.add(cn)
        it2 = dict(item)
        it2["text"] = clean_txt
        final_active.append(it2)
    active_tips = final_active

    if paused_tips:
        policy_status = "paused_fact_conflict"
    elif suppressed_tips:
        policy_status = "partial_suppressed"
    elif any(a.get("tech_status") == "verified" for a in unilateral_alerts):
        policy_status = "active_with_unilateral"
    else:
        policy_status = "active"

    if kept_ab_clauses:
        primary_tip = "，".join(kept_ab_clauses)
        if tip_ab.endswith("。") and not primary_tip.endswith("。"):
            primary_tip += "。"
    elif kept_ba_clauses:
        primary_tip = "，".join(kept_ba_clauses)
        if tip_ba.endswith("。") and not primary_tip.endswith("。"):
            primary_tip += "。"
    else:
        primary_tip = ""

    return (
        {
            "status": policy_status,
            "active_tips": active_tips,
            "paused_tips": paused_tips,
            "suppressed_tips": suppressed_tips,
        },
        primary_tip,
    )


# ---------------------------------------------------------------------------
# Strict Structured 3-Condition AND Downgrade Gate (Never Force-Flips Winner!)
# ---------------------------------------------------------------------------

_PILLAR_DIFF_PATTERNS: dict[str, re.Pattern[str]] = {
    "letterbox": re.compile(r"(?:黑边|留边|全屏|满屏|画幅|屏占比)"),
    "black_flash": re.compile(r"(?:黑屏|闪黑|黑帧|黑屏停顿|黑屏空拍|黑屏断档|无黑屏|不黑屏|没有黑屏|零黑屏)"),
    "shot_order": re.compile(r"(?:切镜|镜序|远景空镜|纯宣传片|宣传片报价|外景|先.{0,6}切)"),
    "audio_silence_vs_vocal": re.compile(
        r"(?:纯伴奏|纯器乐|未开唱|哼唱|嗯声|静音|无人声|开唱|入词|亮嗓|人声口播|口播|人声|说话声|旁白|配音)"
    ),
    "audio_vocal": re.compile(r"(?:人声口播|口播|人声|开唱|哼唱|说话声|旁白|亮嗓)"),
    "audio_silence": re.compile(r"(?:全程静音|前.{0,4}静音|静音|无声|安静)"),
    "audio_noise": re.compile(r"(?:杂音|破音|爆音|卡音|起音残留|电流声)"),
    "static_vs_cut": re.compile(r"(?:全程静止|一镜到底|无切镜|切镜|快切)"),
    "absence_claim": re.compile(_ABSENCE_CLAIM_PATTERN + r"|(?:早露喷雾|过早喷产品|早露产品|带货|露出产品)"),
}

_LOSER_CRITICISM_RE = re.compile(
    r"(?:黑边|黑屏|闪黑|无字幕|没字幕|字小|小字|背影|拖沓|停顿|偏慢|偏弱|起势慢|硬广|推销|广告感|卖课|自夸|叫卖|劝退|"
    r"平淡|模糊|太糊|很糊|发糊|杂乱|太乱|显乱|难读|难懂|失衡|失焦|单调|单一|缺乏|不够|偏少|无重点|无切镜|静止|人小|远景|景远|过早|早露|"
    r"纯宣传片|概念标签|概念判断|水印|画中画|难辨|看不清|易划走|略慢|空泛|重复|无口播|无旁白|无变化|局促|暗淡|暗沉|太暗|偏暗|"
    r"杂音|破音|卡顿|压头|眯眼|带货腔|生硬|突兀|难看|太小|偏小|遮挡|刺眼|太吵|发闷|无聊|不如|不及|逊色|没亮点|缺亮点|掉帧|断层|看不懂|分心|割裂|"
    r"没优势|无优势|不好|不佳|不稳|不清晰|不清楚|不合理|不协调|不均衡|不自然|不突出|不抓人|不明确|不流畅|不直观)"
)
_WINNER_CRITICISM_RE = re.compile(
    r"(?:模糊|太糊|很糊|偏糊|更糊|发糊|杂乱|太乱|很乱|更乱|显乱|难读|难懂|失衡|失焦|太暗|偏暗|更暗|暗沉|暗淡|过暗|"
    r"太差|较差|更差|偏差|极差|太弱|偏弱|更弱|偏慢|更慢|太慢|略慢|拖沓|生硬|突兀|难看|看不清|难辨|"
    r"字小|小字|太小|偏小|人小|遮挡|刺眼|太吵|很吵|发闷|平淡|无聊|单一|单调|缺乏|不够|不如|不及|逊色|"
    r"没亮点|缺亮点|无重点|太杂|发脏|卡顿|掉帧|断层|没抓住|看不懂|分心|割裂|局促|劝退|易划走|"
    r"无字幕|没字幕|无口播|无旁白|背影|硬广|推销|广告感|卖课|自夸|叫卖|空泛|重复|无变化|带货腔|"
    r"大黑边|闪黑|破音|爆音|起势慢|没优势|无优势|不好|不佳|不稳|不清晰|不清楚|不合理|不协调|不均衡|不自然|不突出|不抓人|不明确|不流畅|不直观)"
)
_WINNER_POSITIVE_SUPPORT_RE = re.compile(
    r"(?:更清楚|更清晰|更明确|更直观|更突出|更好|更强|更稳|更自然|更流畅|更干净|更紧凑|更抓人|更吸睛|更亮|更醒目|更顺眼|更舒服|更精致|更亲切|更抓眼|更留人|"
    r"更有张力|更有钩子|更有悬念|更有看点|更有代入感|更有冲击力|更有层次|更有节奏|更有质感|更有优势|"
    r"占优|领先|胜出|清晰|清楚|明确|直观|突出|醒目|干净|精致|流畅|紧凑|吸睛|抓人|抓眼|抢眼|舒服|顺眼|自然|亲切|立得住|抓眼球|代入感强|"
    r"钩子强|冲击力强|主体明确|主体突出|构图好|构图稳|画面好|画质好|质感好|节奏好|节奏快|切入快|进主题快|字幕大|大字清晰|易读|好读|"
    r"一眼看懂|秒懂|好懂|聚焦|集中|利落|干脆|有亮点|有看点|有张力|有悬念|有反差|有记忆点|有钩子|情绪到位|表情生动|动作明确|动作快|优势|合理|均衡|协调|美观|留人|直击.{0,6}痛点)"
)
_POST_POSITIVE_NEG_RE = re.compile(
    r"(?:清晰度|稳定性|可读性|节奏感|画面感|代入感|吸引力|表现力|完整度|对比度|辨识度|主体感|"
    r"质感|画质|构图|字幕|画面|节奏|表现|效果|优势|亮度|流畅度|紧凑度|抓人度|张力|钩子|看点|亮点)"
    r"[\s\u3000]{0,2}(?:明显|略显|略|偏|很|太|较|仍|还是|都|也|并|依然|依旧)?"
    r"(?:不足|不够|偏低|偏弱|很低|较低|太低|偏差|较差|太差|极差|欠佳|不佳|不好|一般|堪忧|不稳|不强|"
    r"不明|不明显|不高|不高明|有限|受限|缺失|欠缺|薄弱|逊色|拉胯|有问题|有待提升|仍弱|太弱|偏少|不够看)"
)

_INDEPENDENT_PILLAR_TAXONOMY: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("framing_closeup_vs_wide", re.compile(r"(?:近景|远景|全景|正脸|背影|怼脸|笑脸|红帕|手绢|主体|构图|景别|人小|聚焦)")),
    ("caption_hook_readability", re.compile(r"(?:大字|字幕|标题|人设|标签|可读|水印|无字幕|字小|小字|痛点)")),
    ("motion_pacing_visual_proof", re.compile(r"(?:快切|切镜|实证|真片|留存|曲线|掉点|骤降|动作|节奏|推进|互动|转场|搅动|搅拌|拖沓|停顿|悬念|期待)")),
    ("ad_smell_vs_authentic", re.compile(r"(?:硬广|推销|卖课|自夸|叫卖|广告感|无广告|亲切|自然|劝退|概念标签|概念判断)")),
    ("price_or_copy_hook", re.compile(r"(?:低价|反差|\d+\s*(?:元|块|播|万播|天\d*晚)|吐槽|钩子|共鸣|破限流)")),
    ("audio_undisputed", re.compile(r"(?:口播|配音|英文歌|流行歌|音乐|音效|旋律|亮嗓|唱腔)")),
)


def _resolve_win_side(combined: dict[str, Any], id_a: str, id_b: str) -> str | None:
    w = combined.get("winner")
    if w in ("A", "B"):
        return str(w)
    if id_a and w == id_a:
        return "A"
    if id_b and w == id_b:
        return "B"
    return None


def _strip_disputed_clauses(
    diff_reason: str,
    disputed_dims: set[str],
    *,
    win_side: str | None = None,
    pass_order: str | None = None,
    id_a: str = "A",
    id_b: str = "B",
) -> str:
    """Strip shared concessions, ALL disputed-dimension clauses, loser-praise clauses,
    winner-criticism clauses, and unattributed clauses so remaining text contains ONLY
    independent undisputed reasons that genuinely support the current winner.
    Reuses `_segment_attributed_clauses` for unified anchor-aware anaphora resolution.
    """
    if not diff_reason:
        return ""
    lose_side = ("B" if win_side == "A" else "A") if win_side in ("A", "B") else None
    attributed = _segment_attributed_clauses(
        diff_reason, id_a, id_b, pass_order=pass_order, default_side=None
    )

    kept: list[str] = []
    for cl, owner in attributed:
        if owner == "BOTH":
            continue
        for sub in re.split(r"[、]+|(?:并且|而且|同时|以及|且)", cl):
            s = sub.strip()
            if not s or _SHARED_CONCESSION_RE.search(s):
                continue
            drop = False
            for d in disputed_dims:
                pat = _PILLAR_DIFF_PATTERNS.get(d)
                if pat and pat.search(s):
                    drop = True
                    break
                if d == "absence_claim" and re.search(r"(?:喷雾|产品|商品|更自然|广告感)", s):
                    drop = True
                    break
                if d == "shot_order" and re.search(r"(?:宣传片|空镜|近景有动作|略留人)", s):
                    drop = True
                    break
            if drop:
                continue
            if win_side in ("A", "B"):
                if owner == win_side:
                    # Explicit positive winner-directed support REQUIRED (rejects criticisms, post-positive
                    # negative suffixes like '清晰度不足', hedged/negated praise like '谈不上清晰'/'未必更好',
                    # AND neutral clauses like 'B有字幕')!
                    if _has_unnegated_match(s, _WINNER_CRITICISM_RE) or _has_unnegated_match(s, _POST_POSITIVE_NEG_RE):
                        continue
                    if _find_negated_mention(s, _WINNER_POSITIVE_SUPPORT_RE, include_hedges=True):
                        continue
                    has_pos = _has_unnegated_match(s, _WINNER_POSITIVE_SUPPORT_RE, include_hedges=True)
                    has_neg_crit = bool(_find_negated_mention(s, _WINNER_CRITICISM_RE))
                    if not (has_pos or has_neg_crit):
                        continue
                elif owner == lose_side:
                    # Loser clause supports winner ONLY when criticizing the loser or negating/hedging loser praise!
                    has_l_crit = (
                        _has_unnegated_match(s, _LOSER_CRITICISM_RE)
                        or _has_unnegated_match(s, _POST_POSITIVE_NEG_RE)
                    )
                    has_l_neg_praise = bool(_find_negated_mention(s, _WINNER_POSITIVE_SUPPORT_RE, include_hedges=True))
                    if not (has_l_crit or has_l_neg_praise):
                        continue
                else:
                    # Ambiguous/unattributed clause cannot independently rescue Condition 3!
                    continue
            kept.append(s)
    return "，".join(kept)


def _count_independent_pillars(text: str, disputed_dims: set[str]) -> list[str]:
    found: list[str] = []
    audio_disputed = bool(disputed_dims & {"audio_silence_vs_vocal", "audio_vocal", "audio_silence", "audio_noise"})
    for name, pat in _INDEPENDENT_PILLAR_TAXONOMY:
        if name == "audio_undisputed" and audio_disputed:
            continue
        if pat.search(text or ""):
            found.append(name)
    return found


def _claim_matches_side_diff(
    diff_reason: str,
    *,
    side: str,
    pass_order: str,
    dim: str,
    polarity: str,
    id_a: str,
    id_b: str,
) -> bool:
    """Verify Condition 2 strictly scoped to `(side, pass_order, dim, polarity)`.

    Uses the SAME negation-aware polarity parsers as claim extraction — NEVER falls back to
    bare keyword matching when polarity differs (so `'A无黑边'`, `'A没有黑屏'`, `'A无杂音'`,
    `'A不是静音'` ALWAYS return False for positive defect polarities!).
    """
    if not diff_reason:
        return False
    side_txt = _extract_side_attributed_clauses(
        diff_reason, side, id_a, id_b, pass_order=pass_order, default_to_self=False
    )
    side_txt = strip_visual_subtitle_quotes(side_txt)
    if not side_txt or not side_txt.strip():
        return False

    if dim == "letterbox":
        p = _letterbox_polarity(side_txt)
        return (p == polarity) if polarity in ("has_letterbox", "no_letterbox") else (p is not None)
    if dim == "black_flash":
        p = _black_flash_polarity(side_txt)
        return (p == polarity) if polarity in ("has_black_flash", "no_black_flash") else (p is not None)
    if dim == "audio_noise":
        has_n = bool(_find_positive_clause(side_txt, _POS_NOISE_RE, _NEG_NOISE_RE))
        if polarity == "no_noise":
            return bool(_NEG_NOISE_RE.search(side_txt)) and not has_n
        return has_n
    if dim == "audio_silence":
        clean_s = _strip_matches(side_txt, _VIEWER_MUTE_RE)
        has_s = bool(_find_positive_clause(clean_s, _POS_SILENCE_BROAD_RE, _NEG_SILENCE_RE))
        if polarity == "not_silent":
            return bool(_NEG_SILENCE_RE.search(clean_s)) and not has_s
        return has_s
    if dim == "audio_silence_vs_vocal":
        p = _audio_vocal_polarity(side_txt)
        if polarity in ("has_vocal", "no_vocal"):
            return p == polarity
        return p is not None
    if dim == "static_vs_cut":
        p = _static_cut_polarity(side_txt)
        if polarity in ("static", "dynamic_cut"):
            return p == polarity
        return p is not None
    if dim == "absence_claim":
        return bool(_ABSENCE_CLAIM_RE.search(side_txt))
    dim_pat = _PILLAR_DIFF_PATTERNS.get(dim)
    return bool(dim_pat and dim_pat.search(side_txt))


def build_fact_review_reason(winner: Any, triggers: list[dict[str, Any]]) -> str:
    dims_zh = "、".join(sorted({str(t.get("dimension") or "") for t in triggers if t.get("dimension")}))
    w_lbl = str(winner or "")
    return (
        f"正反两轮虽均偏选 {w_lbl}，但核心区分依据涉及待核实事实（{dims_zh or 'fact_conflict'}），"
        "已暂停正式推荐，请并排速览原片关键帧后自行拍板（未强行翻转胜负）。"
    )


def adjudicate_combined_verdict(
    combined: dict[str, Any],
    fact_verification: dict[str, Any],
    *,
    diff_reason_ab: str = "",
    diff_reason_ba: str = "",
    id_a: str = "A",
    id_b: str = "B",
) -> dict[str, Any]:
    """Strict structured 3-condition AND downgrade gate on an already-computed `combine_swapped_pk` dict.

    ALWAYS clears stale downgrade fields before re-evaluating (prevents stale state on margin changes).
    Downgrades `decided` -> `decided_needs_fact_review` ONLY when ALL 3 conditions hold:
      (1) a structured fact record is `refuted` (including the refuted pass of a probe-resolved
          bidirectional conflict!), an unresolved `inconclusive`/`unprobed` conflict, or an
          `unverified_absence_after_tail_cut` alert;
      (2) that exact `(side, source_pass, dimension, polarity)` appears as a differentiating pillar
          in the corresponding `diff_reason_ab` or `diff_reason_ba` (excluding shared concessions
          and opposite-side clauses);
      (3) removing that disputed clause leaves `< 2` independent undisputed pillars supporting
          the current winner in the affected pass.
    NEVER force-flips the winner; NEVER promotes `too_close` or `conflict_abstain`!
    """
    out_comb = dict(combined or {})
    # Always clear derived fact-review fields before fresh evaluation
    out_comb.pop("tentative_winner", None)
    out_comb["fact_review_required"] = False

    fv = fact_verification
    fv["downgraded"] = False
    fv["downgrade_triggers"] = []

    if out_comb.get("verdict") != "decided":
        return out_comb

    # Gather structured Condition-1 fact records across both sides
    cond1_records: list[dict[str, Any]] = []
    for side in ("A", "B"):
        side_info = (fv.get("side_summary") or {}).get(side) or {}
        for c in side_info.get("fact_conflicts") or []:
            dim = str(c.get("dimension") or "")
            st = str(c.get("tech_status") or "unprobed")
            vpass = c.get("verified_pass")
            has_struct_c = ("ab_matched_in_diff" in c or "ba_matched_in_diff" in c or "matched_diff_passes" in c)
            if st in ("inconclusive", "unprobed"):
                sp_ab_m = (
                    ({"ab"} if c.get("ab_matched_in_diff") or "ab" in (c.get("matched_diff_passes") or []) else set())
                    if has_struct_c
                    else None
                )
                sp_ba_m = (
                    ({"ba"} if c.get("ba_matched_in_diff") or "ba" in (c.get("matched_diff_passes") or []) else set())
                    if has_struct_c
                    else None
                )
                cond1_records.append({
                    "side": side,
                    "dimension": dim,
                    "trigger_kind": "unresolved_fact_conflict",
                    "source_pass": "ab",
                    "polarity": str(c.get("ab_polarity") or ""),
                    "structured_matched_passes": sp_ab_m,
                    "evidence": c.get("evidence") or {},
                })
                cond1_records.append({
                    "side": side,
                    "dimension": dim,
                    "trigger_kind": "unresolved_fact_conflict",
                    "source_pass": "ba",
                    "polarity": str(c.get("ba_polarity") or ""),
                    "structured_matched_passes": sp_ba_m,
                    "evidence": c.get("evidence") or {},
                })
            elif st == "verified" and vpass in ("ab", "ba"):
                # The opposite pass's conflicting claim was REFUTED by the local probe!
                wrong_pass = "ba" if vpass == "ab" else "ab"
                wrong_pol = str(c.get(f"{wrong_pass}_polarity") or "")
                sp_w_m = (
                    ({wrong_pass} if c.get(f"{wrong_pass}_matched_in_diff") else set())
                    if has_struct_c
                    else None
                )
                cond1_records.append({
                    "side": side,
                    "dimension": dim,
                    "trigger_kind": "refuted_conflict_pass",
                    "source_pass": wrong_pass,
                    "polarity": wrong_pol,
                    "structured_matched_passes": sp_w_m,
                    "evidence": c.get("evidence") or {},
                })

        for a in side_info.get("unilateral_alerts") or []:
            ct = str(a.get("claim_type") or "")
            sp = str(a.get("source_pass") or "ab")
            struct_a_passes = set(a.get("matched_diff_passes") or []) if "matched_diff_passes" in a else None
            if a.get("tech_status") == "refuted" and sp in ("ab", "ba", "both"):
                pol_map = {
                    "black_flash": "has_black_flash",
                    "letterbox": "has_letterbox",
                    "audio_silence": "is_silent",
                    "audio_noise": "has_noise",
                }
                cond1_records.append({
                    "side": side,
                    "dimension": ct,
                    "trigger_kind": "refuted_claim",
                    "source_pass": sp,
                    "polarity": pol_map.get(ct, ""),
                    "structured_matched_passes": struct_a_passes,
                    "evidence": a.get("evidence") or {},
                })
            elif a.get("flag") == "unverified_absence_after_tail_cut":
                cond1_records.append({
                    "side": side,
                    "dimension": "absence_claim",
                    "trigger_kind": "unverified_absence_after_tail_cut",
                    "source_pass": sp if sp in ("ab", "ba", "both") else "ab",
                    "polarity": "absence",
                    "structured_matched_passes": struct_a_passes,
                    "evidence": a.get("evidence") or {},
                })

    if not cond1_records:
        return out_comb

    win_side = _resolve_win_side(out_comb, id_a, id_b)
    all_cond1_dims = {str(r["dimension"]) for r in cond1_records if r.get("dimension")}
    triggers_fired: list[dict[str, Any]] = []
    seen_trig_keys: set[tuple[str, str, str]] = set()

    for rec in cond1_records:
        side = rec["side"]
        dim = rec["dimension"]
        sp = rec["source_pass"]
        pol = rec["polarity"]
        struct_passes = rec.get("structured_matched_passes")
        if dim not in _PILLAR_DIFF_PATTERNS:
            continue

        in_ab = False
        in_ba = False
        if sp in ("ab", "both"):
            in_ab = _claim_matches_side_diff(
                diff_reason_ab or "", side=side, pass_order="ab", dim=dim, polarity=pol, id_a=id_a, id_b=id_b
            ) or (struct_passes is not None and "ab" in struct_passes and bool((diff_reason_ab or "").strip()))
        if sp in ("ba", "both"):
            in_ba = _claim_matches_side_diff(
                diff_reason_ba or "", side=side, pass_order="ba", dim=dim, polarity=pol, id_a=id_a, id_b=id_b
            ) or (struct_passes is not None and "ba" in struct_passes and bool((diff_reason_ba or "").strip()))
        if not (in_ab or in_ba):
            continue

        rem_ab_txt = _strip_disputed_clauses(
            diff_reason_ab or "", all_cond1_dims, win_side=win_side, pass_order="ab", id_a=id_a, id_b=id_b
        )
        rem_ba_txt = _strip_disputed_clauses(
            diff_reason_ba or "", all_cond1_dims, win_side=win_side, pass_order="ba", id_a=id_a, id_b=id_b
        )
        pil_ab = _count_independent_pillars(rem_ab_txt, all_cond1_dims)
        pil_ba = _count_independent_pillars(rem_ba_txt, all_cond1_dims)

        affected_weak = False
        if in_ab and len(pil_ab) < 2:
            affected_weak = True
        if in_ba and len(pil_ba) < 2:
            affected_weak = True

        # Never downgrade when BOTH passes retain >= 2 independent undisputed pillars.
        if len(pil_ab) >= 2 and len(pil_ba) >= 2:
            affected_weak = False

        if affected_weak:
            tkey = (side, dim, rec["trigger_kind"])
            if tkey in seen_trig_keys:
                continue
            seen_trig_keys.add(tkey)
            triggers_fired.append({
                "side": side,
                "dimension": dim,
                "source_pass": sp,
                "polarity": pol,
                "trigger_kind": rec["trigger_kind"],
                "in_diff_reason_ab": in_ab,
                "in_diff_reason_ba": in_ba,
                "remaining_pillars_ab": pil_ab,
                "remaining_pillars_ba": pil_ba,
                "evidence": rec.get("evidence") or {},
            })

    if triggers_fired:
        w = out_comb.get("winner")
        out_comb["verdict"] = "decided_needs_fact_review"
        out_comb["confidence_band"] = "needs_fact_review"
        out_comb["tentative_winner"] = w
        out_comb["fact_review_required"] = True
        out_comb["reason"] = build_fact_review_reason(w, triggers_fired)
        fv["downgraded"] = True
        fv["downgrade_triggers"] = triggers_fired

    return out_comb


# ---------------------------------------------------------------------------
# Main Bidirectional Reconciler (Works for BOTH 5s and 2s PK!)
# ---------------------------------------------------------------------------

def _reconcile_one_side(
    *,
    side: str,
    id_a: str,
    id_b: str,
    window_sec: float,
    card_ab: dict[str, Any],
    card_ba: dict[str, Any],
    side_reason_ab: str,
    side_reason_ba: str,
    diff_reason_ab: str = "",
    diff_reason_ba: str = "",
    media: str | pathlib.Path | bytes | bytearray | None,
    audio_probe_media: str | pathlib.Path | bytes | bytearray | None = None,
    audio_observed: bool,
    enable_probes: bool,
    strip_layout: str = "auto",
    strip_has_pad: bool = False,
) -> dict[str, Any]:
    text_ab = _card_all_text(card_ab, side=side, id_a=id_a, id_b=id_b, pass_order="ab")
    text_ba = _card_all_text(card_ba, side=side, id_a=id_a, id_b=id_b, pass_order="ba")
    tip_ab = str((card_ab or {}).get("one_line_edit_tip") or "").strip()
    tip_ba = str((card_ba or {}).get("one_line_edit_tip") or "").strip()

    conflicts = _detect_side_conflicts(
        text_ab, text_ba, side=side, side_reason_ab=side_reason_ab, side_reason_ba=side_reason_ba
    )
    alerts = _extract_unilateral_defects(
        text_ab, text_ba, side=side, side_reason_ab=side_reason_ab, side_reason_ba=side_reason_ba
    )
    # Record swap-invariant structured diff_reason provenance on every alert & conflict
    for a in alerts:
        dim = str(a.get("claim_type") or "")
        pol = str(a.get("polarity") or "")
        sp = str(a.get("source_pass") or "ab")
        mdp: list[str] = []
        if sp in ("ab", "both") and _claim_matches_side_diff(
            diff_reason_ab, side=side, pass_order="ab", dim=dim, polarity=pol, id_a=id_a, id_b=id_b
        ):
            mdp.append("ab")
        if sp in ("ba", "both") and _claim_matches_side_diff(
            diff_reason_ba, side=side, pass_order="ba", dim=dim, polarity=pol, id_a=id_a, id_b=id_b
        ):
            mdp.append("ba")
        a["matched_diff_passes"] = mdp
        a["matched_in_diff_reason"] = bool(mdp)
    for c in conflicts:
        dim = str(c.get("dimension") or "")
        ab_m = _claim_matches_side_diff(
            diff_reason_ab, side=side, pass_order="ab", dim=dim, polarity=str(c.get("ab_polarity") or ""), id_a=id_a, id_b=id_b
        )
        ba_m = _claim_matches_side_diff(
            diff_reason_ba, side=side, pass_order="ba", dim=dim, polarity=str(c.get("ba_polarity") or ""), id_a=id_a, id_b=id_b
        )
        c["ab_matched_in_diff"] = ab_m
        c["ba_matched_in_diff"] = ba_m
        c["matched_diff_passes"] = [p for p, ok in (("ab", ab_m), ("ba", ba_m)) if ok]
        c["matched_in_diff_reason"] = bool(ab_m or ba_m)

    probes_cache: dict[str, dict[str, Any]] = {}
    tech_notes: list[str] = []
    needs_human_glance = False
    glance_timestamps: dict[str, Any] = {}

    def _get_probe(name: str, **kwargs: Any) -> dict[str, Any]:
        cache_key = name if not kwargs else f"{name}:{json.dumps(kwargs, sort_keys=True, ensure_ascii=False)}"
        if cache_key in probes_cache:
            return probes_cache[cache_key]
        if name == "audio_onset" and audio_probe_media == NATIVE_AUDIO_PROBE_FAILED:
            res = probe_audio_onset(NATIVE_AUDIO_PROBE_FAILED, window_sec=window_sec, **kwargs)
            probes_cache[cache_key] = res
            return res
        src_media = (audio_probe_media if audio_probe_media is not None else media) if name == "audio_onset" else media
        if not enable_probes or src_media is None:
            res = {"probe": name, "status": "inconclusive", "reason": "probe_skipped_no_media"}
        elif name == "black_flash":
            res = probe_black_flash(src_media, window_sec=window_sec)
        elif name == "letterbox":
            res = probe_letterbox(
                src_media, window_sec=window_sec, strip_layout=strip_layout, strip_has_pad=strip_has_pad
            )
        elif name == "shot_cuts":
            res = probe_shot_cuts(src_media, window_sec=window_sec, **kwargs)
        elif name == "audio_onset":
            res = probe_audio_onset(src_media, window_sec=window_sec, **kwargs)
        else:
            res = {"probe": name, "status": "inconclusive", "reason": "unknown_probe"}
        probes_cache[cache_key] = res
        return res

    # 1. Verify unilateral alerts with zero-API local probes
    for a in alerts:
        ct = a["claim_type"]
        if not enable_probes or (media is None and audio_probe_media is None):
            continue
        if ct == "black_flash":
            pr = _get_probe("black_flash")
            a["tech_status"] = pr["status"]
            if pr["status"] == "verified":
                ev = (pr["full_frame_flashes"] or pr["inset_flashes"] or [{}])[0]
                a["action"] = "promote_actionable"
                a["evidence"] = {
                    "probe": "black_flash",
                    "kind": "full_frame" if pr["full_frame_flashes"] else "inset",
                    "pts_s": ev.get("pts_s"),
                    "frame": ev.get("frame"),
                    "mean": ev.get("mean"),
                    "std": ev.get("std"),
                }
            elif pr["status"] == "refuted":
                a["action"] = "suppress_clause"
                a["evidence"] = {
                    "probe": "black_flash",
                    "dark_ui_detected": pr.get("dark_ui_detected", False),
                    "reason": pr.get("reason", ""),
                }
        elif ct == "letterbox":
            pr = _get_probe("letterbox")
            a["tech_status"] = pr["status"]
            a["evidence"] = {
                "probe": "letterbox",
                "coverage": pr.get("coverage"),
                "letterbox_frame_indices": pr.get("letterbox_frame_indices", []),
                "fullscreen_frame_indices": pr.get("fullscreen_frame_indices", []),
                "max_tb_ratio": pr.get("max_tb_ratio", 0.0),
            }
            if pr["status"] == "verified":
                a["action"] = "promote_actionable"
            elif pr["status"] == "refuted":
                a["action"] = "suppress_clause"
        elif ct == "audio_noise" and audio_observed:
            raw_claim = str(a.get("raw_quote") or a.get("raw_clause") or a.get("quote") or "")
            pr = _get_probe("audio_onset", claim_kind="transient", claim_text=raw_claim)
            a["tech_status"] = pr["status"]
            a["evidence"] = {
                "probe": "audio_onset",
                "has_audio_stream": pr.get("has_audio_stream", False),
                "transient_0_40ms": pr.get("transient_0_40ms", False),
                "rms_0_20ms": pr.get("rms_0_20ms", 0.0),
                "rms_20_40ms": pr.get("rms_20_40ms", 0.0),
                "median_rms": pr.get("median_rms", 0.0),
                "reason": pr.get("reason", ""),
                "error_category": pr.get("error_category", ""),
            }
            if pr["status"] == "verified":
                a["action"] = "promote_actionable"
            elif pr["status"] == "refuted":
                a["action"] = "suppress_clause"
        elif ct == "audio_silence" and audio_observed:
            raw_claim = str(a.get("raw_quote") or a.get("raw_clause") or a.get("quote") or "")
            pr = _get_probe("audio_onset", claim_kind="silence_vs_sound", claim_text=raw_claim)
            a["tech_status"] = pr["status"]
            a["evidence"] = {
                "probe": "audio_onset",
                "has_audio_stream": pr.get("has_audio_stream", False),
                "silent_lead_sec": pr.get("silent_lead_sec", 0.0),
                "claimed_silence_sec": pr.get("claimed_silence_sec"),
                "first_active_s": pr.get("first_active_s"),
                "median_rms": pr.get("median_rms", 0.0),
                "loud_accompaniment_masking": pr.get("loud_accompaniment_masking", False),
                "reason": pr.get("reason", ""),
                "error_category": pr.get("error_category", ""),
            }
            if pr["status"] == "verified":
                a["action"] = "promote_actionable"
            elif pr["status"] == "refuted":
                a["action"] = "suppress_clause"
        elif ct == "absence_claim":
            # Decouple UI display fallback quote from media probe: ALWAYS pass raw_quote/raw_clause
            # AND explicit `is_absence_claim=True` so tail-cut review NEVER depends on UI badge text!
            raw_claim = str(a.get("raw_quote") or a.get("raw_clause") or a.get("quote") or "")
            pr = _get_probe("shot_cuts", absence_claim_text=raw_claim, is_absence_claim=True)
            if pr.get("unverified_absence_after_tail_cut"):
                a["tech_status"] = "inconclusive"
                a["flag"] = "unverified_absence_after_tail_cut"
                a["needs_human_frame_glance"] = True
                a["action"] = "flag_tail_cut_review"
                tc = (pr.get("tail_cuts") or [{}])[0]
                a["evidence"] = {
                    "probe": "shot_cuts",
                    "cut_ts_s": tc.get("pts_s"),
                    "mad": tc.get("mad"),
                    "glance_timestamps_s": pr.get("glance_timestamps_s") or {},
                    "semantic_object_detected": False,
                    "honesty_note": pr.get("honesty_note", ""),
                }
                needs_human_glance = True
                glance_timestamps = dict(pr.get("glance_timestamps_s") or {})
            else:
                a["tech_status"] = "inconclusive"
                a["evidence"] = {
                    "probe": "shot_cuts",
                    "has_hard_cut": pr.get("has_hard_cut", False),
                    "tail_cuts": pr.get("tail_cuts", []),
                    "semantic_object_detected": False,
                }

    # 2. Adjudicate per-side bidirectional conflicts with zero-API local probes
    for c in conflicts:
        dim = c["dimension"]
        if not enable_probes or (media is None and audio_probe_media is None):
            continue
        if dim == "letterbox":
            pr = _get_probe("letterbox")
            c["evidence"] = {
                "probe": "letterbox",
                "coverage": pr.get("coverage"),
                "letterbox_frame_indices": pr.get("letterbox_frame_indices", []),
                "fullscreen_frame_indices": pr.get("fullscreen_frame_indices", []),
                "max_tb_ratio": pr.get("max_tb_ratio", 0.0),
            }
            if pr["status"] == "verified":
                c["tech_status"] = "verified"
                c["verified_pass"] = "ab" if c["ab_polarity"] == "has_letterbox" else "ba"
            elif pr["status"] == "refuted":
                c["tech_status"] = "verified"
                c["verified_pass"] = "ab" if c["ab_polarity"] == "no_letterbox" else "ba"
            else:
                c["tech_status"] = "inconclusive"
        elif dim == "black_flash":
            pr = _get_probe("black_flash")
            c["evidence"] = {
                "probe": "black_flash",
                "has_black_flash": pr.get("has_black_flash", False),
                "dark_ui_detected": pr.get("dark_ui_detected", False),
                "reason": pr.get("reason", ""),
            }
            if pr["status"] == "verified":
                c["tech_status"] = "verified"
                c["verified_pass"] = "ab" if c["ab_polarity"] == "has_black_flash" else "ba"
            elif pr["status"] == "refuted":
                c["tech_status"] = "verified"
                c["verified_pass"] = "ab" if c["ab_polarity"] == "no_black_flash" else "ba"
            else:
                c["tech_status"] = "inconclusive"
        elif dim == "shot_order":
            pr = _get_probe("shot_cuts")
            cuts = pr.get("cuts") or []
            c["tech_status"] = "inconclusive"
            if cuts:
                tc = max(cuts, key=lambda x: x["mad"])
                pre_ts = round(max(0.0, tc["pts_s"] - 0.133), 3)
                post_ts = round(min(window_sec, tc["pts_s"] + 0.267), 3)
                c["evidence"] = {
                    "probe": "shot_cuts",
                    "cut_locked": True,
                    "cut_ts_s": tc["pts_s"],
                    "mad": tc["mad"],
                    "glance_timestamps_s": {"pre_cut_ts_s": pre_ts, "cut_ts_s": tc["pts_s"], "post_cut_ts_s": post_ts},
                    "semantic_object_detected": False,
                }
                needs_human_glance = True
                if not glance_timestamps:
                    glance_timestamps = {"pre_cut_ts_s": pre_ts, "cut_ts_s": tc["pts_s"], "post_cut_ts_s": post_ts}
            else:
                c["evidence"] = {"probe": "shot_cuts", "cut_locked": False, "max_mad": pr.get("max_mad", 0.0)}
        elif dim == "audio_silence_vs_vocal":
            if audio_observed:
                pr = _get_probe("audio_onset", claim_kind="vocal_vs_instrumental")
                c["evidence"] = {
                    "probe": "audio_onset",
                    "has_audio_stream": pr.get("has_audio_stream", False),
                    "audio_state": pr.get("audio_state", "unknown"),
                    "median_rms": pr.get("median_rms", 0.0),
                    "loud_accompaniment_masking": pr.get("loud_accompaniment_masking", False),
                    "vocal_vs_instrumental_status": pr.get("vocal_vs_instrumental_status", "inconclusive"),
                    "honesty_note": pr.get("honesty_note", ""),
                }
                if pr.get("audio_state") in ("true_silence", "no_audio_stream"):
                    c["tech_status"] = "verified"
                    c["verified_pass"] = "ab" if c["ab_polarity"] == "no_vocal" else "ba"
                else:
                    c["tech_status"] = "inconclusive"
            else:
                c["tech_status"] = "inconclusive"
        elif dim == "static_vs_cut":
            pr = _get_probe("shot_cuts")
            c["evidence"] = {
                "probe": "shot_cuts",
                "has_hard_cut": pr.get("has_hard_cut", False),
                "cuts": pr.get("cuts", []),
                "max_mad": pr.get("max_mad", 0.0),
            }
            if pr["status"] == "verified":
                c["tech_status"] = "verified"
                c["verified_pass"] = "ab" if c["ab_polarity"] == "dynamic_cut" else "ba"
            elif pr["status"] == "refuted":
                c["tech_status"] = "verified"
                c["verified_pass"] = "ab" if c["ab_polarity"] == "static" else "ba"
            else:
                c["tech_status"] = "inconclusive"

    # 3. Bilateral blind-spot safety net (catch hidden flashes or partial letterbox when media is provided)
    if enable_probes and media is not None:
        has_bf_alert = any(a["claim_type"] in ("black_flash", "inset_black_flash", "full_black_flash") for a in alerts)
        if not has_bf_alert and window_sec >= 2.0:
            pr_bf = _get_probe("black_flash")
            if pr_bf.get("has_black_flash"):
                is_full = bool(pr_bf.get("full_frame_flashes"))
                ev = (pr_bf["full_frame_flashes"] or pr_bf["inset_flashes"])[0]
                ctype = "full_black_flash" if is_full else "inset_black_flash"
                alerts.append({
                    "side": side,
                    "claim_type": ctype,
                    "dimension": ctype,
                    "polarity": "has_black_flash",
                    "origin_field": "tech_probe",
                    "raw_clause": "",
                    "quote": f"本地像素探针检出 {ev['pts_s']:.3f}s {'全屏' if is_full else '小窗/局部'}闪黑（mean={ev['mean']}, std={ev['std']}）",
                    "source_pass": "tech_probe",
                    "tech_status": "verified",
                    "action": "promote_actionable",
                    "evidence": {
                        "probe": "black_flash",
                        "kind": "full_frame" if is_full else "inset",
                        "pts_s": ev.get("pts_s"),
                        "frame": ev.get("frame"),
                        "mean": ev.get("mean"),
                        "std": ev.get("std"),
                    },
                })

        has_lb_conflict = any(c["dimension"] == "letterbox" for c in conflicts)
        has_lb_alert = any(a["claim_type"] == "letterbox" for a in alerts)
        if not has_lb_conflict and not has_lb_alert:
            pr_lb = _get_probe("letterbox")
            if pr_lb.get("coverage") == "partial_frames":
                lb_idx = pr_lb.get("letterbox_frame_indices") or []
                n_f = pr_lb.get("frame_count") or 0
                if n_f >= 4 and lb_idx and max(lb_idx) <= n_f // 2:
                    tech_notes.append("partial_letterbox_0_1s")
                else:
                    tech_notes.append("partial_letterbox")
            elif pr_lb.get("coverage") == "full_duration":
                if _letterbox_polarity(text_ab) == "no_letterbox" and _letterbox_polarity(text_ba) == "no_letterbox":
                    tech_notes.append("full_letterbox_missed_by_both_passes")

    # 4. Clause-scoped targeted tip policy
    tip_policy, sanitized_tip = _build_side_tip_policy(
        tip_ab=tip_ab,
        tip_ba=tip_ba,
        unilateral_alerts=alerts,
        fact_conflicts=conflicts,
    )

    return {
        "side": side,
        "pass_observations": {
            "ab": dict(card_ab or {}),
            "ba": dict(card_ba or {}),
        },
        "edit_tips_by_pass": {
            "ab": tip_ab,
            "ba": tip_ba,
        },
        "unilateral_alerts": alerts,
        "fact_conflicts": conflicts,
        "tip_policy": tip_policy,
        "sanitized_primary_tip": sanitized_tip,
        "tech_notes": tech_notes,
        "needs_human_frame_glance": needs_human_glance,
        "glance_timestamps_s": glance_timestamps,
        "probes_executed": sorted(probes_cache.keys()),
    }


def reconcile_bidirectional_pk(
    *,
    window_sec: float,
    id_a: str = "A",
    id_b: str = "B",
    card_a_ab: dict[str, Any],
    card_a_ba: dict[str, Any],
    card_b_ab: dict[str, Any],
    card_b_ba: dict[str, Any],
    diff_reason_ab: str = "",
    diff_reason_ba: str = "",
    combined: dict[str, Any] | None = None,
    media_a: str | pathlib.Path | bytes | bytearray | None = None,
    media_b: str | pathlib.Path | bytes | bytearray | None = None,
    audio_probe_media_a: str | pathlib.Path | bytes | bytearray | None = None,
    audio_probe_media_b: str | pathlib.Path | bytes | bytearray | None = None,
    audio_observed_a: bool = True,
    audio_observed_b: bool = True,
    enable_probes: bool = True,
    strip_layout: str = "auto",
    strip_has_pad: bool = False,
) -> dict[str, Any]:
    """Full zero-API bidirectional observation combiner, physical probe verifier, and downgrade adjudicator."""
    reason_a_ab = _extract_side_attributed_clauses(diff_reason_ab, "A", id_a, id_b, pass_order="ab", default_to_self=False)
    reason_a_ba = _extract_side_attributed_clauses(diff_reason_ba, "A", id_a, id_b, pass_order="ba", default_to_self=False)
    reason_b_ab = _extract_side_attributed_clauses(diff_reason_ab, "B", id_a, id_b, pass_order="ab", default_to_self=False)
    reason_b_ba = _extract_side_attributed_clauses(diff_reason_ba, "B", id_a, id_b, pass_order="ba", default_to_self=False)

    res_a = _reconcile_one_side(
        side="A",
        id_a=id_a,
        id_b=id_b,
        window_sec=window_sec,
        card_ab=card_a_ab,
        card_ba=card_a_ba,
        side_reason_ab=reason_a_ab,
        side_reason_ba=reason_a_ba,
        diff_reason_ab=diff_reason_ab,
        diff_reason_ba=diff_reason_ba,
        media=media_a,
        audio_probe_media=audio_probe_media_a,
        audio_observed=audio_observed_a,
        enable_probes=enable_probes,
        strip_layout=strip_layout,
        strip_has_pad=strip_has_pad,
    )
    res_b = _reconcile_one_side(
        side="B",
        id_a=id_a,
        id_b=id_b,
        window_sec=window_sec,
        card_ab=card_b_ab,
        card_ba=card_b_ba,
        side_reason_ab=reason_b_ab,
        side_reason_ba=reason_b_ba,
        diff_reason_ab=diff_reason_ab,
        diff_reason_ba=diff_reason_ba,
        media=media_b,
        audio_probe_media=audio_probe_media_b,
        audio_observed=audio_observed_b,
        enable_probes=enable_probes,
        strip_layout=strip_layout,
        strip_has_pad=strip_has_pad,
    )

    any_conflict = bool(res_a["fact_conflicts"] or res_b["fact_conflicts"])
    any_glance = bool(res_a["needs_human_frame_glance"] or res_b["needs_human_frame_glance"])
    glance_map: dict[str, Any] = {}
    if res_a["glance_timestamps_s"]:
        glance_map["A"] = res_a["glance_timestamps_s"]
    if res_b["glance_timestamps_s"]:
        glance_map["B"] = res_b["glance_timestamps_s"]

    fact_verification: dict[str, Any] = {
        "schema": "shine-pk-fact-verify-v1",
        "window_sec": float(window_sec),
        "outbound_api_calls": 0,
        "audio_probe_sha256_a": compute_audio_probe_fingerprint(audio_probe_media_a),
        "audio_probe_sha256_b": compute_audio_probe_fingerprint(audio_probe_media_b),
        "fact_conflict_flagged": any_conflict,
        "needs_human_frame_glance": any_glance,
        "glance_timestamps_by_side": glance_map,
        "downgraded": False,
        "downgrade_triggers": [],
        "side_summary": {
            "A": {
                "unilateral_alerts": res_a["unilateral_alerts"],
                "fact_conflicts": res_a["fact_conflicts"],
                "tip_policy_status": res_a["tip_policy"]["status"],
                "tech_notes": res_a["tech_notes"],
                "probes_executed": res_a["probes_executed"],
            },
            "B": {
                "unilateral_alerts": res_b["unilateral_alerts"],
                "fact_conflicts": res_b["fact_conflicts"],
                "tip_policy_status": res_b["tip_policy"]["status"],
                "tech_notes": res_b["tech_notes"],
                "probes_executed": res_b["probes_executed"],
            },
        },
    }

    adj_comb = None
    if combined is not None:
        adj_comb = adjudicate_combined_verdict(
            combined,
            fact_verification,
            diff_reason_ab=diff_reason_ab,
            diff_reason_ba=diff_reason_ba,
            id_a=id_a,
            id_b=id_b,
        )

    return {
        "card_a_patch": {
            "pass_observations": res_a["pass_observations"],
            "edit_tips_by_pass": res_a["edit_tips_by_pass"],
            "unilateral_alerts": res_a["unilateral_alerts"],
            "fact_conflicts": res_a["fact_conflicts"],
            "tip_policy": res_a["tip_policy"],
            "tech_notes": res_a["tech_notes"],
        },
        "card_b_patch": {
            "pass_observations": res_b["pass_observations"],
            "edit_tips_by_pass": res_b["edit_tips_by_pass"],
            "unilateral_alerts": res_b["unilateral_alerts"],
            "fact_conflicts": res_b["fact_conflicts"],
            "tip_policy": res_b["tip_policy"],
            "tech_notes": res_b["tech_notes"],
        },
        "sanitized_tip_a": res_a["sanitized_primary_tip"],
        "sanitized_tip_b": res_b["sanitized_primary_tip"],
        "fact_verification": fact_verification,
        "combined": adj_comb,
    }


def apply_card_patch(card: dict[str, Any], patch: dict[str, Any], sanitized_tip: str) -> dict[str, Any]:
    """Apply lossless pass/alert/conflict/tip_policy fields onto a card dict without dropping legacy keys."""
    out = dict(card or {})
    out.update(patch)
    st = (patch.get("tip_policy") or {}).get("status")
    if st in ("partial_suppressed", "paused_fact_conflict"):
        out["one_line_edit_tip"] = sanitized_tip
    elif not out.get("one_line_edit_tip") and sanitized_tip:
        out["one_line_edit_tip"] = sanitized_tip
    return out
