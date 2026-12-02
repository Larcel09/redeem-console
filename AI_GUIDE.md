# AI Operator Guide

You are operating a **local** Redeem Console at `http://127.0.0.1:8765`.

Goal: Given `SN / Model / CN`, switch the injection target, drive the ASUS redemption worker, and return the captured Google activation link to the user upon success. Starting in `v1.0.1`, ASUS has closed the `ActivityList` query endpoint, so this repository no longer includes `POST /api/probe` or `kv_extract.json`.

**Never** open, click, activate, subscribe to, or share the activation link; only capture and return it.

## Prerequisites

- MyASUS is running and signed in.
- The inject daemon (`myasus_daemon.py`) and web console (`myasus_dashboard.py`) are running.

## Standard Workflow

### 1) Switch Injection Target

```http
POST /api/switch
Content-Type: application/json

{"sn":"<SN>","model":"<MODEL>","cn":"<CN>"}
```

Wait for `GET /api/status` to show:
- `config` updated to the target values;
- `inject.ready` is `true` (`inject.state == "ready"`);
- `GET /api/logs?name=daemon` shows a new `engine started` entry.

### 2) Verify Coupons Page

In MyASUS, open `User Center` → `Member exclusive coupons` and confirm the target coupon (Gemini / Google AI Pro or Plus) is visible.

If it shows "There are no events or coupons available":

- The app may have created a new `UserCenterPluginModel` instance with an empty `CurrentDeviceSN`;
- Run `python watch_all_models.py --pid <PID> --sn <SN> --model <MODEL> --rescan-interval 3.0` (default rescan is `3.0`s, `0` disables) or restart the engine to re-scan;
- Confirm the target coupon is visible before continuing.

### 3) Start Redemption Worker

```http
POST /api/redeem/start
Content-Type: application/json

{"interval":3,"attempts":0,"submitDelay":1.5,"maxBackendFail":10,"force":false}
```

Readiness guard (`force` defaults to `false`):
- When `force` is `false`, `POST /api/redeem/start` enforces `inject.ready`:
  - `inject_state == "no_app"` → returns `{"ok": false, "error": "MyASUS is not running", "inject_state": "no_app"}` (cannot proceed without MyASUS running).
  - `inject_state == "waiting"` or `"mismatch"` → returns `{"ok": false, ..., "inject_state": "<state>", "need_force": true}`. Wait for `inject.ready == true` or re-run with `"force": true` only if you intentionally want to bypass the `waiting` / `mismatch` guard.
- `redeem_loop.ps1` holds single-instance mutex `Local\MyASUS_Redeem_Worker` to prevent concurrent workers.

### 4) Poll Progress

```http
GET /api/status
GET /api/logs?name=redeem&tail=50
```

Success indicators (any of):

- `redeem_loop.log` contains `SUCCESS detected`;
- `redeem_loop.log` contains `ACTIVATION_LINK=https://...`;
- `GET /api/status` returns a non-empty `last_link` (scoped to the active `config.sn`).

On success, return `ACTIVATION_LINK` verbatim to the user. Do not open it, copy it into a browser, or click Subscribe.

### 5) Failure Handling

If `GET /api/status` (`stats.api_hint`) or `redeem_loop.log` repeatedly reports:

- `Redemption failed` / `We're experiencing an issue on the backend`
- `MemberToken 429 rate-limit` / `CommonRedeem 429 rate-limit`
- `MemberToken non-JSON/rate-limit (0x83750007)` / `CommonRedeem backend non-JSON (0x83750007)` — UWP `Invalid JSON string` (`0x83750007`), meaning the server returned non-JSON (e.g., HTTP 429, 504, 5xx, or a WAF error page)
- `MemberToken missing JSON field (0x83750009)` / `CommonRedeem missing JSON field (0x83750009)` — UWP `JSON value not found` (`0x83750009`), meaning valid JSON was returned without the expected token/payload field
- `MemberToken backend/network error` / `CommonRedeem backend/network error` — transport or timeout error (e.g., `An error occurred while sending the request`)

the worker engages immediate jittered exponential backoff (up to `-maxBackoff`, default `30.0`s) on the first `MemberToken` / rate-limit / `0x83750007` / `0x83750009` hit and automatically stops after `maxBackendFail` (default `10`) consecutive backend/MemberToken failures; you can also stop it manually via:

```http
POST /api/redeem/stop
```

Retry later; do not hammer without intervals.

## Security

- The console binds strictly to `127.0.0.1`; `GET /api/*` enforces local `Host` (`127.0.0.1`, `localhost`, `::1`) validation against DNS rebinding, and `POST` routes enforce local `Host` / `Origin` / `Referer` validation; do not expose it to a LAN.
- Do not log or exfiltrate SNs, CNs, ASUS account details, activation links, or logs.
- Any Google sign-in, payment binding, or Subscribe action must be performed/confirmed directly by the user.
