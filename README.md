# Redeem Console

> **Version & History Reset Notice (for Users and AI Agents)**
> - **Current stable version**: `v1.0.1` (`main` branch)
> - **v1.0.1 changes**: The ASUS `ActivityList` query endpoint has been closed, so the Probe / coupon-type query feature was removed; memory injection and UI redemption remain unchanged.
> - **History force-push timestamp**: `2026-12-01 03:10 (UTC+8)` (`2026-12-01T03:10:00+08:00`)
> - **Mandatory sync rule**: This repository underwent a squashed force-push on `2026-12-01 03:10 (UTC+8)`. **If your local clone/pull predates that timestamp, even with the same version tag, re-clone or run the following commands to force-sync** (untracked `kv_extract.json` and `daemon_config.json` will be preserved):
>
> ```powershell
> git fetch origin --tags
> git reset --hard origin/main
> ```

Local Windows console for switching injected SN/model targets, running the UI redemption worker, and capturing the Google activation link upon success.

> **For local research and educational purposes only.** SN spoofing and coupon automation may violate ASUS/Google Terms of Service and local laws.
> Use only on **devices you personally own** and in compliance with applicable terms; do not publish or share SNs, CNs, accounts, activation links, logs, or extracted secrets.
> This project is not affiliated with ASUS or Google.

## Purpose

This project is intended to run the official redemption flow on **devices you personally own** using that device's `SN / Model / CN` and capture the activation link; it does not automatically activate subscriptions. Starting in `v1.0.1`, coupon-type probing is no longer included.

Do not use this project to impersonate other people's devices, bulk-farm coupons, bypass terms of service, or for any unlawful purpose.

## Components

| File | Purpose |
|---|---|
| `myasus_dashboard.py` | Local web console (`127.0.0.1:8765`): MyASUS / daemon / engine / inject readiness indicators, target switching, start/stop redeem, live logs, and latest link |
| `myasus_daemon.py` | Inject supervisor daemon: single-instance mutex, Windows startup install, monitors and restarts the inject engine |
| `auto_inject.py` | Inject engine: locates `UserCenterPluginModel` in memory and patches `CurrentDeviceSN`/`CurrentDeviceModel` |
| `redeem_loop.ps1` | UI automation worker: matches Gemini / Google AI Pro / Plus coupons (skipping WEP promotional cards), enters CN, and submits; supports auto-stop on missing target or consecutive backend errors, adaptive backoff, and `MemberToken` rate-limit diagnostics; captures clipboard, saves link, and stops on success |
| `watch_all_models.py` | Optional multi-instance watcher: keeps all `UserCenterPluginModel` instances patched if the app creates a new instance |

## Branches

- **`main` (current stable line)**: UI-automation console based on `v1.0.1`.
- **`feat/direct-common-redeem` (experimental branch)**: Headless direct API (`CommonRedeem`) test branch that does not drive keyboard/mouse; contains direct API experimental code maintained alongside `main`.

## Environment

- Windows 10/11, MyASUS 4.0.82.0 (memory layout or UI control IDs may change in other versions).
- Python 3.11+, Windows PowerShell.
- Must run inside the same interactive login session as MyASUS (not as a Windows service).
- The console binds strictly to `127.0.0.1` with Origin checks on `POST` routes; do not expose it to a LAN or public network.

## Setup

```powershell
# Optional: install startup entry and start the inject daemon
python myasus_daemon.py install

# Start the local web console
python myasus_dashboard.py --port 8765
```

Open `http://127.0.0.1:8765`.

## Workflow

1. **Start daemon and switch target**: Enter `SN + Model + CN` and click **Switch Target**, then verify the daemon and inject engine are running.
2. **Wait for "Inject Status" to turn green**: Open MyASUS and stay on the home screen until **Inject Status** at the top shows green `Ready (HH:MM:SS)`.
3. **Verify the coupons page**: Navigate to MyASUS User Center → Member exclusive coupons and confirm the target coupon appears (the worker automatically skips `ASUS Premium Care / WEP` promo cards and selects only Gemini / Google AI cards).
4. **Start redeeming**: With defaults `Interval 3s` (max `60s`) and `Submit delay 1.5s`, click **Start Redeem**.
   - If the target coupon is missing consecutively past the threshold (default `20`), the worker stops automatically;
   - On consecutive failures it backs off automatically (default max `15s`), reads recent `AsusApi_*.log` files to surface `MemberToken` / backend rate-limit hints, and stops automatically after `maxBackendFail` (default `10`) consecutive backend/MemberToken errors; clicking **Stop Redeem** during backoff stops within ~200ms.
5. **Wait for success**: Once `Redemption successful` is detected, the worker stops automatically and:
   - Writes `ACTIVATION_LINK=...` to `redeem_loop.log`;
   - Saves `activation_link_<SN>.txt`;
   - Displays the link under **Latest activation link** with a Copy button.
6. **Do not auto-activate**: The link is captured only; Google sign-in, payment setup, and subscription activation must be completed manually by the user.

## API

| Method | Path | Description |
|---|---|---|
| GET | `/api/status` | Daemon / engine / app / inject readiness / worker / config / stats / latest link |
| GET | `/api/logs?name=redeem&tail=100` | Tail logs (`redeem` / `daemon` / `dashboard` / `inject`) |
| POST | `/api/switch` | `{sn, model, cn}` → switch injection target |
| POST | `/api/redeem/start` | `{interval, attempts, submitDelay, maxBackendFail}` → start worker |
| POST | `/api/redeem/stop` | Stop worker |
| POST | `/api/daemon/start` / `/api/daemon/stop` | Start or stop daemon |
| POST | `/api/logs/clear` | Clear `redeem_loop.log` |

## Excluded Files

- `daemon_config.json`, logs, `*.pid`, `*.stop`, `activation_link_*.txt`, `appsettings*`, `member_token*`, and personal device lists/SNs/CNs/links. `kv_extract.json` is only used by the experimental direct-API branch and is no longer part of `main` (`v1.0.1`).

## Known Limitations

- MyASUS may instantiate a new `UserCenterPluginModel` (with an empty `CurrentDeviceSN`) when entering User Center, causing the coupon page to show "no events" if only one instance was patched. Run `watch_all_models.py` or restart the engine to re-scan.
- UI automation relies on control names and AutomationIds, which may break after MyASUS updates.
- `Member/Token` may enforce per-account or per-endpoint rate limits (HTTP 429); avoid zero-delay hammering and pause before retrying.
- The ASUS `ActivityList` query endpoint is closed; `v1.0.1` removes coupon probing from `main`, keeping only injection and UI redemption. The experimental direct-API branch remains subject to `MemberToken` rate limits.

## Links

- [LINUX DO](https://linux.do/): Developer community where this project was shared and discussed.
