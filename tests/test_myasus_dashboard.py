import http.client
import json
import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import myasus_dashboard  # noqa: E402


def _has_pair(cmd: list[str], flag: str, value: str) -> bool:
    for i in range(len(cmd) - 1):
        if cmd[i] == flag and cmd[i + 1] == value:
            return True
    return False


def _patch_dashboard_paths(monkeypatch, tmp_path: Path) -> dict[str, Path]:
    paths = {
        "CONFIG": tmp_path / "daemon_config.json",
        "DAEMON_LOG": tmp_path / "daemon.log",
        "DAEMON_PID": tmp_path / "daemon.pid",
        "INJECT_LOG": tmp_path / "auto_inject.log",
        "REDEEM_LOG": tmp_path / "redeem_loop.log",
        "REDEEM_PID": tmp_path / "redeem.pid",
        "REDEEM_STOP": tmp_path / "redeem.stop",
        "DASH_LOG": tmp_path / "dashboard.log",
    }
    for attr, path in paths.items():
        monkeypatch.setattr(myasus_dashboard, attr, str(path))
    return paths


@contextmanager
def _ephemeral_server():
    srv = myasus_dashboard.Server(("127.0.0.1", 0), myasus_dashboard.Handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield port
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


def _request(port: int, method: str, path: str, headers=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        hdrs = dict(headers or {})
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
            hdrs.setdefault("Content-Length", str(len(payload)))
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        return resp.status, dict(resp.getheaders()), raw
    finally:
        conn.close()


def test_start_worker_blocks_when_inject_not_ready_unless_forced(monkeypatch, tmp_path):
    paths = _patch_dashboard_paths(monkeypatch, tmp_path)
    paths["CONFIG"].write_text(
        json.dumps({"sn": "TESTSN000000001", "model": "TESTMODEL", "cn": "ABCD"}),
        encoding="utf-8",
    )

    app_pids = []
    monkeypatch.setattr(myasus_dashboard, "find_pids", lambda exe="AsusMyASUS.exe": list(app_pids))
    monkeypatch.setattr(myasus_dashboard, "pid_alive", lambda pid: False)

    spawned = []

    class FakeProc:
        def __init__(self, pid):
            self.pid = pid

    def fake_popen(cmd, **kwargs):
        spawned.append(cmd)
        return FakeProc(43210 + len(spawned))

    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    # 1. no_app: blocked without need_force
    app_pids[:] = []
    res_no_app = myasus_dashboard.start_worker()
    assert res_no_app["ok"] is False
    assert res_no_app.get("inject_state") == "no_app"
    assert not res_no_app.get("need_force")
    assert spawned == []

    # 2. waiting: blocked with need_force=True
    app_pids[:] = [9999]
    paths["INJECT_LOG"].write_text(
        "01:00:00 INFO attaching to AsusMyASUS pid=9999\n",
        encoding="utf-8",
    )
    res_waiting = myasus_dashboard.start_worker()
    assert res_waiting["ok"] is False
    assert res_waiting.get("inject_state") == "waiting"
    assert res_waiting.get("need_force") is True
    assert spawned == []

    # 3. mismatch: blocked with need_force=True
    paths["INJECT_LOG"].write_text(
        "01:00:00 INFO attaching to AsusMyASUS pid=9999\n"
        "01:00:01 INFO write 0x1000 <- 0x2000 ok=True readback='OTHERSN00000002' model='TESTMODEL'\n",
        encoding="utf-8",
    )
    res_mismatch = myasus_dashboard.start_worker()
    assert res_mismatch["ok"] is False
    assert res_mismatch.get("inject_state") == "mismatch"
    assert res_mismatch.get("need_force") is True
    assert spawned == []

    # 4. waiting with force=True: allowed and builds clean command
    paths["INJECT_LOG"].write_text(
        "01:00:00 INFO attaching to AsusMyASUS pid=9999\n",
        encoding="utf-8",
    )
    res_forced = myasus_dashboard.start_worker(
        interval=3.0, attempts=5, submit_delay=1.5, max_backend_fail=10, force=True
    )
    assert res_forced["ok"] is True
    assert len(spawned) == 1
    assert _has_pair(spawned[0], "-cn", "ABCD")
    assert _has_pair(spawned[0], "-sn", "TESTSN000000001")
    assert _has_pair(spawned[0], "-model", "TESTMODEL")
    assert _has_pair(spawned[0], "-maxBackendFail", "10")

    # 5. ready without force: allowed
    paths["INJECT_LOG"].write_text(
        "01:00:00 INFO attaching to AsusMyASUS pid=9999\n"
        "01:00:02 INFO write 0x1000 <- 0x2000 ok=True readback='TESTSN000000001' model='TESTMODEL'\n",
        encoding="utf-8",
    )
    res_ready = myasus_dashboard.start_worker(interval=3.0, attempts=0, submit_delay=1.5, max_backend_fail=8)
    assert res_ready["ok"] is True
    assert len(spawned) == 2
    assert _has_pair(spawned[1], "-maxBackendFail", "8")


def test_get_api_rejects_non_local_host_header(monkeypatch, tmp_path):
    paths = _patch_dashboard_paths(monkeypatch, tmp_path)
    paths["CONFIG"].write_text(
        json.dumps({"sn": "TESTSN000000001", "model": "TESTMODEL", "cn": "ABCD"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(myasus_dashboard, "find_pids", lambda exe="AsusMyASUS.exe": [])
    monkeypatch.setattr(myasus_dashboard, "pid_alive", lambda pid: False)

    with _ephemeral_server() as port:
        code_evil, _, raw_evil = _request(
            port, "GET", "/api/status", headers={"Host": "evil.example:8765"}
        )
        assert code_evil == 403
        assert json.loads(raw_evil) == {"ok": False, "error": "forbidden host"}

        code_logs_evil, _, raw_logs_evil = _request(
            port, "GET", "/api/logs?name=redeem&tail=5", headers={"Host": "evil.example:8765"}
        )
        assert code_logs_evil == 403
        assert json.loads(raw_logs_evil) == {"ok": False, "error": "forbidden host"}

        code_ok, _, raw_ok = _request(
            port, "GET", "/api/status", headers={"Host": f"127.0.0.1:{port}"}
        )
        assert code_ok == 200
        data = json.loads(raw_ok)
        assert "inject" in data and "stats" in data

        code_lh, _, _ = _request(port, "GET", "/api/status", headers={"Host": f"localhost:{port}"})
        assert code_lh == 200
        code_v6, _, _ = _request(port, "GET", "/api/status", headers={"Host": f"[::1]:{port}"})
        assert code_v6 == 200
        code_userinfo, _, _ = _request(
            port, "GET", "/api/status", headers={"Host": f"127.0.0.1@evil.example:{port}"}
        )
        assert code_userinfo == 403


def test_concurrent_logging_and_rotation_thread_safe(monkeypatch, tmp_path):
    paths = _patch_dashboard_paths(monkeypatch, tmp_path)
    log_path = paths["DASH_LOG"]

    real_replace = os.replace
    probe_lock = threading.Lock()
    replace_errors = []
    concurrent_replace = []

    def observed_replace(src, dst):
        if not probe_lock.acquire(blocking=False):
            concurrent_replace.append((src, dst))
            try:
                return real_replace(src, dst)
            except Exception as exc:
                replace_errors.append(exc)
                raise
        try:
            return real_replace(src, dst)
        except Exception as exc:
            replace_errors.append(exc)
            raise
        finally:
            probe_lock.release()

    monkeypatch.setattr(os, "replace", observed_replace)

    n_threads = 8
    n_lines = 50
    barrier = threading.Barrier(n_threads)
    thread_errors = []

    def worker(tid: int):
        try:
            barrier.wait(timeout=5.0)
            for i in range(n_lines):
                myasus_dashboard.log(f"t{tid}-line-{i:02d}-padding-for-rotation", max_bytes=512)
        except Exception as exc:
            thread_errors.append(exc)

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert thread_errors == []
    assert replace_errors == []
    assert concurrent_replace == []
    assert log_path.exists()
    old_path = Path(str(log_path) + ".old")
    assert old_path.exists()

    all_lines = []
    for p in (old_path, log_path):
        text = p.read_bytes().decode("utf-8", errors="strict")
        lines = text.splitlines()
        assert len(lines) > 0
        for line in lines:
            assert line.startswith("[")
            assert "-line-" in line
        all_lines.extend(lines)

    assert len(all_lines) >= 2


def test_routine_get_polls_do_not_spam_dashboard_log(monkeypatch, tmp_path):
    paths = _patch_dashboard_paths(monkeypatch, tmp_path)
    paths["CONFIG"].write_text(
        json.dumps({"sn": "TESTSN000000001", "model": "TESTMODEL", "cn": "ABCD"}),
        encoding="utf-8",
    )
    paths["REDEEM_LOG"].write_text("line 1\nline 2\n", encoding="utf-8")
    monkeypatch.setattr(myasus_dashboard, "find_pids", lambda exe="AsusMyASUS.exe": [])
    monkeypatch.setattr(myasus_dashboard, "pid_alive", lambda pid: False)

    with _ephemeral_server() as port:
        host_hdr = {"Host": f"127.0.0.1:{port}"}
        c1, _, _ = _request(port, "GET", "/api/status", headers=host_hdr)
        c2, _, _ = _request(port, "GET", "/api/logs?name=redeem&tail=5", headers=host_hdr)
        assert c1 == 200
        assert c2 == 200

        mid_text = paths["DASH_LOG"].read_text(encoding="utf-8") if paths["DASH_LOG"].exists() else ""
        assert "/api/status" not in mid_text
        assert "/api/logs" not in mid_text

        c3, _, _ = _request(port, "GET", "/api/does-not-exist", headers=host_hdr)
        c4, _, raw4 = _request(port, "POST", "/api/logs/clear", headers=host_hdr, body={})
        c5, _, _ = _request(port, "GET", "/api/status", headers={"Host": "evil.example:8765"})
        assert c3 == 404
        assert c4 == 200
        assert c5 == 403
        assert json.loads(raw4)["ok"] is True

    final_text = paths["DASH_LOG"].read_text(encoding="utf-8")
    assert "/api/does-not-exist" in final_text
    assert "/api/logs/clear" in final_text
    assert '" 403 ' in final_text
    assert '" 200 ' not in "\n".join(
        line for line in final_text.splitlines() if "/api/status" in line or "/api/logs?" in line
    )


def test_post_redeem_start_forwards_force_and_max_backend_fail(monkeypatch, tmp_path):
    paths = _patch_dashboard_paths(monkeypatch, tmp_path)
    paths["CONFIG"].write_text(
        json.dumps({"sn": "TESTSN000000001", "model": "TESTMODEL", "cn": "ABCD"}),
        encoding="utf-8",
    )
    paths["INJECT_LOG"].write_text(
        "01:00:00 INFO attaching to AsusMyASUS pid=9999\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(myasus_dashboard, "find_pids", lambda exe="AsusMyASUS.exe": [9999])
    monkeypatch.setattr(myasus_dashboard, "pid_alive", lambda pid: False)

    spawned = []

    class FakeProc:
        pid = 54321

    def fake_popen(cmd, **kwargs):
        spawned.append(cmd)
        return FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    with _ephemeral_server() as port:
        host_hdr = {"Host": f"127.0.0.1:{port}"}
        c_block, _, raw_block = _request(
            port,
            "POST",
            "/api/redeem/start",
            headers=host_hdr,
            body={"interval": 3, "attempts": 0, "submitDelay": 1.5, "maxBackendFail": 7},
        )
        assert c_block == 200
        blocked = json.loads(raw_block)
        assert blocked["ok"] is False
        assert blocked.get("need_force") is True
        assert spawned == []

        c_force, _, raw_force = _request(
            port,
            "POST",
            "/api/redeem/start",
            headers=host_hdr,
            body={"interval": 3, "attempts": 0, "submitDelay": 1.5, "maxBackendFail": 7, "force": True},
        )
        assert c_force == 200
        forced = json.loads(raw_force)
        assert forced["ok"] is True
        assert forced["pid"] == 54321
        assert len(spawned) == 1
        assert _has_pair(spawned[0], "-maxBackendFail", "7")


def test_dashboard_html_contains_backend_fail_and_log_selector(monkeypatch, tmp_path):
    _patch_dashboard_paths(monkeypatch, tmp_path)

    with _ephemeral_server() as port:
        code, headers, html = _request(
            port, "GET", "/", headers={"Host": f"127.0.0.1:{port}"}
        )
        assert code == 200
        lower_headers = {k.lower(): v for k, v in headers.items()}
        assert "text/html" in lower_headers.get("content-type", "")

    assert 'id="maxBackendFail"' in html
    assert 'id="logName"' in html
    for opt in ("redeem", "daemon", "inject", "dashboard"):
        assert f'value="{opt}"' in html
    assert 'id="apiHint"' in html
    assert "maxBackendFail" in html
    assert "need_force" in html
    assert "/api/logs?name=" in html


def test_daemon_start_reports_error_when_mutex_held_by_another_instance(monkeypatch, tmp_path):
    paths = _patch_dashboard_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(myasus_dashboard, "pid_alive", lambda pid: False)

    class ExitedDaemonProc:
        pid = 42420

        def poll(self):
            return 1

    def fake_popen(cmd, **kwargs):
        paths["DAEMON_LOG"].write_text(
            "[2026-12-03 02:38:40] another daemon instance is running; exit\n",
            encoding="utf-8",
        )
        return ExitedDaemonProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    res = myasus_dashboard.daemon_start()
    assert res["ok"] is False
    assert "already running" in res["error"].lower()


def test_daemon_start_returns_pid_when_daemon_starts_cleanly(monkeypatch, tmp_path):
    paths = _patch_dashboard_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(myasus_dashboard, "pid_alive", lambda pid: pid == 42421)

    class RunningDaemonProc:
        pid = 42421

        def poll(self):
            return None

    def fake_popen(cmd, **kwargs):
        paths["DAEMON_PID"].write_text("42421", encoding="utf-8")
        return RunningDaemonProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    res = myasus_dashboard.daemon_start()
    assert res == {"ok": True, "pid": 42421}
