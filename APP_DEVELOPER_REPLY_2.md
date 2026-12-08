# Reply 2: integration approval and production requirements

Hi,

Thank you for approving the flow. We agree with it, including the 4-hour validity. Android only presents what
the backend returns. Endpoint details are in the updated `APP_DEVELOPER_API.md`.

## Your 7 requirements

| # | Requirement | Status |
|---|---|---|
| 1 | Setup validation queue | **Built.** One check runs at a time, others wait (`QUEUED`, `queue_position`). Up to 20, then `429` |
| 2 | Operator, device, venue ownership | **Built.** PHP must send all three ids, on the check and on every delivery |
| 3 | 4-hour validity and revalidation | **Built.** `expires_at`, `setup_validity`. A new check of the same camera replaces the old one |
| 4 | `validation_id` in the speed API | **Built.** Refused with `412` and a `code`. Mandatory once we switch it on for the server |
| 5 | Secure result and preview access | **Built on our side**, with a PHP duty (below) |
| 6 | Real cricket-ground PASS and FAIL reports | **Pending.** Needs real recordings on the Test server |
| 7 | False-positive speeds from non-cricket videos | **Investigated, partly prevented** (below) |

"Built" means implemented and covered by automated tests on our development machine. It is **not yet
deployed** to the Test server.

Two limits of requirement 3 and 4:

- The server cannot see that a camera was moved or its settings changed. The operator must run a new check.
- If one of `operator_id`, `device_id`, `venue_id` is not sent with the check, it is not enforced.

## 5. Result and preview access

- Every `/api/app/...` request needs the server API key.
- The website routes, which need no key, no longer return mobile app reports or previews.
- The server does not know your users. **PHP must check that the logged-in operator owns a `validation_id`
  or `request_id` before returning anything for it.**

## 7. False-positive investigation

We ran ball movements that are not bowling through the speed engine, on a pitch view where both wickets pass,
with no bowler. Stump and ball detectors were stand-ins, so this tests the engine rules, not the AI models.

| Movement | Engine result | `publishable` |
|---|---|---|
| Hand throw from mid-pitch | **MEASURED 55.2 km/h** (false positive) | `false` |
| Slow underarm toss | **MEASURED 41.3 km/h** (false positive) | `false` |
| Ball rolled along the ground | not measured | `false` |
| Throw back towards the far end | not measured | `false` |
| Object crossing the pitch sideways | not measured | `false` |
| Video without both wickets in the first 20 frames | not measured (`Stumps failed`) | `false` |

**New in the result response:** `publishable` and `publish_blockers`. A speed is publishable only when it is
measured **and** the bowler was seen releasing the ball. Existing fields are unchanged.

**This reduces false results but does not prove a video is genuine cricket:**

- A person throwing the ball with a bowler-like movement could still pass.
- We do not yet know how often a real bowler is missed (a real delivery marked `false`).
- It has not been tested on real non-cricket footage.

So until the real-ground test: publish automatically only if `publishable` is `true`, and have an operator
review everything else.

## PHP integration requirements

1. Keep the API key only on the PHP server. Use separate URL and key for Test and Live.
2. Proxy these:
   - `POST /api/app/setup-validation`, `GET /api/app/setup-validation/{id}`, `.../{id}/preview`, `.../status`
   - `POST /api/app/analyze`, `GET /api/app/result/{id}`, `.../video/{id}`, `.../artifact/{id}/{name}`
3. Take `player_id`, `operator_id`, `device_id`, `venue_id` from your authenticated session, not from
   values the app can edit. Letters, numbers, `-` or `_`, maximum 64.
4. Send `validation_id` plus the same operator, device and venue with every delivery.
5. Store who owns each `validation_id` and `request_id`, and check it on every read.
6. Preview, video and report URLs in our responses point to our server and need the key. Fetch them in PHP
   and give the app your own URLs.
7. Pass our status codes and JSON through unchanged: `202`, `400`, `401`, `404`, `412`, `413`, `429`, `503`.
8. Your 190 MB limit can stay (ours is 200 MB). Check PHP `upload_max_filesize`, `post_max_size`, web server
   body size and timeouts.
9. Poll setup checks every 2 seconds and speed results every 2 to 3 seconds. Handle `QUEUED`.

## Compatibility

- Existing speed upload and result requests work as before. The new request fields are optional and the new
  response fields are additions. Older results stay readable.
- **The speed engine itself has changed** (no fallback speed, wickets needed in the first 20 frames). Some
  videos that returned a speed before may now return `NOT_MEASURED`, and `along_pitch_average_kmh` is always
  `null`. Please test this on the Test server before the Live server is updated.

## Server information

| Item | Value |
|---|---|
| Test server URL | To follow |
| API key | Will be sent separately and securely, for PHP only |
| Latest endpoints deployed | Not yet. We will confirm |
| Authenticated status response | We will paste the real Test server output after deployment |

Check after deployment:

```
GET /api/app/setup-validation/status?player_id=test      (header X-API-Key)
```

Expected for a player with no checks (expected, not yet a Test server result):

```json
{ "success": true, "player_id": "test", "setup_status": "NOT_CHECKED", "setup_ready": false,
  "validation_id": null, "validation_timestamp": null, "expires_at": null }
```

## Release gate

Agreed: no production bowling unlock until ownership, expiry, setup enforcement and real-ground validation are
confirmed on the Test server.
