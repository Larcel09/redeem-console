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
- Run `python watch_all_models.py --pid <PID> --sn <SN> --model <MODEL>` or restart the engine to re-scan;
- Confirm the target coupon is visible before continuing.

### 3) Start Redemption Worker

```http
POST /api/redeem/start
Content-Type: application/json

{"interval":3,"attempts":0,"submitDelay":1.5,"maxBackendFail":10}
```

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

- `Redemption failed`
- `We're experiencing an issue on the backend`
- `MemberToken` / `CommonRedeem` `429`, `Rate limit exceeded`, or `non-JSON`

the worker backs off exponentially/linearly and automatically stops after `maxBackendFail` (default `10`) consecutive backend/MemberToken failures; you can also stop it manually via:

```http
POST /api/redeem/stop
```

Retry later; do not hammer without intervals.

## Security

- The console binds strictly to `127.0.0.1`, and `POST` routes enforce local `Host` / `Origin` / `Referer` validation; do not expose it to a LAN.
- Do not log or exfiltrate SNs, CNs, ASUS account details, activation links, or logs.
- Any Google sign-in, payment binding, or Subscribe action must be performed/confirmed directly by the user.
