#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyASUS Inject Daemon
====================

Supervises auto_inject.py so the SN / model injection survives:
  - MyASUS restarts
  - engine crashes
  - config switches (foreground can change the active SN while the daemon
    keeps the app patched)

Commands:
    python myasus_daemon.py start
    python myasus_daemon.py stop
    python myasus_daemon.py status
    python myasus_daemon.py switch --sn <SN> --model <MODEL> --cn <CN>
    python myasus_daemon.py install
    python myasus_daemon.py uninstall
    python myasus_daemon.py redeem --cn <CN> --attempts 30
    python myasus_daemon.py config

This is a per-user daemon (interactive session), not a Windows service.
"""

import argparse
import ctypes
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(BASE, "daemon_config.json")
DAEMON_LOG = os.path.join(BASE, "daemon.log")
ENGINE_LOG = os.path.join(BASE, "auto_inject.log")
ENGINE_STDOUT = os.path.join(BASE, "auto_inject.stdout.log")
PID_FILE = os.path.join(BASE, "daemon.pid")
STOP_FILE = os.path.join(BASE, "daemon.stop")
STARTUP_DIR = os.path.join(
    os.environ.get("APPDATA", ""),
    r"Microsoft\Windows\Start Menu\Programs\Startup",
)
VBS_PATH = os.path.join(STARTUP_DIR, "MyASUS-Inject-Daemon.vbs")
MUTEX_NAME = r"Local\MyASUS_Inject_Daemon"
CREATE_NO_WINDOW = 0x08000000
SHELL_APP = r"shell:AppsFolder\B9ECED6F.ASUSPCAssistant_qmba6cd70vzyy!App"

DEFAULT_CFG = {
    "sn": "",
    "model": "",
    "discover_models": [],
    "cn": "",
    "interval": 0.003,
    "engine": os.path.join(BASE, "auto_inject.py"),
    "python": (os.path.join(os.path.dirname(sys.executable), "python.exe") if os.path.exists(os.path.join(os.path.dirname(sys.executable), "python.exe")) else sys.executable),
    "pythonw": (os.path.join(os.path.dirname(sys.executable), "pythonw.exe") if os.path.exists(os.path.join(os.path.dirname(sys.executable), "pythonw.exe")) else sys.executable),
    "log": ENGINE_LOG,
    "stdout_log": ENGINE_STDOUT,
    "guard": False,
}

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


k32.CreateMutexW.restype = wintypes.HANDLE
k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
k32.OpenProcess.restype = wintypes.HANDLE
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.GetExitCodeProcess.restype = wintypes.BOOL
k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]


def log(msg):
    line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        rotate(DAEMON_LOG)
        with open(DAEMON_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    try:
        if sys.stdout and sys.stdout.isatty():
            print(line, flush=True)
    except Exception:
        pass


def rotate(path, max_bytes=2 * 1024 * 1024):
    try:
        if os.path.exists(path) and os.path.getsize(path) > max_bytes:
            old = path + ".old"
            if os.path.exists(old):
                os.remove(old)
            os.replace(path, old)
    except Exception:
        pass


def load_cfg():
    cfg = dict(DEFAULT_CFG)
    try:
        if os.path.exists(CONFIG):
            with open(CONFIG, "r", encoding="utf-8") as f:
                cfg.update(json.load(f))
        else:
            save_cfg(cfg)
    except Exception as e:
        log("load config failed: %r" % (e,))
    return cfg


def save_cfg(cfg):
    tmp = CONFIG + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG)
    except Exception as e:
        log("save config failed: %r" % (e,))
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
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
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    code = wintypes.DWORD()
    ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
    k32.CloseHandle(h)
    return bool(ok) and code.value == STILL_ACTIVE


def read_pid():
    try:
        with open(PID_FILE, "r", encoding="utf-8-sig") as f:
            return int(f.read().strip().lstrip("\ufeff"))
    except Exception:
        return None


def acquire_mutex():
    h = k32.CreateMutexW(None, False, MUTEX_NAME)
    if not h:
        return None
    if ctypes.get_last_error() == 183:
        k32.CloseHandle(h)
        return None
    return h


def build_engine_cmd(cfg):
    cmd = [
        cfg["python"],
        cfg["engine"],
        "--sn",
        cfg["sn"],
        "--interval",
        str(cfg["interval"]),
        "--log",
        cfg.get("log") or ENGINE_LOG,
        "--no-stdout",
    ]
    if cfg.get("model"):
        cmd += ["--model-override", cfg["model"]]
    if cfg.get("discover_models"):
        cmd += ["--discover-models", ",".join(cfg["discover_models"])]
    return cmd


def spawn_engine(cfg):
    cmd = build_engine_cmd(cfg)
    rotate(cfg["stdout_log"])
    f = open(cfg["stdout_log"], "ab", buffering=0)
    try:
        p = subprocess.Popen(
            cmd,
            stdout=f,
            stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
            close_fds=True,
        )
    finally:
        f.close()
    return p


def stop_child(child):
    if child is None:
        return
    try:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
    except Exception:
        pass


def supervisor():
    mutex = acquire_mutex()
    if not mutex:
        log("another daemon instance is running; exit")
        return 1
    try:
        with open(PID_FILE, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
        try:
            if os.path.exists(STOP_FILE):
                os.remove(STOP_FILE)
        except Exception:
            pass
        log("daemon started pid=%d" % os.getpid())
        child = None
        last_mtime = None
        last_launch = 0.0
        while True:
            if os.path.exists(STOP_FILE):
                log("stop flag detected")
                break
            cfg = load_cfg()
            if not cfg.get("sn"):
                if child is not None:
                    stop_child(child)
                    child = None
                log("no SN configured; edit %s" % CONFIG)
                time.sleep(5)
                continue
            try:
                mtime = os.path.getmtime(CONFIG)
            except OSError:
                mtime = None
            if last_mtime is not None and mtime != last_mtime:
                time.sleep(0.3)
                cfg = load_cfg()
                try:
                    mtime = os.path.getmtime(CONFIG)
                except OSError:
                    pass
                log("config changed; restarting engine")
                stop_child(child)
                child = None
            last_mtime = mtime
            if child is None or child.poll() is not None:
                rotate(cfg["log"])
                rotate(cfg["stdout_log"])
                try:
                    child = spawn_engine(cfg)
                    log(
                        "engine started pid=%d sn=%s model=%s"
                        % (child.pid, cfg["sn"], cfg.get("model"))
                    )
                except Exception as e:
                    log("engine start failed: %r" % (e,))
                    child = None
            if cfg.get("guard"):
                if not find_pids("AsusMyASUS.exe") and time.time() - last_launch > 20:
                    log("guard: launching MyASUS")
                    try:
                        subprocess.Popen(["explorer.exe", SHELL_APP])
                    except Exception as e:
                        log("guard launch failed: %r" % (e,))
                    last_launch = time.time()
            for _ in range(4):
                if os.path.exists(STOP_FILE):
                    break
                time.sleep(0.5)
    except KeyboardInterrupt:
        log("interrupted")
    finally:
        try:
            stop_child(child)
        except Exception:
            pass
        for p in (PID_FILE, STOP_FILE):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass
        k32.CloseHandle(mutex)
        log("daemon stopped")
    return 0


def request_stop(wait=True):
    try:
        with open(STOP_FILE, "w", encoding="utf-8") as f:
            f.write("stop")
    except Exception as e:
        log("write stop flag failed: %r" % (e,))
        return
    if not wait:
        return
    for _ in range(20):
        time.sleep(0.5)
        pid = read_pid()
        if not pid or not pid_alive(pid):
            break


def build_startup_vbs(pythonw, script_path):
    return (
        'Set sh = CreateObject("WScript.Shell")\r\n'
        'sh.Run """%s"" ""%s"" start", 0, False\r\n'
        % (pythonw, script_path)
    )


def install():
    cfg = load_cfg()
    pythonw = cfg["pythonw"] if os.path.exists(cfg["pythonw"]) else cfg["python"]
    try:
        os.makedirs(STARTUP_DIR, exist_ok=True)
        vbs = build_startup_vbs(pythonw, os.path.abspath(__file__))
        with open(VBS_PATH, "w", encoding="utf-8") as f:
            f.write(vbs)
        log("installed startup: %s" % VBS_PATH)
    except Exception as e:
        log("install failed: %r" % (e,))
        return 1
    try:
        subprocess.Popen(
            [pythonw, os.path.abspath(__file__), "start"],
            creationflags=CREATE_NO_WINDOW,
            close_fds=True,
        )
        log("daemon launch requested")
    except Exception as e:
        log("daemon launch failed: %r" % (e,))
        return 1
    return 0


def uninstall():
    try:
        if os.path.exists(VBS_PATH):
            os.remove(VBS_PATH)
            log("removed startup: %s" % VBS_PATH)
        else:
            log("startup entry not found")
    except Exception as e:
        log("remove startup failed: %r" % (e,))
    request_stop(wait=True)
    return 0


def tail(path, n=12):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        return "".join(lines[-n:])
    except Exception:
        return ""


def status():
    cfg = load_cfg()
    pid = read_pid()
    alive = bool(pid and pid_alive(pid))
    app_pids = find_pids("AsusMyASUS.exe")
    print("config    : %s" % CONFIG)
    print("daemon    : %s" % (("running pid=%d" % pid) if alive else "not running"))
    print("MyASUS    : %s" % (app_pids if app_pids else "not running"))
    print("active    : SN=%s MODEL=%s CN=%s" % (cfg["sn"], cfg.get("model"), cfg.get("cn")))
    print("guard     : %s" % cfg.get("guard"))
    print("startup   : %s" % ("installed" if os.path.exists(VBS_PATH) else "not installed"))
    print("engine log: %s" % cfg["log"])
    print("--- daemon.log ---")
    print(tail(DAEMON_LOG, 12))
    print("--- auto_inject.log ---")
    print(tail(cfg["log"], 12))
    return 0


def switch(sn=None, model=None, cn=None):
    cfg = load_cfg()
    if sn:
        cfg["sn"] = sn.strip()
    if model:
        cfg["model"] = model.strip()
    if cn:
        cfg["cn"] = cn.strip()
    save_cfg(cfg)
    log("switch -> SN=%s MODEL=%s CN=%s" % (cfg["sn"], cfg["model"], cfg["cn"]))
    pid = read_pid()
    if not pid or not pid_alive(pid):
        print("config updated; daemon is not running (will apply on next start)")
    else:
        print("config updated; daemon will restart the engine within ~2s")
    print("SN=%s MODEL=%s CN=%s" % (cfg["sn"], cfg["model"], cfg["cn"]))
    return 0


def build_redeem_cmd(
    cfg,
    script,
    cn,
    attempts=30,
    interval=3.0,
    submit_delay=1.5,
    max_backend_fail=10,
):
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        script,
        "-cn",
        cn,
        "-maxAttempts",
        str(attempts),
        "-interval",
        str(interval),
        "-submitDelay",
        str(submit_delay),
        "-maxBackendFail",
        str(max_backend_fail),
    ]
    if cfg.get("sn"):
        cmd += ["-sn", str(cfg["sn"]).strip()]
    if cfg.get("model"):
        cmd += ["-model", str(cfg["model"]).strip()]
    return cmd


def redeem(
    cn=None,
    attempts=30,
    background=False,
    interval=3.0,
    submit_delay=1.5,
    max_backend_fail=10,
):
    cfg = load_cfg()
    cn = (cn or cfg.get("cn") or "").strip()
    if not cn:
        print("CN is required (pass --cn or set cn in daemon_config.json)")
        return 1
    script = os.path.join(BASE, "redeem_loop.ps1")
    if not os.path.exists(script):
        print("redeem_loop.ps1 not found: %s" % script)
        return 1
    cmd = build_redeem_cmd(
        cfg,
        script,
        cn,
        attempts=attempts,
        interval=interval,
        submit_delay=submit_delay,
        max_backend_fail=max_backend_fail,
    )
    log(
        "redeem start cn=%s attempts=%d interval=%.2f submit_delay=%.2f max_backend_fail=%d background=%s"
        % (cn, attempts, interval, submit_delay, max_backend_fail, background)
    )
    flags = CREATE_NO_WINDOW if background else 0
    try:
        p = subprocess.Popen(cmd, creationflags=flags, close_fds=True)
    except Exception as e:
        print("redeem launch failed: %r" % (e,))
        return 1
    if background:
        print("redeem worker started pid=%d" % p.pid)
    else:
        p.wait()
    return 0


def main():
    ap = argparse.ArgumentParser(description="MyASUS inject daemon")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("start")
    sub.add_parser("stop")
    sub.add_parser("status")
    sub.add_parser("install")
    sub.add_parser("uninstall")
    sub.add_parser("config")
    sw = sub.add_parser("switch")
    sw.add_argument("--sn")
    sw.add_argument("--model")
    sw.add_argument("--cn")
    rd = sub.add_parser("redeem")
    rd.add_argument("--cn")
    rd.add_argument("--attempts", type=int, default=30)
    rd.add_argument("--interval", type=float, default=3.0)
    rd.add_argument("--submit-delay", type=float, default=1.5)
    rd.add_argument("--max-backend-fail", type=int, default=10)
    rd.add_argument("--background", action="store_true")
    args = ap.parse_args()
    cmd = args.cmd or "status"
    if cmd == "start":
        return supervisor()
    if cmd == "stop":
        request_stop(wait=True)
        print("stop requested")
        return 0
    if cmd == "status":
        return status()
    if cmd == "install":
        return install()
    if cmd == "uninstall":
        return uninstall()
    if cmd == "switch":
        return switch(args.sn, args.model, args.cn)
    if cmd == "redeem":
        return redeem(
            args.cn,
            args.attempts,
            args.background,
            args.interval,
            args.submit_delay,
            args.max_backend_fail,
        )
    if cmd == "config":
        print(json.dumps(load_cfg(), ensure_ascii=False, indent=2))
        return 0
    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
