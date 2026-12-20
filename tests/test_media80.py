"""Synthetic local fixtures for first-frame statistics and optional Speech scores."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from personal import media49 as m


class FirstFrame(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_first_frame_only_without_numpy_or_new_files(self):
        # Within each cell only red varies vertically and only green varies horizontally.
        frame = bytes(c for y in range(64) for x in range(64)
                      for c in (x // 8 + 2 * (y % 8), y // 8 + 3 * (x % 8), 100))
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / "grid.mkv"
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "64x64",
                "-r", "25", "-i", "pipe:0", "-c:v", "ffv1", "-pix_fmt", "bgr0", str(video),
            ], input=frame + bytes(len(frame) * 54), check=True, timeout=30)
            with patch.dict(sys.modules, {"numpy": None}):
                loc = m.extract_local_2s(video, Path(folder) / "out")
            self.assertEqual(loc["mem"], [[[x + 7.0, y + 10.5, 100.0, 0.598, 1.761]
                                           for x in range(8)] for y in range(8)])
            self.assertEqual(list(Path(folder).iterdir()), [video])
            self.assertEqual(loc["frames"], [])
            self.assertIsNone(loc["clip_path"])
            self.assertEqual(loc["audio_status"], "no_track")

    def test_cell_boundary_and_rounding(self):
        raw = bytes([1, 0, 0]) + bytes(64 * 64 * 3 - 3)
        with patch.object(m, "run_bin", return_value=raw):
            grid = m._first_frame_grid(Path("grid.mp4"), 0, ())
        self.assertEqual(grid[0][0], [0.015625, 0.0, 0.0, 0.005339, 0.005339])
        self.assertEqual(grid[0][1], [0.0] * 5)
        with patch.object(m, "run_bin", return_value=raw[:-1]), self.assertRaises(ValueError):
            m._first_frame_grid(Path("grid.mp4"), 0, ())


@unittest.skipUnless(importlib.util.find_spec("numpy"), "requires NumPy")
class Speech(unittest.TestCase):
    def test_scores_share_inference_and_leave_embedding_unchanged(self):
        import numpy as np

        ort = Mock()
        session = ort.InferenceSession.return_value
        session.get_inputs.return_value = [Mock()]
        session.get_inputs.return_value[0].name = "wave"
        a, b = np.eye(2, 1024, dtype=np.float32)
        scores = np.array([[0.125, 1.0], [0.375, 0.0]], dtype=np.float32)
        outputs = [(scores, a[None], None), (1 - scores, b[None], None)]
        args = (bytes(32000), b"\x00\x10" * 16000, False, Path("unused.onnx"))
        speech = []
        with patch.dict(sys.modules, {"onnxruntime": ort}):
            session.run.side_effect = outputs * 2
            old = m.yamnet_embed_2w(*args)
            session.run.reset_mock()
            new = m.yamnet_embed_2w(*args, speech_out=speech)
            self.assertEqual(session.run.call_count, 2)
            self.assertEqual(speech, [0.25, 0.75])
            self.assertTrue(all(type(p) is float for p in speech))
            self.assertEqual(new.shape, (1024,))
            np.testing.assert_array_equal(new, old)

            for pair in ([(None, a[None], None), (None, b[None], None)],
                         [outputs[0], (None, b[None], None)]):
                session.run.side_effect = pair
                absent = []
                legacy = m.yamnet_embed_2w(*args, speech_out=absent)
                self.assertEqual(absent, [])
                np.testing.assert_array_equal(legacy, old)

            session.run.side_effect = [outputs[0], (scores * np.nan, b[None], None)]
            failed = []
            with self.assertRaises(ValueError):
                m.yamnet_embed_2w(*args, speech_out=failed)
            self.assertEqual(failed, [])
