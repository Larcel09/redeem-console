# Redeem Console

> **Version Notice (`v1.5.0`)**
> - **Current stable version**: `v1.5.0` (`main` branch)
> - **What's new in `v1.5.0`**:
>   - **Injector & GC safety (`auto_inject.py`, `watch_all_models.py`)**: Live memory-region refresh during discovery, overlap-safe chunk scanning, multi-model discovery across all configured models, `.NET` GC-move guards (`ensure_remote_string` + `is_valid_model_field`) to prevent heap/UIAutomation corruption, automatic same-PID reconnect, and periodic rescan (`--rescan-interval 3.0`) in `watch_all_models.py`.
>   - **Redeem worker reliability (`redeem_loop.ps1`)**: Single-instance mutex (`Local\MyASUS_Redeem_Worker`), exact UWP HRESULT diagnostics (`0x83750007`, `0x83750009`, transport errors) with 100-line UTF-8 log tailing, immediate jittered exponential backoff (`-maxBackoff 30.0`), stop-flag race protection, 4-stage window lookup (`MainWindowHandle` → UIA `ProcessId` → Win32 `EnumWindows` → UIA `Name`) with desktop/session diagnostics, and unhandled-error logging.
>   - **Daemon & Dashboard hardening (`myasus_daemon.py`, `myasus_dashboard.py`)**: Fixed Windows Startup `.vbs` quoting, eliminated duplicate engine logs (`--no-stdout`), safe CLI redeem defaults (`3.0s / 1.5s / 10`), immediate daemon startup/mutex-conflict error reporting, thread-safe logging/rotation with poll-spam suppression, `GET /api/*` local `Host` DNS-rebinding guard, `/api/redeem/start` inject-readiness guard (`force` / `need_force`), and Web UI controls (`Max backend fail`, `API Hint`, multi-log viewer).
>   - **Automated tests (`tests/`)**: Added 25 unit and integration tests covering Python components and PowerShell worker helpers (`pytest -v`).
> - **Removed since `v1.0.1`**: ASUS closed the `ActivityList` query endpoint, so coupon-type probing (`POST /api/probe`, `kv_extract.json`) is not included on `main`.

Local Windows web console for switching injected SN/model targets, running the UI redemption worker, and capturing the Google activation link upon success.

> **For local research and educational purposes only.** SN spoofing and coupon automation may violate ASUS/Google Terms of Service and local laws.
> Use only on **devices you personally own** and in compliance with applicable terms; do not publish or share SNs, CNs, accounts, activation links, logs, or extracted secrets.
> This project is not affiliated with ASUS or Google.

## Purpose

This project is intended to run the official redemption flow on **devices you personally own** using that device's `SN / Model / CN` and capture the activation link; it does not automatically activate subscriptions. Starting in `v1.0.1`, coupon-type probing is no longer included.

Do not use this project to impersonate other people's devices, bulk-farm coupons, bypass terms of service, or for any unlawful purpose.

## Quick Start

### 1. Clone & Launch the App (Main Command)

Open a **normal Windows PowerShell / Terminal** (on your main interactive desktop) with **MyASUS** installed and signed in:

```powershell
git clone https://github.com/Larcel09/redeem-console.git
cd redeem-console
python myasus_dashboard.py --port 8765
```

Open **`http://127.0.0.1:8765`** in your browser. Everything else (target config, daemon start/stop, redemption worker, and live logs) can be managed directly from the web console.

### 2. Standard Workflow (Web Console)

1. **Configure target & start daemon**: Enter `SN`, `Model`, and `CN`, click **Switch Target**, then click **Start Daemon** and confirm both **Daemon** and **Engine** show green PIDs.
2. **Wait for "Inject Status" to turn green**: Keep MyASUS open on the home screen until **Inject Status** shows green `Ready (HH:MM:SS)`.
3. **Verify the coupons page**: Open MyASUS → *User Center* → *Member exclusive coupons* and confirm the target Gemini / Google AI coupon appears (the worker automatically skips `ASUS Premium Care / WEP` promotional cards).
4. **Start redeeming**: With defaults `Interval 3s` (max `60s`), `Submit delay 1.5s`, and `Max backend fail 10`, click **Start Redeem**:
   - `/api/redeem/start` enforces inject readiness by default (`no_app`, `waiting`, `mismatch` return `ok: false`, prompting confirmation with `force: true` for `waiting`/`mismatch`);
   - Stops automatically if the target coupon is missing past the threshold (default `20`) or after `maxBackendFail` (default `10`) consecutive backend/rate-limit errors;
   - Applies immediate jittered exponential backoff (up to `30.0`s) on `MemberToken` / rate-limit / `0x83750007` / `0x83750009` hits and surfaces diagnostics in **API Hint**; clicking **Stop Redeem** stops within ~200ms;
   - Use the **Log** selector (`redeem` / `daemon` / `inject` / `dashboard`) to inspect live logs directly in the console.
5. **Capture link (no auto-activation)**: When `Redemption successful` is detected, the worker stops automatically, logs `ACTIVATION_LINK=...` to `redeem_loop.log`, saves `activation_link_<SN>.txt`, and displays it under **Latest activation link** with a Copy button. Google sign-in, payment setup, and subscription activation must be completed manually by the user.

## Environment & Security

- **OS & App**: Windows 10/11, MyASUS `4.0.82.0` with UI language set to **English** (memory layout or UI control IDs may change in other versions).
- **Runtime**: Python 3.11+ (standard library only; zero third-party `pip` packages required) and Windows PowerShell (`powershell.exe`).
- **Desktop & Privileges**: Must run in the **same interactive Windows desktop session (`desktop='Default'`) and privilege level** as `AsusMyASUS.exe` (not as a Windows service or inside an isolated/sandboxed desktop).
- **Local-only binding**: Binds strictly to `127.0.0.1`, validates local `Host` headers on `GET /api/*` against DNS rebinding, and enforces `Host` / `Origin` / `Referer` checks on `POST` routes; never expose to a LAN or public network.

## Components

| File | Purpose |
|---|---|
| `myasus_dashboard.py` | **Main entry point** — local web console (`127.0.0.1:8765`): MyASUS / daemon / engine / inject readiness indicators, `API Hint` display, target switching, start/stop daemon & redeem (`Max backend fail`), multi-log selector (`redeem` / `daemon` / `inject` / `dashboard`), and latest link |
| `myasus_daemon.py` | Inject supervisor daemon: single-instance mutex, optional Windows startup install, monitors and restarts the inject engine |
| `auto_inject.py` | Inject engine: locates `UserCenterPluginModel` instances across all configured models and keeps `CurrentDeviceSN` / `CurrentDeviceModel` patched with GC-move protection |
| `redeem_loop.ps1` | UI automation worker: single-instance mutex (`Local\MyASUS_Redeem_Worker`), matches Gemini / Google AI Pro / Plus coupons (skipping WEP cards), enters CN, handles UWP/WPF window lookup, HRESULT diagnostics, jittered backoff, and clipboard link capture |
| `watch_all_models.py` | Optional multi-instance watcher: periodically rescans (`--rescan-interval`, default `3.0`s) to keep newly created `UserCenterPluginModel` instances patched |

## Optional / Advanced CLI Usage

All commands below are **optional** — you only need them for headless CLI control, Windows login auto-start, or standalone troubleshooting.

### Environment Check

```powershell
python --version
powershell -NoProfile -Command "$PSVersionTable.PSVersion"
```

### Daemon CLI & Windows Auto-Start

```powershell
# Pre-configure or inspect daemon_config.json (auto-created on first run)
python myasus_daemon.py switch --sn "<YOUR_SN>" --model "<YOUR_MODEL>" --cn "<YOUR_CN>"
python myasus_daemon.py config

# Run or manage the inject daemon without the web console
python myasus_daemon.py start
python myasus_daemon.py status
python myasus_daemon.py stop

# Optional: auto-start daemon on Windows login (writes MyASUS-Inject-Daemon.vbs to Startup folder)
python myasus_daemon.py install
python myasus_daemon.py uninstall
```

### Standalone Worker, Injector & Multi-Instance Watcher

- **Run `redeem_loop.ps1` via daemon CLI**:
  ```powershell
  python myasus_daemon.py redeem --cn "<YOUR_CN>" --attempts 30 --interval 3.0 --submit-delay 1.5 --max-backend-fail 10 --background
  ```
- **Run `auto_inject.py` directly (without daemon)**:
  ```powershell
  python auto_inject.py --sn "<YOUR_SN>" --model-override "<YOUR_MODEL>" --interval 0.003
  ```
  Pass `--no-stdout` alongside `--log <path>` to avoid mirroring logs to stdout (`myasus_daemon.py` sets this automatically).
- **Run `watch_all_models.py` (extra `UserCenterPluginModel` instances)**:
  Find the `AsusMyASUS.exe` PID in the dashboard's **MyASUS** card (or via `python myasus_daemon.py status`), then run:
  ```powershell
  python watch_all_models.py --pid <ASUSMYASUS_PID> --sn "<YOUR_SN>" --model "<YOUR_MODEL>" --rescan-interval 3.0
  ```
  `--rescan-interval` defaults to `3.0`s (`0` disables periodic rescans).

### Configuration Reference (`daemon_config.json`)

Created automatically (gitignored) when saving a target from the web console or running `myasus_daemon.py`:

| Key | Default / Example | Description |
|---|---|---|
| `sn` | `""` | Target device Serial Number |
| `model` | `""` | Target device Model name (patched into `CurrentDeviceModel`) |
| `cn` | `""` | 4-character Check Number (`CN`) |
| `discover_models` | `[]` | Optional extra model strings to scan for `UserCenterPluginModel` |
| `interval` | `0.003` | Patch watch interval in seconds (`3ms`) |
| `guard` | `false` | If `true`, automatically launches MyASUS when not running |
| `python` / `pythonw` / `engine` / `log` / `stdout_log` | Auto-detected | Paths to Python executables, `auto_inject.py`, and log files |

## API

| Method | Path | Description |
|---|---|---|
| GET | `/api/status` | Daemon / engine / app / inject readiness / worker / config / stats / latest link |
| GET | `/api/logs?name=redeem&tail=100` | Tail logs (`redeem` / `daemon` / `dashboard` / `inject`) |
| POST | `/api/switch` | `{sn, model, cn}` → switch injection target |
| POST | `/api/redeem/start` | `{interval, attempts, submitDelay, maxBackendFail, force}` → start worker (`force` optional, default `false`; returns `need_force: true` if inject is `waiting`/`mismatch`) |
| POST | `/api/redeem/stop` | Stop worker |
| POST | `/api/daemon/start` / `/api/daemon/stop` | Start or stop daemon (surfaces immediate startup/mutex conflict errors) |
| POST | `/api/logs/clear` | Clear `redeem_loop.log` |

## Troubleshooting

- **Inject Status stays on `Waiting to inject...`**: Ensure MyASUS is open and signed in, verify **Daemon** and **Engine** show green PIDs, and inspect `auto_inject.log` / `daemon.log`. If MyASUS runs elevated, run Python from an elevated terminal as well.
- **Start Daemon reports `Another myasus_daemon.py instance is already running`**: Another daemon instance (possibly from another folder/checkout) is holding `Local\MyASUS_Inject_Daemon`; run `python myasus_daemon.py stop` in that folder or stop the old `pythonw.exe` process first.
- **`MyASUS is running but its window is not accessible` (e.g. `desktop='exebox-...'`, `root_windows=0`)**: Launch `python myasus_dashboard.py --port 8765` from a normal interactive Windows PowerShell / Terminal on your main desktop (`desktop='Default'`), not from a sandboxed IDE terminal, and make sure the MyASUS window is open (not minimized to tray).
- **Coupons page shows "There are no events or coupons available"**: Double-check `SN` / `Model` spelling, wait a few seconds after `Inject Status` turns green, click **Switch Target** to restart the engine and re-scan, or run `watch_all_models.py`.
- **Repeated `MemberToken` / backend / HRESULT errors (`0x83750007`, `0x83750009`)**:
  - `0x83750007` (`Invalid JSON string`): server returned non-JSON (such as HTTP 429, 504, 5xx, or a WAF page).
  - `0x83750009` (`JSON value not found`): valid JSON response missing the expected token or payload field.
  - Network/transport errors (e.g., `An error occurred while sending the request`) are also surfaced in **API Hint**.
  - The worker engages immediate jittered exponential backoff (up to `-maxBackoff`, default `30.0`s) on the first `MemberToken` / rate-limit / `0x83750007` / `0x83750009` hit and stops automatically after `maxBackendFail` (default `10`) consecutive backend/rate-limit errors. Pause and retry later rather than hammering the endpoint, and verify your MyASUS login session is active.

## Testing

The runtime has zero third-party dependencies. For development/testing with `pytest` installed:

```powershell
pytest -v
python -m py_compile auto_inject.py myasus_daemon.py myasus_dashboard.py watch_all_models.py
```

The test suite covers daemon startup VBS syntax (`cscript.exe`), memory injection GC safety & multi-model discovery, watcher periodic rescan, PowerShell worker HRESULT classification/backoff/mutex/window fallback, and local dashboard security & thread-safe logging.

## Branches

- **`main` (current stable line)**: UI-automation console (`v1.5.0`).
- **`feat/direct-common-redeem` (experimental branch)**: Headless direct API (`CommonRedeem`) test branch that does not drive keyboard/mouse; maintained alongside `main`.

## Excluded Files

- `daemon_config.json`, logs, `*.pid`, `*.stop`, `activation_link_*.txt`, `appsettings*`, `member_token*`, and personal device lists/SNs/CNs/links. `kv_extract.json` is only used by the experimental direct-API branch and is not part of `main` (`v1.5.0`).

## Known Limitations

- MyASUS may instantiate a new `UserCenterPluginModel` (with an empty `CurrentDeviceSN`) when entering User Center, causing the coupon page to show "no events" if only one instance was patched. Run `watch_all_models.py` or restart the engine to re-scan.
- UI automation relies on control names and AutomationIds, which may break after MyASUS updates.
- `Member/Token` may enforce per-account or per-endpoint rate limits (HTTP 429); avoid zero-delay hammering and pause before retrying.
- The ASUS `ActivityList` query endpoint is closed; coupon probing was removed from `main` in `v1.0.1`, keeping only injection and UI redemption. The experimental direct-API branch remains subject to `MemberToken` rate limits.

## License

This project is provided for local research and educational purposes only, "as is", without warranty of any kind. See [DISCLAIMER.md](DISCLAIMER.md) for full terms and usage restrictions.
