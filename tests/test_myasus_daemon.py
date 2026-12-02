import logging
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import auto_inject  # noqa: E402
import myasus_daemon  # noqa: E402


def _has_pair(cmd: list[str], flag: str, value: str) -> bool:
    for i in range(len(cmd) - 1):
        if cmd[i] == flag and cmd[i + 1] == value:
            return True
    return False


def test_build_startup_vbs_valid_syntax_with_spaces(tmp_path):
    pythonw = r"C:\Program Files\Python315\pythonw.exe"
    script_path = r"C:\Users\Test User\redeem-console\myasus_daemon.py"
    vbs = myasus_daemon.build_startup_vbs(pythonw, script_path)
    assert 'CreateObject("WScript.Shell")' in vbs

    stub_prefix = (
        "Class MockShell\r\n"
        "    Public Sub Run(cmd, style, wait)\r\n"
        '        WScript.Echo "CMD=" & cmd\r\n'
        '        WScript.Echo "STYLE=" & CStr(CLng(style)) & "|" & TypeName(style)\r\n'
        "        If wait Then\r\n"
        '            WScript.Echo "WAIT=True|" & TypeName(wait)\r\n'
        "        Else\r\n"
        '            WScript.Echo "WAIT=False|" & TypeName(wait)\r\n'
        "        End If\r\n"
        "    End Sub\r\n"
        "End Class\r\n"
        "Function FakeCreateObject(progId)\r\n"
        '    If progId <> "WScript.Shell" Then Err.Raise 1, "FakeCreateObject", progId\r\n'
        "    Set FakeCreateObject = New MockShell\r\n"
        "End Function\r\n"
    )
    harness_vbs = stub_prefix + vbs.replace(
        'CreateObject("WScript.Shell")',
        'FakeCreateObject("WScript.Shell")',
    )

    vbs_file = tmp_path / "startup_test.vbs"
    vbs_file.write_text(harness_vbs, encoding="utf-8")
    try:
        proc = subprocess.run(
            ["cscript.exe", "//NoLogo", str(vbs_file)],
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        if vbs_file.exists():
            vbs_file.unlink()

    assert proc.returncode == 0, f"cscript failed: stdout={proc.stdout!r} stderr={proc.stderr!r}"
    lines = dict(line.split("=", 1) for line in proc.stdout.strip().splitlines() if "=" in line)
    assert lines["CMD"] == f'"{pythonw}" "{script_path}" start'
    style_val, style_type = lines["STYLE"].split("|", 1)
    assert int(style_val) == 0
    assert style_type in ("Integer", "Long", "Byte")
    wait_val, wait_type = lines["WAIT"].split("|", 1)
    assert wait_val == "False"
    assert wait_type == "Boolean"


def test_build_engine_cmd_passes_log_and_no_stdout():
    cfg = {
        "python": r"C:\Python315\python.exe",
        "engine": r"C:\repo\auto_inject.py",
        "sn": "TESTSN000000001",
        "interval": 0.003,
        "log": r"C:\repo\auto_inject.log",
        "model": "TESTMODEL",
        "discover_models": ["MODEL_A", "MODEL_B"],
    }
    cmd = myasus_daemon.build_engine_cmd(cfg)

    assert cmd[:2] == [cfg["python"], cfg["engine"]]
    assert _has_pair(cmd, "--log", cfg["log"])
    assert "--no-stdout" in cmd
    log_idx = cmd.index("--log")
    assert cmd[log_idx : log_idx + 3] == ["--log", cfg["log"], "--no-stdout"]
    assert _has_pair(cmd, "--sn", "TESTSN000000001")
    assert _has_pair(cmd, "--interval", "0.003")
    assert _has_pair(cmd, "--model-override", "TESTMODEL")
    assert _has_pair(cmd, "--discover-models", "MODEL_A,MODEL_B")

    minimal_cfg = {
        "python": r"C:\Python315\python.exe",
        "engine": r"C:\repo\auto_inject.py",
        "sn": "TESTSN000000001",
        "interval": 0.003,
        "log": r"C:\repo\auto_inject.log",
    }
    minimal_cmd = myasus_daemon.build_engine_cmd(minimal_cfg)
    assert "--model-override" not in minimal_cmd
    assert "--discover-models" not in minimal_cmd
    assert _has_pair(minimal_cmd, "--log", minimal_cfg["log"])
    assert "--no-stdout" in minimal_cmd


def test_build_redeem_cmd_uses_safe_defaults():
    cfg = {"sn": "TESTSN000000001", "model": "TESTMODEL"}
    script = r"C:\repo\redeem_loop.ps1"
    cmd = myasus_daemon.build_redeem_cmd(cfg, script, "ABCD")

    assert _has_pair(cmd, "-File", script)
    assert _has_pair(cmd, "-cn", "ABCD")
    assert _has_pair(cmd, "-maxAttempts", "30")
    assert _has_pair(cmd, "-interval", "3.0")
    assert _has_pair(cmd, "-submitDelay", "1.5")
    assert _has_pair(cmd, "-maxBackendFail", "10")
    assert _has_pair(cmd, "-sn", "TESTSN000000001")
    assert _has_pair(cmd, "-model", "TESTMODEL")


def test_setup_logging_no_stdout_writes_only_to_file(tmp_path, capsys):
    log_path = tmp_path / "auto_inject.log"
    try:
        auto_inject.setup_logging(str(log_path), console=False)
        handlers = list(auto_inject.log.handlers)
        assert len(handlers) == 1
        assert type(handlers[0]) is logging.FileHandler
        assert not any(
            type(h) is logging.StreamHandler and h.stream is sys.stdout
            for h in handlers
        )
        auto_inject.log.info("synthetic test line %s", "TESTSN000000001")
        for h in handlers:
            h.flush()
    finally:
        for h in list(auto_inject.log.handlers):
            auto_inject.log.removeHandler(h)
            try:
                h.close()
            except Exception:
                pass

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "synthetic test line TESTSN000000001" in log_path.read_text(encoding="utf-8")
