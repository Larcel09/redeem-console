# Critical Bugs & Backend Failure Handling Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Resolve all critical bugs in `redeem-console` (daemon startup VBS syntax, memory injector GC/reconnect/region-refresh bugs, multi-instance watcher rescan, dashboard thread-safety/readiness guard/DNS-rebinding hardening) and upgrade backend failure detection and rate-limit mitigation for ASUS `MemberToken`/`CommonRedeem` (`HRESULT 0x83750007` / `0x83750009`).

**Architecture:** Preserve the zero-third-party-dependency runtime design (Python 3.11+ stdlib + Windows PowerShell + Win32 ctypes + .NET UIAutomation). Add defense-in-depth validation across four boundaries: (1) daemon process/config launch, (2) Win32 memory discovery & GC-safe patching, (3) PowerShell redeem worker diagnostics/backoff/mutex, and (4) local HTTP console guards & UI visibility. Add a `pytest` suite (including a PowerShell test runner) covering every fix via strict RED-GREEN-REFACTOR TDD.

**Tech Stack:** Python 3.11+ (tested on 3.15.2), `ctypes` Win32 API, Windows PowerShell 5.1+ (`UIAutomationClient`), `pytest` 9.x (dev/test only — zero runtime third-party packages).

**Spec / Root Cause Investigation:** Forensic analysis of `AsusApi_20261201..03.log`, `UserCenter_20261203.log`, `SSO_20261203.log`, `auto_inject.log`, `redeem_loop.log`, and `dashboard.log`:
1. **`Redemption failed | ... We're experiencing an issue on the backend`**: Verified in MyASUS logs (`UserCenter_20261203.log` & `AsusApi_20261201..03.log`) that SN injection succeeded (`CheckDeviceRegister <SN>: DeviceRegistered`) and SSO login succeeded, while ASUS remote endpoints `/Member/Token` and `/Redeem/CommonRedeem` returned non-JSON HTTP responses (e.g., 429/504/5xx → `Windows.Data.Json.JsonObject.Parse` throws `Invalid JSON string. HRESULT: 0x83750007`, 60x on MemberToken + 30x on CommonRedeem) or JSON missing expected fields (`JSON value not found. HRESULT: 0x83750009`, 92x) or transport errors (`An error occurred while sending the request`, 1x). Local bugs amplify and mis-handle this: `Classify-AsusApiLines` misses explicit `0x83750007`/`0x83750009`/transport patterns and only tails 30 lines; backoff waits until `consecFail >= 2` with no jitter and 15s cap; `myasus_daemon.py redeem` defaults to aggressive `0.5s` interval; `myasus_dashboard.py` allows starting redeem before `inject.ready == True` (as happened at `01:09:57`, 25s before injection finished at `01:10:22`); and no worker mutex blocks duplicate workers.
2. **Daemon startup VBS bug (`myasus_daemon.py:349`)**: Triple quotes before second `%s` produce invalid VBScript syntax, breaking Windows Startup launch; `spawn_engine()` also ignores `cfg["log"]` and duplicates logs across `auto_inject.log` and `auto_inject.stdout.log`.
3. **Injector bugs (`auto_inject.py`)**: `MemProcess.regions` is never refreshed during 120 discovery attempts; `scan()` has no chunk overlap across 4 MiB boundaries; `model_obj` is rewritten without GC-move validation (risking dangling pointers); `main()` never clears `last_pid` when `run_for_pid()` returns while the PID is still alive (permanent idle deadlock).
4. **Watcher bugs (`watch_all_models.py`)**: Scans `UserCenterPluginModel` only once at startup, lacks GC-move protection for both `sn_obj` and `model_obj`, and spins endlessly if `fields` empties.
5. **Dashboard bugs (`myasus_dashboard.py`)**: Unsynchronized `rotate()`/`log_message()` under `ThreadingHTTPServer` (`WinError 32` risk + 7,200 poll lines/hour bloat); `read_pid()` leaks file handle; `GET /api/*` lacks `Host` DNS-rebinding check; `start_worker()` lacks inject-readiness guard; `stop_worker()` vs `redeem_loop.ps1` startup `redeem.stop` race; UI lacks `maxBackendFail` input and multi-log viewer selector.

## Global Constraints

- Runtime code (`auto_inject.py`, `myasus_daemon.py`, `myasus_dashboard.py`, `watch_all_models.py`, `redeem_loop.ps1`) MUST use Python standard library and built-in Windows PowerShell/.NET assemblies only — no third-party runtime packages.
- Do NOT log, print, hardcode, or commit real SNs, CNs, ASUS account credentials, tokens, or activation links in tests or docs; tests must use synthetic placeholder values (e.g., `TESTSN000000001`, `TESTMODEL`, `ABCD`).
- Preserve existing HTTP API routes (`/api/status`, `/api/logs`, `/api/switch`, `/api/redeem/start`, `/api/redeem/stop`, `/api/daemon/start`, `/api/daemon/stop`, `/api/logs/clear`) and backward-compatible JSON response shapes (`{"ok": bool, ...}`).
- Console binds strictly to `127.0.0.1` by default; `Host` validation allows only `127.0.0.1`, `localhost`, `::1`.
- Never open, activate, or subscribe to captured activation links.

## Review Focus

1. **Multi-line .NET stack traces pushing `MemberToken` out of tail window**: A single `MemberToken` + `CommonRedeem` failure emits 13+ lines in `AsusApi_*.log`; two concurrent failures plus cached API logs exceed 30 lines — `Get-RecentApiHint` must read at least 100 tail lines and still pick the highest-ranked error within the `$since - 2s` cutoff. (Pinned in Task 4, `test_recent_api_hint_reads_past_30_lines`.)
2. **Stale vs fresh `redeem.stop` race on rapid Start → Stop**: Stopping immediately after spawning PowerShell writes `redeem.stop` before the script's startup code runs; `redeem_loop.ps1` must NOT delete a `redeem.stop` file newer than (or within 1s of) process start, while still clearing an old stale flag from a prior run. (Pinned in Task 4, `test_stop_file_race_preserves_fresh_stop_flag`.)
3. **Managed string moved by .NET GC mid-watch**: Both `sn_obj` and `model_obj` reused from managed heap can become invalid after GC compaction; rewriting a stale pointer into `UserCenterPluginModel` corrupts MyASUS memory — both `auto_inject.py` and `watch_all_models.py` must validate readback and recreate an unmanaged remote string before writing. (Pinned in Task 2, `test_run_for_pid_recreates_moved_model_string` & Task 3, `test_watch_recreates_moved_sn_and_model_strings`.)
4. **Premature `POST /api/redeem/start` while injection is `waiting` or `mismatch`**: Firing redeem before `inject.ready == True` wastes ASUS rate-limit quota and triggers failures — `start_worker()` must reject with a clear error unless `force=True` is explicitly provided. (Pinned in Task 5, `test_start_worker_blocks_when_inject_not_ready_unless_forced`.)
5. **VBScript startup launcher with spaces in Python or repo path**: Paths like `C:\Program Files\Python315\pythonw.exe` and `C:\Users\My User\redeem-console\myasus_daemon.py` must produce syntactically valid VBScript that executes cleanly under real `cscript.exe` and passes the exact quoted command string to `sh.Run`. (Pinned in Task 1, `test_build_startup_vbs_valid_syntax_with_spaces`.)

---

### Task 1: Fix MyASUS Daemon Startup VBScript, Engine Logging, and Safe Redeem CLI Defaults

**Files:**
- Modify: `myasus_daemon.py:198-224`, `myasus_daemon.py:342-368`, `myasus_daemon.py:431-510`
- Modify: `auto_inject.py:61-70`, `auto_inject.py:381-396` (add `--no-stdout` flag so daemon doesn't duplicate every log line into both `auto_inject.log` and `auto_inject.stdout.log`)
- Create: `tests/test_myasus_daemon.py`

**Interfaces:**
- Produces in `myasus_daemon.py`:
  - `build_startup_vbs(pythonw: str, script_path: str) -> str`
  - `build_engine_cmd(cfg: dict) -> list[str]`
  - `build_redeem_cmd(cfg: dict, script: str, cn: str, attempts: int = 30, interval: float = 3.0, submit_delay: float = 1.5, max_backend_fail: int = 10) -> list[str]`
- Produces in `auto_inject.py`:
  - `setup_logging(path: str | None, console: bool = True) -> None` and CLI flag `--no-stdout`.

- [ ] **Step 1: Write failing tests in `tests/test_myasus_daemon.py`**

Write tests verifying:
1. `test_build_startup_vbs_valid_syntax_with_spaces`: calls `myasus_daemon.build_startup_vbs(r"C:\Program Files\Python315\pythonw.exe", r"C:\Users\Test User\redeem-console\myasus_daemon.py")`, swaps `CreateObject("WScript.Shell")` with a stub VBScript class in a temp `.vbs` file, executes it with `cscript.exe //NoLogo`, and asserts exit code `0` and captured `cmd == '"C:\\Program Files\\Python315\\pythonw.exe" "C:\\Users\\Test User\\redeem-console\\myasus_daemon.py" start'`, `style == 0`, `wait == False`.
2. `test_build_engine_cmd_passes_log_and_no_stdout`: asserts `build_engine_cmd(cfg)` includes `["--log", cfg["log"], "--no-stdout"]`, plus `--sn`, `--interval`, `--model-override`, `--discover-models` when present.
3. `test_build_redeem_cmd_uses_safe_defaults`: asserts `build_redeem_cmd(cfg, script, "ABCD")` includes `"-interval", "3.0"`, `"-submitDelay", "1.5"`, `"-maxBackendFail", "10"`, `"-maxAttempts", "30"`, `"-cn", "ABCD"`, `"-sn", ...`, `"-model", ...`.
4. `test_setup_logging_no_stdout_writes_only_to_file`: calls `auto_inject.setup_logging(str(log_path), console=False)` and verifies only `FileHandler` is attached (no `StreamHandler` to `sys.stdout`) while log records still land in `log_path`.

- [ ] **Step 2: Run tests to verify RED**

Run: `pytest tests/test_myasus_daemon.py -v`
Expected: FAIL (`AttributeError: module 'myasus_daemon' has no attribute 'build_startup_vbs'`, etc.)

- [ ] **Step 3: Implement minimal fixes in `auto_inject.py` and `myasus_daemon.py`**

- In `auto_inject.py`:
  - Update `setup_logging(path, console=True)` to clear existing handlers on `log` before adding handlers, attach `StreamHandler(sys.stdout)` only when `console` is truthy, and attach `FileHandler` when `path` is truthy.
  - Add `--no-stdout` (`action='store_true'`) to `argparse` in `main()` and pass `console=not args.no_stdout` to `setup_logging`.
- In `myasus_daemon.py`:
  - Add `build_startup_vbs(pythonw, script_path)` returning `'Set sh = CreateObject("WScript.Shell")\r\nsh.Run """%s"" ""%s"" start", 0, False\r\n' % (pythonw, script_path)` and call it from `install()`.
  - Add `build_engine_cmd(cfg)` including `--log cfg["log"]` and `--no-stdout`, and use it in `spawn_engine(cfg)`.
  - Add `build_redeem_cmd(cfg, script, cn, attempts=30, interval=3.0, submit_delay=1.5, max_backend_fail=10)` and wire `--interval`, `--submit-delay`, `--max-backend-fail` CLI flags on the `redeem` subcommand with safe defaults (`3.0`, `1.5`, `10`).

- [ ] **Step 4: Run tests to verify GREEN**

Run: `pytest tests/test_myasus_daemon.py -v`
Expected: 4 PASSED, 0 warnings/errors.

- [ ] **Step 5: Commit Task 1**

```powershell
git add auto_inject.py myasus_daemon.py tests/test_myasus_daemon.py
git commit -m "fix(daemon): repair startup VBS quoting, engine log path, and safe redeem defaults"
```

---

### Task 2: Fix Memory Injection Region Refresh, Chunk Overlap, GC-Safe Model Patching, and Same-PID Reconnect

**Files:**
- Modify: `auto_inject.py:100-122`, `auto_inject.py:189-206`, `auto_inject.py:282-422`
- Create: `tests/test_auto_inject.py`

**Interfaces:**
- Produces in `auto_inject.py`:
  - `MemProcess.refresh_regions() -> list[tuple[int, int, int, int]]`
  - `MemProcess.scan(needle_bytes: bytes, chunk: int = 4 * 1024 * 1024) -> list[int]` (overlap-safe across chunk boundaries)
  - `ensure_remote_string(mp, obj_addr: int | None, expected_text: str, mt: int) -> tuple[int, bool]` (validates readback; recreates via `mp.create_remote_string(expected_text, mt)` if moved/invalid; returns `(addr, recreated)`)
  - `main()` reconnect loop resets `last_pid = None` after `run_for_pid()` exits while the process is still running, with a backoff sleep (`2s`) before re-attaching.

- [ ] **Step 1: Write failing tests in `tests/test_auto_inject.py`**

Build a minimal in-memory fake process subclassing `auto_inject.MemProcess` (overriding only `__init__`, `refresh_regions`, `read`, `write`, `alloc`, `close` backed by a `dict[int, bytearray]` of simulated memory regions containing real 64-bit .NET `System.String` objects and `UserCenterPluginModel` pointer tables) — exercising the REAL `scan()`, `find_string_objects()`, `find_model_fields()`, `ensure_remote_string()`, `run_for_pid()`, and reconnect loop:
1. `test_scan_finds_string_straddling_chunk_boundary`: places UTF-16LE bytes of `"G835LX"` straddling offset `chunk - 4` with `chunk=64`, calls real `mp.scan(b'G\x008\x003\x005\x00L\x00X\x00', chunk=64)`, asserts exact match address is returned.
2. `test_run_for_pid_refreshes_regions_during_discovery`: fake process initially has no `UserCenterPluginModel` region; on the 2nd `refresh_regions()` call, a new memory region containing `UserCenterPluginModel` appears. Calls `run_for_pid()` with short deadline/sleep monkeypatch and asserts the newly committed region is discovered and patched with target `SN` and `MODEL`.
3. `test_run_for_pid_recreates_moved_model_string`: starts with managed `model_obj` in heap; mid-watcher simulates .NET GC overwriting `model_obj` bytes (making `str_at(model_obj, mt) != model_override`) AND resetting field `f + 16` to original model. Asserts watcher does NOT write the corrupted old `model_obj` pointer, instead allocates a new unmanaged string via `create_remote_string` and writes that valid pointer into `f + 16` (`readback == model_override`).
4. `test_main_reconnects_same_pid_after_run_for_pid_returns`: invokes `auto_inject.main()` (or extracted `watch_loop(args, deadline)`) where `find_pids()` continuously returns `[4242]`, first `run_for_pid` call returns immediately (simulating GC losing all fields), and asserts `run_for_pid(4242, ...)` IS called a second time before deadline expires.

- [ ] **Step 2: Run tests to verify RED**

Run: `pytest tests/test_auto_inject.py -v`
Expected: FAIL (chunk boundary miss, missing `refresh_regions`, stale `model_obj` written without recreation, second `run_for_pid` never called).

- [ ] **Step 3: Implement minimal fixes in `auto_inject.py`**

- Extract `MemProcess.refresh_regions(self)` from `__init__` and call it in `__init__` and at the top of each discovery attempt in `run_for_pid()`.
- Fix `MemProcess.scan(self, needle_bytes, chunk=...)`: advance with `overlap = max(0, len(needle_bytes) - 1)` and deduplicate hits across chunk boundaries when `len(needle_bytes) > 1`.
- Add `ensure_remote_string(mp, obj_addr, expected_text, mt)` and use it in `run_for_pid()` watcher loop for BOTH `last_good` (SN) and `model_obj` (`args.model_override`) before writing.
- Extract `watch_loop(args, deadline)` called by `main()`: when `run_for_pid(pid, args, deadline)` returns while `deadline` has not elapsed, reset `last_pid = None` and sleep `2` seconds so same-PID recovery re-attaches instead of deadlocking.

- [ ] **Step 4: Run tests to verify GREEN**

Run: `pytest tests/test_auto_inject.py -v`
Expected: 4 PASSED.

- [ ] **Step 5: Commit Task 2**

```powershell
git add auto_inject.py tests/test_auto_inject.py
git commit -m "fix(inject): refresh regions on discovery, fix chunk overlap, GC-safe model patch, and same-PID reconnect"
```

---

### Task 3: Fix Multi-Instance Model Watcher Periodic Rescan and GC Safety

**Files:**
- Modify: `watch_all_models.py:25-98`
- Create: `tests/test_watch_all_models.py`

**Interfaces:**
- Consumes from `auto_inject.py`: `MemProcess.refresh_regions()`, `find_model_fields()`, `ensure_remote_string()`
- Produces in `watch_all_models.py`:
  - `watch_models(mp, sn: str, model: str, discover: list[str], duration: float = 300, interval: float = 0.005, rescan_interval: float = 3.0, is_alive_fn=None) -> int`
  - CLI flag `--rescan-interval` (float, default `3.0`, `0` disables periodic rescan).

- [ ] **Step 1: Write failing tests in `tests/test_watch_all_models.py`**

Using the same in-memory fake `MemProcess`:
1. `test_watch_models_discovers_new_instance_on_periodic_rescan`: starts with 1 `UserCenterPluginModel` instance; after the first watch tick, a 2nd `UserCenterPluginModel` instance is added to a newly committed region (simulating entering *User Center*). Calls `watch_models(..., duration=0.12, interval=0.01, rescan_interval=0.03)` and asserts BOTH instances end up patched with target `sn` and `model`.
2. `test_watch_models_recreates_moved_sn_and_model_strings`: starts with reused managed `sn_obj` and `model_obj`; corrupts both managed strings mid-loop and resets target fields; asserts `watch_models` recreates valid unmanaged strings via `ensure_remote_string` and patches fields to read back target `sn` and `model`.
3. `test_watch_models_exits_cleanly_when_process_dies`: when `is_alive_fn` returns `False` (or all fields unreadable and rescan finds nothing while process exited), asserts `watch_models` returns immediately instead of spinning until `duration` expires.

- [ ] **Step 2: Run tests to verify RED**

Run: `pytest tests/test_watch_all_models.py -v`
Expected: FAIL (`AttributeError: module 'watch_all_models' has no attribute 'watch_models'`).

- [ ] **Step 3: Implement minimal fixes in `watch_all_models.py`**

- Extract `watch_models(mp, sn, model, discover, duration=300, interval=0.005, rescan_interval=3.0, is_alive_fn=None)` and add `--rescan-interval` to `main()`.
- On initial scan and every `rescan_interval` seconds (when `> 0`), call `mp.refresh_regions()` and `ai.find_model_fields()` across `discover` models, adding any newly discovered field addresses to `fields` and patching them immediately.
- Before every SN or Model rewrite, call `ai.ensure_remote_string(...)` so moved managed strings are replaced with fresh unmanaged remote strings.
- If `is_alive_fn` returns `False`, break cleanly and return `0`.

- [ ] **Step 4: Run tests to verify GREEN**

Run: `pytest tests/test_watch_all_models.py -v`
Expected: 3 PASSED.

- [ ] **Step 5: Commit Task 3**

```powershell
git add watch_all_models.py tests/test_watch_all_models.py
git commit -m "fix(watcher): add periodic instance rescan, GC-safe string patching, and exit check"
```

---

### Task 4: Fix Backend Failure Diagnostics, Jittered Rate-Limit Backoff, Stop-Flag Race, and Single-Instance Mutex in Redeem Worker

**Files:**
- Modify: `redeem_loop.ps1:1-26`, `redeem_loop.ps1:140-235`, `redeem_loop.ps1:444-480`
- Create: `tests/test_redeem_loop.ps1`
- Create: `tests/test_redeem_loop_runner.py`

**Interfaces:**
- Produces in `redeem_loop.ps1` (dot-sourceable when `$MyInvocation.InvocationName -eq '.'` without executing main loop):
  - `Classify-AsusApiLines($lines, [datetime]$since) -> [string]`
  - `Get-RecentApiHint([datetime]$since, [string]$logDir = $asusLogDir, [int]$tailLines = 100) -> [string]`
  - `Test-IsBackendFailure([string]$apiHint, [string]$result) -> [bool]`
  - `Get-BackoffMs([int]$sleepMs, [int]$maxBackoffMs, [int]$consecFail, [string]$apiHint, [double]$jitterRatio = 0.0) -> [int]`
  - `Clear-StaleStopFile([string]$path, [datetime]$processStartUtc) -> [bool]` (returns `$true` if removed stale file, `$false` if preserved fresh stop file or absent)
  - Single-instance Win32/CLR `System.Threading.Mutex($false, 'Local\MyASUS_Redeem_Worker')` acquired before loop and released in `finally`.
  - Default `$maxBackoff = 30.0` (up from `15.0`).

- [ ] **Step 1: Write failing PowerShell tests in `tests/test_redeem_loop.ps1` and pytest wrapper `tests/test_redeem_loop_runner.py`**

In `tests/test_redeem_loop.ps1` (dot-sources `redeem_loop.ps1` with `-cn 'TEST'` so only helper functions load, runs deterministic assertions with exit code 0 on pass / 1 on fail):
1. `test_classify_membertoken_invalid_json_hresult`: feeds real log line `[2026/12/03 01:10:06.913 <1>] <Start:175> MemberToken :Invalid JSON string. (Exception from HRESULT: 0x83750007) @` → asserts result is `'MemberToken non-JSON/rate-limit (0x83750007)'`.
2. `test_classify_membertoken_missing_json_field_hresult`: feeds real log line `[2026/12/01 13:11:29.846 <1>] <Start:175> MemberToken :JSON value not found. (Exception from HRESULT: 0x83750009) @` → asserts result is `'MemberToken missing JSON field (0x83750009)'`.
3. `test_classify_commonredeem_invalid_json_without_membertoken`: feeds `[2026/12/03 00:26:49.920 <1>] <Start:242> CommonRedeem :Invalid JSON string. (Exception from HRESULT: 0x83750007) @` → asserts result is `'CommonRedeem backend non-JSON (0x83750007)'`.
4. `test_classify_commonredeem_transport_error`: feeds `[2026/12/02 12:00:05.000 <1>] <Start:242> CommonRedeem :An error occurred while sending the request. @` → asserts non-empty `'CommonRedeem backend/network error'` AND `Test-IsBackendFailure` returns `$true`.
5. `test_recent_api_hint_reads_past_30_lines`: writes temp `AsusApi_20261203.log` with a `MemberToken :Invalid JSON string. (Exception from HRESULT: 0x83750007)` entry followed by 45 non-matching stack-trace/cache lines; calls `Get-RecentApiHint` and asserts `'MemberToken non-JSON/rate-limit (0x83750007)'` is still found.
6. `test_backoff_engages_on_first_membertoken_rate_limit`: calls `Get-BackoffMs -sleepMs 3000 -maxBackoffMs 30000 -consecFail 1 -apiHint 'MemberToken non-JSON/rate-limit (0x83750007)' -jitterRatio 0` → asserts result `>= 5000` (engages immediately on 1st failure instead of waiting for 2nd) and grows exponentially up to `30000` cap on `consecFail = 4`.
7. `test_stop_file_race_preserves_fresh_stop_flag`: creates temp `redeem.stop` with timestamp `now`, calls `Clear-StaleStopFile` with `$processStartUtc = now - 0.2s` → asserts file is **preserved** (`Test-Path` is `$true`, returns `$false`); creates temp `redeem.stop` with timestamp `now - 5s` → asserts stale file IS **removed** (`Test-Path` is `$false`, returns `$true`).
8. `test_single_instance_mutex_blocks_second_worker`: acquires `Local\MyASUS_Redeem_Worker` in test process, invokes `powershell.exe -File redeem_loop.ps1 -cn ABCD` with a temp working copy or real script, asserts second process exits non-zero quickly (`exit 2`) without entering the UI loop, then releases mutex.

In `tests/test_redeem_loop_runner.py`: runs `powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/test_redeem_loop.ps1` and asserts `returncode == 0` (printing stdout/stderr on failure).

- [ ] **Step 2: Run tests to verify RED**

Run: `pytest tests/test_redeem_loop_runner.py -v`
Expected: FAIL (cannot dot-source without executing loop, missing helper functions, old classification strings, tail 30 misses error).

- [ ] **Step 3: Implement minimal fixes in `redeem_loop.ps1`**

- Increase default `$maxBackoff = 30.0`.
- Implement explicit HRESULT & transport error classification in `Classify-AsusApiLines` (preserving priority ranks 5 → 1 and Chinese `\u672a\u627e\u5230 JSON` support).
- Update `Get-RecentApiHint([datetime]$since, [string]$logDir = $asusLogDir, [int]$tailLines = 100)`.
- Extract `Test-IsBackendFailure` and `Get-BackoffMs` (with immediate rate-limit/MemberToken/0x83750007/0x83750009 backoff from `$consecFail -ge 1`, exponential growth up to `$maxBackoffMs`, and optional bounded jitter `[0.85..1.15]` in live loop).
- Extract `Clear-StaleStopFile` preserving any `redeem.stop` written after `$processStartUtc.AddSeconds(-1)`.
- Guard main execution block with `if ($MyInvocation.InvocationName -ne '.') { ... }`.
- Acquire `System.Threading.Mutex($false, 'Local\MyASUS_Redeem_Worker')` with `WaitOne(0)` at main start (exiting with code `2` and log message if another worker owns it) and release/dispose in `finally`.

- [ ] **Step 4: Run tests to verify GREEN**

Run: `pytest tests/test_redeem_loop_runner.py -v`
Expected: PASSED (all 8 PowerShell sub-tests green).

- [ ] **Step 5: Commit Task 4**

```powershell
git add redeem_loop.ps1 tests/test_redeem_loop.ps1 tests/test_redeem_loop_runner.py
git commit -m "fix(redeem): classify exact UWP HRESULTs, add immediate backoff, fix stop-file race, and add worker mutex"
```

---

### Task 5: Fix Dashboard Inject-Readiness Guard, Thread-Safe Logging, GET Host Validation, and Backend Diagnostics UI

**Files:**
- Modify: `myasus_dashboard.py:76-130`, `myasus_dashboard.py:367-435`, `myasus_dashboard.py:570-696`, `myasus_dashboard.py:698-829`
- Create: `tests/test_myasus_dashboard.py`

**Interfaces:**
- Produces in `myasus_dashboard.py`:
  - `_log_lock: threading.Lock` protecting `rotate()`, `log()`, and `Handler.log_message()`
  - `is_local_host(headers) -> bool` enforced on ALL `GET` `/api/*` routes (and `is_local_request(headers)` on all `POST` routes)
  - `start_worker(interval=3.0, attempts=0, submit_delay=1.5, max_backend_fail=None, force=False) -> dict`
  - `POST /api/redeem/start` accepts optional `"force": bool` (default `False`) and `"maxBackendFail": int`.
  - HTML UI adds `Max backend fail` input (`#maxBackendFail`, default `10`), log selector `<select id="logName">` (`redeem` / `daemon` / `inject` / `dashboard`), visible `API Hint` line, and Force Start confirmation when `/api/redeem/start` returns `need_force: true`.

- [ ] **Step 1: Write failing tests in `tests/test_myasus_dashboard.py`**

1. `test_start_worker_blocks_when_inject_not_ready_unless_forced`: tests `start_worker()` against `inject_status` states `"no_app"`, `"waiting"`, and `"mismatch"` → asserts `ok is False` and `need_force` is `True` for `"waiting"`/`"mismatch"` (no subprocess spawned); with `force=True` or `state == "ready"`, asserts worker command is constructed cleanly (stubbing only `subprocess.Popen` to avoid spawning PowerShell).
2. `test_get_api_rejects_non_local_host_header`: spins up real `myasus_dashboard.Server(("127.0.0.1", 0), Handler)` on ephemeral port, sends `GET /api/status` with `Host: evil.example:8765`, asserts HTTP `403`; sends `GET /api/status` with `Host: 127.0.0.1:<port>`, asserts HTTP `200`.
3. `test_concurrent_logging_and_rotation_thread_safe`: points `DASH_LOG` to `tmp_path / "dashboard.log"`, spawns 8 threads writing 50 log lines each with tiny `max_bytes=512`, asserts zero exceptions and valid UTF-8 lines across `dashboard.log` and `dashboard.log.old`.
4. `test_routine_get_polls_do_not_spam_dashboard_log`: sends `GET /api/status` and `GET /api/logs?name=redeem&tail=5` to ephemeral server returning HTTP `200`, asserts `dashboard.log` does NOT record those routine 200 poll requests, while a `404` or `POST` IS logged.
5. `test_post_redeem_start_forwards_force_and_max_backend_fail`: sends `POST /api/redeem/start` with `{"interval": 3, "attempts": 0, "submitDelay": 1.5, "maxBackendFail": 7, "force": true}` to ephemeral server while `inject_status` is `"waiting"`, asserts HTTP `200`, `{"ok": true, ...}`, and spawned command contains `"-maxBackendFail", "7"`.
6. `test_dashboard_html_contains_backend_fail_and_log_selector`: fetches `GET /` from ephemeral server and asserts presence of `id="maxBackendFail"`, `id="logName"`, and options for `redeem`, `daemon`, `inject`, `dashboard`.

- [ ] **Step 2: Run tests to verify RED**

Run: `pytest tests/test_myasus_dashboard.py -v`
Expected: FAIL (`start_worker` accepts no `force` / doesn't check inject readiness, `GET` with evil `Host` returns 200 instead of 403, routine polls logged to `dashboard.log`, HTML missing controls).

- [ ] **Step 3: Implement minimal fixes in `myasus_dashboard.py`**

- Add `_log_lock = threading.Lock()` around `rotate()` + file writes in `log()` and `Handler.log_message()`.
- Skip logging `200` `GET /api/status` and `GET /api/logs` requests in `Handler.log_message()` while keeping all errors (`>= 400`) and all `POST` operations logged.
- Rewrite `read_pid(path)` using `with open(...) as f:`.
- Extract `is_local_host(headers)` and enforce it on `GET /api/*` routes (returning `403 {"ok": False, "error": "forbidden host"}`).
- Update `start_worker(..., force=False)`: check `inject_status(find_pids("AsusMyASUS.exe"), cfg)`. If not `force`:
  - `state == "no_app"` → `{"ok": False, "error": "MyASUS is not running", "inject_state": "no_app"}`
  - `state == "mismatch"` → `{"ok": False, "error": "Injected SN does not match active target; wait for engine or switch target", "inject_state": "mismatch", "need_force": True}`
  - `state == "waiting"` → `{"ok": False, "error": "Injection not ready yet; wait for Inject Status = Ready before starting", "inject_state": "waiting", "need_force": True}`
- Wire `data.get("force", False)` in `POST /api/redeem/start`.
- Update `HTML` SPA: add `maxBackendFail` input, `<select id="logName">` wired into `refresh()` (`/api/logs?name=...`), dedicated `API Hint` display, and `confirm()` retry with `force: true` when `j.need_force` is returned.

- [ ] **Step 4: Run tests to verify GREEN**

Run: `pytest tests/test_myasus_dashboard.py -v`
Expected: 6 PASSED.

- [ ] **Step 5: Commit Task 5**

```powershell
git add myasus_dashboard.py tests/test_myasus_dashboard.py
git commit -m "fix(dashboard): add inject-readiness guard, thread-safe logging, GET host check, and UI controls"
```

---

### Task 6: Update Documentation and Run Full Project Verification

**Files:**
- Modify: `README.md` (document new `force` option on `/api/redeem/start`, `0x83750007`/`0x83750009` backend troubleshooting details, `--rescan-interval` on `watch_all_models.py`, and safe CLI flags on `myasus_daemon.py redeem`)
- Modify: `AI_GUIDE.md` (document `inject.ready` enforcement / `force` flag and exact `0x83750007` vs `0x83750009` `api_hint` meanings)

- [ ] **Step 1: Update `README.md` and `AI_GUIDE.md`**

Keep documentation concise, accurate, and aligned with actual CLI flags, defaults (`maxBackoff=30s`, `interval=3s`, `submitDelay=1.5s`, `maxBackendFail=10`), and API responses.

- [ ] **Step 2: Run full project verification suite**

Run:
```powershell
pytest -v
python -m py_compile auto_inject.py myasus_daemon.py myasus_dashboard.py watch_all_models.py
```
Expected: ALL tests across all 5 test files pass with 0 failures and 0 syntax errors.

- [ ] **Step 3: Check `git status` and `git diff --stat`**

Verify no sensitive local files (`daemon_config.json`, `*.log`, `*.pid`, `activation_link_*.txt`) are staged or tracked.

- [ ] **Step 4: Commit Task 6**

```powershell
git add README.md AI_GUIDE.md
git commit -m "docs: update README and AI_GUIDE for backend HRESULT diagnostics and readiness guard"
```
