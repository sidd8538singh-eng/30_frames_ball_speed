"""
Ball tracking window selected from the video's original fps (30/60: 31, 120: 60, 240: 90 frames).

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


def _delivery(start: int, conf: float = 0.8, drop=(), fps: float = FPS):
    """A bouncing delivery first visible in video frame `start`; `drop` lists missed VIDEO frames."""
    _, positions, _ = v5.synthetic_delivery(fps)
    return v5.synthetic_candidates(CAMERA, positions, start, center_sigma=0.8, diam_sigma=0.25,
                                   conf=conf, seed=4, drop=tuple(f - start for f in drop))


class TrackingWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="window_test_")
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

    def assertNothingTrackedOutside(self, report, first: int, last: int):
        for key in ("kalman_2d", "reconstruction_3d", "kalman_3d", "frame_speeds"):
            outside = [r["frame"] for r in report[key] if not first <= r["frame"] <= last]
            self.assertEqual(outside, [], key)

    def assertNotMeasured(self, report):
        self.assertEqual(report["status"], "invalid")
        self.assertIsNone(report["speed"]["speed_kmh"])

    # 1 ------------------------------------------------------------------
    def test_1_window_is_f100_to_f130_and_speed_comes_from_it(self):
        res, report, _ = self._pipeline(_delivery(100), _Stumps())
        self.assertEqual(report["tracking_window"], {
            "first_ball_tracking_frame": 100, "tracking_window_start_frame": 100,
            "tracking_window_end_frame": 130, "tracking_window_frames": 31,
            "tracking_window_complete": True, "valid_tracking_frames": 31, "total_tracking_frames": 31})
        self.assertEqual(self.searched, list(range(131)))
        self.assertEqual(res["status"], "MEASURED", res["rejection_reason"])
        self.assertEqual(res["speed_method"], "main_v5")
        self.assertTrue(100 <= report["speed"]["c1"]["frame"] < report["speed"]["c2"]["frame"] <= 130)
        self.assertAlmostEqual(report["speed"]["speed_kmh"], 115.0, delta=8.0)
        self.assertEqual(report["video"]["frame_count"], 170)               # whole video still reported
        self.assertGreaterEqual(report["video"]["rendered"]["frame_count"], 170)

    # frame rates --------------------------------------------------------
    def test_window_selection_per_fps(self):
        for fps, frames in ((29.97, 31), (30, 31), (59.94, 31), (60, 31), (119.88, 60), (120, 60), (240, 90)):
            self.assertEqual(v5.get_tracking_window(fps), frames, fps)
        for fps in (0, -1, 24, 25, 50, 90, 100, 200, 480, 1000):
            self.assertIsNone(v5.get_tracking_window(fps), fps)

    def _check_fps(self, fps, frames, quality):
        script = _delivery(100, fps=fps)
        for f in range(max(script) + 1, 330):               # the ball stays detectable afterwards
            script[f] = list(script[max(script)])
        filter_times = []
        original = v5.KalmanFilter2D.predict

        def predict(self_, t):
            filter_times.append(t)
            return original(self_, t)
        with patch.object(v5.KalmanFilter2D, "predict", predict):
            report = self._run(script, n_frames=330, fps=fps)
        window = report["tracking_window"]
        start, end = window["tracking_window_start_frame"], window["tracking_window_end_frame"]
        self.assertTrue(100 <= start <= 112, start)
        self.assertEqual(end, start + frames - 1)
        self.assertEqual((window["total_tracking_frames"], window["tracking_window_complete"]), (frames, True))
        self.assertEqual(report["tracking_window_frames"], frames)
        self.assertAlmostEqual(report["source_fps"], fps, delta=0.5)
        self.assertEqual(report["video_quality_status"], quality)
        self.assertEqual(report["fps_warning"], quality == "LOW_QUALITY")
        self.assertEqual(v5.LOW_FPS_WARNING in report["warnings"], quality == "LOW_QUALITY")
        self.assertEqual(self.searched, list(range(end + 1)))
        self.assertLessEqual(max(filter_times), report["video"]["timestamps_s"][end] + 1e-9)
        self.assertNothingTrackedOutside(report, start, end)

    def test_30_fps(self):
        self._check_fps(30.0, 31, "LOW_QUALITY")

    def test_60_fps(self):
        self._check_fps(60.0, 31, "ACCEPTABLE")

    def test_120_fps(self):
        self._check_fps(120.0, 60, "ACCEPTABLE")

    def test_240_fps(self):
        self._check_fps(240.0, 90, "ACCEPTABLE")

    def test_unsupported_fps_is_not_measured(self):
        res = self._run(_delivery(100), fps=50.0)
        self.assertEqual(self.searched, [])
        self.assertEqual(res["video_quality_status"], "UNSUPPORTED_FPS")
        self.assertIsNone(res["tracking_window_frames"])
        self.assertNotMeasured(res)

    def test_json_report_has_flat_fields(self):
        res, report, _ = self._pipeline(_delivery(100), _Stumps())
        for key in v5_adapter.TRACKING_FIELDS:
            self.assertIn(key, report)
            self.assertEqual(report[key], res[key])
        self.assertEqual((report["source_fps"], report["tracking_window_frames"],
                          report["first_ball_tracking_frame"]), (60.0, 31, 100))

    # 2 ------------------------------------------------------------------
    def test_2_missed_frames_count_and_do_not_extend_the_window(self):
        report = self._run(_delivery(100, drop=(105, 110)))
        window = report["tracking_window"]
        self.assertEqual((window["tracking_window_start_frame"], window["tracking_window_end_frame"]), (100, 130))
        self.assertEqual(window["total_tracking_frames"], 31)
        self.assertEqual(window["valid_tracking_frames"], 29)
        self.assertEqual(self.searched, list(range(131)))
        status = {r["frame"]: r["status"] for r in report["kalman_2d"]}
        self.assertEqual((status[105], status[110]), ("predicted", "predicted"))
        self.assertNothingTrackedOutside(report, 100, 130)

    # 3 ------------------------------------------------------------------
    def test_3_rejected_detections_do_not_start_the_counter(self):
        script = _delivery(100)
        for f in range(10, 60):                                   # static spot: never a flight
            script[f] = [v5.Candidate(200.0, 600.0, 0.9, 12.0, 12.0)]
        for k, f in enumerate(range(70, 75)):                     # 5 moving points: below the minimum
            script[f] = [v5.Candidate(300.0 + 40 * k, 700.0, 0.9, 12.0, 12.0)]
        report = self._run(script)
        self.assertEqual(report["tracking_window"]["first_ball_tracking_frame"], 100)
        self.assertEqual(self.searched, list(range(131)))
        self.assertNothingTrackedOutside(report, 100, 130)

    def test_3b_only_rejected_detections_never_open_the_window(self):
        script = {f: [v5.Candidate(200.0, 600.0, 0.9, 12.0, 12.0)] for f in range(10, 60)}
        report = self._run(script)
        window = report["tracking_window"]
        self.assertIsNone(window["first_ball_tracking_frame"])
        self.assertEqual((window["total_tracking_frames"], window["tracking_window_complete"]), (0, False))
        self.assertEqual(self.searched, list(range(170)))         # still searching: nothing was valid
        self.assertEqual(report["kalman_2d"], [])
        self.assertNotMeasured(report)
        self.assertIn("never opened", report["rejection_reason"])

    # 4 ------------------------------------------------------------------
    def test_4_insufficient_3d_data_is_not_measured_without_fallback(self):
        # confidence below MIN_DEPTH_CONF: a 2-D track, but no usable depth
        res, report, texts = self._pipeline(_delivery(100, conf=0.08), _Stumps())
        self.assertTrue(report["tracking_window"]["tracking_window_complete"])
        self.assertEqual(self.searched, list(range(131)))
        self.assertEqual(res["status"], "NOT_MEASURED")
        self.assertEqual(res["speed_method"], "unavailable")
        self.assertIsNone(res["release_speed_kmh"])
        self.assertIsNone(report["speed"]["speed_kmh"])
        self.assertIsNone(report["speed"]["along_pitch_average_kmh"])
        self.assertTrue(report["speed"]["rejection_reason"])
        self.assertIn("NOT MEASURED", texts)

    # 5 ------------------------------------------------------------------
    def test_5_video_ending_early_marks_the_window_incomplete(self):
        report = self._run(_delivery(100), n_frames=122)
        window = report["tracking_window"]
        self.assertEqual((window["tracking_window_start_frame"], window["tracking_window_end_frame"]), (100, 121))
        self.assertEqual((window["tracking_window_frames"], window["total_tracking_frames"]), (31, 22))
        self.assertFalse(window["tracking_window_complete"])
        self.assertEqual(self.searched, list(range(122)))
        self.assertTrue(any("video ended before the tracking window closed" in w for w in report["warnings"]))
        failed = [c for c in report["speed"]["checks"] if c["required"] and not c["passed"]]
        self.assertEqual(report["status"] == "valid", not failed)  # the existing checks decide

    def test_5b_video_ending_early_with_unusable_data_is_not_measured(self):
        report = self._run(_delivery(100, conf=0.08), n_frames=122)
        self.assertFalse(report["tracking_window"]["tracking_window_complete"])
        self.assertNotMeasured(report)

    # 6 ------------------------------------------------------------------
    def test_6_stumps_not_validated_in_first_20_frames(self):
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
        self.assertIsNone(report["tracking_window"]["first_ball_tracking_frame"])
        self.assertEqual(set(texts), {"Stumps failed"})
        self.assertTrue(os.path.isfile(res["final_video"]))
        for key in ("ball_tracking_debug", "kalman_2d_debug", "kalman_3d_debug", "line_calibration_debug",
                    "homography_debug", "release_debug", "v5_report"):
            self.assertIn(key, res["debug_artifacts"])

    def test_6b_stumps_appearing_late_inside_the_first_20_frames_pass(self):
        report = self._run(_delivery(100), stumps=_Stumps(visible_from=15))
        self.assertTrue(report["stump_validation"]["passed"])
        self.assertEqual(report["tracking_window"]["first_ball_tracking_frame"], 100)

    # 7 ------------------------------------------------------------------
    def test_7_no_inference_or_filter_updates_after_f130(self):
        script = _delivery(100)
        last_u, last_v = script[max(script)][0].u, script[max(script)][0].v
        for f in range(max(script) + 1, 170):                      # the ball stays detectable afterwards
            script[f] = [v5.Candidate(last_u + f % 7, last_v + f % 5, 0.9, 40.0, 40.0)]
        filter_times = []

        def spy(cls, name, time_of):
            original = getattr(cls, name)

            def wrapper(self_, *args, **kwargs):
                filter_times.append(time_of(self_, args))
                return original(self_, *args, **kwargs)
            return patch.object(cls, name, wrapper)
        with spy(v5.KalmanFilter2D, "__init__", lambda s, a: a[1]), \
                spy(v5.KalmanFilter2D, "predict", lambda s, a: a[0]), \
                spy(v5.KalmanFilter2D, "update", lambda s, a: a[1]), \
                spy(v5.KalmanFilter3D, "__init__", lambda s, a: a[2]), \
                spy(v5.KalmanFilter3D, "predict", lambda s, a: a[0]):
            report = self._run(script)
        self.assertEqual(self.searched, list(range(131)))
        self.assertEqual(sum(100 <= f <= 130 for f in self.searched), 31)
        self.assertTrue(filter_times)
        self.assertLessEqual(max(filter_times), report["video"]["timestamps_s"][130] + 1e-9)
        self.assertNothingTrackedOutside(report, 100, 130)
        outside = [e for e in report["observation_ledger"] if not 100 <= e["frame"] <= 130 and e["used"]]
        self.assertEqual(outside, [])


if __name__ == "__main__":
    unittest.main()
