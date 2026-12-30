"""Regression tests for Shine-audience-lab v2.2.1-RC1 (Zero-API Bidirectional Fact Verification).

100% offline, self-contained, zero API keys, zero private media:
Generates pixel-exact synthetic equivalent clips/strips/audio via pure Python + local FFmpeg,
and validates all 14 regression scenarios (R01..R14), first-watch prompt isolation,
5-point pipeline wiring, cache swap symmetry, and room.html JS syntax/rendering logic.
"""
from __future__ import annotations

import array
import json
import math
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import wave

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent_bridge  # noqa: E402
from personal import loop_memory, mm_engine, pk_fact_verify as fv  # noqa: E402


def _ffmpeg_ok() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _encode_gray_video(
    out_path: pathlib.Path,
    frames: list[bytes],
    *,
    w: int,
    h: int,
    fps: int = 15,
    audio_wav: pathlib.Path | None = None,
) -> pathlib.Path:
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{w}x{h}", "-r", str(fps),
        "-i", "pipe:0",
    ]
    if audio_wav is not None:
        cmd += ["-i", str(audio_wav), "-c:a", "aac", "-shortest"]
    cmd += [
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16", "-pix_fmt", "yuv420p",
        str(out_path),
    ]
    proc = subprocess.run(cmd, input=b"".join(frames), capture_output=True, check=True, timeout=30)
    assert proc.returncode == 0
    return out_path


def _encode_gray_jpg(out_path: pathlib.Path, raw_gray: bytes, *, w: int, h: int) -> pathlib.Path:
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{w}x{h}", "-i", "pipe:0",
        "-frames:v", "1", "-q:v", "3", str(out_path),
    ]
    subprocess.run(cmd, input=raw_gray, capture_output=True, check=True, timeout=20)
    return out_path


def _write_wav(out_path: pathlib.Path, samples: list[int], sr: int = 16000) -> pathlib.Path:
    arr = array.array("h", [max(-32767, min(32767, int(v))) for v in samples])
    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(arr.tobytes())
    return out_path


def _make_textured_frame(w: int, h: int, *, base: int = 200, seed: int = 0) -> bytearray:
    buf = bytearray(w * h)
    for y in range(h):
        row_off = y * w
        for x in range(w):
            # Crisp grid/checker texture
            v = base + (((x + seed) // 8 + (y // 8)) % 2) * 28 - 14
            if x % 24 == 0 or y % 24 == 0:
                v -= 24
            buf[row_off + x] = max(0, min(255, v))
    return buf


def _paint_rect(
    buf: bytearray,
    w: int,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    *,
    flat_val: int | None = None,
    seed: int = 0,
) -> None:
    for y in range(y0, y1):
        row_off = y * w
        for x in range(x0, x1):
            if flat_val is not None:
                buf[row_off + x] = flat_val
            else:
                # High-contrast textured inset (std ~ 75)
                v = 40 if (((x + seed) // 6 + (y // 6)) % 2 == 0) else 195
                buf[row_off + x] = v


@unittest.skipUnless(_ffmpeg_ok(), "ffmpeg/ffprobe required for synthetic media probe tests")
class TestV221BidirectionalFactVerify(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._td = tempfile.TemporaryDirectory(prefix="shine_v221_test_")
        cls.tdp = pathlib.Path(cls._td.name)

        # 1. Synthetic 5s video with inset flat-dark flash at frame 72 (4.800s) -> R01/R02/R04
        w5, h5 = 240, 320
        rx0, ry0, rx1, ry1 = 110, 36, 192, 74  # ~34% W x 12% H inset on bright canvas
        frames_flash: list[bytes] = []
        frames_clean: list[bytes] = []
        for idx in range(75):
            base_fr = _make_textured_frame(w5, h5, base=210, seed=idx % 4)
            fr_clean = bytearray(base_fr)
            fr_flash = bytearray(base_fr)
            if idx <= 72:
                _paint_rect(fr_clean, w5, rx0, ry0, rx1, ry1, flat_val=None, seed=idx * 3)
                if idx == 72:
                    _paint_rect(fr_flash, w5, rx0, ry0, rx1, ry1, flat_val=22)
                else:
                    _paint_rect(fr_flash, w5, rx0, ry0, rx1, ry1, flat_val=None, seed=idx * 3)
            frames_clean.append(bytes(fr_clean))
            frames_flash.append(bytes(fr_flash))

        # Subtle onset blip audio (0-20ms transient, then quiet, then active voice) for R04
        blip_samples: list[int] = []
        for i in range(16000 * 5):
            t = i / 16000.0
            if t < 0.02:
                blip_samples.append(int(45 * math.sin(2 * math.pi * 600 * t)))
            elif t < 0.12:
                blip_samples.append(0)
            else:
                blip_samples.append(int(1200 * math.sin(2 * math.pi * 320 * t)))
        cls.wav_blip = _write_wav(cls.tdp / "synth_blip.wav", blip_samples)
        cls.clip_inset_flash = _encode_gray_video(
            cls.tdp / "synth_inset_flash_5s.mp4", frames_flash, w=w5, h=h5, fps=15, audio_wav=cls.wav_blip
        )
        cls.clip_clean_5s = _encode_gray_video(
            cls.tdp / "synth_clean_5s.mp4", frames_clean, w=w5, h=h5, fps=15
        )

        # 2. Synthetic 5s dark-mode UI video (mean ~ 38, std ~ 36, ZERO black flashes) -> R03
        frames_dark_ui: list[bytes] = []
        for idx in range(75):
            fr = bytearray([18] * (w5 * h5))
            # Phone frame + glowing headline + animated bright UI cards across entire 0-5s
            _paint_rect(fr, w5, 36, 28, 204, 290, flat_val=28)
            _paint_rect(fr, w5, 52, 60, 188, 92, flat_val=220)
            bar_y = 120 + (idx % 12) * 6
            _paint_rect(fr, w5, 56, bar_y, 184, bar_y + 22, flat_val=190)
            _paint_rect(fr, w5, 56, 224, 184, 250, flat_val=175)
            frames_dark_ui.append(bytes(fr))
        cls.clip_dark_ui = _encode_gray_video(
            cls.tdp / "synth_dark_ui_5s.mp4", frames_dark_ui, w=w5, h=h5, fps=15
        )

        # 3. Synthetic 6-frame horizontal contact strip (1440x480): frames 1-3 have 60px top/bot bars, 4-6 fullscreen -> R07/R08
        sw_lb, sh_lb = 1440, 480
        tile_w = sw_lb // 6
        strip = bytearray(sw_lb * sh_lb)
        for ti in range(6):
            tx0, tx1 = ti * tile_w, (ti + 1) * tile_w
            for y in range(sh_lb):
                is_bar = (ti < 3) and (y < 60 or y >= sh_lb - 60)
                row_off = y * sw_lb
                for x in range(tx0, tx1):
                    strip[row_off + x] = 0 if is_bar else (150 + (((x + y) // 10) % 2) * 60)
        cls.strip_partial_lb = _encode_gray_jpg(cls.tdp / "synth_partial_lb.jpg", bytes(strip), w=sw_lb, h=sh_lb)

        # 4. Synthetic 2s hard-cut at frame 21 (1.400s) -> R10
        w2, h2 = 160, 284
        frames_1400: list[bytes] = []
        for idx in range(30):
            if idx < 21:
                fr = _make_textured_frame(w2, h2, base=55, seed=idx % 2)
            else:
                fr = _make_textured_frame(w2, h2, base=210, seed=idx % 2)
            frames_1400.append(bytes(fr))
        cls.clip_cut_1400 = _encode_gray_video(cls.tdp / "synth_cut_1400.mp4", frames_1400, w=w2, h=h2, fps=15)

        # 5. Synthetic 2s tail hard-cut at frame 24 (1.600s) -> R11/R12
        frames_1600: list[bytes] = []
        for idx in range(30):
            if idx < 24:
                fr = _make_textured_frame(w2, h2, base=70, seed=0)
            else:
                fr = _make_textured_frame(w2, h2, base=215, seed=4)
            frames_1600.append(bytes(fr))
        cls.clip_cut_1600 = _encode_gray_video(cls.tdp / "synth_cut_1600.mp4", frames_1600, w=w2, h=h2, fps=15)

        # 6. Synthetic loud accompaniment wav (median RMS ~ 12000 > 3000) -> R09
        loud_samples = [
            int(17000 * math.sin(2 * math.pi * 220 * (i / 16000.0)))
            for i in range(16000 * 2)
        ]
        cls.wav_loud_bgm = _write_wav(cls.tdp / "synth_loud_bgm.wav", loud_samples)

        # 7. Synthetic delayed-onset wav (1.0s silence + 1.0s active voice)
        delay_samples = [0] * 16000 + [
            int(2200 * math.sin(2 * math.pi * 380 * (i / 16000.0))) for i in range(16000)
        ]
        cls.wav_delayed_onset = _write_wav(cls.tdp / "synth_delayed_onset.wav", delay_samples)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._td.cleanup()

    # ------------------------------------------------------------------
    # R01 - R06: 5-Second Production Cases (Unilateral Loss, Dark UI, Blind Spot, Clean Control)
    # ------------------------------------------------------------------

    def test_r01_reverse_unilateral_inset_black_flash_preserved_and_verified(self):
        """R01: Reverse-pass unilateral inset black-flash tip MUST NOT be dropped; probe verifies @ 4.800s; winner stays decided."""
        man_a = {"opening_sha16": "a" * 16, "source_has_audio_5s": True, "clip_5s_path": str(self.clip_inset_flash)}
        man_b = {"opening_sha16": "b" * 16, "source_has_audio_5s": True, "clip_5s_path": str(self.clip_clean_5s)}
        out = agent_bridge.combine_agent_pk_5s(
            a_id="cand_a",
            b_id="cand_b",
            a_manifest=man_a,
            b_manifest=man_b,
            fwd_eval={
                "p_first_better": 0.78,
                "diff_reason": "第一条痛点干净、2秒即给真片与留存骤降实演；第二条前4秒节奏拖且自夸感重。",
                "first_summary": "破除限流误区，2秒切入真片与同步留存折线。",
                "second_summary": "前3.7秒用抽象圆点讲非靠运气，4秒才出卡片。",
                "first_edit_tip": "放大2秒后小窗原片与字幕，精简散落小缩略图。",
                "second_edit_tip": "砍掉2-3.7秒停顿与重复画面。",
                "first_ad_alarm": 2.0, "second_ad_alarm": 6.0,
                "first_payoff_2_5s": 8.0, "second_payoff_2_5s": 5.0,
            },
            rev_eval={
                "p_first_better": 0.18,
                "diff_reason": "第二条破限流更无广告感，2秒播真片配同步掉点曲线；第一条前3.7秒重复且像推销工具。",
                "first_summary": "暗底圆点掉数，4秒才切卡片。",
                "second_summary": "米白数据风破限流误区，2秒起放真实短片同步留存波形。",
                "first_edit_tip": "缩短开场停留至2秒内，尽早亮真实视频。",
                "second_edit_tip": "放大2秒后嵌入原片画幅，4.5秒别黑屏断档。",
                "first_ad_alarm": 6.0, "second_ad_alarm": 2.0,
                "first_payoff_2_5s": 5.0, "second_payoff_2_5s": 8.0,
            },
        )
        self.assertEqual(out["combined"]["verdict"], "decided")
        self.assertEqual(out["combined"]["winner"], "cand_a")
        self.assertTrue(out["official_recommendation"])
        ca = out["card_a"]
        self.assertEqual(ca["edit_tips_by_pass"]["ab"], "放大2秒后小窗原片与字幕，精简散落小缩略图。")
        self.assertIn("4.5秒别黑屏断档", ca["edit_tips_by_pass"]["ba"])
        bf_alerts = [a for a in ca["unilateral_alerts"] if a["claim_type"] == "black_flash"]
        self.assertEqual(len(bf_alerts), 1)
        self.assertEqual(bf_alerts[0]["source_pass"], "ba")
        self.assertEqual(bf_alerts[0]["tech_status"], "verified")
        self.assertAlmostEqual(bf_alerts[0]["evidence"]["pts_s"], 4.8, delta=0.08)
        self.assertEqual(ca["tip_policy"]["status"], "active_with_unilateral")
        # Both forward framing advice AND verified reverse black-flash advice remain active!
        active_texts = " ".join(t["text"] for t in ca["tip_policy"]["active_tips"])
        self.assertIn("放大2秒后小窗原片", active_texts)
        self.assertIn("黑屏断档", active_texts)

    def test_r02_and_r03_forward_verified_flash_vs_dark_ui_refuted(self):
        """R02 & R03: Side A forward black-flash verified @ 4.800s; Side B dark-UI false black-screen claim REFUTED & suppressed, unrelated tip kept, winner stays decided."""
        res = fv.reconcile_bidirectional_pk(
            window_sec=5.0,
            id_a="cand_a",
            id_b="cand_b",
            card_a_ab={
                "summary": "破除几百播被限流误区，用实时留存曲线同步原片实拍。",
                "one_line_edit_tip": "缩减前2秒小图墙杂乱感，修掉4.6秒样例窗黑屏。",
            },
            card_a_ba={
                "summary": "以300播反驳限流，2秒切入真片与实时留存曲线。",
                "one_line_edit_tip": "精简前2秒小图墙，放大真片字幕和曲线数字。",
            },
            card_b_ab={
                "summary": "展示熬夜写的长稿被2秒划走，随后黑屏过渡并给出概念标签。",
                "one_line_edit_tip": "删掉2-3秒黑屏空拍，3-5秒别只弹黑话标签，直接给“专业废话改人话”对照。",
            },
            card_b_ba={
                "summary": "暗场手机展示密字稿2秒被划走，随后给出概念标签。",
                "one_line_edit_tip": "3秒起别停在概念标签，直接亮出一句「专业废话vs人话」对比。",
            },
            diff_reason_ab="首条2-5秒立刻上原片与同步留存骤降曲线，实证推进强；次条中段黑屏停顿且后段只贴概念标签，信息增量偏弱。",
            diff_reason_ba="第一条排版清爽但2-5秒仅停在概念判断；第二条2秒切入真片与实时跌落曲线实证，直指3-4秒掉点，悬念更强。",
            combined=mm_engine.combine_swapped_pk(0.78, 0.30, id_a="cand_a", id_b="cand_b", window_label="前 5 秒"),
            media_a=self.clip_inset_flash,
            media_b=self.clip_dark_ui,
        )
        # Winner stays decided (independent undisputed pillars in both passes!)
        self.assertEqual(res["combined"]["verdict"], "decided")
        self.assertEqual(res["combined"]["winner"], "cand_a")

        # R02: Side A verified @ 4.800s + reverse tip preserved
        pa = res["card_a_patch"]
        self.assertTrue(any(a["claim_type"] == "black_flash" and a["tech_status"] == "verified" for a in pa["unilateral_alerts"]))
        self.assertIn("放大真片字幕", pa["edit_tips_by_pass"]["ba"])

        # R03: Side B dark UI -> black-screen claim refuted & suppressed, while "专业废话改人话" survives!
        pb = res["card_b_patch"]
        b_alerts = [a for a in pb["unilateral_alerts"] if a["claim_type"] == "black_flash"]
        self.assertEqual(len(b_alerts), 1)
        self.assertEqual(b_alerts[0]["tech_status"], "refuted")
        self.assertTrue(b_alerts[0]["evidence"]["dark_ui_detected"])
        self.assertEqual(pb["tip_policy"]["status"], "partial_suppressed")
        self.assertTrue(any("黑屏空拍" in s["text"] for s in pb["tip_policy"]["suppressed_tips"]))
        self.assertNotIn("黑屏空拍", res["sanitized_tip_b"])
        self.assertIn("专业废话改人话", res["sanitized_tip_b"])
        self.assertTrue(any("专业废话vs人话" in t["text"] for t in pb["tip_policy"]["active_tips"]))

    def test_r04_and_r05_bilateral_missed_flash_caught_and_clean_repaired_clip_zero_alerts(self):
        """R04 & R05: Both passes miss inset flash on Side B -> local tech_probe still emits verified alert @ 4.800s + onset noise check; repaired clip (R05) has 0 alerts."""
        res = fv.reconcile_bidirectional_pk(
            window_sec=5.0,
            id_a="repaired_a",
            id_b="flash_b",
            card_a_ab={"summary": "画面清晰利落。", "one_line_edit_tip": "保持现有节奏。"},
            card_a_ba={"summary": "画面节奏紧凑。", "one_line_edit_tip": "可略放大标题。"},
            card_b_ab={
                "summary": "2.5秒出真片配骤降波形实证强；唯0秒头有半字杂音。",
                "one_line_edit_tip": "剪净0.0秒开头残留的半字口播杂音，略放大左侧数据字号。",
            },
            card_b_ba={
                "summary": "亮底清晰，2.5秒亮真片掉点实录有实证。",
                "one_line_edit_tip": "放大2.5秒右侧真片窗并提早0.5秒入画。",
            },
            diff_reason_ab="第二条实证更清晰。",
            diff_reason_ba="第一条实证更清晰。",
            combined=mm_engine.combine_swapped_pk(0.24, 0.84, id_a="repaired_a", id_b="flash_b", window_label="前 5 秒"),
            media_a=self.clip_clean_5s,
            media_b=self.clip_inset_flash,
        )
        # R05: Repaired clean clip MUST have 0 black-flash alerts
        self.assertEqual(res["card_a_patch"]["unilateral_alerts"], [])
        pr_clean = fv.probe_black_flash(self.clip_clean_5s, window_sec=5.0)
        self.assertEqual(pr_clean["status"], "refuted")
        self.assertFalse(pr_clean["has_black_flash"])

        # R04: Even though neither pass mentioned black flash, local probe emits verified inset_black_flash @ 4.800s
        b_alerts = res["card_b_patch"]["unilateral_alerts"]
        tech_bf = [a for a in b_alerts if a["source_pass"] == "tech_probe" and a["claim_type"] == "inset_black_flash"]
        self.assertEqual(len(tech_bf), 1)
        self.assertEqual(tech_bf[0]["tech_status"], "verified")
        self.assertAlmostEqual(tech_bf[0]["evidence"]["pts_s"], 4.8, delta=0.08)
        # Unilateral audio_noise alert from forward pass also preserved & probed
        noise_a = [a for a in b_alerts if a["claim_type"] == "audio_noise"]
        self.assertEqual(len(noise_a), 1)
        self.assertEqual(noise_a[0]["tech_status"], "verified")
        # Reverse tip NOT overwritten by forward tip
        self.assertIn("放大2.5秒右侧真片窗", res["card_b_patch"]["edit_tips_by_pass"]["ba"])

    def test_r06_all_5s_sides_preserve_both_pass_tips_via_mm_engine(self):
        """R06: Both ab and ba edit tips preserved across mm_engine.call_pk_5s_swapped_pair (never silently dropped by `or`)."""
        replies = [
            {"candidates": [{"content": {"parts": [{"text": json.dumps({
                "p_first_better": 0.72,
                "diff_reason": "第一条更直观",
                "first_summary": "A正序摘要", "second_summary": "B正序摘要",
                "first_edit_tip": "A正序建议", "second_edit_tip": "B正序建议",
                "first_ad_alarm": 2, "second_ad_alarm": 5,
                "first_payoff_2_5s": 8, "second_payoff_2_5s": 5,
            }, ensure_ascii=False)}]}}]},
            {"candidates": [{"content": {"parts": [{"text": json.dumps({
                "p_first_better": 0.25,
                "diff_reason": "第二条更直观",
                "first_summary": "B换序摘要", "second_summary": "A换序摘要",
                "first_edit_tip": "B换序建议", "second_edit_tip": "A换序建议",
                "first_ad_alarm": 5, "second_ad_alarm": 2,
                "first_payoff_2_5s": 5, "second_payoff_2_5s": 8,
            }, ensure_ascii=False)}]}}]},
        ]
        with mock.patch.object(mm_engine, "_http_post_json", side_effect=replies):
            out = mm_engine.call_pk_5s_swapped_pair(
                "fake-key",
                provider="gemini",
                model="gemini-4-neon",
                mp4_a_5s=self.clip_clean_5s.read_bytes(),
                mp4_b_5s=self.clip_clean_5s.read_bytes(),
                has_audio_a=False,
                has_audio_b=False,
            )
        self.assertEqual(out["card_a"]["edit_tips_by_pass"], {"ab": "A正序建议", "ba": "A换序建议"})
        self.assertEqual(out["card_b"]["edit_tips_by_pass"], {"ab": "B正序建议", "ba": "B换序建议"})
        self.assertEqual(out["card_a"]["pass_observations"]["ba"]["summary"], "A换序摘要")
        self.assertEqual(out["card_b"]["pass_observations"]["ba"]["summary"], "B换序摘要")

    # ------------------------------------------------------------------
    # R07 - R13: 2-Second Conflicts, Bilateral Blind Spot, Honesty Boundaries, Tail Cuts & Controls
    # ------------------------------------------------------------------

    def test_r07_partial_letterbox_conflict_resolved_without_false_downgrade(self):
        """R07: Partial letterbox conflict resolved by probe_letterbox (frames 1-3 vs 4-6); true winner stays decided."""
        res = fv.reconcile_bidirectional_pk(
            window_sec=2.0,
            id_a="cand_a",
            id_b="cand_b",
            card_a_ab={
                "seen_0_2s": "前3帧上下略留窄黑边，第4-6帧切为满屏9:16特写，底部大字清晰。",
                "heard_0_2s": "轻快吉他配清晰女声口播。",
                "one_line_edit_tip": "保留快切节奏，去掉前3帧窄黑边。",
            },
            card_a_ba={
                "seen_0_2s": "全屏9:16满画幅竖屏，零黑边，三连快切明亮通透。",
                "heard_0_2s": "轻快吉他伴奏叠加清晰女声口播。",
                "one_line_edit_tip": "保持零黑边优势，继续放大花字。",
            },
            card_b_ab={"seen_0_2s": "16:9横屏硬塞进竖屏，上下大黑边，无字幕。", "heard_0_2s": "纯英文歌无口播。"},
            card_b_ba={"seen_0_2s": "上下大片黑边，画中画局促，字小难辨。", "heard_0_2s": "纯英文歌无口播。"},
            diff_reason_ab="片段A三段快切配合大字人设标签与亲切口播；片段B全程严重上下大黑边且无口播。",
            diff_reason_ba="片段B三连快切动态信息量大且有大字幕与口播钩子；片段A上下大黑边且字小难辨。",
            combined=mm_engine.combine_swapped_pk(0.86, 0.14, id_a="cand_a", id_b="cand_b"),
            media_a=self.strip_partial_lb,
            media_b=None,
        )
        # Winner MUST NOT be falsely downgraded!
        self.assertEqual(res["combined"]["verdict"], "decided")
        self.assertEqual(res["combined"]["winner"], "cand_a")
        confs = res["card_a_patch"]["fact_conflicts"]
        self.assertEqual(len(confs), 1)
        self.assertEqual(confs[0]["dimension"], "letterbox")
        self.assertEqual(confs[0]["tech_status"], "verified")
        self.assertEqual(confs[0]["verified_pass"], "ab")
        self.assertEqual(confs[0]["evidence"]["coverage"], "partial_frames")
        self.assertEqual(confs[0]["evidence"]["letterbox_frame_indices"], [1, 2, 3])
        self.assertEqual(confs[0]["evidence"]["fullscreen_frame_indices"], [4, 5, 6])
        # Refuted reverse tip clause ("保持零黑边优势") is suppressed while "继续放大花字" stays active!
        self.assertTrue(any("零黑边" in x["text"] for x in res["card_a_patch"]["tip_policy"]["suppressed_tips"]))

    def test_r08_bilateral_missed_partial_letterbox_annotated_without_fake_conflict(self):
        """R08: Both passes claim full-screen -> probe adds partial_letterbox_0_1s note, 0 text conflicts, no downgrade."""
        res = fv.reconcile_bidirectional_pk(
            window_sec=2.0,
            id_a="cand_a",
            id_b="cand_b",
            card_a_ab={"seen_0_2s": "全屏9:16竖屏铺满，无黑边，正脸自拍切特写。"},
            card_a_ba={"seen_0_2s": "9:16满画幅竖屏，零黑边，正脸自拍切特写。"},
            card_b_ab={"seen_0_2s": "背影慢走无字幕。"},
            card_b_ba={"seen_0_2s": "背影慢走无字幕。"},
            diff_reason_ab="A正脸露面加清晰字幕且1秒切镜；B全程背影无字幕。",
            diff_reason_ba="B全程背影无字幕；A正脸清晰标题加切镜推进。",
            combined=mm_engine.combine_swapped_pk(0.82, 0.18, id_a="cand_a", id_b="cand_b"),
            media_a=self.strip_partial_lb,
            media_b=None,
        )
        self.assertEqual(res["combined"]["verdict"], "decided")
        self.assertEqual(res["card_a_patch"]["fact_conflicts"], [])
        self.assertIn("partial_letterbox_0_1s", res["card_a_patch"]["tech_notes"])

    def test_r09_loud_accompaniment_audio_conflict_honest_inconclusive_no_false_downgrade(self):
        """R09: Loud accompaniment (>3000 RMS) -> probe_audio_onset MUST return inconclusive, pauses ONLY vocal-onset tip clause, keeps true winner decided."""
        res = fv.reconcile_bidirectional_pk(
            window_sec=2.0,
            id_a="cand_a",
            id_b="cand_b",
            card_a_ab={
                "seen_0_2s": "全景远景走位，人物偏小。",
                "heard_0_2s": "前2秒全程为纯器乐前奏，人声尚未开口。",
                "one_line_edit_tip": "前1秒提前开唱别留纯伴奏，同时推近半身景别。",
            },
            card_a_ba={
                "seen_0_2s": "偏远七分身机位走位，人物偏小。",
                "heard_0_2s": "前奏伴随哼唱，约1.3s出短促“嗯”声。",
                "one_line_edit_tip": "拉近人物面部特写，增强视觉聚焦。",
            },
            card_b_ab={"seen_0_2s": "半身中近景笑脸，鲜红道具占满画面。", "heard_0_2s": "0秒直接开唱。"},
            card_b_ba={"seen_0_2s": "齐腰近景笑脸，鲜红道具抓眼。", "heard_0_2s": "伴奏起即亮嗓开唱入词。"},
            diff_reason_ab="B近景笑脸更亲切且立即开唱，省去A纯伴奏前奏等待。",
            diff_reason_ba="A近景大红道具更抓眼、零拖沓；B景远且仍在过前奏哼唱，起势偏慢。",
            combined=mm_engine.combine_swapped_pk(0.22, 0.78, id_a="cand_a", id_b="cand_b"),
            media_a=self.wav_loud_bgm,
            media_b=None,
        )
        # Winner cand_b stays decided (independent framing + visual + pacing pillars in BOTH passes!)
        self.assertEqual(res["combined"]["verdict"], "decided")
        self.assertEqual(res["combined"]["winner"], "cand_b")
        confs = res["card_a_patch"]["fact_conflicts"]
        self.assertEqual(len(confs), 1)
        self.assertEqual(confs[0]["dimension"], "audio_silence_vs_vocal")
        self.assertEqual(confs[0]["tech_status"], "inconclusive")
        self.assertTrue(confs[0]["evidence"]["loud_accompaniment_masking"])
        self.assertGreater(confs[0]["evidence"]["median_rms"], 3000.0)
        # Vocal-onset clause paused; unrelated framing clause stays active!
        tp = res["card_a_patch"]["tip_policy"]
        self.assertEqual(tp["status"], "paused_fact_conflict")
        self.assertTrue(any("纯伴奏" in x["text"] for x in tp["paused_tips"]))
        self.assertTrue(any("推近半身景别" in x["text"] for x in tp["active_tips"]))

    def test_r10_shot_order_reversal_locks_1400ms_cut_and_flags_review(self):
        """R10: Shot-order reversal detects `shot_order` conflict, locks 1.400s cut, pauses shot-order tip, and downgrades when core diff pillar collapses."""
        res = fv.reconcile_bidirectional_pk(
            window_sec=2.0,
            id_a="cand_a",
            id_b="cand_b",
            card_a_ab={
                "seen_0_2s": "女子走过酒店大堂切外景，配音报699元不加价。",
                "one_line_edit_tip": "保留开场大堂切外景节奏，略放大价格字号。",
            },
            card_a_ba={
                "seen_0_2s": "酒店远景空镜切美女走动，配音报699元不加价。",
                "one_line_edit_tip": "砍掉开场远景空镜，直接从美女走动起拍。",
            },
            card_b_ab={"seen_0_2s": "女子在房间整理，配音称299元三天两晚。"},
            card_b_ba={"seen_0_2s": "美女在床边铺花瓣，快语速报299元三天两晚。"},
            diff_reason_ab="两条均属硬广，但候选2的299元三天两晚反差钩子更抓人。",
            diff_reason_ba="两条均偏硬广，但候选1低价反差强且近景有动作，比候选2纯宣传片报价略留人。",
            combined=mm_engine.combine_swapped_pk(0.32, 0.68, id_a="cand_a", id_b="cand_b"),
            media_a=self.clip_cut_1400,
            media_b=None,
        )
        self.assertTrue(res["fact_verification"]["fact_conflict_flagged"])
        confs = res["card_a_patch"]["fact_conflicts"]
        self.assertEqual(len(confs), 1)
        self.assertEqual(confs[0]["dimension"], "shot_order")
        self.assertEqual(confs[0]["tech_status"], "inconclusive")
        self.assertAlmostEqual(confs[0]["evidence"]["cut_ts_s"], 1.4, delta=0.08)
        # Shot-order tip clauses paused; unrelated price-font clause stays active
        tp = res["card_a_patch"]["tip_policy"]
        self.assertEqual(tp["status"], "paused_fact_conflict")
        self.assertTrue(any("远景空镜" in x["text"] for x in tp["paused_tips"]))
        self.assertTrue(any("放大价格字号" in x["text"] for x in tp["active_tips"]))
        # 3-condition AND downgrade fires without flipping winner!
        self.assertEqual(res["combined"]["verdict"], "decided_needs_fact_review")
        self.assertEqual(res["combined"]["winner"], "cand_b")
        self.assertTrue(res["fact_verification"]["downgraded"])

    def test_r11_unilateral_absence_claim_after_tail_cut_triggers_glance_and_downgrade(self):
        """R11: Unilateral '无产品露出' + tail hard cut @ 1.600s -> unverified_absence_after_tail_cut + needs_human_frame_glance + downgrade (NEVER flips winner or claims object detection)."""
        res = fv.reconcile_bidirectional_pk(
            window_sec=2.0,
            id_a="cand_a",
            id_b="cand_b",
            card_a_ab={"seen_0_2s": "出镜甩发喷喷雾，口播吐槽朋友笑话。"},
            card_a_ba={"seen_0_2s": "拨弄长发喷喷雾，原声说朋友笑话。"},
            card_b_ab={"seen_0_2s": "近景摸头顶，原声吐槽颅顶有点扁。", "one_line_edit_tip": "保持无产品露出的自然感。"},
            card_b_ba={"seen_0_2s": "近景摸头顶，原声吐槽颅顶有点扁。", "one_line_edit_tip": "提亮画面。"},
            diff_reason_ab="候选2无产品露出、直击颅顶扁痛点，比候选1早露喷雾更自然留人。",
            diff_reason_ba="候选1直击颅顶扁痛点更自然，候选2过早喷产品广告感略重。",
            combined=mm_engine.combine_swapped_pk(0.30, 0.72, id_a="cand_a", id_b="cand_b"),
            media_a=None,
            media_b=self.clip_cut_1600,
        )
        b_alerts = [a for a in res["card_b_patch"]["unilateral_alerts"] if a["claim_type"] == "absence_claim"]
        self.assertEqual(len(b_alerts), 1)
        self.assertEqual(b_alerts[0]["flag"], "unverified_absence_after_tail_cut")
        self.assertTrue(b_alerts[0]["needs_human_frame_glance"])
        self.assertFalse(b_alerts[0]["evidence"]["semantic_object_detected"])
        self.assertAlmostEqual(b_alerts[0]["evidence"]["cut_ts_s"], 1.6, delta=0.08)
        self.assertIn("post_cut_ts_s", b_alerts[0]["evidence"]["glance_timestamps_s"])
        self.assertTrue(res["fact_verification"]["needs_human_frame_glance"])
        # Downgraded to decided_needs_fact_review, winner NOT flipped!
        self.assertEqual(res["combined"]["verdict"], "decided_needs_fact_review")
        self.assertEqual(res["combined"]["winner"], "cand_b")

    def test_r12_correct_product_recognition_control_zero_false_alerts(self):
        """R12: Same tail-cut clip when both passes correctly mention the product -> 0 false alerts, stays decided."""
        res = fv.reconcile_bidirectional_pk(
            window_sec=2.0,
            id_a="cand_a",
            id_b="cand_b",
            card_a_ab={"seen_0_2s": "甩开长发拿喷雾，语速轻快。"},
            card_a_ba={"seen_0_2s": "散长发举喷雾，吐槽悬念足。"},
            card_b_ab={"seen_0_2s": "手压头顶后举梳，字写新入的，声平缓。"},
            card_b_ba={"seen_0_2s": "按头微眯举梳，字写新入的。"},
            diff_reason_ab="A甩发抓眼且吐槽悬念足；B压头且第2秒亮梳推销感强劝退。",
            diff_reason_ba="B甩发抓眼留悬念；A眯眼按头平淡且早露带货腔劝退。",
            combined=mm_engine.combine_swapped_pk(0.80, 0.22, id_a="cand_a", id_b="cand_b"),
            media_a=None,
            media_b=self.clip_cut_1600,
        )
        self.assertEqual(res["combined"]["verdict"], "decided")
        self.assertEqual(res["combined"]["winner"], "cand_a")
        self.assertEqual(res["card_b_patch"]["unilateral_alerts"], [])
        self.assertFalse(res["fact_verification"]["needs_human_frame_glance"])

    def test_r13_five_boundary_nuance_controls_zero_false_conflicts_and_zero_downgrades(self):
        """R13: 5 nuance/synonym boundary cases MUST produce 0 core fact conflicts and 0 downgrades."""
        cases = [
            # 1) Both silent voiceover + "人声 BGM" phrase (must NOT falsely trigger audio conflict!)
            (
                {"seen_0_2s": "纯黑暗场发光双人剪影，第5帧切镜转场。", "heard_0_2s": "无口播的轻快节奏纯音乐底噪。"},
                {"seen_0_2s": "深色聚光灯暗场发光轮廓，第5帧干脆切镜。", "heard_0_2s": "电子人声 BGM（均无旁白人声入戏）。"},
            ),
            # 2) Same animation both no voiceover
            (
                {"seen_0_2s": "三人同框拉手拽回，动作幅度大。", "heard_0_2s": "前2秒音频均无口播人声，快节奏鼓点BGM。"},
                {"seen_0_2s": "三人同框门内外空间对比，连续肢体动作。", "heard_0_2s": "节奏感BGM（均无人声对白）。"},
            ),
            # 3) Slight paraphrase on dialogue timing
            (
                {"seen_0_2s": "手机举到镜头前，开口就问能否帮忙，想听怎么回。"},
                {"seen_0_2s": "手机举到镜头前，开口就问能否帮忙，马上听到拒绝。"},
            ),
            # 4) Same shop ad with minor wording difference
            (
                {"seen_0_2s": "黑边横屏雪地项目，字幕与男声报298早鸟。"},
                {"seen_0_2s": "黑边横屏雪地项目，口播报298买不到。"},
            ),
            # 5) Same ski vlog with slightly different audio summary (neither says no-vocal)
            (
                {"seen_0_2s": "女生雪场自拍切雪镜，字卡滑雪VLOG，现场声转欢快曲。"},
                {"seen_0_2s": "露脸自拍切夜场举雪镜，字幕滑雪VLOG，轻快琴声人声。"},
            ),
        ]
        for idx, (ab_c, ba_c) in enumerate(cases):
            with self.subTest(case=idx):
                res = fv.reconcile_bidirectional_pk(
                    window_sec=2.0,
                    card_a_ab=ab_c,
                    card_a_ba=ba_c,
                    card_b_ab={"seen_0_2s": "对比普通画面。"},
                    card_b_ba={"seen_0_2s": "对比普通画面。"},
                    diff_reason_ab="A画面动作与冲突更强，比B平淡画面更留人。",
                    diff_reason_ba="B画面更平淡，A动作冲突和节奏更强。",
                    combined=mm_engine.combine_swapped_pk(0.80, 0.20, id_a="A", id_b="B"),
                    enable_probes=False,
                )
                self.assertEqual(res["card_a_patch"]["fact_conflicts"], [], f"False conflict in boundary case {idx}")
                self.assertEqual(res["combined"]["verdict"], "decided")
                self.assertFalse(res["fact_verification"]["downgraded"])

    def test_r14_loop_memory_swap_symmetry_and_room_html_ui_contracts(self):
        """R14: _swap_pk_payload cleanly swaps ab/ba & A/B without corrupting technical metadata; room.html renders BOTH diff_reason_ab & diff_reason_ba and passes node --check."""
        payload = {
            "opening_a": "a" * 16,
            "opening_b": "b" * 16,
            "winner": "A",
            "tentative_winner": "A",
            "verdict": "decided_needs_fact_review",
            "official_recommendation": False,
            "reason": "正反两轮虽均偏选 A，但核心区分依据涉及待核实事实。",
            "diff_reason_ab": "开头A片节奏快，开头B片拖沓。",
            "diff_reason_ba": "开头B片拖沓，开头A片主体更清。",
            "side_by_side_cards": {
                "A": {
                    "seen_0_2s": "开头A片自拍",
                    "pass_observations": {
                        "ab": {"seen_0_2s": "开头A片正序观察"},
                        "ba": {"seen_0_2s": "开头A片换序观察"},
                    },
                    "edit_tips_by_pass": {"ab": "开头A片正序建议", "ba": "开头A片换序建议"},
                    "unilateral_alerts": [
                        {
                            "claim_type": "black_flash",
                            "quote": "开头A片4.5秒黑屏断档",
                            "source_pass": "ba",
                            "tech_status": "verified",
                            "evidence": {"probe": "black_flash", "pts_s": 4.8},
                        }
                    ],
                    "fact_conflicts": [
                        {
                            "dimension": "letterbox",
                            "ab_polarity": "has_letterbox",
                            "ba_polarity": "no_letterbox",
                            "ab_quote": "开头A片有黑边",
                            "ba_quote": "开头A片无黑边",
                            "tech_status": "verified",
                            "verified_pass": "ab",
                        }
                    ],
                    "tip_policy": {
                        "status": "paused_fact_conflict",
                        "active_tips": [{"text": "保留开头A片特写", "source_pass": "ab", "status": "active"}],
                        "paused_tips": [{"text": "暂停开头A片争议句", "source_pass": "ba", "status": "paused_pending_verify"}],
                        "suppressed_tips": [],
                    },
                },
                "B": {
                    "seen_0_2s": "开头B片背影",
                    "pass_observations": {"ab": {"seen_0_2s": "B正序"}, "ba": {"seen_0_2s": "B换序"}},
                    "edit_tips_by_pass": {"ab": "B正序建议", "ba": "B换序建议"},
                    "unilateral_alerts": [],
                    "fact_conflicts": [],
                    "tip_policy": {"status": "active", "active_tips": [], "paused_tips": [], "suppressed_tips": []},
                },
            },
            "fact_verification": {
                "schema": "shine-pk-fact-verify-v1",
                "downgraded": True,
                "needs_human_frame_glance": True,
                "glance_timestamps_by_side": {"A": {"cut_ts_s": 1.6}},
                "side_summary": {
                    "A": {"unilateral_alerts": [{"source_pass": "ba", "tech_status": "verified", "claim_type": "black_flash", "quote": "开头A片闪黑"}], "fact_conflicts": []},
                    "B": {"unilateral_alerts": [], "fact_conflicts": []},
                },
                "downgrade_triggers": [
                    {"side": "A", "dimension": "absence_claim", "in_diff_reason_ab": True, "in_diff_reason_ba": False}
                ],
            },
        }
        swapped = loop_memory._swap_pk_payload(payload, oa="b" * 16, ob="a" * 16)
        self.assertEqual(swapped["winner"], "B")
        self.assertEqual(swapped["tentative_winner"], "B")
        self.assertEqual(swapped["verdict"], "decided_needs_fact_review")
        self.assertFalse(swapped["official_recommendation"])
        # Old A is now B, AND old ab <-> ba swapped!
        new_b = swapped["side_by_side_cards"]["B"]
        self.assertEqual(new_b["pass_observations"]["ab"]["seen_0_2s"], "开头B片换序观察")
        self.assertEqual(new_b["pass_observations"]["ba"]["seen_0_2s"], "开头B片正序观察")
        self.assertEqual(new_b["edit_tips_by_pass"]["ab"], "开头B片换序建议")
        self.assertEqual(new_b["edit_tips_by_pass"]["ba"], "开头B片正序建议")
        # Technical metadata untouched while source_pass & verified_pass swapped cleanly
        al = new_b["unilateral_alerts"][0]
        self.assertEqual(al["source_pass"], "ab")
        self.assertEqual(al["tech_status"], "verified")
        self.assertEqual(al["claim_type"], "black_flash")
        self.assertEqual(al["evidence"]["pts_s"], 4.8)
        fc = new_b["fact_conflicts"][0]
        self.assertEqual(fc["dimension"], "letterbox")
        self.assertEqual(fc["tech_status"], "verified")
        self.assertEqual(fc["verified_pass"], "ba")
        self.assertEqual(fc["ab_polarity"], "no_letterbox")
        self.assertEqual(fc["ba_polarity"], "has_letterbox")
        # Top-level fact_verification swapped cleanly
        fv_s = swapped["fact_verification"]
        self.assertEqual(fv_s["schema"], "shine-pk-fact-verify-v1")
        self.assertIn("B", fv_s["glance_timestamps_by_side"])
        self.assertNotIn("A", fv_s["glance_timestamps_by_side"])
        self.assertEqual(fv_s["downgrade_triggers"][0]["side"], "B")
        self.assertFalse(fv_s["downgrade_triggers"][0]["in_diff_reason_ab"])
        self.assertTrue(fv_s["downgrade_triggers"][0]["in_diff_reason_ba"])

        # room.html UI & JS syntax check
        html = (ROOT / "room.html").read_text(encoding="utf-8")
        self.assertIn("renderFactVerifyMeta", html)
        self.assertIn("decided_needs_fact_review", html)
        self.assertIn("reasonAb&&reasonBa&&reasonAb!==reasonBa", html)
        self.assertNotIn("const reasonTxt=(r.diff_reason_ab||r.diff_reason_ba||'').trim();", html)
        if shutil.which("node"):
            scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html, flags=re.S | re.I)
            self.assertTrue(scripts)
            with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
                tf.write("\n".join(scripts))
                js_path = pathlib.Path(tf.name)
            try:
                proc = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True, timeout=15)
                self.assertEqual(proc.returncode, 0, proc.stderr)
            finally:
                js_path.unlink(missing_ok=True)

    # ------------------------------------------------------------------
    # Additional Core Contract Tests: Prompt Isolation + Probe Boundaries
    # ------------------------------------------------------------------

    def test_first_watch_prompt_isolation_untouched(self):
        """Natural first-watch prompts MUST NOT mention black-flash probe stats, MAD thresholds, or fact-verification directives."""
        p5 = agent_bridge.build_agent_prompt_pk_5s(True, True)
        for forbidden in ("probe_black_flash", "probe_letterbox", "MAD", "fact_verification", "decided_needs_fact_review"):
            self.assertNotIn(forbidden, p5)

    def test_probe_audio_onset_delayed_silence_and_invalid_bytes_graceful(self):
        """probe_audio_onset accurately verifies 1.0s delayed onset and degrades gracefully on mock/invalid bytes."""
        pr = fv.probe_audio_onset(self.wav_delayed_onset, window_sec=2.0, claim_kind="auto")
        self.assertEqual(pr["status"], "verified")
        self.assertEqual(pr["audio_state"], "delayed_onset")
        self.assertGreaterEqual(pr["silent_lead_sec"], 0.9)
        self.assertIsNotNone(pr["first_active_s"])
        # Invalid mock bytes must NEVER raise
        self.assertEqual(fv.probe_black_flash(b"mock").get("status"), "inconclusive")
        self.assertEqual(fv.probe_letterbox(b"mock").get("status"), "inconclusive")
        self.assertEqual(fv.probe_shot_cuts(b"mock").get("status"), "inconclusive")
        self.assertEqual(fv.probe_audio_onset(b"mock").get("status"), "inconclusive")

    def test_mm_engine_2s_swapped_pair_wires_fact_verification_and_adjudicator(self):
        """End-to-end 2s mm_engine.call_gemini_pk_swapped_pair + adjudicate_combined_verdict wiring."""
        replies = [
            {"candidates": [{"content": {"parts": [{"text": json.dumps({
                "p_first_better": 0.30,
                "diff_reason": "候选2无产品露出、直击颅顶扁痛点，比候选1早露喷雾更自然留人。",
                "first_card": {
                    "seen_0_2s": "出镜甩发喷喷雾",
                    "heard_0_2s": "口播吐槽朋友笑话",
                    "felt_first_reaction": "略像带货",
                    "behavior_who_stays": "关心发型的人",
                    "behavior_who_leaves": "怕广告的路人",
                    "one_line_edit_tip": "晚一点拿喷雾",
                },
                "second_card": {
                    "seen_0_2s": "近景摸头顶",
                    "heard_0_2s": "原声吐槽颅顶有点扁",
                    "felt_first_reaction": "很自然",
                    "behavior_who_stays": "颅顶扁的人",
                    "behavior_who_leaves": "没共鸣的人",
                    "one_line_edit_tip": "保持无产品露出的自然感",
                },
            }, ensure_ascii=False)}]}}]},
            {"candidates": [{"content": {"parts": [{"text": json.dumps({
                "p_first_better": 0.72,
                "diff_reason": "候选1直击颅顶扁痛点更自然，候选2过早喷产品广告感略重。",
                "first_card": {
                    "seen_0_2s": "近景摸头顶",
                    "heard_0_2s": "原声吐槽颅顶好像有点扁",
                    "felt_first_reaction": "接地气",
                    "behavior_who_stays": "想增高颅顶的人",
                    "behavior_who_leaves": "不关心发型的人",
                    "one_line_edit_tip": "略提亮画面",
                },
                "second_card": {
                    "seen_0_2s": "拨弄长发喷喷雾",
                    "heard_0_2s": "原声说朋友笑话",
                    "felt_first_reaction": "略早见产品",
                    "behavior_who_stays": "想看效果的人",
                    "behavior_who_leaves": "怕推销的路人",
                    "one_line_edit_tip": "把喷雾往后放",
                },
            }, ensure_ascii=False)}]}}]},
        ]
        with mock.patch.object(mm_engine, "_http_post_json", side_effect=replies):
            raw_pk = mm_engine.call_gemini_pk_swapped_pair(
                "fake-key",
                self.clip_cut_1400.read_bytes(),
                self.clip_cut_1600.read_bytes(),
                has_audio_a=True,
                has_audio_b=True,
            )
        self.assertIn("fact_verification", raw_pk)
        self.assertEqual(raw_pk["card_b"]["edit_tips_by_pass"]["ab"], "保持无产品露出的自然感")
        self.assertEqual(raw_pk["card_b"]["edit_tips_by_pass"]["ba"], "略提亮画面")
        self.assertTrue(raw_pk["fact_verification"]["needs_human_frame_glance"])
        comb = mm_engine.combine_swapped_pk(raw_pk["p_a_when_first"], raw_pk["p_b_when_first"], id_a="A", id_b="B")
        adj = fv.adjudicate_combined_verdict(
            comb,
            raw_pk["fact_verification"],
            diff_reason_ab=raw_pk["diff_reason_ab"],
            diff_reason_ba=raw_pk["diff_reason_ba"],
            id_a="A",
            id_b="B",
        )
        self.assertEqual(adj["verdict"], "decided_needs_fact_review")
        self.assertEqual(adj["winner"], "B")
        self.assertTrue(raw_pk["fact_verification"]["downgraded"])

    def test_web_2s_and_5s_downgrade_sets_official_recommendation_false_and_survives_cache_swap(self):
        """End-to-end web.py /personal/pk/compare & /personal/pk/compare-5s: official_recommendation=False on downgrade + preserved on reversed cache hit."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness  # reuse existing zero-network loopback harness
        import os

        with tempfile.TemporaryDirectory(prefix="shine_web_v221_") as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                # Stage two distinct real synthetic 2s clips
                st_a, sa = h.post("/personal/pk/stage", self.clip_cut_1400.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                st_b, sb = h.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                self.assertEqual(st_a, 200, sa)
                self.assertEqual(st_b, 200, sb)

                # 1) 2s PK with unilateral absence claim + tail cut -> downgraded + official_recommendation=False
                replies_2s = [
                    {"candidates": [{"content": {"parts": [{"text": json.dumps({
                        "p_first_better": 0.28,
                        "diff_reason": "候选2无产品露出、直击颅顶扁痛点，比候选1早露喷雾更自然留人。",
                        "first_card": {"seen_0_2s": "甩发喷喷雾", "one_line_edit_tip": "晚拿喷雾"},
                        "second_card": {"seen_0_2s": "近景摸头顶", "one_line_edit_tip": "保持无产品露出"},
                    }, ensure_ascii=False)}]}}]},
                    {"candidates": [{"content": {"parts": [{"text": json.dumps({
                        "p_first_better": 0.74,
                        "diff_reason": "候选1直击颅顶扁痛点更自然，候选2过早喷产品广告感略重。",
                        "first_card": {"seen_0_2s": "近景摸头顶", "one_line_edit_tip": "略提亮画面"},
                        "second_card": {"seen_0_2s": "拨弄长发喷喷雾", "one_line_edit_tip": "晚露喷雾"},
                    }, ensure_ascii=False)}]}}]},
                ]
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=replies_2s):
                    _, pv = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                    st1, r1 = h.post("/personal/pk/compare", {
                        "stage_a": sa["stage_id"], "stage_b": sb["stage_id"],
                        "account_scope": "default", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": pv["preview_token"],
                    })
                    self.assertEqual(st1, 200, r1)
                    self.assertEqual(r1["verdict"], "decided_needs_fact_review")
                    self.assertFalse(r1["official_recommendation"])
                    self.assertEqual(r1["winner"], "B")
                    self.assertTrue(r1["fact_verification"]["downgraded"])

                    # Reversed-order cached replay (B vs A) MUST reuse 0 calls, swap winner to A, and KEEP official_recommendation=False!
                    _, pv_rev = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk"})
                    st2, r2 = h.post("/personal/pk/compare", {
                        "stage_a": sb["stage_id"], "stage_b": sa["stage_id"],
                        "account_scope": "default", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": pv_rev["preview_token"],
                    })
                    self.assertEqual(st2, 200, r2)
                    self.assertTrue(r2["reused"])
                    self.assertEqual(r2["outbound_calls"], 0)
                    self.assertEqual(r2["verdict"], "decided_needs_fact_review")
                    self.assertFalse(r2["official_recommendation"])
                    self.assertEqual(r2["winner"], "A")
                    self.assertEqual(r2["side_by_side_cards"]["A"]["edit_tips_by_pass"]["ab"], "略提亮画面")
                    self.assertEqual(r2["side_by_side_cards"]["A"]["edit_tips_by_pass"]["ba"], "保持无产品露出")

                # 2) 5s PK on web.py with inset flash vs dark UI
                st_f, sf = h.post("/personal/pk/stage", self.clip_inset_flash.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                st_d, sd = h.post("/personal/pk/stage", self.clip_dark_ui.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                self.assertEqual(st_f, 200, sf)
                self.assertEqual(st_d, 200, sd)
                replies_5s = [
                    {"candidates": [{"content": {"parts": [{"text": json.dumps({
                        "p_first_better": 0.78,
                        "diff_reason": "第一条2-5秒立刻上原片与同步留存骤降曲线，实证推进强；第二条中段黑屏停顿且后段只贴概念标签。",
                        "first_summary": "真片配实时留存曲线。",
                        "second_summary": "暗场手机随后黑屏过渡。",
                        "first_edit_tip": "放大2秒后小窗原片。",
                        "second_edit_tip": "删掉2-3秒黑屏空拍，3-5秒直接给专业废话改人话对照。",
                        "first_ad_alarm": 2, "second_ad_alarm": 5, "first_payoff_2_5s": 8, "second_payoff_2_5s": 5,
                    }, ensure_ascii=False)}]}}]},
                    {"candidates": [{"content": {"parts": [{"text": json.dumps({
                        "p_first_better": 0.24,
                        "diff_reason": "第一条仅停在概念判断；第二条2秒切入真片与实时跌落曲线实证，悬念更强。",
                        "first_summary": "暗场手机展示密字稿。",
                        "second_summary": "米白数据风同步留存波形。",
                        "first_edit_tip": "3秒起直接亮出专业废话vs人话对比。",
                        "second_edit_tip": "放大嵌入原片画幅，4.5秒别黑屏断档。",
                        "first_ad_alarm": 5, "second_ad_alarm": 2, "first_payoff_2_5s": 5, "second_payoff_2_5s": 8,
                    }, ensure_ascii=False)}]}}]},
                ]
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=replies_5s):
                    _, pv5 = h.post("/personal/pk/compare-5s", {
                        "dry_run": True, "stage_a": sf["stage_id"], "stage_b": sd["stage_id"],
                        "account_scope": "default", "track": "talk", "provider": "gemini",
                    })
                    st5, r5 = h.post("/personal/pk/compare-5s", {
                        "dry_run": False, "stage_a": sf["stage_id"], "stage_b": sd["stage_id"],
                        "account_scope": "default", "track": "talk", "provider": "gemini",
                        "preview_token": pv5["preview_token"], "consent": "pk-5s-once",
                    })
                self.assertEqual(st5, 200, r5)
                self.assertEqual(r5["verdict"], "decided")
                self.assertTrue(r5["official_recommendation"])
                self.assertTrue(any(a["tech_status"] == "verified" for a in r5["card_a"]["unilateral_alerts"]))
                self.assertTrue(any(a["tech_status"] == "refuted" for a in r5["card_b"]["unilateral_alerts"]))
                self.assertNotIn("黑屏空拍", r5["card_b"]["one_line_edit_tip"])
            finally:
                h.close()

    # ------------------------------------------------------------------
    # RC2 Independent Audit Regressions (P0-01, P1-01..P1-07, P2)
    # ------------------------------------------------------------------

    def test_rc2_p0_01_cache_replay_margin_transitions_and_legacy_status(self):
        """P0-01: Margin changes on cached PK records MUST ALWAYS re-run fact adjudication & clear stale fields."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        with tempfile.TemporaryDirectory(prefix="shine_rc2_p0_") as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                st_a, sa = h.post("/personal/pk/stage", self.clip_cut_1400.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                st_b, sb = h.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                self.assertEqual(st_a, 200, sa)
                self.assertEqual(st_b, 200, sb)

                # Votes 0.40 & 0.60 -> p_a_better=0.40 (margin=0.10): too_close at 0.20, decided at 0.03!
                replies = [
                    {"candidates": [{"content": {"parts": [{"text": json.dumps({
                        "p_first_better": 0.40,
                        "diff_reason": "候选2无产品露出、直击颅顶扁痛点，比候选1早露喷雾更自然留人。",
                        "first_card": {"seen_0_2s": "甩发喷喷雾", "one_line_edit_tip": "晚拿喷雾"},
                        "second_card": {"seen_0_2s": "近景摸头顶", "one_line_edit_tip": "保持无产品露出"},
                    }, ensure_ascii=False)}]}}]},
                    {"candidates": [{"content": {"parts": [{"text": json.dumps({
                        "p_first_better": 0.60,
                        "diff_reason": "候选1直击颅顶扁痛点更自然，候选2过早喷产品广告感略重。",
                        "first_card": {"seen_0_2s": "近景摸头顶", "one_line_edit_tip": "略提亮画面"},
                        "second_card": {"seen_0_2s": "拨弄长发喷喷雾", "one_line_edit_tip": "晚露喷雾"},
                    }, ensure_ascii=False)}]}}]},
                ]
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=replies):
                    # 1) First run at high min_margin=0.20 -> too_close (2 calls)
                    _, pv_hi = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.20})
                    s1, r1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.20, "consent": "pk-two-clips", "preview_token": pv_hi["preview_token"]})
                    self.assertEqual(s1, 200, r1)
                    self.assertEqual(r1["verdict"], "too_close")
                    self.assertFalse(r1["official_recommendation"])
                    self.assertFalse(r1["fact_verification"]["downgraded"])
                    self.assertEqual(r1["fact_verification_status"], "verified_post_watch")

                    # 2) Cached replay at low min_margin=0.03 -> MUST NOT bypass fact review!
                    _, pv_lo = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                    s2, r2 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv_lo["preview_token"]})
                    self.assertEqual(s2, 200, r2)
                    self.assertTrue(r2["reused"])
                    self.assertEqual(r2["outbound_calls"], 0)
                    self.assertEqual(r2["verdict"], "decided_needs_fact_review")
                    self.assertFalse(r2["official_recommendation"])
                    self.assertTrue(r2["fact_verification"]["downgraded"])

                    # 3) Reversed-order cached replay at low min_margin=0.03 -> downgraded & winner swapped to A
                    _, pv_rev_lo = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                    s3, r3 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv_rev_lo["preview_token"]})
                    self.assertEqual(s3, 200, r3)
                    self.assertTrue(r3["reused"])
                    self.assertEqual(r3["verdict"], "decided_needs_fact_review")
                    self.assertFalse(r3["official_recommendation"])
                    self.assertEqual(r3["winner"], "A")

                    # 4) Reversed-order cached replay back up to min_margin=0.20 -> cleanly too_close with ZERO stale review fields!
                    _, pv_rev_hi = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.20})
                    s4, r4 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.20, "consent": "pk-two-clips", "preview_token": pv_rev_hi["preview_token"]})
                    self.assertEqual(s4, 200, r4)
                    self.assertEqual(r4["verdict"], "too_close")
                    self.assertFalse(r4["official_recommendation"])
                    self.assertFalse(r4.get("fact_review_required"))
                    self.assertIsNone(r4.get("tentative_winner"))
                    self.assertFalse(r4["fact_verification"]["downgraded"])
                    self.assertEqual(r4["fact_verification"]["downgrade_triggers"], [])

                # 5) Legacy ledger record lacking fact_verification MUST report fact_verification_status='not_available_legacy'
                led = loop_memory.load_ledger(h.data_dir)
                for rec in led.get("pk_evidence") or []:
                    rec["payload"].pop("fact_verification", None)
                    rec["payload"].pop("fact_verification_status", None)
                loop_memory.save_ledger(h.data_dir, led)
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False):
                    _, pv_leg = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                    s5, r5 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv_leg["preview_token"]})
                    self.assertEqual(s5, 200, r5)
                    self.assertEqual(r5["fact_verification_status"], "not_available_legacy")
            finally:
                h.close()

    def test_rc2_p1_01_cross_side_clause_attribution_counterexamples(self):
        """P1-01: Cross-side mentions & comparative sentences MUST NOT pollute the opposite side."""
        # Counterexample 1: A card mentions "A无黑边，B有黑边" vs "A无黑边" -> 0 conflicts & 0 alerts on A!
        r1 = fv.reconcile_bidirectional_pk(
            window_sec=2.0,
            card_a_ab={"seen_0_2s": "A无黑边，B有黑边"},
            card_a_ba={"seen_0_2s": "A无黑边"},
            card_b_ab={"seen_0_2s": "B有黑边"},
            card_b_ba={"seen_0_2s": "B有黑边"},
            enable_probes=False,
        )
        self.assertEqual(r1["card_a_patch"]["fact_conflicts"], [])
        self.assertEqual(r1["card_a_patch"]["unilateral_alerts"], [])

        # Counterexample 2: Comparative negation "A比B少了黑屏停顿" -> 0 black_flash alerts on A or B!
        r2 = fv.reconcile_bidirectional_pk(
            window_sec=2.0,
            card_a_ab={"seen_0_2s": "节奏紧凑"},
            card_a_ba={"seen_0_2s": "节奏紧凑"},
            card_b_ab={"seen_0_2s": "节奏略慢"},
            card_b_ba={"seen_0_2s": "节奏略慢"},
            diff_reason_ab="A比B少了黑屏停顿",
            diff_reason_ba="A节奏更紧凑",
            enable_probes=False,
        )
        self.assertEqual([a for a in r2["card_a_patch"]["unilateral_alerts"] if a["claim_type"] == "black_flash"], [])
        self.assertEqual([a for a in r2["card_b_patch"]["unilateral_alerts"] if a["claim_type"] == "black_flash"], [])

        # Counterexample 3: "第一条无产品露出比第二条更自然" -> absence_claim ONLY on side A, NEVER side B!
        r3 = fv.reconcile_bidirectional_pk(
            window_sec=2.0,
            card_a_ab={"seen_0_2s": "近景摸头顶"},
            card_a_ba={"seen_0_2s": "近景摸头顶"},
            card_b_ab={"seen_0_2s": "甩发喷喷雾"},
            card_b_ba={"seen_0_2s": "甩发喷喷雾"},
            diff_reason_ab="第一条无产品露出比第二条更自然",
            diff_reason_ba="第二条更自然",
            enable_probes=False,
        )
        self.assertEqual(len([a for a in r3["card_a_patch"]["unilateral_alerts"] if a["claim_type"] == "absence_claim"]), 1)
        self.assertEqual([a for a in r3["card_b_patch"]["unilateral_alerts"] if a["claim_type"] == "absence_claim"], [])

    def test_rc2_p1_02_structured_3condition_downgrade_gate_all_5_counterexamples(self):
        """P1-02: All 5 structured 3-condition AND downgrade gate counterexamples."""
        comb_a = mm_engine.combine_swapped_pk(0.80, 0.20, id_a="A", id_b="B")

        # 1) A has letterbox conflict, diff_reason ONLY cites "B有黑边" -> MUST stay decided!
        r1 = fv.reconcile_bidirectional_pk(
            window_sec=2.0,
            card_a_ab={"seen_0_2s": "A有黑边"},
            card_a_ba={"seen_0_2s": "A全屏无黑边"},
            card_b_ab={"seen_0_2s": "B有黑边"},
            card_b_ba={"seen_0_2s": "B有黑边"},
            diff_reason_ab="B有黑边",
            diff_reason_ba="B有黑边",
            combined=comb_a,
            enable_probes=False,
        )
        self.assertEqual(r1["combined"]["verdict"], "decided")

        # 2) A has letterbox conflict, diff_reason is shared concession "两条均有黑边，A动作快" -> MUST stay decided!
        r2 = fv.reconcile_bidirectional_pk(
            window_sec=2.0,
            card_a_ab={"seen_0_2s": "A有黑边"},
            card_a_ba={"seen_0_2s": "A全屏无黑边"},
            card_b_ab={"seen_0_2s": "B有黑边"},
            card_b_ba={"seen_0_2s": "B有黑边"},
            diff_reason_ab="两条均有黑边，A动作快",
            diff_reason_ba="两条均有黑边，A动作快",
            combined=comb_a,
            enable_probes=False,
        )
        self.assertEqual(r2["combined"]["verdict"], "decided")

        # 3) A has pure-instrumental vs vocal-voiceover conflict, sole reason "A人声口播更留人" -> MUST downgrade!
        r3 = fv.reconcile_bidirectional_pk(
            window_sec=2.0,
            card_a_ab={"heard_0_2s": "纯伴奏未开唱"},
            card_a_ba={"heard_0_2s": "清晰人声口播"},
            card_b_ab={"heard_0_2s": "普通背景音"},
            card_b_ba={"heard_0_2s": "普通背景音"},
            diff_reason_ab="A人声口播更留人",
            diff_reason_ba="A人声口播更留人",
            combined=comb_a,
            enable_probes=False,
        )
        self.assertEqual(r3["combined"]["verdict"], "decided_needs_fact_review")

        # 4) A claims "全程静音", actual continuous loud audio refutes it, sole reason "A全程静音更适合通勤" -> MUST downgrade!
        r4 = fv.reconcile_bidirectional_pk(
            window_sec=2.0,
            card_a_ab={"heard_0_2s": "全程静音"},
            card_a_ba={"heard_0_2s": "画面清晰"},
            card_b_ab={"heard_0_2s": "声音较杂"},
            card_b_ba={"heard_0_2s": "声音较杂"},
            diff_reason_ab="A全程静音更适合通勤",
            diff_reason_ba="A更适合通勤",
            combined=comb_a,
            media_a=self.wav_loud_bgm,
            media_b=None,
            audio_observed_a=True,
        )
        self.assertEqual(r4["combined"]["verdict"], "decided_needs_fact_review")

        # 5) A ab="无黑屏" vs ba="有黑屏", real black flash verifies ba (refuting ab!), sole ab reason "A无黑屏所以更好" -> MUST downgrade!
        r5 = fv.reconcile_bidirectional_pk(
            window_sec=5.0,
            card_a_ab={"summary": "A无黑屏"},
            card_a_ba={"summary": "A有黑屏"},
            card_b_ab={"summary": "B普通画面"},
            card_b_ba={"summary": "B普通画面"},
            diff_reason_ab="A无黑屏所以更好",
            diff_reason_ba="A节奏稍快",
            combined=mm_engine.combine_swapped_pk(0.80, 0.20, id_a="A", id_b="B", window_label="前 5 秒"),
            media_a=self.clip_inset_flash,
            media_b=self.clip_clean_5s,
        )
        self.assertEqual(r5["combined"]["verdict"], "decided_needs_fact_review")
        self.assertTrue(any(t["trigger_kind"] == "refuted_conflict_pass" for t in r5["fact_verification"]["downgrade_triggers"]))

    def test_rc2_p1_03_letterbox_solid_black_5x2_strip_and_short_clip_black_flash(self):
        """P1-03: Solid black frames inconclusive, <0.2s short clip inconclusive, and 5x2 10-tile contact strip supported."""
        # 1) 64x64 10-frame pure solid black video
        black_64 = _encode_gray_video(
            self.tdp / "synth_solid_black_64.mp4", [bytes(64 * 64)] * 10, w=64, h=64, fps=15
        )
        pr_lb_blk = fv.probe_letterbox(black_64, window_sec=2.0)
        self.assertEqual(pr_lb_blk["status"], "inconclusive")
        self.assertFalse(pr_lb_blk["has_letterbox"])
        pr_bf_blk = fv.probe_black_flash(black_64, window_sec=2.0)
        self.assertEqual(pr_bf_blk["status"], "inconclusive")
        self.assertTrue(pr_bf_blk["continuous_black_screen"])
        self.assertFalse(pr_bf_blk["has_black_flash"])

        # 2) 15fps 2-frame clip (all pts < 0.20s) -> black_flash MUST return inconclusive (NOT refuted!)
        short_2f = _encode_gray_video(
            self.tdp / "synth_short_2f.mp4",
            [bytes(_make_textured_frame(64, 64, base=200)), bytes(64 * 64)],
            w=64, h=64, fps=15,
        )
        pr_bf_short = fv.probe_black_flash(short_2f, window_sec=2.0)
        self.assertEqual(pr_bf_short["status"], "inconclusive")
        self.assertEqual(pr_bf_short["inspected_post_fade_frames"], 0)

        # 3) 1080x768 5x2 10-tile contact strip where ONLY tile 1 has top/bot black bars
        sw52, sh52 = 1080, 768
        tw, th = sw52 // 5, sh52 // 2
        buf52 = bytearray(sw52 * sh52)
        for r_i in range(2):
            for c_i in range(5):
                is_first = (r_i == 0 and c_i == 0)
                for y in range(th):
                    gy = r_i * th + y
                    row_off = gy * sw52
                    is_bar = is_first and (y < 48 or y >= th - 48)
                    for x in range(tw):
                        gx = c_i * tw + x
                        buf52[row_off + gx] = 0 if is_bar else (140 + (((x + y) // 8) % 2) * 70)
        strip_5x2 = _encode_gray_jpg(self.tdp / "synth_5x2_tile1_lb.jpg", bytes(buf52), w=sw52, h=sh52)
        pr_5x2 = fv.probe_letterbox(strip_5x2, window_sec=5.0)
        self.assertEqual(pr_5x2["strip_layout_used"], "5x2")
        self.assertEqual(pr_5x2["frame_count"], 10)
        self.assertEqual(pr_5x2["status"], "verified")
        self.assertEqual(pr_5x2["coverage"], "partial_frames")
        self.assertEqual(pr_5x2["letterbox_frame_indices"], [1])

    def test_rc2_p1_04_audio_probe_corrupt_json_no_audio_silence_span_and_20_40ms_transient(self):
        """P1-04: Corrupt ffprobe JSON inconclusive; no-audio refutes noise/transient; silence spans verified accurately; 20-40ms transient detected."""
        # 1) Corrupt ffprobe JSON MUST return inconclusive (NEVER verified no-audio!)
        with mock.patch.object(fv, "_run_cmd_checked", return_value=(b"{corrupt json", "")):
            pr_bad = fv.probe_audio_onset(self.wav_delayed_onset, window_sec=2.0, claim_kind="auto")
            self.assertEqual(pr_bad["status"], "inconclusive")
            self.assertEqual(pr_bad["error_category"], "ffprobe_json_corrupt")

        # 2) Video with NO audio stream + transient/noise claim -> refuted (NEVER verified / promote_actionable!)
        pr_noaud_tr = fv.probe_audio_onset(self.clip_clean_5s, window_sec=2.0, claim_kind="transient")
        self.assertEqual(pr_noaud_tr["status"], "refuted")
        self.assertFalse(pr_noaud_tr["has_audio_stream"])
        rec_noaud = fv.reconcile_bidirectional_pk(
            window_sec=2.0,
            card_a_ab={"heard_0_2s": "开头有杂音"},
            card_a_ba={"heard_0_2s": "画面清晰"},
            card_b_ab={"heard_0_2s": "正常"},
            card_b_ba={"heard_0_2s": "正常"},
            media_a=self.clip_clean_5s,
            audio_observed_a=True,
        )
        na_alerts = [a for a in rec_noaud["card_a_patch"]["unilateral_alerts"] if a["claim_type"] == "audio_noise"]
        self.assertEqual(len(na_alerts), 1)
        self.assertEqual(na_alerts[0]["tech_status"], "refuted")
        self.assertNotEqual(na_alerts[0]["action"], "promote_actionable")

        # 3) 1.0s silent + 1.0s active sound: exact span verification
        pr_s1 = fv.probe_audio_onset(self.wav_delayed_onset, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前1秒完全静音")
        pr_s2 = fv.probe_audio_onset(self.wav_delayed_onset, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2秒完全静音")
        pr_sf = fv.probe_audio_onset(self.wav_delayed_onset, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="全程静音")
        self.assertEqual(pr_s1["status"], "verified")
        self.assertEqual(pr_s2["status"], "refuted")
        self.assertEqual(pr_sf["status"], "refuted")

        # 4) Sharp transient strictly inside 20-40ms (0-20ms silent, 20-40ms RMS ~ 3500, 40-200ms silent)
        tr_samples = [0] * 320 + [int(5000 * math.sin(2 * math.pi * 800 * (i / 16000.0))) for i in range(320)] + [0] * (16000 * 2 - 640)
        wav_tr2040 = _write_wav(self.tdp / "synth_tr_20_40ms.wav", tr_samples)
        pr_tr = fv.probe_audio_onset(wav_tr2040, window_sec=2.0, claim_kind="transient")
        self.assertTrue(pr_tr["transient_0_40ms"])
        self.assertGreater(pr_tr["rms_20_40ms"], 3000.0)
        self.assertEqual(pr_tr["status"], "verified")

    def test_rc2_p1_05_strict_half_open_window_bounds_excludes_2000ms(self):
        """P1-05: Strict [0.0, window_sec) bounds MUST exclude frame 30 at pts_s=2.000s."""
        w, h = 120, 214
        steady = bytes(_make_textured_frame(w, h, base=180))
        black = bytes(w * h)
        # Frames 0..29 (0.000s..1.933s) steady; frame 30 (2.000s) & 31 (2.067s) pure black hard cut
        clip_2000 = _encode_gray_video(
            self.tdp / "synth_boundary_2000ms.mp4", [steady] * 30 + [black, black], w=w, h=h, fps=15
        )
        pr_cut = fv.probe_shot_cuts(clip_2000, window_sec=2.0, absence_claim_text="候选2无产品露出")
        self.assertEqual(pr_cut["cuts"], [])
        self.assertEqual(pr_cut["tail_cuts"], [])
        self.assertFalse(pr_cut["needs_human_frame_glance"])
        pr_bf = fv.probe_black_flash(clip_2000, window_sec=2.0)
        self.assertEqual(pr_bf["full_frame_flashes"], [])
        self.assertFalse(pr_bf["has_black_flash"])

    def test_rc2_p1_06_reverse_diff_defects_clause_pause_silent_scrub_and_node_dom_render(self):
        """P1-06: Reverse diff_reason extracts all defects; clause-scoped pausing keeps unrelated clauses; silent scrub covers new fields; room.html NEVER renders paused tip as active."""
        # 1) Reverse diff_reason defects for side B ("候选1" in ba order!)
        r_rev = fv.reconcile_bidirectional_pk(
            window_sec=2.0,
            card_a_ab={"seen_0_2s": "正常画面"},
            card_a_ba={"seen_0_2s": "正常画面"},
            card_b_ab={"seen_0_2s": "正常画面"},
            card_b_ba={"seen_0_2s": "正常画面"},
            diff_reason_ab="候选1节奏更稳",
            diff_reason_ba="候选1有黑边、卡顿、爆音",
            enable_probes=False,
        )
        b_types = {a["claim_type"] for a in r_rev["card_b_patch"]["unilateral_alerts"]}
        self.assertTrue({"letterbox", "visual_glitch", "audio_noise"}.issubset(b_types))

        # 2) Clause-scoped pausing on conjunction ("并") & synonym ("没有产品")
        for tip_txt, paused_sub in (
            ("保持无产品露出并放大字幕", "无产品露出"),
            ("延续没有产品的画面，放大字幕", "没有产品"),
        ):
            res_p = fv.reconcile_bidirectional_pk(
                window_sec=2.0,
                card_a_ab={"seen_0_2s": "喷喷雾"},
                card_a_ba={"seen_0_2s": "喷喷雾"},
                card_b_ab={"seen_0_2s": "摸头顶", "one_line_edit_tip": tip_txt},
                card_b_ba={"seen_0_2s": "摸头顶", "one_line_edit_tip": ""},
                diff_reason_ab="候选2无产品露出",
                diff_reason_ba="候选1自然",
                media_b=self.clip_cut_1600,
            )
            tp = res_p["card_b_patch"]["tip_policy"]
            self.assertTrue(any(paused_sub in x["text"] for x in tp["paused_tips"]), tip_txt)
            self.assertTrue(any("放大字幕" in x["text"] for x in tp["active_tips"]), tip_txt)
            self.assertNotIn(paused_sub, " ".join(x["text"] for x in tp["active_tips"]))

        # 3) Silent-audio read sanitization covers edit_tips_by_pass, unilateral_alerts, fact_conflicts, tip_policy
        san = mm_engine.sanitize_pk_payload_read(
            {
                "source_has_audio_a": False,
                "source_has_audio_b": False,
                "side_by_side_cards": {
                    "A": {
                        "seen_0_2s": "画面清晰",
                        "edit_tips_by_pass": {"ab": "调大背景音乐音量", "ba": "放大顶部字幕"},
                        "unilateral_alerts": [
                            {"claim_type": "audio_noise", "quote": "有杂音", "source_pass": "ab"},
                            {"claim_type": "black_flash", "quote": "4.8秒闪黑", "source_pass": "ba"},
                            {"claim_type": "black_flash", "quote": "1.6秒闪黑", "source_pass": "ba"},
                        ],
                        "fact_conflicts": [
                            {"dimension": "audio_silence_vs_vocal", "ab_quote": "纯伴奏", "ba_quote": "开唱"},
                            {"dimension": "letterbox", "ab_quote": "有黑边", "ba_quote": "无黑边"},
                        ],
                        "tip_policy": {
                            "status": "active",
                            "active_tips": [{"text": "把BGM音量调大", "source_pass": "ab"}, {"text": "放大标题字号", "source_pass": "ba"}],
                            "paused_tips": [],
                            "suppressed_tips": [],
                        },
                    },
                    "B": {"seen_0_2s": "画面明亮"},
                },
            },
            has_audio_a=False,
            has_audio_b=False,
            window_sec=2.0,
        )
        ca_s = san["side_by_side_cards"]["A"]
        self.assertEqual(ca_s["edit_tips_by_pass"]["ab"], "")
        self.assertEqual(ca_s["edit_tips_by_pass"]["ba"], "放大顶部字幕")
        self.assertEqual([a["claim_type"] for a in ca_s["unilateral_alerts"]], ["black_flash"])
        self.assertEqual([c["dimension"] for c in ca_s["fact_conflicts"]], ["letterbox"])
        self.assertEqual([t["text"] for t in ca_s["tip_policy"]["active_tips"]], ["放大标题字号"])

        # 4) Actual Node.js DOM-stub execution of renderFactVerifyMeta from room.html
        if shutil.which("node"):
            html = (ROOT / "room.html").read_text(encoding="utf-8")
            m_fn = re.search(r"function renderFactVerifyMeta\(container,c,is5s\)\{.*?\n    \}", html, flags=re.S)
            self.assertIsNotNone(m_fn)
            js_harness = (
                "function node(tag, txt, cls){ return {tag, txt: txt||'', cls: cls||'', children: [], append(...xs){ this.children.push(...xs); } }; }\n"
                "function dump(n){ let out = n.txt ? [n.txt] : []; for(const ch of n.children){ out = out.concat(dump(ch)); } return out; }\n"
                + m_fn.group(0) + "\n"
                "const cPaused = {\n"
                "  one_line_edit_tip: '',\n"
                "  edit_tips_by_pass: {ab: '提前开唱', ba: '提前开唱'},\n"
                "  tip_policy: {status: 'paused_fact_conflict', active_tips: [], paused_tips: [{text: '提前开唱', status: 'paused_pending_verify'}], suppressed_tips: []},\n"
                "  unilateral_alerts: [],\n"
                "  fact_conflicts: [{dimension: 'shot_order', ab_quote: 'A切B', ba_quote: 'B切A', tech_status: 'inconclusive', evidence: {glance_timestamps_s: {pre_cut_ts_s: 1.27, cut_ts_s: 1.40, post_cut_ts_s: 1.67}}}],\n"
                "  tech_notes: []\n"
                "};\n"
                "const box1 = node('div'); renderFactVerifyMeta(box1, cPaused, true);\n"
                "console.log(JSON.stringify(dump(box1)));\n"
            )
            proc = subprocess.run(["node", "-e", js_harness], capture_output=True, text=True, encoding="utf-8", check=True, timeout=15)
            lines = json.loads(proc.stdout)
            joined = "\n".join(lines)
            self.assertNotIn("只改一处：提前开唱", joined)
            self.assertNotIn("可执行改镜建议：提前开唱", joined)
            self.assertIn("当前暂无可自动执行的改镜建议", joined)
            self.assertIn("暂停待核", joined)
            self.assertIn("原始双遍观察（仅留底，非当前行动建议）", joined)
            self.assertIn("1.40s", joined)

    def test_rc2_p2_probe_io_error_graceful_and_double_swap_roundtrip(self):
        """P2: Local temp I/O OSError degrades gracefully to inconclusive; double _swap_pk_payload round-trips cleanly."""
        with mock.patch.object(tempfile, "TemporaryDirectory", side_effect=OSError("readonly_fs")):
            for fn in (fv.probe_black_flash, fv.probe_letterbox, fv.probe_shot_cuts, fv.probe_audio_onset):
                out = fn(b"0" * 128)
                self.assertEqual(out["status"], "inconclusive")
                self.assertEqual(out["error_category"], "local_temp_io_error")

        orig = {
            "opening_a": "a" * 16,
            "opening_b": "b" * 16,
            "winner": "A",
            "tentative_winner": "A",
            "verdict": "decided_needs_fact_review",
            "official_recommendation": False,
            "reason": fv.build_fact_review_reason("A", [{"dimension": "absence_claim"}]),
            "diff_reason_ab": "开头A片节奏快，开头B片拖沓。",
            "diff_reason_ba": "开头B片拖沓，开头A片主体更清。",
            "side_by_side_cards": {
                "A": {
                    "seen_0_2s": "开头A片特写",
                    "pass_observations": {"ab": {"seen_0_2s": "开头A片正序"}, "ba": {"seen_0_2s": "开头A片换序"}},
                    "edit_tips_by_pass": {"ab": "开头A片正序建议", "ba": "开头A片换序建议"},
                    "unilateral_alerts": [{"claim_type": "black_flash", "quote": "开头A片闪黑", "source_pass": "ba", "tech_status": "verified"}],
                    "fact_conflicts": [{"dimension": "letterbox", "ab_polarity": "has_letterbox", "ba_polarity": "no_letterbox", "ab_quote": "开头A片有黑边", "ba_quote": "开头A片无黑边", "tech_status": "verified", "verified_pass": "ab"}],
                    "tip_policy": {"status": "paused_fact_conflict", "active_tips": [{"text": "保留开头A片特写", "source_pass": "ab", "status": "active"}], "paused_tips": [], "suppressed_tips": []},
                },
                "B": {
                    "seen_0_2s": "开头B片远景",
                    "pass_observations": {"ab": {"seen_0_2s": "开头B片正序"}, "ba": {"seen_0_2s": "开头B片换序"}},
                    "edit_tips_by_pass": {"ab": "开头B片正序建议", "ba": "开头B片换序建议"},
                    "unilateral_alerts": [],
                    "fact_conflicts": [],
                    "tip_policy": {"status": "active", "active_tips": [], "paused_tips": [], "suppressed_tips": []},
                },
            },
            "fact_verification": {
                "schema": "shine-pk-fact-verify-v1",
                "downgraded": True,
                "needs_human_frame_glance": True,
                "glance_timestamps_by_side": {"A": {"cut_ts_s": 1.6}},
                "side_summary": {
                    "A": {"unilateral_alerts": [{"claim_type": "black_flash", "source_pass": "ba", "tech_status": "verified", "quote": "开头A片闪黑"}], "fact_conflicts": []},
                    "B": {"unilateral_alerts": [], "fact_conflicts": []},
                },
                "downgrade_triggers": [{"side": "A", "dimension": "absence_claim", "source_pass": "ab", "in_diff_reason_ab": True, "in_diff_reason_ba": False}],
            },
        }
        once = loop_memory._swap_pk_payload(orig, oa="b" * 16, ob="a" * 16)
        self.assertEqual(once["winner"], "B")
        self.assertIn("偏选 B", once["reason"])
        self.assertNotIn("偏选 A", once["reason"])
        twice = loop_memory._swap_pk_payload(once, oa="a" * 16, ob="b" * 16)
        twice.pop("swapped_from_cached_order", None)
        self.assertEqual(twice, orig)

    # ------------------------------------------------------------------
    # RC3 Audit Regression Tests (P0-RC2-01, P1-RC2-01..08, P2-RC2-01)
    # ------------------------------------------------------------------

    def test_rc3_p0_01_swapped_cache_bare_ab_labels_and_semantic_invariance(self):
        """P0-RC2-01: Bare A/B labels flip cleanly without corrupting acronyms; swapped cache preserves decided_needs_fact_review & official_recommendation=False."""
        sample_p = {
            "opening_a": "a" * 16,
            "opening_b": "b" * 16,
            "winner": "B",
            "tentative_winner": "B",
            "verdict": "decided_needs_fact_review",
            "official_recommendation": False,
            "diff_reason_ab": "B无产品露出；AI模型与API测出A/B对比及AAC音轨在B站A级清晰。",
            "diff_reason_ba": "A无黑边，B有黑边；A good clip in MP4.",
            "side_by_side_cards": {
                "A": {"seen_0_2s": "A和B都有近景，A比B更好。"},
                "B": {"seen_0_2s": "B无产品露出"},
            },
        }
        sw = loop_memory._swap_pk_payload(sample_p, oa="b" * 16, ob="a" * 16)
        self.assertIn("A无产品露出", sw["diff_reason_ba"])
        self.assertIn("AI模型与API测出A/B对比及AAC音轨在B站A级清晰", sw["diff_reason_ba"])
        self.assertIn("B无黑边，A有黑边", sw["diff_reason_ab"])
        self.assertIn("A good clip in MP4.", sw["diff_reason_ab"])
        self.assertIn("B和A都有近景，B比A更好", sw["side_by_side_cards"]["B"]["seen_0_2s"])
        sw2 = loop_memory._swap_pk_payload(sw, oa="a" * 16, ob="b" * 16)
        self.assertEqual(sw2["diff_reason_ab"], sample_p["diff_reason_ab"])
        self.assertEqual(sw2["diff_reason_ba"], sample_p["diff_reason_ba"])

        # End-to-end swapped-cache invariance via web.py /personal/pk/compare
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                _, sa = h.post("/personal/pk/stage", self.clip_cut_1400.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                _, sb = h.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                calls = [0]

                def _stub_bare_ab(*a, **kw):
                    calls[0] += 1
                    if calls[0] == 1:
                        return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                            "p_first_better": 0.40,
                            "diff_reason": "B无产品露出",
                            "first_card": {"seen_0_2s": "A正常镜头", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提速"},
                            "second_card": {"seen_0_2s": "B近景摸头顶", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "保持无产品露出"},
                        }, ensure_ascii=False)}]}}]}
                    return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                        "p_first_better": 0.60,
                        "diff_reason": "B无产品露出",
                        "first_card": {"seen_0_2s": "B近景摸头顶", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮画面"},
                        "second_card": {"seen_0_2s": "A正常镜头", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提速"},
                    }, ensure_ascii=False)}]}}]}

                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_bare_ab):
                    _, pv_fwd = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                    st_f, r_f = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv_fwd["preview_token"]})
                    self.assertEqual(st_f, 200, r_f)
                    self.assertEqual(r_f["verdict"], "decided_needs_fact_review")
                    self.assertFalse(r_f["official_recommendation"])
                    self.assertEqual(r_f["winner"], "B")

                    # Swapped cached replay at SAME min_margin=0.03 MUST stay decided_needs_fact_review & official_recommendation=False!
                    _, pv_rev = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                    st_r, r_r = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv_rev["preview_token"]})
                    self.assertEqual(st_r, 200, r_r)
                    self.assertTrue(r_r["reused"])
                    self.assertEqual(r_r["outbound_calls"], 0)
                    self.assertEqual(r_r["verdict"], "decided_needs_fact_review")
                    self.assertFalse(r_r["official_recommendation"])
                    self.assertEqual(r_r["winner"], "A")
                    self.assertTrue(r_r["fact_review_required"])

                    # Swapped cached replay at high margin (0.20 > |0.40-0.50|=0.10) -> cleanly transitions to too_close without stale downgrade fields
                    _, pv_hi = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.20})
                    st_h, r_h = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.20, "consent": "pk-two-clips", "preview_token": pv_hi["preview_token"]})
                    self.assertEqual(st_h, 200, r_h)
                    self.assertEqual(r_h["verdict"], "too_close")
                    self.assertFalse(r_h["official_recommendation"])
                    self.assertFalse(r_h["fact_review_required"])
                    self.assertIsNone(r_h.get("tentative_winner"))
            finally:
                h.close()

    def test_rc3_p1_01_cross_side_clause_attribution_whitespace_and_subject_switch(self):
        """P1-RC2-01: Subject-switch ('另一条') & whitespace numbered labels ('候选 2', '第 2 条') NEVER leak opposite-side defects onto A."""
        for txt in ("A无黑边，另一条有黑边", "A无黑边，候选 2 有黑边", "A无黑边，第 2 条有黑边"):
            with self.subTest(txt=txt):
                res = fv.reconcile_bidirectional_pk(
                    window_sec=2.0,
                    card_a_ab={"seen_0_2s": txt},
                    card_a_ba={"seen_0_2s": "A全屏无黑边"},
                    card_b_ab={"seen_0_2s": "B上下黑边"},
                    card_b_ba={"seen_0_2s": "B上下黑边"},
                    diff_reason_ab="A全屏清晰且主体聚焦；B有黑边。",
                    diff_reason_ba="B有黑边；A全屏清晰且主体聚焦。",
                    combined=mm_engine.combine_swapped_pk(0.80, 0.20, id_a="A", id_b="B"),
                    enable_probes=False,
                )
                self.assertEqual(res["card_a_patch"]["fact_conflicts"], [])
                lb_a = [a for a in res["card_a_patch"]["unilateral_alerts"] if a["claim_type"] == "letterbox"]
                self.assertEqual(lb_a, [])
        # Subject-switch in diff_reason correctly attributes opposite clause to B, not A
        self.assertNotIn("有黑边", fv._extract_side_attributed_clauses("A无黑边，另一条有黑边", "A", "A", "B", pass_order="ab"))
        self.assertIn("有黑边", fv._extract_side_attributed_clauses("A无黑边，另一条有黑边", "B", "A", "B", pass_order="ab"))

    def test_rc3_p1_02_downgrade_gate_negations_winner_only_pillars_and_absence_lexicon(self):
        """P1-RC2-02: Polarity-strict negations never false-match; Condition 3 excludes shared & loser-praise clauses; all 5 absence variants unify."""
        # Part A: Negated claims MUST return False for positive defect polarities
        neg_cases = [
            ("letterbox", "has_letterbox", "A无黑边"),
            ("black_flash", "has_black_flash", "A没有黑屏"),
            ("audio_noise", "has_noise", "A无杂音"),
            ("audio_silence", "is_silent", "A不是静音"),
        ]
        for dim, pol, diff_txt in neg_cases:
            with self.subTest(part="A", dim=dim, diff_txt=diff_txt):
                self.assertFalse(
                    fv._claim_matches_side_diff(diff_txt, side="A", pass_order="ab", dim=dim, polarity=pol, id_a="A", id_b="B")
                )
                comb = mm_engine.combine_swapped_pk(0.80, 0.20, id_a="A", id_b="B")
                fv_mock = {
                    "schema": "shine-pk-fact-verify-v1",
                    "side_summary": {
                        "A": {"unilateral_alerts": [{"claim_type": dim, "source_pass": "ab", "tech_status": "refuted"}], "fact_conflicts": []},
                        "B": {"unilateral_alerts": [], "fact_conflicts": []},
                    },
                }
                adj = fv.adjudicate_combined_verdict(comb, fv_mock, diff_reason_ab=diff_txt, diff_reason_ba=diff_txt, id_a="A", id_b="B")
                self.assertEqual(adj["verdict"], "decided")

        # Part B: Condition 3 MUST exclude shared concessions ("A和B都有...") & loser praise ("候选1字幕更清楚，候选1构图更好")
        part_b_cases = [
            ("候选2无产品露出，A和B都有近景和大字字幕", "候选1无产品露出，A和B都有近景和大字字幕"),
            ("候选2无产品露出，候选1字幕更清楚，候选1构图更好", "候选1无产品露出，候选2字幕更清楚，候选2构图更好"),
        ]
        for dr_ab, dr_ba in part_b_cases:
            with self.subTest(part="B", dr_ab=dr_ab):
                res = fv.reconcile_bidirectional_pk(
                    window_sec=2.0,
                    card_a_ab={"seen_0_2s": "近景字幕"},
                    card_a_ba={"seen_0_2s": "近景字幕"},
                    card_b_ab={"seen_0_2s": "近景摸头顶"},
                    card_b_ba={"seen_0_2s": "近景摸头顶"},
                    diff_reason_ab=dr_ab,
                    diff_reason_ba=dr_ba,
                    combined=mm_engine.combine_swapped_pk(0.25, 0.75, id_a="A", id_b="B"),
                    media_a=None,
                    media_b=self.clip_cut_1600,
                )
                self.assertEqual(res["combined"]["verdict"], "decided_needs_fact_review")
                self.assertTrue(res["fact_verification"]["downgraded"])

        # Part C: All 5 absence lexicon variants trigger tail-cut glance + downgrade uniformly
        for phrase in ("没有产品", "未出现产品", "没露出产品", "无切镜", "一镜到底"):
            with self.subTest(part="C", phrase=phrase):
                res = fv.reconcile_bidirectional_pk(
                    window_sec=2.0,
                    card_a_ab={"seen_0_2s": "普通开场"},
                    card_a_ba={"seen_0_2s": "普通开场"},
                    card_b_ab={"seen_0_2s": f"候选2{phrase}"},
                    card_b_ba={"seen_0_2s": "自然开场"},
                    diff_reason_ab=f"候选2{phrase}，更自然",
                    diff_reason_ba="候选1更自然",
                    combined=mm_engine.combine_swapped_pk(0.25, 0.75, id_a="A", id_b="B"),
                    media_a=None,
                    media_b=self.clip_cut_1600,
                )
                self.assertTrue(res["fact_verification"]["needs_human_frame_glance"])
                self.assertEqual(res["combined"]["verdict"], "decided_needs_fact_review")

    def test_rc3_p1_03_four_frame_short_clip_single_post_fade_frame_inconclusive(self):
        """P1-RC2-03: 4-frame 15fps clips (only 1 post-fade frame @ 0.200s) MUST return inconclusive for BOTH all-black and all-bright."""
        with tempfile.TemporaryDirectory() as td:
            p_blk = pathlib.Path(td) / "four_black.mp4"
            p_brt = pathlib.Path(td) / "four_bright.mp4"
            _encode_gray_video(p_blk, [bytes([0] * (64 * 64)) for _ in range(4)], w=64, h=64, fps=15)
            _encode_gray_video(p_brt, [bytes([180] * (64 * 64)) for _ in range(4)], w=64, h=64, fps=15)
            out_blk = fv.probe_black_flash(p_blk, window_sec=2.0)
            out_brt = fv.probe_black_flash(p_brt, window_sec=2.0)
            self.assertEqual(out_blk["status"], "inconclusive", out_blk)
            self.assertEqual(out_blk["reason"], "insufficient_post_fade_frames")
            self.assertEqual(out_blk["inspected_post_fade_frames"], 1)
            self.assertEqual(out_brt["status"], "inconclusive", out_brt)
            self.assertEqual(out_brt["reason"], "insufficient_post_fade_frames")
            self.assertEqual(out_brt["inspected_post_fade_frames"], 1)

    def test_rc3_p1_04_silence_span_priority_chinese_numerals_and_short_audio_coverage(self):
        """P1-RC2-04: Explicit span precedes whole-clip words ('前1秒完全无声'->1.0s); Chinese numerals ('前两秒静音'->2.0s); 0.1s WAV returns inconclusive."""
        p1 = fv.probe_audio_onset(self.wav_delayed_onset, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前1秒完全无声")
        self.assertEqual(p1["claimed_silence_sec"], 1.0)
        self.assertEqual(p1["status"], "verified", p1)

        p2 = fv.probe_audio_onset(self.wav_delayed_onset, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前两秒静音")
        self.assertEqual(p2["claimed_silence_sec"], 2.0)
        self.assertEqual(p2["status"], "refuted", p2)

        p3 = fv.probe_audio_onset(self.wav_delayed_onset, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前一秒没声音")
        self.assertEqual(p3["claimed_silence_sec"], 1.0)
        self.assertEqual(p3["status"], "verified", p3)

        p_unk = fv.probe_audio_onset(self.wav_delayed_onset, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前几秒静音")
        self.assertIsNone(p_unk["claimed_silence_sec"])
        self.assertEqual(p_unk["status"], "inconclusive", p_unk)
        self.assertEqual(p_unk["reason"], "unparseable_silence_span")

        with tempfile.TemporaryDirectory() as td:
            wav_short = pathlib.Path(td) / "short_0_1s_silent.wav"
            _write_wav(wav_short, [0] * 1600)
            ps = fv.probe_audio_onset(wav_short, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2秒完全静音")
            self.assertEqual(ps["status"], "inconclusive", ps)
            self.assertIn("insufficient_audio_coverage", ps["reason"])
            ps1 = fv.probe_audio_onset(wav_short, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前1秒完全无声")
            self.assertEqual(ps1["status"], "inconclusive", ps1)
            self.assertIn("insufficient_audio_coverage", ps1["reason"])

    def test_rc3_p1_05_vfr_passthrough_pts_alignment_vs_cfr_2000ms_cutoff(self):
        """P1-RC2-05: VFR passthrough keeps exact 1:1 PTS-to-pixel alignment (detects 1.933s flash/cut); CFR 2.000s stays excluded; frame/PTS mismatch returns inconclusive."""
        ffmpeg = shutil.which("ffmpeg")
        self.assertIsNotNone(ffmpeg)
        with tempfile.TemporaryDirectory() as td:
            vfr_path = pathlib.Path(td) / "vfr_1933ms.mp4"
            cfr_path = pathlib.Path(td) / "cfr_2000ms.mp4"
            w, h = 64, 64
            # Codex exact VFR counterexample: 28 bright + 12 black frames with 1-frame PTS gap at N=15 -> first black frame @ 1.9333s (< 2.0s)
            raw_vfr = b"".join([bytes([180] * (w * h)) for _ in range(28)] + [bytes([0] * (w * h)) for _ in range(12)])
            subprocess.run(
                [
                    ffmpeg, "-nostdin", "-y", "-v", "error",
                    "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{w}x{h}", "-r", "15", "-i", "pipe:0",
                    "-vf", r"setpts=if(lt(N\,15)\,N\,N+1)",
                    "-fps_mode", "vfr", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(vfr_path),
                ],
                input=raw_vfr,
                check=True,
                timeout=30,
            )
            bf_vfr = fv.probe_black_flash(vfr_path, window_sec=2.0)
            sc_vfr = fv.probe_shot_cuts(vfr_path, window_sec=2.0)
            self.assertEqual(bf_vfr["status"], "verified", bf_vfr)
            self.assertTrue(bf_vfr["has_black_flash"])
            self.assertAlmostEqual(bf_vfr["full_frame_flashes"][0]["pts_s"], 1.933, delta=0.02)
            self.assertEqual(sc_vfr["status"], "verified", sc_vfr)
            self.assertTrue(sc_vfr["has_hard_cut"])
            self.assertAlmostEqual(sc_vfr["cuts"][0]["pts_s"], 1.933, delta=0.02)

            # CFR control: 30 bright + 10 black @ 15fps -> first black frame at exact 2.000s MUST remain excluded!
            _encode_gray_video(cfr_path, [bytes([180] * (64 * 64)) for _ in range(30)] + [bytes([0] * (64 * 64)) for _ in range(10)], w=64, h=64, fps=15)
            bf_cfr = fv.probe_black_flash(cfr_path, window_sec=2.0)
            sc_cfr = fv.probe_shot_cuts(cfr_path, window_sec=2.0)
            self.assertEqual(bf_cfr["status"], "refuted", bf_cfr)
            self.assertEqual(sc_cfr["status"], "refuted", sc_cfr)
            self.assertEqual(sc_cfr["cuts"], [])

            # Explicit decoded-frame vs probed-PTS mismatch MUST return inconclusive (never silently zip!)
            with mock.patch.object(fv, "_decode_gray_frames", return_value=bytes(64 * 96 * 3)):
                mm_bf = fv.probe_black_flash(vfr_path, window_sec=2.0)
                self.assertEqual(mm_bf["status"], "inconclusive", mm_bf)
                self.assertIn("frame_pts_mismatch", mm_bf["reason"])
            with mock.patch.object(fv, "_decode_gray_frames", return_value=bytes(214 * 120 * 3)):
                mm_sc = fv.probe_shot_cuts(vfr_path, window_sec=2.0)
                self.assertEqual(mm_sc["status"], "inconclusive", mm_sc)
                self.assertIn("frame_pts_mismatch", mm_sc["reason"])

    def test_rc3_p1_06_compound_tip_verified_quote_never_reactivates_paused_clause_and_node_dom(self):
        """P1-RC2-06: Compound tip '保持无产品露出并删掉黑屏' pauses '保持无产品露出' and promotes ONLY '删掉黑屏' (Python + live Node DOM)."""
        with tempfile.TemporaryDirectory() as td:
            # Build a 2s clip with BOTH a tail hard cut @ 1.600s AND a 1-frame full black flash @ 1.200s
            clip_both = pathlib.Path(td) / "tail_cut_plus_flash.mp4"
            lumas = [190] * 18 + [0] + [190] * 5 + [60] * 6  # flash @ frame 18 (1.200s), hard cut @ frame 24 (1.600s)
            _encode_gray_video(clip_both, [bytes([v] * (64 * 64)) for v in lumas], w=64, h=64, fps=15)
            res = fv.reconcile_bidirectional_pk(
                window_sec=2.0,
                card_a_ab={"seen_0_2s": "正常镜头"},
                card_a_ba={"seen_0_2s": "正常镜头"},
                card_b_ab={"seen_0_2s": "近景镜头", "one_line_edit_tip": "保持无产品露出并删掉黑屏"},
                card_b_ba={"seen_0_2s": "近景镜头", "one_line_edit_tip": "提亮画面"},
                diff_reason_ab="候选2无产品露出，更自然",
                diff_reason_ba="候选1更自然",
                combined=mm_engine.combine_swapped_pk(0.25, 0.75, id_a="A", id_b="B"),
                media_a=None,
                media_b=clip_both,
            )
            tp = res["card_b_patch"]["tip_policy"]
            active_texts = [x["text"] for x in tp["active_tips"]]
            paused_texts = [x["text"] for x in tp["paused_tips"]]
            self.assertTrue(any("保持无产品露出" in t for t in paused_texts), paused_texts)
            self.assertTrue(any("删掉黑屏" in t for t in active_texts), active_texts)
            for t in active_texts:
                self.assertNotIn("无产品露出", t, f"Paused clause leaked into active_tips: {active_texts}")

            if shutil.which("node"):
                card_b = fv.apply_card_patch({"seen_0_2s": "近景镜头"}, res["card_b_patch"], res["sanitized_tip_b"])
                html = (ROOT / "room.html").read_text(encoding="utf-8")
                m_fn = re.search(r"function renderFactVerifyMeta\(container,c,is5s\)\{.*?\n    \}", html, flags=re.S)
                self.assertIsNotNone(m_fn)
                js = (
                    "function node(tag, txt, cls){ return {tag, txt: txt||'', cls: cls||'', children: [], append(...xs){ this.children.push(...xs); } }; }\n"
                    "function dump(n){ let out = n.txt ? [n.txt] : []; for(const ch of n.children){ out = out.concat(dump(ch)); } return out; }\n"
                    + m_fn.group(0) + "\n"
                    f"const card = {json.dumps(card_b, ensure_ascii=False)};\n"
                    "const box = node('div'); renderFactVerifyMeta(box, card, false);\n"
                    "console.log(JSON.stringify(dump(box)));\n"
                )
                proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True, timeout=15)
                lines = json.loads(proc.stdout)
                act_lines = [ln for ln in lines if ln.startswith("当前可执行建议：")]
                self.assertEqual(len(act_lines), 1, lines)
                self.assertIn("删掉黑屏", act_lines[0])
                self.assertNotIn("无产品露出", act_lines[0])
                self.assertTrue(any("保持无产品露出" in ln and "争议事实" in ln for ln in lines), lines)

    def test_rc3_p1_07_swapped_cache_2s_observations_rendered_in_node_dom(self):
        """P1-RC2-07: Swapped 2s cached payload keeps top-level + pass_observations consistent AND room.html renders BOTH ab & ba observations."""
        orig = {
            "opening_a": "a" * 16,
            "opening_b": "b" * 16,
            "winner": "A",
            "verdict": "decided",
            "reason": "正反两次盲比方向一致且差距达标，更推荐 A（前 2 秒跳出风险更低）。",
            "diff_reason_ab": "",
            "diff_reason_ba": "",
            "side_by_side_cards": {
                "A": {
                    "seen_0_2s": "正拍树木",
                    "pass_observations": {"ab": {"seen_0_2s": "正拍树木"}, "ba": {"seen_0_2s": "逆拍车辆"}},
                },
                "B": {
                    "seen_0_2s": "正拍人物",
                    "pass_observations": {"ab": {"seen_0_2s": "正拍人物"}, "ba": {"seen_0_2s": "逆拍街景"}},
                },
            },
        }
        swapped = loop_memory._swap_pk_payload(orig, oa="b" * 16, ob="a" * 16)
        self.assertEqual(swapped["side_by_side_cards"]["A"]["seen_0_2s"], "逆拍街景")
        self.assertEqual(swapped["side_by_side_cards"]["B"]["seen_0_2s"], "逆拍车辆")
        # Double swap restores original verbatim
        restored = loop_memory._swap_pk_payload(swapped, oa="a" * 16, ob="b" * 16)
        restored.pop("swapped_from_cached_order", None)
        self.assertEqual(restored, orig)

        if shutil.which("node"):
            html = (ROOT / "room.html").read_text(encoding="utf-8")
            m_loop = re.search(
                r"for\(const c of cards\)\{\s*const rawVal=.*?grid\.append\(node\('div',abObs\|\|cleanTxt,cls\)\);\s*\}\s*\}",
                html,
                flags=re.S,
            )
            self.assertIsNotNone(m_loop, "Updated 2s observation cell rendering block not found in room.html")
            js = (
                "function node(tag, txt, cls){ return {tag, txt: txt||'', cls: cls||'', children: [], append(...xs){ this.children.push(...xs); } }; }\n"
                "function dump(n){ let out = n.txt ? [n.txt] : []; for(const ch of n.children){ out = out.concat(dump(ch)); } return out; }\n"
                "function renderFactVerifyMeta(){}\n"
                "const pk = true, key = 'seen_0_2s', cls = '';\n"
                f"const swappedCards = [{json.dumps(swapped['side_by_side_cards']['A'], ensure_ascii=False)}, {json.dumps(swapped['side_by_side_cards']['B'], ensure_ascii=False)}];\n"
                "let cards = swappedCards; const grid = node('div');\n"
                + m_loop.group(0) + "\n"
                "const legacyGrid = node('div'); cards = [{seen_0_2s: '旧版观察A'}, {seen_0_2s: '旧版观察B'}];\n"
                + m_loop.group(0).replace("grid.append", "legacyGrid.append") + "\n"
                "console.log(JSON.stringify({swapped: grid.children.map(dump), legacy: legacyGrid.children.map(dump)}));\n"
            )
            proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True, timeout=15)
            out = json.loads(proc.stdout)
            self.assertEqual(out["swapped"][0], ["逆拍街景", "换序观察：正拍人物"])
            self.assertEqual(out["swapped"][1], ["逆拍车辆", "换序观察：正拍树木"])
            self.assertEqual(out["legacy"], [["旧版观察A"], ["旧版观察B"]])

    def test_rc3_p1_08_no_audio_sanitizer_strips_new_vocal_onset_terms_and_node_dom(self):
        """P1-RC2-08: No-audio read sanitizer strips '开头直接开唱', '起音残留', '有人说话' across all fields while preserving '放大字幕' (Python + Node DOM)."""
        dirty = {
            "source_has_audio_a": False,
            "source_has_audio_b": True,
            "side_by_side_cards": {
                "A": {
                    "seen_0_2s": "正脸特写",
                    "heard_0_2s": "开头直接开唱",
                    "one_line_edit_tip": "放大字幕",
                    "pass_observations": {
                        "ab": {"seen_0_2s": "有人说话", "heard_0_2s": "起音残留", "one_line_edit_tip": "开头直接开唱"},
                        "ba": {"seen_0_2s": "正脸特写", "heard_0_2s": "有人说话", "one_line_edit_tip": "放大字幕"},
                    },
                    "edit_tips_by_pass": {"ab": "开头直接开唱", "ba": "放大字幕"},
                    "unilateral_alerts": [
                        {"claim_type": "audio_noise", "quote": "起音残留", "source_pass": "ab", "tech_status": "unprobed"},
                        {"claim_type": "black_flash", "quote": "有人说话且闪黑", "source_pass": "ab", "tech_status": "unprobed"},
                    ],
                    "fact_conflicts": [
                        {"dimension": "audio_silence_vs_vocal", "ab_quote": "开头直接开唱", "ba_quote": "无人说话", "tech_status": "inconclusive"},
                    ],
                    "tip_policy": {
                        "status": "active",
                        "active_tips": [
                            {"text": "开头直接开唱", "source_pass": "ab", "status": "active"},
                            {"text": "去掉起音残留", "source_pass": "ab", "status": "active"},
                            {"text": "有人说话先静音", "source_pass": "ab", "status": "active"},
                            {"text": "放大字幕", "source_pass": "ba", "status": "active"},
                        ],
                        "paused_tips": [{"text": "核查起音残留", "source_pass": "ab", "status": "paused_pending_verify"}],
                        "suppressed_tips": [],
                    },
                },
                "B": {"seen_0_2s": "全景画面", "heard_0_2s": "清晰旁白", "one_line_edit_tip": "拉近景别"},
            },
            "fact_verification": {
                "schema": "shine-pk-fact-verify-v1",
                "side_summary": {
                    "A": {
                        "unilateral_alerts": [{"claim_type": "audio_noise", "quote": "起音残留", "source_pass": "ab"}],
                        "fact_conflicts": [{"dimension": "audio_silence_vs_vocal", "ab_quote": "开头直接开唱", "ba_quote": "无人说话"}],
                    },
                    "B": {"unilateral_alerts": [], "fact_conflicts": []},
                },
            },
        }
        cleaned = mm_engine.sanitize_pk_payload_read(dirty, has_audio_a=False, has_audio_b=True, window_sec=2.0)
        ca = cleaned["side_by_side_cards"]["A"]
        ca_dump = json.dumps(ca, ensure_ascii=False)
        for bad in ("开唱", "起音", "说话"):
            self.assertNotIn(bad, ca_dump, f"Audio term '{bad}' leaked in sanitized card A: {ca_dump}")
        self.assertEqual([t["text"] for t in ca["tip_policy"]["active_tips"]], ["放大字幕"])
        # Pure audio alert ('起音残留') is stripped; mixed visual+audio alert ('有人说话且闪黑') strips
        # ONLY the ungrounded audio clause and preserves the valid visual defect ('闪黑')!
        fv_alerts_a = cleaned["fact_verification"]["side_summary"]["A"]["unilateral_alerts"]
        self.assertEqual([(a["claim_type"], a["quote"]) for a in fv_alerts_a], [("black_flash", "闪黑")])
        self.assertEqual(cleaned["fact_verification"]["side_summary"]["A"]["fact_conflicts"], [])

        if shutil.which("node"):
            html = (ROOT / "room.html").read_text(encoding="utf-8")
            m_fn = re.search(r"function renderFactVerifyMeta\(container,c,is5s\)\{.*?\n    \}", html, flags=re.S)
            self.assertIsNotNone(m_fn)
            js = (
                "function node(tag, txt, cls){ return {tag, txt: txt||'', cls: cls||'', children: [], append(...xs){ this.children.push(...xs); } }; }\n"
                "function dump(n){ let out = n.txt ? [n.txt] : []; for(const ch of n.children){ out = out.concat(dump(ch)); } return out; }\n"
                + m_fn.group(0) + "\n"
                f"const card = {json.dumps(ca, ensure_ascii=False)};\n"
                "const box = node('div'); renderFactVerifyMeta(box, card, false);\n"
                "console.log(JSON.stringify(dump(box)));\n"
            )
            proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True, timeout=15)
            joined = "\n".join(json.loads(proc.stdout))
            self.assertIn("放大字幕", joined)
            for bad in ("开唱", "起音", "说话"):
                self.assertNotIn(bad, joined, f"Audio term '{bad}' rendered in DOM: {joined}")

    def test_rc3_p2_01_legacy_fact_verification_status_on_both_compare_and_swapped(self):
        """P2-RC2-01: Legacy pre-v2.2.1 ledger records return fact_verification_status='not_available_legacy' on BOTH /personal/pk/compare AND /personal/pk/swapped."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                _, sa = h.post("/personal/pk/stage", self.clip_cut_1400.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                _, sb = h.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                op_a, op_b = sa["opening_sha16"], sb["opening_sha16"]
                model_id = "gemini-4-neon"
                ta = loop_memory.record_prepublish(
                    h.data_dir, opening_sha16=op_a, tier="tier3_flagship", predicted_pct=25.0,
                    account_scope="default", track="talk", model_id=model_id, provenance="server_sealed",
                )["record"]["ticket_id"]
                tb = loop_memory.record_prepublish(
                    h.data_dir, opening_sha16=op_b, tier="tier3_flagship", predicted_pct=30.0,
                    account_scope="default", track="talk", model_id=model_id, provenance="server_sealed",
                )["record"]["ticket_id"]
                legacy_payload = {
                    "opening_a": op_a,
                    "opening_b": op_b,
                    "source_has_audio_a": False,
                    "source_has_audio_b": False,
                    "raw_p_a_when_first": 0.78,
                    "raw_p_b_when_first": 0.22,
                    "winner": "A",
                    "verdict": "decided",
                    "official_recommendation": True,
                    "p_a_better": 0.78,
                    "p_ab": 0.78,
                    "p_ba_for_a": 0.78,
                    "min_margin": 0.03,
                    "diff_reason_ab": "A画面更稳",
                    "diff_reason_ba": "A画面更稳",
                    "side_by_side_cards": {"A": {"seen_0_2s": "近景"}, "B": {"seen_0_2s": "远景"}},
                }
                loop_memory.record_pk_evidence(
                    h.data_dir,
                    account_scope="default",
                    track="talk",
                    model_id=model_id,
                    protocol_version=mm_engine.PK_PROTOCOL_VERSION,
                    bank_sha=None,
                    rules_digest="none",
                    opening_a=op_a,
                    opening_b=op_b,
                    verdict_payload=legacy_payload,
                )
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False):
                    _, pv = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                    st_cmp, r_cmp = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv["preview_token"]})
                    self.assertEqual(st_cmp, 200, r_cmp)
                    self.assertEqual(r_cmp.get("fact_verification_status"), "not_available_legacy")

                st_sw, r_sw = h.post("/personal/pk/swapped", {"account_scope": "default", "ticket_a": ta, "ticket_b": tb})
                self.assertEqual(st_sw, 200, r_sw)
                self.assertEqual(r_sw.get("fact_verification_status"), "not_available_legacy")
                st_sw_rev, r_sw_rev = h.post("/personal/pk/swapped", {"account_scope": "default", "ticket_a": tb, "ticket_b": ta})
                self.assertEqual(st_sw_rev, 200, r_sw_rev)
                self.assertEqual(r_sw_rev.get("fact_verification_status"), "not_available_legacy")
            finally:
                h.close()

    # ------------------------------------------------------------------
    # RC4 Structural Audit Regression Tests (P0-RC3-01, P1-RC3-01..06, P2-RC3-01)
    # ------------------------------------------------------------------

    def test_rc4_p0_01_hyphenated_candidate_labels_and_swap_invariant_provenance(self):
        """P0-RC3-01: Unified candidate-label swap flips '候选B-无产品露出' cleanly while preserving A-roll/B-roll/A-B; single-swap Web route keeps official_recommendation=False."""
        flip = fv.flip_ab_candidate_labels
        self.assertEqual(flip("候选B-无产品露出"), "候选A-无产品露出")
        self.assertEqual(flip("候选 B-无产品露出"), "候选 A-无产品露出")
        self.assertEqual(flip("B-无产品露出"), "A-无产品露出")
        self.assertEqual(flip("A:有黑边，候选A—有黑边"), "B:有黑边，候选B—有黑边")
        # Must preserve English/technical tokens untouched
        keep = "AI与API支持A/B、A-B、B-A、A-roll、B-roll、AB测试、AAC、MP4、B站、A级及A good clip."
        self.assertEqual(flip(keep), keep)
        # Strict mathematical involution
        for s in ("候选B-无产品露出", "候选 B-无产品露出", "B-无产品露出", "A:有黑边", "候选A—有黑边", keep):
            self.assertEqual(flip(flip(s)), s)

        # Codex exact minimal single-swap verify() reproduction
        for reason in ("B无产品露出", "候选B-无产品露出", "候选 B-无产品露出", "B-无产品露出"):
            with self.subTest(reason=reason):
                alert = {
                    "claim_type": "absence_claim",
                    "source_pass": "ab",
                    "flag": "unverified_absence_after_tail_cut",
                    "tech_status": "inconclusive",
                }
                p = {
                    "diff_reason_ab": reason,
                    "diff_reason_ba": "主体清晰",
                    "fact_verification": {
                        "schema": "shine-pk-fact-verify-v1",
                        "needs_human_frame_glance": True,
                        "side_summary": {"A": {}, "B": {"unilateral_alerts": [alert]}},
                    },
                }
                q = loop_memory._swap_pk_payload(p, oa="b" * 16, ob="a" * 16)
                res_fwd = fv.adjudicate_combined_verdict(
                    {"verdict": "decided", "winner": "B"},
                    json.loads(json.dumps(p["fact_verification"], ensure_ascii=False)),
                    diff_reason_ab=p["diff_reason_ab"],
                    diff_reason_ba=p["diff_reason_ba"],
                )
                res_sw = fv.adjudicate_combined_verdict(
                    {"verdict": "decided", "winner": "A"},
                    json.loads(json.dumps(q["fact_verification"], ensure_ascii=False)),
                    diff_reason_ab=q["diff_reason_ab"],
                    diff_reason_ba=q["diff_reason_ba"],
                )
                self.assertEqual(res_fwd["verdict"], "decided_needs_fact_review")
                self.assertEqual(res_sw["verdict"], "decided_needs_fact_review")

        # End-to-end production Web route single-swap & margin-cycle invariance for "候选B-无产品露出"
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                _, sa = h.post("/personal/pk/stage", self.clip_cut_1400.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                _, sb = h.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                calls = [0]

                def _stub_hyphen(*a, **kw):
                    calls[0] += 1
                    if calls[0] == 1:
                        return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                            "p_first_better": 0.40,
                            "diff_reason": "候选B-无产品露出",
                            "first_card": {"seen_0_2s": "正常开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提速"},
                            "second_card": {"seen_0_2s": "近景摸头顶", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "保持无产品露出"},
                        }, ensure_ascii=False)}]}}]}
                    return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                        "p_first_better": 0.60,
                        "diff_reason": "候选B-无产品露出",
                        "first_card": {"seen_0_2s": "近景摸头顶", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮画面"},
                        "second_card": {"seen_0_2s": "正常开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提速"},
                    }, ensure_ascii=False)}]}}]}

                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_hyphen):
                    _, pv1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                    _, r1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                    self.assertEqual(r1["verdict"], "decided_needs_fact_review")
                    self.assertFalse(r1["official_recommendation"])
                    self.assertTrue(r1["fact_verification"]["side_summary"]["B"]["unilateral_alerts"][0]["matched_in_diff_reason"])

                    # Single-swap reversed cached replay at 0.03 MUST preserve decided_needs_fact_review & official_recommendation=False!
                    _, pv2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                    _, r2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                    self.assertTrue(r2["reused"])
                    self.assertEqual(r2["outbound_calls"], 0)
                    self.assertEqual(r2["verdict"], "decided_needs_fact_review")
                    self.assertFalse(r2["official_recommendation"])
                    self.assertEqual(r2["winner"], "A")
                    self.assertIn("候选A-无产品露出", r2["diff_reason_ba"])

                    # High margin -> too_close -> lower margin again -> MUST return decided_needs_fact_review
                    _, pv3 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.20})
                    _, r3 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.20, "consent": "pk-two-clips", "preview_token": pv3["preview_token"]})
                    self.assertEqual(r3["verdict"], "too_close")
                    self.assertFalse(r3["official_recommendation"])

                    _, pv4 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                    _, r4 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv4["preview_token"]})
                    self.assertEqual(r4["verdict"], "decided_needs_fact_review")
                    self.assertFalse(r4["official_recommendation"])
            finally:
                h.close()

    def test_rc4_p1_01_mid_clause_contrast_and_non_oscillating_anaphora(self):
        """P1-RC3-01: Mid-sentence contrast ('A无黑边但另一条有黑边') and repeated anaphora ('A无黑边，另一条有黑边，另一条还闪黑') NEVER oscillate back onto A."""
        for txt in ("A无黑边但另一条有黑边", "A无黑边，另一条有黑边，另一条还闪黑"):
            with self.subTest(txt=txt):
                extracted = fv._card_all_text({"seen_0_2s": txt}, side="A", pass_order="ab")
                self.assertEqual(extracted, "A无黑边")
                res = fv.reconcile_bidirectional_pk(
                    window_sec=2.0,
                    card_a_ab={"seen_0_2s": txt},
                    card_a_ba={"seen_0_2s": "A全屏无黑边"},
                    card_b_ab={"seen_0_2s": "B上下黑边"},
                    card_b_ba={"seen_0_2s": "B上下黑边"},
                    diff_reason_ab="A全屏主体清楚；B有黑边。",
                    diff_reason_ba="B有黑边；A全屏主体清楚。",
                    combined=mm_engine.combine_swapped_pk(0.80, 0.20, id_a="A", id_b="B"),
                    enable_probes=False,
                )
                self.assertEqual(res["card_a_patch"]["fact_conflicts"], [])
                self.assertEqual(res["card_a_patch"]["unilateral_alerts"], [])
        # Ambiguous unanchored anaphora MUST NOT be assigned to either side
        self.assertEqual(fv._extract_side_attributed_clauses("另一条有黑边", "A", "A", "B", pass_order="ab"), "")
        self.assertEqual(fv._extract_side_attributed_clauses("另一条有黑边", "B", "A", "B", pass_order="ab"), "")

    def test_rc4_p1_02_unified_negation_scope_with_modifiers(self):
        """P1-RC3-02: Negations with intervening modifiers ('A没黑边', 'A没有明显黑边', 'A没有任何杂音', 'A没有出现黑屏') return False & zero false alerts."""
        cases = [
            ("A没黑边", "letterbox", "has_letterbox"),
            ("A没有明显黑边", "letterbox", "has_letterbox"),
            ("A没有任何杂音", "audio_noise", "has_noise"),
            ("A没有出现黑屏", "black_flash", "has_black_flash"),
        ]
        for txt, dim, pol in cases:
            with self.subTest(txt=txt, dim=dim):
                self.assertFalse(
                    fv._claim_matches_side_diff(txt, side="A", pass_order="ab", dim=dim, polarity=pol, id_a="A", id_b="B")
                )
                res = fv.reconcile_bidirectional_pk(
                    window_sec=2.0,
                    card_a_ab={"seen_0_2s": txt},
                    card_a_ba={"seen_0_2s": "正常画面"},
                    card_b_ab={"seen_0_2s": "对比画面"},
                    card_b_ba={"seen_0_2s": "对比画面"},
                    diff_reason_ab=f"{txt}且主体聚焦",
                    diff_reason_ba="A主体聚焦",
                    combined=mm_engine.combine_swapped_pk(0.80, 0.20, id_a="A", id_b="B"),
                    enable_probes=False,
                )
                self.assertEqual([a for a in res["card_a_patch"]["unilateral_alerts"] if a["claim_type"] == dim], [])
        # Contrast boundary control: negation MUST stop at '但'
        self.assertTrue(
            fv._claim_matches_side_diff("A虽无字幕但有明显黑边", side="A", pass_order="ab", dim="letterbox", polarity="has_letterbox", id_a="A", id_b="B")
        )

    def test_rc4_p1_03_winner_directed_independent_pillars_and_anaphora(self):
        """P1-RC3-03: Loser anaphora praise ('另一条字幕更清楚，构图更好') & winner criticism ('B字幕更模糊，B构图更杂乱') MUST NOT rescue Condition 3."""
        for dr_ab, dr_ba in (
            ("候选2无产品露出，另一条字幕更清楚，构图更好", "候选1无产品露出，另一条字幕更清楚，构图更好"),
            ("候选2无产品露出，B字幕更模糊，B构图更杂乱", "候选1无产品露出，B字幕更模糊，B构图更杂乱"),
        ):
            with self.subTest(dr_ab=dr_ab):
                res = fv.reconcile_bidirectional_pk(
                    window_sec=2.0,
                    card_a_ab={"seen_0_2s": "近景字幕"},
                    card_a_ba={"seen_0_2s": "近景字幕"},
                    card_b_ab={"seen_0_2s": "近景摸头顶"},
                    card_b_ba={"seen_0_2s": "近景摸头顶"},
                    diff_reason_ab=dr_ab,
                    diff_reason_ba=dr_ba,
                    combined=mm_engine.combine_swapped_pk(0.30, 0.70, id_a="A", id_b="B"),
                    media_a=None,
                    media_b=self.clip_cut_1600,
                )
                self.assertEqual(res["combined"]["verdict"], "decided_needs_fact_review")
                self.assertTrue(res["fact_verification"]["downgraded"])

        # Positive controls: genuine winner support (including negated criticism) keeps decided
        for dr_ab, dr_ba in (
            ("候选2无产品露出，候选2字幕更清楚，候选2构图更好", "候选1无产品露出，候选1字幕更清楚，候选1构图更好"),
            ("候选2无产品露出，候选2画面不模糊、构图零拖沓", "候选1无产品露出，候选1画面不模糊、构图零拖沓"),
        ):
            with self.subTest(ctrl=dr_ab):
                res = fv.reconcile_bidirectional_pk(
                    window_sec=2.0,
                    card_a_ab={"seen_0_2s": "近景字幕"},
                    card_a_ba={"seen_0_2s": "近景字幕"},
                    card_b_ab={"seen_0_2s": "近景摸头顶"},
                    card_b_ba={"seen_0_2s": "近景摸头顶"},
                    diff_reason_ab=dr_ab,
                    diff_reason_ba=dr_ba,
                    combined=mm_engine.combine_swapped_pk(0.30, 0.70, id_a="A", id_b="B"),
                    media_a=None,
                    media_b=self.clip_cut_1600,
                )
                self.assertEqual(res["combined"]["verdict"], "decided")

    def test_rc4_p1_04_strict_silence_spans_no_widening_clamping_and_no_audio_coverage(self):
        """P1-RC3-04: Explicit spans ('前1秒钟完全无声', '前1秒是完全静音', '前1.9秒静音') never widen/clamp; '前几秒完全无声' inconclusive; 4-frame no-audio inconclusive."""
        self.assertEqual(fv._parse_claimed_silence_sec("前1秒钟完全无声", 2.0), (1.0, False))
        self.assertEqual(fv._parse_claimed_silence_sec("前1秒是完全静音", 2.0), (1.0, False))
        self.assertEqual(fv._parse_claimed_silence_sec("前几秒完全无声", 2.0), (None, False))
        self.assertEqual(fv._parse_claimed_silence_sec("前3秒完全静音", 2.0), (3.0, False))
        self.assertEqual(fv._parse_claimed_silence_sec("前1.9秒静音", 2.0), (1.9, False))

        p_zhong = fv.probe_audio_onset(self.wav_delayed_onset, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前1秒钟完全无声")
        self.assertEqual(p_zhong["status"], "verified", p_zhong)
        p_shi = fv.probe_audio_onset(self.wav_delayed_onset, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前1秒是完全静音")
        self.assertEqual(p_shi["status"], "verified", p_shi)
        p_indef = fv.probe_audio_onset(self.wav_delayed_onset, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前几秒完全无声")
        self.assertEqual(p_indef["status"], "inconclusive", p_indef)
        self.assertEqual(p_indef["reason"], "unparseable_silence_span")

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            # 2s pure-silent WAV claiming "前3秒完全静音" -> MUST return inconclusive (NEVER clamped to 2s!)
            wav_2s_silent = _write_wav(tdp / "silent_2s.wav", [0] * 32000)
            p_over = fv.probe_audio_onset(wav_2s_silent, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前3秒完全静音")
            self.assertEqual(p_over["claimed_silence_sec"], 3.0)
            self.assertEqual(p_over["status"], "inconclusive", p_over)
            self.assertIn("insufficient_audio_coverage", p_over["reason"])

            # 1.9s silent + 0.1s loud WAV claiming "前1.9秒静音" -> MUST return verified (NEVER widened to 2.0s!)
            samples_19 = [0] * int(1.9 * 16000) + [int(4000 * math.sin(2 * math.pi * 440 * (i / 16000.0))) for i in range(int(0.1 * 16000))]
            wav_19 = _write_wav(tdp / "silent_1_9s_loud_0_1s.wav", samples_19)
            p_19 = fv.probe_audio_onset(wav_19, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前1.9秒静音")
            self.assertEqual(p_19["claimed_silence_sec"], 1.9)
            self.assertEqual(p_19["status"], "verified", p_19)

            # 4-frame (0.267s) no-audio MP4 claiming "前2秒完全静音" -> MUST return inconclusive (media coverage < 2.0s!)
            mp4_4f = _encode_gray_video(tdp / "no_audio_4f.mp4", [bytes([160] * (64 * 64)) for _ in range(4)], w=64, h=64, fps=15)
            p_4f = fv.probe_audio_onset(mp4_4f, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2秒完全静音")
            self.assertEqual(p_4f["status"], "inconclusive", p_4f)
            self.assertIn("insufficient_media_coverage", p_4f["reason"])

    def test_rc4_p1_05_dual_video_stream_explicit_v0_binding(self):
        """P1-RC3-05: Dual-video-stream MP4 (v:0 64x64 clean + v:1 default 128x128 shifted flash@2.067s) binds 0:v:0 on both ffprobe & ffmpeg -> BOTH probes return refuted."""
        ffmpeg = shutil.which("ffmpeg")
        self.assertIsNotNone(ffmpeg)
        with tempfile.TemporaryDirectory() as td:
            dual_mp4 = pathlib.Path(td) / "dual_stream.mp4"
            vf = (
                r"[0:v]split[p][q];"
                r"[p]lut=y=180,format=yuv420p[a];"
                r"[q]scale=128:128,format=yuv420p,setpts=if(lt(N\,15)\,N\,N+2)[b]"
            )
            raw_in = bytes([180] * 4096 * 29) + bytes(4096 * 11)
            subprocess.run(
                [
                    ffmpeg, "-nostdin", "-y", "-v", "error",
                    "-f", "rawvideo", "-pix_fmt", "gray", "-s", "64x64", "-r", "15", "-i", "pipe:0",
                    "-filter_complex", vf,
                    "-map", "[a]", "-map", "[b]", "-fps_mode", "vfr",
                    "-c:v", "libx264", "-preset", "ultrafast",
                    "-disposition:v:0", "0", "-disposition:v:1", "default",
                    str(dual_mp4),
                ],
                input=raw_in,
                check=True,
                timeout=30,
            )
            bf = fv.probe_black_flash(dual_mp4, window_sec=2.0)
            sc = fv.probe_shot_cuts(dual_mp4, window_sec=2.0)
            self.assertEqual(bf["status"], "refuted", bf)
            self.assertFalse(bf["has_black_flash"])
            self.assertEqual(sc["status"], "refuted", sc)
            self.assertEqual(sc["cuts"], [])

    def test_rc4_p1_06_shared_auditory_detector_across_pk_fact_verify_and_mm_engine_node_dom(self):
        """P1-RC3-06: Shared auditory detector catches '短促的嗯', '咳嗽', '唱歌', '对白', '开唱', '起音残留', '有人说话' while preserving '放大字幕' & '字幕写着“有人说话”' (Python + Node DOM)."""
        audio_phrases = [
            "去掉开头短促的嗯",
            "去掉开头的咳嗽",
            "开头有人唱歌",
            "去掉开场的对白",
            "开头直接开唱",
            "起音残留",
            "有人说话",
        ]
        visual_phrases = [
            "放大字幕",
            "字幕写着“有人说话”",
        ]
        for s in audio_phrases:
            with self.subTest(audio=s):
                self.assertTrue(fv.has_auditory_claim(s), f"fv.has_auditory_claim missed: {s}")
                self.assertTrue(mm_engine._has_ungrounded_audio_claim(s), f"mm_engine missed: {s}")
        for s in visual_phrases:
            with self.subTest(visual=s):
                self.assertFalse(fv.has_auditory_claim(s), f"fv.has_auditory_claim false-hit visual: {s}")
                self.assertFalse(mm_engine._has_ungrounded_audio_claim(s), f"mm_engine false-hit visual: {s}")

        payload = {
            "source_has_audio_a": False,
            "source_has_audio_b": True,
            "side_by_side_cards": {
                "A": {
                    "seen_0_2s": "正脸近景",
                    "one_line_edit_tip": "放大字幕",
                    "edit_tips_by_pass": {"ab": "去掉开头短促的嗯", "ba": "放大字幕"},
                    "tip_policy": {
                        "status": "active",
                        "active_tips": [{"text": s, "source_pass": "ab", "status": "active"} for s in (audio_phrases + visual_phrases)],
                        "paused_tips": [],
                        "suppressed_tips": [],
                    },
                },
                "B": {"seen_0_2s": "全景"},
            },
        }
        cleaned = mm_engine.sanitize_pk_payload_read(payload, has_audio_a=False, has_audio_b=True, window_sec=2.0)
        ca = cleaned["side_by_side_cards"]["A"]
        self.assertEqual([t["text"] for t in ca["tip_policy"]["active_tips"]], visual_phrases)

        if shutil.which("node"):
            html = (ROOT / "room.html").read_text(encoding="utf-8")
            m_fn = re.search(r"function renderFactVerifyMeta\(container,c,is5s\)\{.*?\n    \}", html, flags=re.S)
            self.assertIsNotNone(m_fn)
            js = (
                "function node(tag, txt, cls){ return {tag, txt: txt||'', cls: cls||'', children: [], append(...xs){ this.children.push(...xs); } }; }\n"
                "function dump(n){ let out = n.txt ? [n.txt] : []; for(const ch of n.children){ out = out.concat(dump(ch)); } return out; }\n"
                + m_fn.group(0) + "\n"
                f"const card = {json.dumps(ca, ensure_ascii=False)};\n"
                "const box = node('div'); renderFactVerifyMeta(box, card, false);\n"
                "console.log(JSON.stringify(dump(box)));\n"
            )
            proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True, timeout=15)
            joined = "\n".join(json.loads(proc.stdout))
            self.assertIn("放大字幕", joined)
            self.assertIn("字幕写着“有人说话”", joined)
            for bad in ("短促的嗯", "咳嗽", "唱歌", "对白", "开唱", "起音"):
                self.assertNotIn(bad, joined, f"Audio phrase '{bad}' leaked into rendered DOM: {joined}")

    def test_rc4_p2_01_atomic_alert_quotes_on_verified_and_glance_badges_node_dom(self):
        """P2-RC3-01: Verified black_flash badge quotes ONLY '删掉黑屏' and glance absence badge quotes ONLY '保持无产品露出' (Python + Node DOM)."""
        with tempfile.TemporaryDirectory() as td:
            clip_both = pathlib.Path(td) / "tail_cut_plus_flash_p2.mp4"
            lumas = [190] * 18 + [0] + [190] * 5 + [60] * 6
            _encode_gray_video(clip_both, [bytes([v] * (64 * 64)) for v in lumas], w=64, h=64, fps=15)
            res = fv.reconcile_bidirectional_pk(
                window_sec=2.0,
                card_a_ab={"seen_0_2s": "正常镜头"},
                card_a_ba={"seen_0_2s": "正常镜头"},
                card_b_ab={"seen_0_2s": "近景镜头", "one_line_edit_tip": "保持无产品露出并删掉黑屏"},
                card_b_ba={"seen_0_2s": "近景镜头", "one_line_edit_tip": "提亮画面"},
                diff_reason_ab="候选2无产品露出，更自然",
                diff_reason_ba="候选1更自然",
                combined=mm_engine.combine_swapped_pk(0.25, 0.75, id_a="A", id_b="B"),
                media_a=None,
                media_b=clip_both,
            )
            alerts = {a["claim_type"]: a for a in res["card_b_patch"]["unilateral_alerts"]}
            self.assertEqual(alerts["black_flash"]["quote"], "删掉黑屏")
            self.assertEqual(alerts["black_flash"]["raw_quote"], "保持无产品露出并删掉黑屏")
            self.assertEqual(alerts["absence_claim"]["quote"], "保持无产品露出")

            if shutil.which("node"):
                card_b = fv.apply_card_patch({"seen_0_2s": "近景镜头"}, res["card_b_patch"], res["sanitized_tip_b"])
                html = (ROOT / "room.html").read_text(encoding="utf-8")
                m_fn = re.search(r"function renderFactVerifyMeta\(container,c,is5s\)\{.*?\n    \}", html, flags=re.S)
                self.assertIsNotNone(m_fn)
                js = (
                    "function node(tag, txt, cls){ return {tag, txt: txt||'', cls: cls||'', children: [], append(...xs){ this.children.push(...xs); } }; }\n"
                    "function dumpRows(n){ const rows=[]; for(const ch of n.children){ const flat=[]; (function rec(x){ if(x.txt)flat.push(x.txt); for(const k of x.children)rec(k); })(ch); rows.push(flat.join(' | ')); } return rows; }\n"
                    + m_fn.group(0) + "\n"
                    f"const card = {json.dumps(card_b, ensure_ascii=False)};\n"
                    "const box = node('div'); renderFactVerifyMeta(box, card, false);\n"
                    "console.log(JSON.stringify(dumpRows(box)));\n"
                )
                proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True, timeout=15)
                rows = json.loads(proc.stdout)
                verified_rows = [r for r in rows if "实测证实" in r]
                glance_rows = [r for r in rows if "尾段硬切待速览" in r]
                self.assertEqual(len(verified_rows), 1, rows)
                self.assertIn("删掉黑屏", verified_rows[0])
                self.assertNotIn("无产品露出", verified_rows[0])
                self.assertEqual(len(glance_rows), 1, rows)
                self.assertIn("保持无产品露出", glance_rows[0])
                self.assertNotIn("删掉黑屏", glance_rows[0])

    # ------------------------------------------------------------------
    # RC5 Airtight Regression Tests (P1-RC4-01..06, P2-RC4-01..02)
    # ------------------------------------------------------------------

    def test_rc5_p1_01_clause_level_audio_scrub_preserves_visual_fact_and_downgrade(self):
        """P1-RC4-01: Mixed visual+audio free text strips ONLY ungrounded audio clauses; production /personal/pk/compare keeps decided_needs_fact_review & official_recommendation=False across forward, swap, and margin cycle."""
        c1, why1 = mm_engine._verify_pk_free_text("B无产品露出，开头有人唱歌", window_sec=2.0, audio_policy="none")
        self.assertEqual(c1, "B无产品露出")
        self.assertIn("ungrounded_audio", why1)
        c2, why2 = mm_engine._verify_pk_free_text("调大BGM，放大字幕", window_sec=2.0, audio_policy="none")
        self.assertEqual(c2, "放大字幕")
        self.assertIn("ungrounded_audio", why2)
        c3, why3 = mm_engine._verify_pk_free_text("B无产品露出，字幕写着‘有人说话’", window_sec=2.0, audio_policy="none")
        self.assertEqual(c3, "B无产品露出，字幕写着‘有人说话’")
        self.assertEqual(why3, [])
        # Single-clause audio traps remain completely rejected
        self.assertEqual(mm_engine._verify_pk_free_text("B 片传来爆炸声", window_sec=2.0, audio_policy="none")[0], "")
        self.assertEqual(mm_engine._verify_pk_free_text("字幕写着“半价”但背景音乐太吵", window_sec=5.0, audio_policy="none")[0], "")

        # Production Web route /personal/pk/compare (first run + single swap + margin toggle)
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        for mixed_reason, expected_clean in (
            ("B无产品露出，开头有人唱歌", "B无产品露出"),
            ("B无产品露出，字幕写着‘有人说话’", "B无产品露出，字幕写着‘有人说话’"),
        ):
            with self.subTest(mixed_reason=mixed_reason), tempfile.TemporaryDirectory() as td:
                h = _LocalRoomHarness(pathlib.Path(td))
                try:
                    _, sa = h.post("/personal/pk/stage", self.clip_cut_1400.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                    _, sb = h.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                    calls = [0]

                    def _stub_mixed(*a, **kw):
                        calls[0] += 1
                        if calls[0] == 1:
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.40,
                                "diff_reason": mixed_reason,
                                "first_card": {"seen_0_2s": "正常镜头", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "调大BGM，放大字幕"},
                                "second_card": {"seen_0_2s": "近景摸头顶", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "保持无产品露出"},
                            }, ensure_ascii=False)}]}}]}
                        return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                            "p_first_better": 0.60,
                            "diff_reason": "主体清晰",
                            "first_card": {"seen_0_2s": "近景摸头顶", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮画面"},
                            "second_card": {"seen_0_2s": "正常镜头", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                        }, ensure_ascii=False)}]}}]}

                    with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                         mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_mixed):
                        _, pv1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                        _, r1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                        self.assertEqual(r1["diff_reason_ab"], expected_clean)
                        self.assertEqual(r1["verdict"], "decided_needs_fact_review")
                        self.assertFalse(r1["official_recommendation"])
                        self.assertEqual(r1["fact_verification"]["side_summary"]["B"]["unilateral_alerts"][0]["matched_diff_passes"], ["ab"])
                        # Mixed edit tip on A keeps visual clause "放大字幕" and drops "调大BGM"
                        self.assertEqual(r1["side_by_side_cards"]["A"]["one_line_edit_tip"], "放大字幕")

                        # Single swap cached replay MUST stay decided_needs_fact_review & official_recommendation=False
                        _, pv2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                        _, r2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                        self.assertTrue(r2["reused"])
                        self.assertEqual(r2["outbound_calls"], 0)
                        self.assertEqual(r2["verdict"], "decided_needs_fact_review")
                        self.assertFalse(r2["official_recommendation"])
                        self.assertEqual(r2["fact_verification"]["side_summary"]["A"]["unilateral_alerts"][0]["matched_diff_passes"], ["ba"])

                        # Margin toggle (0.20 -> too_close -> 0.03 -> decided_needs_fact_review)
                        _, pv3 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.20})
                        _, r3 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.20, "consent": "pk-two-clips", "preview_token": pv3["preview_token"]})
                        self.assertEqual(r3["verdict"], "too_close")
                        self.assertFalse(r3["official_recommendation"])
                        _, pv4 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                        _, r4 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv4["preview_token"]})
                        self.assertEqual(r4["verdict"], "decided_needs_fact_review")
                        self.assertFalse(r4["official_recommendation"])
                finally:
                    h.close()

    def test_rc5_p1_02_explicit_positive_winner_directed_condition3(self):
        """P1-RC4-02: Neutral ('B有字幕，B有构图') & negated/negative winner clauses MUST NOT rescue Condition 3; positive winner support keeps decided."""
        must_downgrade = [
            "候选2无产品露出，B有字幕，B有构图",
            "候选2无产品露出，B字幕不清楚，B构图不好",
            "候选2无产品露出，B字幕不清晰，B构图不合理",
            "候选2无产品露出，B字幕没有更清楚，B构图没有更好",
            "候选2无产品露出，B字幕很难读，B构图失衡",
            "候选2无产品露出，B字幕没优势，B构图也没优势",
        ]
        for dr_ab in must_downgrade:
            dr_ba = dr_ab.replace("候选2", "候选1")
            with self.subTest(must_downgrade=dr_ab):
                res = fv.reconcile_bidirectional_pk(
                    window_sec=2.0,
                    card_a_ab={"seen_0_2s": "普通开场"},
                    card_a_ba={"seen_0_2s": "普通开场"},
                    card_b_ab={"seen_0_2s": "近景摸头顶"},
                    card_b_ba={"seen_0_2s": "近景摸头顶"},
                    diff_reason_ab=dr_ab,
                    diff_reason_ba=dr_ba,
                    combined=mm_engine.combine_swapped_pk(0.40, 0.60, id_a="A", id_b="B"),
                    media_a=None,
                    media_b=self.clip_cut_1600,
                )
                self.assertEqual(res["combined"]["verdict"], "decided_needs_fact_review", dr_ab)
                self.assertTrue(res["fact_verification"]["downgraded"])

        # Positive controls: explicit winner praise OR loser criticism keeps decided
        for dr_ab, dr_ba in (
            ("候选2无产品露出，候选2字幕更清楚，候选2构图更好", "候选1无产品露出，候选1字幕更清楚，候选1构图更好"),
            ("候选2无产品露出，候选1字幕不清楚，候选1构图模糊", "候选1无产品露出，候选2字幕不清楚，候选2构图模糊"),
        ):
            with self.subTest(control=dr_ab):
                res = fv.reconcile_bidirectional_pk(
                    window_sec=2.0,
                    card_a_ab={"seen_0_2s": "普通开场"},
                    card_a_ba={"seen_0_2s": "普通开场"},
                    card_b_ab={"seen_0_2s": "近景摸头顶"},
                    card_b_ba={"seen_0_2s": "近景摸头顶"},
                    diff_reason_ab=dr_ab,
                    diff_reason_ba=dr_ba,
                    combined=mm_engine.combine_swapped_pk(0.40, 0.60, id_a="A", id_b="B"),
                    media_a=None,
                    media_b=self.clip_cut_1600,
                )
                self.assertEqual(res["combined"]["verdict"], "decided", dr_ab)

    def test_rc5_p1_03_whitespace_tolerant_contrast_and_subject_splitting(self):
        """P1-RC4-03: Spaces, full-width spaces, and newlines around contrast words cleanly split & attribute A vs B without losing B."""
        cases = [
            "A无黑边 但另一条有黑边",
            "A无黑边 但 另一条有黑边",
            "A无黑边 但B有黑边",
            "A无黑边\u3000但\u3000B有黑边",
            "A无黑边\n但B有黑边",
        ]
        for s in cases:
            with self.subTest(s=s):
                a_txt = fv._extract_side_attributed_clauses(s, "A", "A", "B", pass_order="ab", default_to_self=False)
                b_txt = fv._extract_side_attributed_clauses(s, "B", "A", "B", pass_order="ab", default_to_self=False)
                self.assertEqual(a_txt, "A无黑边")
                self.assertIn("有黑边", b_txt)
                self.assertNotIn("有黑边", a_txt)

        # End-to-end check on "A无黑边 但B有黑边" with clean non-letterbox media on B -> B letterbox refuted -> downgrades!
        res = fv.reconcile_bidirectional_pk(
            window_sec=2.0,
            card_a_ab={"seen_0_2s": "全屏主体"},
            card_a_ba={"seen_0_2s": "全屏主体"},
            card_b_ab={"seen_0_2s": "普通镜头"},
            card_b_ba={"seen_0_2s": "普通镜头"},
            diff_reason_ab="A无黑边 但B有黑边",
            diff_reason_ba="A更稳",
            combined=mm_engine.combine_swapped_pk(0.80, 0.20, id_a="A", id_b="B"),
            media_a=self.clip_cut_1400,
            media_b=self.clip_cut_1600,
        )
        b_lb = [a for a in res["card_b_patch"]["unilateral_alerts"] if a["claim_type"] == "letterbox"]
        self.assertEqual(len(b_lb), 1)
        self.assertEqual(b_lb[0]["tech_status"], "refuted")
        self.assertEqual(res["combined"]["verdict"], "decided_needs_fact_review")

    def test_rc5_p1_04_negation_scope_whitespace_and_strict_absence_targets(self):
        """P1-RC4-04: '未见/没发现/没有可见/没有明显 黑边/没有出现 黑屏' resolve negative; '未出现黑屏/黑边/卡顿' NEVER trigger absence_claim."""
        neg_cases = [
            ("A未见黑边", "letterbox", "has_letterbox"),
            ("A没发现黑边", "letterbox", "has_letterbox"),
            ("A没有可见黑边", "letterbox", "has_letterbox"),
            ("A没有明显 黑边", "letterbox", "has_letterbox"),
            ("A没有出现 黑屏", "black_flash", "has_black_flash"),
        ]
        for s, dim, pol in neg_cases:
            with self.subTest(neg=s):
                self.assertEqual(fv._extract_unilateral_defects(s, ""), [])
                self.assertFalse(fv._claim_matches_side_diff(s, side="A", pass_order="ab", dim=dim, polarity=pol, id_a="A", id_b="B"))

        # "未出现黑屏/黑边/卡顿" MUST NOT trigger absence_claim or tail-cut glance or downgrade!
        for s in ("A未出现黑屏", "A未出现黑边", "A未出现卡顿"):
            with self.subTest(non_absence=s):
                self.assertEqual(fv._extract_unilateral_defects(s, ""), [])
                res = fv.reconcile_bidirectional_pk(
                    window_sec=2.0,
                    card_a_ab={"seen_0_2s": s},
                    card_a_ba={"seen_0_2s": "主体清晰"},
                    card_b_ab={"seen_0_2s": "普通开场"},
                    card_b_ba={"seen_0_2s": "普通开场"},
                    diff_reason_ab=f"{s}，主体清晰",
                    diff_reason_ba="A主体清晰",
                    combined=mm_engine.combine_swapped_pk(0.80, 0.20, id_a="A", id_b="B"),
                    media_a=self.clip_cut_1600,
                    media_b=None,
                )
                self.assertEqual(res["card_a_patch"]["unilateral_alerts"], [])
                self.assertFalse(res["fact_verification"]["needs_human_frame_glance"])
                self.assertEqual(res["combined"]["verdict"], "decided")

        # Substantive controls still trigger absence_claim + tail-cut glance + downgrade
        for phrase in ("未出现产品", "没露出产品", "一镜到底", "无切镜"):
            with self.subTest(substantive=phrase):
                alerts = fv._extract_unilateral_defects(f"B{phrase}", "")
                self.assertEqual([a["claim_type"] for a in alerts], ["absence_claim"])

    def test_rc5_p1_05_exact_pcm_slicing_strict_coverage_and_explicit_spans(self):
        """P1-RC4-05: Explicit spans ('前1秒内', '开头1秒', '前一秒钟内', '前1秒为'); approx ('前1秒左右') inconclusive; exact sample slicing (1.95s/1.94s/1.05s verified); strict coverage (1.960s/2.04s/29f inconclusive, 30f verified)."""
        for s in ("前1秒内完全无声", "开头1秒完全无声", "前一秒钟内完全静音", "前1秒为完全静音"):
            with self.subTest(span=s):
                self.assertEqual(fv._parse_claimed_silence_sec(s, 2.0), (1.0, False))
                pr = fv.probe_audio_onset(self.wav_delayed_onset, window_sec=2.0, claim_kind="silence_vs_sound", claim_text=s)
                self.assertEqual(pr["status"], "verified", (s, pr))
        for s in ("前1秒左右完全无声", "前几秒完全无声"):
            with self.subTest(approx=s):
                self.assertEqual(fv._parse_claimed_silence_sec(s, 2.0), (None, False))
                pr = fv.probe_audio_onset(self.wav_delayed_onset, window_sec=2.0, claim_kind="silence_vs_sound", claim_text=s)
                self.assertEqual(pr["status"], "inconclusive", (s, pr))

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            # 1.95s silent (31200) + 0.05s loud (800) -> "前1.95秒静音" & "前1.94秒静音" MUST BOTH be verified!
            wav_195 = _write_wav(tdp / "s195.wav", [0] * 31200 + [8000] * 800)
            for claim in ("前1.95秒静音", "前1.94秒静音"):
                pr = fv.probe_audio_onset(wav_195, window_sec=2.0, claim_kind="silence_vs_sound", claim_text=claim)
                self.assertEqual(pr["status"], "verified", (claim, pr))

            # 1.05s silent (16800) + 0.95s loud (15200) -> "前1.05秒完全无声" MUST be verified!
            wav_105 = _write_wav(tdp / "s105.wav", [0] * 16800 + [8000] * 15200)
            pr_105 = fv.probe_audio_onset(wav_105, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前1.05秒完全无声")
            self.assertEqual(pr_105["status"], "verified", pr_105)

            # Strict coverage (NO 50ms forgiveness!): 1.960s (31360) silent WAV on "前2秒完全静音" -> inconclusive!
            wav_196 = _write_wav(tdp / "s196.wav", [0] * 31360)
            pr_196 = fv.probe_audio_onset(wav_196, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2秒完全静音")
            self.assertEqual(pr_196["status"], "inconclusive", pr_196)
            self.assertIn("insufficient_audio_coverage", pr_196["reason"])

            # 2.000s (32000) silent WAV on "前2.04秒静音" -> inconclusive!
            wav_200 = _write_wav(tdp / "s200.wav", [0] * 32000)
            pr_204 = fv.probe_audio_onset(wav_200, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2.04秒静音")
            self.assertEqual(pr_204["status"], "inconclusive", pr_204)
            self.assertIn("insufficient_audio_coverage", pr_204["reason"])

            # Strict no-audio video coverage (NO 100ms forgiveness!): 29f (1.933s) -> inconclusive, 30f (2.000s) -> verified!
            mp4_29 = _encode_gray_video(tdp / "no_aud_29f.mp4", [bytes([160] * 4096) for _ in range(29)], w=64, h=64, fps=15)
            mp4_30 = _encode_gray_video(tdp / "no_aud_30f.mp4", [bytes([160] * 4096) for _ in range(30)], w=64, h=64, fps=15)
            pr_29 = fv.probe_audio_onset(mp4_29, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2秒完全静音")
            pr_30 = fv.probe_audio_onset(mp4_30, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2秒完全静音")
            self.assertEqual(pr_29["status"], "inconclusive", pr_29)
            self.assertIn("insufficient_media_coverage", pr_29["reason"])
            self.assertEqual(pr_30["status"], "verified", pr_30)

    def test_rc5_p1_06_single_shared_auditory_detector_all_quotes_and_node_dom(self):
        """P1-RC4-06: Guaranteed FV == MM parity across all quote styles ('‘’', '“”', '\"\"', \"''\", '「」') and new auditory terms ('嗯哼', '在唱', '交谈', '掌声', '脚步声'), verified in Python + Node DOM."""
        visual_ok = [
            "放大字幕",
            "字幕写着‘有人说话’",
            "字幕写着“有人说话”",
            "字幕写着'有人说话'",
            '字幕写着"有人说话"',
            "画面文字写着「有人唱歌」",
        ]
        auditory_bad = [
            "去掉开头的嗯哼",
            "开头有人在唱",
            "开头有人在交谈",
            "去掉开头的掌声",
            "去掉开头的脚步声",
            "去掉开头短促的嗯",
            "去掉开头的咳嗽",
            "去掉开场的对白",
        ]
        for s in visual_ok:
            with self.subTest(visual=s):
                self.assertFalse(fv.has_auditory_claim(s), s)
                self.assertEqual(fv.has_auditory_claim(s), mm_engine._has_ungrounded_audio_claim(s), s)
        for s in auditory_bad:
            with self.subTest(audio=s):
                self.assertTrue(fv.has_auditory_claim(s), s)
                self.assertEqual(fv.has_auditory_claim(s), mm_engine._has_ungrounded_audio_claim(s), s)

        payload = {
            "source_has_audio_a": False,
            "source_has_audio_b": True,
            "side_by_side_cards": {
                "A": {
                    "seen_0_2s": "正脸近景",
                    "one_line_edit_tip": "调大BGM，放大字幕",
                    "edit_tips_by_pass": {"ab": "去掉开头的嗯哼，保留字幕写着‘有人说话’", "ba": "放大字幕"},
                    "tip_policy": {
                        "status": "active",
                        "active_tips": [{"text": s, "source_pass": "ab", "status": "active"} for s in (auditory_bad + ["放大字幕", "字幕写着‘有人说话’"])],
                        "paused_tips": [],
                        "suppressed_tips": [],
                    },
                },
                "B": {"seen_0_2s": "全景"},
            },
        }
        cleaned = mm_engine.sanitize_pk_payload_read(payload, has_audio_a=False, has_audio_b=True, window_sec=2.0)
        ca = cleaned["side_by_side_cards"]["A"]
        self.assertEqual(ca["one_line_edit_tip"], "放大字幕")
        self.assertEqual(ca["edit_tips_by_pass"]["ab"], "保留字幕写着‘有人说话’")
        self.assertEqual([t["text"] for t in ca["tip_policy"]["active_tips"]], ["放大字幕", "字幕写着‘有人说话’"])

        if shutil.which("node"):
            html = (ROOT / "room.html").read_text(encoding="utf-8")
            m_fn = re.search(r"function renderFactVerifyMeta\(container,c,is5s\)\{.*?\n    \}", html, flags=re.S)
            self.assertIsNotNone(m_fn)
            js = (
                "function node(tag, txt, cls){ return {tag, txt: txt||'', cls: cls||'', children: [], append(...xs){ this.children.push(...xs); } }; }\n"
                "function dump(n){ let out = n.txt ? [n.txt] : []; for(const ch of n.children){ out = out.concat(dump(ch)); } return out; }\n"
                + m_fn.group(0) + "\n"
                f"const card = {json.dumps(ca, ensure_ascii=False)};\n"
                "const box = node('div'); renderFactVerifyMeta(box, card, false);\n"
                "console.log(JSON.stringify(dump(box)));\n"
            )
            proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True, timeout=15)
            joined = "\n".join(json.loads(proc.stdout))
            self.assertIn("放大字幕", joined)
            self.assertIn("字幕写着‘有人说话’", joined)
            for bad in ("嗯哼", "有人在唱", "交谈", "掌声", "脚步声", "BGM"):
                self.assertNotIn(bad, joined, f"Auditory token '{bad}' leaked into DOM: {joined}")

    def test_rc5_p2_01_prefixed_technical_term_protection(self):
        """P2-RC4-01: Prefixed technical terms ('推荐B站视频', '推荐A级作品', '开头B站水印', '视频A级画质') remain unchanged while candidate labels still flip."""
        flip = fv.flip_ab_candidate_labels
        for keep in ("推荐B站视频", "推荐A级作品", "开头B站水印", "视频A级画质"):
            self.assertEqual(flip(keep), keep)
        mixed = "B-无产品露出，推荐B站视频，视频A级画质"
        swapped = flip(mixed)
        self.assertEqual(swapped, "A-无产品露出，推荐B站视频，视频A级画质")
        self.assertEqual(flip(swapped), mixed)
        # Candidate labels with hyphens/spaces still flip accurately
        self.assertEqual(flip("候选B-无产品露出"), "候选A-无产品露出")
        self.assertEqual(flip("候选 B-无产品露出"), "候选 A-无产品露出")

    def test_rc5_p2_02_multi_conjunction_atomic_quotes_and_clean_fallback_node_dom(self):
        """P2-RC4-02: Compound tips with '再/和/然后' extract atomic quotes per dimension; unsplittable mixed quotes fall back cleanly without leaking foreign dimensions (Python + Node DOM)."""
        for s in ("保持无产品露出再删掉黑屏", "保持无产品露出和删掉黑屏", "保持无产品露出然后删掉黑屏"):
            with self.subTest(compound=s):
                self.assertEqual(fv._extract_atomic_quote(s, "black_flash"), "删掉黑屏")
                self.assertEqual(fv._extract_atomic_quote(s, "absence_claim"), "保持无产品露出")
        # Unsplittable mixed string falls back to clean dimension labels rather than leaking foreign disputed clauses
        self.assertEqual(fv._extract_atomic_quote("保持无产品露出删掉黑屏", "black_flash"), "画面闪黑问题")
        self.assertEqual(fv._extract_atomic_quote("保持无产品露出删掉黑屏", "absence_claim"), "尾段画面变动待核")
        # Non-verb noun phrase with "和" stays intact
        self.assertEqual(fv._split_tip_clauses("放大真片字幕和曲线数字"), ["放大真片字幕和曲线数字"])

        with tempfile.TemporaryDirectory() as td:
            clip_both = pathlib.Path(td) / "tail_cut_plus_flash_rc5.mp4"
            lumas = [190] * 18 + [0] + [190] * 5 + [60] * 6
            _encode_gray_video(clip_both, [bytes([v] * 4096) for v in lumas], w=64, h=64, fps=15)
            res = fv.reconcile_bidirectional_pk(
                window_sec=2.0,
                card_a_ab={"seen_0_2s": "正常镜头"},
                card_a_ba={"seen_0_2s": "正常镜头"},
                card_b_ab={"seen_0_2s": "近景镜头", "one_line_edit_tip": "保持无产品露出再删掉黑屏"},
                card_b_ba={"seen_0_2s": "近景镜头", "one_line_edit_tip": "提亮画面"},
                diff_reason_ab="候选2无产品露出，更自然",
                diff_reason_ba="候选1更自然",
                combined=mm_engine.combine_swapped_pk(0.25, 0.75, id_a="A", id_b="B"),
                media_a=None,
                media_b=clip_both,
            )
            if shutil.which("node"):
                card_b = fv.apply_card_patch({"seen_0_2s": "近景镜头"}, res["card_b_patch"], res["sanitized_tip_b"])
                html = (ROOT / "room.html").read_text(encoding="utf-8")
                m_fn = re.search(r"function renderFactVerifyMeta\(container,c,is5s\)\{.*?\n    \}", html, flags=re.S)
                self.assertIsNotNone(m_fn)
                js = (
                    "function node(tag, txt, cls){ return {tag, txt: txt||'', cls: cls||'', children: [], append(...xs){ this.children.push(...xs); } }; }\n"
                    "function dumpRows(n){ const rows=[]; for(const ch of n.children){ const flat=[]; (function rec(x){ if(x.txt)flat.push(x.txt); for(const k of x.children)rec(k); })(ch); rows.push(flat.join(' | ')); } return rows; }\n"
                    + m_fn.group(0) + "\n"
                    f"const card = {json.dumps(card_b, ensure_ascii=False)};\n"
                    "const box = node('div'); renderFactVerifyMeta(box, card, false);\n"
                    "console.log(JSON.stringify(dumpRows(box)));\n"
                )
                proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True, timeout=15)
                rows = json.loads(proc.stdout)
                v_rows = [r for r in rows if "实测证实" in r]
                g_rows = [r for r in rows if "尾段硬切待速览" in r]
                self.assertEqual(len(v_rows), 1, rows)
                self.assertIn("删掉黑屏", v_rows[0])
                self.assertNotIn("无产品露出", v_rows[0])
                self.assertEqual(len(g_rows), 1, rows)
                self.assertIn("保持无产品露出", g_rows[0])
                self.assertNotIn("删掉黑屏", g_rows[0])

    # ------------------------------------------------------------------
    # RC6 Structural Regression Tests (P1-RC5-01..08)
    # ------------------------------------------------------------------

    def test_rc6_p1_07_decoupled_display_fallback_preserves_tail_cut_flag_and_pauses_unsplittable_tip_node_dom(self):
        """P1-RC5-07: Display fallback quote NEVER feeds back into probe_shot_cuts or leaks into active_tips; unsplittable compound tip pauses cleanly; '后删' splits cleanly (Web + swap + Node DOM)."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            clip_both = tdp / "tail_cut_plus_flash_rc6.mp4"
            # 15fps 30f: frames 0..17 bright (190), frame 18 (1.20s) black flash (0), frames 19..23 bright (190), frames 24..29 tail cut (60 @ 1.60s)
            lumas = [190] * 18 + [0] + [190] * 5 + [60] * 6
            _encode_gray_video(clip_both, [bytes([v] * 4096) for v in lumas], w=64, h=64, fps=15)

            for tip_txt, expect_active_del in (
                ("保持无产品露出删掉黑屏", False),
                ("保持无产品露出后删掉黑屏", True),
            ):
                with self.subTest(tip_txt=tip_txt), tempfile.TemporaryDirectory() as htd:
                    h = _LocalRoomHarness(pathlib.Path(htd))
                    try:
                        _, sa = h.post("/personal/pk/stage", self.clip_cut_1400.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        _, sb = h.post("/personal/pk/stage", clip_both.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        calls = [0]

                        def _stub_both(*a, **kw):
                            calls[0] += 1
                            if calls[0] == 1:
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                    "p_first_better": 0.35,
                                    "diff_reason": "B无产品露出",
                                    "first_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                    "second_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": tip_txt},
                                }, ensure_ascii=False)}]}}]}
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.65,
                                "diff_reason": "主体清晰",
                                "first_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮画面"},
                                "second_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                            }, ensure_ascii=False)}]}}]}

                        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                             mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_both):
                            _, pv1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                            self.assertEqual(r1["verdict"], "decided_needs_fact_review")
                            self.assertFalse(r1["official_recommendation"])
                            b_alerts = r1["fact_verification"]["side_summary"]["B"]["unilateral_alerts"]
                            abs_al = [x for x in b_alerts if x.get("claim_type") == "absence_claim"]
                            self.assertEqual(len(abs_al), 1, b_alerts)
                            self.assertEqual(abs_al[0].get("flag"), "unverified_absence_after_tail_cut")

                            # Swapped cache replay MUST preserve verdict & official_recommendation=False
                            _, pv2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                            self.assertTrue(r2["reused"])
                            self.assertEqual(r2["verdict"], "decided_needs_fact_review")
                            self.assertFalse(r2["official_recommendation"])

                            # Live Node.js DOM render of card B: active advice MUST NEVER leak compound tip or display fallback
                            card_b = r1["side_by_side_cards"]["B"]
                            if shutil.which("node"):
                                html = (ROOT / "room.html").read_text(encoding="utf-8")
                                m_fn = re.search(r"function renderFactVerifyMeta\(container,c,is5s\)\{.*?\n    \}", html, flags=re.S)
                                self.assertIsNotNone(m_fn)
                                js = (
                                    "function node(tag, txt, cls){ return {tag, txt: txt||'', cls: cls||'', children: [], append(...xs){ this.children.push(...xs); } }; }\n"
                                    "function dumpRows(n){ const rows=[]; for(const ch of n.children){ const flat=[]; (function rec(x){ if(x.txt)flat.push(x.txt); for(const k of x.children)rec(k); })(ch); rows.push(flat.join(' | ')); } return rows; }\n"
                                    + m_fn.group(0) + "\n"
                                    f"const card = {json.dumps(card_b, ensure_ascii=False)};\n"
                                    "const box = node('div'); renderFactVerifyMeta(box, card, false);\n"
                                    "console.log(JSON.stringify(dumpRows(box)));\n"
                                )
                                proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True, timeout=15)
                                rows = json.loads(proc.stdout)
                                active_rows = [r for r in rows if r.startswith("当前可执行建议：")]
                                for ar in active_rows:
                                    self.assertNotIn("保持无产品露出删掉黑屏", ar)
                                    self.assertNotIn("保持无产品露出", ar)
                                    self.assertNotIn("画面闪黑问题", ar)
                                    self.assertNotIn("尾段画面变动待核", ar)
                                if expect_active_del:
                                    self.assertTrue(any("删掉黑屏" in ar for ar in active_rows), rows)
                    finally:
                        h.close()

    def test_rc6_p1_04_object_before_verb_absence_claims_web_e2e(self):
        """P1-RC5-04: Object-before-verb absence claims ('B产品未出现', 'B商品未出现', 'B产品未露出') downgrade via Web route, while 'B未出现黑屏'/'B黑屏未出现' stay clean."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        for dr in ("B产品未出现", "B商品未出现", "B产品未露出"):
            with self.subTest(absence_obv=dr), tempfile.TemporaryDirectory() as td:
                h = _LocalRoomHarness(pathlib.Path(td))
                try:
                    _, sa = h.post("/personal/pk/stage", self.clip_cut_1400.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                    _, sb = h.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                    calls = [0]

                    def _stub_obv(*a, **kw):
                        calls[0] += 1
                        if calls[0] == 1:
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.40,
                                "diff_reason": dr,
                                "first_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                                "second_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                            }, ensure_ascii=False)}]}}]}
                        return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                            "p_first_better": 0.60,
                            "diff_reason": "主体清晰",
                            "first_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                            "second_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                        }, ensure_ascii=False)}]}}]}

                    with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                         mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_obv):
                        _, pv = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                        _, r = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv["preview_token"]})
                        self.assertEqual(r["verdict"], "decided_needs_fact_review", dr)
                        self.assertFalse(r["official_recommendation"], dr)
                        b_al = r["fact_verification"]["side_summary"]["B"]["unilateral_alerts"]
                        self.assertEqual([x["claim_type"] for x in b_al], ["absence_claim"])
                        self.assertEqual(b_al[0].get("flag"), "unverified_absence_after_tail_cut")
                finally:
                    h.close()

        # Negative controls: technical defects must NOT trigger absence_claim
        for clean_s in ("B未出现黑屏", "B未出现黑边", "B未出现卡顿", "B黑屏未出现", "B黑边未出现"):
            with self.subTest(clean=clean_s):
                self.assertEqual(fv._extract_unilateral_defects(clean_s, ""), [])

    def test_rc6_p1_01_visual_clause_after_audio_and_mid_clause_qie_web_e2e(self):
        """P1-RC5-01: '开头有人唱歌，但B无产品露出' and 'B无产品露出且开头有人唱歌' retain 'B无产品露出' across Web first+swap with decided_needs_fact_review & official_recommendation=False."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        for raw_dr in ("开头有人唱歌，但B无产品露出", "B无产品露出且开头有人唱歌"):
            clean_txt, why = mm_engine._verify_pk_free_text(raw_dr, window_sec=2.0, audio_policy="none")
            self.assertEqual(clean_txt, "B无产品露出", raw_dr)
            self.assertIn("ungrounded_audio", why)
            with self.subTest(raw_dr=raw_dr), tempfile.TemporaryDirectory() as td:
                h = _LocalRoomHarness(pathlib.Path(td))
                try:
                    _, sa = h.post("/personal/pk/stage", self.clip_cut_1400.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                    _, sb = h.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                    calls = [0]

                    def _stub_qie(*a, **kw):
                        calls[0] += 1
                        if calls[0] == 1:
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.40,
                                "diff_reason": raw_dr,
                                "first_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "调大BGM且放大字幕"},
                                "second_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "保持无产品露出"},
                            }, ensure_ascii=False)}]}}]}
                        return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                            "p_first_better": 0.60,
                            "diff_reason": "主体清晰",
                            "first_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮画面"},
                            "second_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                        }, ensure_ascii=False)}]}}]}

                    with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                         mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_qie):
                        _, pv1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                        _, r1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                        self.assertEqual(r1["diff_reason_ab"], "B无产品露出")
                        self.assertEqual(r1["verdict"], "decided_needs_fact_review")
                        self.assertFalse(r1["official_recommendation"])
                        self.assertEqual(r1["fact_verification"]["side_summary"]["B"]["unilateral_alerts"][0]["matched_diff_passes"], ["ab"])
                        self.assertEqual(r1["side_by_side_cards"]["A"]["one_line_edit_tip"], "放大字幕")

                        _, pv2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                        _, r2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                        self.assertTrue(r2["reused"])
                        self.assertEqual(r2["verdict"], "decided_needs_fact_review")
                        self.assertFalse(r2["official_recommendation"])
                        self.assertEqual(r2["fact_verification"]["side_summary"]["A"]["unilateral_alerts"][0]["matched_diff_passes"], ["ba"])
                finally:
                    h.close()

    def test_rc6_p1_08_agent_bridge_5s_clause_level_audio_scrub(self):
        """P1-RC5-08: agent_bridge.combine_agent_pk_5s uses clause-level audio cleanup on 5s no-audio videos (B tail cut @ 4.000s)."""
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            # Two 5s no-audio 15fps (75f) clips: A steady (160), B hard-cuts at 4.000s (frame 60: 190 -> 45)
            clip_a_5s = _encode_gray_video(tdp / "a5.mp4", [bytes([160] * 4096) for _ in range(75)], w=64, h=64, fps=15)
            clip_b_5s = _encode_gray_video(
                tdp / "b5.mp4",
                [bytes([190] * 4096) for _ in range(60)] + [bytes([45] * 4096) for _ in range(15)],
                w=64, h=64, fps=15,
            )
            man_a = {"opening_sha16": "aaaa1111aaaa1111", "source_has_audio_5s": False, "clip_5s_path": str(clip_a_5s)}
            man_b = {"opening_sha16": "bbbb2222bbbb2222", "source_has_audio_5s": False, "clip_5s_path": str(clip_b_5s)}

            res1 = agent_bridge.combine_agent_pk_5s(
                a_id="A", b_id="B", a_manifest=man_a, b_manifest=man_b,
                fwd_eval={
                    "p_first_better": 0.35, "diff_reason": "B无产品露出，开头有人唱歌",
                    "first_summary": "普通镜头", "second_summary": "近景开场",
                    "first_edit_tip": "调大BGM，放大字幕", "second_edit_tip": "保持无产品露出",
                },
                rev_eval={
                    "p_first_better": 0.65, "diff_reason": "主体清晰",
                    "first_summary": "近景开场", "second_summary": "普通镜头",
                    "first_edit_tip": "提亮画面", "second_edit_tip": "放大字幕",
                },
            )
            self.assertEqual(res1["diff_reason_ab"], "B无产品露出")
            self.assertEqual(res1["card_a"]["one_line_edit_tip"], "放大字幕")
            self.assertEqual(res1["combined"]["verdict"], "decided_needs_fact_review")
            self.assertFalse(res1["official_recommendation"])
            b_al = res1["fact_verification"]["side_summary"]["B"]["unilateral_alerts"]
            self.assertEqual(b_al[0]["matched_diff_passes"], ["ab"])
            self.assertEqual(b_al[0].get("flag"), "unverified_absence_after_tail_cut")

            res2 = agent_bridge.combine_agent_pk_5s(
                a_id="A", b_id="B", a_manifest=man_a, b_manifest=man_b,
                fwd_eval={
                    "p_first_better": 0.35, "diff_reason": "B无产品露出，字幕写着‘有人说话’",
                    "first_summary": "普通镜头", "second_summary": "近景开场",
                    "first_edit_tip": "放大字幕", "second_edit_tip": "保持无产品露出",
                },
                rev_eval={
                    "p_first_better": 0.65, "diff_reason": "主体清晰",
                    "first_summary": "近景开场", "second_summary": "普通镜头",
                    "first_edit_tip": "提亮画面", "second_edit_tip": "放大字幕",
                },
            )
            self.assertEqual(res2["diff_reason_ab"], "B无产品露出，字幕写着‘有人说话’")
            self.assertEqual(res2["combined"]["verdict"], "decided_needs_fact_review")
            self.assertFalse(res2["official_recommendation"])

    def test_rc6_p1_03_newline_preserves_anchor_for_contrast_anaphora(self):
        """P1-RC5-03: Newlines before contrast/anaphora ('A无黑边\\n但另一条有黑边', 'A无黑边 但\\n另一条有黑边') preserve anchor_side -> B letterbox detected & refuted on Web route."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        for text in ("A无黑边\n但另一条有黑边", "A无黑边 但\n另一条有黑边"):
            with self.subTest(text=text):
                segs = fv._segment_attributed_clauses(text, "A", "B", pass_order="ab", default_side=None)
                self.assertEqual(segs, [("A无黑边", "A"), ("但另一条有黑边", "B")], segs)
                a_txt = fv._extract_side_attributed_clauses(text, "A", "A", "B", pass_order="ab", default_to_self=False)
                b_txt = fv._extract_side_attributed_clauses(text, "B", "A", "B", pass_order="ab", default_to_self=False)
                self.assertEqual(a_txt, "A无黑边")
                self.assertEqual(b_txt, "但另一条有黑边")

                with tempfile.TemporaryDirectory() as td:
                    h = _LocalRoomHarness(pathlib.Path(td))
                    try:
                        _, sa = h.post("/personal/pk/stage", self.clip_cut_1400.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        _, sb = h.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        calls = [0]

                        def _stub_nl(*a, **kw):
                            calls[0] += 1
                            if calls[0] == 1:
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                    "p_first_better": 0.78,
                                    "diff_reason": text,
                                    "first_card": {"seen_0_2s": "全屏主体", "heard_0_2s": "", "felt_first_reaction": "干净", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "保持"},
                                    "second_card": {"seen_0_2s": "普通画面", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                }, ensure_ascii=False)}]}}]}
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.22,
                                "diff_reason": "另一条更干净",
                                "first_card": {"seen_0_2s": "普通画面", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                "second_card": {"seen_0_2s": "全屏主体", "heard_0_2s": "", "felt_first_reaction": "干净", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "保持"},
                            }, ensure_ascii=False)}]}}]}

                        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                             mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_nl):
                            _, pv = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv["preview_token"]})
                            self.assertEqual(r["verdict"], "decided_needs_fact_review", text)
                            self.assertFalse(r["official_recommendation"], text)
                            b_lb = [x for x in r["fact_verification"]["side_summary"]["B"]["unilateral_alerts"] if x["claim_type"] == "letterbox"]
                            self.assertEqual(len(b_lb), 1, r["fact_verification"])
                            self.assertEqual(b_lb[0]["tech_status"], "refuted")
                    finally:
                        h.close()

    def test_rc6_p1_02_hedging_and_post_positive_negative_suffixes_condition3_web_e2e(self):
        """P1-RC5-02: Hedged praise ('谈不上清晰', '未必更清晰', '没有丝毫优势') & post-positive negatives ('清晰度不足', '稳定性不足') MUST downgrade across Web forward + swap; positive control stays decided."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        must_downgrade = [
            "B无产品露出，B字幕谈不上清晰，B构图谈不上合理",
            "B无产品露出，B字幕清晰度不足，B构图稳定性不足",
            "B无产品露出，B字幕未必更清晰，B构图未必更好",
            "B无产品露出，B字幕没有丝毫优势，B构图也没有丝毫优势",
        ]
        for dr_ab in must_downgrade:
            with self.subTest(hedged=dr_ab), tempfile.TemporaryDirectory() as td:
                h = _LocalRoomHarness(pathlib.Path(td))
                try:
                    _, sa = h.post("/personal/pk/stage", self.clip_cut_1400.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                    _, sb = h.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                    calls = [0]

                    def _stub_h(*a, **kw):
                        calls[0] += 1
                        if calls[0] == 1:
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.40,
                                "diff_reason": dr_ab,
                                "first_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                                "second_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                            }, ensure_ascii=False)}]}}]}
                        return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                            "p_first_better": 0.60,
                            "diff_reason": dr_ab.replace("B", "A"),
                            "first_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                            "second_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                        }, ensure_ascii=False)}]}}]}

                    with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                         mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_h):
                        _, pv1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                        _, r1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                        self.assertEqual(r1["verdict"], "decided_needs_fact_review", dr_ab)
                        self.assertFalse(r1["official_recommendation"], dr_ab)

                        _, pv2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                        _, r2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                        self.assertTrue(r2["reused"])
                        self.assertEqual(r2["verdict"], "decided_needs_fact_review", dr_ab)
                        self.assertFalse(r2["official_recommendation"], dr_ab)
                finally:
                    h.close()

        # Positive control stays decided + official_recommendation=True
        res_ok = fv.reconcile_bidirectional_pk(
            window_sec=2.0,
            card_a_ab={"seen_0_2s": "普通开场"},
            card_a_ba={"seen_0_2s": "普通开场"},
            card_b_ab={"seen_0_2s": "近景开场"},
            card_b_ba={"seen_0_2s": "近景开场"},
            diff_reason_ab="候选2无产品露出，候选2字幕更清楚，候选2构图更好",
            diff_reason_ba="候选1无产品露出，候选1字幕更清楚，候选1构图更好",
            combined=mm_engine.combine_swapped_pk(0.40, 0.60, id_a="A", id_b="B"),
            media_a=None,
            media_b=self.clip_cut_1600,
        )
        self.assertEqual(res_ok["combined"]["verdict"], "decided")

    def test_rc6_p1_05_subwindow_anti_widening_and_zero_tolerance_coverage(self):
        """P1-RC5-05: '开头的1秒'/'开头的第一秒'/'前面1秒'/'开场的1秒' parse to 1.0s; unparseable positional+秒 NEVER widens to full window; 0-sample WAV & 1e-6 MP4 coverage."""
        for s in ("开头的1秒完全无声", "开头的第一秒完全无声", "前面1秒完全无声", "开场的1秒完全静音"):
            with self.subTest(span=s):
                self.assertEqual(fv._parse_claimed_silence_sec(s, 2.0), (1.0, False))
                pr = fv.probe_audio_onset(self.wav_delayed_onset, window_sec=2.0, claim_kind="silence_vs_sound", claim_text=s)
                self.assertEqual(pr["status"], "verified", (s, pr))

        # Hard anti-widening invariant: ANY unparseable sub-window phrase with '秒' MUST return (None, False) -> inconclusive!
        for unp in ("开头的某几秒完全无声", "第2-3秒完全无声", "前半截1秒多完全无声", "前几秒完全无声"):
            with self.subTest(unparseable=unp):
                self.assertEqual(fv._parse_claimed_silence_sec(unp, 2.0), (None, False))
                pr = fv.probe_audio_onset(self.wav_delayed_onset, window_sec=2.0, claim_kind="silence_vs_sound", claim_text=unp)
                self.assertEqual(pr["status"], "inconclusive", (unp, pr))

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            # Zero-tolerance WAV PCM coverage: 1.998s (31968 samples < 32000) MUST be inconclusive for '前2秒完全静音'!
            wav_1998 = _write_wav(tdp / "s1998.wav", [0] * 31968)
            pr_1998 = fv.probe_audio_onset(wav_1998, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2秒完全静音")
            self.assertEqual(pr_1998["status"], "inconclusive", pr_1998)
            self.assertIn("insufficient_audio_coverage", pr_1998["reason"])

            # Exact 2.000s (32000 samples) silent WAV MUST be verified for '前2秒完全静音'!
            wav_2000 = _write_wav(tdp / "s2000.wav", [0] * 32000)
            pr_2000 = fv.probe_audio_onset(wav_2000, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2秒完全静音")
            self.assertEqual(pr_2000["status"], "verified", pr_2000)

            # Zero-ms-forgiveness no-audio video coverage: 2.000s (30f @ 15fps) MP4 on '前2.004秒静音' -> inconclusive, '前2秒完全静音' -> verified!
            mp4_30 = _encode_gray_video(tdp / "no_aud_30f_rc6.mp4", [bytes([160] * 4096) for _ in range(30)], w=64, h=64, fps=15)
            pr_2004 = fv.probe_audio_onset(mp4_30, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2.004秒静音")
            self.assertEqual(pr_2004["status"], "inconclusive", pr_2004)
            self.assertEqual(pr_2004["claimed_silence_sec"], 2.004)
            self.assertIn("insufficient_media_coverage", pr_2004["reason"])
            pr_2000_v = fv.probe_audio_onset(mp4_30, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2秒完全静音")
            self.assertEqual(pr_2000_v["status"], "verified", pr_2000_v)

    def test_rc6_p1_06_dialogue_monologue_volume_verbs_shared_auditory_node_dom(self):
        """P1-RC5-06: '对话', '独白', volume verbs ('调小一点') flagged identically in FV & MM and stripped in live Node DOM while quoted subtitles & '放大字幕' survive."""
        bad_terms = [
            "把开头的对话调小一点",
            "把开头的独白调小一点",
            "开头讲解太快",
            "降噪处理开场音轨",
        ]
        good_terms = [
            "放大字幕",
            "字幕写着‘有人说话’",
        ]
        for s in bad_terms:
            self.assertTrue(fv.has_auditory_claim(s), s)
            self.assertTrue(mm_engine._has_ungrounded_audio_claim(s), s)
        for s in good_terms:
            self.assertFalse(fv.has_auditory_claim(s), s)
            self.assertFalse(mm_engine._has_ungrounded_audio_claim(s), s)

        payload = {
            "source_has_audio_a": False,
            "source_has_audio_b": True,
            "side_by_side_cards": {
                "A": {
                    "seen_0_2s": "正脸近景",
                    "one_line_edit_tip": "把开头的对话调小一点，放大字幕",
                    "edit_tips_by_pass": {"ab": "把开头的独白调小一点，保留字幕写着‘有人说话’", "ba": "放大字幕"},
                    "tip_policy": {
                        "status": "active",
                        "active_tips": [{"text": s, "source_pass": "ab", "status": "active"} for s in (bad_terms + good_terms)],
                        "paused_tips": [],
                        "suppressed_tips": [],
                    },
                },
                "B": {"seen_0_2s": "全景"},
            },
        }
        cleaned = mm_engine.sanitize_pk_payload_read(payload, has_audio_a=False, has_audio_b=True, window_sec=2.0)
        ca = cleaned["side_by_side_cards"]["A"]
        self.assertEqual(ca["one_line_edit_tip"], "放大字幕")
        self.assertEqual(ca["edit_tips_by_pass"]["ab"], "保留字幕写着‘有人说话’")
        self.assertEqual([t["text"] for t in ca["tip_policy"]["active_tips"]], good_terms)

        if shutil.which("node"):
            html = (ROOT / "room.html").read_text(encoding="utf-8")
            m_fn = re.search(r"function renderFactVerifyMeta\(container,c,is5s\)\{.*?\n    \}", html, flags=re.S)
            self.assertIsNotNone(m_fn)
            js = (
                "function node(tag, txt, cls){ return {tag, txt: txt||'', cls: cls||'', children: [], append(...xs){ this.children.push(...xs); } }; }\n"
                "function dump(n){ let out = n.txt ? [n.txt] : []; for(const ch of n.children){ out = out.concat(dump(ch)); } return out; }\n"
                + m_fn.group(0) + "\n"
                f"const card = {json.dumps(ca, ensure_ascii=False)};\n"
                "const box = node('div'); renderFactVerifyMeta(box, card, false);\n"
                "console.log(JSON.stringify(dump(box)));\n"
            )
            proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True, timeout=15)
            joined = "\n".join(json.loads(proc.stdout))
            self.assertIn("放大字幕", joined)
            self.assertIn("字幕写着‘有人说话’", joined)
            for leaked in ("对话", "独白", "讲解", "降噪"):
                self.assertNotIn(leaked, joined, f"Auditory token '{leaked}' leaked into DOM: {joined}")

    # ------------------------------------------------------------------
    # RC7 Mechanical Hardening Regression Tests (P1-RC6-01..06)
    # ------------------------------------------------------------------

    def test_rc7_p1_01_bingwei_and_shared_subject_across_web2s_web5s_and_agent5s(self):
        """P1-RC6-01: '并未' is protected from '并' splitting & dropped audio clauses carry forward leading candidate subject across Web 2s, Web 5s Gemini, and Agent 5s."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        self.assertEqual(
            mm_engine._verify_pk_free_text("B产品并未出现且开头有人唱歌", window_sec=2.0, audio_policy="none")[0],
            "B产品并未出现",
        )
        self.assertEqual(
            mm_engine._verify_pk_free_text("B开头有人唱歌且无产品露出", window_sec=2.0, audio_policy="none")[0],
            "B无产品露出",
        )
        self.assertEqual(
            mm_engine._verify_pk_free_text("B开头有人唱歌，但无产品露出", window_sec=2.0, audio_policy="none")[0],
            "B无产品露出",
        )

        # 1. Production Web 2s (/personal/pk/compare) first + single swap
        for raw_dr, exp_clean in (
            ("B产品并未出现且开头有人唱歌", "B产品并未出现"),
            ("B开头有人唱歌且无产品露出", "B无产品露出"),
            ("B开头有人唱歌，但无产品露出", "B无产品露出"),
        ):
            with self.subTest(web2s=raw_dr), tempfile.TemporaryDirectory() as td:
                h = _LocalRoomHarness(pathlib.Path(td))
                try:
                    _, sa = h.post("/personal/pk/stage", self.clip_cut_1400.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                    _, sb = h.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                    calls = [0]

                    def _stub_2s(*a, **kw):
                        calls[0] += 1
                        if calls[0] == 1:
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.40, "diff_reason": raw_dr,
                                "first_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                                "second_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                            }, ensure_ascii=False)}]}}]}
                        return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                            "p_first_better": 0.60, "diff_reason": "主体清晰",
                            "first_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                            "second_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                        }, ensure_ascii=False)}]}}]}

                    with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                         mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_2s):
                        _, pv1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                        _, r1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                        self.assertEqual(r1["diff_reason_ab"], exp_clean)
                        self.assertEqual(r1["verdict"], "decided_needs_fact_review")
                        self.assertFalse(r1["official_recommendation"])
                        self.assertEqual(r1["fact_verification"]["side_summary"]["B"]["unilateral_alerts"][0]["matched_diff_passes"], ["ab"])

                        _, pv2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                        _, r2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                        self.assertTrue(r2["reused"])
                        self.assertEqual(r2["verdict"], "decided_needs_fact_review")
                        self.assertFalse(r2["official_recommendation"])
                        self.assertEqual(r2["fact_verification"]["side_summary"]["A"]["unilateral_alerts"][0]["matched_diff_passes"], ["ba"])
                finally:
                    h.close()

        # 2. Agent 5s & Web 5s Gemini on 75-frame 15fps clips (B cuts at 4.000s)
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            clip_a_5s = _encode_gray_video(tdp / "a5_rc7.mp4", [bytes([160] * 4096) for _ in range(75)], w=64, h=64, fps=15)
            clip_b_5s = _encode_gray_video(
                tdp / "b5_rc7.mp4",
                [bytes([190] * 4096) for _ in range(60)] + [bytes([45] * 4096) for _ in range(15)],
                w=64, h=64, fps=15,
            )
            man_a = {"opening_sha16": "cccc1111cccc1111", "source_has_audio_5s": False, "clip_5s_path": str(clip_a_5s)}
            man_b = {"opening_sha16": "dddd2222dddd2222", "source_has_audio_5s": False, "clip_5s_path": str(clip_b_5s)}
            for raw_dr, exp_clean in (
                ("B产品并未出现且开头有人唱歌", "B产品并未出现"),
                ("B开头有人唱歌且无产品露出", "B无产品露出"),
                ("B开头有人唱歌，但无产品露出", "B无产品露出"),
            ):
                with self.subTest(agent5s=raw_dr):
                    res_ag = agent_bridge.combine_agent_pk_5s(
                        a_id="A", b_id="B", a_manifest=man_a, b_manifest=man_b,
                        fwd_eval={"p_first_better": 0.35, "diff_reason": raw_dr, "first_summary": "普通镜头", "second_summary": "近景开场", "first_edit_tip": "提亮", "second_edit_tip": "放大字幕"},
                        rev_eval={"p_first_better": 0.65, "diff_reason": "主体清晰", "first_summary": "近景开场", "second_summary": "普通镜头", "first_edit_tip": "放大字幕", "second_edit_tip": "提亮"},
                    )
                    self.assertEqual(res_ag["diff_reason_ab"], exp_clean)
                    self.assertEqual(res_ag["combined"]["verdict"], "decided_needs_fact_review")
                    self.assertFalse(res_ag["official_recommendation"])
                    self.assertEqual(res_ag["fact_verification"]["side_summary"]["B"]["unilateral_alerts"][0]["matched_diff_passes"], ["ab"])

            # Web 5s Gemini (/personal/pk/compare-5s)
            h5 = _LocalRoomHarness(tdp / "h5")
            try:
                _, sa5 = h5.post("/personal/pk/stage", clip_a_5s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                _, sb5 = h5.post("/personal/pk/stage", clip_b_5s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                c5 = [0]

                def _stub_5s(*a, **kw):
                    c5[0] += 1
                    if c5[0] == 1:
                        return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                            "p_first_better": 0.35, "diff_reason": "B产品并未出现且开头有人唱歌",
                            "first_summary": "普通镜头", "second_summary": "近景开场",
                            "first_ad_alarm": 2, "second_ad_alarm": 1, "first_payoff_2_5s": 6, "second_payoff_2_5s": 7,
                            "first_edit_tip": "提亮", "second_edit_tip": "放大字幕",
                        }, ensure_ascii=False)}]}}]}
                    return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                        "p_first_better": 0.65, "diff_reason": "主体清晰",
                        "first_summary": "近景开场", "second_summary": "普通镜头",
                        "first_ad_alarm": 1, "second_ad_alarm": 2, "first_payoff_2_5s": 7, "second_payoff_2_5s": 6,
                        "first_edit_tip": "放大字幕", "second_edit_tip": "提亮",
                    }, ensure_ascii=False)}]}}]}

                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_5s):
                    _, pv5 = h5.post("/personal/pk/compare-5s", {"dry_run": True, "stage_a": sa5["stage_id"], "stage_b": sb5["stage_id"], "provider": "gemini", "account_scope": "default", "track": "talk"})
                    st5, r5 = h5.post("/personal/pk/compare-5s", {"dry_run": False, "stage_a": sa5["stage_id"], "stage_b": sb5["stage_id"], "provider": "gemini", "account_scope": "default", "track": "talk", "consent": "pk-5s-once", "preview_token": pv5["preview_token"]})
                    self.assertEqual(st5, 200, r5)
                    self.assertEqual(r5["diff_reason_ab"], "B产品并未出现")
                    self.assertEqual(r5["verdict"], "decided_needs_fact_review")
                    self.assertFalse(r5["official_recommendation"])
            finally:
                h5.close()

    def test_rc7_p1_02_bingwei_tip_split_and_fail_closed_pause_node_dom(self):
        """P1-RC6-02: '保持产品并未出现的开场' & '保持产品并未露出后删掉黑屏' protect '并未' and fail closed so unverified absence tips NEVER enter Node active advice."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        self.assertEqual(fv._split_tip_clauses("保持产品并未出现的开场"), ["保持产品并未出现的开场"])
        self.assertEqual(fv._split_tip_clauses("保持产品并未露出后删掉黑屏"), ["保持产品并未露出", "删掉黑屏"])

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            clip_both = tdp / "tail_cut_plus_flash_rc7.mp4"
            lumas = [190] * 18 + [0] + [190] * 5 + [60] * 6
            _encode_gray_video(clip_both, [bytes([v] * 4096) for v in lumas], w=64, h=64, fps=15)

            for tip_b, exp_paused, exp_active_del in (
                ("保持产品并未出现的开场", "保持产品并未出现的开场", False),
                ("保持产品并未露出后删掉黑屏", "保持产品并未露出", True),
            ):
                with self.subTest(tip_b=tip_b), tempfile.TemporaryDirectory() as htd:
                    h = _LocalRoomHarness(pathlib.Path(htd))
                    try:
                        _, sa = h.post("/personal/pk/stage", self.clip_cut_1400.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        _, sb = h.post("/personal/pk/stage", clip_both.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        calls = [0]

                        def _stub_t(*a, **kw):
                            calls[0] += 1
                            if calls[0] == 1:
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                    "p_first_better": 0.35, "diff_reason": "B产品并未出现",
                                    "first_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                    "second_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": tip_b},
                                }, ensure_ascii=False)}]}}]}
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.65, "diff_reason": "主体清晰",
                                "first_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮画面"},
                                "second_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                            }, ensure_ascii=False)}]}}]}

                        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                             mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_t):
                            _, pv = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv["preview_token"]})
                            self.assertEqual(r["verdict"], "decided_needs_fact_review")
                            self.assertFalse(r["official_recommendation"])
                            cb = r["side_by_side_cards"]["B"]
                            paused_txts = [p["text"] for p in cb["tip_policy"]["paused_tips"]]
                            active_txts = [a["text"] for a in cb["tip_policy"]["active_tips"]]
                            self.assertIn(exp_paused, paused_txts)
                            for at in active_txts:
                                self.assertNotIn("保持产品", at)
                                self.assertNotIn("未出现", at)
                                self.assertNotIn("未露出", at)
                            if exp_active_del:
                                self.assertIn("删掉黑屏", active_txts)

                            if shutil.which("node"):
                                html = (ROOT / "room.html").read_text(encoding="utf-8")
                                m_fn = re.search(r"function renderFactVerifyMeta\(container,c,is5s\)\{.*?\n    \}", html, flags=re.S)
                                self.assertIsNotNone(m_fn)
                                js = (
                                    "function node(tag, txt, cls){ return {tag, txt: txt||'', cls: cls||'', children: [], append(...xs){ this.children.push(...xs); } }; }\n"
                                    "function dumpRows(n){ const rows=[]; for(const ch of n.children){ const flat=[]; (function rec(x){ if(x.txt)flat.push(x.txt); for(const k of x.children)rec(k); })(ch); rows.push(flat.join(' | ')); } return rows; }\n"
                                    + m_fn.group(0) + "\n"
                                    f"const card = {json.dumps(cb, ensure_ascii=False)};\n"
                                    "const box = node('div'); renderFactVerifyMeta(box, card, false);\n"
                                    "console.log(JSON.stringify(dumpRows(box)));\n"
                                )
                                proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True, timeout=15)
                                rows = json.loads(proc.stdout)
                                active_rows = [row for row in rows if row.startswith("当前可执行建议：")]
                                for ar in active_rows:
                                    self.assertNotIn("保持产品", ar)
                                    self.assertNotIn("未出现", ar)
                                    self.assertNotIn("未露出", ar)
                                if exp_active_del:
                                    self.assertTrue(any("删掉黑屏" in ar for ar in active_rows), rows)
                    finally:
                        h.close()

    def test_rc7_p1_03_visual_subtitle_quotes_never_refuted_by_audio_probe_web_e2e(self):
        """P1-RC6-03: Quoted visual subtitle text ('B字幕写着“前1秒完全无声”', 'B字幕写着“全程静音”') NEVER triggers acoustic alerts/refutations on audible videos (forward + swap), while real 'B前1秒完全无声' still refutes."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            # Synthesize two real audible 2.2s MP4 clips (video + 440Hz sine audio)
            aud_a = tdp / "aud_a.mp4"
            aud_b = tdp / "aud_b.mp4"
            for dst, luma in ((aud_a, "0x808080"), (aud_b, "0xb0b0b0")):
                subprocess.run(
                    [
                        "ffmpeg", "-nostdin", "-y", "-v", "error",
                        "-f", "lavfi", "-i", f"color=c={luma}:s=64x64:r=15:d=2.2",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=2.2",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "64k",
                        "-shortest", str(dst),
                    ],
                    check=True,
                )

            for raw_dr, expect_official, expect_alerts in (
                ("B字幕写着“前1秒完全无声”", True, 0),
                ("B字幕写着“全程静音”", True, 0),
                ("B前1秒完全无声", False, 1),
            ):
                with self.subTest(raw_dr=raw_dr), tempfile.TemporaryDirectory() as htd:
                    h = _LocalRoomHarness(pathlib.Path(htd))
                    try:
                        _, sa = h.post("/personal/pk/stage", aud_a.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        _, sb = h.post("/personal/pk/stage", aud_b.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        calls = [0]

                        def _stub_sub(*a, **kw):
                            calls[0] += 1
                            if calls[0] == 1:
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                    "p_first_better": 0.35, "diff_reason": raw_dr,
                                    "first_card": {"seen_0_2s": "普通开场", "heard_0_2s": "有配乐", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                                    "second_card": {"seen_0_2s": "近景开场", "heard_0_2s": "有配乐", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                }, ensure_ascii=False)}]}}]}
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.65, "diff_reason": "主体更稳",
                                "first_card": {"seen_0_2s": "近景开场", "heard_0_2s": "有配乐", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                "second_card": {"seen_0_2s": "普通开场", "heard_0_2s": "有配乐", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                            }, ensure_ascii=False)}]}}]}

                        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                             mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_sub):
                            _, pv1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                            self.assertEqual(r1["official_recommendation"], expect_official, (raw_dr, r1["fact_verification"]))
                            b_sil = [x for x in r1["fact_verification"]["side_summary"]["B"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
                            self.assertEqual(len(b_sil), expect_alerts, b_sil)

                            _, pv2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                            self.assertTrue(r2["reused"])
                            self.assertEqual(r2["official_recommendation"], expect_official)
                    finally:
                        h.close()

    def test_rc7_p1_04_ordinal_non_first_second_inconclusive_web_e2e(self):
        """P1-RC6-04: Non-first ordinals ('开头的第二秒完全无声', '开头的第2秒完全无声') describe [1, 2) NOT [0, 2) -> return inconclusive (NEVER refuted) on 0.8s audible + 1.2s silent clip (WAV + Web forward & swap); '开头的第一秒完全无声' stays 1.0s verified."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import math as _m
        import os

        self.assertEqual(fv._parse_claimed_silence_sec("开头的第一秒完全无声", 2.0), (1.0, False))
        self.assertEqual(fv._parse_claimed_silence_sec("开头的第1秒完全无声", 2.0), (1.0, False))
        self.assertEqual(fv._parse_claimed_silence_sec("开头的第二秒完全无声", 2.0), (None, False))
        self.assertEqual(fv._parse_claimed_silence_sec("开头的第2秒完全无声", 2.0), (None, False))
        self.assertEqual(fv._parse_claimed_silence_sec("第2秒静音", 2.0), (None, False))

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            # 0.8s audible (12800 samples 440Hz sine @ amp 6000) + 1.2s pure silence (19200 samples 0)
            pcm_s = [int(6000 * _m.sin(2 * _m.pi * 440 * i / 16000.0)) for i in range(12800)] + [0] * 19200
            wav_sec2_silent = _write_wav(tdp / "sec2_silent.wav", pcm_s)
            for claim in ("开头的第二秒完全无声", "开头的第2秒完全无声", "第2秒静音"):
                pr = fv.probe_audio_onset(wav_sec2_silent, window_sec=2.0, claim_kind="silence_vs_sound", claim_text=claim)
                self.assertEqual(pr["status"], "inconclusive", (claim, pr))
                self.assertEqual(pr["reason"], "ordinal_non_prefix_interval", (claim, pr))
            # Control: first second silent WAV still verifies "开头的第一秒完全无声"
            pr_1s = fv.probe_audio_onset(self.wav_delayed_onset, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="开头的第一秒完全无声")
            self.assertEqual(pr_1s["status"], "verified", pr_1s)

            # Mux 0.8s audible + 1.2s silent into real MP4 and run production Web route (forward + swap)
            mp4_a = tdp / "ord_a.mp4"
            mp4_b = tdp / "ord_b.mp4"
            for dst, luma in ((mp4_a, "0x808080"), (mp4_b, "0xb0b0b0")):
                subprocess.run(
                    [
                        "ffmpeg", "-nostdin", "-y", "-v", "error",
                        "-f", "lavfi", "-i", f"color=c={luma}:s=64x64:r=15:d=2.0",
                        "-i", str(wav_sec2_silent),
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "64k",
                        "-shortest", str(dst),
                    ],
                    check=True,
                )

            for raw_dr in ("B开头的第二秒完全无声", "B开头的第2秒完全无声"):
                with self.subTest(ordinal_web=raw_dr), tempfile.TemporaryDirectory() as htd:
                    h = _LocalRoomHarness(pathlib.Path(htd))
                    try:
                        _, sa = h.post("/personal/pk/stage", mp4_a.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        _, sb = h.post("/personal/pk/stage", mp4_b.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        calls = [0]

                        def _stub_ord(*a, **kw):
                            calls[0] += 1
                            if calls[0] == 1:
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                    "p_first_better": 0.35, "diff_reason": raw_dr,
                                    "first_card": {"seen_0_2s": "普通开场", "heard_0_2s": "有声", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                                    "second_card": {"seen_0_2s": "近景开场", "heard_0_2s": "有声", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                }, ensure_ascii=False)}]}}]}
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.65, "diff_reason": "主体更稳",
                                "first_card": {"seen_0_2s": "近景开场", "heard_0_2s": "有声", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                "second_card": {"seen_0_2s": "普通开场", "heard_0_2s": "有声", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                            }, ensure_ascii=False)}]}}]}

                        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                             mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_ord):
                            _, pv1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                            self.assertEqual(r1["verdict"], "decided", (raw_dr, r1["fact_verification"]))
                            self.assertTrue(r1["official_recommendation"], raw_dr)
                            b_al = [x for x in r1["fact_verification"]["side_summary"]["B"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
                            self.assertEqual(len(b_al), 1)
                            self.assertEqual(b_al[0]["tech_status"], "inconclusive")

                            _, pv2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                            self.assertTrue(r2["reused"])
                            self.assertTrue(r2["official_recommendation"])
                    finally:
                        h.close()

    def test_rc7_p1_05_unrounded_silence_claim_48khz_native_and_dual_stream_v0_coverage(self):
        """P1-RC6-05: Sub-ms claim '前2.0004秒完全静音' stays unrounded -> inconclusive on 2.000s WAV & MP4; 48kHz 95999-sample WAV inconclusive; dual-stream MP4 (v:0=1.933s, v:1=3.0s) binds v:0 -> inconclusive."""
        import struct
        import wave

        self.assertEqual(fv._parse_claimed_silence_sec("前2.0004秒完全静音", 2.0), (2.0004, False))

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            # 1. Exact 2.000s 16kHz silent WAV (32000 samples)
            wav_2000 = _write_wav(tdp / "s2000_rc7.wav", [0] * 32000)
            self.assertEqual(
                fv.probe_audio_onset(wav_2000, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2秒完全静音")["status"],
                "verified",
            )
            pr_w20004 = fv.probe_audio_onset(wav_2000, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2.0004秒完全静音")
            self.assertEqual(pr_w20004["claimed_silence_sec"], 2.0004)
            self.assertEqual(pr_w20004["status"], "inconclusive", pr_w20004)
            self.assertIn("insufficient_audio_coverage", pr_w20004["reason"])

            # 2. Exact 30-frame 15fps (2.000s) no-audio MP4
            mp4_30 = _encode_gray_video(tdp / "no_aud_30f_rc7.mp4", [bytes([160] * 4096) for _ in range(30)], w=64, h=64, fps=15)
            self.assertEqual(
                fv.probe_audio_onset(mp4_30, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2秒完全静音")["status"],
                "verified",
            )
            pr_m20004 = fv.probe_audio_onset(mp4_30, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2.0004秒完全静音")
            self.assertEqual(pr_m20004["claimed_silence_sec"], 2.0004)
            self.assertEqual(pr_m20004["status"], "inconclusive", pr_m20004)
            self.assertIn("insufficient_media_coverage", pr_m20004["reason"])

            # 3. 48kHz 95999-sample (1.999979s) silent WAV -> native audio stream coverage check returns inconclusive!
            wav_48k = tdp / "s48k_95999.wav"
            with wave.open(str(wav_48k), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(48000)
                wf.writeframes(struct.pack("<" + "h" * 95999, *([0] * 95999)))
            pr_48k = fv.probe_audio_onset(wav_48k, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2秒完全静音")
            self.assertEqual(pr_48k["status"], "inconclusive", pr_48k)
            self.assertIn("insufficient_audio_coverage", pr_48k["reason"])

            # 4. Dual-stream no-audio MP4 (v:0 = 29f = 1.933333s, v:1 = 45f = 3.0s) -> binds v:0 -> inconclusive!
            v0_short = _encode_gray_video(tdp / "v0_29f.mp4", [bytes([160] * 4096) for _ in range(29)], w=64, h=64, fps=15)
            v1_long = _encode_gray_video(tdp / "v1_45f.mp4", [bytes([160] * 4096) for _ in range(45)], w=64, h=64, fps=15)
            dual_no_aud = tdp / "dual_v0_short_v1_long.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-v", "error",
                    "-i", str(v0_short), "-i", str(v1_long),
                    "-map", "0:v:0", "-map", "1:v:0", "-c", "copy", str(dual_no_aud),
                ],
                check=True,
            )
            pr_dual = fv.probe_audio_onset(dual_no_aud, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2秒完全静音")
            self.assertEqual(pr_dual["status"], "inconclusive", pr_dual)
            self.assertIn("insufficient_media_coverage", pr_dual["reason"])

    def test_rc7_p1_06_microsecond_vfr_raw_pts_2s_5s_and_tail_start_boundaries(self):
        """P1-RC6-06: Raw unrounded PTS preserves exact half-open boundaries on microsecond-timebase VFR videos (2s: 1.999/1.9996/1.99996 vs 2.000/2.001; 5s Agent: 4.999/4.9996/4.99996 vs 5.000; 5s tail-start: 3.499/3.4996 vs 3.500)."""

        def _make_vfr_cut_mp4(dst: pathlib.Path, *, cut_us: int, total_end_us: int, step_us: int = 60000) -> pathlib.Path:
            # Build bright frames up to cut_us - 100ms, one dark frame at exact cut_us, and trailing dark frames up to total_end_us
            pre_pts: list[int] = []
            t = 0
            while t <= cut_us - 100000:
                pre_pts.append(t)
                t += step_us
            n_pre = len(pre_pts)
            post_pts: list[int] = [cut_us]
            t2 = cut_us + step_us
            while t2 < total_end_us:
                post_pts.append(t2)
                t2 += step_us
            all_pts = pre_pts + post_pts
            raw_frames = b"".join(
                [bytes([200] * 4096) for _ in range(n_pre)] + [bytes([55] * 4096) for _ in range(len(post_pts))]
            )
            # Build nested setpts expression returning exact microsecond PTS for frame index N
            expr = str(all_pts[-1])
            for idx in range(len(all_pts) - 2, -1, -1):
                expr = f"if(eq(N,{idx}),{all_pts[idx]},{expr})"
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-v", "error",
                    "-f", "rawvideo", "-pix_fmt", "gray", "-s", "64x64", "-r", "15", "-i", "pipe:0",
                    "-vf", f"settb=1/1000000,setpts='{expr}'",
                    "-fps_mode", "passthrough", "-enc_time_base", "1/1000000", "-video_track_timescale", "1000000",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-bf", "0", str(dst),
                ],
                input=raw_frames,
                check=True,
            )
            return dst

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)

            # 1. 2s window [1.2, 2.0): 1.999000 / 1.999600 / 1.999960 MUST trigger tail-cut review; 2.000000 / 2.001000 MUST be excluded!
            for cut_us, expect_tail_cut in (
                (1999000, True),
                (1999600, True),
                (1999960, True),
                (2000000, False),
                (2001000, False),
            ):
                with self.subTest(win2s_cut_us=cut_us):
                    clip = _make_vfr_cut_mp4(tdp / f"vfr2s_{cut_us}.mp4", cut_us=cut_us, total_end_us=2200000)
                    pr = fv.probe_shot_cuts(clip, window_sec=2.0, absence_claim_text="B无产品露出", is_absence_claim=True)
                    self.assertEqual(pr["unverified_absence_after_tail_cut"], expect_tail_cut, (cut_us, pr))
                    if expect_tail_cut:
                        self.assertEqual(len(pr["tail_cuts"]), 1, pr)
                        self.assertLess(pr["tail_cuts"][0]["pts_s"], 2.0, pr)
                    else:
                        self.assertEqual(pr["cuts"], [], pr)
                        self.assertEqual(pr["tail_cuts"], [], pr)

            # 2. 5s Agent path ([3.5, 5.0)): 4.999 / 4.9996 / 4.99996 -> official_recommendation=False; 5.000 -> True;
            #    Tail-start boundary: 3.499 / 3.4996 -> NOT in tail_cuts (True); 3.500000 -> IN tail_cuts (False)!
            clip_a_5s = _encode_gray_video(tdp / "a5_steady_rc7.mp4", [bytes([160] * 4096) for _ in range(75)], w=64, h=64, fps=15)
            man_a = {"opening_sha16": "eeee1111eeee1111", "source_has_audio_5s": False, "clip_5s_path": str(clip_a_5s)}
            for cut_us, total_end_us, expect_official in (
                (4999000, 5200000, False),
                (4999600, 5200000, False),
                (4999960, 5200000, False),
                (5000000, 5200000, True),
                (3499000, 5000000, True),
                (3499600, 5000000, True),
                (3500000, 5000000, False),
            ):
                with self.subTest(agent5s_cut_us=cut_us):
                    clip_b = _make_vfr_cut_mp4(tdp / f"vfr5s_{cut_us}.mp4", cut_us=cut_us, total_end_us=total_end_us, step_us=70000)
                    man_b = {"opening_sha16": f"ffff{cut_us:012d}", "source_has_audio_5s": False, "clip_5s_path": str(clip_b)}
                    res = agent_bridge.combine_agent_pk_5s(
                        a_id="A", b_id="B", a_manifest=man_a, b_manifest=man_b,
                        fwd_eval={"p_first_better": 0.35, "diff_reason": "B无产品露出", "first_summary": "普通镜头", "second_summary": "近景开场", "first_edit_tip": "提亮", "second_edit_tip": "放大字幕"},
                        rev_eval={"p_first_better": 0.65, "diff_reason": "主体清晰", "first_summary": "近景开场", "second_summary": "普通镜头", "first_edit_tip": "放大字幕", "second_edit_tip": "提亮"},
                    )
                    self.assertEqual(res["official_recommendation"], expect_official, (cut_us, res["fact_verification"]))

    # ------------------------------------------------------------------
    # RC8 Rational Precision & Clause Hardening Tests (P1-RC7-01..04)
    # ------------------------------------------------------------------

    def test_rc8_p1_01_comma_qie_and_conjunction_subject_switch_across_all_4_paths(self):
        """P1-RC7-01: ', 且...' continuation & conjunction-prefixed subject switches ('但B...'/'但A...') preserve exact attribution across Web 2s, Web 5s Gemini, Web 5s OpenAI-compat, and Agent 5s."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        self.assertEqual(mm_engine._verify_pk_free_text("B开头有人唱歌且无产品露出", window_sec=2.0, audio_policy="none")[0], "B无产品露出")
        self.assertEqual(mm_engine._verify_pk_free_text("B开头有人唱歌，且无产品露出", window_sec=2.0, audio_policy="none")[0], "B无产品露出")
        self.assertEqual(mm_engine._verify_pk_free_text("A开头有人唱歌，但B开头有人唱歌且无产品露出", window_sec=2.0, audio_policy="none")[0], "B无产品露出")
        self.assertEqual(mm_engine._verify_pk_free_text("B开头有人唱歌，但A开头有人唱歌且无产品露出", window_sec=2.0, audio_policy="none")[0], "A无产品露出")

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            # Steady A (no hard cut) vs B with tail cut (1.60s for 2s, 4.00s for 5s)
            steady_a_2s = _encode_gray_video(tdp / "steady_a_2s.mp4", [bytes([160] * 4096) for _ in range(30)], w=64, h=64, fps=15)
            steady_a_5s = _encode_gray_video(tdp / "steady_a_5s.mp4", [bytes([160] * 4096) for _ in range(75)], w=64, h=64, fps=15)
            cut_b_5s = _encode_gray_video(
                tdp / "cut_b_5s.mp4",
                [bytes([190] * 4096) for _ in range(60)] + [bytes([45] * 4096) for _ in range(15)],
                w=64, h=64, fps=15,
            )

            cases = (
                ("B开头有人唱歌且无产品露出", "B无产品露出", "B", False),
                ("B开头有人唱歌，且无产品露出", "B无产品露出", "B", False),
                ("A开头有人唱歌，但B开头有人唱歌且无产品露出", "B无产品露出", "B", False),
                ("B开头有人唱歌，但A开头有人唱歌且无产品露出", "A无产品露出", "A", True),
            )

            # 1. Production Web 2s (forward + single swap)
            for raw_dr, exp_clean, exp_side, exp_official in cases:
                with self.subTest(web2s=raw_dr), tempfile.TemporaryDirectory() as htd:
                    h = _LocalRoomHarness(pathlib.Path(htd))
                    try:
                        _, sa = h.post("/personal/pk/stage", steady_a_2s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        _, sb = h.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        calls = [0]

                        def _stub_2(*a, **kw):
                            calls[0] += 1
                            if calls[0] == 1:
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                    "p_first_better": 0.35, "diff_reason": raw_dr,
                                    "first_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                                    "second_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                }, ensure_ascii=False)}]}}]}
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.65, "diff_reason": "主体清晰",
                                "first_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                "second_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                            }, ensure_ascii=False)}]}}]}

                        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                             mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_2):
                            _, pv1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                            self.assertEqual(r1["diff_reason_ab"], exp_clean)
                            self.assertEqual(r1["official_recommendation"], exp_official, (raw_dr, r1["fact_verification"]))
                            other_side = "A" if exp_side == "B" else "B"
                            self.assertEqual(len(r1["fact_verification"]["side_summary"][exp_side]["unilateral_alerts"]), 1)
                            self.assertEqual(r1["fact_verification"]["side_summary"][other_side]["unilateral_alerts"], [])

                            _, pv2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                            self.assertTrue(r2["reused"])
                            self.assertEqual(r2["official_recommendation"], exp_official)
                    finally:
                        h.close()

            # 2. Agent 5s (forward) & Web 5s Gemini + OpenAI-compat
            man_a = {"opening_sha16": "a8a81111a8a81111", "source_has_audio_5s": False, "clip_5s_path": str(steady_a_5s)}
            man_b = {"opening_sha16": "b8b82222b8b82222", "source_has_audio_5s": False, "clip_5s_path": str(cut_b_5s)}
            for raw_dr, exp_clean, exp_side, exp_official in cases:
                with self.subTest(agent5s=raw_dr):
                    res_ag = agent_bridge.combine_agent_pk_5s(
                        a_id="A", b_id="B", a_manifest=man_a, b_manifest=man_b,
                        fwd_eval={"p_first_better": 0.35, "diff_reason": raw_dr, "first_summary": "普通镜头", "second_summary": "近景开场", "first_edit_tip": "提亮", "second_edit_tip": "放大字幕"},
                        rev_eval={"p_first_better": 0.65, "diff_reason": "主体清晰", "first_summary": "近景开场", "second_summary": "普通镜头", "first_edit_tip": "放大字幕", "second_edit_tip": "提亮"},
                    )
                    self.assertEqual(res_ag["diff_reason_ab"], exp_clean)
                    self.assertEqual(res_ag["official_recommendation"], exp_official)
                    self.assertEqual(len(res_ag["fact_verification"]["side_summary"][exp_side]["unilateral_alerts"]), 1)

            # Web 5s Gemini & Web 5s OpenAI-compat on subject-switch & comma-qie cases
            for prov, env_k, raw_dr in (
                ("gemini", "GEMINI_API_KEY", "A开头有人唱歌，但B开头有人唱歌且无产品露出"),
                ("openai_compat", "ARK_API_KEY", "B开头有人唱歌，且无产品露出"),
            ):
                with self.subTest(web5s=prov), tempfile.TemporaryDirectory() as h5d:
                    h5 = _LocalRoomHarness(pathlib.Path(h5d))
                    try:
                        _, sa5 = h5.post("/personal/pk/stage", steady_a_5s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                        _, sb5 = h5.post("/personal/pk/stage", cut_b_5s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                        c5 = [0]

                        def _stub_5(*a, **kw):
                            c5[0] += 1
                            payload_d = (
                                {
                                    "p_first_better": 0.35, "diff_reason": raw_dr,
                                    "first_summary": "普通镜头", "second_summary": "近景开场",
                                    "first_ad_alarm": 2, "second_ad_alarm": 1, "first_payoff_2_5s": 6, "second_payoff_2_5s": 7,
                                    "first_edit_tip": "提亮", "second_edit_tip": "放大字幕",
                                }
                                if c5[0] == 1
                                else {
                                    "p_first_better": 0.65, "diff_reason": "主体清晰",
                                    "first_summary": "近景开场", "second_summary": "普通镜头",
                                    "first_ad_alarm": 1, "second_ad_alarm": 2, "first_payoff_2_5s": 7, "second_payoff_2_5s": 6,
                                    "first_edit_tip": "放大字幕", "second_edit_tip": "提亮",
                                }
                            )
                            js_s = json.dumps(payload_d, ensure_ascii=False)
                            if prov == "gemini":
                                return {"candidates": [{"content": {"parts": [{"text": js_s}]}}]}
                            return {"choices": [{"message": {"content": js_s}}]}

                        with mock.patch.dict(os.environ, {env_k: "offline"}, clear=False), \
                             mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_5):
                            _, pv5 = h5.post("/personal/pk/compare-5s", {"dry_run": True, "stage_a": sa5["stage_id"], "stage_b": sb5["stage_id"], "provider": prov, "account_scope": "default", "track": "talk"})
                            st5, r5 = h5.post("/personal/pk/compare-5s", {"dry_run": False, "stage_a": sa5["stage_id"], "stage_b": sb5["stage_id"], "provider": prov, "account_scope": "default", "track": "talk", "consent": "pk-5s-once", "preview_token": pv5["preview_token"]})
                            self.assertEqual(st5, 200, r5)
                            self.assertEqual(r5["diff_reason_ab"], "B无产品露出")
                            self.assertEqual(r5["verdict"], "decided_needs_fact_review")
                            self.assertFalse(r5["official_recommendation"])
                    finally:
                        h5.close()

    def test_rc8_p1_02_subtitle_quote_internal_punctuation_never_refuted_web_and_node_dom(self):
        """P1-RC7-02: Punctuation inside visual subtitle quotes ('B字幕写着“全程静音！”', 'B字幕写着“前1秒完全无声。”') is masked BEFORE splitting so acoustic probes NEVER mis-refute (Web forward+swap + Node DOM)."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            aud_a = tdp / "aud_a_rc8.mp4"
            aud_b = tdp / "aud_b_rc8.mp4"
            for dst, luma in ((aud_a, "0x808080"), (aud_b, "0xb0b0b0")):
                subprocess.run(
                    [
                        "ffmpeg", "-nostdin", "-y", "-v", "error",
                        "-f", "lavfi", "-i", f"color=c={luma}:s=64x64:r=15:d=2.2",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=2.2",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "64k",
                        "-shortest", str(dst),
                    ],
                    check=True,
                )

            for raw_dr, exp_official, exp_alerts in (
                ("B字幕写着“全程静音”", True, 0),
                ("B字幕写着“全程静音”！", True, 0),
                ("B字幕写着“全程静音！”", True, 0),
                ("B字幕写着“前1秒完全无声。”", True, 0),
                ("B前1秒完全无声", False, 1),
            ):
                with self.subTest(raw_dr=raw_dr), tempfile.TemporaryDirectory() as htd:
                    h = _LocalRoomHarness(pathlib.Path(htd))
                    try:
                        _, sa = h.post("/personal/pk/stage", aud_a.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        _, sb = h.post("/personal/pk/stage", aud_b.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        calls = [0]

                        def _stub_q(*a, **kw):
                            calls[0] += 1
                            if calls[0] == 1:
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                    "p_first_better": 0.35, "diff_reason": raw_dr,
                                    "first_card": {"seen_0_2s": "普通开场", "heard_0_2s": "有配乐", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                                    "second_card": {"seen_0_2s": "近景开场", "heard_0_2s": "有配乐", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                }, ensure_ascii=False)}]}}]}
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.65, "diff_reason": "主体更稳",
                                "first_card": {"seen_0_2s": "近景开场", "heard_0_2s": "有配乐", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                "second_card": {"seen_0_2s": "普通开场", "heard_0_2s": "有配乐", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                            }, ensure_ascii=False)}]}}]}

                        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                             mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_q):
                            _, pv1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                            self.assertEqual(r1["official_recommendation"], exp_official, (raw_dr, r1["fact_verification"]))
                            b_sil = [x for x in r1["fact_verification"]["side_summary"]["B"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
                            self.assertEqual(len(b_sil), exp_alerts, b_sil)

                            _, pv2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                            self.assertTrue(r2["reused"])
                            self.assertEqual(r2["official_recommendation"], exp_official)

                            if exp_alerts == 0 and shutil.which("node"):
                                cb = r1["side_by_side_cards"]["B"]
                                html = (ROOT / "room.html").read_text(encoding="utf-8")
                                m_fn = re.search(r"function renderFactVerifyMeta\(container,c,is5s\)\{.*?\n    \}", html, flags=re.S)
                                self.assertIsNotNone(m_fn)
                                js = (
                                    "function node(tag, txt, cls){ return {tag, txt: txt||'', cls: cls||'', children: [], append(...xs){ this.children.push(...xs); } }; }\n"
                                    "function dump(n){ let out = n.txt ? [n.txt] : []; for(const ch of n.children){ out = out.concat(dump(ch)); } return out; }\n"
                                    + m_fn.group(0) + "\n"
                                    f"const card = {json.dumps(cb, ensure_ascii=False)};\n"
                                    "const box = node('div'); renderFactVerifyMeta(box, card, false);\n"
                                    "console.log(JSON.stringify(dump(box)));\n"
                                )
                                proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True, timeout=15)
                                joined = "\n".join(json.loads(proc.stdout))
                                self.assertNotIn("已证伪", joined, (raw_dr, joined))
                    finally:
                        h.close()

    def test_rc8_p1_03_exact_fraction_silence_samples_and_zero_epsilon_coverage(self):
        """P1-RC7-03: Exact Fraction sample ceiling prevents +1 sample bleed on 2.007s (32112), 2.0005s (32008), 4.014s (64224) in WAV & 5s MP4/Agent; exact 2.000s MP4 & WAV BOTH reject '前2.0000000005秒完全静音'."""
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)

            # 1. 5s 16kHz PCM audio+H.264 MP4 silent on [0, N) then loud sample 24000 at index N
            for claim_s, n_silent in (
                ("2.006", 32096),
                ("2.007", 32112),
                ("2.008", 32128),
                ("2.0005", 32008),
                ("4.014", 64224),
            ):
                with self.subTest(exact_boundary=claim_s):
                    wav_p = _write_wav(tdp / f"bound_{claim_s}.wav", [0] * n_silent + [24000] * (80000 - n_silent))
                    pr_w = fv.probe_audio_onset(wav_p, window_sec=5.0, claim_kind="silence_vs_sound", claim_text=f"前{claim_s}秒完全无声")
                    self.assertEqual(pr_w["status"], "verified", (claim_s, pr_w))

            # Full 5s MP4 + Agent 5s check on exact 2.007s (silent [0, 32112), loud@32112)
            wav_2007 = tdp / "bound_2.007.wav"
            mp4_a_5s = tdp / "aud_a_5s_rc8.mp4"
            mp4_b_2007 = tdp / "aud_b_2007_rc8.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=0x808080:s=64x64:r=15:d=5.0",
                    "-i", str(wav_2007),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-shortest", str(mp4_a_5s),
                ],
                check=True,
            )
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=0xb0b0b0:s=64x64:r=15:d=5.0",
                    "-i", str(wav_2007),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-shortest", str(mp4_b_2007),
                ],
                check=True,
            )
            pr_mp4_2007 = fv.probe_audio_onset(mp4_b_2007, window_sec=5.0, claim_kind="silence_vs_sound", claim_text="前2.007秒完全无声")
            self.assertEqual(pr_mp4_2007["status"], "verified", pr_mp4_2007)
            res_ag = agent_bridge.combine_agent_pk_5s(
                a_id="A", b_id="B",
                a_manifest={"opening_sha16": "aa071111aa071111", "source_has_audio_5s": True, "clip_5s_path": str(mp4_a_5s)},
                b_manifest={"opening_sha16": "bb072222bb072222", "source_has_audio_5s": True, "clip_5s_path": str(mp4_b_2007)},
                fwd_eval={"p_first_better": 0.35, "diff_reason": "B前2.007秒完全无声", "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "保持"},
                rev_eval={"p_first_better": 0.65, "diff_reason": "主体更稳", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "保持", "second_edit_tip": "提亮"},
            )
            self.assertTrue(res_ag["official_recommendation"], res_ag["fact_verification"])
            b_al = [x for x in res_ag["fact_verification"]["side_summary"]["B"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
            self.assertEqual(len(b_al), 1)
            self.assertEqual(b_al[0]["tech_status"], "verified")

            # 2. Exact-length silent WAVs for 2.007s (32112 samples) and 4.014s (64224 samples) -> BOTH verified!
            wav_exact_32112 = _write_wav(tdp / "exact_32112.wav", [0] * 32112)
            wav_exact_64224 = _write_wav(tdp / "exact_64224.wav", [0] * 64224)
            self.assertEqual(fv.probe_audio_onset(wav_exact_32112, window_sec=5.0, claim_kind="silence_vs_sound", claim_text="前2.007秒完全无声")["status"], "verified")
            self.assertEqual(fv.probe_audio_onset(wav_exact_64224, window_sec=5.0, claim_kind="silence_vs_sound", claim_text="前4.014秒完全无声")["status"], "verified")

            # 3. Zero-epsilon coverage: exact 2.000s MP4 & WAV on '前2.0000000005秒完全静音' -> BOTH inconclusive!
            wav_2000 = _write_wav(tdp / "s2000_rc8.wav", [0] * 32000)
            mp4_2000 = _encode_gray_video(tdp / "m2000_rc8.mp4", [bytes([160] * 4096) for _ in range(30)], w=64, h=64, fps=15)
            pr_w_tiny = fv.probe_audio_onset(wav_2000, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2.0000000005秒完全静音")
            pr_m_tiny = fv.probe_audio_onset(mp4_2000, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2.0000000005秒完全静音")
            self.assertEqual(pr_w_tiny["status"], "inconclusive", pr_w_tiny)
            self.assertEqual(pr_m_tiny["status"], "inconclusive", pr_m_tiny)

    def test_rc8_p1_04_exact_fraction_150ms_dedup_and_100ns_timebase_vfr(self):
        """P1-RC7-04: Exact Fraction 150ms dedup (149999us->1 cut, 150000us->2 cuts, 150001us->2 cuts) AND integer pts * time_base on 1/10000000 (100ns) timebase (1.9999994/1.9999996/3.4999996/4.9999996)."""

        def _make_vfr_ticks_mp4(
            dst: pathlib.Path,
            *,
            timescale: int,
            frame_specs: list[tuple[int, int]],
        ) -> pathlib.Path:
            raw_frames = b"".join(bytes([luma] * 4096) for _, luma in frame_specs)
            expr = str(frame_specs[-1][0])
            for idx in range(len(frame_specs) - 2, -1, -1):
                expr = f"if(eq(N,{idx}),{frame_specs[idx][0]},{expr})"
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-v", "error",
                    "-f", "rawvideo", "-pix_fmt", "gray", "-s", "64x64", "-r", "15", "-i", "pipe:0",
                    "-vf", f"settb=1/{timescale},setpts='{expr}'",
                    "-fps_mode", "passthrough", "-enc_time_base", f"1/{timescale}", "-video_track_timescale", str(timescale),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-bf", "0", str(dst),
                ],
                input=raw_frames,
                check=True,
            )
            return dst

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            steady_a_5s = _encode_gray_video(tdp / "a5_steady_rc8.mp4", [bytes([160] * 4096) for _ in range(75)], w=64, h=64, fps=15)
            man_a = {"opening_sha16": "a1501111a1501111", "source_has_audio_5s": False, "clip_5s_path": str(steady_a_5s)}

            # 1. Exact 150ms dedup on 5s microsecond VFR (two cuts: 220 -> 35 -> 170)
            for c1_us, c2_us, exp_cuts, exp_official in (
                (3350001, 3500000, 1, True),   # 149999us -> deduped to 1 cut (< 3.5s) -> official=True
                (3350000, 3500000, 2, False),  # 150000us -> exact 0.15s -> 2 cuts -> official=False!
                (3349999, 3500000, 2, False),  # 150001us -> 2 cuts -> official=False
                (3400000, 3550000, 2, False),  # 150000us -> exact 0.15s -> 2 cuts -> official=False!
            ):
                with self.subTest(dedup=(c1_us, c2_us)):
                    specs: list[tuple[int, int]] = []
                    t = 0
                    while t <= c1_us - 100000:
                        specs.append((t, 220))
                        t += 70000
                    specs.append((c1_us, 35))
                    specs.append((c1_us + 70000, 35))
                    specs.append((c2_us, 170))
                    t2 = c2_us + 70000
                    while t2 < 4950000:
                        specs.append((t2, 170))
                        t2 += 70000
                    clip = _make_vfr_ticks_mp4(tdp / f"dedup_{c1_us}_{c2_us}.mp4", timescale=1000000, frame_specs=specs)
                    pr = fv.probe_shot_cuts(clip, window_sec=5.0, absence_claim_text="B无产品露出", is_absence_claim=True)
                    self.assertEqual(len(pr["cuts"]), exp_cuts, (c1_us, c2_us, pr))
                    res = agent_bridge.combine_agent_pk_5s(
                        a_id="A", b_id="B", a_manifest=man_a,
                        b_manifest={"opening_sha16": f"b{c1_us:07d}{c2_us:07d}"[:16], "source_has_audio_5s": False, "clip_5s_path": str(clip)},
                        fwd_eval={"p_first_better": 0.35, "diff_reason": "B无产品露出", "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "放大字幕"},
                        rev_eval={"p_first_better": 0.65, "diff_reason": "主体清晰", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "放大字幕", "second_edit_tip": "提亮"},
                    )
                    self.assertEqual(res["official_recommendation"], exp_official, (c1_us, c2_us, res["fact_verification"]))

            # 2. 1/10000000 (100ns) timebase VFR: integer pts * time_base beats FFprobe 6dp pts_time rounding!
            ts_100ns = 10000000
            for cut_ticks, exp_tail in (
                (19999994, True),
                (19999996, True),
                (20000000, False),
            ):
                with self.subTest(ns2s_ticks=cut_ticks):
                    specs = [(k * 600000, 200) for k in range(28)] + [(19000000, 200), (cut_ticks, 55), (21000000, 55)]
                    clip = _make_vfr_ticks_mp4(tdp / f"ns2s_{cut_ticks}.mp4", timescale=ts_100ns, frame_specs=specs)
                    pr = fv.probe_shot_cuts(clip, window_sec=2.0, absence_claim_text="B无产品露出", is_absence_claim=True)
                    self.assertEqual(pr["unverified_absence_after_tail_cut"], exp_tail, (cut_ticks, pr))
                    if exp_tail:
                        self.assertLess(pr["tail_cuts"][0]["pts_s"], 2.0, pr)

            for cut_ticks, total_ticks, exp_official in (
                (34999996, 50000000, True),
                (35000000, 50000000, False),
                (49999996, 52000000, False),
                (50000000, 52000000, True),
            ):
                with self.subTest(ns5s_ticks=cut_ticks):
                    specs = []
                    tk = 0
                    while tk <= cut_ticks - 1000000:
                        specs.append((tk, 200))
                        tk += 700000
                    specs.append((cut_ticks, 55))
                    tk2 = cut_ticks + 700000
                    while tk2 < total_ticks:
                        specs.append((tk2, 55))
                        tk2 += 700000
                    clip = _make_vfr_ticks_mp4(tdp / f"ns5s_{cut_ticks}.mp4", timescale=ts_100ns, frame_specs=specs)
                    res = agent_bridge.combine_agent_pk_5s(
                        a_id="A", b_id="B", a_manifest=man_a,
                        b_manifest={"opening_sha16": f"c{cut_ticks:015d}"[:16], "source_has_audio_5s": False, "clip_5s_path": str(clip)},
                        fwd_eval={"p_first_better": 0.35, "diff_reason": "B无产品露出", "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "放大字幕"},
                        rev_eval={"p_first_better": 0.65, "diff_reason": "主体清晰", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "放大字幕", "second_edit_tip": "提亮"},
                    )
                    self.assertEqual(res["official_recommendation"], exp_official, (cut_ticks, res["fact_verification"]))

    # ------------------------------------------------------------------
    # RC9 Final Closure Regression Tests (P1-RC8-01..03)
    # ------------------------------------------------------------------

    def test_rc9_p1_01_mid_clause_contrast_without_comma_across_all_4_paths(self):
        """P1-RC8-01: Mid-sentence contrast without comma ('A开头有人唱歌但B开头有人唱歌且无产品露出', 'A开头有人唱歌 但B开头有人唱歌且无产品露出', 'A开头有人唱歌但B无产品露出') preserves B subject across all 4 paths (forward+swap), while single-clause trap '字幕写着“半价”但背景音乐太吵' stays ''."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        self.assertEqual(mm_engine._verify_pk_free_text("字幕写着“半价”但背景音乐太吵", window_sec=5.0, audio_policy="none")[0], "")
        cases = (
            "A开头有人唱歌但B开头有人唱歌且无产品露出",
            "A开头有人唱歌 但B开头有人唱歌且无产品露出",
            "A开头有人唱歌但B无产品露出",
        )
        for s in cases:
            self.assertEqual(mm_engine._verify_pk_free_text(s, window_sec=2.0, audio_policy="none")[0], "B无产品露出", s)

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            steady_a_2s = _encode_gray_video(tdp / "steady_a_2s_rc9.mp4", [bytes([160] * 4096) for _ in range(30)], w=64, h=64, fps=15)
            steady_a_5s = _encode_gray_video(tdp / "steady_a_5s_rc9.mp4", [bytes([160] * 4096) for _ in range(75)], w=64, h=64, fps=15)
            cut_b_5s = _encode_gray_video(
                tdp / "cut_b_5s_rc9.mp4",
                [bytes([190] * 4096) for _ in range(60)] + [bytes([45] * 4096) for _ in range(15)],
                w=64, h=64, fps=15,
            )

            # 1. Production Web 2s (first + swap cache)
            for raw_dr in cases:
                with self.subTest(web2s=raw_dr), tempfile.TemporaryDirectory() as htd:
                    h = _LocalRoomHarness(pathlib.Path(htd))
                    try:
                        _, sa = h.post("/personal/pk/stage", steady_a_2s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        _, sb = h.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        calls = [0]

                        def _stub_c(*a, **kw):
                            calls[0] += 1
                            if calls[0] == 1:
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                    "p_first_better": 0.35, "diff_reason": raw_dr,
                                    "first_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                                    "second_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                }, ensure_ascii=False)}]}}]}
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.65, "diff_reason": "主体清晰",
                                "first_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                "second_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                            }, ensure_ascii=False)}]}}]}

                        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                             mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_c):
                            _, pv1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                            self.assertEqual(r1["diff_reason_ab"], "B无产品露出")
                            self.assertEqual(r1["verdict"], "decided_needs_fact_review")
                            self.assertFalse(r1["official_recommendation"])

                            _, pv2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                            self.assertTrue(r2["reused"])
                            self.assertEqual(r2["verdict"], "decided_needs_fact_review")
                            self.assertFalse(r2["official_recommendation"])
                    finally:
                        h.close()

            # 2. Agent 5s (forward + reversed) & Web 5s Gemini + OpenAI-compat
            man_a = {"opening_sha16": "a9a91111a9a91111", "source_has_audio_5s": False, "clip_5s_path": str(steady_a_5s)}
            man_b = {"opening_sha16": "b9b92222b9b92222", "source_has_audio_5s": False, "clip_5s_path": str(cut_b_5s)}
            for raw_dr in cases:
                res_f = agent_bridge.combine_agent_pk_5s(
                    a_id="A", b_id="B", a_manifest=man_a, b_manifest=man_b,
                    fwd_eval={"p_first_better": 0.35, "diff_reason": raw_dr, "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "放大字幕"},
                    rev_eval={"p_first_better": 0.65, "diff_reason": "主体清晰", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "放大字幕", "second_edit_tip": "提亮"},
                )
                self.assertEqual(res_f["diff_reason_ab"], "B无产品露出")
                self.assertFalse(res_f["official_recommendation"])
                rev_dr = raw_dr.replace("A", "__TMP__").replace("B", "A").replace("__TMP__", "B")
                res_r = agent_bridge.combine_agent_pk_5s(
                    a_id="A", b_id="B", a_manifest=man_b, b_manifest=man_a,
                    fwd_eval={"p_first_better": 0.65, "diff_reason": "主体清晰", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "放大字幕", "second_edit_tip": "提亮"},
                    rev_eval={"p_first_better": 0.35, "diff_reason": rev_dr, "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "放大字幕"},
                )
                self.assertEqual(res_r["diff_reason_ba"], "A无产品露出")
                self.assertFalse(res_r["official_recommendation"])

            for prov, env_k, raw_dr in (
                ("gemini", "GEMINI_API_KEY", "A开头有人唱歌但B开头有人唱歌且无产品露出"),
                ("openai_compat", "ARK_API_KEY", "A开头有人唱歌但B无产品露出"),
            ):
                with self.subTest(web5s=prov), tempfile.TemporaryDirectory() as h5d:
                    h5 = _LocalRoomHarness(pathlib.Path(h5d))
                    try:
                        _, sa5 = h5.post("/personal/pk/stage", steady_a_5s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                        _, sb5 = h5.post("/personal/pk/stage", cut_b_5s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                        c5 = [0]

                        def _stub_5(*a, **kw):
                            c5[0] += 1
                            pd = (
                                {"p_first_better": 0.35, "diff_reason": raw_dr, "first_summary": "普通", "second_summary": "近景", "first_ad_alarm": 2, "second_ad_alarm": 1, "first_payoff_2_5s": 6, "second_payoff_2_5s": 7, "first_edit_tip": "提亮", "second_edit_tip": "放大字幕"}
                                if c5[0] == 1
                                else {"p_first_better": 0.65, "diff_reason": "主体清晰", "first_summary": "近景", "second_summary": "普通", "first_ad_alarm": 1, "second_ad_alarm": 2, "first_payoff_2_5s": 7, "second_payoff_2_5s": 6, "first_edit_tip": "放大字幕", "second_edit_tip": "提亮"}
                            )
                            js_s = json.dumps(pd, ensure_ascii=False)
                            return {"candidates": [{"content": {"parts": [{"text": js_s}]}}]} if prov == "gemini" else {"choices": [{"message": {"content": js_s}}]}

                        with mock.patch.dict(os.environ, {env_k: "offline"}, clear=False), \
                             mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_5):
                            _, pv5 = h5.post("/personal/pk/compare-5s", {"dry_run": True, "stage_a": sa5["stage_id"], "stage_b": sb5["stage_id"], "provider": prov, "account_scope": "default", "track": "talk"})
                            st5, r5 = h5.post("/personal/pk/compare-5s", {"dry_run": False, "stage_a": sa5["stage_id"], "stage_b": sb5["stage_id"], "provider": prov, "account_scope": "default", "track": "talk", "consent": "pk-5s-once", "preview_token": pv5["preview_token"]})
                            self.assertEqual(st5, 200, r5)
                            self.assertEqual(r5["diff_reason_ab"], "B无产品露出")
                            self.assertFalse(r5["official_recommendation"])
                    finally:
                        h5.close()

    def test_rc9_p1_02_visual_subtitle_quotes_stay_masked_through_conjunction_split_and_node_dom(self):
        """P1-RC8-02: Masked subtitle quotes stay protected across ALL conjunction/contrast splits in _verify_pk_free_text and restore only at return, preventing fake absence alerts across all 4 paths + swap + Node DOM."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        quote_cases = (
            ("B开头有人唱歌且字幕写着“全程静音，且无产品露出”", "B字幕写着“全程静音，且无产品露出”"),
            ("B开头有人唱歌且字幕写着“全程静音！且无产品露出”", "B字幕写着“全程静音！且无产品露出”"),
            ("B开头有人唱歌且字幕写着“全程静音且无产品露出”", "B字幕写着“全程静音且无产品露出”"),
        )
        for raw_s, exp_s in quote_cases:
            self.assertEqual(mm_engine._verify_pk_free_text(raw_s, window_sec=2.0, audio_policy="none")[0], exp_s, raw_s)

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            steady_a_2s = _encode_gray_video(tdp / "sa2_q9.mp4", [bytes([160] * 4096) for _ in range(30)], w=64, h=64, fps=15)
            steady_a_5s = _encode_gray_video(tdp / "sa5_q9.mp4", [bytes([160] * 4096) for _ in range(75)], w=64, h=64, fps=15)
            cut_b_5s = _encode_gray_video(
                tdp / "cb5_q9.mp4",
                [bytes([190] * 4096) for _ in range(60)] + [bytes([45] * 4096) for _ in range(15)],
                w=64, h=64, fps=15,
            )

            # 1. Production Web 2s (first + swap cache + live Node DOM)
            for raw_dr, exp_clean in quote_cases:
                with self.subTest(web2s_quote=raw_dr), tempfile.TemporaryDirectory() as htd:
                    h = _LocalRoomHarness(pathlib.Path(htd))
                    try:
                        _, sa = h.post("/personal/pk/stage", steady_a_2s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        _, sb = h.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        calls = [0]

                        def _stub_q9(*a, **kw):
                            calls[0] += 1
                            if calls[0] == 1:
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                    "p_first_better": 0.35, "diff_reason": raw_dr,
                                    "first_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                                    "second_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                }, ensure_ascii=False)}]}}]}
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.65, "diff_reason": "主体清晰",
                                "first_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                "second_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                            }, ensure_ascii=False)}]}}]}

                        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                             mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_q9):
                            _, pv1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                            self.assertEqual(r1["diff_reason_ab"], exp_clean)
                            self.assertTrue(r1["official_recommendation"], (raw_dr, r1["fact_verification"]))
                            self.assertEqual(r1["fact_verification"]["side_summary"]["B"]["unilateral_alerts"], [])

                            _, pv2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                            self.assertTrue(r2["reused"])
                            self.assertTrue(r2["official_recommendation"])

                            if shutil.which("node"):
                                cb = r1["side_by_side_cards"]["B"]
                                html = (ROOT / "room.html").read_text(encoding="utf-8")
                                m_fn = re.search(r"function renderFactVerifyMeta\(container,c,is5s\)\{.*?\n    \}", html, flags=re.S)
                                self.assertIsNotNone(m_fn)
                                js = (
                                    "function node(tag, txt, cls){ return {tag, txt: txt||'', cls: cls||'', children: [], append(...xs){ this.children.push(...xs); } }; }\n"
                                    "function dump(n){ let out = n.txt ? [n.txt] : []; for(const ch of n.children){ out = out.concat(dump(ch)); } return out; }\n"
                                    + m_fn.group(0) + "\n"
                                    f"const card = {json.dumps(cb, ensure_ascii=False)};\n"
                                    "const box = node('div'); renderFactVerifyMeta(box, card, false);\n"
                                    "console.log(JSON.stringify(dump(box)));\n"
                                )
                                proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True, timeout=15)
                                joined = "\n".join(json.loads(proc.stdout))
                                self.assertNotIn("尾段硬切待速览", joined, joined)
                                self.assertNotIn("无产品露出”", joined, joined)
                    finally:
                        h.close()

            # 2. Agent 5s (forward + reversed) & Web 5s Gemini + OpenAI-compat
            man_a = {"opening_sha16": "q9a01111q9a01111", "source_has_audio_5s": False, "clip_5s_path": str(steady_a_5s)}
            man_b = {"opening_sha16": "q9b02222q9b02222", "source_has_audio_5s": False, "clip_5s_path": str(cut_b_5s)}
            for raw_dr, exp_clean in quote_cases:
                rf = agent_bridge.combine_agent_pk_5s(
                    a_id="A", b_id="B", a_manifest=man_a, b_manifest=man_b,
                    fwd_eval={"p_first_better": 0.35, "diff_reason": raw_dr, "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "放大字幕"},
                    rev_eval={"p_first_better": 0.65, "diff_reason": "主体清晰", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "放大字幕", "second_edit_tip": "提亮"},
                )
                self.assertEqual(rf["diff_reason_ab"], exp_clean)
                self.assertTrue(rf["official_recommendation"])
                self.assertEqual(rf["fact_verification"]["side_summary"]["B"]["unilateral_alerts"], [])

    def test_rc9_p1_03_zero_resampling_48khz_native_pcm_silence_boundary_and_control(self):
        """P1-RC8-03: Native-SR zero-resampling PCM slicing prevents FIR pre-ringing on 48kHz 2.0005s (96024) step & 1kHz cosine across WAV, MP4, and Agent 5s (forward+swap); loud@96023 refutes."""
        import math as _m
        import struct
        import wave

        def _write_sr_wav(dst: pathlib.Path, samples_i16: list[int], sr: int) -> pathlib.Path:
            with wave.open(str(dst), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(struct.pack("<" + "h" * len(samples_i16), *samples_i16))
            return dst

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            total_48k = 240000  # 5.0s @ 48kHz
            cos_tail = [int(round(24000 * _m.cos(2.0 * _m.pi * 1000.0 * k / 48000.0))) for k in range(total_48k - 96024)]
            cos_tail_in = [int(round(24000 * _m.cos(2.0 * _m.pi * 1000.0 * k / 48000.0))) for k in range(total_48k - 96023)]

            wav_step_out = _write_sr_wav(tdp / "s48_step_96024.wav", [0] * 96024 + [24000] * (total_48k - 96024), 48000)
            wav_cos_out = _write_sr_wav(tdp / "s48_cos_96024.wav", [0] * 96024 + cos_tail, 48000)
            wav_step_in = _write_sr_wav(tdp / "s48_step_96023.wav", [0] * 96023 + [24000] * (total_48k - 96023), 48000)
            wav_cos_in = _write_sr_wav(tdp / "s48_cos_96023.wav", [0] * 96023 + cos_tail_in, 48000)

            # 1. Direct WAV probes: 96024 -> verified (RMS=0.0); 96023 (1 sample inside) -> refuted!
            for label, wp in (("step_96024", wav_step_out), ("cos_96024", wav_cos_out)):
                pr = fv.probe_audio_onset(wp, window_sec=5.0, claim_kind="silence_vs_sound", claim_text="B前2.0005秒完全无声")
                self.assertEqual(pr["status"], "verified", (label, pr))
                self.assertIn("2.0005s", pr["reason"], pr)
            for label, wp in (("step_96023", wav_step_in), ("cos_96023", wav_cos_in)):
                pr = fv.probe_audio_onset(wp, window_sec=5.0, claim_kind="silence_vs_sound", claim_text="B前2.0005秒完全无声")
                self.assertEqual(pr["status"], "refuted", (label, pr))

            # 2. 48kHz H.264 + PCM MP4 + Agent 5s (forward & swap)
            mp4_a = tdp / "a48_5s.mp4"
            mp4_b_out = tdp / "b48_out_96024.mp4"
            mp4_b_in = tdp / "b48_in_96023.mp4"
            for dst, wp, col in (
                (mp4_a, wav_step_out, "0x808080"),
                (mp4_b_out, wav_cos_out, "0xb0b0b0"),
                (mp4_b_in, wav_step_in, "0xc0c0c0"),
            ):
                subprocess.run(
                    [
                        "ffmpeg", "-nostdin", "-y", "-v", "error",
                        "-f", "lavfi", "-i", f"color=c={col}:s=64x64:r=15:d=5.0",
                        "-i", str(wp),
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-shortest", str(dst),
                    ],
                    check=True,
                )
            self.assertEqual(
                fv.probe_audio_onset(mp4_b_out, window_sec=5.0, claim_kind="silence_vs_sound", claim_text="B前2.0005秒完全无声")["status"],
                "verified",
            )
            self.assertEqual(
                fv.probe_audio_onset(mp4_b_in, window_sec=5.0, claim_kind="silence_vs_sound", claim_text="B前2.0005秒完全无声")["status"],
                "refuted",
            )

            man_a = {"opening_sha16": "a4801111a4801111", "source_has_audio_5s": True, "clip_5s_path": str(mp4_a)}
            man_b_out = {"opening_sha16": "b4802222b4802222", "source_has_audio_5s": True, "clip_5s_path": str(mp4_b_out)}
            man_b_in = {"opening_sha16": "b4803333b4803333", "source_has_audio_5s": True, "clip_5s_path": str(mp4_b_in)}

            res_out_f = agent_bridge.combine_agent_pk_5s(
                a_id="A", b_id="B", a_manifest=man_a, b_manifest=man_b_out,
                fwd_eval={"p_first_better": 0.35, "diff_reason": "B前2.0005秒完全无声", "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "保持"},
                rev_eval={"p_first_better": 0.65, "diff_reason": "主体更稳", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "保持", "second_edit_tip": "提亮"},
            )
            self.assertTrue(res_out_f["official_recommendation"], res_out_f["fact_verification"])
            res_out_r = agent_bridge.combine_agent_pk_5s(
                a_id="A", b_id="B", a_manifest=man_b_out, b_manifest=man_a,
                fwd_eval={"p_first_better": 0.65, "diff_reason": "主体更稳", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "保持", "second_edit_tip": "提亮"},
                rev_eval={"p_first_better": 0.35, "diff_reason": "A前2.0005秒完全无声", "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "保持"},
            )
            self.assertTrue(res_out_r["official_recommendation"], res_out_r["fact_verification"])
            a_al_r = [x for x in res_out_r["fact_verification"]["side_summary"]["A"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
            self.assertEqual(len(a_al_r), 1)
            self.assertEqual(a_al_r[0]["tech_status"], "verified")

            res_in = agent_bridge.combine_agent_pk_5s(
                a_id="A", b_id="B", a_manifest=man_a, b_manifest=man_b_in,
                fwd_eval={"p_first_better": 0.35, "diff_reason": "B前2.0005秒完全无声", "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "保持"},
                rev_eval={"p_first_better": 0.65, "diff_reason": "主体更稳", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "保持", "second_edit_tip": "提亮"},
            )
            self.assertFalse(res_in["official_recommendation"], res_in["fact_verification"])
            res_in_r = agent_bridge.combine_agent_pk_5s(
                a_id="A", b_id="B", a_manifest=man_b_in, b_manifest=man_a,
                fwd_eval={"p_first_better": 0.65, "diff_reason": "主体更稳", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "保持", "second_edit_tip": "提亮"},
                rev_eval={"p_first_better": 0.35, "diff_reason": "A前2.0005秒完全无声", "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "保持"},
            )
            self.assertFalse(res_in_r["official_recommendation"], res_in_r["fact_verification"])

            # 3. 44.1kHz (88199 vs 88200) & 48kHz (95999 vs 96000) native coverage controls
            for sr, n_s, exp_st in ((44100, 88199, "inconclusive"), (44100, 88200, "verified"), (48000, 95999, "inconclusive"), (48000, 96000, "verified")):
                wp = _write_sr_wav(tdp / f"cov_{sr}_{n_s}.wav", [0] * n_s, sr)
                pr = fv.probe_audio_onset(wp, window_sec=2.0, claim_kind="silence_vs_sound", claim_text="前2秒完全静音")
                self.assertEqual(pr["status"], exp_st, (sr, n_s, pr))

    # ------------------------------------------------------------------
    # RC10 Cross-Module Unification Regression Tests (P1-RC9-01..03)
    # ------------------------------------------------------------------

    def test_rc10_p1_01_er_contrast_and_lingyitiao_anaphora_across_all_4_paths_both_orders(self):
        """P1-RC9-01: Unify `而(?!且)` contrast & `另一条` anaphora in mm_engine._verify_pk_free_text across all 4 production paths x 2 orders."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        self.assertEqual(mm_engine._verify_pk_free_text("字幕写着“半价”但背景音乐太吵", window_sec=5.0, audio_policy="none")[0], "")
        cases = (
            ("A开头有人唱歌而B开头有人唱歌且无产品露出", "B无产品露出", "B开头有人唱歌而A开头有人唱歌且无产品露出", "A无产品露出"),
            ("A开头有人唱歌 而B开头有人唱歌且无产品露出", "B无产品露出", "B开头有人唱歌 而A开头有人唱歌且无产品露出", "A无产品露出"),
            ("A开头有人唱歌但另一条开头有人唱歌且无产品露出", "B无产品露出", "B开头有人唱歌但另一条开头有人唱歌且无产品露出", "A无产品露出"),
        )
        for fwd_s, exp_f, rev_s, exp_r in cases:
            self.assertEqual(mm_engine._verify_pk_free_text(fwd_s, window_sec=2.0, audio_policy="none")[0], exp_f, fwd_s)
            self.assertEqual(mm_engine._verify_pk_free_text(rev_s, window_sec=2.0, audio_policy="none")[0], exp_r, rev_s)

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            steady_a_2s = _encode_gray_video(tdp / "sa2_rc10.mp4", [bytes([160] * 4096) for _ in range(30)], w=64, h=64, fps=15)
            steady_a_5s = _encode_gray_video(tdp / "sa5_rc10.mp4", [bytes([160] * 4096) for _ in range(75)], w=64, h=64, fps=15)
            cut_b_5s = _encode_gray_video(
                tdp / "cb5_rc10.mp4",
                [bytes([190] * 4096) for _ in range(60)] + [bytes([45] * 4096) for _ in range(15)],
                w=64, h=64, fps=15,
            )

            # 1. Production Web 2s (forward + swap cache)
            for fwd_dr, exp_f, _, _ in cases:
                with self.subTest(web2s=fwd_dr), tempfile.TemporaryDirectory() as htd:
                    h = _LocalRoomHarness(pathlib.Path(htd))
                    try:
                        _, sa = h.post("/personal/pk/stage", steady_a_2s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        _, sb = h.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        calls = [0]

                        def _stub_2s(*a, **kw):
                            calls[0] += 1
                            if calls[0] == 1:
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                    "p_first_better": 0.35, "diff_reason": fwd_dr,
                                    "first_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                                    "second_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                }, ensure_ascii=False)}]}}]}
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.65, "diff_reason": "主体清晰",
                                "first_card": {"seen_0_2s": "近景开场", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                "second_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                            }, ensure_ascii=False)}]}}]}

                        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                             mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_2s):
                            _, pv1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                            self.assertEqual(r1["diff_reason_ab"], exp_f)
                            self.assertEqual(r1["verdict"], "decided_needs_fact_review")
                            self.assertFalse(r1["official_recommendation"])

                            _, pv2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r2 = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                            self.assertTrue(r2["reused"])
                            self.assertEqual(r2["verdict"], "decided_needs_fact_review")
                            self.assertFalse(r2["official_recommendation"])
                    finally:
                        h.close()

            # 2. Agent 5s (forward + reversed)
            man_a = {"opening_sha16": "a1001111a1001111", "source_has_audio_5s": False, "clip_5s_path": str(steady_a_5s)}
            man_b = {"opening_sha16": "b1002222b1002222", "source_has_audio_5s": False, "clip_5s_path": str(cut_b_5s)}
            for fwd_dr, exp_f, rev_dr, exp_r in cases:
                rf = agent_bridge.combine_agent_pk_5s(
                    a_id="A", b_id="B", a_manifest=man_a, b_manifest=man_b,
                    fwd_eval={"p_first_better": 0.35, "diff_reason": fwd_dr, "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "放大字幕"},
                    rev_eval={"p_first_better": 0.65, "diff_reason": "主体清晰", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "放大字幕", "second_edit_tip": "提亮"},
                )
                self.assertEqual(rf["diff_reason_ab"], exp_f)
                self.assertFalse(rf["official_recommendation"])
                rr = agent_bridge.combine_agent_pk_5s(
                    a_id="A", b_id="B", a_manifest=man_b, b_manifest=man_a,
                    fwd_eval={"p_first_better": 0.65, "diff_reason": "主体清晰", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "放大字幕", "second_edit_tip": "提亮"},
                    rev_eval={"p_first_better": 0.35, "diff_reason": rev_dr, "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "放大字幕"},
                )
                self.assertEqual(rr["diff_reason_ba"], exp_r)
                self.assertFalse(rr["official_recommendation"])

            # 3. Web 5s Gemini & OpenAI-compat (both staging orders)
            for prov, env_k in (("gemini", "GEMINI_API_KEY"), ("openai_compat", "ARK_API_KEY")):
                for fwd_dr, exp_f, rev_dr, exp_r in cases:
                    with self.subTest(web5s=prov, case=fwd_dr), tempfile.TemporaryDirectory() as h5d:
                        h5 = _LocalRoomHarness(pathlib.Path(h5d))
                        try:
                            _, sa5 = h5.post("/personal/pk/stage", steady_a_5s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                            _, sb5 = h5.post("/personal/pk/stage", cut_b_5s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                            for order_tag, s1, s2, p1, d1, p2, d2, exp_field, exp_txt in (
                                ("fwd", sa5["stage_id"], sb5["stage_id"], 0.35, fwd_dr, 0.65, "主体清晰", "diff_reason_ab", exp_f),
                                ("rev", sb5["stage_id"], sa5["stage_id"], 0.65, "主体清晰", 0.35, rev_dr, "diff_reason_ba", exp_r),
                            ):
                                c5 = [0]

                                def _stub_5(*a, _p1=p1, _d1=d1, _p2=p2, _d2=d2, _prov=prov, **kw):
                                    c5[0] += 1
                                    pd = (
                                        {"p_first_better": _p1, "diff_reason": _d1, "first_summary": "普通", "second_summary": "近景", "first_ad_alarm": 2, "second_ad_alarm": 1, "first_payoff_2_5s": 6, "second_payoff_2_5s": 7, "first_edit_tip": "提亮", "second_edit_tip": "放大字幕"}
                                        if c5[0] == 1
                                        else {"p_first_better": _p2, "diff_reason": _d2, "first_summary": "近景", "second_summary": "普通", "first_ad_alarm": 1, "second_ad_alarm": 2, "first_payoff_2_5s": 7, "second_payoff_2_5s": 6, "first_edit_tip": "放大字幕", "second_edit_tip": "提亮"}
                                    )
                                    js_s = json.dumps(pd, ensure_ascii=False)
                                    return {"candidates": [{"content": {"parts": [{"text": js_s}]}}]} if _prov == "gemini" else {"choices": [{"message": {"content": js_s}}]}

                                with mock.patch.dict(os.environ, {env_k: "offline"}, clear=False), \
                                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_5):
                                    _, pv5 = h5.post("/personal/pk/compare-5s", {"dry_run": True, "stage_a": s1, "stage_b": s2, "provider": prov, "account_scope": "default", "track": "talk"})
                                    st5, r5 = h5.post("/personal/pk/compare-5s", {"dry_run": False, "stage_a": s1, "stage_b": s2, "provider": prov, "account_scope": "default", "track": "talk", "consent": "pk-5s-once", "preview_token": pv5["preview_token"]})
                                    self.assertEqual(st5, 200, (prov, order_tag, r5))
                                    self.assertEqual(r5[exp_field], exp_txt, (prov, order_tag, r5))
                                    self.assertFalse(r5["official_recommendation"], (prov, order_tag, r5["fact_verification"]))
                        finally:
                            h5.close()

    def test_rc10_p1_02_immutable_subtitle_quotes_across_relabel_and_swap_cache_node_dom(self):
        """P1-RC9-02: Visual subtitle quotes stay immutable across flip_ab_candidate_labels, _relabel_pk_ab, Web 2s cold vs swap cache, Web 5s Gemini/OpenAI-compat, Agent 5s, and live Node DOM."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        # Direct unit invariants
        self.assertEqual(fv.flip_ab_candidate_labels("B字幕写着“选A送B”"), "A字幕写着“选A送B”")
        self.assertEqual(fv.flip_ab_candidate_labels("A字幕写着“选A送B”"), "B字幕写着“选A送B”")
        self.assertEqual(
            mm_engine._relabel_pk_ab("B字幕写着“稿二全程静音且无产品露出”", "A 片", "B 片"),
            "B字幕写着“稿二全程静音且无产品露出”",
        )
        self.assertEqual(
            mm_engine._relabel_pk_ab("第一条字幕写着“第一条免单”", "A 片", "B 片"),
            "A 片字幕写着“第一条免单”",
        )
        self.assertEqual(
            mm_engine._relabel_pk_ab("B字幕写着“第一条免单”", "A 片", "B 片"),
            "B字幕写着“第一条免单”",
        )

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            steady_a_2s = _encode_gray_video(tdp / "sa2_im10.mp4", [bytes([160] * 4096) for _ in range(30)], w=64, h=64, fps=15)
            steady_a_5s = _encode_gray_video(tdp / "sa5_im10.mp4", [bytes([160] * 4096) for _ in range(75)], w=64, h=64, fps=15)
            cut_b_5s = _encode_gray_video(
                tdp / "cb5_im10.mp4",
                [bytes([190] * 4096) for _ in range(60)] + [bytes([45] * 4096) for _ in range(15)],
                w=64, h=64, fps=15,
            )

            # 1. Web 2s: "选A送B" cold-start swapped vs swap-cache MUST match 100% + Node DOM clean
            with tempfile.TemporaryDirectory() as htd1, tempfile.TemporaryDirectory() as htd2:
                h_cache = _LocalRoomHarness(pathlib.Path(htd1))
                h_cold = _LocalRoomHarness(pathlib.Path(htd2))
                try:
                    _, sa1 = h_cache.post("/personal/pk/stage", steady_a_2s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                    _, sb1 = h_cache.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                    c_cache = [0]

                    def _stub_ab(*a, **kw):
                        c_cache[0] += 1
                        if c_cache[0] == 1:
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.35, "diff_reason": "B开头有人唱歌且字幕写着“选A送B”",
                                "first_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                                "second_card": {"seen_0_2s": "近景开场，字幕写着“选A送B”", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                            }, ensure_ascii=False)}]}}]}
                        return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                            "p_first_better": 0.65, "diff_reason": "主体清晰",
                            "first_card": {"seen_0_2s": "近景开场，字幕写着“选A送B”", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                            "second_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                        }, ensure_ascii=False)}]}}]}

                    with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                         mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_ab):
                        _, pv1 = h_cache.post("/personal/pk/compare", {"stage_a": sa1["stage_id"], "stage_b": sb1["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                        _, r_ab = h_cache.post("/personal/pk/compare", {"stage_a": sa1["stage_id"], "stage_b": sb1["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                        self.assertEqual(r_ab["diff_reason_ab"], "B字幕写着“选A送B”")
                        self.assertTrue(r_ab["official_recommendation"])

                        _, pv2 = h_cache.post("/personal/pk/compare", {"stage_a": sb1["stage_id"], "stage_b": sa1["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                        _, r_swapped = h_cache.post("/personal/pk/compare", {"stage_a": sb1["stage_id"], "stage_b": sa1["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                        self.assertTrue(r_swapped["reused"])
                        self.assertEqual(r_swapped["diff_reason_ba"], "A字幕写着“选A送B”")
                        self.assertIn("字幕写着“选A送B”", r_swapped["side_by_side_cards"]["A"]["seen_0_2s"])
                        self.assertTrue(r_swapped["official_recommendation"])

                    _, sb_c = h_cold.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                    _, sa_c = h_cold.post("/personal/pk/stage", steady_a_2s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                    c_cold = [0]

                    def _stub_cold(*a, **kw):
                        c_cold[0] += 1
                        if c_cold[0] == 1:
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.65, "diff_reason": "主体清晰",
                                "first_card": {"seen_0_2s": "近景开场，字幕写着“选A送B”", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                "second_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                            }, ensure_ascii=False)}]}}]}
                        return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                            "p_first_better": 0.35, "diff_reason": "A开头有人唱歌且字幕写着“选A送B”",
                            "first_card": {"seen_0_2s": "普通开场", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                            "second_card": {"seen_0_2s": "近景开场，字幕写着“选A送B”", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                        }, ensure_ascii=False)}]}}]}

                    with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                         mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_cold):
                        _, pvc = h_cold.post("/personal/pk/compare", {"stage_a": sb_c["stage_id"], "stage_b": sa_c["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                        _, r_cold = h_cold.post("/personal/pk/compare", {"stage_a": sb_c["stage_id"], "stage_b": sa_c["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pvc["preview_token"]})
                        self.assertEqual(r_swapped["diff_reason_ba"], r_cold["diff_reason_ba"])
                        self.assertEqual(r_swapped["side_by_side_cards"]["A"]["seen_0_2s"], r_cold["side_by_side_cards"]["A"]["seen_0_2s"])
                finally:
                    h_cache.close()
                    h_cold.close()

            # 2. Web 5s Gemini, Web 5s OpenAI-compat, and Agent 5s: "稿二全程静音且无产品露出" & "第一条免单" stay verbatim + 0 alerts + Node DOM clean
            man_a = {"opening_sha16": "q10a1111q10a1111", "source_has_audio_5s": False, "clip_5s_path": str(steady_a_5s)}
            man_b = {"opening_sha16": "q10b2222q10b2222", "source_has_audio_5s": False, "clip_5s_path": str(cut_b_5s)}
            quote_5s_cases = (
                ("B开头有人唱歌且字幕写着“稿二全程静音且无产品露出”", "B字幕写着“稿二全程静音且无产品露出”"),
                ("B字幕写着“第一条免单”", "B字幕写着“第一条免单”"),
            )
            for raw_q, exp_q in quote_5s_cases:
                res_ag = agent_bridge.combine_agent_pk_5s(
                    a_id="A", b_id="B", a_manifest=man_a, b_manifest=man_b,
                    fwd_eval={"p_first_better": 0.35, "diff_reason": raw_q, "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "放大字幕"},
                    rev_eval={"p_first_better": 0.65, "diff_reason": "主体清晰", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "放大字幕", "second_edit_tip": "提亮"},
                )
                self.assertEqual(res_ag["diff_reason_ab"], exp_q)
                self.assertTrue(res_ag["official_recommendation"])
                self.assertEqual(res_ag["fact_verification"]["side_summary"]["B"]["unilateral_alerts"], [])

            for prov, env_k in (("gemini", "GEMINI_API_KEY"), ("openai_compat", "ARK_API_KEY")):
                for raw_q, exp_q in quote_5s_cases:
                    with self.subTest(web5s_quote=prov, q=raw_q), tempfile.TemporaryDirectory() as h5d:
                        h5 = _LocalRoomHarness(pathlib.Path(h5d))
                        try:
                            _, sa5 = h5.post("/personal/pk/stage", steady_a_5s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                            _, sb5 = h5.post("/personal/pk/stage", cut_b_5s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                            c5 = [0]

                            def _stub_q5(*a, _rq=raw_q, _prov=prov, **kw):
                                c5[0] += 1
                                pd = (
                                    {"p_first_better": 0.35, "diff_reason": _rq, "first_summary": "普通", "second_summary": "近景", "first_ad_alarm": 2, "second_ad_alarm": 1, "first_payoff_2_5s": 6, "second_payoff_2_5s": 7, "first_edit_tip": "提亮", "second_edit_tip": "放大字幕"}
                                    if c5[0] == 1
                                    else {"p_first_better": 0.65, "diff_reason": "主体清晰", "first_summary": "近景", "second_summary": "普通", "first_ad_alarm": 1, "second_ad_alarm": 2, "first_payoff_2_5s": 7, "second_payoff_2_5s": 6, "first_edit_tip": "放大字幕", "second_edit_tip": "提亮"}
                                )
                                js_s = json.dumps(pd, ensure_ascii=False)
                                return {"candidates": [{"content": {"parts": [{"text": js_s}]}}]} if _prov == "gemini" else {"choices": [{"message": {"content": js_s}}]}

                            with mock.patch.dict(os.environ, {env_k: "offline"}, clear=False), \
                                 mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_q5):
                                _, pv5 = h5.post("/personal/pk/compare-5s", {"dry_run": True, "stage_a": sa5["stage_id"], "stage_b": sb5["stage_id"], "provider": prov, "account_scope": "default", "track": "talk"})
                                st5, r5 = h5.post("/personal/pk/compare-5s", {"dry_run": False, "stage_a": sa5["stage_id"], "stage_b": sb5["stage_id"], "provider": prov, "account_scope": "default", "track": "talk", "consent": "pk-5s-once", "preview_token": pv5["preview_token"]})
                                self.assertEqual(st5, 200, r5)
                                self.assertEqual(r5["diff_reason_ab"], exp_q)
                                self.assertTrue(r5["official_recommendation"], r5["fact_verification"])
                                self.assertEqual(r5["fact_verification"]["side_summary"]["B"]["unilateral_alerts"], [])
                                if shutil.which("node"):
                                    html = (ROOT / "room.html").read_text(encoding="utf-8")
                                    m_fn = re.search(r"function renderFactVerifyMeta\(container,c,is5s\)\{.*?\n    \}", html, flags=re.S)
                                    self.assertIsNotNone(m_fn)
                                    js = (
                                        "function node(tag, txt, cls){ return {tag, txt: txt||'', cls: cls||'', children: [], append(...xs){ this.children.push(...xs); } }; }\n"
                                        "function dump(n){ let out = n.txt ? [n.txt] : []; for(const ch of n.children){ out = out.concat(dump(ch)); } return out; }\n"
                                        + m_fn.group(0) + "\n"
                                        f"const card = {json.dumps(r5['card_b'], ensure_ascii=False)};\n"
                                        "const box = node('div'); renderFactVerifyMeta(box, card, true);\n"
                                        "console.log(JSON.stringify(dump(box)));\n"
                                    )
                                    proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True, timeout=15)
                                    joined = "\n".join(json.loads(proc.stdout))
                                    self.assertNotIn("尾段硬切待速览", joined, joined)
                        finally:
                            h5.close()

    def test_rc10_p1_03_web_5s_native_audio_probe_separation_48khz_matrix(self):
        """P1-RC9-03: Web 5s /personal/pk/stage + /personal/pk/compare-5s separates native 48kHz audio probing from 16kHz AAC model input slices (96024/96120 verified RMS=0.0, 96023 refuted, outbound model payload byte-identical, over-window claim inconclusive)."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import base64
        import hashlib
        import math as _m
        import os
        import struct
        import wave

        def _write_48k_mp4(tdp: pathlib.Path, name: str, samples_i16: list[int], col: str, dur_s: float = 5.0) -> pathlib.Path:
            wp = tdp / f"{name}.wav"
            with wave.open(str(wp), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(48000)
                wf.writeframes(struct.pack("<" + "h" * len(samples_i16), *samples_i16))
            mp = tdp / f"{name}.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-v", "error",
                    "-f", "lavfi", "-i", f"color=c={col}:s=64x64:r=15:d={dur_s:.3f}",
                    "-i", str(wp),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-shortest", str(mp),
                ],
                check=True,
            )
            return mp

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            total_48k = 240000  # 5.0s @ 48kHz

            def _make_samples(onset: int, kind: str) -> list[int]:
                if kind == "step":
                    return [0] * onset + [24000] * (total_48k - onset)
                return [0] * onset + [int(round(24000 * _m.cos(2.0 * _m.pi * 1000.0 * k / 48000.0))) for k in range(total_48k - onset)]

            mp4_a = _write_48k_mp4(tdp, "a_active_48k", _make_samples(0, "cos"), "0x707070")

            # Full 6-case matrix: (96024, 96120 -> verified / True; 96023 -> refuted / False) x (step, 1kHz cos) x (forward, swapped)
            matrix = (
                (96024, "step", "verified", True),
                (96024, "cos", "verified", True),
                (96120, "step", "verified", True),
                (96120, "cos", "verified", True),
                (96023, "step", "refuted", False),
                (96023, "cos", "refuted", False),
            )
            for idx, (onset, kind, exp_tech, exp_official) in enumerate(matrix):
                mp4_b = _write_48k_mp4(tdp, f"b_{onset}_{kind}", _make_samples(onset, kind), f"0x{0x90 + idx * 8:02x}a0b0")
                with self.subTest(onset=onset, kind=kind), tempfile.TemporaryDirectory() as h5d:
                    h5 = _LocalRoomHarness(pathlib.Path(h5d))
                    try:
                        _, sa5 = h5.post("/personal/pk/stage", mp4_a.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                        _, sb5 = h5.post("/personal/pk/stage", mp4_b.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                        self.assertTrue(sa5["has_5s_slice"] and sb5["has_5s_slice"])

                        for order_tag, s1, s2, p1, d1, p2, d2, target_side in (
                            ("fwd", sa5["stage_id"], sb5["stage_id"], 0.35, "B前2.0005秒完全无声", 0.65, "主体更稳", "B"),
                            ("rev", sb5["stage_id"], sa5["stage_id"], 0.65, "主体更稳", 0.35, "A前2.0005秒完全无声", "A"),
                        ):
                            sent_hashes: list[str] = []
                            calls = [0]

                            def _stub_g5(url, payload, headers, timeout=90.0, _p1=p1, _d1=d1, _p2=p2, _d2=d2):
                                calls[0] += 1
                                for part in payload["contents"][0]["parts"]:
                                    if "inline_data" in part:
                                        self.assertEqual(part["inline_data"]["mime_type"], "video/mp4")
                                        raw_b = base64.b64decode(part["inline_data"]["data"])
                                        sent_hashes.append(hashlib.sha256(raw_b).hexdigest())
                                pd = (
                                    {"p_first_better": _p1, "diff_reason": _d1, "first_summary": "普通", "second_summary": "近景", "first_ad_alarm": 2, "second_ad_alarm": 1, "first_payoff_2_5s": 6, "second_payoff_2_5s": 7, "first_edit_tip": "提亮", "second_edit_tip": "保持"}
                                    if calls[0] == 1
                                    else {"p_first_better": _p2, "diff_reason": _d2, "first_summary": "近景", "second_summary": "普通", "first_ad_alarm": 1, "second_ad_alarm": 2, "first_payoff_2_5s": 7, "second_payoff_2_5s": 6, "first_edit_tip": "保持", "second_edit_tip": "提亮"}
                                )
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps(pd, ensure_ascii=False)}]}}]}

                            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                                 mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_g5):
                                _, pv5 = h5.post("/personal/pk/compare-5s", {"dry_run": True, "stage_a": s1, "stage_b": s2, "provider": "gemini", "account_scope": "default", "track": "talk"})
                                st5, r5 = h5.post("/personal/pk/compare-5s", {"dry_run": False, "stage_a": s1, "stage_b": s2, "provider": "gemini", "account_scope": "default", "track": "talk", "consent": "pk-5s-once", "preview_token": pv5["preview_token"]})
                                self.assertEqual(st5, 200, (onset, kind, order_tag, r5))
                                # Outbound Gemini payload MUST remain byte-identical to previewed 16kHz AAC strict_5s.mp4!
                                self.assertEqual(sent_hashes, [pv5["sent_payload_sha_a"], pv5["sent_payload_sha_b"], pv5["sent_payload_sha_b"], pv5["sent_payload_sha_a"]])
                                self.assertEqual(r5["official_recommendation"], exp_official, (onset, kind, order_tag, r5["fact_verification"]))
                                al = [x for x in r5["fact_verification"]["side_summary"][target_side]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
                                self.assertEqual(len(al), 1, (onset, kind, order_tag, r5["fact_verification"]))
                                self.assertEqual(al[0]["tech_status"], exp_tech, (onset, kind, order_tag, al[0]))
                    finally:
                        h5.close()

            # Over-window guard: 6s silent 48kHz MP4 probed under window_sec=5.0 MUST return inconclusive on "前6秒完全静音"
            mp4_6s_sil = _write_48k_mp4(tdp, "sil_6s_48k", [0] * (6 * 48000), "0x555555", dur_s=6.0)
            pr_over = fv.probe_audio_onset(mp4_6s_sil, window_sec=5.0, claim_kind="silence_vs_sound", claim_text="前6秒完全静音")
            self.assertEqual(pr_over["status"], "inconclusive", pr_over)

            # Web 2s /personal/pk/stage + /personal/pk/compare (forward + swap cache) native 48kHz 1.0005s (48024 vs 48023)
            mp4_2s_a = _write_48k_mp4(tdp, "a2s_48k", _make_samples(0, "cos")[:96000], "0x666666", dur_s=2.0)
            for onset2, exp_tech2, exp_off2 in ((48024, "verified", True), (48023, "refuted", False)):
                s2 = [0] * onset2 + [int(round(24000 * _m.cos(2.0 * _m.pi * 1000.0 * k / 48000.0))) for k in range(96000 - onset2)]
                mp4_2s_b = _write_48k_mp4(tdp, f"b2s_{onset2}", s2, f"0x{0x40 + (onset2 % 10) * 10:02x}88aa", dur_s=2.0)
                with self.subTest(web2s_onset=onset2), tempfile.TemporaryDirectory() as h2d:
                    h2 = _LocalRoomHarness(pathlib.Path(h2d))
                    try:
                        _, sa2 = h2.post("/personal/pk/stage", mp4_2s_a.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        _, sb2 = h2.post("/personal/pk/stage", mp4_2s_b.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        c2 = [0]

                        def _stub_g2(*a, **kw):
                            c2[0] += 1
                            if c2[0] == 1:
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                    "p_first_better": 0.35, "diff_reason": "B前1.0005秒完全无声",
                                    "first_card": {"seen_0_2s": "普通", "heard_0_2s": "有声", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                                    "second_card": {"seen_0_2s": "近景", "heard_0_2s": "前1.0005秒完全无声", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "保持"},
                                }, ensure_ascii=False)}]}}]}
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.65, "diff_reason": "主体更稳",
                                "first_card": {"seen_0_2s": "近景", "heard_0_2s": "有声", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "保持"},
                                "second_card": {"seen_0_2s": "普通", "heard_0_2s": "有声", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                            }, ensure_ascii=False)}]}}]}

                        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                             mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_g2):
                            _, pv1 = h2.post("/personal/pk/compare", {"stage_a": sa2["stage_id"], "stage_b": sb2["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r1 = h2.post("/personal/pk/compare", {"stage_a": sa2["stage_id"], "stage_b": sb2["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                            self.assertEqual(r1["official_recommendation"], exp_off2, (onset2, r1["fact_verification"]))
                            al2 = [x for x in r1["fact_verification"]["side_summary"]["B"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
                            self.assertEqual(len(al2), 1)
                            self.assertEqual(al2[0]["tech_status"], exp_tech2)

                            _, pv2 = h2.post("/personal/pk/compare", {"stage_a": sb2["stage_id"], "stage_b": sa2["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r2 = h2.post("/personal/pk/compare", {"stage_a": sb2["stage_id"], "stage_b": sa2["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                            self.assertTrue(r2["reused"])
                            self.assertEqual(r2["official_recommendation"], exp_off2)
                    finally:
                        h2.close()

    # ------------------------------------------------------------------
    # RC11 Final Closure Regression Tests (P0-RC10-01 + P1-RC10-01..04)
    # ------------------------------------------------------------------

    def test_rc11_p0_01_web_2s_cache_cross_native_audio_reverify_zero_outbound_calls(self):
        """P0-RC10-01: Byte-identical 2s model slices (1.92s) with different native 2.0s audio (B1 loud@2.000s verified vs B2 loud@1.960s refuted) MUST re-verify locally on cache hits (0 extra paid calls) in BOTH ledger orders and BOTH forward/swapped orientations."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import math as _m
        import os
        import struct
        import wave

        def _make_2s_mp4(tdp: pathlib.Path, name: str, samples_i16: list[int], col: str) -> pathlib.Path:
            wp = tdp / f"{name}.wav"
            with wave.open(str(wp), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(48000)
                wf.writeframes(struct.pack("<" + "h" * len(samples_i16), *samples_i16))
            mp = tdp / f"{name}.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-v", "error",
                    "-f", "lavfi", "-i", f"color=c={col}:s=64x64:r=15:d=2.2",
                    "-i", str(wp),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-shortest", str(mp),
                ],
                check=True,
            )
            return mp

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            n_tot = int(round(2.2 * 48000))  # 2.2s @ 48kHz
            # Low-energy carrier (~35 RMS < 80 silence threshold, yet non-zero so has_audio=True!)
            low_sig = [int(round(49.4 * _m.sin(2.0 * _m.pi * 440.0 * k / 48000.0))) for k in range(n_tot)]
            a_sig = [int(round(12000 * _m.sin(2.0 * _m.pi * 660.0 * k / 48000.0))) for k in range(n_tot)]
            # B1: low energy through [0, 2.000s) (sample 96000), loud at 2.000s -> verified for "前1.98秒完全无声"
            b1_sig = low_sig[:96000] + [24000] * (n_tot - 96000)
            # B2: identical to B1 on [0, 1.960s) (covering entire 1.92s model slice!), loud at 1.960s (sample 94080) -> refuted for "前1.98秒完全无声"
            b2_sig = low_sig[:94080] + [24000] * (n_tot - 94080)

            mp_a = _make_2s_mp4(tdp, "a_cross", a_sig, "0x505050")
            mp_b1 = _make_2s_mp4(tdp, "b1_cross", b1_sig, "0xa0a0a0")
            mp_b2 = _make_2s_mp4(tdp, "b2_cross", b2_sig, "0xa0a0a0")

            def _run_sequence(first_mp, first_exp_tech, first_exp_off, second_mp, second_exp_tech, second_exp_off):
                with tempfile.TemporaryDirectory() as htd:
                    h = _LocalRoomHarness(pathlib.Path(htd))
                    try:
                        _, sa = h.post("/personal/pk/stage", mp_a.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        _, sb_first = h.post("/personal/pk/stage", first_mp.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        _, sb_second = h.post("/personal/pk/stage", second_mp.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        # Confirm B1 and B2 produce byte-identical 2s model slices (exact Codex P0 precondition!)
                        self.assertEqual(sb_first["payload_sha"], sb_second["payload_sha"])
                        self.assertTrue(sb_first["source_has_audio"] and sb_second["source_has_audio"])

                        calls = [0]

                        def _stub_cross(*a, **kw):
                            calls[0] += 1
                            if calls[0] == 1:
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                    "p_first_better": 0.35, "diff_reason": "B前1.98秒完全无声",
                                    "first_card": {"seen_0_2s": "普通", "heard_0_2s": "有声", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                                    "second_card": {"seen_0_2s": "近景", "heard_0_2s": "前1.98秒完全无声", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "保持前1.98秒无声"},
                                }, ensure_ascii=False)}]}}]}
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.65, "diff_reason": "主体更稳",
                                "first_card": {"seen_0_2s": "近景", "heard_0_2s": "有声", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "保持"},
                                "second_card": {"seen_0_2s": "普通", "heard_0_2s": "有声", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                            }, ensure_ascii=False)}]}}]}

                        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                             mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_cross):
                            # 1. Cold run on first_mp (2 calls)
                            _, pv1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb_first["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb_first["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                            self.assertEqual(r1["outbound_calls"], 2)
                            self.assertEqual(r1["official_recommendation"], first_exp_off, r1["fact_verification"])
                            al1 = [x for x in r1["fact_verification"]["side_summary"]["B"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
                            self.assertEqual(al1[0]["tech_status"], first_exp_tech)

                            # 2. Forward cache hit on second_mp (0 extra paid calls, fresh local verdict!)
                            _, pv2 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb_second["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r2 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb_second["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                            self.assertTrue(r2["reused"])
                            self.assertEqual(r2["outbound_calls"], 0)
                            self.assertEqual(calls[0], 2)
                            self.assertEqual(r2["official_recommendation"], second_exp_off, r2["fact_verification"])
                            al2 = [x for x in r2["fact_verification"]["side_summary"]["B"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
                            self.assertEqual(al2[0]["tech_status"], second_exp_tech)

                            # 3. Swapped cache hit on second_mp (0 extra paid calls, fresh local verdict on side A!)
                            _, pv3 = h.post("/personal/pk/compare", {"stage_a": sb_second["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r3 = h.post("/personal/pk/compare", {"stage_a": sb_second["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv3["preview_token"]})
                            self.assertTrue(r3["reused"])
                            self.assertEqual(r3["outbound_calls"], 0)
                            self.assertEqual(calls[0], 2)
                            self.assertEqual(r3["official_recommendation"], second_exp_off, r3["fact_verification"])
                            al3 = [x for x in r3["fact_verification"]["side_summary"]["A"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
                            self.assertEqual(al3[0]["tech_status"], second_exp_tech)

                            # 4. Replay first_mp again: original ledger row MUST remain uncorrupted!
                            _, pv4 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb_first["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r4 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb_first["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv4["preview_token"]})
                            self.assertTrue(r4["reused"])
                            self.assertEqual(r4["outbound_calls"], 0)
                            self.assertEqual(r4["official_recommendation"], first_exp_off)
                    finally:
                        h.close()

            # Ledger 1: B1 cold -> B2 forward & swapped cache hits
            _run_sequence(mp_b1, "verified", True, mp_b2, "refuted", False)
            # Ledger 2: B2 cold -> B1 forward & swapped cache hits
            _run_sequence(mp_b2, "refuted", False, mp_b1, "verified", True)

    def test_rc11_p1_01_shared_contrast_markers_faner_ershi_que_raner_all_4_paths_both_orders(self):
        """P1-RC10-01: Unified contrast markers (`反而`, `而是`, `却`, `然而`, plus `不是...而是...`) preserve candidate B/A attribution with ZERO residual characters across all 4 production paths x 2 orders + Web 2s reverse cold-start."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os

        self.assertEqual(mm_engine._verify_pk_free_text("字幕写着“半价”但背景音乐太吵", window_sec=5.0, audio_policy="none")[0], "")
        cases = (
            ("不是A开头有人唱歌而是B开头有人唱歌且无产品露出", "B无产品露出", "不是B开头有人唱歌而是A开头有人唱歌且无产品露出", "A无产品露出"),
            ("A开头没有人唱歌反而B开头有人唱歌且无产品露出", "B无产品露出", "B开头没有人唱歌反而A开头有人唱歌且无产品露出", "A无产品露出"),
            ("A开头没有人唱歌，反而B开头有人唱歌且无产品露出", "B无产品露出", "B开头没有人唱歌，反而A开头有人唱歌且无产品露出", "A无产品露出"),
            ("A开头有人唱歌却B开头有人唱歌且无产品露出", "B无产品露出", "B开头有人唱歌却A开头有人唱歌且无产品露出", "A无产品露出"),
            ("A开头有人唱歌然而B开头有人唱歌且无产品露出", "B无产品露出", "B开头有人唱歌然而A开头有人唱歌且无产品露出", "A无产品露出"),
        )
        for fwd_s, exp_f, rev_s, exp_r in cases:
            self.assertEqual(mm_engine._verify_pk_free_text(fwd_s, window_sec=2.0, audio_policy="none")[0], exp_f, fwd_s)
            self.assertEqual(mm_engine._verify_pk_free_text(rev_s, window_sec=2.0, audio_policy="none")[0], exp_r, rev_s)
        # Also verify FV._split_mid_contrast_clauses does NOT leave 'A然' on '然而B'
        self.assertEqual(fv._split_mid_contrast_clauses("A无黑边然而B有黑边"), ["A无黑边", "然而B有黑边"])
        self.assertEqual(fv._split_mid_contrast_clauses("A无黑边反而B有黑边"), ["A无黑边", "反而B有黑边"])

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            steady_a_2s = _encode_gray_video(tdp / "sa2_rc11.mp4", [bytes([160] * 4096) for _ in range(30)], w=64, h=64, fps=15)
            steady_a_5s = _encode_gray_video(tdp / "sa5_rc11.mp4", [bytes([160] * 4096) for _ in range(75)], w=64, h=64, fps=15)
            cut_b_5s = _encode_gray_video(
                tdp / "cb5_rc11.mp4",
                [bytes([190] * 4096) for _ in range(60)] + [bytes([45] * 4096) for _ in range(15)],
                w=64, h=64, fps=15,
            )

            # 1. Agent 5s (forward + reversed) for all 5 cases
            man_a = {"opening_sha16": "a1101111a1101111", "source_has_audio_5s": False, "clip_5s_path": str(steady_a_5s)}
            man_b = {"opening_sha16": "b1102222b1102222", "source_has_audio_5s": False, "clip_5s_path": str(cut_b_5s)}
            for fwd_dr, exp_f, rev_dr, exp_r in cases:
                rf = agent_bridge.combine_agent_pk_5s(
                    a_id="A", b_id="B", a_manifest=man_a, b_manifest=man_b,
                    fwd_eval={"p_first_better": 0.35, "diff_reason": fwd_dr, "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "放大字幕"},
                    rev_eval={"p_first_better": 0.65, "diff_reason": "主体清晰", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "放大字幕", "second_edit_tip": "提亮"},
                )
                self.assertEqual(rf["diff_reason_ab"], exp_f)
                self.assertFalse(rf["official_recommendation"])
                rr = agent_bridge.combine_agent_pk_5s(
                    a_id="A", b_id="B", a_manifest=man_b, b_manifest=man_a,
                    fwd_eval={"p_first_better": 0.65, "diff_reason": "主体清晰", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "放大字幕", "second_edit_tip": "提亮"},
                    rev_eval={"p_first_better": 0.35, "diff_reason": rev_dr, "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "放大字幕"},
                )
                self.assertEqual(rr["diff_reason_ba"], exp_r)
                self.assertFalse(rr["official_recommendation"])

            # 2. Web 2s (forward + swap cache + reverse cold-start) & Web 5s Gemini + OpenAI-compat (both orders)
            for fwd_dr, exp_f, rev_dr, exp_r in cases:
                with self.subTest(web2s=fwd_dr), tempfile.TemporaryDirectory() as htd1, tempfile.TemporaryDirectory() as htd2:
                    h1 = _LocalRoomHarness(pathlib.Path(htd1))
                    h2 = _LocalRoomHarness(pathlib.Path(htd2))
                    try:
                        _, sa = h1.post("/personal/pk/stage", steady_a_2s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        _, sb = h1.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        c1 = [0]

                        def _s1(*a, _fd=fwd_dr, **kw):
                            c1[0] += 1
                            if c1[0] == 1:
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                    "p_first_better": 0.35, "diff_reason": _fd,
                                    "first_card": {"seen_0_2s": "普通", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                                    "second_card": {"seen_0_2s": "近景", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                }, ensure_ascii=False)}]}}]}
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.65, "diff_reason": "主体清晰",
                                "first_card": {"seen_0_2s": "近景", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                "second_card": {"seen_0_2s": "普通", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                            }, ensure_ascii=False)}]}}]}

                        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                             mock.patch.object(mm_engine, "_http_post_json", side_effect=_s1):
                            _, pv1 = h1.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r1 = h1.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                            self.assertEqual(r1["diff_reason_ab"], exp_f)
                            self.assertFalse(r1["official_recommendation"])
                            _, pv2 = h1.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r2 = h1.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                            self.assertTrue(r2["reused"])
                            self.assertFalse(r2["official_recommendation"])

                        # Reverse cold-start
                        _, sb_c = h2.post("/personal/pk/stage", self.clip_cut_1600.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        _, sa_c = h2.post("/personal/pk/stage", steady_a_2s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        c2 = [0]

                        def _s2(*a, _rd=rev_dr, **kw):
                            c2[0] += 1
                            if c2[0] == 1:
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                    "p_first_better": 0.65, "diff_reason": "主体清晰",
                                    "first_card": {"seen_0_2s": "近景", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                                    "second_card": {"seen_0_2s": "普通", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                                }, ensure_ascii=False)}]}}]}
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.35, "diff_reason": _rd,
                                "first_card": {"seen_0_2s": "普通", "heard_0_2s": "", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                                "second_card": {"seen_0_2s": "近景", "heard_0_2s": "", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "放大字幕"},
                            }, ensure_ascii=False)}]}}]}

                        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                             mock.patch.object(mm_engine, "_http_post_json", side_effect=_s2):
                            _, pvc = h2.post("/personal/pk/compare", {"stage_a": sb_c["stage_id"], "stage_b": sa_c["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, rc = h2.post("/personal/pk/compare", {"stage_a": sb_c["stage_id"], "stage_b": sa_c["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pvc["preview_token"]})
                            self.assertEqual(rc["diff_reason_ba"], exp_r)
                            self.assertFalse(rc["official_recommendation"])
                    finally:
                        h1.close()
                        h2.close()

            for prov, env_k in (("gemini", "GEMINI_API_KEY"), ("openai_compat", "ARK_API_KEY")):
                with tempfile.TemporaryDirectory() as h5d:
                    h5 = _LocalRoomHarness(pathlib.Path(h5d))
                    try:
                        _, sa5 = h5.post("/personal/pk/stage", steady_a_5s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                        _, sb5 = h5.post("/personal/pk/stage", cut_b_5s.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                        for fwd_dr, exp_f, rev_dr, exp_r in cases:
                            for s1, s2, p1, d1, p2, d2, ef, et in (
                                (sa5["stage_id"], sb5["stage_id"], 0.35, fwd_dr, 0.65, "主体清晰", "diff_reason_ab", exp_f),
                                (sb5["stage_id"], sa5["stage_id"], 0.65, "主体清晰", 0.35, rev_dr, "diff_reason_ba", exp_r),
                            ):
                                c5 = [0]

                                def _s5(*a, _p1=p1, _d1=d1, _p2=p2, _d2=d2, _prov=prov, **kw):
                                    c5[0] += 1
                                    pd = (
                                        {"p_first_better": _p1, "diff_reason": _d1, "first_summary": "普通", "second_summary": "近景", "first_ad_alarm": 2, "second_ad_alarm": 1, "first_payoff_2_5s": 6, "second_payoff_2_5s": 7, "first_edit_tip": "提亮", "second_edit_tip": "放大字幕"}
                                        if c5[0] == 1
                                        else {"p_first_better": _p2, "diff_reason": _d2, "first_summary": "近景", "second_summary": "普通", "first_ad_alarm": 1, "second_ad_alarm": 2, "first_payoff_2_5s": 7, "second_payoff_2_5s": 6, "first_edit_tip": "放大字幕", "second_edit_tip": "提亮"}
                                    )
                                    js_s = json.dumps(pd, ensure_ascii=False)
                                    return {"candidates": [{"content": {"parts": [{"text": js_s}]}}]} if _prov == "gemini" else {"choices": [{"message": {"content": js_s}}]}

                                with mock.patch.dict(os.environ, {env_k: "offline"}, clear=False), \
                                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_s5):
                                    _, pv5 = h5.post("/personal/pk/compare-5s", {"dry_run": True, "stage_a": s1, "stage_b": s2, "provider": prov, "account_scope": "default", "track": "talk"})
                                    st5, r5 = h5.post("/personal/pk/compare-5s", {"dry_run": False, "stage_a": s1, "stage_b": s2, "provider": prov, "account_scope": "default", "track": "talk", "consent": "pk-5s-once", "preview_token": pv5["preview_token"]})
                                    self.assertEqual(st5, 200, (prov, r5))
                                    self.assertEqual(r5[ef], et, (prov, d1, d2, r5))
                                    self.assertFalse(r5["official_recommendation"], (prov, d1, d2, r5["fact_verification"]))
                    finally:
                        h5.close()

    def test_rc11_p1_02_exact_fraction_av_offset_12_24_samples_web_5s_and_2s(self):
        """P1-RC10-02: Zero-deadband exact integer-sample AV offset alignment in extract_native_audio_probe_wav aligns 12-sample (0.25ms) & 24-sample (0.50ms) audio start_pts on Web 5s & Web 2s (both orders); 96011+12=96023 control refutes."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import math as _m
        import os
        import struct
        import wave

        def _make_offset_mp4(tdp: pathlib.Path, name: str, raw_onset: int, offset_samples: int, dur_s: float, col: str) -> pathlib.Path:
            n_tot = int(round(dur_s * 48000))
            sig = [0] * raw_onset + [24000] * (n_tot - raw_onset)
            wp = tdp / f"{name}.wav"
            with wave.open(str(wp), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(48000)
                wf.writeframes(struct.pack("<" + "h" * len(sig), *sig))
            mp = tdp / f"{name}.mp4"
            cmd = [
                "ffmpeg", "-nostdin", "-y", "-v", "error",
                "-f", "lavfi", "-i", f"color=c={col}:s=64x64:r=15:d={dur_s:.3f}",
            ]
            if offset_samples != 0:
                cmd += ["-itsoffset", f"{offset_samples / 48000.0:.9f}"]
            cmd += [
                "-i", str(wp),
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-shortest",
                # FFmpeg 6.x MP4 mux defaults movie_timescale to 1000, which rounds
                # 12-sample (0.25 ms) and 24-sample (0.50 ms) audio offsets to 0.
                "-movie_timescale", "48000",
                str(mp),
            ]
            subprocess.run(cmd, check=True)
            return mp

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            # 1. Web 5s: timeline onset = 96024 (2.0005s) across start_pts=0/12/24 -> ALL verified / True; control 96011+12=96023 -> refuted / False
            mp_a5 = _make_offset_mp4(tdp, "a5_off", 0, 0, 5.0, "0x606060")
            cases_5s = (
                (0, 96024, "verified", True),
                (12, 96012, "verified", True),
                (24, 96000, "verified", True),
                (12, 96011, "refuted", False),
            )
            with tempfile.TemporaryDirectory() as h5d:
                h5 = _LocalRoomHarness(pathlib.Path(h5d))
                try:
                    _, sa5 = h5.post("/personal/pk/stage", mp_a5.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                    for idx, (off_s, raw_on, exp_tech, exp_off) in enumerate(cases_5s):
                        mp_b5 = _make_offset_mp4(tdp, f"b5_off_{off_s}_{raw_on}", raw_on, off_s, 5.0, f"0x{0x80 + idx * 12:02x}90a0")
                        _, sb5 = h5.post("/personal/pk/stage", mp_b5.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                        for order_tag, s1, s2, p1, d1, p2, d2, t_side in (
                            ("fwd", sa5["stage_id"], sb5["stage_id"], 0.35, "B前2.0005秒完全无声", 0.65, "主体更稳", "B"),
                            ("rev", sb5["stage_id"], sa5["stage_id"], 0.65, "主体更稳", 0.35, "A前2.0005秒完全无声", "A"),
                        ):
                            c5 = [0]

                            def _stub_o5(*a, _p1=p1, _d1=d1, _p2=p2, _d2=d2, **kw):
                                c5[0] += 1
                                pd = (
                                    {"p_first_better": _p1, "diff_reason": _d1, "first_summary": "普通", "second_summary": "近景", "first_ad_alarm": 2, "second_ad_alarm": 1, "first_payoff_2_5s": 6, "second_payoff_2_5s": 7, "first_edit_tip": "提亮", "second_edit_tip": "保持"}
                                    if c5[0] == 1
                                    else {"p_first_better": _p2, "diff_reason": _d2, "first_summary": "近景", "second_summary": "普通", "first_ad_alarm": 1, "second_ad_alarm": 2, "first_payoff_2_5s": 7, "second_payoff_2_5s": 6, "first_edit_tip": "保持", "second_edit_tip": "提亮"}
                                )
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps(pd, ensure_ascii=False)}]}}]}

                            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                                 mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_o5):
                                _, pv5 = h5.post("/personal/pk/compare-5s", {"dry_run": True, "stage_a": s1, "stage_b": s2, "provider": "gemini", "account_scope": "default", "track": "talk"})
                                st5, r5 = h5.post("/personal/pk/compare-5s", {"dry_run": False, "stage_a": s1, "stage_b": s2, "provider": "gemini", "account_scope": "default", "track": "talk", "consent": "pk-5s-once", "preview_token": pv5["preview_token"]})
                                self.assertEqual(st5, 200, (off_s, raw_on, order_tag, r5))
                                self.assertEqual(r5["official_recommendation"], exp_off, (off_s, raw_on, order_tag, r5["fact_verification"]))
                                al = [x for x in r5["fact_verification"]["side_summary"][t_side]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
                                self.assertEqual(al[0]["tech_status"], exp_tech, (off_s, raw_on, order_tag, al))
                finally:
                    h5.close()

            # 2. Web 2s: timeline onset = 48024 (1.0005s) for start_pts=0 (raw 48024) & start_pts=24 (raw 48000) -> BOTH verified / True (fwd + swap cache)
            mp_a2 = _make_offset_mp4(tdp, "a2_off", 0, 0, 2.0, "0x555555")
            for idx, (off_s, raw_on) in enumerate(((0, 48024), (24, 48000))):
                mp_b2 = _make_offset_mp4(tdp, f"b2_off_{off_s}_{raw_on}", raw_on, off_s, 2.0, f"0x{0x70 + idx * 20:02x}8090")
                with self.subTest(web2s_off=off_s), tempfile.TemporaryDirectory() as h2d:
                    h2 = _LocalRoomHarness(pathlib.Path(h2d))
                    try:
                        _, sa2 = h2.post("/personal/pk/stage", mp_a2.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        _, sb2 = h2.post("/personal/pk/stage", mp_b2.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
                        c2 = [0]

                        def _stub_o2(*a, **kw):
                            c2[0] += 1
                            if c2[0] == 1:
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                    "p_first_better": 0.35, "diff_reason": "B前1.0005秒完全无声",
                                    "first_card": {"seen_0_2s": "普通", "heard_0_2s": "有声", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                                    "second_card": {"seen_0_2s": "近景", "heard_0_2s": "前1.0005秒完全无声", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "保持"},
                                }, ensure_ascii=False)}]}}]}
                            return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                                "p_first_better": 0.65, "diff_reason": "主体更稳",
                                "first_card": {"seen_0_2s": "近景", "heard_0_2s": "有声", "felt_first_reaction": "自然", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "保持"},
                                "second_card": {"seen_0_2s": "普通", "heard_0_2s": "有声", "felt_first_reaction": "一般", "behavior_who_stays": "路人", "behavior_who_leaves": "路人", "one_line_edit_tip": "提亮"},
                            }, ensure_ascii=False)}]}}]}

                        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                             mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_o2):
                            _, pv1 = h2.post("/personal/pk/compare", {"stage_a": sa2["stage_id"], "stage_b": sb2["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r1 = h2.post("/personal/pk/compare", {"stage_a": sa2["stage_id"], "stage_b": sb2["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                            self.assertTrue(r1["official_recommendation"], (off_s, r1["fact_verification"]))
                            al2 = [x for x in r1["fact_verification"]["side_summary"]["B"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
                            self.assertEqual(al2[0]["tech_status"], "verified")

                            _, pv2 = h2.post("/personal/pk/compare", {"stage_a": sb2["stage_id"], "stage_b": sa2["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03})
                            _, r2 = h2.post("/personal/pk/compare", {"stage_a": sb2["stage_id"], "stage_b": sa2["stage_id"], "account_scope": "default", "track": "talk", "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                            self.assertTrue(r2["reused"])
                            self.assertTrue(r2["official_recommendation"])
                    finally:
                        h2.close()

    def test_rc11_p1_03_native_audio_probe_failure_sentinel_no_aac_fallback(self):
        """P1-RC10-03: Fault-injected extract_native_audio_probe_wav failure (None or OSError) on 48kHz 96024 step MP4 MUST return inconclusive (`native_audio_probe_unavailable`) and NEVER fall back to 16kHz AAC slice (no 716.6 RMS false refutation!)."""
        from tests.test_v210_rc1_plan_a import _LocalRoomHarness
        import os
        import struct
        import wave

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            total_48k = 240000
            for name, sig, col in (
                ("a_fi", [12000] * total_48k, "0x606060"),
                ("b_fi", [0] * 96024 + [24000] * (total_48k - 96024), "0x90a0b0"),
            ):
                wp = tdp / f"{name}.wav"
                with wave.open(str(wp), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(48000)
                    wf.writeframes(struct.pack("<" + "h" * len(sig), *sig))
                subprocess.run(
                    [
                        "ffmpeg", "-nostdin", "-y", "-v", "error",
                        "-f", "lavfi", "-i", f"color=c={col}:s=64x64:r=15:d=5.0",
                        "-i", str(wp),
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-shortest", str(tdp / f"{name}.mp4"),
                    ],
                    check=True,
                )
            mp_a, mp_b = tdp / "a_fi.mp4", tdp / "b_fi.mp4"

            for fault_mode, fault_kw in (("return_none", {"return_value": None}), ("raise_oserror", {"side_effect": OSError("injected disk error")})):
                with self.subTest(fault=fault_mode), tempfile.TemporaryDirectory() as h5d:
                    h5 = _LocalRoomHarness(pathlib.Path(h5d))
                    try:
                        with mock.patch.object(mm_engine, "extract_native_audio_probe_wav", **fault_kw):
                            _, sa5 = h5.post("/personal/pk/stage", mp_a.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})
                            _, sb5 = h5.post("/personal/pk/stage", mp_b.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4", "include_5s": "1"})

                        for order_tag, s1, s2, p1, d1, p2, d2, t_side in (
                            ("fwd", sa5["stage_id"], sb5["stage_id"], 0.35, "B前2.0005秒完全无声", 0.65, "主体更稳", "B"),
                            ("rev", sb5["stage_id"], sa5["stage_id"], 0.65, "主体更稳", 0.35, "A前2.0005秒完全无声", "A"),
                        ):
                            c5 = [0]

                            def _stub_fi(*a, _p1=p1, _d1=d1, _p2=p2, _d2=d2, **kw):
                                c5[0] += 1
                                pd = (
                                    {"p_first_better": _p1, "diff_reason": _d1, "first_summary": "普通", "second_summary": "近景", "first_ad_alarm": 2, "second_ad_alarm": 1, "first_payoff_2_5s": 6, "second_payoff_2_5s": 7, "first_edit_tip": "提亮", "second_edit_tip": "保持"}
                                    if c5[0] == 1
                                    else {"p_first_better": _p2, "diff_reason": _d2, "first_summary": "近景", "second_summary": "普通", "first_ad_alarm": 1, "second_ad_alarm": 2, "first_payoff_2_5s": 7, "second_payoff_2_5s": 6, "first_edit_tip": "保持", "second_edit_tip": "提亮"}
                                )
                                return {"candidates": [{"content": {"parts": [{"text": json.dumps(pd, ensure_ascii=False)}]}}]}

                            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                                 mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_fi):
                                _, pv5 = h5.post("/personal/pk/compare-5s", {"dry_run": True, "stage_a": s1, "stage_b": s2, "provider": "gemini", "account_scope": "default", "track": "talk"})
                                st5, r5 = h5.post("/personal/pk/compare-5s", {"dry_run": False, "stage_a": s1, "stage_b": s2, "provider": "gemini", "account_scope": "default", "track": "talk", "consent": "pk-5s-once", "preview_token": pv5["preview_token"]})
                                self.assertEqual(st5, 200, (fault_mode, order_tag, r5))
                                self.assertTrue(r5["official_recommendation"], (fault_mode, order_tag, r5["fact_verification"]))
                                al = [x for x in r5["fact_verification"]["side_summary"][t_side]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
                                self.assertEqual(len(al), 1)
                                self.assertEqual(al[0]["tech_status"], "inconclusive", (fault_mode, order_tag, al[0]))
                                self.assertEqual(al[0]["evidence"]["reason"], "native_audio_probe_unavailable", al[0])
                    finally:
                        h5.close()

    def test_rc11_p1_04_over_window_silence_inconclusive_even_with_active_sound_inside_window(self):
        """P1-RC10-04: Over-window silence claim ('前6秒完全静音' on window_sec=5.0) MUST return inconclusive BEFORE active-sound refutation, for BOTH 6s all-silent AND 6s clip with loud sound at 96023 (2.0s)."""
        import struct
        import wave

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            n_6s = 6 * 48000
            for label, sig in (
                ("6s_all_silent", [0] * n_6s),
                ("6s_loud_at_96023", [0] * 96023 + [24000] * (n_6s - 96023)),
            ):
                wp = tdp / f"{label}.wav"
                with wave.open(str(wp), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(48000)
                    wf.writeframes(struct.pack("<" + "h" * len(sig), *sig))
                mp = tdp / f"{label}.mp4"
                subprocess.run(
                    [
                        "ffmpeg", "-nostdin", "-y", "-v", "error",
                        "-f", "lavfi", "-i", "color=c=0x707070:s=64x64:r=15:d=6.0",
                        "-i", str(wp),
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-shortest", str(mp),
                    ],
                    check=True,
                )
                for src_p in (wp, mp):
                    pr = fv.probe_audio_onset(src_p, window_sec=5.0, claim_kind="silence_vs_sound", claim_text="前6秒完全静音")
                    self.assertEqual(pr["status"], "inconclusive", (label, src_p.suffix, pr))
                    self.assertIn("claimed_span_exceeds_window", pr["reason"], (label, src_p.suffix, pr))

    # ------------------------------------------------------------------
    # RC12 Final Closure Regression Test (P1-RC11-01)
    # ------------------------------------------------------------------

    def test_rc12_p1_01_agent_formal_slice_to_combine_native_audio_probe_matrix(self):
        """P1-RC11-01: Formal Agent pipeline (raw 48kHz PCM MP4 -> slice_video_for_agent -> manifest.json -> combine_agent_pk_5s) separates native WAV audio probing from 16kHz AAC clip_5s.mp4 across 96023/96024/96025/96120 + start_pts=12 + extraction-fail/deleted/stripped controls (forward & swap, 0 REST calls)."""
        import hashlib
        import math as _m
        import struct
        import wave

        def _make_48k_5s_mp4(tdp: pathlib.Path, name: str, raw_onset: int, kind: str, col: str, offset_samples: int = 0) -> pathlib.Path:
            total = 240000  # 5.0s @ 48kHz
            if kind == "step":
                sig = [0] * raw_onset + [24000] * (total - raw_onset)
            else:
                sig = [0] * raw_onset + [int(round(24000 * _m.cos(2.0 * _m.pi * 1000.0 * k / 48000.0))) for k in range(total - raw_onset)]
            wp = tdp / f"{name}.wav"
            with wave.open(str(wp), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(48000)
                wf.writeframes(struct.pack("<" + "h" * len(sig), *sig))
            mp = tdp / f"{name}.mp4"
            cmd = [
                "ffmpeg", "-nostdin", "-y", "-v", "error",
                "-f", "lavfi", "-i", f"color=c={col}:s=64x64:r=15:d=5.0",
            ]
            if offset_samples != 0:
                cmd += ["-itsoffset", f"{offset_samples / 48000.0:.9f}"]
            cmd += [
                "-i", str(wp),
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-shortest",
                # FFmpeg 6.x MP4 mux defaults movie_timescale to 1000, which rounds
                # 12-sample (0.25 ms) and 24-sample (0.50 ms) audio offsets to 0.
                "-movie_timescale", "48000",
                str(mp),
            ]
            subprocess.run(cmd, check=True)
            return mp

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            src_a = _make_48k_5s_mp4(tdp, "ag_src_a", 0, "cos", "0x555555")
            dir_a = tdp / "slice_a"
            agent_bridge.slice_video_for_agent(src_a, dir_a)
            man_a = json.loads((dir_a / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(man_a["audio_probe_5s_status"], "ok")
            self.assertTrue(pathlib.Path(man_a["audio_probe_5s_path"]).is_file())
            self.assertEqual(man_a["prompt_2s"], agent_bridge.build_agent_prompt_2s(True))
            self.assertEqual(man_a["prompt_5s"], agent_bridge.build_agent_prompt_5s(True))

            # Verify clip_5s.mp4 produced by slice_video_for_agent is byte-identical to mm_engine.slice_strict_5s_mp4
            ref_5s = tdp / "ref_a_5s.mp4"
            ref_meta = mm_engine.slice_strict_5s_mp4(src_a, ref_5s)
            self.assertEqual(
                hashlib.sha256(pathlib.Path(man_a["clip_5s_path"]).read_bytes()).hexdigest(),
                ref_meta["sha256"],
            )

            # 1. Formal slice -> manifest.json -> combine_agent_pk_5s matrix (forward + swapped)
            matrix = (
                ("step_96023", 96023, "step", 0, "refuted", False),
                ("cos_96023", 96023, "cos", 0, "refuted", False),
                ("step_96024", 96024, "step", 0, "verified", True),
                ("cos_96024", 96024, "cos", 0, "verified", True),
                ("step_96025", 96025, "step", 0, "verified", True),
                ("step_96120", 96120, "step", 0, "verified", True),
                ("pts12_96012", 96012, "step", 12, "verified", True),
            )
            saved_96024_src = None
            saved_96024_dir = None
            for idx, (tag, raw_on, kind, off_s, exp_tech, exp_off) in enumerate(matrix):
                with self.subTest(case=tag):
                    src_b = _make_48k_5s_mp4(tdp, f"ag_src_{tag}", raw_on, kind, f"0x{0x80 + idx * 10:02x}90a0", offset_samples=off_s)
                    dir_b = tdp / f"slice_{tag}"
                    agent_bridge.slice_video_for_agent(src_b, dir_b)
                    man_b = json.loads((dir_b / "manifest.json").read_text(encoding="utf-8"))
                    self.assertEqual(man_b["audio_probe_5s_status"], "ok")
                    self.assertTrue(pathlib.Path(man_b["audio_probe_5s_path"]).is_file())
                    if tag == "step_96024":
                        saved_96024_src = src_b
                        saved_96024_dir = dir_b
                        # Confirm direct probe on native WAV sees exact 0.0 RMS on [0, 2.0005s)
                        pr_nat = fv.probe_audio_onset(man_b["audio_probe_5s_path"], window_sec=5.0, claim_kind="silence_vs_sound", claim_text="B前2.0005秒完全无声")
                        self.assertEqual(pr_nat["status"], "verified")
                        self.assertIn("max_rms=0.0", pr_nat["reason"])

                    # Forward (A, B)
                    res_f = agent_bridge.combine_agent_pk_5s(
                        a_id="A", b_id="B", a_manifest=man_a, b_manifest=man_b,
                        fwd_eval={"p_first_better": 0.35, "diff_reason": "B前2.0005秒完全无声", "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "保持"},
                        rev_eval={"p_first_better": 0.65, "diff_reason": "主体更稳", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "保持", "second_edit_tip": "提亮"},
                    )
                    self.assertEqual(res_f["outbound_rest_api_calls"], 0)
                    self.assertEqual(res_f["official_recommendation"], exp_off, (tag, "fwd", res_f["fact_verification"]))
                    al_f = [x for x in res_f["fact_verification"]["side_summary"]["B"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
                    self.assertEqual(len(al_f), 1)
                    self.assertEqual(al_f[0]["tech_status"], exp_tech, (tag, "fwd", al_f[0]))

                    # Swapped (B, A)
                    res_r = agent_bridge.combine_agent_pk_5s(
                        a_id="A", b_id="B", a_manifest=man_b, b_manifest=man_a,
                        fwd_eval={"p_first_better": 0.65, "diff_reason": "主体更稳", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "保持", "second_edit_tip": "提亮"},
                        rev_eval={"p_first_better": 0.35, "diff_reason": "A前2.0005秒完全无声", "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "保持"},
                    )
                    self.assertEqual(res_r["outbound_rest_api_calls"], 0)
                    self.assertEqual(res_r["official_recommendation"], exp_off, (tag, "rev", res_r["fact_verification"]))
                    al_r = [x for x in res_r["fact_verification"]["side_summary"]["A"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
                    self.assertEqual(len(al_r), 1)
                    self.assertEqual(al_r[0]["tech_status"], exp_tech, (tag, "rev", al_r[0]))

            # 2. Failure & missing-probe degradation controls on 96024 step MP4 (MUST return inconclusive, NEVER AAC 716.6 refuted!)
            self.assertIsNotNone(saved_96024_src)
            self.assertIsNotNone(saved_96024_dir)
            degraded_manifests: list[tuple[str, dict]] = []
            for f_name, f_kw in (("extract_none", {"return_value": None}), ("extract_oserror", {"side_effect": OSError("disk full")})):
                d_fail = tdp / f"slice_{f_name}"
                with mock.patch.object(mm_engine, "extract_native_audio_probe_wav", **f_kw):
                    agent_bridge.slice_video_for_agent(saved_96024_src, d_fail)
                m_fail = json.loads((d_fail / "manifest.json").read_text(encoding="utf-8"))
                self.assertEqual(m_fail["audio_probe_5s_status"], "unavailable")
                self.assertEqual(m_fail["audio_probe_5s_path"], "")
                degraded_manifests.append((f_name, m_fail))

            # Deleted probe WAV on disk
            man_del = json.loads((saved_96024_dir / "manifest.json").read_text(encoding="utf-8"))
            pathlib.Path(man_del["audio_probe_5s_path"]).unlink()
            degraded_manifests.append(("deleted_wav", man_del))

            # Stripped audio_probe_5s_* fields on sliced AAC manifest (with AND without schema)
            man_strip_schema = {k: v for k, v in man_del.items() if not k.startswith("audio_probe_")}
            degraded_manifests.append(("stripped_with_schema", man_strip_schema))
            man_strip_bare = {k: v for k, v in man_strip_schema.items() if k != "schema"}
            degraded_manifests.append(("stripped_bare_aac", man_strip_bare))

            for d_tag, d_man in degraded_manifests:
                with self.subTest(degraded=d_tag):
                    rf = agent_bridge.combine_agent_pk_5s(
                        a_id="A", b_id="B", a_manifest=man_a, b_manifest=d_man,
                        fwd_eval={"p_first_better": 0.35, "diff_reason": "B前2.0005秒完全无声", "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "保持"},
                        rev_eval={"p_first_better": 0.65, "diff_reason": "主体更稳", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "保持", "second_edit_tip": "提亮"},
                    )
                    self.assertTrue(rf["official_recommendation"], (d_tag, "fwd", rf["fact_verification"]))
                    alf = [x for x in rf["fact_verification"]["side_summary"]["B"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
                    self.assertEqual(alf[0]["tech_status"], "inconclusive", (d_tag, "fwd", alf[0]))
                    self.assertEqual(alf[0]["evidence"]["reason"], "native_audio_probe_unavailable", (d_tag, "fwd", alf[0]))

                    rr = agent_bridge.combine_agent_pk_5s(
                        a_id="A", b_id="B", a_manifest=d_man, b_manifest=man_a,
                        fwd_eval={"p_first_better": 0.65, "diff_reason": "主体更稳", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "保持", "second_edit_tip": "提亮"},
                        rev_eval={"p_first_better": 0.35, "diff_reason": "A前2.0005秒完全无声", "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "保持"},
                    )
                    self.assertTrue(rr["official_recommendation"], (d_tag, "rev", rr["fact_verification"]))
                    alr = [x for x in rr["fact_verification"]["side_summary"]["A"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
                    self.assertEqual(alr[0]["tech_status"], "inconclusive", (d_tag, "rev", alr[0]))
                    self.assertEqual(alr[0]["evidence"]["reason"], "native_audio_probe_unavailable", (d_tag, "rev", alr[0]))

            # 3. Silent source manifest marks audio_probe_*_status == "no_audio"
            sil_5s = _encode_gray_video(tdp / "ag_sil_5s.mp4", [bytes([160] * 4096) for _ in range(75)], w=64, h=64, fps=15)
            d_sil = tdp / "slice_sil"
            agent_bridge.slice_video_for_agent(sil_5s, d_sil)
            man_sil = json.loads((d_sil / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(man_sil["audio_probe_2s_status"], "no_audio")
            self.assertEqual(man_sil["audio_probe_5s_status"], "no_audio")
            self.assertEqual(man_sil["audio_probe_5s_path"], "")

    def test_rc13_p1_01_legacy_manifest_codec_probe_failures_fail_closed(self):
        """P1-RC12-01: Legacy bare manifest (no schema, no audio_probe_*) MUST fail closed to
        inconclusive (native_audio_probe_unavailable) on ALL 4 codec-probe faults (TimeoutExpired,
        OSError, non-zero exit, empty stdout) instead of falling back to 16kHz AAC clip_5s.mp4,
        while preserving direct raw PCM compatibility and formal RC12 native WAV parity."""
        import struct
        import subprocess as _sp
        import wave

        def _make_48k_5s(tdp: pathlib.Path, name: str, onset: int, col: str) -> pathlib.Path:
            total = 240000
            sig = [0] * onset + [24000] * (total - onset)
            wp = tdp / f"{name}.wav"
            with wave.open(str(wp), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(48000)
                wf.writeframes(struct.pack("<" + "h" * len(sig), *sig))
            mp = tdp / f"{name}.mp4"
            _sp.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-v", "error",
                    "-f", "lavfi", "-i", f"color=c={col}:s=64x64:r=15:d=5.0",
                    "-i", str(wp),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-shortest", str(mp),
                ],
                check=True,
            )
            return mp

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            src_a = _make_48k_5s(tdp, "rc13_src_a", 0, "0x555555")
            src_b = _make_48k_5s(tdp, "rc13_src_b", 96024, "0x999999")

            dir_a = tdp / "slice_a"
            dir_b = tdp / "slice_b"
            agent_bridge.slice_video_for_agent(src_a, dir_a)
            agent_bridge.slice_video_for_agent(src_b, dir_b)
            man_a = json.loads((dir_a / "manifest.json").read_text(encoding="utf-8"))
            man_b_full = json.loads((dir_b / "manifest.json").read_text(encoding="utf-8"))
            man_b_bare = {
                k: v for k, v in man_b_full.items()
                if (not k.startswith("audio_probe_")) and k != "schema"
            }

            real_subproc_run = _sp.run

            def _make_fault_run(mode: str):
                def _wrapped(cmd, *args, **kwargs):
                    is_codec_query = (
                        isinstance(cmd, (list, tuple))
                        and any("stream=codec_name" in str(x) for x in cmd)
                    )
                    if is_codec_query:
                        if mode == "timeout":
                            raise _sp.TimeoutExpired(cmd=cmd, timeout=15)
                        if mode == "oserror":
                            raise OSError("ffprobe spawn failed")
                        if mode == "nonzero":
                            return _sp.CompletedProcess(cmd, returncode=1, stdout="", stderr="err")
                        if mode == "empty":
                            return _sp.CompletedProcess(cmd, returncode=0, stdout="", stderr="")
                    return real_subproc_run(cmd, *args, **kwargs)
                return _wrapped

            for mode in ("timeout", "oserror", "nonzero", "empty"):
                with self.subTest(codec_fault=mode):
                    with mock.patch.object(agent_bridge.subprocess, "run", side_effect=_make_fault_run(mode)):
                        rf = agent_bridge.combine_agent_pk_5s(
                            a_id="A", b_id="B", a_manifest=man_a, b_manifest=man_b_bare,
                            fwd_eval={"p_first_better": 0.35, "diff_reason": "B前2.0005秒完全无声", "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "保持"},
                            rev_eval={"p_first_better": 0.65, "diff_reason": "主体更稳", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "保持", "second_edit_tip": "提亮"},
                        )
                        self.assertEqual(rf["outbound_rest_api_calls"], 0)
                        self.assertTrue(rf["official_recommendation"], (mode, "fwd", rf["fact_verification"]))
                        alf = [x for x in rf["fact_verification"]["side_summary"]["B"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
                        self.assertEqual(len(alf), 1)
                        self.assertEqual(alf[0]["tech_status"], "inconclusive", (mode, "fwd", alf[0]))
                        self.assertEqual(alf[0]["evidence"]["reason"], "native_audio_probe_unavailable", (mode, "fwd", alf[0]))

                        rr = agent_bridge.combine_agent_pk_5s(
                            a_id="A", b_id="B", a_manifest=man_b_bare, b_manifest=man_a,
                            fwd_eval={"p_first_better": 0.65, "diff_reason": "主体更稳", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "保持", "second_edit_tip": "提亮"},
                            rev_eval={"p_first_better": 0.35, "diff_reason": "A前2.0005秒完全无声", "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "保持"},
                        )
                        self.assertEqual(rr["outbound_rest_api_calls"], 0)
                        self.assertTrue(rr["official_recommendation"], (mode, "rev", rr["fact_verification"]))
                        alr = [x for x in rr["fact_verification"]["side_summary"]["A"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
                        self.assertEqual(len(alr), 1)
                        self.assertEqual(alr[0]["tech_status"], "inconclusive", (mode, "rev", alr[0]))
                        self.assertEqual(alr[0]["evidence"]["reason"], "native_audio_probe_unavailable", (mode, "rev", alr[0]))

            # Positive control 1: Legacy bare manifest pointing directly to raw lossless PCM MP4 stays verified!
            man_b_raw_pcm = dict(man_b_bare)
            man_b_raw_pcm["clip_5s_path"] = str(src_b)
            rpcm = agent_bridge.combine_agent_pk_5s(
                a_id="A", b_id="B", a_manifest=man_a, b_manifest=man_b_raw_pcm,
                fwd_eval={"p_first_better": 0.35, "diff_reason": "B前2.0005秒完全无声", "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "保持"},
                rev_eval={"p_first_better": 0.65, "diff_reason": "主体更稳", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "保持", "second_edit_tip": "提亮"},
            )
            self.assertTrue(rpcm["official_recommendation"])
            al_pcm = [x for x in rpcm["fact_verification"]["side_summary"]["B"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
            self.assertEqual(al_pcm[0]["tech_status"], "verified")

            # Positive control 2: Formal RC12 manifest with native WAV stays verified!
            rform = agent_bridge.combine_agent_pk_5s(
                a_id="A", b_id="B", a_manifest=man_a, b_manifest=man_b_full,
                fwd_eval={"p_first_better": 0.35, "diff_reason": "B前2.0005秒完全无声", "first_summary": "普通", "second_summary": "近景", "first_edit_tip": "提亮", "second_edit_tip": "保持"},
                rev_eval={"p_first_better": 0.65, "diff_reason": "主体更稳", "first_summary": "近景", "second_summary": "普通", "first_edit_tip": "保持", "second_edit_tip": "提亮"},
            )
            self.assertTrue(rform["official_recommendation"])
            al_form = [x for x in rform["fact_verification"]["side_summary"]["B"]["unilateral_alerts"] if x["claim_type"] == "audio_silence"]
            self.assertEqual(al_form[0]["tech_status"], "verified")


if __name__ == "__main__":
    unittest.main()
