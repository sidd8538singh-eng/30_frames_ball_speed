# Reply: Camera Setup Validation integration (WPL Speed Queen Android)

Hi,

Answers to your 11 points are below. Each is marked **Available**, **Not available** (not built yet) or
**To be confirmed** (server information still to be shared). Endpoint details are in `APP_DEVELOPER_API.md`.

**Summary:** the setup check API can be integrated through your PHP backend. The queue, operator/device/venue
association, expiry and the `validation_id` check in the speed API are now built. They still have to be deployed
to the Test server and tested at a real ground.

## 1. Server deployment

| Item | Status |
|---|---|
| Test server URL | To be confirmed |
| Live server URL | To be confirmed |
| Latest code deployed | To be confirmed. Do not assume the app setup endpoints exist until `GET /api/app/setup-validation/status?player_id=test` (with key) returns 200 |
| Health | `GET /health` returns `{"status":"healthy","service":"cricket-ball-speed","version":"2.0.0"}`. It does not prove which code version is running |

Endpoints (same paths on both servers):

```
POST /api/app/setup-validation                       (player_id, file)
GET  /api/app/setup-validation/{validation_id}
GET  /api/app/setup-validation/{validation_id}/preview
GET  /api/app/setup-validation/status?player_id=...
POST /api/app/analyze                                (player_id, video)
GET  /api/app/result/{request_id}
GET  /api/app/video/{request_id}?type=input|output
GET  /api/app/artifact/{request_id}/{name}
```

## 2. Authentication and ownership

- **Available:** server key in the `X-API-Key` header, `player_id`, and optional `operator_id`, `device_id`,
  `venue_id`.
- **Do not put the key in the APK.** Required design: Android -> your PHP backend (your existing user login)
  -> this server. Only PHP holds the key. PHP must fill the ids from the logged-in session, not trust the app.
- **PHP adapter:** it is not part of this server's code, so we cannot confirm it. It would need to forward the
  multipart upload and all fields, the status codes and the JSON, and proxy the preview image.
  `preview_image` points to this server and needs the key, so PHP must replace it with its own URL.

## 3. Validation ownership

- **Available:** a delivery is accepted only if its operator, device and venue match the setup check. With
  `venue_id` + `device_id` the setup can serve any player on that camera; without both it serves only the
  player who checked it.
- **PHP must still protect reads:** anyone holding the server key can read any `validation_id`.
- Do not use `/api/setup-validation/status` (website, global). Approve a setup by its own `validation_id`.
- The website routes `/api/setup-validation...` need no key. Do not use them from the app.

## 4. Multiple users

- **Available:** a server-side queue. Uploads from many venues are accepted and checked one at a time in
  order. `job_status` shows `QUEUED` with `queue_position`.
- The queue holds 20 checks (configurable); beyond that the upload gets `429`.
- Checks are not run in parallel, so waiting time grows with the number of venues. Please tell us the
  expected number of simultaneous venues.
- Speed analysis has its own queue.

## 5. Setup validity

- A passed check is valid for **4 hours** (configurable). The response has `expires_at` and `setup_validity`.
- **One fixed camera can be reused** for many deliveries and players at the same venue when `venue_id` and
  `device_id` are sent.
- A new check of the same setup replaces the old one immediately (`SUPERSEDED`).
- **Revalidate when:** the camera or tripod is moved or bumped; zoom, lens, resolution, FPS or orientation
  changes; stumps or creases are moved or redrawn; the device or venue changes; lighting changes strongly;
  or a delivery returns `Stumps failed`. The server cannot see these changes by itself.

## 6. Link with the bowling speed API

| Question | Answer |
|---|---|
| Does `/api/app/analyze` accept `validation_id`? | **Yes** |
| Does the server reject invalid, expired or mismatched setups? | **Yes**, `412` with a `code` |
| Is it mandatory? | Optional by default so the current Live app keeps working. We can make it mandatory on the Test server (`APP_REQUIRE_SETUP_VALIDATION`) |
| Is the setup calibration reused? | **No.** The speed engine calibrates every bowling video from that video |
| How is setup calibration linked to later videos? | Only by permission: the server records `setup_validation_id` with the delivery. It does not check that the camera is still in the same place |

## 7. Recording requirements

- **FPS:** the setup check needs a measured frame rate of at least 59 FPS (0.5 tolerance, so 59.94 passes).
- **Resolution:** 1920x1080 minimum, portrait or landscape.
- **Preferred:** 1080p at 60 FPS for the setup check. For deliveries 60 or 120 FPS (120 recommended).
- **120 FPS:** supported when the file keeps real timestamps. Slow-motion exports are not supported.
- **Speed API rates:** any frame rate is accepted and the whole video is analysed frame by frame. About 30 FPS
  gets a low-quality warning.
- Upload the original camera file, without compression or re-encoding.

## 8. File size limits (defaults, configurable on the server)

| Endpoint | Limit | Setting |
|---|---|---|
| `/api/app/setup-validation` (use this) | **200 MB** | `APP_MAX_UPLOAD_MB` |
| `/api/app/analyze` | **200 MB** | `APP_MAX_UPLOAD_MB` |
| `/api/setup-validation` (website only) | 500 MB | `MAX_UPLOAD_SIZE_MB` |

The 500 MB in the earlier document was the website route. Your PHP limit of 190 MB is lower than ours, so
**use 190 MB in the app** and check PHP's own upload and timeout settings.

## 9. Progress and failures

- `progress_pct` (0 to 100) and `stage` are available while `job_status` is `QUEUED` or `PROCESSING`.
- The only terminal `job_status` is `COMPLETED`. Pass or fail is in `validation_status` (`PASS`/`FAIL`) and
  `setup_ready`. Processing errors also end as `COMPLETED` + `FAIL`, with `error` set.
- Server time limit: 600 seconds per check, checked between processing stages. Waiting time is not counted.
- Queued and running checks are picked up again after a server restart.
- Retry: `429` and network errors can be retried. `400`, `401`, `413` need a fix first. `412` needs a new or
  correct setup check. After a `FAIL`, correct the setup and record again.
- Retention: reports and preview images are kept with no automatic deletion (this can change). The uploaded
  setup video is deleted after the check.
- Failure examples are in `app_developer_samples/`:
  `fail_fps_30`, `fail_stumps`, `fail_creases`, `fail_alignment`, `fail_stability`, `fail_calibration`.
  One cause usually fails several checks, so show every failed check.

## 10. Cricket video validation

- The setup check is **separate** from bowling video analysis.
- **Not available:** there is no API that detects whether a video is genuine cricket or a bowling delivery.
- Current protection: speed analysis needs both wickets in the first 20 frames and a valid ball track,
  otherwise the result is `NOT_MEASURED` with no speed. This reduces false results but is **not a guarantee**.
- **Publish a speed only when** `status = COMPLETED` **and** `speed_type = MEASURED`. For official results we
  recommend operator review of the annotated video.

## 11. Validation evidence

- **Real cricket-ground PASS and FAIL: not available yet.**
- The files in `app_developer_samples/` are real API responses for **computer-generated test scenes with a
  stand-in stump detector**. Use them for JSON parsing and UI only. They are not accuracy evidence.
- We will record at a real ground and share PASS and FAIL reports with previews from the Test server.
- No camera calibration file (`camera_intrinsics.json`) is in the project yet. Without it the focal length is
  estimated and speed is often `NOT_MEASURED`.

## Unchanged

The setup check is a separate set of endpoints. The existing speed upload and result paths are the same.
Please keep your Live app, PHP workflow, player ownership, history and server routing as they are.
The speed engine itself was updated recently (no fallback speed, wickets needed in the first 20 frames), so
test speed results on the Test server before the Live server is updated.

## Plan

| Who | Task |
|---|---|
| Us | Share Test server URL and key (to PHP only), deploy latest code, confirm with a status call |
| You | PHP proxy, ownership table, Android screens: capability check, record, upload, progress, report |
| You | Send `validation_id` and the setup ids with every delivery; handle `412` and `429` |
| Both | Real ground test on the Test server, then decide on Live |

You can start the PHP proxy and the Android screens on the Test server once we confirm deployment. Please
confirm the 4 hour validity and tell us when the `validation_id` should become mandatory.
