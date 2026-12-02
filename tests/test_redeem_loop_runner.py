import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PS_TEST = ROOT / "tests" / "test_redeem_loop.ps1"


def test_redeem_loop_powershell_suite():
    proc = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(PS_TEST),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, (
        f"PowerShell test suite failed (rc={proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
