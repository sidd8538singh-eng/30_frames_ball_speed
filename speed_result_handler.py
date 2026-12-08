"""
Speed Result Handler for V5 Cricket Ball-Speed Integration.

Selects the authoritative final speed from V5 output:
  1. V5's validated primary speed (speed_method = "main_v5").
  2. Otherwise speed_kmh=None, status="invalid", NOT_MEASURED with the reason.

There is no secondary or estimated speed. The along_pitch_average_kmh and secondary_* fields stay in
the result (always empty) so existing JSON consumers keep working.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

import v5


def _finite_positive_kmh(val: Any) -> Optional[float]:
    """Return float km/h if finite and within V5's plausible cricket ball bounds, else None."""
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    if not (v5.MIN_PLAUSIBLE_KMH <= num <= v5.MAX_PLAUSIBLE_KMH):
        return None
    return num


@dataclass
class SpeedSelectionResult:
    """Resolved speed decision derived strictly from V5 outputs."""

    speed_kmh: Optional[float]
    main_v5_speed_kmh: Optional[float]
    along_pitch_average_kmh: Optional[float]
    speed_method: str                   # "main_v5" | "unavailable"
    status: str                         # "valid" | "invalid"
    app_status: str                     # "MEASURED" | "NOT_MEASURED"
    is_valid: bool
    sample_count: int = 0
    confidence: Optional[float] = None
    confidence_level: Optional[str] = None
    uncertainty: Optional[Dict[str, Any]] = None
    uncertainty_kmh: Optional[float] = None
    rejection_reason: Optional[str] = None
    primary_rejection_reason: Optional[str] = None
    secondary_note: Optional[str] = None
    secondary_frames: List[int] = field(default_factory=list)
    secondary_segment: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def resolve_speed_result(v5_report: Dict[str, Any]) -> SpeedSelectionResult:
    """
    Determine final ball speed from a V5 report dictionary.

    V5's primary final speed (status == "valid" and finite plausible speed_kmh), or nothing.
    """
    if not isinstance(v5_report, dict):
        return SpeedSelectionResult(
            speed_kmh=None,
            main_v5_speed_kmh=None,
            along_pitch_average_kmh=None,
            speed_method="unavailable",
            status="invalid",
            app_status="NOT_MEASURED",
            is_valid=False,
            rejection_reason="V5 report missing or invalid.",
        )

    speed_block = v5_report.get("speed") or {}
    conf_block = v5_report.get("confidence") or {}
    conf_score = conf_block.get("score")
    conf_level = conf_block.get("level")
    uncertainty = speed_block.get("uncertainty")
    uncertainty_kmh = None
    if isinstance(uncertainty, dict):
        raw_unc = uncertainty.get("total_kmh")
        if raw_unc is not None and not isinstance(raw_unc, bool):
            try:
                u_val = float(raw_unc)
                if math.isfinite(u_val):
                    uncertainty_kmh = u_val
            except (TypeError, ValueError):
                pass

    # ------------------------------------------------------------------
    # Primary V5 speed is valid
    # ------------------------------------------------------------------
    primary_raw = speed_block.get("speed_kmh")
    primary_kmh = _finite_positive_kmh(primary_raw) if v5_report.get("status") == "valid" else None
    if primary_kmh is not None:
        return SpeedSelectionResult(
            speed_kmh=primary_kmh,
            main_v5_speed_kmh=primary_kmh,
            along_pitch_average_kmh=None,
            speed_method="main_v5",
            status="valid",
            app_status="MEASURED",
            is_valid=True,
            sample_count=0,
            confidence=float(conf_score) if conf_score is not None else None,
            confidence_level=conf_level,
            uncertainty=uncertainty if isinstance(uncertainty, dict) else None,
            uncertainty_kmh=uncertainty_kmh,
            rejection_reason=None,
            primary_rejection_reason=None,
        )

    primary_reason = (
        v5_report.get("rejection_reason")
        or speed_block.get("reason")
        or "V5 primary speed unavailable or failed validation"
    )

    # ------------------------------------------------------------------
    # Primary speed unavailable: no fallback
    # ------------------------------------------------------------------
    return SpeedSelectionResult(
        speed_kmh=None,
        main_v5_speed_kmh=None,
        along_pitch_average_kmh=None,
        speed_method="unavailable",
        status="invalid",
        app_status="NOT_MEASURED",
        is_valid=False,
        sample_count=0,
        confidence=0.0,
        confidence_level="none",
        uncertainty=uncertainty if isinstance(uncertainty, dict) else None,
        uncertainty_kmh=uncertainty_kmh,
        rejection_reason=str(primary_reason),
        primary_rejection_reason=str(primary_reason),
    )
