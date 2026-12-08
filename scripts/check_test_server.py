"""
Verify a deployed Test Server and build the package for the app developer.

    python scripts/check_test_server.py --url https://your-test-server
    python scripts/check_test_server.py --url ... --setup-video setup.mp4 --delivery-video ball.mp4
    python scripts/check_test_server.py                      (no server: build the package only)

The API key is read from the environment variable APP_API_KEY, or asked for without showing it. It is
never printed or written to a file. Use this on the Test Server only: it uploads videos there.
"""

import argparse
import getpass
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGE = os.path.join(ROOT, "app_developer_package")
RESULTS = os.path.join(PACKAGE, "test_server")
URL_PLACEHOLDER = "<TEST-SERVER-URL>"
PLAYER = "integration_check"
IDS = {"operator_id": "check_op", "device_id": "check_phone", "venue_id": "check_ground"}


def call(url, key=None, fields=None, file_field=None, file_name=None, content=None):
    """(status, parsed JSON; raw bytes for a JPEG). A POST when fields or a file are given."""
    headers, body = ({"X-API-Key": key} if key else {}), None
    if fields is not None or file_field:
        boundary = uuid.uuid4().hex
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                 for k, v in (fields or {}).items()]
        if file_field:
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
                         f'filename="{file_name}"\r\nContent-Type: video/mp4\r\n\r\n'.encode() + content + b"\r\n")
        body = b"".join(parts) + f"--{boundary}--\r\n".encode()
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=body, headers=headers), timeout=900) as reply:
            status, raw = reply.status, reply.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    try:
        reply = json.loads(raw)
        if isinstance(reply, dict):
            return status, reply
    except ValueError:
        if raw.startswith(b"\xff\xd8"):
            return status, raw
    return status, {"not_json": raw[:300].decode("utf-8", "replace")}      # e.g. a web server error page


def save(name, request, status, response):
    os.makedirs(RESULTS, exist_ok=True)
    with open(os.path.join(RESULTS, name + ".json"), "w", encoding="utf-8") as fh:
        json.dump({"request": request, "http_status": status, "response": response}, fh, indent=2)
    return response


def test_clip(folder):
    """A plain 6 s 1080p 60 FPS clip. It has no pitch, so the setup check is expected to FAIL."""
    import cv2
    import numpy as np
    path = os.path.join(folder, "plain_clip.mp4")
    writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), 60.0, (1080, 1920))
    frame = np.full((1920, 1080, 3), (60, 130, 60), np.uint8)
    for _ in range(360):
        writer.write(frame)
    writer.release()
    return path


def read(path):
    with open(path, "rb") as fh:
        return fh.read()


def check_server(base, key, setup_video, delivery_video):
    """List of (name, passed, detail). Stops early when the server cannot be used."""
    done = []

    def note(name, passed, detail):
        done.append((name, passed, detail))
        print(f"[{'PASS' if passed else 'FAIL'}] {name}: {detail}")
        return passed

    status, body = call(f"{base}/health")
    save("01_health", "GET /health", status, body)
    if not note("Health", status == 200, f"HTTP {status}"):
        return done

    status, body = call(f"{base}/api/app/setup-validation/status?player_id={PLAYER}", key)
    save("02_status", "GET /api/app/setup-validation/status", status, body)
    hint = {401: "wrong API key", 503: "APP_API_KEY is not set on the server",
            404: "this server runs OLD code"}.get(status, "")
    if not note("Latest setup endpoints", status == 200 and "setup_status" in body, f"HTTP {status} {hint}".strip()):
        return done

    status, body = call(f"{base}/api/app/setup-validation/status?player_id={PLAYER}", "wrong-key")
    save("03_wrong_key", "GET status with a wrong key", status, body)
    note("Wrong key refused", status == 401, f"HTTP {status}")

    status, body = call(f"{base}/api/app/analyze", key, {"player_id": PLAYER}, "video", "x.mp4", b"not a video")
    body = save("04_delivery_without_setup", "POST /api/app/analyze without validation_id", status, body)
    note("validation_id enforcement", status == 412 and body.get("code") == "SETUP_REQUIRED",
         f"HTTP {status} {body.get('code') or body.get('message')}")

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        path = setup_video or test_clip(folder)
        status, body = call(f"{base}/api/app/setup-validation", key, {"player_id": PLAYER, **IDS},
                            "file", "setup" + os.path.splitext(path)[1], read(path))
        body = save("05_setup_upload", "POST /api/app/setup-validation", status, body)
    if not note("Setup upload", status == 202, f"HTTP {status}"):
        return done
    validation_id = body["validation_id"]

    deadline, progress_saved = time.time() + 900, False
    while True:
        status, body = call(f"{base}/api/app/setup-validation/{validation_id}", key)
        if status != 200 or body.get("job_status") == "COMPLETED" or time.time() > deadline:
            break
        if not progress_saved:
            save("06_setup_progress", "GET /api/app/setup-validation/{id}", status, body)
            progress_saved = True
        time.sleep(2)
    save("07_setup_result", "GET /api/app/setup-validation/{id}", status, body)
    finished = status == 200 and body.get("job_status") == "COMPLETED"
    # a model that could not load also ends as COMPLETED + FAIL, with "error" set
    if not note("Setup check runs", finished and not body.get("error"),
                f"decision {body.get('validation_status')} {body.get('error') or ''}".strip() if finished else f"HTTP {status}"):
        return done
    passed = body.get("setup_ready") is True

    status, image = call(f"{base}/api/app/setup-validation/{validation_id}/preview", key)
    if status == 200 and isinstance(image, bytes):
        with open(os.path.join(RESULTS, "08_setup_preview.jpg"), "wb") as fh:
            fh.write(image)
    status, body = call(f"{base}/api/app/setup-validation/status?player_id={PLAYER}", key)
    save("09_status_after_check", "GET /api/app/setup-validation/status", status, body)

    fields = {"player_id": PLAYER, "validation_id": validation_id, **IDS}
    if not passed:
        status, body = call(f"{base}/api/app/analyze", key, fields, "video", "x.mp4", b"not a video")
        body = save("10_delivery_after_fail", "POST /api/app/analyze with a failed setup", status, body)
        note("Delivery refused after FAIL", body.get("code") == "SETUP_FAILED", f"HTTP {status}")
    elif delivery_video:
        status, body = call(f"{base}/api/app/analyze", key, fields, "video",
                            "ball" + os.path.splitext(delivery_video)[1], read(delivery_video))
        body = save("10_delivery_upload", "POST /api/app/analyze", status, body)
        if note("Delivery upload", status == 202, f"HTTP {status}"):
            deadline = time.time() + 1800
            while True:
                status, result = call(f"{base}/api/app/result/{body['request_id']}", key)
                if status != 200 or result.get("status") != "PROCESSING" or time.time() > deadline:
                    break
                time.sleep(3)
            save("11_delivery_result", "GET /api/app/result/{request_id}", status, result)
            note("Speed analysis finishes", status == 200 and result.get("status") == "COMPLETED",
                 f"{result.get('status')} {result.get('speed_type') or ''} publishable={result.get('publishable')}")
    else:
        print("      setup passed; give --delivery-video to test a delivery too")
    return done


def status_table(base, done):
    ok = {name: passed for name, passed, _ in done}
    operational = bool(done) and all(ok.values()) and "Setup check runs" in ok
    enforced = ok.get("validation_id enforcement")
    rows = [
        ("1", "Updated `APP_DEVELOPER_API.md`", "**Included**"),
        ("2", "Test Server URL", f"`{base}`"),
        ("3", "API key (PHP only)", "Sent separately and securely"),
        ("4", "Latest endpoints deployed and operational",
         "**Confirmed** (checks in `test_server/`)" if operational else "**Not yet confirmed**"),
        ("5", "Actual API responses and sample JSON",
         "**Included** in `samples/`" + (" and `test_server/`" if os.path.isdir(RESULTS) else "")),
        ("-", "`validation_id` enforcement on the Test Server",
         "**Enabled**" if enforced else "**Not yet confirmed**"),
        ("-", "Live Server", "Unchanged until Test Server testing is complete"),
    ]
    table = "\n".join(f"| {a} | {b} | {c} |" for a, b, c in rows)
    checks = "\n".join(f"| {name} | {'PASS' if passed else 'FAIL'} | {detail} |" for name, passed, detail in done)
    return (f"| # | Request | Status |\n|---|---|---|\n{table}\n\n"
            f"Test Server checks run on {time.strftime('%Y-%m-%d %H:%M %Z')}:\n\n"
            f"| Check | Result | Detail |\n|---|---|---|\n{checks}\n")


def build_package(base=None, done=None):
    os.makedirs(PACKAGE, exist_ok=True)
    with open(os.path.join(ROOT, "APP_DEVELOPER_MESSAGE.md"), encoding="utf-8") as fh:
        message = fh.read()
    with open(os.path.join(ROOT, "APP_DEVELOPER_API.md"), encoding="utf-8") as fh:
        guide = fh.read()
    if done:
        block = status_table(base, done)
        message = re.sub(r"<!-- DEPLOY_STATUS -->.*?<!-- /DEPLOY_STATUS -->", lambda _: block, message, flags=re.S)
        guide = guide.replace(URL_PLACEHOLDER, base)
    with open(os.path.join(PACKAGE, "00_MESSAGE.md"), "w", encoding="utf-8") as fh:
        fh.write(message)
    with open(os.path.join(PACKAGE, "APP_DEVELOPER_API.md"), "w", encoding="utf-8") as fh:
        fh.write(guide)
    return shutil.make_archive(PACKAGE, "zip", PACKAGE)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", help="Test Server base URL; omit to only build the package")
    parser.add_argument("--setup-video", help="a real setup test video (6 to 10 s)")
    parser.add_argument("--delivery-video", help="a real delivery; used when the setup passes")
    args = parser.parse_args()
    for path in (args.setup_video, args.delivery_video):
        if path and not os.path.isfile(path):
            parser.error(f"file not found: {path}")

    shutil.rmtree(RESULTS, ignore_errors=True)
    base, done = None, None
    if args.url:
        base = args.url.rstrip("/")
        if not base.startswith("https://"):
            print("WARNING: not HTTPS. The API key and videos travel unencrypted.")
        key = os.environ.get("APP_API_KEY") or getpass.getpass("Test Server API key (not shown): ")
        try:
            done = check_server(base, key.strip(), args.setup_video, args.delivery_video)
        except (urllib.error.URLError, OSError) as exc:
            done = [("Connect to the server", False, str(getattr(exc, "reason", exc)))]
            print(f"[FAIL] Connect to the server: {done[0][2]}")
    print("\nPackage written:", build_package(base, done))
    if done is None:
        print("No server was checked: the message says deployment is not yet confirmed.")
    elif not all(passed for _, passed, _ in done):
        print("Some checks FAILED. Fix the server and run again before sending the package.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
