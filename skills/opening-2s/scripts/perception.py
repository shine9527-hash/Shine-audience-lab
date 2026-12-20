"""Layer 1 Local Multimodal Event Perception for strict [0, 2.000s) openings (v0.7.0).

Pure Python stdlib + FFmpeg/ffprobe (zero third-party dependencies).
Bridges the sensory gap for vision-only multimodal APIs (e.g. Doubao / DeepSeek)
that cannot directly hear raw speech/BGM or measure sub-second visual stasis.

Strict temporal & isolation guarantees (P0-4):
  - All measurements are strictly clipped to [0, 2.000s): zero leakage beyond 2.000s.
  - Audio is decoded on a single 16 kHz mono timeline (32,000 samples = 20 x 100ms bins).
    Early-ending tracks are padded with true silence (-60.0 dBFS) AFTER the decoded
    samples — never carried forward from earlier bins.
  - Distinguishes: no_track, silent_in_window, ok_early_end, ok, and decode_error
    (decode errors are NEVER penalized as content defects).
  - Window-1 telemetry helpers strictly read frames[:8] and bins[:10] ([0, 1.000s)),
    and muted helpers strip ALL acoustic fields so second-1 blind seats & muted seats
    are physically isolated from future frames and sound cues.
"""
from __future__ import annotations

import array
import json
import math
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

FRAME_W = 64
FRAME_H = 36
FRAME_BYTES = FRAME_W * FRAME_H
AUDIO_SR = 16000
TARGET_SAMPLES_2S = 32000
TARGET_BYTES_2S = TARGET_SAMPLES_2S * 2
AUDIO_BIN_SAMPLES = 1600  # 100ms bins -> exactly 20 bins across [0, 2.0s)
SILENCE_FLOOR_DB = -60.0
AUDIBLE_THRESHOLD_DB = -38.0
STATIC_DELTA_THRESHOLD = 1.15
CUT_DELTA_THRESHOLD = 16.0
# v0.8.7 (C1): Relative spike threshold for `cut_overload` on [0, 2.0s) so steady handheld
# camera/talking-head motion (high baseline median delta) is not misclassified as rapid cuts.
CUT_SPIKE_MIN_DELTA = 30.0
CUT_SPIKE_MEDIAN_MULT = 2.5


def _find_bins() -> tuple[str, str]:
    ff = shutil.which("ffmpeg")
    fp = shutil.which("ffprobe")
    if not ff or not fp:
        raise ValueError("未找到 ffmpeg / ffprobe。")
    return ff, fp


def _extract_gray_frames_window(ff: str, video_path: Path, end_s: float = 2.0, max_frames: int = 16) -> list[bytes]:
    """Decode grayscale frames at 8 fps strictly inside [0, end_s) BEFORE fps resampling."""
    raw = subprocess.check_output(
        [
            ff, "-nostdin", "-hide_banner", "-v", "error",
            "-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,webm",
            "-i", str(video_path),
            "-map", "0:V:0", "-an", "-sn", "-dn",
            "-vf", (
                f"trim=start=0:end={end_s:.3f},select='lt(t\\,{end_s - 0.0001:.4f})',setpts=PTS-STARTPTS,"
                f"fps=8,scale={FRAME_W}:{FRAME_H}:flags=area,format=gray"
            ),
            "-frames:v", str(max_frames),
            "-f", "rawvideo", "pipe:1",
        ],
        timeout=30,
    )
    count = len(raw) // FRAME_BYTES
    return [raw[i * FRAME_BYTES : (i + 1) * FRAME_BYTES] for i in range(count)]


def _extract_16_gray_frames(ff: str, video_path: Path) -> list[bytes]:
    """Decode up to 16 grayscale frames at 8 fps strictly inside [0, 2.000s)."""
    return _extract_gray_frames_window(ff, video_path, end_s=2.0, max_frames=16)


def _extract_audio_pcm_window(ff: str, fp: str, video_path: Path, end_s: float = 2.0) -> tuple[bytes, int, str]:
    """Decode strict [0, end_s) mono 16kHz s16le PCM, trimming BEFORE resampling (P0-4 causal isolation)."""
    target_samples = int(round(end_s * AUDIO_SR))
    target_bytes = target_samples * 2
    try:
        info = json.loads(
            subprocess.check_output(
                [
                    fp, "-v", "error",
                    "-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,webm",
                    "-show_entries", "stream=index,codec_type", "-of", "json", str(video_path),
                ],
                text=True,
                timeout=20,
            )
        )
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return b"", 0, "decode_error"

    audios = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    if not audios:
        return b"\x00" * target_bytes, 0, "no_track"

    a_idx = audios[0]["index"]
    af = f"atrim=start=0:end={end_s:.3f},aresample={AUDIO_SR}:first_pts=0,atrim=end_sample={target_samples},asetpts=PTS-STARTPTS"
    try:
        raw = subprocess.check_output(
            [
                ff, "-nostdin", "-hide_banner", "-v", "error",
                "-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,webm",
                "-i", str(video_path),
                "-map", f"0:{a_idx}", "-vn",
                "-af", af,
                "-ac", "1", "-ar", str(AUDIO_SR), "-f", "s16le", "pipe:1",
            ],
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return b"", 0, "decode_error"

    raw = raw[:target_bytes]
    raw_even = raw[: (len(raw) // 2) * 2]
    raw_samples = len(raw_even) // 2
    padded = raw_even.ljust(target_bytes, b"\x00")
    if raw_samples == 0:
        return padded, 0, "silent_in_window"
    return padded, raw_samples, "decoded"


def _extract_audio_pcm_2s(ff: str, fp: str, video_path: Path) -> tuple[bytes, int, str]:
    """Decode strict [0, 2.000s) mono 16kHz s16le PCM.

    Returns (padded_64000_bytes, raw_decoded_samples_before_pad, status_hint).
    """
    return _extract_audio_pcm_window(ff, fp, video_path, end_s=2.0)


def _analyze_visual(frames: list[bytes]) -> dict:
    if not frames:
        return {
            "frame_count": 0,
            "first_frame_luma": 0.0,
            "first_frame_contrast": 0.0,
            "center_edge_density": 0.0,
            "s05_motion_mean": 0.0,
            "s1_motion_mean": 0.0,
            "s2_motion_mean": 0.0,
            "second_beat_ratio": 1.0,
            "max_static_run_ms_s1": 1000,
            "max_static_run_ms": 2000,
            "static_ratio_s1": 1.0,
            "static_ratio": 1.0,
            "shot_cuts_in_s05": 0,
            "shot_cuts_in_s1": 0,
            "shot_cuts_in_2s": 0,
            "first_cut_ms_s05": None,
            "first_cut_ms_s1": None,
            "first_cut_ms": None,
            "dark_opening": True,
            "static_trap": True,
            "cut_overload": False,
            "motion_curve_8fps": [],
        }

    f0 = frames[0]
    luma0 = sum(f0) / FRAME_BYTES
    var0 = sum((p - luma0) ** 2 for p in f0) / FRAME_BYTES
    contrast0 = math.sqrt(var0)

    center_edges = 0
    center_n = 0
    for y in range(6, FRAME_H - 6):
        row_off = y * FRAME_W
        for x in range(8, FRAME_W - 8):
            center_edges += abs(f0[row_off + x] - f0[row_off + x - 1])
            center_n += 1
    center_edge_density = center_edges / max(1, center_n)

    deltas: list[float] = []
    for i in range(1, len(frames)):
        prev, curr = frames[i - 1], frames[i]
        d = sum(abs(a - b) for a, b in zip(prev, curr)) / FRAME_BYTES
        deltas.append(round(d, 3))

    # 8 fps -> deltas[0..2] strictly belong to [0, 0.5s), deltas[0..6] to [0, 1.0s), deltas[7..14] to [1.0, 2.0s)
    s05_d = deltas[:3] or [0.0]
    s1_d = deltas[:7] or [0.0]
    s2_d = deltas[7:] or [0.0]
    s05_mean = sum(s05_d) / len(s05_d)
    s1_mean = sum(s1_d) / len(s1_d)
    s2_mean = sum(s2_d) / len(s2_d)
    second_beat_ratio = s2_mean / (s1_mean + 0.5)

    def _run_stats(seq: list[float]) -> tuple[int, float, list[int]]:
        longest = cur = steps = 0
        cuts_list: list[int] = []
        for idx, d in enumerate(seq):
            if d < STATIC_DELTA_THRESHOLD:
                cur += 1
                steps += 1
                if cur > longest:
                    longest = cur
            else:
                cur = 0
            if d >= CUT_DELTA_THRESHOLD:
                cuts_list.append(int(round((idx + 1) * 125)))
        return longest * 125, steps / max(1, len(seq)), cuts_list

    _, _, cuts_s05 = _run_stats(deltas[:3])
    max_stat_s1, stat_r_s1, cuts_s1 = _run_stats(deltas[:7])
    max_static_run_ms, static_ratio, cuts = _run_stats(deltas)
    med_delta_2s = statistics.median(deltas) if deltas else 0.0
    spike_thr_2s = max(CUT_SPIKE_MIN_DELTA, CUT_SPIKE_MEDIAN_MULT * med_delta_2s)
    hard_cut_spikes_2s = sum(1 for d in deltas if d >= spike_thr_2s)

    return {
        "frame_count": len(frames),
        "first_frame_luma": round(luma0, 2),
        "first_frame_contrast": round(contrast0, 2),
        "center_edge_density": round(center_edge_density, 2),
        "s05_motion_mean": round(s05_mean, 3),
        "s1_motion_mean": round(s1_mean, 3),
        "s2_motion_mean": round(s2_mean, 3),
        "second_beat_ratio": round(second_beat_ratio, 3),
        "max_static_run_ms_s1": max_stat_s1,
        "max_static_run_ms": max_static_run_ms,
        "static_ratio_s1": round(stat_r_s1, 3),
        "static_ratio": round(static_ratio, 3),
        "shot_cuts_in_s05": len(cuts_s05),
        "shot_cuts_in_s1": len(cuts_s1),
        "shot_cuts_in_2s": len(cuts),
        "first_cut_ms_s05": cuts_s05[0] if cuts_s05 else None,
        "first_cut_ms_s1": cuts_s1[0] if cuts_s1 else None,
        "first_cut_ms": cuts[0] if cuts else None,
        "dark_opening": luma0 < 36.0 or contrast0 < 20.0,
        "static_trap": max_static_run_ms >= 750 or (s1_mean < 1.0 and s2_mean < 1.2),
        "cut_overload": hard_cut_spikes_2s >= 4,
        "hard_cut_spikes_2s": hard_cut_spikes_2s,
        "cut_spike_threshold_2s": round(spike_thr_2s, 2),
        "motion_curve_8fps": deltas,
    }


def _analyze_audio(padded_pcm: bytes, raw_samples: int, status_hint: str) -> dict:
    if status_hint == "decode_error":
        return {
            "audio_status": "decode_error",
            "has_audio_in_window": False,
            "has_audible_signal": False,
            "raw_decoded_ms": 0,
            "audio_onset_ms": None,
            "audio_onset_bin_ms": None,
            "dead_air_opening": False,
            "weak_audio_opening": False,
            "audio_onset_le_300ms": False,
            "silence_ratio_s05": None,
            "silence_ratio_s1": None,
            "silence_ratio_s2": None,
            "mean_dbfs_s05": None,
            "mean_dbfs_s1": None,
            "mean_dbfs_s2": None,
            "audio_surge_db": 0.0,
            "audio_dynamic_range_db": 0.0,
            "zcr_speech_hint": 0.0,
            "energy_curve_100ms_dbfs": [],
        }

    # Always 20 x 100ms bins on the fixed [0, 2.000s) 16 kHz timeline
    pcm_fixed = (padded_pcm[:TARGET_BYTES_2S]).ljust(TARGET_BYTES_2S, b"\x00")
    samples = array.array("h")
    samples.frombytes(pcm_fixed)
    if sys.byteorder != "little":
        samples.byteswap()

    bins_db: list[float] = []
    bins_zcr: list[float] = []
    for bin_idx in range(20):
        off = bin_idx * AUDIO_BIN_SAMPLES
        chunk = samples[off : off + AUDIO_BIN_SAMPLES]
        msq = sum(v * v for v in chunk) / AUDIO_BIN_SAMPLES
        if msq <= 1e-9:
            db = SILENCE_FLOOR_DB
        else:
            db = max(SILENCE_FLOOR_DB, 10.0 * math.log10(msq / (32768.0 ** 2)))
        bins_db.append(round(db, 1))

        zc = 0
        prev = chunk[0]
        for v in chunk[1:]:
            if (prev < 0 <= v) or (prev >= 0 > v):
                zc += 1
            prev = v
        bins_zcr.append(zc / max(1, AUDIO_BIN_SAMPLES - 1))

    has_audible = any(db > -55.0 for db in bins_db)
    onset_idx = next((i for i, db in enumerate(bins_db) if db >= AUDIBLE_THRESHOLD_DB), None)
    onset_ms = onset_idx * 100 if onset_idx is not None else None
    onset_bin = [onset_ms, onset_ms + 100] if onset_ms is not None else None

    if status_hint == "no_track":
        audio_status = "no_track"
    elif status_hint == "silent_in_window" or not has_audible:
        audio_status = "silent_in_window"
    elif raw_samples < 31200:
        audio_status = "ok_early_end"
    else:
        audio_status = "ok"

    s05 = bins_db[:5]
    s1 = bins_db[:10]
    s2 = bins_db[10:20]
    sil_s05 = sum(1 for db in s05 if db < AUDIBLE_THRESHOLD_DB) / 5.0
    sil_s1 = sum(1 for db in s1 if db < AUDIBLE_THRESHOLD_DB) / 10.0
    sil_s2 = sum(1 for db in s2 if db < AUDIBLE_THRESHOLD_DB) / 10.0
    mean_s05 = sum(s05) / 5.0
    mean_s1 = sum(s1) / 10.0
    mean_s2 = sum(s2) / 10.0

    early = bins_db[:5]
    mid = bins_db[5:15]
    surge_db = max(mid) - (sum(early) / 5.0)
    dyn_range = max(bins_db) - min(bins_db)

    audible_zcr = [z for db, z in zip(bins_db, bins_zcr) if db >= AUDIBLE_THRESHOLD_DB]
    mean_zcr = sum(audible_zcr) / len(audible_zcr) if audible_zcr else 0.0

    return {
        "audio_status": audio_status,
        "has_audio_in_window": raw_samples > 0,
        "has_audible_signal": has_audible,
        "raw_decoded_ms": int(round(raw_samples * 1000.0 / AUDIO_SR)),
        "audio_onset_ms": onset_ms,
        "audio_onset_bin_ms": onset_bin,
        "dead_air_opening": (onset_ms is None) or (onset_ms >= 350),
        "weak_audio_opening": (mean_s1 < -23.0) or (sil_s1 >= 0.10),
        "audio_onset_le_300ms": (onset_ms is not None) and (onset_ms <= 300),
        "silence_ratio_s05": round(sil_s05, 3),
        "silence_ratio_s1": round(sil_s1, 3),
        "silence_ratio_s2": round(sil_s2, 3),
        "mean_dbfs_s05": round(mean_s05, 1),
        "mean_dbfs_s1": round(mean_s1, 1),
        "mean_dbfs_s2": round(mean_s2, 1),
        "audio_surge_db": round(surge_db, 1),
        "audio_dynamic_range_db": round(dyn_range, 1),
        "zcr_speech_hint": round(mean_zcr, 4),
        "energy_curve_100ms_dbfs": bins_db,
    }


def extract_window_perception(video_path: Path, end_s: float = 1.0) -> dict:
    """Extract strictly causal [0, end_s) Layer-1 perception (zero access to samples >= end_s, P0-4)."""
    video_path = Path(video_path).resolve(strict=True)
    ff, fp = _find_bins()
    end_s = 0.5 if end_s <= 0.6 else 1.0
    max_frames = 4 if end_s <= 0.6 else 8
    frames = _extract_gray_frames_window(ff, video_path, end_s=end_s, max_frames=max_frames)
    win_pcm, raw_samples, status_hint = _extract_audio_pcm_window(ff, fp, video_path, end_s=end_s)
    padded_2s = win_pcm.ljust(TARGET_BYTES_2S, b"\x00")
    visual = _analyze_visual(frames)
    audio = _analyze_audio(padded_2s, raw_samples, status_hint)
    return {
        "schema": "perception-l1-v2-window",
        "window_s": [0.0, end_s],
        "visual": visual,
        "audio": audio,
        "event_flags": [],
    }


def extract_opening_perception(video_path: Path) -> dict:
    """Extract strict [0, 2.000s) Layer-1 audio-visual micro-events."""
    video_path = Path(video_path).resolve(strict=True)
    ff, fp = _find_bins()
    frames = _extract_16_gray_frames(ff, video_path)
    padded_pcm, raw_samples, status_hint = _extract_audio_pcm_2s(ff, fp, video_path)
    visual = _analyze_visual(frames)
    audio = _analyze_audio(padded_pcm, raw_samples, status_hint)

    flags: list[str] = []
    if audio["audio_status"] == "decode_error":
        flags.append("音频轨道解码失败（无法测量，不计入内容缺陷罚分）")
    elif audio["audio_status"] == "ok_early_end":
        flags.append(f"音轨在约 {audio['raw_decoded_ms']}ms 提前结束，余下时段按静音补齐")
        if audio["dead_air_opening"]:
            flags.append(f"起声位于 {audio['audio_onset_ms']}–{audio['audio_onset_ms']+100}ms 区间（前段存在无声空窗）")
        elif audio["weak_audio_opening"]:
            flags.append(f"第 1 秒声压偏弱（均响 {audio['mean_dbfs_s1']:.1f} dBFS）")
    elif audio["dead_air_opening"]:
        if audio["audio_onset_ms"] is None:
            flags.append("前 2 秒未检出明显有声信号（静音或极轻开场）")
        else:
            flags.append(f"起声位于 {audio['audio_onset_ms']}–{audio['audio_onset_ms']+100}ms 区间（前段存在无声空窗）")
    elif audio.get("weak_audio_opening"):
        flags.append(
            f"第 1 秒声压偏弱或有静音空档（均响 {audio['mean_dbfs_s1']:.1f} dBFS，"
            f"静音占比 {int(round(audio['silence_ratio_s1']*100))}%）"
        )

    if visual["dark_opening"]:
        flags.append(
            f"首帧偏暗或对比偏低（亮度 {visual['first_frame_luma']:.0f}/255，对比度 {visual['first_frame_contrast']:.0f}）"
        )
    if visual["static_trap"]:
        flags.append(
            f"存在连续静态停滞段（约 {visual['max_static_run_ms']}ms，静态占比 {int(round(visual['static_ratio']*100))}%）"
        )
    if visual.get("cut_overload"):
        flags.append(
            f"前 2 秒疑似切镜/剧烈画面跃迁过密（{visual['shot_cuts_in_2s']} 次；闪光或快摇亦可能触发）"
        )
    elif visual["shot_cuts_in_2s"] >= 1:
        flags.append(
            f"前 2 秒内检出 {visual['shot_cuts_in_2s']} 次疑似镜头切换/剧烈跃迁（首次约 {visual['first_cut_ms']}ms）"
        )
    if visual["second_beat_ratio"] >= 1.35 and visual["s2_motion_mean"] >= 2.0:
        flags.append(f"第 2 秒画面变化加速（第 2 秒均动静为第 1 秒的 {visual['second_beat_ratio']:.2f} 倍）")
    elif visual["s1_motion_mean"] < 1.5 and visual["s2_motion_mean"] < 1.5:
        flags.append("第 1 秒与第 2 秒整体画面变化均偏平缓")
    if audio["audio_status"] not in ("decode_error", "no_track", "silent_in_window") and audio["audio_surge_db"] >= 8.0:
        flags.append(f"0.5–1.5s 声压明显起势（+{audio['audio_surge_db']:.1f} dB）")

    return {
        "schema": "perception-l1-v2",
        "window_s": [0.0, 2.0],
        "visual": visual,
        "audio": audio,
        "event_flags": flags,
    }


def _onset_interval_text(a: dict, max_ms: int = 2000) -> str:
    if a.get("audio_status") == "decode_error":
        return "无法测量"
    ms = a.get("audio_onset_ms")
    if ms is None or ms >= max_ms:
        return "该窗内无明显声响"
    return f"约 {ms}–{ms + 100}ms 区间"


def format_sensory_brief(perception: dict) -> str:
    """Format full [0, 2.000s) factual L1 sensory event telemetry for Window-2 / Director."""
    v = perception["visual"]
    a = perception["audio"]
    lines = [
        "【Layer-1 本机客观视听事件探针（严格截断 [0, 2.000s)，100ms 能量格 / 8fps 灰度采样）】",
    ]
    if a.get("audio_status") == "decode_error":
        lines.append("- 音频时序：解码失败，无法测量（不作内容缺陷推断）")
    else:
        lines.append(
            f"- 音频时序（100ms 格）：起声={_onset_interval_text(a, 2000)}，"
            f"第1秒静音占比={int(round((a['silence_ratio_s1'] or 0)*100))}%，"
            f"第2秒静音占比={int(round((a['silence_ratio_s2'] or 0)*100))}%，"
            f"第1/2秒均响={a['mean_dbfs_s1']} / {a['mean_dbfs_s2']} dBFS，"
            f"0.5–1.5s声压起势={a['audio_surge_db']:+.1f} dB，动态范围={a['audio_dynamic_range_db']:.1f} dB"
        )
    lines.append(
        f"- 视觉节奏（8fps）：首帧亮度={v['first_frame_luma']:.1f}/255，首帧对比度={v['first_frame_contrast']:.1f}，"
        f"第1秒均动静={v['s1_motion_mean']:.2f}，第2秒均动静={v['s2_motion_mean']:.2f}（跃迁比={v['second_beat_ratio']:.2f}），"
        f"最长连续静态约={v['max_static_run_ms']}ms，疑似切换/剧烈跃迁={v['shot_cuts_in_2s']}次"
        + (f"（首次约 {v['first_cut_ms']}ms）" if v["first_cut_ms"] is not None else "")
    )
    if perception.get("event_flags"):
        lines.append("- 检出提示：" + "；".join(perception["event_flags"]))
    return "\n".join(lines)


def format_sensory_brief_window1(
    perception: dict, *, include_audio: bool = True, early_glance: bool = False
) -> str:
    """Strictly [0, 1.000s) (or [0, 0.500s) when early_glance=True) L1 telemetry (ZERO future data!)."""
    v = perception["visual"]
    a = perception["audio"]
    if early_glance:
        lines = [
            "【Layer-1 首眼客观探针（严格截断 [0, 0.500s)，不含任何 0.5 秒后数据）】",
            f"- 视觉节奏（8fps，仅 [0,0.5s)）：首帧亮度={v['first_frame_luma']:.1f}/255，"
            f"首帧对比度={v['first_frame_contrast']:.1f}，前半秒均动静={v.get('s05_motion_mean', 0.0):.2f}，"
            f"疑似切换/剧烈跃迁={v.get('shot_cuts_in_s05', 0)}次"
            + (f"（首次约 {v['first_cut_ms_s05']}ms）" if v.get("first_cut_ms_s05") is not None else ""),
        ]
        if include_audio:
            if a.get("audio_status") == "decode_error":
                lines.append("- 音频状态：解码失败，无法测量")
            else:
                lines.append(
                    f"- 音频状态（100ms 格，仅 [0,0.5s)）：起声={_onset_interval_text(a, 500)}，"
                    f"300ms内起声={'是' if a.get('audio_onset_le_300ms') else '否'}，"
                    f"前半秒静音占比={int(round((a.get('silence_ratio_s05') or 0)*100))}%，"
                    f"前半秒均响={a.get('mean_dbfs_s05')} dBFS"
                )
        else:
            lines.append("- 感官状态：静音模式（你处于通勤/办公环境，完全听不到任何声音，仅凭画面与屏内字幕判断）。")
        return "\n".join(lines)
    lines = [
        "【Layer-1 第 1 秒客观探针（严格截断 [0, 1.000s)，不含任何第 2 秒数据）】",
        f"- 视觉节奏（8fps，仅 [0,1s)）：首帧亮度={v['first_frame_luma']:.1f}/255，"
        f"首帧对比度={v['first_frame_contrast']:.1f}，第1秒均动静={v['s1_motion_mean']:.2f}，"
        f"第1秒最长连续静态约={v['max_static_run_ms_s1']}ms，疑似切换/剧烈跃迁={v['shot_cuts_in_s1']}次"
        + (f"（首次约 {v['first_cut_ms_s1']}ms）" if v["first_cut_ms_s1"] is not None else ""),
    ]
    if include_audio:
        if a.get("audio_status") == "decode_error":
            lines.append("- 音频状态：解码失败，无法测量")
        else:
            lines.append(
                f"- 音频状态（100ms 格，仅 [0,1s)）：起声={_onset_interval_text(a, 1000)}，"
                f"第1秒静音占比={int(round((a['silence_ratio_s1'] or 0)*100))}%，"
                f"第1秒均响={a['mean_dbfs_s1']} dBFS"
            )
    else:
        lines.append("- 感官状态：静音模式（你处于通勤/办公环境，完全听不到任何声音，仅凭画面与屏内字幕判断）。")
    return "\n".join(lines)
