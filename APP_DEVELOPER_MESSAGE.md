# Camera Setup Validation: Test Server handover

Hi,

Thank you for the approval. This package has everything needed for integration and end-to-end testing.

## 1. Your requests

<!-- DEPLOY_STATUS -->
| # | Request | Status |
|---|---|---|
| 1 | Updated `APP_DEVELOPER_API.md` | **Included** |
| 2 | Test Server URL | To follow |
| 3 | API key (PHP only) | Sent separately and securely |
| 4 | Latest endpoints deployed and operational | **Not yet confirmed** |
| 5 | Actual API responses and sample JSON | **Included** in `samples/` (development machine). Test Server responses to follow |
| - | `validation_id` enforcement on the Test Server | **Not yet confirmed** |
| - | Live Server | Unchanged until Test Server testing is complete |
<!-- /DEPLOY_STATUS -->

## 2. What is in this package

| Item | Purpose |
|---|---|
| `APP_DEVELOPER_API.md` | The complete API contract, PHP requirements and checklist |
| `samples/` | Responses for queue, progress, PASS, FAIL, expiry, all `412` codes and speed publication |
| `test_server/` | Responses recorded from the Test Server (present after deployment is verified) |

The files in `samples/` are real responses of the latest code, made with computer-generated videos and stand-in
detectors. They are for parsing and screens, not accuracy evidence.

## 3. Start here (PHP)

1. Store the Test URL and key in PHP configuration only.
2. `GET /api/app/setup-validation/status?player_id=test` with header `X-API-Key` must return `200`.
3. Upload a setup video, poll it, show progress and the PASS or FAIL reasons.
4. Upload a delivery with the `validation_id` and the same operator, device and venue.
5. Poll the result, and publish only when `publishable` is `true`.

## 4. End-to-end test plan

| # | Test | Expected |
|---|---|---|
| 1 | Delivery without `validation_id` | `412 SETUP_REQUIRED` |
| 2 | Good setup video at a real ground | `PASS`, `setup_ready: true` |
| 3 | One bail removed, or camera far off the middle stump | `FAIL` with reasons |
| 4 | 30 FPS setup video | `FAIL` (frame rate) and a warning message |
| 5 | Two phones upload setup checks together | One is `QUEUED` with `queue_position` |
| 6 | Delivery after a `FAIL` | `412 SETUP_FAILED` |
| 7 | Delivery with another `device_id` | `412 SETUP_MISMATCH` |
| 8 | Same camera checked again, old id used | `412 SETUP_SUPERSEDED` |
| 9 | Delivery more than 4 hours after the check | `412 SETUP_EXPIRED` |
| 10 | Normal bowled delivery | `MEASURED` or `NOT_MEASURED` with a reason |
| 11 | Hand throw instead of bowling | `publishable: false` |
| 12 | Delivery where a wicket is hidden at the start | `NOT_MEASURED`, `Stumps failed` |

For any problem, send us the `validation_id` or `request_id`, the time, and the video.

## 5. Known limits (please read)

- **Not yet tested on real ground footage or a real phone.** We need your recordings from the Test Server.
- **No camera calibration file yet.** Without it the focal length is estimated and many deliveries may return
  `NOT_MEASURED`.
- **False speeds are possible.** In our tests with stand-in detectors, a hand throw (55 km/h) and an underarm
  toss (41 km/h) were measured. Both were `publishable: false`. A bowler-like throwing action could still pass,
  and a real delivery could be marked `false`. Keep operator review until real-ground results are known.
- The server cannot see that a camera was moved or its settings changed. The operator must check again.
- The speed result has no progress percentage, only `PROCESSING`.
- Setup checks and speed videos are each processed one at a time. Please tell us the expected number of venues
  working at the same time.
- Reports and preview images are kept with no automatic deletion.

## 6. Compatibility

- Existing speed upload and result paths are unchanged. New response fields are additions.
- **On the Test Server `validation_id` is required**, so an app build that does not send it gets `412`.
- **The speed engine has changed:** no fallback speed, and both wickets are needed in the first 20 frames. Some
  videos that returned a speed before may now return `NOT_MEASURED`, and `along_pitch_average_kmh` is always
  `null`.

## 7. Release gate

No production bowling unlock until ownership, expiry, setup enforcement and real-ground validation are
confirmed on the Test Server. The Live Server stays as it is until then.
