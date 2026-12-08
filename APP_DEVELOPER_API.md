# Cricket Ball Speed: Mobile App API Guide

This is the complete contract for the app routes (`/api/app/...`). Example responses for every case are in the
`samples/` folder (section 8).

## 1. Connection

**Design:** Android app -> your PHP backend -> this server. Only PHP holds the API key. Never put the key in the
APK or in source control.

| Item | Value |
|---|---|
| Base URL | `<TEST-SERVER-URL>` (separate URL and key for Test and Live) |
| Authentication | Header `X-API-Key: <API_KEY>` on every `/api/app/...` request |
| `player_id` | Required. Letters, numbers, `-` or `_`, maximum 64 characters |
| `operator_id`, `device_id`, `venue_id` | Same rule. Send all three on the setup check and on every delivery |
| Video formats | `.mp4`, `.mov`, `.avi`, `.webm`, maximum 200 MB |
| Health check | `GET /health` (no key): `{"status": "healthy", "service": "cricket-ball-speed", "version": "2.0.0"}` |

`/health` only shows that the server is running, not which code is on it. To check the latest code is deployed,
call `GET /api/app/setup-validation/status?player_id=test` with the key: it must return `200`.

Do not use the website routes (`/api/setup-validation...`, `/api/video/...`).

### Endpoints

| Method and path | Purpose |
|---|---|
| `POST /api/app/setup-validation` | Upload a camera setup test video |
| `GET /api/app/setup-validation/{validation_id}` | Progress, then PASS or FAIL |
| `GET /api/app/setup-validation/{validation_id}/preview` | Diagnostic picture |
| `GET /api/app/setup-validation/status?player_id=` | A player's latest setup status |
| `POST /api/app/analyze` | Upload a delivery |
| `GET /api/app/result/{request_id}` | Speed result |
| `GET /api/app/video/{request_id}?type=input\|output` | Uploaded or annotated video |
| `GET /api/app/artifact/{request_id}/{name}` | Report and debug files |

## 2. App flow

1. **Camera setup check** (each time the camera is placed or moved): upload a short test video.
   Allow bowling only when `setup_ready` is `true`.
2. **Each delivery:** record, upload with the `validation_id`, poll for the result, show the speed or the reason.

The app only records, uploads and shows what the server returns. All decisions come from the server.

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
| 59 or more (60, 120, 240) | passes | every frame is analysed (120 recommended) |
| 33 to 58 | **fails** | every frame is analysed |
| 32 or lower (25, 30) | **fails** | every frame is analysed, with a low-quality warning |

The speed engine reads the whole video, frame by frame, at any frame rate. A speed is returned only when the
ball track passes the engine's checks.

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

`POST /api/app/setup-validation` (multipart form: `player_id`, `file`, `operator_id`, `device_id`, `venue_id`)

```bash
curl -X POST <TEST-SERVER-URL>/api/app/setup-validation \
  -H "X-API-Key: <API_KEY>" -F "player_id=PLAYER123" -F "venue_id=GROUND1" -F "device_id=PHONE1" \
  -F "operator_id=OP1" -F "file=@setup.mp4"
```

Response `202`:

```json
{ "success": true, "validation_id": "835a9d60359a45e6bbd85068a882906d", "player_id": "PLAYER123",
  "operator_id": "OP1", "device_id": "PHONE1", "venue_id": "GROUND1", "job_status": "QUEUED" }
```

The file field is `file` here, but `video` in the speed API.

### 4.2 Progress and queue

`GET /api/app/setup-validation/{validation_id}`. Poll every 2 seconds until `job_status` is `COMPLETED`.

| `job_status` | Meaning | Show |
|---|---|---|
| `QUEUED` | Waiting. `queue_position` is its place (1 = next) | "Waiting, position N" |
| `PROCESSING` | Being checked. `progress_pct` (0 to 100) and `stage` (text) move on | Progress bar and `stage` |
| `COMPLETED` | Finished. Read `validation_status` and `setup_ready` | PASS or FAIL screen |

Checks run one at a time in upload order. The queue holds 20 checks (server setting); when full, the upload
gets `429`: retry after a few seconds. One check has a 600 second time limit, not counting waiting time.
Queued checks survive a server restart.

### 4.3 Result fields

| Field | Meaning |
|---|---|
| `success` | The request worked. It is **not** the PASS or FAIL decision |
| `validation_status` | `PASS` or `FAIL` (`null` until completed) |
| `setup_ready`, `can_start_analysis` | `true`: bowling is allowed now. Decide the screen from this |
| `setup_validity` | `VALID`, `EXPIRED`, `SUPERSEDED`, or `null` (not passed) |
| `validation_timestamp`, `expires_at` | UTC, ISO 8601. `expires_at` exists only for a passed check |
| `failure_reasons` | List of texts. Show all of them |
| `checks` | Ten checks, each with `label`, `status` (`PASS`/`FAIL`), `reason`, `details` |
| `error` | Set when the video could not be processed |
| `test_video` | `fps`, `resolution`, `duration_seconds`, `frames`, `fps_warning`, `fps_warning_message` |
| `diagnostics.preview_image` | Preview URL, or `null`. Needs the API key |
| `player_id`, `operator_id`, `device_id`, `venue_id` | As uploaded |
| `queued_at`, `attempts`, `verification` | Information only |

The ten checks (all must be `PASS`). One cause often fails several of them.

| Key | `label` | What the user can do |
|---|---|---|
| `near_wicket` | Near wicket - 3 stumps + 2 bails | Show the whole near wicket, both bails on |
| `far_wicket` | Far wicket - 3 stumps + 2 bails | Show the whole far wicket, both bails on |
| `near_crease` | Near popping crease | Make the near crease lines clear and visible |
| `far_crease` | Far popping crease | Make the far crease lines clear and visible |
| `middle_stump_alignment` | Middle stump alignment | Stand the camera behind the middle stump |
| `camera_alignment` | Camera alignment | Correct height, distance and viewing angle |
| `camera_stability` | Camera stability | Use a tripod and do not touch the phone |
| `video_quality` | Focus, exposure and FPS | 1080p, 60 FPS or more, sharp, well lit |
| `metric_calibration` | Metric calibration | Both wickets and creases clearly visible |
| `continuous_verification` | Continuous verification | Hold a good view for at least 5 seconds |

### 4.4 Preview image

`GET /api/app/setup-validation/{validation_id}/preview` returns `image/jpeg`. Send the API key header, so PHP
fetches it and gives the app its own URL.

### 4.5 Player's latest status

`GET /api/app/setup-validation/status?player_id=PLAYER123`

```json
{ "success": true, "player_id": "PLAYER123", "setup_status": "READY", "setup_ready": true,
  "validation_id": "...", "validation_timestamp": "...", "expires_at": "..." }
```

| `setup_status` | Meaning |
|---|---|
| `NOT_CHECKED` | No check yet |
| `VALIDATING` | A check is waiting or running |
| `READY` | Passed and usable |
| `NOT_READY` | Failed |
| `EXPIRED` | Passed, but too old |
| `SUPERSEDED` | Passed, but the same camera was checked again |

It shows the last check uploaded under this `player_id`. To approve a setup, use its own `validation_id`.

### 4.6 Ownership, expiry and re-checking

- **With `venue_id` and `device_id`:** the setup belongs to that camera. Any player may bowl on it.
- **Without both:** the setup belongs to the `player_id` that checked it.
- If `operator_id` was sent with the check, the same `operator_id` must be sent with each delivery.
- An id that was not sent with the check is not enforced.
- A passed check is valid for **4 hours** (server setting). After that: `setup_validity` is `EXPIRED`,
  `setup_ready` is `false`, and a delivery gets `412 SETUP_EXPIRED`.
- A new check of the same setup replaces the old one immediately, even if the new one fails.
- Check again when the camera or tripod moves; zoom, lens, resolution, FPS or orientation changes; stumps or
  creases move; the device or venue changes; light changes strongly; or a delivery returns `Stumps failed`.
  **The server cannot see these changes by itself.**

## 5. Speed API

### 5.1 Upload a delivery

`POST /api/app/analyze` (multipart form: `player_id`, `video`, `validation_id`, and the same `operator_id`,
`device_id`, `venue_id` as the setup check)

```bash
curl -X POST <TEST-SERVER-URL>/api/app/analyze \
  -H "X-API-Key: <API_KEY>" -F "player_id=PLAYER123" -F "validation_id=<VALIDATION_ID>" \
  -F "venue_id=GROUND1" -F "device_id=PHONE1" -F "operator_id=OP1" -F "video=@ball.mp4"
```

Response `202`:

```json
{ "success": true, "request_id": "73e22f3908a741559fe5630b72a32884",
  "player_id": "PLAYER123", "status": "PROCESSING", "setup_validation_id": "..." }
```

**`validation_id` is mandatory on the Test server.** (On a server where it is not switched on, it is optional,
but a `validation_id` that is sent is always checked.) A refused upload gets `412`:

```json
{ "success": false, "message": "The camera setup validation has expired. Validate again.", "code": "SETUP_EXPIRED" }
```

| `code` | Meaning | App action |
|---|---|---|
| `SETUP_REQUIRED` | No `validation_id` was sent | Open the setup check |
| `SETUP_UNKNOWN` | No such app setup check | Run a new check |
| `SETUP_NOT_COMPLETED` | The check is still queued or running | Wait, then upload again |
| `SETUP_FAILED` | The check did not pass | Fix the setup, check again |
| `SETUP_MISMATCH` | Different player, operator, device or venue | Send the same ids as the check |
| `SETUP_SUPERSEDED` | The same setup was checked again | Use the newest `validation_id` |
| `SETUP_EXPIRED` | Older than the validity time | Run a new check |

The server does not reuse the setup's calibration: each bowling video is calibrated from its own frames.

### 5.2 Result

`GET /api/app/result/{request_id}`. Poll every 2 to 3 seconds until `status` is no longer `PROCESSING`.

Videos are analysed one at a time; further uploads wait. While waiting or running the response is only
`status: PROCESSING` (**no percentage or queue position** for speed), so show a spinner. Jobs are saved on the
server, so ask again later with the same `request_id`.

| `status` | `speed_type` | Meaning |
|---|---|---|
| `PROCESSING` | absent | Waiting or running |
| `COMPLETED` | `MEASURED` | A speed was measured |
| `COMPLETED` | `NOT_MEASURED` | No speed. A normal outcome; `message` says why |
| `FAILED` | absent | The video could not be analysed (`success` is `false`) |

| Field | Use |
|---|---|
| `speed.release_kmh`, `speed.release_mph` | The speed to show. `null` when not measured |
| `speed.uncertainty_kmh` | Plus/minus margin |
| `speed.confidence` | 0 to 1 |
| `quality_score` | 0 to 100 |
| `message` | Reason when not measured. `Stumps failed`: record again with both wickets visible |
| `speed.along_pitch_average_kmh` | Always `null`. Do not use |
| `publishable`, `publish_blockers` | See 5.3 |
| `input_video_url`, `output_video_url`, `json_report_url`, `outputs` | Files (need the API key) |

For `FAILED`, show your own short text ("Could not analyse this video, please record again") and only log
`message`: it is a technical text. Never show an old or zero speed when no speed was measured.

### 5.3 Publishing a speed

| `publishable` | `publish_blockers` | Meaning |
|---|---|---|
| `true` | `[]` | Measured, and the bowler was seen releasing the ball |
| `false` | `["BOWLER_RELEASE_NOT_CONFIRMED"]` | A speed exists, but it may not be a real delivery (for example a hand throw) |
| `false` | `["NOT_MEASURED"]` | No speed |

**Publish a speed automatically only when `publishable` is `true`.** Otherwise treat it as unconfirmed and have
an operator check the video. Results analysed before this field existed do not have it.

### 5.4 Report details (optional)

`json_report_url` returns a JSON report that also has `source_fps`, `video_quality_status`
(`ACCEPTABLE` or `LOW_QUALITY`), `fps_warning`, `fps_warning_message`, `recommended_fps`, `stumps_detected`,
`stump_validation` and `warnings`. These fields are not in the result response itself.

### 5.5 Videos and files

- `GET /api/app/video/{request_id}?type=output` (annotated video) or `type=input` (uploaded video)
- `GET /api/app/artifact/{request_id}/{name}` where `name` is `report.json`, `v5_report.json`,
  `summary.xlsx`, `ball_track_debug.png`, `ball_2d_kalman_debug.png`, `ball_3d_kalman_debug.png`,
  `line_calibration_debug.png`, `homography_debug.png` or `release_debug.png`

These also need the `X-API-Key` header.

## 6. Errors

Format: `{ "success": false, "message": "..." }` (`412` also has `code`).

| Code | Meaning | Retry? |
|---|---|---|
| 400 | `player_id` or file missing or invalid, wrong file type, unreadable video | After a fix |
| 401 | Missing or wrong API key | After a fix |
| 404 | Unknown `validation_id` or `request_id`, or file not ready | No |
| 412 | Camera setup not accepted for this delivery (see `code`, 5.1) | After a new or correct setup check |
| 413 | File too large | With a smaller file |
| 429 | Setup check queue is full | Yes, after a few seconds |
| 500 | Server error, for example storage full | Yes, later |
| 503 | API key not configured on the server | Tell us |

## 7. PHP backend requirements

1. Keep the API key only on the PHP server. Use a separate URL and key for Test and Live.
2. Forward the multipart upload with all fields, and pass status codes and JSON through unchanged.
3. Take `player_id`, `operator_id`, `device_id`, `venue_id` from your logged-in session, not from values the
   app can edit.
4. Send `validation_id` plus the same operator, device and venue with every delivery.
5. Store who owns each `validation_id` and `request_id`, and check it on every read. This server does not know
   your users: anyone holding the key can read any id.
6. Preview, video and report URLs point to this server and need the key. Fetch them in PHP and give the app
   your own URLs.
7. Check PHP `upload_max_filesize`, `post_max_size`, web server body size and timeouts (our limit is 200 MB).
8. Do not keep the app's request open while a video is analysed. Upload, return the id, then poll.

## 8. Sample responses

Each file has `request`, `http_status` and `response`.

| Case | Files in `samples/` |
|---|---|
| Upload accepted, queue, progress, queue full | `camera_setup/02` to `06` |
| PASS and ready status (with preview picture) | `camera_setup/07`, `08` |
| FAIL reasons: stumps, creases, alignment, stability, 30 FPS, far wicket | `camera_setup/09` to `15` |
| Replaced and expired setup | `camera_setup/16` to `19` |
| Delivery refused, all seven `412` codes | `speed/01` to `07` |
| Delivery accepted and processing | `speed/08`, `09` |
| Speed publishable and not publishable | `speed/10`, `11` |
| Not measured, failed, report fields | `speed/12` to `15` |
| Other errors | `errors/` |

These are real responses of the latest code, produced on our development machine with **computer-generated
videos and stand-in detectors**. Use them to build parsing and screens. They are not accuracy evidence.

## 9. Developer checklist

- [ ] API key only in PHP, HTTPS only
- [ ] Original video uploaded, frame rate unchanged
- [ ] Setup check done, bowling blocked until `setup_ready` is `true`
- [ ] `QUEUED`, progress and every failure reason shown
- [ ] 30 FPS warning popup
- [ ] `validation_id` and the setup ids sent with every delivery
- [ ] `NOT_MEASURED`, `FAILED`, `412`, `429` and network errors handled
- [ ] Speed published only when `publishable` is `true`
- [ ] Polling has a timeout and a retry button
