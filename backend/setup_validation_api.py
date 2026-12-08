"""
Camera Setup Validation API (web UI).

    POST /api/setup-validation                    multipart: file (the dedicated setup test video)
    GET  /api/setup-validation/status             latest setup status (READY / NOT_READY / ...)
    GET  /api/setup-validation/{id}               progress, then the full validation report
    GET  /api/setup-validation/{id}/preview       diagnostic image

Mobile app (header X-API-Key, env APP_API_KEY; queued; one setup status per player):

    POST /api/app/setup-validation                       multipart: player_id, file,
                                                         optional operator_id, device_id, venue_id
    GET  /api/app/setup-validation/status?player_id=...
    GET  /api/app/setup-validation/{id}
    GET  /api/app/setup-validation/{id}/preview

Separate from speed analysis: these routes accept only an uploaded setup test video (there is no
way to point them at an analysed bowling video). The only link: POST /api/app/analyze may name a
passed app validation_id, which the speed API checks before accepting the video.
"""

import os
from typing import Optional

from fastapi import APIRouter, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

try:
    from .app_api import _check_key, _error, _max_upload_bytes, _setup_owner
    from .setup_validation_service import QueueFull, SetupValidationManager, ValidationBusy
    from .storage_paths import PLAYER_ID_RE
except ImportError:
    from app_api import _check_key, _error, _max_upload_bytes, _setup_owner
    from setup_validation_service import QueueFull, SetupValidationManager, ValidationBusy
    from storage_paths import PLAYER_ID_RE

router = APIRouter(prefix="/api/setup-validation", tags=["Camera Setup Validation"])
manager = SetupValidationManager()

_VIDEO_EXTENSIONS = (".mp4", ".mov", ".avi", ".webm")


def _is_video(filename: str) -> bool:
    return os.path.splitext(filename)[1].lower() in _VIDEO_EXTENSIONS


_BAD_TYPE = "Upload an MP4, MOV, AVI or WEBM setup test video."


@router.post("", status_code=202)
def validate_setup(file: UploadFile = File(...)):
    name = os.path.basename(file.filename or "")
    if not _is_video(name):
        raise HTTPException(status_code=400, detail=_BAD_TYPE)
    limit = int(os.getenv("MAX_UPLOAD_SIZE_MB", "500")) * 1024 * 1024
    try:
        validation_id = manager.start(name, file.file, limit)
    except ValidationBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except OverflowError as exc:
        raise HTTPException(status_code=413, detail=str(exc))
    return {"validation_id": validation_id, "job_status": "PROCESSING"}


@router.get("/status")
def setup_status():
    return manager.status()


def _website_report(validation_id: str) -> Optional[dict]:
    """These routes need no API key, so they never serve a mobile app validation."""
    report = manager.report(validation_id)
    return None if report is None or report.get("player_id") else report


@router.get("/{validation_id}")
def validation_report(validation_id: str):
    report = _website_report(validation_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Unknown validation_id.")
    return report


@router.get("/{validation_id}/preview")
def validation_preview(validation_id: str):
    path = manager.preview_path(validation_id) if _website_report(validation_id) else None
    if path is None:
        raise HTTPException(status_code=404, detail="No diagnostic preview for this validation.")
    return FileResponse(path, media_type="image/jpeg")


# ----------------------------------------------------------------------------
# Mobile app: the same validation, behind the app's API key, queued, per player and camera setup
# ----------------------------------------------------------------------------
app_router = APIRouter(prefix="/api/app/setup-validation", tags=["Mobile App"])

_BAD_PLAYER_ID = "player_id is required: letters, numbers, '-' or '_' only (max 64)."


def resume_queue() -> None:
    """Called once at server start."""
    manager.resume()


@app_router.post("", status_code=202)
def app_validate_setup(player_id: Optional[str] = Form(None), file: Optional[UploadFile] = File(None),
                       operator_id: Optional[str] = Form(None), device_id: Optional[str] = Form(None),
                       venue_id: Optional[str] = Form(None), x_api_key: Optional[str] = Header(None)):
    denied = _check_key(x_api_key)
    if denied:
        return denied
    player_id = (player_id or "").strip()
    if not PLAYER_ID_RE.match(player_id):
        return _error(400, _BAD_PLAYER_ID)
    owner, problem = _setup_owner(player_id, operator_id=operator_id, device_id=device_id, venue_id=venue_id)
    if problem:
        return _error(400, problem)
    if file is None or not file.filename:
        return _error(400, "file is required.")
    name = os.path.basename(file.filename)
    if not _is_video(name):
        return _error(400, _BAD_TYPE)
    try:
        validation_id = manager.submit(name, file.file, _max_upload_bytes(), owner)
    except QueueFull as exc:
        return _error(429, str(exc))
    except OverflowError as exc:
        return _error(413, str(exc))
    return {"success": True, "validation_id": validation_id, **owner, "job_status": "QUEUED"}


@app_router.get("/status")
def app_setup_status(player_id: str = "", x_api_key: Optional[str] = Header(None)):
    denied = _check_key(x_api_key)
    if denied:
        return denied
    if not PLAYER_ID_RE.match(player_id):
        return _error(400, _BAD_PLAYER_ID)
    return {"success": True, "player_id": player_id, **manager.status(player_id)}


@app_router.get("/{validation_id}")
def app_validation_report(validation_id: str, request: Request, x_api_key: Optional[str] = Header(None)):
    denied = _check_key(x_api_key)
    if denied:
        return denied
    report = manager.app_report(validation_id)
    if report is None:
        return _error(404, "Unknown validation_id.")
    diagnostics = report.get("diagnostics")
    if diagnostics and diagnostics.get("preview_image"):
        public = os.getenv("APP_PUBLIC_BASE_URL", "").rstrip("/") or str(request.base_url).rstrip("/")
        diagnostics["preview_image"] = f"{public}{app_router.prefix}/{validation_id}/preview"
    return {"success": True, **report}


@app_router.get("/{validation_id}/preview")
def app_validation_preview(validation_id: str, x_api_key: Optional[str] = Header(None)):
    denied = _check_key(x_api_key)
    if denied:
        return denied
    path = manager.preview_path(validation_id) if manager.app_report(validation_id) else None
    if path is None:
        return _error(404, "No diagnostic preview for this validation.")
    return FileResponse(path, media_type="image/jpeg")
