"""
Continuous frame-by-frame ball analysis: every frame of the video reaches the ball detector at any
frame rate, and only the end of the video stops the detection loop.

Every scenario runs the real v5.process_video / v5_adapter.run_v5_pipeline path on a synthetic video
with known geometry. Only the two models are replaced: the stump detector returns the true wicket
boxes and the ball detector returns scripted detections. Each video frame carries its own number in
its pixels, so the tests see which frames really reached the ball detector.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import v5  # noqa: E402
import v5_adapter  # noqa: E402
from cricket_ball_speed.output.final_video import FinalVideoRenderer  # noqa: E402

WIDTH, HEIGHT, FPS = 1080, 1920, 60.0
CAMERA = v5.synthetic_camera(WIDTH, HEIGHT)
_BITS, _BLOCK = 10, 32


def _stamp(frame: np.ndarray, index: int) -> None:
    for bit in range(_BITS):
        value = 255 if index >> bit & 1 else 0
        frame[0:_BLOCK, bit * _BLOCK:(bit + 1) * _BLOCK] = value


def _frame_number(frame: np.ndarray) -> int:
    return sum(1 << bit for bit in range(_BITS)
               if frame[8:24, bit * _BLOCK + 8:(bit + 1) * _BLOCK - 8].mean() > 127)


class _Stumps:
    """True wicket boxes from video frame `visible_from` onwards."""
    names = {0: "stump"}

    def __init__(self, visible_from: int = 0):
        boxes = [v5.synthetic_wicket_box(CAMERA, 0.0), v5.synthetic_wicket_box(CAMERA, v5.PITCH_LENGTH_M)]
        self.visible_from = visible_from
        self.shown, self.hidden = v5.StaticModel(boxes), v5.StaticModel([])

    def predict(self, frame, **kwargs):
        model = self.shown if _frame_number(frame) >= self.visible_from else self.hidden
        return model.predict()


def _delivery(start: int, conf: float = 0.8, fps: float = FPS):
    """A bouncing delivery first visible in video frame `start`."""
    _, positions, _ = v5.synthetic_delivery(fps)
    return v5.synthetic_candidates(CAMERA, positions, start, center_sigma=0.8, diam_sigma=0.25,
                                   conf=conf, seed=4)


class FrameByFrameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="frames_test_")
        cls.background = v5.render_synthetic_pitch(CAMERA, WIDTH, HEIGHT)
        cls.intrinsics = os.path.join(cls.tmp, "intrinsics.json")
        with open(cls.intrinsics, "w", encoding="utf-8") as fh:
            json.dump(dict(camera_matrix=CAMERA.K.tolist(), dist_coeffs=[0] * 5,
                           image_size=[WIDTH, HEIGHT]), fh)
        cls._videos = {}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _video(self, n_frames: int, fps: float = FPS) -> str:
        if (n_frames, fps) not in self._videos:
            path = os.path.join(self.tmp, f"delivery_{n_frames}_{fps:.0f}.mp4")
            writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), fps, (WIDTH, HEIGHT))
            frame = self.background.copy()
            for i in range(n_frames):
                _stamp(frame, i)
                writer.write(frame)
            writer.release()
            self._videos[(n_frames, fps)] = path
        return self._videos[(n_frames, fps)]

    def _detector(self, script):
        """Replacement for v5.detect_ball_candidates; `self.searched` collects the frames it saw."""
        self.searched = []

        def detect(frame, model, roi_px, *args, **kwargs):
            number = _frame_number(frame)
            self.searched.append(number)
            return list(script.get(number, []))
        return patch.object(v5, "detect_ball_candidates", side_effect=detect)

    def _run(self, script, n_frames: int = 170, stumps=None, fps: float = FPS):
        out = tempfile.mkdtemp(dir=self.tmp)
        with self._detector(script):
            return v5.to_jsonable(v5.process_video(
                self._video(n_frames, fps), object(), None, stumps or _Stumps(), None, out, self.intrinsics))

    def _pipeline(self, script, stumps, n_frames: int = 170):
        out = tempfile.mkdtemp(dir=self.tmp)
        models = {"ball": object(), "bowler": None, "stumps": stumps, "pitch": None}
        texts = []
        original = FinalVideoRenderer.render_badge

        def badge(renderer, frame, speed_text, *args, **kwargs):
            texts.append(speed_text)
            return original(renderer, frame, speed_text, *args, **kwargs)
        with self._detector(script), \
                patch.object(v5_adapter, "load_v5_models", return_value=models), \
                patch.object(FinalVideoRenderer, "render_badge", badge):
            res = v5_adapter.run_v5_pipeline(video_path=self._video(n_frames), output_dir=out,
                                             intrinsics_path=self.intrinsics)
        with open(res["json_report"], "r", encoding="utf-8") as fh:
            return res, json.load(fh), texts

    # every frame ---------------------------------------------------------
    def _check_fps(self, fps: float, quality: str, n_frames: int = 330):
        script = _delivery(100, fps=fps)
        report = self._run(script, n_frames=n_frames, fps=fps)
        self.assertEqual(self.searched, list(range(n_frames)))
        self.assertAlmostEqual(report["source_fps"], fps, delta=0.5)
        self.assertEqual(report["video_quality_status"], quality)
        self.assertEqual(report["fps_warning"], quality == "LOW_QUALITY")
        self.assertEqual(any("A higher frame rate is recommended" in w for w in report["warnings"]),
                         quality == "LOW_QUALITY")
        self.assertNotIn("tracking_window", json.dumps(report))
        # the track follows the ball to the end of its flight, however many frames that takes
        tracked = [r["frame"] for r in report["kalman_2d"]]
        self.assertGreaterEqual(max(tracked), max(script) - 2)
        return report, script

    def test_30_fps(self):
        self._check_fps(30.0, "LOW_QUALITY")

    def test_60_fps(self):
        report, _ = self._check_fps(60.0, "ACCEPTABLE")
        self.assertEqual(report["status"], "valid", report["rejection_reason"])
        self.assertAlmostEqual(report["speed"]["speed_kmh"], 115.0, delta=8.0)

    def test_120_fps_tracks_more_than_60_frames(self):
        report, _ = self._check_fps(120.0, "ACCEPTABLE")
        self.assertGreater(len(report["kalman_2d"]), 60)

    def test_240_fps_tracks_more_than_90_frames(self):
        report, _ = self._check_fps(240.0, "ACCEPTABLE")
        self.assertGreater(len(report["kalman_2d"]), 90)

    def test_other_frame_rates_are_processed_too(self):
        for fps in (25.0, 50.0, 90.0):
            with self.subTest(fps=fps):
                self._check_fps(fps, "LOW_QUALITY" if fps <= 32 else "ACCEPTABLE")

    def test_late_delivery_is_still_analysed(self):
        report = self._run(_delivery(300), n_frames=400)
        self.assertEqual(self.searched, list(range(400)))
        self.assertEqual(report["status"], "valid", report["rejection_reason"])
        self.assertGreaterEqual(report["speed"]["c1"]["frame"], 300)

    def test_ball_detectable_until_the_last_frame_is_searched_until_the_last_frame(self):
        script = _delivery(100)
        for f in range(max(script) + 1, 170):
            script[f] = list(script[max(script)])
        self._run(script)
        self.assertEqual(self.searched, list(range(170)))

    def test_no_window_code_remains(self):
        for name in ("TrackingWindow", "TrackBuilder", "tracking_start", "get_tracking_window",
                     "FPS_TRACKING_WINDOWS", "TRACKING_WINDOW_FRAMES"):
            self.assertFalse(hasattr(v5, name), name)

    def test_json_report_keeps_frame_rate_metadata(self):
        res, report, _ = self._pipeline(_delivery(100), _Stumps())
        for key in v5_adapter.FRAME_RATE_FIELDS:
            self.assertIn(key, report)
            self.assertEqual(report[key], res[key])
        self.assertEqual(report["source_fps"], 60.0)
        self.assertNotIn("tracking_window", report)
        self.assertNotIn("tracking_window", res)
        self.assertEqual(res["status"], "MEASURED", res["rejection_reason"])
        self.assertEqual(res["speed_method"], "main_v5")
        self.assertEqual(report["video"]["frame_count"], 170)
        self.assertGreaterEqual(report["video"]["rendered"]["frame_count"], 170)

    # no fallback ---------------------------------------------------------
    def test_insufficient_3d_data_is_not_measured_without_fallback(self):
        # confidence below MIN_DEPTH_CONF: a 2-D track, but no usable depth
        res, report, texts = self._pipeline(_delivery(100, conf=0.08), _Stumps())
        self.assertEqual(self.searched, list(range(170)))
        self.assertEqual(res["status"], "NOT_MEASURED")
        self.assertEqual(res["speed_method"], "unavailable")
        self.assertIsNone(res["release_speed_kmh"])
        self.assertIsNone(report["speed"]["speed_kmh"])
        self.assertIsNone(report["speed"]["along_pitch_average_kmh"])
        self.assertTrue(report["speed"]["rejection_reason"])
        self.assertIn("NOT MEASURED", texts)

    # wickets -------------------------------------------------------------
    def test_stumps_not_validated_in_first_20_frames(self):
        res, report, texts = self._pipeline(_delivery(100), _Stumps(visible_from=20))
        self.assertEqual(self.searched, [])                        # no ball inference at all
        self.assertEqual(res["status"], "NOT_MEASURED")
        self.assertIsNone(res["release_speed_kmh"])
        self.assertIsNone(report["speed"]["speed_kmh"])
        self.assertEqual(report["message"], "Stumps failed")
        self.assertEqual(report["speed"]["rejection_reason"], "Stumps failed")
        self.assertFalse(report["stumps_detected"])
        self.assertFalse(report["stump_validation"]["passed"])
        self.assertEqual(report["stump_validation"]["frames_checked"], 20)
        self.assertEqual(set(texts), {"Stumps failed"})
        self.assertTrue(os.path.isfile(res["final_video"]))
        for key in ("ball_tracking_debug", "kalman_2d_debug", "kalman_3d_debug", "line_calibration_debug",
                    "homography_debug", "release_debug", "v5_report"):
            self.assertIn(key, res["debug_artifacts"])

    def test_stumps_appearing_late_inside_the_first_20_frames_pass(self):
        report = self._run(_delivery(100), stumps=_Stumps(visible_from=15))
        self.assertTrue(report["stump_validation"]["passed"])
        self.assertEqual(self.searched, list(range(170)))


if __name__ == "__main__":
    unittest.main()
