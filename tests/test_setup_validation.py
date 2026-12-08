"""
Camera Setup Validation tests: the 18 required scenarios plus failure handling.

Videos are synthetic (tests/setup_validation_synth.py) and the stump model is a stand-in that returns
the wicket boxes. Everything else is the real code path. Nothing is written inside the project.
"""

import io
import os
import queue
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

import cv2
import numpy as np

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for _p in (ROOT_DIR, os.path.join(ROOT_DIR, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fastapi.testclient import TestClient  # noqa: E402

import backend.app as app_module  # noqa: E402
import backend.app_api as app_api  # noqa: E402
import backend.setup_validation_api as api  # noqa: E402
import backend.setup_validation_service as svc  # noqa: E402
import setup_validation_synth as synth  # noqa: E402

CHECKS = list(svc.CHECK_LABELS)
TMP = None


def setUpModule():
    global TMP
    TMP = tempfile.mkdtemp(prefix="setup_validation_test_")


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


def make_video(name, cam=None, render=None, **write):
    cam = cam or synth.camera()
    path = os.path.join(TMP, name + ".mp4")
    if not os.path.isfile(path):
        synth.write_video(path, synth.render(cam, **(render or {})), **write)
    return path


def good_video():
    return make_video("good")


def validate(path, cam=None, ends=(synth.NEAR_Z, synth.FAR_Z), **kwargs):
    return svc.run_validation(path, synth.stump_model(cam or synth.camera(), ends), **kwargs)


class Scenarios(unittest.TestCase):
    def assertFails(self, result, key, text=""):
        check = result["checks"][key]
        self.assertEqual(check["status"], "FAIL", f"{key} should fail: {check['reason']}")
        self.assertIn(text, check["reason"])
        self.assertTrue(svc.decide(result["checks"]), "a failed check must block READY")

    def assertPasses(self, result, *keys):
        for key in keys:
            self.assertEqual(result["checks"][key]["status"], "PASS", f"{key}: {result['checks'][key]['reason']}")

    def test_01_suitable_setup_passes_every_check(self):
        preview = os.path.join(TMP, "good_preview.jpg")
        result = validate(good_video(), preview_path=preview)
        self.assertIsNone(result["error"])
        self.assertPasses(result, *CHECKS)
        self.assertEqual(svc.decide(result["checks"]), [])
        self.assertEqual(result["checks"]["continuous_verification"]["details"]["duration_seconds"], 5.0)
        self.assertEqual(result["calibration"]["status"], "valid")
        self.assertAlmostEqual(result["test_video"]["fps"], 60.0, delta=0.2)
        self.assertFalse(result["test_video"]["fps_warning"])
        self.assertGreater(cv2.imread(preview).shape[0], 800)

    def test_02_near_wicket_missing(self):
        path = make_video("no_near", render={"wickets": (synth.FAR_Z,)})
        result = validate(path, ends=(synth.FAR_Z,))
        self.assertFails(result, "near_wicket", "not detected")
        self.assertFails(result, "metric_calibration")
        self.assertFails(result, "continuous_verification")

    def test_03_far_wicket_missing(self):
        path = make_video("no_far", render={"wickets": (synth.NEAR_Z,)})
        result = validate(path, ends=(synth.NEAR_Z,))
        self.assertFails(result, "far_wicket", "not detected")
        self.assertFails(result, "far_crease")
        self.assertFails(result, "metric_calibration")

    def test_04_stump_missing(self):
        path = make_video("two_stumps", render={"stumps": {synth.NEAR_Z: (-0.095, 0.095)}})
        result = validate(path)
        self.assertFails(result, "near_wicket", "of 3 stumps")
        self.assertFails(result, "middle_stump_alignment", "middle stump cannot be identified")
        self.assertPasses(result, "far_wicket")

    def test_05_bails_missing(self):
        path = make_video("no_bails", render={"bails": {synth.NEAR_Z: (), synth.FAR_Z: ()}})
        result = validate(path)
        self.assertFails(result, "near_wicket", "only 0 of 2 bails")
        self.assertFails(result, "far_wicket", "only 0 of 2 bails")

    def test_05b_one_bail_missing(self):
        path = make_video("one_bail", render={"bails": {synth.NEAR_Z: (0,)}})
        result = validate(path)
        self.assertFails(result, "near_wicket", "only 1 of 2 bails")
        self.assertPasses(result, "far_wicket")

    def test_06_near_crease_missing(self):
        far = synth.v5.PITCH_LENGTH_M
        path = make_video("no_near_crease", render={"creases": (0.0, far - 1.22, far)})
        self.assertFails(validate(path), "near_crease")

    def test_07_far_crease_missing(self):
        far = synth.v5.PITCH_LENGTH_M
        path = make_video("no_far_crease", render={"creases": (0.0, 1.22, far)})
        result = validate(path)
        self.assertFails(result, "far_crease", "no reliable popping crease")
        self.assertPasses(result, "near_crease")

    def test_08_middle_stumps_misaligned(self):
        cam = synth.camera(position=(0.75, 1.8, -3.8))
        result = validate(make_video("off_line", cam), cam)
        self.assertFails(result, "middle_stump_alignment", "tilted")

    def test_09_camera_alignment_unsuitable(self):
        cam = synth.camera(position=(0.1, 3.3, -3.8), target=(0.0, 0.0, 4.0))
        result = validate(make_video("too_high", cam), cam)
        self.assertFails(result, "camera_alignment", "camera height")

    def test_10_camera_vibration(self):
        path = make_video("vibration", shift=lambda t: (7 * np.sin(2 * np.pi * 13 * t),
                                                        5 * np.cos(2 * np.pi * 11 * t)))
        result = validate(path)
        self.assertFails(result, "camera_stability", "vibration")
        self.assertFails(result, "continuous_verification", "camera not stable")

    def test_10b_camera_bumped_during_recording(self):
        path = make_video("bumped", shift=lambda t: (0 if t < 3 else 40, 0))
        result = validate(path)
        self.assertFails(result, "camera_stability", "camera moved")
        self.assertFails(result, "continuous_verification")

    def test_11_blurry_video(self):
        path = make_video("blurry", transform=lambda img: cv2.GaussianBlur(img, (0, 0), 5))
        self.assertFails(validate(path), "video_quality", "blurred")

    def test_12_under_exposed(self):
        path = make_video("dark", transform=lambda img: cv2.convertScaleAbs(img, alpha=0.2))
        self.assertFails(validate(path), "video_quality", "under-exposed")

    def test_12b_over_exposed(self):
        path = make_video("bright", transform=lambda img: cv2.convertScaleAbs(img, alpha=1.6, beta=120))
        self.assertFails(validate(path), "video_quality", "over-exposed")

    def test_13_insufficient_fps(self):
        result = validate(make_video("slow", fps=30.0))
        self.assertFails(result, "video_quality", "frame rate 30.0 FPS")
        self.assertTrue(result["test_video"]["fps_warning"])          # drives the popup on the setup screen
        self.assertEqual(result["test_video"]["fps_warning_message"], synth.v5.LOW_FPS_WARNING)

    def test_14_calibration_failure(self):
        result = validate(make_video("no_lines", render={"creases": ()}))
        self.assertFails(result, "metric_calibration")
        self.assertFails(result, "continuous_verification")

    def test_15_video_decoding_failure(self):
        path = os.path.join(TMP, "corrupt.mp4")
        with open(path, "wb") as fh:
            fh.write(os.urandom(50_000))
        result = validate(path)
        self.assertTrue(result["error"])
        self.assertEqual([c["status"] for c in result["checks"].values()], ["FAIL"] * len(CHECKS))
        self.assertEqual(len(svc.decide(result["checks"])), len(CHECKS))

    def test_16_insufficient_continuous_duration(self):
        result = validate(make_video("short", seconds=3.0))
        self.assertFails(result, "continuous_verification", "only 3.0 s long")
        self.assertLess(result["checks"]["continuous_verification"]["details"]["duration_seconds"], 5.0)
        self.assertEqual(len(svc.decide(result["checks"])), 1, "duration alone must block READY")


class FailureHandling(unittest.TestCase):
    def test_decide_needs_every_check(self):
        passed = {key: {"status": "PASS", "reason": ""} for key in CHECKS}
        self.assertEqual(svc.decide(passed), [])
        for key in CHECKS:
            without = {k: v for k, v in passed.items() if k != key}
            self.assertEqual(len(svc.decide(without)), 1)
            self.assertEqual(len(svc.decide({**passed, key: {"status": "FAIL", "reason": "x"}})), 1)

    def test_missing_model_never_passes(self):
        result = svc.run_validation(good_video(), None)
        self.assertIn("stump detection model", result["error"])
        self.assertEqual(len(svc.decide(result["checks"])), len(CHECKS))

    def test_exception_during_analysis_never_passes(self):
        with mock.patch.object(svc.v5, "calibrate", side_effect=RuntimeError("boom")):
            result = validate(good_video())
        self.assertEqual(result["checks"]["metric_calibration"]["status"], "FAIL")
        self.assertIn("boom", result["checks"]["metric_calibration"]["reason"])
        self.assertTrue(svc.decide(result["checks"]))

    def test_timeout_never_passes(self):
        cfg = svc.load_config()
        cfg["verification"]["timeout_seconds"] = -1
        result = validate(good_video(), config=cfg)
        self.assertIn("timed out", result["error"])
        self.assertEqual(len(svc.decide(result["checks"])), len(CHECKS))


class ApiAndStatus(unittest.TestCase):
    """Scenarios 17 and 18, status persistence and API behaviour."""

    def setUp(self):
        self.storage = tempfile.mkdtemp(dir=TMP)
        self.camera = synth.camera()
        self.manager = self.new_manager()
        patcher = mock.patch.object(api, "manager", self.manager)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(app_module.app)

    def new_manager(self):
        return svc.SetupValidationManager(
            storage_dir=self.storage,
            model_loader=lambda: {"stumps": synth.stump_model(self.camera), "pitch": None})

    def upload_setup_video(self, path, name=None):
        with open(path, "rb") as fh:
            return self.client.post("/api/setup-validation",
                                    files={"file": (name or os.path.basename(path), fh, "video/mp4")})

    def wait(self, validation_id):
        for _ in range(600):
            report = self.manager.report(validation_id)
            if report["job_status"] == "COMPLETED" and not self.manager._run_lock.locked():
                if report.get("player_id"):
                    return report
                return self.client.get(f"/api/setup-validation/{validation_id}").json()
            time.sleep(0.2)
        self.fail("validation did not finish")

    def run_setup(self, path):
        response = self.upload_setup_video(path)
        self.assertEqual(response.status_code, 202, response.text)
        return self.wait(response.json()["validation_id"])

    def status(self):
        return self.client.get("/api/setup-validation/status").json()

    def test_ready_report_structure_and_persistence(self):
        self.assertEqual(self.status()["setup_status"], "NOT_CHECKED")
        report = self.run_setup(good_video())
        self.assertEqual((report["validation_status"], report["setup_ready"], report["can_start_analysis"]),
                         ("PASS", True, True))
        self.assertEqual(report["failure_reasons"], [])
        self.assertEqual(list(report["checks"]), CHECKS)
        self.assertEqual(report["test_video"]["filename"], "good.mp4")
        self.assertEqual(report["test_video"]["resolution"], "1080x1920")
        self.assertEqual(report["verification"], {"duration_seconds": 5.0, "required_seconds": 5.0})
        self.assertTrue(report["validation_timestamp"])
        image = self.client.get(report["diagnostics"]["preview_image"])
        self.assertEqual((image.status_code, image.headers["content-type"]), (200, "image/jpeg"))
        # the test video is not kept; the result survives a server restart
        self.assertEqual(sorted(os.listdir(os.path.join(self.storage, report["validation_id"]))),
                         ["preview.jpg", "report.json"])
        self.assertEqual(self.new_manager().status()["setup_status"], "READY")

    def test_17_bowling_uploads_do_not_touch_setup_status(self):
        self.assertTrue(self.run_setup(good_video())["setup_ready"])
        before = self.status()

        uploads, tasks, output = (tempfile.mkdtemp(dir=TMP) for _ in range(3))
        analysed = []

        def fake_speed_pipeline(video_path, **kwargs):
            analysed.append(video_path)
            return {"status": "completed"}

        service = app_module.video_service
        forbidden = mock.Mock(side_effect=AssertionError("setup validation ran on a bowling video"))
        with mock.patch.object(service, "upload_dir", uploads), mock.patch.object(service, "task_dir", tasks), \
                mock.patch.object(service, "output_dir", output), \
                mock.patch("v5_adapter.run_v5_pipeline", fake_speed_pipeline), \
                mock.patch.object(svc, "run_validation", forbidden), \
                mock.patch.object(self.manager, "start", forbidden):
            for number in range(1, 5):
                with open(good_video(), "rb") as fh:
                    res = self.client.post("/api/video/upload",
                                           files={"file": (f"bowling_{number}.mp4", fh, "video/mp4")})
                self.assertEqual(res.status_code, 200, res.text)
                started = self.client.post("/api/video/analyze", json={"video_path": res.json()["file_path"]})
                self.assertEqual(started.status_code, 200, started.text)
                task = started.json()["task_id"]
                for _ in range(100):
                    if self.client.get(f"/api/video/analysis_status/{task}").json()["status"] != "processing":
                        break
                    time.sleep(0.05)
                self.assertEqual(self.status(), before)
        self.assertEqual(len(analysed), 4)
        forbidden.assert_not_called()

    def test_18_revalidation_after_camera_moved(self):
        first = self.run_setup(good_video())
        self.assertEqual(self.status()["setup_status"], "READY")

        self.camera = synth.camera(position=(0.75, 1.8, -3.8))
        self.manager._models = None
        second = self.run_setup(make_video("moved_camera", self.camera))
        self.assertEqual((second["validation_status"], second["setup_ready"]), ("FAIL", False))
        self.assertTrue(any("tilted" in reason for reason in second["failure_reasons"]))
        latest = self.status()
        self.assertEqual((latest["setup_status"], latest["validation_id"]),
                         ("NOT_READY", second["validation_id"]))
        self.assertNotEqual(first["validation_id"], second["validation_id"])

    def test_unreadable_upload_makes_status_not_ready(self):
        self.assertTrue(self.run_setup(good_video())["setup_ready"])
        response = self.client.post("/api/setup-validation",
                                    files={"file": ("broken.mp4", io.BytesIO(os.urandom(20_000)), "video/mp4")})
        report = self.wait(response.json()["validation_id"])
        self.assertEqual(report["validation_status"], "FAIL")
        self.assertTrue(report["error"])
        self.assertIsNone(report["diagnostics"]["preview_image"])
        self.assertEqual(self.status()["setup_status"], "NOT_READY")

    def test_model_load_failure(self):
        def broken():
            raise FileNotFoundError("stumps.pt")

        self.manager._model_loader = broken
        report = self.run_setup(good_video())
        self.assertEqual(report["validation_status"], "FAIL")
        self.assertEqual(len(report["failure_reasons"]), len(CHECKS))

    def test_interrupted_validation_is_not_ready(self):
        validation_id = "a" * 32
        self.manager._write(self.manager._status_path, {"setup_status": "VALIDATING", "setup_ready": False,
                                                        "validation_id": validation_id,
                                                        "validation_timestamp": None})
        self.assertEqual(self.status()["setup_status"], "NOT_READY")
        self.assertIn("interrupted", self.manager.report(validation_id)["error"])

    def test_request_errors(self):
        bad = self.client.post("/api/setup-validation", files={"file": ("a.txt", io.BytesIO(b"x"), "text/plain")})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.client.post("/api/setup-validation").status_code, 422)
        with mock.patch.dict(os.environ, {"MAX_UPLOAD_SIZE_MB": "0"}):
            self.assertEqual(self.upload_setup_video(good_video()).status_code, 413)
        self.manager._run_lock.acquire()
        try:
            self.assertEqual(self.upload_setup_video(good_video()).status_code, 409)
        finally:
            self.manager._run_lock.release()
        self.assertEqual(self.client.get("/api/setup-validation/" + "0" * 32).status_code, 404)
        self.assertEqual(self.client.get("/api/setup-validation/..%2Fstatus/preview").status_code, 404)
        self.assertEqual(self.status()["setup_status"], "NOT_CHECKED")


    # -- mobile app routes: /api/app/setup-validation --------------------------
    KEY = {"X-API-Key": "test-app-key"}
    APP = "/api/app/setup-validation"

    def with_app_key(self):
        patcher = mock.patch.dict(os.environ, {"APP_API_KEY": "test-app-key"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def app_upload(self, data, headers=None, with_file=True):
        with open(good_video(), "rb") as fh:
            files = {"file": ("good.mp4", fh, "video/mp4")} if with_file else None
            return self.client.post(self.APP, data=data, files=files,
                                    headers=self.KEY if headers is None else headers)

    def app_status(self, player_id):
        return self.client.get(f"{self.APP}/status", params={"player_id": player_id}, headers=self.KEY).json()

    def test_app_routes_need_the_api_key(self):
        urls = [f"{self.APP}/status?player_id=p1", f"{self.APP}/{'a' * 32}", f"{self.APP}/{'a' * 32}/preview"]
        with mock.patch.dict(os.environ, {"APP_API_KEY": ""}):
            self.assertEqual(self.app_upload({"player_id": "p1"}).status_code, 503)
        self.with_app_key()
        for headers in ({}, {"X-API-Key": "wrong"}):
            self.assertEqual(self.app_upload({"player_id": "p1"}, headers=headers).status_code, 401)
            for url in urls:
                self.assertEqual(self.client.get(url, headers=headers).status_code, 401, url)
        self.assertEqual(self.app_status("p1")["setup_status"], "NOT_CHECKED")   # nothing was started

    def test_app_validation_keeps_one_status_per_player(self):
        self.with_app_key()
        started = self.app_upload({"player_id": "p1"})
        self.assertEqual(started.status_code, 202, started.text)
        validation_id = started.json()["validation_id"]
        self.wait(validation_id)

        report = self.client.get(f"{self.APP}/{validation_id}", headers=self.KEY).json()
        self.assertEqual((report["success"], report["player_id"], report["setup_ready"]), (True, "p1", True))
        preview = report["diagnostics"]["preview_image"]
        self.assertTrue(preview.endswith(f"{self.APP}/{validation_id}/preview"), preview)
        self.assertEqual(self.client.get(preview, headers=self.KEY).status_code, 200)
        for keyless in (f"/api/setup-validation/{validation_id}", f"/api/setup-validation/{validation_id}/preview"):
            self.assertEqual(self.client.get(keyless).status_code, 404, keyless)

        mine = self.app_status("p1")
        self.assertEqual((mine["setup_status"], mine["validation_id"]), ("READY", validation_id))
        self.assertEqual(self.app_status("p2")["setup_status"], "NOT_CHECKED")
        self.assertEqual(self.status()["setup_status"], "NOT_CHECKED")           # website untouched

        website = self.run_setup(good_video())
        self.assertNotIn("player_id", website)
        self.assertEqual(self.app_status("p1"), mine)
        url = f"{self.APP}/{website['validation_id']}"
        self.assertEqual(self.client.get(url, headers=self.KEY).status_code, 404)
        self.assertEqual(self.client.get(f"{url}/preview", headers=self.KEY).status_code, 404)

    def test_app_request_errors(self):
        self.with_app_key()
        for data in ({}, {"player_id": "../status"}, {"player_id": "a b"}, {"player_id": "x" * 65}):
            self.assertEqual(self.app_upload(data).status_code, 400, data)
        self.assertEqual(self.app_upload({"player_id": "p1"}, with_file=False).status_code, 400)
        self.assertEqual(self.client.get(f"{self.APP}/status?player_id=..%2Fx", headers=self.KEY).status_code, 400)
        with mock.patch.dict(os.environ, {"APP_MAX_UPLOAD_MB": "0"}):
            self.assertEqual(self.app_upload({"player_id": "p1"}).status_code, 413)
        for field in ("operator_id", "device_id", "venue_id"):
            self.assertEqual(self.app_upload({"player_id": "p1", field: "../x"}).status_code, 400, field)
        self.assertEqual(self.app_status("p1")["setup_status"], "NOT_CHECKED")

    def test_app_interrupted_validation_stays_with_its_player(self):
        self.with_app_key()
        self.manager._write(self.manager._status_file("p1"), {"setup_status": "VALIDATING", "setup_ready": False,
                                                             "validation_id": "b" * 32,
                                                             "validation_timestamp": None})
        self.assertEqual(self.app_status("p1")["setup_status"], "NOT_READY")
        self.assertEqual(self.status()["setup_status"], "NOT_CHECKED")

    # -- queue, camera setup ownership, expiry and the speed API ---------------
    def validated(self, **data):
        response = self.app_upload({"player_id": "p1", **data})
        self.assertEqual(response.status_code, 202, response.text)
        validation_id = response.json()["validation_id"]
        self.wait(validation_id)
        return validation_id

    def app_report(self, validation_id):
        return self.client.get(f"{self.APP}/{validation_id}", headers=self.KEY).json()

    def quiet_speed_api(self):
        """Uploads are accepted into temporary folders and never analysed."""
        folder = tempfile.mkdtemp(dir=TMP)
        for target, value in (("JOBS_DIR", os.path.join(folder, "jobs")), ("INPUT_DIR", os.path.join(folder, "in")),
                              ("RESULTS_DIR", os.path.join(folder, "out")), ("_jobs", queue.Queue()),
                              ("start_worker", lambda: None)):
            patcher = mock.patch.object(app_api, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def bowl(self, **data):
        with open(good_video(), "rb") as fh:
            return self.client.post("/api/app/analyze", data={"player_id": "p1", **data}, headers=self.KEY,
                                    files={"video": ("ball.mp4", fh, "video/mp4")})

    def refused(self, code, **data):
        response = self.bowl(**data)
        self.assertEqual((response.status_code, response.json().get("code")), (412, code), response.text)

    def test_app_uploads_are_queued_while_another_validation_runs(self):
        self.with_app_key()
        self.manager._run_lock.acquire()
        try:
            first = self.app_upload({"player_id": "p1"})
            second = self.app_upload({"player_id": "p2"})
            self.assertEqual((first.status_code, second.status_code), (202, 202))
            ids = [r.json()["validation_id"] for r in (first, second)]
            self.assertEqual([(self.app_report(i)["job_status"], self.app_report(i)["queue_position"]) for i in ids],
                             [("QUEUED", 1), ("QUEUED", 2)])
            self.assertEqual(self.app_status("p2")["setup_status"], "VALIDATING")     # waiting, not interrupted
            with mock.patch.dict(os.environ, {"APP_SETUP_QUEUE_LIMIT": "2"}):
                self.assertEqual(self.app_upload({"player_id": "p3"}).status_code, 429)
        finally:
            self.manager._run_lock.release()
        for validation_id in ids:
            self.wait(validation_id)
            self.assertTrue(self.app_report(validation_id)["setup_ready"])
        self.assertEqual(self.app_status("p3")["setup_status"], "NOT_CHECKED")

    def test_app_queue_survives_a_restart(self):
        self.with_app_key()
        with mock.patch.object(self.manager, "_ensure_worker"):              # the server stops before working
            validation_id = self.app_upload({"player_id": "p1"}).json()["validation_id"]
        lost = "c" * 32                                                      # its video is gone
        self.manager._write(self.manager._report_path(lost), {"validation_id": lost, "player_id": "p2",
                                                             "job_status": "PROCESSING", "test_video": {}})
        restarted = self.new_manager()
        with mock.patch.object(api, "manager", restarted):
            restarted.resume()
            for _ in range(600):
                if restarted.report(validation_id)["job_status"] == "COMPLETED":
                    break
                time.sleep(0.2)
            self.assertTrue(self.app_report(validation_id)["setup_ready"])
            self.assertIn("interrupted", restarted.report(lost)["error"])

    def test_app_setup_expires(self):
        self.with_app_key()
        self.quiet_speed_api()
        with mock.patch.dict(os.environ, {"SETUP_VALIDITY_HOURS": "0.0000001"}):
            validation_id = self.validated()
        time.sleep(0.05)
        report = self.app_report(validation_id)
        self.assertEqual((report["validation_status"], report["setup_validity"], report["setup_ready"],
                          report["can_start_analysis"]), ("PASS", "EXPIRED", False, False))
        self.assertEqual(self.app_status("p1")["setup_status"], "EXPIRED")
        self.refused("SETUP_EXPIRED", validation_id=validation_id)

    def test_speed_upload_checks_the_camera_setup(self):
        self.with_app_key()
        self.quiet_speed_api()
        camera = {"operator_id": "op1", "device_id": "phone1", "venue_id": "ground1"}
        validation_id = self.validated(**camera)
        report = self.app_report(validation_id)
        self.assertEqual((report["setup_validity"], report["venue_id"], report["device_id"]),
                         ("VALID", "ground1", "phone1"))
        self.assertTrue(report["expires_at"])

        accepted = self.bowl(validation_id=validation_id, player_id="another_player", **camera)
        self.assertEqual(accepted.status_code, 202, accepted.text)
        self.assertEqual(accepted.json()["setup_validation_id"], validation_id)
        result = self.client.get(f"/api/app/result/{accepted.json()['request_id']}", headers=self.KEY).json()
        self.assertEqual(result["setup_validation_id"], validation_id)

        for field in camera:
            self.refused("SETUP_MISMATCH", validation_id=validation_id, **{**camera, field: "other"})
        self.refused("SETUP_MISMATCH", validation_id=validation_id)           # no setup ids at all
        self.refused("SETUP_UNKNOWN", validation_id="d" * 32, **camera)
        website = self.run_setup(good_video())["validation_id"]
        self.refused("SETUP_UNKNOWN", validation_id=website)

        newer = self.validated(player_id="p9", **camera)                      # same camera checked again
        self.refused("SETUP_SUPERSEDED", validation_id=validation_id, **camera)
        self.assertEqual(self.app_status("p1")["setup_status"], "SUPERSEDED")
        self.assertEqual(self.bowl(validation_id=newer, **camera).status_code, 202)

    def test_speed_upload_setup_rules(self):
        self.with_app_key()
        self.quiet_speed_api()
        # existing app builds send no validation_id: unchanged unless the server requires one
        plain = self.bowl()
        self.assertEqual(plain.status_code, 202, plain.text)
        self.assertNotIn("setup_validation_id", plain.json())
        with mock.patch.dict(os.environ, {"APP_REQUIRE_SETUP_VALIDATION": "true"}):
            self.refused("SETUP_REQUIRED")
        own = self.validated()                                               # no venue/device: this player only
        self.assertEqual(self.bowl(validation_id=own).status_code, 202)
        self.refused("SETUP_MISMATCH", validation_id=own, player_id="p2")
        with mock.patch.object(self.manager, "_ensure_worker"):
            waiting = self.app_upload({"player_id": "p4"}).json()["validation_id"]
        self.refused("SETUP_NOT_COMPLETED", validation_id=waiting, player_id="p4")
        failed = "e" * 32
        self.manager._interrupted({"validation_id": failed, "player_id": "p1", "test_video": {}})
        self.refused("SETUP_FAILED", validation_id=failed)

    def test_speed_result_flags_what_must_not_be_published(self):
        self.with_app_key()
        self.quiet_speed_api()
        confirmed, unconfirmed = "main bowler box top at highest point", "first ball detection (no bowler data)"
        cases = [("MEASURED", 112.0, confirmed, []),
                 ("MEASURED", 55.2, unconfirmed, ["BOWLER_RELEASE_NOT_CONFIRMED"]),     # e.g. a hand throw
                 ("NOT_MEASURED", None, confirmed, ["NOT_MEASURED"])]
        for status, speed, method, blockers in cases:
            request_id = self.bowl().json()["request_id"]
            res = {"status": status, "release_speed_kmh": speed, "reconstruction": {"release": {"method": method}}}
            with mock.patch.object(app_api, "_run_pipeline", lambda *args: res):
                app_api._process(request_id)
            result = self.client.get(f"/api/app/result/{request_id}", headers=self.KEY).json()
            self.assertEqual((result["publishable"], result["publish_blockers"]), (not blockers, blockers))
            self.assertEqual((result["speed_type"], result["speed"]["release_kmh"]), (status, speed))

        old = app_api._load_job(request_id)                    # a result saved before this field existed
        del old["publish_blockers"]
        app_api._save_job(old)
        result = self.client.get(f"/api/app/result/{request_id}", headers=self.KEY).json()
        self.assertNotIn("publishable", result)


if __name__ == "__main__":
    unittest.main()
