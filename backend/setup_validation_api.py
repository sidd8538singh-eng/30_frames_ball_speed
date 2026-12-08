"""
Camera Setup Validation API (web UI).

    POST /api/setup-validation                    multipart: file (the dedicated setup test video)
    GET  /api/setup-validation/status             latest setup status (READY / NOT_READY / ...)
    GET  /api/setup-validation/{id}               progress, then the full validation report
    GET  /api/setup-validation/{id}/preview       diagnostic image

Mobile app (header X-API-Key, env APP_API_KEY; one setup status per player):

    POST /api/app/setup-validation                       multipart: player_id, file
    GET  /api/app/setup-validation/status?player_id=...
    GET  /api/app/setup-validation/{id}
    GET  /api/app/setup-validation/{id}/preview

Separate from speed analysis: these routes accept only an uploaded setup test video (there is no
way to point them at an analysed bowling video), and no analysis route calls them.
"""

import os
from typing import Optional

from fastapi import APIRouter, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

try:
    from .app_api import _check_key, _error, _max_upload_bytes
    from .setup_validation_service import SetupValidationManager, ValidationBusy
    from .storage_paths import PLAYER_ID_RE
except ImportError:
    from app_api import _check_key, _error, _max_upload_bytes
    from setup_validation_service import SetupValidationManager, ValidationBusy
    from storage_paths import PLAYER_ID_RE

router = APIRouter(prefix="/api/setup-validation", tags=["Camera Setup Validation"])
manager = SetupValidationManager()

_VIDEO_EXTENSIONS = (".mp4", ".mov", ".avi", ".webm")


def _start(file: UploadFile, limit: int, player_id: Optional[str] = None) -> str:
    name = os.path.basename(file.filename or "")
    if os.path.splitext(name)[1].lower() not in _VIDEO_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Upload an MP4, MOV, AVI or WEBM setup test video.")
    try:
        return manager.start(name, file.file, limit, player_id)
    except ValidationBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except OverflowError as exc:
        raise HTTPException(status_code=413, detail=str(exc))


@router.post("", status_code=202)
def validate_setup(file: UploadFile = File(...)):
    limit = int(os.getenv("MAX_UPLOAD_SIZE_MB", "500")) * 1024 * 1024
    return {"validation_id": _start(file, limit), "job_status": "PROCESSING"}


@router.get("/status")
def setup_status():
    return manager.status()


@router.get("/{validation_id}")
def validation_report(validation_id: str):
    report = manager.report(validation_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Unknown validation_id.")
    return report


@router.get("/{validation_id}/preview")
def validation_preview(validation_id: str):
    path = manager.preview_path(validation_id)
    if path is None:
        raise HTTPException(status_code=404, detail="No diagnostic preview for this validation.")
    return FileResponse(path, media_type="image/jpeg")


# ----------------------------------------------------------------------------
# Mobile app: the same validation, behind the app's API key, per player
# ----------------------------------------------------------------------------
app_router = APIRouter(prefix="/api/app/setup-validation", tags=["Mobile App"])

_BAD_PLAYER_ID = "player_id is required: letters, numbers, '-' or '_' only (max 64)."


def _app_record(validation_id: str) -> Optional[dict]:
    """A validation started by the app; website validations are not served here."""
    report = manager.report(validation_id)
    return report if report and report.get("player_id") else None


@app_router.post("", status_code=202)
def app_validate_setup(player_id: Optional[str] = Form(None), file: Optional[UploadFile] = File(None),
                       x_api_key: Optional[str] = Header(None)):
    denied = _check_key(x_api_key)
    if denied:
        return denied
    player_id = (player_id or "").strip()
    if not PLAYER_ID_RE.match(player_id):
        return _error(400, _BAD_PLAYER_ID)
    if file is None or not file.filename:
        return _error(400, "file is required.")
    try:
        validation_id = _start(file, _max_upload_bytes(), player_id)
    except HTTPException as exc:
        return _error(exc.status_code, exc.detail)
    return {"success": True, "validation_id": validation_id, "player_id": player_id, "job_status": "PROCESSING"}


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
    report = _app_record(validation_id)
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
    path = manager.preview_path(validation_id) if _app_record(validation_id) else None
    if path is None:
        return _error(404, "No diagnostic preview for this validation.")
    return FileResponse(path, media_type="image/jpeg")
