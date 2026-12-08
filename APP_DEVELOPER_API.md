# Cricket Ball Speed: Mobile App API Guide

## 1. Connection

| Item | Value |
|---|---|
| Base URL | `https://<YOUR-SERVER>` (shared separately) |
| Authentication | Header `X-API-Key: <API_KEY>` on every `/api/app/...` request (shared separately) |
| `player_id` | Letters, numbers, `-` or `_`, maximum 64 characters |
| Video formats | `.mp4`, `.mov`, `.avi`, `.webm`, maximum 200 MB |
| Health check | `GET /health` (no key) returns `{"status": "healthy", ...}` |

Keep the API key out of source control.

## 2. App flow

1. **Camera setup check** (each time the camera is placed or moved): upload a short test video.
   Allow bowling only when `setup_ready` is `true`.
2. **Each delivery:** record, upload to the speed API, poll for the result, show the speed or the reason.

The server does **not** link the two: the speed API does not check the setup. The app must block bowling itself.

## 3. Camera and recording rules

Camera position:

- On a tripod, not hand-held, behind the near wicket
- 1.4 to 2.8 m high, 1 to 4 m behind the wicket, at most 1 m to the side of the middle-stump line
- Both wickets visible, each with 3 stumps and 2 bails
- Both popping creases visible
- Sharp picture, not too dark, not over-exposed
- At least 1920x1080 (landscape or portrait)

Frame rate:

| Recording FPS | Setup check | Speed measurement |
|---|---|---|
| 240 | passes | supported |
| 120 | passes | supported (recommended) |
| 60 | passes | supported |
| 30 | **fails** | supported, with a low-quality warning |
| other (25, 50, 90, 100, ...) | passes only from 59 FPS up | **not measured** |

Upload rules:

- Upload the **original camera file**. Do not compress, re-encode or change the frame rate. Check that your
  video picker or camera library does not do this by itself.
- Do not upload slow-motion exports (for example 240 FPS saved as 30 FPS): the speed would be wrong or rejected.
- For a delivery, both wickets must be visible in the **first 20 frames**, and recording must start before
  the ball is released.

**30 FPS warning:** if the app is recording at 30 FPS, show this popup before uploading and let the user continue:

> LOW VIDEO QUALITY: This video is recorded at 30 FPS. A higher frame rate is recommended for reliable
> cricket ball speed measurement. Speed accuracy may be affected.

## 4. Camera setup check API

Setup test video: record 6 to 10 seconds. Five continuous good seconds are needed; the first 12 seconds are analysed.

### 4.1 Upload

`POST /api/app/setup-validation` (multipart form: `player_id`, `file`)

```bash
curl -X POST https://<YOUR-SERVER>/api/app/setup-validation \
  -H "X-API-Key: <API_KEY>" -F "player_id=PLAYER123" -F "file=@setup.mp4"
```

Response `202`:

```json
{ "success": true, "validation_id": "835a9d60359a45e6bbd85068a882906d",
  "player_id": "PLAYER123", "job_status": "PROCESSING" }
```

The file field is `file` here, but `video` in the speed API.

### 4.2 Result

`GET /api/app/setup-validation/{validation_id}`

Poll every 2 seconds until `job_status` is `COMPLETED`. While running:

```json
{ "success": true, "validation_id": "...", "player_id": "PLAYER123", "job_status": "PROCESSING",
  "progress_pct": 5, "stage": "Decoding the setup test video", "validation_status": null,
  "setup_ready": false, "can_start_analysis": false, "test_video": { "filename": "setup.mp4" } }
```

Completed:

```json
{
  "success": true,
  "validation_id": "...",
  "player_id": "PLAYER123",
  "job_status": "COMPLETED",
  "progress_pct": 100.0,
  "stage": "Validation finished",
  "validation_status": "PASS",
  "setup_ready": true,
  "can_start_analysis": true,
  "validation_timestamp": "2026-12-08T10:05:43.215763+00:00",
  "test_video": {
    "filename": "setup.mp4", "fps": 60.0, "declared_fps": 60.0, "resolution": "1080x1920",
    "duration_seconds": 6.0, "frames": 360, "timing_source": "ffprobe",
    "fps_warning": false, "fps_warning_message": null
  },
  "checks": {
    "near_wicket": { "status": "PASS", "label": "Near wicket - 3 stumps + 2 bails",
                     "reason": "3 stumps and 2 bails verified", "details": {} }
  },
  "failure_reasons": [],
  "error": null,
  "verification": { "duration_seconds": 5.0, "required_seconds": 5.0 },
  "diagnostics": {
    "preview_image": "https://<YOUR-SERVER>/api/app/setup-validation/{validation_id}/preview",
    "calibration": {}
  }
}
```

- `success: true` means the request worked. `setup_ready` says whether the setup passed.
- `checks` has 10 entries of the same shape, and all must be `PASS`: `near_wicket`, `far_wicket`,
  `near_crease`, `far_crease`, `middle_stump_alignment`, `camera_alignment`, `camera_stability`,
  `video_quality`, `metric_calibration`, `continuous_verification`.
- Show each check's `label`, `status` and `reason` to the user.
- If `test_video.fps_warning` is `true`, show `test_video.fps_warning_message` in a popup.

### 4.3 Preview image

`GET /api/app/setup-validation/{validation_id}/preview` returns `image/jpeg`. Send the API key header.
`preview_image` can be `null`.

### 4.4 Player's latest status

`GET /api/app/setup-validation/status?player_id=PLAYER123`

```json
{ "success": true, "player_id": "PLAYER123", "setup_status": "READY", "setup_ready": true,
  "validation_id": "...", "validation_timestamp": "..." }
```

`setup_status` is `NOT_CHECKED`, `VALIDATING`, `READY` or `NOT_READY`.

Only one setup check runs at a time on the whole server. A second upload gets `409`: retry after a few seconds.
The server time limit for a check is 600 seconds. If a result stays `PROCESSING` longer, call this status
endpoint once, then fetch the result again.

## 5. Speed API

### 5.1 Upload a delivery

`POST /api/app/analyze` (multipart form: `player_id`, `video`)

```bash
curl -X POST https://<YOUR-SERVER>/api/app/analyze \
  -H "X-API-Key: <API_KEY>" -F "player_id=PLAYER123" -F "video=@ball.mp4"
```

Response `202`:

```json
{ "success": true, "request_id": "73e22f3908a741559fe5630b72a32884",
  "player_id": "PLAYER123", "status": "PROCESSING" }
```

Videos are analysed one at a time; further uploads wait in a queue.

### 5.2 Result

`GET /api/app/result/{request_id}`

Poll every 2 to 3 seconds until `status` is no longer `PROCESSING`. Jobs are saved on the server, so the app
can ask again later with the same `request_id`.

**A. Speed measured**

```json
{
  "success": true,
  "request_id": "...",
  "player_id": "PLAYER123",
  "status": "COMPLETED",
  "speed": {
    "release_kmh": 115.9, "release_mph": 72.0, "c1_c2_kmh": 115.9,
    "speed_kmh": 115.89906308225456, "main_v5_speed_kmh": 115.89906308225456,
    "along_pitch_average_kmh": null, "speed_method": "main_v5", "sample_count": 0,
    "status": "valid", "uncertainty_kmh": 15.391502876214368, "confidence": 0.5
  },
  "speed_type": "MEASURED",
  "speed_method": "main_v5",
  "quality_score": 50.0,
  "message": null,
  "input_video_url": "https://<YOUR-SERVER>/api/app/video/{request_id}?type=input",
  "output_video_url": "https://<YOUR-SERVER>/api/app/video/{request_id}?type=output",
  "json_report_url": "https://<YOUR-SERVER>/api/app/artifact/{request_id}/report.json",
  "outputs": { "annotated_video": "...", "json_report": "...", "excel_report": "..." }
}
```

**B. Completed, but speed not measured** (a normal outcome, the app must handle it)

```json
{
  "success": true,
  "status": "COMPLETED",
  "speed": { "release_kmh": null, "release_mph": null, "speed_method": "unavailable",
             "status": "invalid", "confidence": 0.0 },
  "speed_type": "NOT_MEASURED",
  "message": "Stumps failed",
  "output_video_url": "..."
}
```

**C. Analysis failed**

```json
{ "success": false, "request_id": "...", "player_id": "PLAYER123", "status": "FAILED", "message": "..." }
```

What to show:

| Field | Use |
|---|---|
| `speed_type` | `MEASURED` or `NOT_MEASURED`. Decide the screen from this |
| `speed.release_kmh`, `speed.release_mph` | The speed to show. `null` when not measured |
| `speed.uncertainty_kmh` | Plus/minus margin |
| `speed.confidence` | 0 to 1 |
| `quality_score` | 0 to 100 |
| `message` | Reason when not measured or failed. Show it as text. `Stumps failed` means: record again with both wickets visible |
| `speed.along_pitch_average_kmh` | Always `null`. Do not use |

Never show an old or zero speed when `speed_type` is `NOT_MEASURED`.

### 5.3 Frame rate details (optional)

`json_report_url` returns a JSON report that also has `source_fps`, `video_quality_status`
(`ACCEPTABLE`, `LOW_QUALITY`, `UNSUPPORTED_FPS`), `fps_warning`, `fps_warning_message` and `recommended_fps`.
These fields are not in the result response itself.

### 5.4 Videos and files

- `GET /api/app/video/{request_id}?type=output` (annotated video) or `type=input` (uploaded video)
- `GET /api/app/artifact/{request_id}/{name}` where `name` is `report.json`, `v5_report.json`,
  `summary.xlsx`, `ball_track_debug.png`, `ball_2d_kalman_debug.png`, `ball_3d_kalman_debug.png`,
  `line_calibration_debug.png`, `homography_debug.png` or `release_debug.png`

These also need the `X-API-Key` header. If your video player or image widget cannot send headers,
download the file first.

## 6. Errors

Format: `{ "success": false, "message": "..." }`

| Code | Meaning |
|---|---|
| 400 | `player_id` or file missing or invalid, wrong file type, unreadable video |
| 401 | Missing or wrong API key |
| 404 | Unknown `validation_id` or `request_id`, or file not ready |
| 409 | Another setup check is running |
| 413 | File too large |
| 500 | Server error, for example storage full |
| 503 | API key not configured on the server |

## 7. Developer checklist

- [ ] API key stored securely, HTTPS only
- [ ] Original video uploaded, frame rate unchanged
- [ ] Setup check done, bowling blocked until `setup_ready` is `true`
- [ ] 30 FPS warning popup
- [ ] `NOT_MEASURED`, `FAILED`, `409` and network errors handled
- [ ] Polling has a timeout and a retry button
