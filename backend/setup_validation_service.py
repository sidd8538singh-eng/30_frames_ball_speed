"""
Camera Setup Validation.

Analyses one dedicated setup test video and answers "is this camera placement and recording
environment suitable for speed measurement?". It is independent of speed analysis: nothing in the
speed pipeline imports this module, and this module never runs the speed pipeline.

Reused as-is: the stump weights and v5's wicket detection, wicket consensus, near-end crease
detection, timestamps and calibration (the same calibration a bowling video goes through).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import queue
import re
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import cv2
import numpy as np
import yaml

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CBS_DIR = os.path.join(ROOT_DIR, "cricket_ball_speed")
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
for _p in (ROOT_DIR, CBS_DIR, BACKEND_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import v5  # noqa: E402
import v5_adapter  # noqa: E402
from calibration.drs_line import DRSLineValidator  # noqa: E402
import setup_validation_vision as vision  # noqa: E402

try:
    from .storage_paths import SETUP_VALIDATION_DIR
except ImportError:
    from storage_paths import SETUP_VALIDATION_DIR

logger = logging.getLogger("ZootaDRS.SetupValidation")

CONFIG_DIR = os.path.join(CBS_DIR, "config")
CHECK_LABELS = {
    "near_wicket": "Near wicket - 3 stumps + 2 bails",
    "far_wicket": "Far wicket - 3 stumps + 2 bails",
    "near_crease": "Near popping crease",
    "far_crease": "Far popping crease",
    "middle_stump_alignment": "Middle stump alignment",
    "camera_alignment": "Camera alignment",
    "camera_stability": "Camera stability",
    "video_quality": "Focus, exposure and FPS",
    "metric_calibration": "Metric calibration",
    "continuous_verification": "Continuous verification",
}
_STABILITY_LONG_SIDE = 960
_MAX_SAMPLES = 48
_PASS_BGR, _FAIL_BGR, _AXIS_BGR, _DRS_BGR = (140, 230, 90), (60, 60, 235), (170, 255, 170), (230, 200, 0)


class ValidationTimeout(RuntimeError):
    pass


def load_config() -> Dict[str, Any]:
    def read(name: str) -> Dict[str, Any]:
        with open(os.path.join(CONFIG_DIR, name), "r", encoding="utf-8") as fh:
            return yaml.safe_load(fh) or {}

    cfg = read("setup_validation.yaml")
    cfg["video"] = read("settings.yaml")["video"]
    cfg["camera_mounting"] = read("camera_config.yaml")["camera_mounting"]
    return cfg


def _check(passed: bool, reason: str, **details: Any) -> Dict[str, Any]:
    return {"status": "PASS" if passed else "FAIL", "reason": reason, "details": details}


def decide(checks: Dict[str, Any]) -> List[str]:
    """Failure reasons. Empty only when EVERY mandatory check is present and passed."""
    reasons = []
    for key, label in CHECK_LABELS.items():
        entry = checks.get(key) or {}
        if entry.get("status") != "PASS":
            reasons.append(f"{label}: {entry.get('reason') or 'could not be verified'}")
    return reasons


class _CachedStumpModel:
    """Runs the stump model once per frame object, so detection and calibration share the result."""

    def __init__(self, model: Any):
        self._model, self._cache = model, {}
        self.names = getattr(model, "names", {})

    def predict(self, frame, **kwargs):
        key = id(frame)
        if key not in self._cache:
            self._cache[key] = (frame, self._model.predict(frame, **kwargs))
        return self._cache[key][1]


# ----------------------------------------------------------------------------
# Decoding
# ----------------------------------------------------------------------------
def _decode(path: str, cfg: Dict[str, Any], deadline: float) -> Dict[str, Any]:
    """One sequential pass: sampled frames, timestamps and camera-motion measurements."""
    probe = v5_adapter.validate_input_video(path)          # raises for unreadable / unsupported files
    rotate = None
    if probe["needs_orientation_normalization"]:
        rotate = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180,
                  270: cv2.ROTATE_90_COUNTERCLOCKWISE}.get(probe["rotation_deg"])
    fps_hint = float(probe["fps"])
    v_cfg, ver = cfg["video"], cfg["verification"]
    stride = max(2, int(v_cfg["optical_flow_sample_stride"]))
    last_index = int(round(ver["max_analysed_seconds"] * fps_hint))
    step = max(1, int(round(ver["sample_interval_s"] * fps_hint)), int(math.ceil(last_index / _MAX_SAMPLES)))

    cap = cv2.VideoCapture(path)
    container_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    samples: List[Dict[str, Any]] = []
    motion: List[Dict[str, Any]] = []
    stamps: List[float] = []
    reference = previous = None
    index = 0
    try:
        while cap.grab():
            if time.monotonic() > deadline:
                raise ValidationTimeout("validation timed out while decoding the video")
            stamps.append(cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0)
            wanted_sample = index <= last_index and index % step == 0
            wanted_motion = index <= last_index and index % stride in (0, stride - 1)
            if wanted_sample or wanted_motion:
                ok, frame = cap.retrieve()
                if not ok or frame is None:
                    break
                if rotate is not None:
                    frame = cv2.rotate(frame, rotate)
                if wanted_sample:
                    samples.append({"index": index, "frame": frame})
                if wanted_motion:
                    grey = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                    k = max(1.0, max(grey.shape) / _STABILITY_LONG_SIDE)
                    small = cv2.resize(grey, None, fx=1 / k, fy=1 / k, interpolation=cv2.INTER_AREA)
                    if reference is None:
                        reference = small
                    elif index % stride == 0 and previous is not None:
                        args = (int(v_cfg["optical_flow_points"]), int(cfg["stability"]["min_inliers"]))
                        motion.append({"index": index, "scale_to_raw": k,
                                       "step": vision.global_motion(previous, small, *args),
                                       "drift": vision.global_motion(reference, small, *args)})
                    previous = small
            index += 1
    finally:
        cap.release()
    if index < 2 or not samples:
        raise ValueError("the video has fewer than 2 decodable frames")

    fps, times, source, warnings = v5.resolve_timing(fps_hint, index, v5.get_timestamps(path, index),
                                                     np.asarray(stamps))
    h, w = samples[0]["frame"].shape[:2]
    for s in samples:
        s["t"] = float(times[s["index"]])
    for m in motion:
        m["t"] = float(times[m["index"]])
    intervals = np.diff(times)
    median_dt = float(np.median(intervals))
    return {
        "samples": samples, "motion": motion, "width": w, "height": h, "declared_fps": fps_hint,
        "fps": 1.0 / median_dt, "timing_source": source, "timing_warnings": warnings,
        "irregular_fraction": float(np.mean(intervals > 1.8 * median_dt)),
        "duration": float(times[-1] - times[0] + median_dt),
        "analysed_end": float(times[min(last_index, index - 1)] + median_dt),
        "frames": index, "container_frames": container_frames,
    }


# ----------------------------------------------------------------------------
# Wickets
# ----------------------------------------------------------------------------
def _locate_wickets(frames: List[np.ndarray], model: Any, cfg: Dict[str, Any]) -> Dict[str, Any]:
    h, w = frames[0].shape[:2]
    scale = v5.resolution_scale(w, h)
    groups = [v5.group_wicket_boxes(v5._stump_boxes(f, model)) for f in frames]
    pairs = [v5.split_near_far(g) for g in groups]
    consensus = v5.aggregate_wickets([p for p in pairs if p], len(frames), scale)

    refs: Dict[str, Any] = {"near": None, "far": None}
    if consensus.ok:
        refs = {"near": consensus.near, "far": consensus.far}
    else:
        seen: Dict[str, List[Any]] = {"near": [], "far": []}
        for group, pair in zip(groups, pairs):
            if pair:
                seen["near"].append(pair[0])
                seen["far"].append(pair[1])
            elif len(group) == 1:
                # same single-wicket rule as AutomaticStumpDetector
                seen["near" if group[0].base > 0.48 * h else "far"].append(group[0])
        for end, boxes in seen.items():
            if len(boxes) >= max(3, 0.2 * len(frames)):
                med = lambda a: float(np.median([getattr(b, a) for b in boxes]))
                refs[end] = v5.WicketBox(med("x1"), med("x2"), med("base"), med("height"), med("conf"))

    result: Dict[str, Any] = {"consensus_reason": consensus.reason}
    for end, ref in refs.items():
        matched: List[Optional[Any]] = [None] * len(frames)
        if ref is not None:
            tol = max(v5.WICKET_CENTER_TOL_FRAC * ref.height, 4.0 * scale)
            for i, group in enumerate(groups):
                near_ref = [b for b in group
                            if math.hypot(b.center[0] - ref.center[0], b.center[1] - ref.center[1]) <= tol
                            and abs(b.height / ref.height - 1.0) <= 0.25]
                if near_ref:
                    matched[i] = max(near_ref, key=lambda b: b.conf)
        result[end] = {"ref": ref, "matched": matched,
                       "fraction": sum(m is not None for m in matched) / len(frames)}
    return result


def _wicket_check(end: str, info: Dict[str, Any], frames: List[np.ndarray], cfg: Dict[str, Any]
                  ) -> Dict[str, Any]:
    w_cfg = cfg["wickets"]
    ref, fraction = info["ref"], info["fraction"]
    info.update(stumps=0, bails=0, bail_flags=[False, False], stump_x=[], stump_top_x=[])
    name = f"{end} wicket"
    if ref is None:
        return _check(False, f"{name} was not detected", detection_fraction=0.0, stumps=0, bails=0)
    base = {"detection_fraction": round(fraction, 3), "height_px": round(ref.height, 1),
            "box": [round(ref.x1, 1), round(ref.base - ref.height, 1), round(ref.x2, 1), round(ref.base, 1)]}
    if fraction < w_cfg["min_detection_fraction"]:
        return _check(False, f"{name} detected in only {100 * fraction:.0f}% of frames (need "
                             f"{100 * w_cfg['min_detection_fraction']:.0f}%): it is hidden or unclear",
                      stumps=0, bails=0, **base)
    if ref.height < w_cfg["min_height_px_stumps"]:
        return _check(False, f"{name} is only {ref.height:.0f} px tall: too small to count stumps "
                             f"(need {w_cfg['min_height_px_stumps']} px). Use a higher resolution or zoom",
                      stumps=0, bails=0, **base)

    usable = [i for i, m in enumerate(info["matched"]) if m is not None]
    picks = sorted({usable[int(i)] for i in np.linspace(0, len(usable) - 1,
                                                       min(len(usable), w_cfg["component_frames"]))})
    results = [vision.analyze_wicket(frames[i], info["matched"][i]) for i in picks]
    need = w_cfg["component_vote_fraction"] * len(results)
    three = [r for r in results if r["stumps"] == 3]
    if len(three) >= need:
        info["stumps"] = 3
        for key in ("stump_x", "stump_top_x"):
            info[key] = [float(np.median([r[key][k] for r in three])) for k in range(3)]
    else:
        counts = [min(r["stumps"], 2) for r in results]
        info["stumps"] = int(np.median(counts))
    if ref.height >= w_cfg["min_height_px_bails"] and info["stumps"] == 3:
        info["bail_flags"] = [sum(bool(r["bails"][k]) for r in three) >= need for k in range(2)]
    info["bails"] = sum(info["bail_flags"])
    base.update(stumps=info["stumps"], bails=info["bails"], frames_checked=len(results))

    problems = []
    if info["stumps"] < 3:
        problems.append(f"only {info['stumps']} of 3 stumps verified")
    if ref.height < w_cfg["min_height_px_bails"]:
        problems.append(f"bails cannot be verified: wicket is {ref.height:.0f} px tall "
                        f"(need {w_cfg['min_height_px_bails']} px). Use a higher resolution or zoom")
    elif info["stumps"] == 3 and info["bails"] < 2:
        problems.append(f"only {info['bails']} of 2 bails verified")
    if problems:
        return _check(False, f"{name}: " + "; ".join(problems), **base)
    return _check(True, "3 stumps and 2 bails verified", **base)


# ----------------------------------------------------------------------------
# Creases
# ----------------------------------------------------------------------------
def _near_crease(bg: np.ndarray, wickets: Dict[str, Any], cal: Any, cfg: Dict[str, Any]):
    near, far = wickets["near"]["ref"], wickets["far"]["ref"]
    if near is None:
        return _check(False, "cannot be located because the near wicket was not detected"), None
    h, w = bg.shape[:2]
    det = v5.detect_creases(bg, near, far or v5.WicketBox(0, 0, 0, 0, 0), v5.resolution_scale(w, h))
    chosen = None
    solved = cal.landmark_set.lines.get("popping_crease") if cal.landmark_set else None
    if solved is not None:
        chosen = next((ln for ln in det.popping if abs(ln.m - solved[0]) < 1e-6 and abs(ln.c - solved[1]) < 1e-3),
                      None)
    if chosen is None and det.popping:
        chosen = det.popping[0]
    if chosen is None:
        return _check(False, det.reason or "popping crease not found"), None
    uc = near.center[0]
    line = {"m": chosen.m, "c": chosen.c, "u0": chosen.span[0], "u1": chosen.span[1]}
    details = {"coverage": round(chosen.coverage, 3), "image_y": round(chosen.v_at(uc), 1)}
    if cal.homography is None:
        return _check(False, "a white line was found, but its position cannot be confirmed without a valid "
                             "calibration", **details), line
    ground = cal.homography.image_to_ground(uc, chosen.v_at(uc))
    target = v5.POPPING_CREASE_Z_M
    if not ground or abs(ground[1] - target) > cfg["creases"]["near_position_tolerance_m"]:
        where = f"{ground[1]:.2f} m" if ground else "an unknown distance"
        return _check(False, f"the line found maps to {where} from the near wicket, not {target:.2f} m",
                      **details), line
    details["distance_from_near_wicket_m"] = round(float(ground[1]), 2)
    return _check(True, f"visible, {ground[1]:.2f} m in front of the near wicket", **details), line


def _far_crease(bg: np.ndarray, wickets: Dict[str, Any], cal: Any, cfg: Dict[str, Any]):
    far = wickets["far"]["ref"]
    if far is None:
        return _check(False, "cannot be located because the far wicket was not detected"), None
    if cal.homography is None:
        return _check(False, "its position cannot be verified without a valid calibration"), None
    uc = far.center[0]
    target = v5.PITCH_LENGTH_M - v5.POPPING_CREASE_Z_M
    p_pop = cal.homography.ground_to_image(0.0, target)
    p_bowl = cal.homography.ground_to_image(0.0, v5.PITCH_LENGTH_M)
    if not p_pop or not p_bowl:
        return _check(False, "the far end could not be projected into the image"), None
    separation = p_pop[1] - p_bowl[1]
    if separation < 3.0:
        return _check(False, f"the far creases are only {separation:.1f} px apart: too small to tell them "
                             "apart. Raise the camera or use a higher resolution"), None

    c_cfg = cfg["creases"]
    lines = vision.find_far_lines(bg, far)
    strong = [ln for ln in lines if ln["coverage"] >= c_cfg["min_coverage"]
              and ln["span_sets"] >= c_cfg["min_span_set_widths"]]

    # The wicket box base can sit a few pixels below the true stump foot, so the popping crease is
    # identified relative to the bowling crease through the stumps, using the SPACING the calibration
    # predicts. "dv" is the offset from the box base in units of that spacing (positive = nearer).
    def dv(line):
        return (line["c"] - far.base) / separation

    through_stumps = [ln for ln in strong if -0.9 <= dv(ln) <= 0.35]
    candidates = []
    for lower in strong:
        if dv(lower) < -0.15:
            continue
        for upper in through_stumps:
            ratio = (lower["c"] - upper["c"]) / separation
            if 0.55 <= ratio <= 1.5:
                candidates.append((lower["coverage"] * lower["span_sets"], ratio, lower))
    if not candidates and not through_stumps:               # bowling crease unpainted at the far end
        candidates = [(ln["coverage"] * ln["span_sets"], dv(ln), ln) for ln in strong if 0.7 <= dv(ln) <= 1.5]
    if not candidates:
        return _check(False, "no reliable popping crease line found in front of the far wicket",
                      lines_found=len(lines), expected_spacing_px=round(float(separation), 1)), None
    _, ratio, ln = max(candidates, key=lambda item: item[0])
    distance = float(ratio * v5.POPPING_CREASE_Z_M)
    line = {"m": ln["m"], "c": ln["c"] - ln["m"] * uc, "u0": ln["u0"], "u1": ln["u1"]}
    return _check(True, f"visible, about {distance:.1f} m in front of the far bowling crease",
                  coverage=round(ln["coverage"], 3), image_y=round(ln["c"], 1),
                  expected_spacing_px=round(float(separation), 1),
                  distance_from_far_wicket_m=round(distance, 2)), line


# ----------------------------------------------------------------------------
# Alignment, stability, quality, calibration
# ----------------------------------------------------------------------------
def _axis_tilt(near_pt, far_pt) -> float:
    return math.degrees(math.atan2(abs(far_pt[0] - near_pt[0]), near_pt[1] - far_pt[1]))


def _alignment_check(wickets: Dict[str, Any], width: int, cfg: Dict[str, Any]):
    near, far = wickets["near"], wickets["far"]
    if near["stumps"] != 3 or far["stumps"] != 3:
        return _check(False, "the middle stump cannot be identified: 3 stumps must be visible at both ends"), None
    a_cfg = cfg["alignment"]
    axis = [(near["stump_x"][1], near["ref"].base), (far["stump_x"][1], far["ref"].base)]
    tilt = _axis_tilt(*axis)
    offsets = [abs(p[0] - width / 2.0) / width for p in axis]
    details = {"axis_tilt_deg": round(tilt, 2), "near_offset_frac": round(offsets[0], 3),
               "far_offset_frac": round(offsets[1], 3)}
    if axis[1][1] >= axis[0][1]:
        return _check(False, "the far wicket is not above the near wicket in the picture", **details), axis
    if tilt > a_cfg["max_axis_tilt_deg"]:
        return _check(False, f"middle stumps are misaligned: the axis is tilted {tilt:.1f} deg (limit "
                             f"{a_cfg['max_axis_tilt_deg']:.0f}). Stand the camera behind the middle stump",
                      **details), axis
    if max(offsets) > a_cfg["max_centre_offset_frac"]:
        return _check(False, "middle stumps are too far from the centre of the picture: aim the camera down "
                             "the pitch", **details), axis
    return _check(True, f"middle stumps aligned, axis tilt {tilt:.1f} deg", **details), axis


def _camera_pose(cal: Any) -> Optional[Dict[str, float]]:
    if cal.camera is not None:
        c = cal.camera.center
        return {"height_m": float(c[1]), "behind_near_wicket_m": float(-c[2]), "lateral_offset_m": float(c[0])}
    if "camera_height_m" in cal.checks:
        return {"height_m": cal.checks["camera_height_m"],
                "behind_near_wicket_m": cal.checks["camera_behind_near_wicket_m"],
                "lateral_offset_m": cal.checks["camera_lateral_offset_m"]}
    return None


def _camera_alignment_check(wickets, crease_checks, cal, drs, width, height, cfg):
    problems = []
    margin = cfg["wickets"]["edge_margin_frac"]
    for end in ("near", "far"):
        info = wickets[end]
        ref = info["ref"]
        if ref is None or info["fraction"] < cfg["wickets"]["min_detection_fraction"]:
            problems.append(f"{end} wicket is not clearly visible")
        elif not (ref.x1 > margin * width and ref.x2 < (1 - margin) * width
                  and ref.base - ref.height > margin * height and ref.base < (1 - margin) * height):
            problems.append(f"{end} wicket is cut off at the edge of the picture")
    for end, check in crease_checks.items():
        if check["status"] != "PASS":
            problems.append(f"{end} popping crease is not verified")
    if drs is None or not drs.is_valid:
        problems.append("the pitch direction cannot be established from the two wickets")
    pose = _camera_pose(cal)
    details: Dict[str, Any] = {}
    if pose is None:
        problems.append("the camera position could not be determined, so the viewing angle cannot be judged")
    else:
        details = {k: round(v, 2) for k, v in pose.items()}
        m = cfg["camera_mounting"]
        if not m["camera_height_min_m"] <= pose["height_m"] <= m["camera_height_max_m"]:
            problems.append(f"camera height {pose['height_m']:.2f} m is outside "
                            f"{m['camera_height_min_m']}-{m['camera_height_max_m']} m")
        if not m["camera_distance_behind_min_m"] <= pose["behind_near_wicket_m"] <= m["camera_distance_behind_max_m"]:
            problems.append(f"camera is {pose['behind_near_wicket_m']:.2f} m behind the near wicket, outside "
                            f"{m['camera_distance_behind_min_m']}-{m['camera_distance_behind_max_m']} m")
        if abs(pose["lateral_offset_m"]) > cfg["alignment"]["max_camera_lateral_offset_m"]:
            problems.append(f"camera is {abs(pose['lateral_offset_m']):.2f} m to the side of the stump line "
                            f"(limit {cfg['alignment']['max_camera_lateral_offset_m']} m)")
    if problems:
        return _check(False, "; ".join(problems), **details)
    return _check(True, f"camera {details['height_m']} m high, {details['behind_near_wicket_m']} m behind the "
                        "near wicket; full pitch geometry visible", **details)


def _motion_limits(cfg: Dict[str, Any], scale: float) -> Dict[str, float]:
    return {"step": float(cfg["video"]["max_camera_displacement_px"]) * scale,
            "drift": float(cfg["stability"]["max_drift_px"]) * scale,
            "rotation": float(cfg["stability"]["max_rotation_deg"]),
            "scale": float(cfg["stability"]["max_scale_change"])}


def _motion_problem(m: Dict[str, Any], limits: Dict[str, float]) -> Optional[str]:
    if m["step"] is None or m["drift"] is None:
        return "unmeasurable"
    k = m["scale_to_raw"]
    if m["step"][0] * k > limits["step"]:
        return "vibration"
    if m["drift"][0] * k > limits["drift"]:
        return "movement"
    if m["drift"][1] > limits["rotation"]:
        return "rotation"
    if m["drift"][2] > limits["scale"]:
        return "zoom"
    return None


def _stability_check(motion, scale, cfg):
    if not motion:
        return _check(False, "the video is too short to measure camera movement")
    limits = _motion_limits(cfg, scale)
    problems = [_motion_problem(m, limits) for m in motion]
    measured = [m for m in motion if m["step"] is not None and m["drift"] is not None]
    unmeasured = 1.0 - len(measured) / len(motion)
    details: Dict[str, Any] = {"measurements": len(motion), "unmeasured_fraction": round(unmeasured, 3)}
    if measured:
        details.update(
            max_frame_to_frame_px=round(max(m["step"][0] * m["scale_to_raw"] for m in measured), 2),
            max_drift_px=round(max(m["drift"][0] * m["scale_to_raw"] for m in measured), 2),
            max_rotation_deg=round(max(m["drift"][1] for m in measured), 3),
            limit_frame_to_frame_px=round(limits["step"], 2), limit_drift_px=round(limits["drift"], 2))
    if unmeasured > 0.1:
        return _check(False, "camera movement could not be measured: the background has too little detail "
                             "or the picture changes completely", **details)
    texts = {"vibration": f"camera vibration: {details.get('max_frame_to_frame_px')} px between frames "
                          f"(limit {limits['step']:.1f})",
             "movement": f"camera moved {details.get('max_drift_px')} px from its starting position "
                         f"(limit {limits['drift']:.1f})",
             "rotation": f"camera rotated {details.get('max_rotation_deg')} deg",
             "zoom": "the framing or zoom changed during the video"}
    found = [texts[p] for p in texts if p in problems]
    if found:
        return _check(False, "; ".join(found), **details)
    return _check(True, f"stable: largest movement {details['max_drift_px']} px", **details)


def _quality_check(video: Dict[str, Any], wickets: Dict[str, Any], cfg: Dict[str, Any]):
    q = cfg["quality"]
    w, h = video["width"], video["height"]
    far = wickets["far"]["ref"]
    top = int(max(0.0, far.base - 1.5 * far.height)) if far else int(0.35 * h)
    top = min(top, int(0.7 * h))
    blur, luma, high, low = [], [], [], []
    for s in video["samples"]:
        grey = cv2.cvtColor(s["frame"][top:, int(0.1 * w):int(0.9 * w)], cv2.COLOR_BGR2GRAY)
        blur.append(vision.blur_metric(grey))
        luma.append(float(grey.mean()))
        high.append(float(np.mean(grey >= 250)))
        low.append(float(np.mean(grey <= 5)))
    blurry = float(np.mean(np.asarray(blur) > q["max_blur_metric"]))
    details = {"resolution": f"{w}x{h}", "actual_fps": round(video["fps"], 2),
               "declared_fps": round(video["declared_fps"], 2), "timing_source": video["timing_source"],
               "irregular_frame_fraction": round(video["irregular_fraction"], 4),
               "blur_metric": round(float(np.median(blur)), 3), "blurry_frame_fraction": round(blurry, 3),
               "mean_brightness": round(float(np.median(luma)), 1),
               "clipped_white_fraction": round(float(np.median(high)), 3),
               "clipped_black_fraction": round(float(np.median(low)), 3)}
    problems = []
    if max(w, h) < q["min_long_side_px"] or min(w, h) < q["min_short_side_px"]:
        problems.append(f"resolution {w}x{h} is below {q['min_long_side_px']}x{q['min_short_side_px']}")
    min_fps = float(cfg["video"]["min_fps"])
    if video["timing_source"] == "assumed":
        problems.append("the real frame rate cannot be verified: the file has no usable frame timestamps")
    elif video["fps"] < min_fps - q["fps_tolerance"]:
        problems.append(f"measured frame rate {video['fps']:.1f} FPS is below {min_fps:.0f} FPS")
    if video["irregular_fraction"] > q["max_irregular_frame_fraction"]:
        problems.append(f"irregular frame timing: {100 * video['irregular_fraction']:.1f}% of frames are "
                        "late or dropped")
    if video["container_frames"] > 0 and video["frames"] < 0.9 * video["container_frames"]:
        problems.append(f"decoding stopped early ({video['frames']} of {video['container_frames']} frames)")
    if details["blur_metric"] > q["max_blur_metric"]:
        problems.append(f"picture is out of focus or blurred (blur {details['blur_metric']}, limit "
                        f"{q['max_blur_metric']})")
    elif blurry > q["max_blurry_frame_fraction"]:
        problems.append(f"motion blur in {100 * blurry:.0f}% of frames")
    if details["mean_brightness"] < q["min_mean_luma"] or details["clipped_black_fraction"] > q["max_clipped_low_fraction"]:
        problems.append(f"under-exposed: too dark (mean brightness {details['mean_brightness']})")
    if details["mean_brightness"] > q["max_mean_luma"] or details["clipped_white_fraction"] > q["max_clipped_high_fraction"]:
        problems.append(f"over-exposed: {100 * details['clipped_white_fraction']:.0f}% of the pitch area is "
                        "pure white")
    if problems:
        return _check(False, "; ".join(problems), **details)
    return _check(True, f"{w}x{h} at {video['fps']:.1f} FPS, sharp and well exposed", **details)


def _calibration_check(cal: Any, drs: Any, width: int, height: int):
    limit = v5.MAX_REPROJ_RMS_PX * v5.resolution_scale(width, height)
    pose = _camera_pose(cal) or {}
    info = {
        "status": cal.status,
        "method": cal.landmark_set.source if cal.landmark_set else None,
        "pitch_length_m": v5.PITCH_LENGTH_M,
        "reprojection_rms_px": None if cal.reprojection_rms_px is None else round(cal.reprojection_rms_px, 2),
        "reprojection_limit_px": round(limit, 2),
        "intrinsics": cal.camera.source if cal.camera is not None else None,
        "focal_length_px": round(float(cal.camera.focal), 1) if cal.camera is not None else None,
        "drs_line_valid": bool(drs is not None and drs.is_valid),
        "camera_position": {k: round(v, 2) for k, v in pose.items()},
        "warnings": list(cal.warnings),
    }
    if cal.status != "valid" or cal.camera is None:
        reason = "; ".join(cal.reasons or cal.warnings) or "calibration did not produce a usable camera model"
        return _check(False, reason, **info), info
    if drs is None or not drs.is_valid:
        return _check(False, "the DRS reference line between the wickets is not valid", **info), info
    if cal.reprojection_rms_px is None or cal.reprojection_rms_px > limit:
        return _check(False, f"reprojection error {cal.reprojection_rms_px} px exceeds {limit:.1f} px", **info), info
    note = "" if cal.camera.source == "calibrated_file" else " (focal length estimated from the scene)"
    return _check(True, f"calibrated, reprojection error {cal.reprojection_rms_px:.2f} px{note}", **info), info


# ----------------------------------------------------------------------------
# Continuous verification
# ----------------------------------------------------------------------------
def _continuity_check(video, wickets, lines, checks, cfg):
    ver = cfg["verification"]
    required = float(ver["required_seconds"])
    samples = video["samples"]
    h, w = samples[0]["frame"].shape[:2]
    limits = _motion_limits(cfg, v5.resolution_scale(w, h))
    background = video["background"]

    crease_ref = {}
    for end in ("near", "far"):
        line, box = lines[end], wickets[end]["ref"]
        if line is None or checks[f"{end}_crease"]["status"] != "PASS":
            crease_ref[end] = None
            continue
        skip = (box.x1, box.x2)
        crease_ref[end] = (line, box, skip, vision.line_support(background, line["m"], line["c"], line["u0"],
                                                                line["u1"], box.width, skip))

    passed, failures = [], {}
    previous_t = -1.0
    for i, s in enumerate(samples):
        bad = []
        near, far = wickets["near"]["matched"][i], wickets["far"]["matched"][i]
        if near is None:
            bad.append("near wicket not detected")
        if far is None:
            bad.append("far wicket not detected")
        for end in ("near", "far"):
            if crease_ref[end] is None:
                bad.append(f"{end} crease not verified")
                continue
            line, box, skip, support = crease_ref[end]
            now = vision.line_support(s["frame"], line["m"], line["c"], line["u0"], line["u1"], box.width, skip)
            if support <= 0 or now < cfg["creases"]["per_frame_support_ratio"] * support:
                bad.append(f"{end} crease hidden")
        if (checks["middle_stump_alignment"]["status"] != "PASS" or near is None or far is None
                or _axis_tilt(near.center, far.center) > cfg["alignment"]["max_axis_tilt_deg"]):
            bad.append("middle stump alignment not valid")
        window = [m for m in video["motion"] if previous_t < m["t"] <= s["t"]]
        if any(_motion_problem(m, limits) for m in window):
            bad.append("camera not stable")
        if checks["metric_calibration"]["status"] != "PASS":
            bad.append("pitch geometry not calibrated")
        previous_t = s["t"]
        passed.append(not bad)
        for reason in bad:
            failures[reason] = failures.get(reason, 0) + 1

    best, start = 0.0, None
    for i, ok in enumerate(passed):
        if not ok:
            start = None
            continue
        start = i if start is None else start
        end_t = samples[i]["t"]
        if i == len(samples) - 1:                      # the last sample covers the rest of the video
            end_t = min(video["analysed_end"], end_t + ver["sample_interval_s"] * 1.5)
        best = max(best, end_t - samples[start]["t"])
    details = {"duration_seconds": round(min(best, required), 2), "longest_run_seconds": round(best, 2),
               "required_seconds": required, "frames_checked": len(samples),
               "frames_passed": int(sum(passed))}
    if video["duration"] < required - 0.05:
        return _check(False, f"the test video is only {video['duration']:.1f} s long; at least {required:.0f} s "
                             "are required", **details)
    if best >= required - 0.05:
        return _check(True, f"all conditions held continuously for {required:.1f} s", **details)
    top = ", ".join(r for r, _ in sorted(failures.items(), key=lambda kv: -kv[1])[:3])
    return _check(False, f"conditions held for only {best:.1f} of {required:.1f} s" + (f" ({top})" if top else ""),
                  **details)


# ----------------------------------------------------------------------------
# Diagnostic preview (drawn on a real frame of the test video, from the measured results)
# ----------------------------------------------------------------------------
def _label(img, text, org, color, size):
    x, y = int(org[0]), int(org[1])
    thick = max(1, int(round(2 * size)))
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, size, thick)
    x = max(2, min(x, img.shape[1] - tw - 2))
    y = max(th + 4, min(y, img.shape[0] - 6))
    cv2.rectangle(img, (x - 3, y - th - 5), (x + tw + 3, y + 6), (20, 30, 20), -1)
    cv2.putText(img, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, size, color, thick, cv2.LINE_AA)


def _dashed(img, p0, p1, color, thick, dash):
    p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
    length = float(np.linalg.norm(p1 - p0))
    if length < 1:
        return
    direction = (p1 - p0) / length
    for d in np.arange(0, length, 2 * dash):
        a, b = p0 + direction * d, p0 + direction * min(length, d + dash)
        cv2.line(img, (int(a[0]), int(a[1])), (int(b[0]), int(b[1])), color, thick, cv2.LINE_AA)


def _render_preview(video, wickets, lines, axis, drs, checks, cal, path):
    samples = video["samples"]
    score = [sum(wickets[e]["matched"][i] is not None for e in ("near", "far")) for i in range(len(samples))]
    best = [i for i, s in enumerate(score) if s == max(score)]
    frame = samples[best[len(best) // 2]]["frame"]
    k = min(1.0, 1600.0 / max(frame.shape[:2]))
    img = cv2.resize(frame, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    h, w = img.shape[:2]
    unit = max(h, w) / 1600.0
    thick, text = max(1, int(round(3 * unit))), 0.7 * unit

    def pt(p):
        return int(round(p[0] * k)), int(round(p[1] * k))

    for end in ("near", "far"):
        line, ok = lines[end], checks[f"{end}_crease"]["status"] == "PASS"
        color = _PASS_BGR if ok else _FAIL_BGR
        name = f"{end.upper()} POPPING CREASE {'OK' if ok else 'FAIL'}"
        if line is not None:
            a, b = (line["u0"], line["m"] * line["u0"] + line["c"]), (line["u1"], line["m"] * line["u1"] + line["c"])
            cv2.line(img, pt(a), pt(b), color, thick, cv2.LINE_AA)
            _label(img, name, (a[0] * k, a[1] * k + 28 * unit), color, text)
        elif cal.homography is not None:                  # show where it was expected
            z = v5.POPPING_CREASE_Z_M if end == "near" else v5.PITCH_LENGTH_M - v5.POPPING_CREASE_Z_M
            a, b = cal.homography.ground_to_image(-1.3, z), cal.homography.ground_to_image(1.3, z)
            if a and b:
                _dashed(img, pt(a), pt(b), color, thick, 14 * unit)
                _label(img, f"{name} (expected here)", (a[0] * k, a[1] * k + 28 * unit), color, text)

    if axis is not None:
        a, b = np.asarray(axis[0], float), np.asarray(axis[1], float)
        _dashed(img, pt(a - 0.12 * (b - a)), pt(b + 0.12 * (b - a)), _AXIS_BGR, thick, 18 * unit)
        ok = checks["middle_stump_alignment"]["status"] == "PASS"
        mid = (a + b) / 2.0
        _label(img, "MIDDLE STUMP AXIS" + (" ALIGNED" if ok else " NOT ALIGNED"),
               (mid[0] * k + 14 * unit, mid[1] * k), _AXIS_BGR if ok else _FAIL_BGR, text)
    if drs is not None:
        cv2.line(img, pt(drs.near_point), pt(drs.far_point), _DRS_BGR, max(1, thick // 2), cv2.LINE_AA)
        mid = (np.asarray(drs.near_point) + np.asarray(drs.far_point)) / 2.0
        _label(img, f"DRS LINE 20.12 m{'' if drs.is_valid else ' (invalid)'}",
               (mid[0] * k + 14 * unit, mid[1] * k + 34 * unit), _DRS_BGR, text)

    insets = []
    for end in ("near", "far"):
        info, ref = wickets[end], wickets[end]["ref"]
        ok = checks[f"{end}_wicket"]["status"] == "PASS"
        color = _PASS_BGR if ok else _FAIL_BGR
        panel = np.full((int(520 * unit), w // 2, 3), (30, 45, 30), np.uint8)
        summary = f"{end.upper()}: {info['stumps']}/3 stumps, {info['bails']}/2 bails"
        if ref is None:
            summary = f"{end.upper()} WICKET NOT DETECTED"
        else:
            top = ref.base - ref.height
            cv2.rectangle(img, pt((ref.x1, top)), pt((ref.x2, ref.base)), color, thick)
            _label(img, f"{end.upper()} WICKET {info['stumps']}/3 + {info['bails']}/2",
                   (ref.x2 * k + 10 * unit, top * k + 20 * unit), color, text)
            # zoomed crop with one indicator per stump and per bail
            x0, x1 = int(max(0, ref.x1 - 0.5 * ref.width)), int(min(frame.shape[1], ref.x2 + 0.5 * ref.width))
            y0, y1 = int(max(0, top - 0.15 * ref.height)), int(min(frame.shape[0], ref.base + 0.08 * ref.height))
            crop = frame[y0:y1, x0:x1]
            if crop.size:
                z = min((panel.shape[0] - 50 * unit) / crop.shape[0], panel.shape[1] / crop.shape[1])
                big = cv2.resize(crop, None, fx=z, fy=z, interpolation=cv2.INTER_CUBIC)
                ox, oy = (panel.shape[1] - big.shape[1]) // 2, panel.shape[0] - big.shape[0]
                panel[oy:, ox:ox + big.shape[1]] = big[:panel.shape[0] - oy]

                def zp(x, y):
                    return int(ox + (x - x0) * z), int(oy + (y - y0) * z)

                for sx, tx in zip(info["stump_x"], info["stump_top_x"]):
                    cv2.line(panel, zp(tx, top), zp(sx, ref.base), _PASS_BGR, max(1, thick // 2), cv2.LINE_AA)
                tops = info["stump_top_x"]
                gaps = ([(tops[0], tops[1]), (tops[1], tops[2])]
                        if len(tops) == 3 else
                        [(ref.x1, ref.center[0]), (ref.center[0], ref.x2)])
                for (a, b), found in zip(gaps, info["bail_flags"]):
                    c = _PASS_BGR if found else _FAIL_BGR
                    cv2.rectangle(panel, zp(a, top - 0.05 * ref.height), zp(b, top + 0.05 * ref.height), c, thick)
        _label(panel, summary, (10 * unit, 34 * unit), color, text)
        insets.append(panel)

    header = np.full((int(110 * unit), w, 3), (30, 45, 30), np.uint8)
    cal_ok = checks["metric_calibration"]["status"] == "PASS"
    pose = _camera_pose(cal)
    _label(header, "CALIBRATION " + ("VALID" if cal_ok else "FAILED") +
           (f"  reproj {cal.reprojection_rms_px:.2f}px" if cal.reprojection_rms_px is not None else ""),
           (14 * unit, 40 * unit), _PASS_BGR if cal_ok else _FAIL_BGR, text)
    _label(header, (f"camera {pose['height_m']:.2f}m high, {pose['behind_near_wicket_m']:.2f}m behind wicket"
                    if pose else "camera position unknown"), (14 * unit, 85 * unit), (235, 235, 235), text)
    strip = np.hstack(insets)
    strip = cv2.resize(strip, (w, strip.shape[0]))
    cv2.imwrite(path, np.vstack([header, img, strip]), [cv2.IMWRITE_JPEG_QUALITY, 88])


# ----------------------------------------------------------------------------
# Orchestration
# ----------------------------------------------------------------------------
def run_validation(video_path: str, stump_model: Any, *, pitch_model: Any = None,
                   intrinsics_path: Optional[str] = None, config: Optional[Dict[str, Any]] = None,
                   preview_path: Optional[str] = None,
                   progress: Optional[Callable[[float, str], None]] = None) -> Dict[str, Any]:
    """Runs every check. Never raises: anything that cannot be verified is reported as FAIL."""
    report_progress = progress or (lambda pct, stage: None)
    checks: Dict[str, Any] = {}
    out: Dict[str, Any] = {"test_video": {}, "checks": checks, "calibration": None, "preview_written": False,
                           "error": None}
    try:
        cfg = config or load_config()
        deadline = time.monotonic() + float(cfg["verification"]["timeout_seconds"])

        def stage(pct: float, text: str) -> None:
            if time.monotonic() > deadline:
                raise ValidationTimeout("validation timed out")
            report_progress(pct, text)

        stage(5, "Decoding the setup test video")
        video = _decode(video_path, cfg, deadline)
        width, height = video["width"], video["height"]
        quality = v5.video_quality(video["fps"])          # same 30 FPS rule as the upload screen
        out["test_video"] = {"fps": round(video["fps"], 2), "declared_fps": round(video["declared_fps"], 2),
                             "resolution": f"{width}x{height}", "duration_seconds": round(video["duration"], 2),
                             "frames": video["frames"], "timing_source": video["timing_source"],
                             "fps_warning": quality["fps_warning"],
                             "fps_warning_message": quality["fps_warning_message"]}
        frames = [s["frame"] for s in video["samples"]]

        stage(30, "Detecting both wickets")
        if stump_model is None:
            raise FileNotFoundError("the stump detection model is not available")
        model = _CachedStumpModel(stump_model)
        wickets = _locate_wickets(frames, model, cfg)

        stage(50, "Counting stumps and bails")
        for end in ("near", "far"):
            checks[f"{end}_wicket"] = _wicket_check(end, wickets[end], frames, cfg)

        stage(60, "Calibrating with the speed engine's calibration")
        cal_frames = frames[::max(1, len(frames) // v5.CALIB_MAX_SAMPLES)][:v5.CALIB_MAX_SAMPLES]
        cal = v5.calibrate(cal_frames, model, pitch_model, v5_adapter.resolve_intrinsics_path(intrinsics_path))
        background = cal.background
        video["background"] = background
        near, far = wickets["near"]["ref"], wickets["far"]["ref"]
        drs = None
        if near is not None and far is not None:
            drs = DRSLineValidator.validate(near.center, far.center, width, height, near.conf, far.conf)

        stage(75, "Checking the popping creases")
        lines: Dict[str, Any] = {}
        checks["near_crease"], lines["near"] = _near_crease(background, wickets, cal, cfg)
        checks["far_crease"], lines["far"] = _far_crease(background, wickets, cal, cfg)

        stage(82, "Checking alignment, stability and picture quality")
        checks["middle_stump_alignment"], axis = _alignment_check(wickets, width, cfg)
        checks["camera_alignment"] = _camera_alignment_check(
            wickets, {"near": checks["near_crease"], "far": checks["far_crease"]}, cal, drs, width, height, cfg)
        checks["camera_stability"] = _stability_check(video["motion"], v5.resolution_scale(width, height), cfg)
        checks["video_quality"] = _quality_check(video, wickets, cfg)
        checks["metric_calibration"], out["calibration"] = _calibration_check(cal, drs, width, height)
        out["calibration"]["drs_line"] = drs.to_dict() if drs else None

        stage(90, "Running continuous verification")
        checks["continuous_verification"] = _continuity_check(video, wickets, lines, checks, cfg)

        if preview_path:
            stage(96, "Drawing the diagnostic preview")
            try:
                _render_preview(video, wickets, lines, axis, drs, checks, cal, preview_path)
                out["preview_written"] = os.path.isfile(preview_path)
            except Exception:
                logger.exception("Diagnostic preview could not be drawn")
    except Exception as exc:
        logger.exception("Setup validation failed")
        out["error"] = str(exc)
    for key in CHECK_LABELS:
        checks.setdefault(key, _check(False, "not verified: " + (out["error"] or "check did not run")))
        checks[key]["label"] = CHECK_LABELS[key]
    out["checks"] = {key: checks[key] for key in CHECK_LABELS}
    return v5.to_jsonable(out)


# ----------------------------------------------------------------------------
# Jobs and persisted setup status (JSON files, like the existing task / job state)
# ----------------------------------------------------------------------------
STORAGE_DIR = SETUP_VALIDATION_DIR
_ID_RE = re.compile(r"^[a-f0-9]{32}$")


class ValidationBusy(RuntimeError):
    pass


class QueueFull(RuntimeError):
    pass


def validity_hours() -> float:
    """How long a passed mobile app validation may be used (env SETUP_VALIDITY_HOURS)."""
    try:
        hours = float(os.getenv("SETUP_VALIDITY_HOURS", "4"))
    except ValueError:
        return 4.0
    return hours if math.isfinite(hours) and 0 < hours <= 24 * 365 else 4.0


def queue_limit() -> int:
    """Mobile app validations that may be waiting or running (env APP_SETUP_QUEUE_LIMIT)."""
    try:
        return max(1, int(os.getenv("APP_SETUP_QUEUE_LIMIT", "20")))
    except ValueError:
        return 20


def setup_key(owner: Dict[str, Any]) -> str:
    """The camera setup a mobile app validation belongs to. venue_id + device_id name one fixed camera that
    any player may use; without both of them the setup stays with the player."""
    venue, device = owner.get("venue_id"), owner.get("device_id")
    name = f"camera|{venue}|{device}" if venue and device else \
        f"player|{owner.get('player_id')}|{venue or ''}|{device or ''}"
    return hashlib.sha256(name.encode("utf-8")).hexdigest()


class SetupValidationManager:
    """One validation runs at a time. The website is refused while one is running (start); the mobile app
    is queued (submit). The latest result is the setup status: one for the website, and one per player for
    the app (an app validation never changes the website's status)."""

    def __init__(self, storage_dir: str = STORAGE_DIR, model_loader: Optional[Callable[[], Dict[str, Any]]] = None):
        self.storage_dir = storage_dir
        self._model_loader = model_loader or self._load_models
        self._models: Optional[Dict[str, Any]] = None
        self._run_lock = threading.Lock()
        self._file_lock = threading.Lock()
        self._running_id: Optional[str] = None
        self._state_lock = threading.Lock()
        self._queue: "queue.Queue[Tuple[Dict[str, Any], str]]" = queue.Queue()
        self._pending: set = set()                  # app validations waiting or running
        self._order: List[str] = []                 # app validations waiting, oldest first
        self._worker: Optional[threading.Thread] = None

    def _load_models(self) -> Dict[str, Any]:
        """Own instance of the existing weights, so a running speed analysis is never touched."""
        if self._models is None:
            paths = v5_adapter.resolve_model_paths(CONFIG_DIR)
            self._models = {"stumps": v5._load(paths["stumps"], "stump", required=True),
                            "pitch": v5._load(paths["pitch"], "pitch") if paths["pitch"] else None}
        return self._models

    # -- files ---------------------------------------------------------------
    def _write(self, path: str, data: Dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with self._file_lock:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, default=str)
            for attempt in range(5):
                try:
                    os.replace(tmp, path)
                    return
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.02)

    def _read(self, path: str) -> Optional[Dict[str, Any]]:
        with self._file_lock:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    return json.load(fh)
            except (OSError, ValueError):
                return None

    def _report_path(self, validation_id: str) -> str:
        return os.path.join(self.storage_dir, validation_id, "report.json")

    @property
    def _status_path(self) -> str:
        return os.path.join(self.storage_dir, "status.json")

    def _status_file(self, player_id: Optional[str] = None) -> str:
        """player_id must already be validated: it becomes a file name."""
        if player_id:
            return os.path.join(self.storage_dir, "players", f"{player_id}.json")
        return self._status_path

    def _setup_file(self, record: Dict[str, Any]) -> str:
        return os.path.join(self.storage_dir, "setups", f"{setup_key(record)}.json")

    def _save_upload(self, validation_id: str, filename: str, stream: Any, max_bytes: int) -> str:
        folder = os.path.join(self.storage_dir, validation_id)
        os.makedirs(folder, exist_ok=True)
        video_path = os.path.join(folder, "setup_test" + os.path.splitext(filename)[1].lower())
        size = 0
        with open(video_path, "wb") as out:
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    break
                out.write(chunk)
        if size > max_bytes:
            os.remove(video_path)
            os.rmdir(folder)
            raise OverflowError(f"The video is larger than {max_bytes // (1024 * 1024)} MB.")
        return video_path

    @staticmethod
    def _new_record(validation_id: str, filename: str, job_status: str, stage: str) -> Dict[str, Any]:
        return {"validation_id": validation_id, "job_status": job_status, "progress_pct": 0.0, "stage": stage,
                "validation_status": None, "setup_ready": False, "can_start_analysis": False,
                "test_video": {"filename": os.path.basename(filename)}}

    @staticmethod
    def _validating(validation_id: str) -> Dict[str, Any]:
        # A revalidation in progress is not a verified setup.
        return {"setup_status": "VALIDATING", "setup_ready": False, "validation_id": validation_id,
                "validation_timestamp": None}

    # -- website -------------------------------------------------------------
    def start(self, filename: str, stream: Any, max_bytes: int) -> str:
        if not self._run_lock.acquire(blocking=False):
            raise ValidationBusy("A setup validation is already running.")
        try:
            validation_id = uuid.uuid4().hex
            video_path = self._save_upload(validation_id, filename, stream, max_bytes)
            record = self._new_record(validation_id, filename, "PROCESSING", "Starting")
            self._write(self._report_path(validation_id), record)
            self._running_id = validation_id
            self._write(self._status_path, self._validating(validation_id))
            threading.Thread(target=self._run, args=(record, video_path), daemon=True,
                             name="setup-validation").start()
            return validation_id
        except BaseException:
            self._running_id = None
            self._run_lock.release()
            raise

    # -- mobile app queue ----------------------------------------------------
    def submit(self, filename: str, stream: Any, max_bytes: int, owner: Dict[str, str]) -> str:
        """Accepts an app validation even while another runs. `owner` holds player_id and optionally
        operator_id, device_id and venue_id, all already validated (player_id becomes a file name)."""
        validation_id = uuid.uuid4().hex
        with self._state_lock:
            if len(self._pending) >= queue_limit():
                raise QueueFull("Too many setup validations are waiting. Try again shortly.")
            self._pending.add(validation_id)
        try:
            video_path = self._save_upload(validation_id, filename, stream, max_bytes)
            record = self._new_record(validation_id, filename, "QUEUED", "Waiting in queue")
            record.update(owner, queued_at=datetime.now(timezone.utc).isoformat())
            with self._state_lock:
                self._write(self._report_path(validation_id), record)
                self._write(self._status_file(record["player_id"]), self._validating(validation_id))
                # from here on, earlier validations of the same camera setup are superseded
                self._write(self._setup_file(record), {"validation_id": validation_id})
                self._enqueue(record, video_path)
        except BaseException:
            self._pending.discard(validation_id)
            raise
        self._ensure_worker()
        return validation_id

    def _enqueue(self, record: Dict[str, Any], video_path: str) -> None:
        self._pending.add(record["validation_id"])
        self._order.append(record["validation_id"])
        self._queue.put((record, video_path))

    def _ensure_worker(self) -> None:
        with self._state_lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._work, daemon=True, name="setup-validation-queue")
                self._worker.start()

    def _work(self) -> None:
        while True:
            record, video_path = self._queue.get()
            validation_id = record["validation_id"]
            self._run_lock.acquire()                # a website validation may be running
            self._running_id = validation_id
            try:
                with self._state_lock:
                    self._order.remove(validation_id)
                try:
                    record.update(job_status="PROCESSING", stage="Starting",
                                  attempts=record.get("attempts", 0) + 1)
                    self._write(self._report_path(validation_id), record)
                finally:
                    self._run(record, video_path)   # releases the run lock
            except Exception:
                logger.exception("Queued setup validation %s failed", validation_id)
            finally:
                self._pending.discard(validation_id)

    def resume(self) -> None:
        """After a server restart: queue again the app validations that were waiting or running."""
        if not os.path.isdir(self.storage_dir):
            return
        records = (self.report(name) for name in os.listdir(self.storage_dir))
        waiting = [r for r in records if r and r.get("player_id") and r.get("job_status") != "COMPLETED"]
        for record in sorted(waiting, key=lambda r: r.get("queued_at", "")):
            folder = os.path.join(self.storage_dir, record["validation_id"])
            video = next((os.path.join(folder, n) for n in os.listdir(folder) if n.startswith("setup_test.")), None)
            if video is None or record.get("attempts", 0) >= 2:     # do not retry a crashing video forever
                self._interrupted(record)
                continue
            record.update(job_status="QUEUED", progress_pct=0.0, stage="Waiting in queue")
            self._write(self._report_path(record["validation_id"]), record)
            self._enqueue(record, video)
        if self._order:
            self._ensure_worker()

    def _run(self, record: Dict[str, Any], video_path: str) -> None:
        validation_id = record["validation_id"]
        folder = os.path.dirname(video_path)
        preview = os.path.join(folder, "preview.jpg")

        def progress(pct: float, stage: str) -> None:
            record.update(progress_pct=pct, stage=stage)
            self._write(self._report_path(validation_id), record)

        try:
            try:
                models = self._model_loader()
            except Exception as exc:
                logger.error("Setup validation models could not be loaded: %s", exc)
                models = {"stumps": None, "pitch": None}
            result = run_validation(video_path, models["stumps"], pitch_model=models.get("pitch"),
                                    preview_path=preview, progress=progress)
            self._finish(record, result)
        except Exception as exc:                       # e.g. the report cannot be written
            logger.exception("Setup validation %s crashed", validation_id)
            checks = {k: {**_check(False, f"not verified: {exc}"), "label": v} for k, v in CHECK_LABELS.items()}
            self._finish(record, {"checks": checks, "error": str(exc)})
        finally:
            try:
                os.remove(video_path)                  # only needed for this analysis
            except OSError:
                pass
            self._running_id = None
            self._run_lock.release()

    def _finish(self, record: Dict[str, Any], result: Dict[str, Any]) -> None:
        validation_id = record["validation_id"]
        reasons = decide(result["checks"])
        ready = not reasons
        now = datetime.now(timezone.utc)
        timestamp = now.isoformat()
        if record.get("player_id") and ready:
            record["expires_at"] = (now + timedelta(hours=validity_hours())).isoformat()
        continuity = result["checks"]["continuous_verification"].get("details") or {}
        record.update(
            job_status="COMPLETED", progress_pct=100.0, stage="Validation finished",
            validation_status="PASS" if ready else "FAIL", setup_ready=ready, can_start_analysis=ready,
            validation_timestamp=timestamp,
            test_video={**record["test_video"], **result.get("test_video", {})},
            checks=result["checks"], failure_reasons=reasons, error=result.get("error"),
            verification={"duration_seconds": continuity.get("duration_seconds", 0.0),
                          "required_seconds": continuity.get("required_seconds", 5.0)},
            diagnostics={"preview_image": (f"/api/setup-validation/{validation_id}/preview"
                                           if result.get("preview_written") else None),
                         "calibration": result.get("calibration")},
        )
        self._write(self._report_path(validation_id), record)
        latest = {"setup_status": "READY" if ready else "NOT_READY", "setup_ready": ready,
                  "validation_id": validation_id, "validation_timestamp": timestamp}
        if not record.get("player_id"):
            self._write(self._status_path, latest)
            return
        with self._state_lock:
            path = self._status_file(record["player_id"])
            current = self._read(path)
            if current is None or current.get("validation_id") == validation_id:  # a newer upload keeps its own
                self._write(path, latest)

    def _interrupted(self, record: Dict[str, Any]) -> None:
        checks = {k: {**_check(False, "not verified: the validation was interrupted"), "label": v}
                  for k, v in CHECK_LABELS.items()}
        self._finish(record, {"checks": checks, "error": "the validation was interrupted"})

    def status(self, player_id: Optional[str] = None) -> Dict[str, Any]:
        path = self._status_file(player_id)
        latest = self._read(path)
        if latest is None:
            empty = {"setup_status": "NOT_CHECKED", "setup_ready": False, "validation_id": None,
                     "validation_timestamp": None}
            return {**empty, "expires_at": None} if player_id else empty
        if latest["setup_status"] == "VALIDATING" and latest["validation_id"] != self._running_id \
                and latest["validation_id"] not in self._pending:
            latest = self._read(path)                   # it may have just finished
            if latest["setup_status"] == "VALIDATING":
                self._interrupted(self.report(latest["validation_id"]) or {
                    "validation_id": latest["validation_id"], "test_video": {}, "player_id": player_id})
                latest = self._read(path)
        if player_id:
            record = self.report(latest["validation_id"]) or {}
            state = self.validity(record)
            if state in ("EXPIRED", "SUPERSEDED"):
                latest.update(setup_status=state, setup_ready=False)
            latest["expires_at"] = record.get("expires_at")
        return latest

    def validity(self, record: Dict[str, Any]) -> Optional[str]:
        """VALID, EXPIRED or SUPERSEDED for a passed app validation; None for anything else."""
        if not record.get("player_id") or record.get("validation_status") != "PASS":
            return None
        newest = self._read(self._setup_file(record))
        if newest and newest.get("validation_id") != record["validation_id"]:
            return "SUPERSEDED"
        expires = record.get("expires_at")
        if not expires or datetime.now(timezone.utc) >= datetime.fromisoformat(expires):
            return "EXPIRED"
        return "VALID"

    def app_report(self, validation_id: str) -> Optional[Dict[str, Any]]:
        """An app validation with its queue position and current validity; None for any other id."""
        record = self.report(validation_id)
        if not record or not record.get("player_id"):
            return None
        if record["job_status"] == "QUEUED":
            order = list(self._order)
            record["queue_position"] = order.index(validation_id) + 1 if validation_id in order else 1
        record["setup_validity"] = self.validity(record)
        if record["setup_validity"] in ("EXPIRED", "SUPERSEDED"):
            record.update(setup_ready=False, can_start_analysis=False)
        return record

    def check_setup(self, validation_id: str, owner: Dict[str, str]) -> Optional[Tuple[str, str]]:
        """Why this validation may not be used for a bowling upload, as (code, message); None if it may."""
        record = self.report(validation_id)
        if not record or not record.get("player_id"):
            return "SETUP_UNKNOWN", "Unknown validation_id."
        if record.get("job_status") != "COMPLETED":
            return "SETUP_NOT_COMPLETED", "The camera setup validation has not finished."
        if record.get("validation_status") != "PASS":
            return "SETUP_FAILED", "The camera setup did not pass validation."
        must_match = ["operator_id", "venue_id", "device_id"]
        if not (record.get("venue_id") and record.get("device_id")):
            must_match.append("player_id")          # not tied to one camera: only the same player
        wrong = [k for k in must_match if record.get(k) and owner.get(k) != record[k]]
        if wrong:
            return "SETUP_MISMATCH", f"This camera setup belongs to a different {', '.join(wrong)}."
        state = self.validity(record)
        if state == "SUPERSEDED":
            return "SETUP_SUPERSEDED", "This camera setup was validated again. Use the newest validation_id."
        if state == "EXPIRED":
            return "SETUP_EXPIRED", "The camera setup validation has expired. Validate again."
        return None

    def report(self, validation_id: str) -> Optional[Dict[str, Any]]:
        if not _ID_RE.match(validation_id):
            return None
        return self._read(self._report_path(validation_id))

    def preview_path(self, validation_id: str) -> Optional[str]:
        if not _ID_RE.match(validation_id):
            return None
        path = os.path.join(self.storage_dir, validation_id, "preview.jpg")
        return path if os.path.isfile(path) else None
