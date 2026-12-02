#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyASUS Redeem Dashboard
=======================

Local web console (127.0.0.1) for the injector daemon and redeem worker.

    python myasus_dashboard.py --port 8765

Open http://127.0.0.1:8765
"""

import argparse
import ctypes
import glob
import json
import os
import re
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(BASE, "daemon_config.json")
DAEMON_SCRIPT = os.path.join(BASE, "myasus_daemon.py")
DAEMON_LOG = os.path.join(BASE, "daemon.log")
DAEMON_PID = os.path.join(BASE, "daemon.pid")
INJECT_LOG = os.path.join(BASE, "auto_inject.log")
REDEEM_SCRIPT = os.path.join(BASE, "redeem_loop.ps1")
REDEEM_LOG = os.path.join(BASE, "redeem_loop.log")
REDEEM_PID = os.path.join(BASE, "redeem.pid")
REDEEM_STOP = os.path.join(BASE, "redeem.stop")
DASH_LOG = os.path.join(BASE, "dashboard.log")
_PYDIR = os.path.dirname(sys.executable)
PYTHON = os.path.join(_PYDIR, "python.exe") if os.path.exists(os.path.join(_PYDIR, "python.exe")) else sys.executable
PYTHONW = os.path.join(_PYDIR, "pythonw.exe") if os.path.exists(os.path.join(_PYDIR, "pythonw.exe")) else sys.executable
CREATE_NO_WINDOW = 0x08000000

k32 = ctypes.WinDLL("kernel32", use_last_error=True)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TH32CS_SNAPPROCESS = 0x00000002
STILL_ACTIVE = 259


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


k32.OpenProcess.restype = wintypes.HANDLE
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.GetExitCodeProcess.restype = wintypes.BOOL
k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]


_log_lock = threading.Lock()
LOG_MAX_BYTES = 2 * 1024 * 1024


def _rotate_unlocked(path, max_bytes=None):
    limit = LOG_MAX_BYTES if max_bytes is None else max_bytes
    try:
        if os.path.exists(path) and os.path.getsize(path) > limit:
            old = path + ".old"
            if os.path.exists(old):
                os.remove(old)
            os.replace(path, old)
    except Exception:
        pass


def rotate(path, max_bytes=2 * 1024 * 1024):
    with _log_lock:
        _rotate_unlocked(path, max_bytes=max_bytes)


def log(msg, max_bytes=None):
    with _log_lock:
        try:
            _rotate_unlocked(DASH_LOG, max_bytes=max_bytes)
            with open(DASH_LOG, "a", encoding="utf-8") as f:
                f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
        except Exception:
            pass


def find_pids(exe="AsusMyASUS.exe"):
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == wintypes.HANDLE(-1).value:
        return []
    pe = PROCESSENTRY32W()
    pe.dwSize = ctypes.sizeof(pe)
    pids = []
    ok = k32.Process32FirstW(snap, ctypes.byref(pe))
    while ok:
        if pe.szExeFile.lower() == exe.lower():
            pids.append(int(pe.th32ProcessID))
        ok = k32.Process32NextW(snap, ctypes.byref(pe))
    k32.CloseHandle(snap)
    return pids


def pid_alive(pid):
    if not pid:
        return False
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    code = wintypes.DWORD()
    ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
    k32.CloseHandle(h)
    return bool(ok) and code.value == STILL_ACTIVE


def read_pid(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return int(f.read().strip().lstrip("\ufeff"))
    except Exception:
        return None


def read_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except Exception:
        return ""


def read_tail_lines(path, max_lines=400, max_bytes=262144):
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()
            data = f.read()
        lines = data.decode("utf-8", errors="replace").splitlines()
        return lines[-max_lines:] if max_lines else lines
    except Exception:
        return []


def load_cfg():
    cfg = {"sn": "", "model": "", "cn": ""}
    try:
        if os.path.exists(CONFIG):
            with open(CONFIG, "r", encoding="utf-8") as f:
                cfg.update(json.load(f))
    except Exception:
        pass
    return cfg


def session_stats(redeem_lines=None):
    lines = redeem_lines if redeem_lines is not None else read_tail_lines(REDEEM_LOG, max_lines=600)
    start = -1
    for i, line in enumerate(lines):
        if "=== redeem loop start" in line:
            start = i
    session = lines[start:] if start >= 0 else lines[-400:]
    body = "\n".join(session)
    attempts = len(set(re.findall(r"attempt (\d+): click Redeem", body)))
    if attempts == 0:
        attempts = len(set(re.findall(r"attempt (\d+):", body)))
    failures = len(
        re.findall(
            r": (?:failed:|Send failed:|CN readback mismatch|Send button disabled)",
            body,
        )
    )
    success = "SUCCESS detected" in body
    last = ""
    for line in reversed(session):
        if line.strip():
            last = line.strip()
            break
    interval = None
    m = re.search(r"interval=([0-9.]+)s", body)
    if m:
        try:
            interval = float(m.group(1))
        except Exception:
            pass
    hints = re.findall(r"api_hint=(.+)", body)
    return {
        "attempts": attempts,
        "failures": failures,
        "success": success,
        "last": last,
        "interval": interval,
        "api_hint": hints[-1].strip() if hints else "",
    }


def last_activation_link(cfg=None, redeem_lines=None):
    target_sn = ((cfg or {}).get("sn") or "").strip()
    if target_sn:
        safe_sn = re.sub(r"[^A-Za-z0-9_-]", "_", target_sn) or "unknown"
        sn_file = os.path.join(BASE, "activation_link_%s.txt" % safe_sn)
        if os.path.exists(sn_file):
            val = read_text(sn_file).strip()
            if val:
                return val

    lines = redeem_lines if redeem_lines is not None else read_tail_lines(REDEEM_LOG, max_lines=1000)
    cur_sn = ""
    matched_links = []
    any_links = []
    for line in lines:
        ms = re.search(r"=== redeem loop start .*?\bsn=([^\s]*)", line)
        if ms:
            cur_sn = ms.group(1).strip()
            continue
        ml = re.search(r"ACTIVATION_LINK=(\S+)", line)
        if ml:
            link = ml.group(1)
            any_links.append(link)
            if not target_sn or cur_sn == target_sn:
                matched_links.append(link)

    if matched_links:
        return matched_links[-1]
    if target_sn:
        return ""
    if any_links:
        return any_links[-1]
    try:
        files = sorted(
            glob.glob(os.path.join(BASE, "activation_link_*.txt")),
            key=os.path.getmtime,
        )
        if files:
            return read_text(files[-1]).strip()
    except Exception:
        pass
    return ""


def inject_status(app_pids, cfg):
    """Check auto_inject.log to see whether the current MyASUS PID has been patched."""
    if not app_pids:
        return {
            "state": "no_app",
            "ready": False,
            "pid": None,
            "sn": "",
            "model": "",
            "time": "",
            "label": "App not running",
        }
    target_sn = (cfg.get("sn") or "").strip()
    lines = read_tail_lines(INJECT_LOG, max_lines=300, max_bytes=131072)
    cur_pid = None
    per_pid = {}
    re_attach = re.compile(r"^(\d{2}:\d{2}:\d{2})\s+INFO\s+attaching to AsusMyASUS pid=(\d+)")
    re_write = re.compile(
        r"^(\d{2}:\d{2}:\d{2})\s+INFO\s+write\s+0x[0-9a-fA-F]+\s+<-\s+0x[0-9a-fA-F]+\s+ok=(True|False)\s+readback='([^']*)'(?:\s+model='([^']*)')?"
    )
    for line in lines:
        m = re_attach.match(line)
        if m:
            cur_pid = int(m.group(2))
            per_pid[cur_pid] = None
            continue
        if cur_pid is None:
            continue
        if "AsusMyASUS exited" in line or "no fields left; returning to reconnect loop" in line:
            per_pid[cur_pid] = None
            cur_pid = None
            continue
        mw = re_write.match(line)
        if mw and mw.group(2) == "True":
            per_pid[cur_pid] = {
                "time": mw.group(1),
                "sn": mw.group(3) or "",
                "model": mw.group(4) or "",
            }
    for pid in app_pids:
        last_write = per_pid.get(pid)
        if last_write:
            if not target_sn or last_write["sn"] == target_sn:
                return {
                    "state": "ready",
                    "ready": True,
                    "pid": pid,
                    "sn": last_write["sn"],
                    "model": last_write["model"],
                    "time": last_write["time"],
                    "label": "Ready (%s)" % last_write["time"],
                }
            return {
                "state": "mismatch",
                "ready": False,
                "pid": pid,
                "sn": last_write["sn"],
                "model": last_write["model"],
                "time": last_write["time"],
                "label": "SN mismatch",
            }
    return {
        "state": "waiting",
        "ready": False,
        "pid": app_pids[0],
        "sn": "",
        "model": "",
        "time": "",
        "label": "Waiting to inject...",
    }


def _engine_pid():
    lines = read_tail_lines(DAEMON_LOG + ".old", max_lines=200) + read_tail_lines(
        DAEMON_LOG, max_lines=300
    )
    epid = None
    for line in lines:
        m = re.search(r"engine started pid=(\d+)", line)
        if m:
            epid = int(m.group(1))
        elif "daemon stopped" in line:
            epid = None
    return epid


def status():
    cfg = load_cfg()
    dpid = read_pid(DAEMON_PID)
    drun = bool(dpid and pid_alive(dpid))
    epid = _engine_pid()
    erun = bool(epid and pid_alive(epid))
    wpid = read_pid(REDEEM_PID)
    wrun = bool(wpid and pid_alive(wpid))
    if wpid and not wrun:
        try:
            os.remove(REDEEM_PID)
        except Exception:
            pass
        wpid = None
    app_pids = find_pids("AsusMyASUS.exe")
    redeem_lines = read_tail_lines(REDEEM_LOG, max_lines=1000)
    return {
        "daemon": {"pid": dpid, "running": drun},
        "engine": {"pid": epid, "running": erun},
        "app": {"pids": app_pids},
        "inject": inject_status(app_pids, cfg),
        "config": {
            "sn": cfg.get("sn", ""),
            "model": cfg.get("model", ""),
            "cn": cfg.get("cn", ""),
        },
        "worker": {"pid": wpid, "running": wrun},
        "stats": session_stats(redeem_lines),
        "last_link": last_activation_link(cfg, redeem_lines),
    }


def start_worker(interval=3.0, attempts=0, submit_delay=1.5, max_backend_fail=None, force=False):
    cfg = load_cfg()
    sn, model, cn = cfg.get("sn", ""), cfg.get("model", ""), cfg.get("cn", "")
    if not sn or not cn:
        return {"ok": False, "error": "SN or CN is missing in daemon_config.json"}
    wpid = read_pid(REDEEM_PID)
    if wpid and pid_alive(wpid):
        return {"ok": False, "error": "worker already running pid=%s" % wpid}
    if not force:
        inj = inject_status(find_pids("AsusMyASUS.exe"), cfg)
        state = inj.get("state")
        if state == "no_app":
            return {"ok": False, "error": "MyASUS is not running", "inject_state": "no_app"}
        if state == "mismatch":
            return {
                "ok": False,
                "error": "Injected SN does not match active target; wait for engine or switch target",
                "inject_state": "mismatch",
                "need_force": True,
            }
        if state != "ready":
            return {
                "ok": False,
                "error": "Injection not ready yet; wait for Inject Status = Ready before starting",
                "inject_state": state or "waiting",
                "need_force": True,
            }
    for stale in (REDEEM_PID, REDEEM_STOP):
        try:
            os.remove(stale)
        except Exception:
            pass
    try:
        interval = max(0.1, min(60.0, float(interval)))
    except Exception:
        interval = 3.0
    try:
        attempts = max(0, int(attempts))
    except Exception:
        attempts = 0
    try:
        submit_delay = max(0.1, min(5.0, float(submit_delay)))
    except Exception:
        submit_delay = 1.5
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        REDEEM_SCRIPT,
        "-cn",
        cn,
        "-sn",
        sn,
        "-model",
        model,
        "-maxAttempts",
        str(attempts),
        "-interval",
        str(interval),
        "-submitDelay",
        str(submit_delay),
    ]
    if max_backend_fail is not None:
        try:
            cmd += ["-maxBackendFail", str(max(0, int(max_backend_fail)))]
        except Exception:
            pass
    p = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=CREATE_NO_WINDOW,
        close_fds=True,
    )
    try:
        with open(REDEEM_PID, "w", encoding="utf-8") as f:
            f.write(str(p.pid))
    except Exception:
        pass
    log(
        "worker start pid=%d interval=%s submit=%s attempts=%s"
        % (p.pid, interval, submit_delay, attempts)
    )
    return {"ok": True, "pid": p.pid}


def stop_worker():
    try:
        with open(REDEEM_STOP, "w", encoding="utf-8") as f:
            f.write("stop")
    except Exception as e:
        return {"ok": False, "error": repr(e)}
    wpid = read_pid(REDEEM_PID)
    for _ in range(50):
        if not (wpid and pid_alive(wpid)):
            break
        time.sleep(0.1)
    wpid = read_pid(REDEEM_PID)
    if wpid and pid_alive(wpid):
        subprocess.run(
            ["taskkill", "/PID", str(wpid), "/F"],
            capture_output=True,
            creationflags=CREATE_NO_WINDOW,
        )
    for path in (REDEEM_PID, REDEEM_STOP):
        try:
            os.remove(path)
        except Exception:
            pass
    log("worker stop pid=%s" % wpid)
    return {"ok": True}


def switch(sn, model, cn):
    if not sn or not model or not cn:
        return {"ok": False, "error": "SN / MODEL / CN cannot be empty"}
    stop_worker()
    cmd = [
        sys.executable,
        DAEMON_SCRIPT,
        "switch",
        "--sn",
        sn,
        "--model",
        model,
        "--cn",
        cn,
    ]
    r = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
        timeout=30,
    )
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    log("switch sn=%s model=%s cn=%s rc=%s" % (sn, model, cn, r.returncode))
    return {"ok": r.returncode == 0, "output": out}


def daemon_start(wait_seconds=2.0):
    dpid = read_pid(DAEMON_PID)
    if dpid and pid_alive(dpid):
        return {"ok": True, "already": True, "pid": dpid}
    exe = PYTHONW if os.path.exists(PYTHONW) else sys.executable
    p = subprocess.Popen(
        [exe, DAEMON_SCRIPT, "start"],
        creationflags=CREATE_NO_WINDOW,
        close_fds=True,
    )
    deadline = time.monotonic() + max(0.0, float(wait_seconds))
    while True:
        rc = p.poll()
        if rc is not None:
            tail = read_tail_lines(DAEMON_LOG, max_lines=5)
            last_line = tail[-1].strip() if tail else ""
            if any("another daemon instance is running" in line for line in tail):
                err = (
                    "Another myasus_daemon.py instance is already running "
                    "(possibly from another folder/checkout). Stop the existing daemon first."
                )
            else:
                err = "Daemon exited immediately (rc=%d)%s" % (
                    rc,
                    (": " + last_line) if last_line else "",
                )
            log("daemon start failed: %s" % err)
            return {"ok": False, "error": err}
        dpid = read_pid(DAEMON_PID)
        if dpid == p.pid and pid_alive(dpid):
            log("daemon started pid=%d" % dpid)
            return {"ok": True, "pid": dpid}
        if time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    log("daemon start requested pid=%d" % p.pid)
    return {"ok": True, "pid": p.pid}


def daemon_stop():
    r = subprocess.run(
        [sys.executable, DAEMON_SCRIPT, "stop"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
        timeout=30,
    )
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    log("daemon stop rc=%s" % r.returncode)
    return {"ok": r.returncode == 0, "output": out}


def clear_log():
    try:
        open(REDEEM_LOG, "w", encoding="utf-8").close()
        log("redeem log cleared")
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": repr(e)}


HTML = r'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Redeem Console</title>
<style>
:root{--bg:#0b0e14;--panel:#141923;--line:#232b3a;--text:#e6ebf5;--muted:#8b97ad;--good:#43d17a;--warn:#f5b942;--bad:#ff6b6b;--accent:#5aa9ff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 "Segoe UI",system-ui,sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:24px}
h1{font-size:20px;margin:0 0 4px}
.sub{color:var(--muted);margin-bottom:18px}
.grid{display:grid;grid-template-columns:repeat(5,1fr);gap:10px;margin-bottom:16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.card .k{color:var(--muted);font-size:12px}
.card .v{font-size:18px;font-weight:600;margin-top:2px;word-break:break-all}
.ok{color:var(--good)} .warn{color:var(--warn)} .bad{color:var(--bad)} .muted{color:var(--muted)}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px;margin-bottom:14px}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
label{color:var(--muted);font-size:12px}
input,select{background:#0f1420;border:1px solid var(--line);color:var(--text);border-radius:8px;padding:8px 10px;outline:none;min-width:0}
input:focus,select:focus{border-color:var(--accent)}
button{background:#1d2a40;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:8px 14px;cursor:pointer}
button:hover{border-color:var(--accent)}
button.primary{background:#1e5aa8;border-color:#2b6fc4}
button.danger{background:#5a1f28;border-color:#8a2d3a}
button:disabled{opacity:.5;cursor:not-allowed}
.mono{font-family:Consolas,"Cascadia Mono",monospace}
#log{height:360px;overflow:auto;white-space:pre-wrap;background:#080b11;border:1px solid var(--line);border-radius:8px;padding:10px;font-family:Consolas,"Cascadia Mono",monospace;font-size:12px}
.hint{color:var(--muted);font-size:12px;margin-top:8px}
.split{display:grid;grid-template-columns:1.2fr .8fr;gap:14px}
@media(max-width:900px){.grid{grid-template-columns:repeat(2,1fr)}.split{grid-template-columns:1fr}}
</style>
</head>
<body>
<div class="wrap">
  <h1>Redeem Console</h1>
  <div class="sub">Local only <span class="mono">127.0.0.1</span> - Inject daemon + continuous redeem worker</div>

  <div class="grid">
    <div class="card"><div class="k">MyASUS</div><div class="v" id="app">-</div></div>
    <div class="card"><div class="k">Daemon</div><div class="v" id="daemon">-</div></div>
    <div class="card"><div class="k">Engine</div><div class="v" id="engine">-</div></div>
    <div class="card"><div class="k">Inject Status</div><div class="v" id="inject">-</div></div>
    <div class="card"><div class="k">Redeem Worker</div><div class="v" id="worker">-</div></div>
  </div>

  <div class="panel">
    <div class="row">
      <span>Active target: </span><span class="mono" id="active">-</span>
    </div>
    <div class="row" style="margin-top:10px">
      <span>Attempts <b id="attempts">0</b></span>
      <span>Failures <b id="failures">0</b></span>
      <span>Interval <b id="interval">-</b></span>
    </div>
    <div class="row" style="margin-top:8px">
      <span class="mono" id="last">-</span>
    </div>
    <div class="row" style="margin-top:8px">
      <span>API Hint: </span><span class="mono muted" id="apiHint">None</span>
    </div>
    <div class="row" style="margin-top:8px">
      <span>Latest activation link: </span><span class="mono" id="lastLink" style="word-break:break-all">None</span>
      <button onclick="copyLink()">Copy</button>
    </div>
  </div>

  <div class="split">
    <div class="panel">
      <div class="row">
        <label>Interval (s)</label><input id="intv" type="number" min="0.1" max="60" step="0.1" value="3" style="width:90px">
        <label>Attempts (0=unlimited)</label><input id="attemptsInput" type="number" min="0" max="100000" step="1" value="0" style="width:100px">
        <label>Submit delay (s)</label><input id="submitDelay" type="number" min="0.1" max="5" step="0.1" value="1.5" style="width:100px">
        <label>Max backend fail</label><input id="maxBackendFail" type="number" min="0" max="1000" step="1" value="10" style="width:80px">
        <button class="primary" onclick="startRedeem()">Start Redeem</button>
        <button class="danger" onclick="stopRedeem()">Stop Redeem</button>
        <button onclick="clearLog()">Clear Log</button>
      </div>
      <div class="hint">Wait until "Inject Status" above turns green before opening the coupons page; the worker backs off automatically on repeated backend/MemberToken errors.</div>
      <div class="row" style="margin-top:14px">
        <label>SN</label><input id="sn" placeholder="SN" style="width:190px">
        <label>Model</label><input id="model" placeholder="MODEL" style="width:120px">
        <label>CN</label><input id="cn" placeholder="CN" style="width:80px">
        <button onclick="doSwitch()">Switch Target</button>
      </div>
      <div class="row" style="margin-top:10px">
        <button onclick="post('/api/daemon/start',{})">Start Daemon</button>
        <button onclick="post('/api/daemon/stop',{})">Stop Daemon</button>
      </div>
      <div class="hint">Switching target stops the worker first; the daemon restarts the inject engine within ~2s.</div>
    </div>
    <div class="panel">
      <div class="row" style="justify-content:space-between;margin-bottom:8px">
        <div><b>Live Log</b><span class="hint" id="logHint"></span></div>
        <div class="row">
          <label for="logName">Log</label>
          <select id="logName" onchange="refresh()">
            <option value="redeem">redeem</option>
            <option value="daemon">daemon</option>
            <option value="inject">inject</option>
            <option value="dashboard">dashboard</option>
          </select>
        </div>
      </div>
      <pre id="log" class="mono"></pre>
    </div>
  </div>
</div>
<script>
const $ = id => document.getElementById(id);
let filled = false;
async function refresh(){
  try{
    const s = await (await fetch('/api/status', {cache:'no-store'})).json();
    $('app').textContent = s.app.pids.length ? s.app.pids.join(', ') : 'Not running';
    $('daemon').textContent = s.daemon.running ? s.daemon.pid : 'Not running';
    $('daemon').className = 'v ' + (s.daemon.running ? 'ok' : 'bad');
    $('engine').textContent = s.engine.running ? s.engine.pid : 'Not running';
    $('engine').className = 'v ' + (s.engine.running ? 'ok' : 'bad');
    const inj = s.inject || {state:'no_app', label:'-'};
    $('inject').textContent = inj.label || '-';
    $('inject').className = 'v ' + (inj.state === 'ready' ? 'ok' : (inj.state === 'waiting' || inj.state === 'mismatch' ? 'warn' : 'bad'));
    $('worker').textContent = s.worker.running ? s.worker.pid : 'Stopped';
    $('worker').className = 'v ' + (s.worker.running ? 'ok' : 'bad');
    $('active').textContent = s.config.sn + ' / ' + s.config.model + ' / ' + s.config.cn;
    $('attempts').textContent = s.stats.attempts;
    $('failures').textContent = s.stats.failures;
    $('interval').textContent = s.stats.interval == null ? '-' : s.stats.interval + 's';
    $('last').textContent = s.stats.last || '-';
    const hint = (s.stats && s.stats.api_hint) ? s.stats.api_hint : '';
    $('apiHint').textContent = hint || 'None';
    $('apiHint').className = 'mono ' + (hint ? 'warn' : 'muted');
    $('logHint').textContent = hint ? (' - ' + hint) : '';
    $('lastLink').textContent = s.last_link || 'None';
    if(!filled){
      if(!$('sn').value) $('sn').value = s.config.sn;
      if(!$('model').value) $('model').value = s.config.model;
      if(!$('cn').value) $('cn').value = s.config.cn;
      filled = true;
    }
    const logName = ($('logName') && $('logName').value) || 'redeem';
    const log = await (await fetch('/api/logs?name=' + encodeURIComponent(logName) + '&tail=120', {cache:'no-store'})).text();
    const pre = $('log');
    const atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
    pre.textContent = log;
    if(atBottom) pre.scrollTop = pre.scrollHeight;
  }catch(e){
    $('last').textContent = 'Connection failed: ' + e;
  }
}
async function post(path, body){
  try{
    const r = await fetch(path, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body||{})});
    const j = await r.json();
    if(!j.ok){
      if(path === '/api/redeem/start' && j.need_force && !(body && body.force)){
        if(confirm((j.error || 'Injection not ready') + '\n\nForce start anyway?')){
          return post(path, Object.assign({}, body||{}, {force: true}));
        }
        return j;
      }
      alert(j.error || j.output || 'Operation failed');
    }
    refresh();
    return j;
  }catch(e){ alert('Request failed: ' + e); }
}
function startRedeem(force=false){
  const interval = parseFloat($('intv').value) || 3;
  const attempts = parseInt($('attemptsInput').value, 10) || 0;
  const submitDelay = parseFloat($('submitDelay').value) || 1.5;
  const rawMaxFail = parseInt($('maxBackendFail').value, 10);
  const maxBackendFail = Number.isNaN(rawMaxFail) ? 10 : Math.max(0, rawMaxFail);
  return post('/api/redeem/start', {interval, attempts, submitDelay, maxBackendFail, force});
}
function stopRedeem(){ post('/api/redeem/stop', {}); }
function clearLog(){ post('/api/logs/clear', {}); }
function doSwitch(){
  post('/api/switch', {sn:$('sn').value.trim(), model:$('model').value.trim(), cn:$('cn').value.trim()});
}
function copyLink(){
  const t=$('lastLink').textContent;
  if(!t || t==='None'){ alert('No activation link yet'); return; }
  navigator.clipboard.writeText(t).then(()=>alert('Copied'),()=>alert('Copy failed'));
}
let timer = null;
async function poll(){
  await refresh();
  timer = setTimeout(poll, 1000);
}
poll();
</script>
</body>
</html>'''


LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def is_local_host(headers):
    hosts = (
        headers.get_all("Host")
        if hasattr(headers, "get_all")
        else [headers.get("Host")]
    )
    hosts = [(h or "").strip() for h in hosts if (h or "").strip()]
    if len(hosts) > 1:
        return False
    if hosts:
        host = hosts[0]
        if any(c in host for c in "/\\?#@ \t\r\n"):
            return False
        if host == "::1":
            return True
        try:
            u = urlparse("http://" + host)
            hn = u.hostname
            _ = u.port
        except Exception:
            return False
        if hn not in LOCAL_HOSTS:
            return False
    return True


def is_local_request(headers):
    if not is_local_host(headers):
        return False
    origin = (headers.get("Origin") or "").strip()
    if origin:
        if origin.lower() == "null":
            return False
        try:
            on = urlparse(origin).hostname
        except Exception:
            return False
        if on not in LOCAL_HOSTS:
            return False
        return True
    referer = (headers.get("Referer") or "").strip()
    if referer:
        try:
            rn = urlparse(referer).hostname
        except Exception:
            return False
        if rn not in LOCAL_HOSTS:
            return False
    return True


class Handler(BaseHTTPRequestHandler):
    server_version = "MyASUSDashboard/1.0"

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    def do_GET(self):
        u = urlparse(self.path)
        if (u.path == "/api" or u.path.startswith("/api/")) and not is_local_host(self.headers):
            self._send(403, {"ok": False, "error": "forbidden host"})
            return
        if u.path == "/":
            self._send(200, HTML, "text/html; charset=utf-8")
            return
        if u.path == "/api/status":
            self._send(200, status())
            return
        if u.path == "/api/logs":
            q = parse_qs(u.query)
            name = (q.get("name") or ["redeem"])[0]
            try:
                n = max(1, min(500, int((q.get("tail") or ["100"])[0])))
            except Exception:
                n = 100
            path = {"redeem": REDEEM_LOG, "daemon": DAEMON_LOG, "dashboard": DASH_LOG, "inject": INJECT_LOG}.get(name, REDEEM_LOG)
            lines = read_tail_lines(path, max_lines=n, max_bytes=max(65536, n * 512))
            self._send(200, "\n".join(lines), "text/plain; charset=utf-8")
            return
        self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if not is_local_request(self.headers):
            self._send(403, {"ok": False, "error": "forbidden origin"})
            return
        u = urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except Exception:
            self._send(400, {"ok": False, "error": "invalid content-length"})
            return
        if length < 0 or length > 65536:
            self._send(400, {"ok": False, "error": "invalid content-length"})
            return
        try:
            raw = self.rfile.read(length) if length else b"{}"
            data = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            self._send(400, {"ok": False, "error": "invalid json"})
            return
        if not isinstance(data, dict):
            self._send(400, {"ok": False, "error": "json body must be object"})
            return
        try:
            if u.path == "/api/redeem/start":
                res = start_worker(
                    data.get("interval", 3.0),
                    data.get("attempts", 0),
                    data.get("submitDelay", 1.5),
                    data.get("maxBackendFail"),
                    bool(data.get("force", False)),
                )
            elif u.path == "/api/redeem/stop":
                res = stop_worker()
            elif u.path == "/api/switch":
                res = switch(
                    str(data.get("sn", "")).strip(),
                    str(data.get("model", "")).strip(),
                    str(data.get("cn", "")).strip(),
                )
            elif u.path == "/api/daemon/start":
                res = daemon_start()
            elif u.path == "/api/daemon/stop":
                res = daemon_stop()
            elif u.path == "/api/logs/clear":
                res = clear_log()
            else:
                self._send(404, {"ok": False, "error": "not found"})
                return
        except Exception as e:
            res = {"ok": False, "error": repr(e)}
        self._send(200, res)

    def log_message(self, fmt, *args):
        try:
            msg = fmt % args if args else fmt
        except Exception:
            msg = "%s %r" % (fmt, args)
        try:
            if (
                getattr(self, "command", None) == "GET"
                and len(args) >= 2
                and str(args[1]) == "200"
            ):
                req_path = urlparse(getattr(self, "path", "") or "").path
                if req_path in ("/api/status", "/api/logs"):
                    return
        except Exception:
            pass
        try:
            line = "[%s] %s %s" % (time.strftime("%H:%M:%S"), self.address_string(), msg)
        except Exception:
            return
        with _log_lock:
            try:
                _rotate_unlocked(DASH_LOG)
                with open(DASH_LOG, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except Exception:
                pass


class Server(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    log("dashboard start http://%s:%d" % (args.host, args.port))
    srv = Server((args.host, args.port), Handler)
    print("MyASUS dashboard: http://%s:%d" % (args.host, args.port), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        log("dashboard stop")


if __name__ == "__main__":
    sys.exit(main())
