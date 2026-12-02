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
- MyASUS UI language set to **English** (UI automation matches English labels such as `User Center`, `Member exclusive coupons`, `Redeem`, and `Redemption successful`).
- Python 3.11+ (uses Python standard library only; no third-party `pip` packages required on `main`) and Windows PowerShell (`powershell.exe`).
- Must run inside the **same interactive Windows login session and privilege level** as `AsusMyASUS.exe` (not as a Windows service).
- The console binds strictly to `127.0.0.1` with Origin checks on `POST` routes; do not expose it to a LAN or public network.

## Setup

### 1. Prerequisites Check & Clone

```powershell
git clone https://github.com/Larcel09/redeem-console.git
cd redeem-console

python --version
powershell -NoProfile -Command "$PSVersionTable.PSVersion"
```

Make sure **MyASUS** is installed and you are already signed in to your ASUS account inside the app.

### 2. Initialize Target Configuration (`daemon_config.json`)

Running `myasus_daemon.py` creates `daemon_config.json` automatically (gitignored). You can set your initial target from PowerShell before opening the UI, or change it anytime later from the web console:

```powershell
python myasus_daemon.py switch --sn "<YOUR_SN>" --model "<YOUR_MODEL>" --cn "<YOUR_CN>"
python myasus_daemon.py config
```

Configuration fields in `daemon_config.json`:

| Key | Default / Example | Description |
|---|---|---|
| `sn` | `""` | Target device Serial Number |
| `model` | `""` | Target device Model name (patched into `CurrentDeviceModel`) |
| `cn` | `""` | 4-character Check Number (`CN`) |
| `discover_models` | `[]` | Optional extra model strings to scan for `UserCenterPluginModel` |
| `interval` | `0.003` | Patch watch interval in seconds (`3ms`) |
| `guard` | `false` | If `true`, automatically launches MyASUS when not running |
| `python` / `pythonw` / `engine` / `log` / `stdout_log` | Auto-detected | Paths to Python executables, `auto_inject.py`, and log files |

### 3. Start the Inject Daemon

Choose **one** of the following options:

- **Option A — Manage from the Web Console or manually**:
  Start the web console in Step 4 and click **Start Daemon**, or run manually in a separate terminal:
  ```powershell
  python myasus_daemon.py start
  ```
  Useful daemon management commands:
  ```powershell
  python myasus_daemon.py status
  python myasus_daemon.py stop
  ```

- **Option B — Auto-start on Windows login (Startup `.vbs`)**:
  ```powershell
  python myasus_daemon.py install
  ```
  This writes `MyASUS-Inject-Daemon.vbs` into `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\` (using `pythonw.exe` with no console window) and launches the daemon immediately.
  To disable auto-start and stop the daemon:
  ```powershell
  python myasus_daemon.py uninstall
  ```

### 4. Start the Local Web Console

```powershell
python myasus_dashboard.py --port 8765
```

Open `http://127.0.0.1:8765` in your browser.

### 5. Optional Standalone CLI Usage

- **Run `redeem_loop.ps1` via daemon CLI**:
  ```powershell
  python myasus_daemon.py redeem --cn "<YOUR_CN>" --attempts 30 --background
  ```
- **Run `auto_inject.py` directly (without daemon)**:
  ```powershell
  python auto_inject.py --sn "<YOUR_SN>" --model-override "<YOUR_MODEL>" --interval 0.003
  ```
- **Run `watch_all_models.py` (when MyASUS spawns extra `UserCenterPluginModel` instances)**:
  Find the `AsusMyASUS.exe` PID in the dashboard's **MyASUS** card (or via `python myasus_daemon.py status`), then run:
  ```powershell
  python watch_all_models.py --pid <ASUSMYASUS_PID> --sn "<YOUR_SN>" --model "<YOUR_MODEL>"
  ```

### Troubleshooting Setup

- **Inject Status stays on `Waiting to inject...`**: Make sure MyASUS is open and logged in, check that **Daemon** and **Engine** show green PIDs, and inspect `auto_inject.log` / `daemon.log`. If MyASUS runs elevated, run Python from an elevated terminal as well.
- **Coupons page shows "There are no events or coupons available"**: Wait a few seconds after `Inject Status` turns green, click **Switch Target** to restart the engine and re-scan, or run `watch_all_models.py`.
- **Repeated `MemberToken` / `We're experiencing an issue on the backend` errors**: The worker backs off automatically (up to `15s`) and stops after `maxBackendFail` (default `10`) consecutive backend/rate-limit errors. Pause and retry later rather than hammering the endpoint, and verify your MyASUS login session is active.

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
