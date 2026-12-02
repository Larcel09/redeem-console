import argparse
import struct
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import auto_inject  # noqa: E402

IMAGE_BASE = 0x7FF800000000
STRING_MT = IMAGE_BASE + 0x100


class FakeMemProcess(auto_inject.MemProcess):
    """In-memory fake of MemProcess backed by dict[int, bytearray] regions."""

    def __init__(self, pid=1234, on_refresh=None):
        self.pid = pid
        self.h = 1
        self._mem = {}
        self._meta = {}
        self._next_alloc = 0x30000000
        self._on_refresh = on_refresh
        self.refresh_calls = 0
        self.writes = []
        self.alloc_calls = 0
        self.regions = []
        self._bases = []

    def add_region(self, base, size, prot=auto_inject.PAGE_READWRITE, typ=0x20000):
        self._mem[base] = bytearray(size)
        self._meta[base] = (prot, typ)
        self._sync_regions()
        return base

    def _sync_regions(self):
        self.regions = sorted(
            (base, len(buf), self._meta[base][0], self._meta[base][1])
            for base, buf in self._mem.items()
        )
        self._bases = [r[0] for r in self.regions]

    def refresh_regions(self):
        self.refresh_calls += 1
        if self._on_refresh is not None:
            self._on_refresh(self, self.refresh_calls)
        self._sync_regions()
        return self.regions

    def _find_buf(self, addr):
        for base, buf in self._mem.items():
            if base <= addr < base + len(buf):
                return base, buf
        return None, None

    def read(self, addr, size):
        if size <= 0:
            return b""
        base, buf = self._find_buf(addr)
        if buf is None:
            return None
        off = addr - base
        if off + size > len(buf):
            return None
        return bytes(buf[off : off + size])

    def write(self, addr, data):
        raw = bytes(data)
        self.writes.append((addr, raw))
        base, buf = self._find_buf(addr)
        if buf is None:
            return False
        off = addr - base
        if off + len(raw) > len(buf):
            return False
        buf[off : off + len(raw)] = raw
        return True

    def alloc(self, size):
        self.alloc_calls += 1
        addr = self._next_alloc
        aligned = ((size + 0xFFF) // 0x1000) * 0x1000
        self._next_alloc += aligned
        self.add_region(addr, max(size, 0x1000))
        return addr

    def close(self):
        self.h = None


def _write_dotnet_string(mp, obj_addr, text, mt=STRING_MT):
    raw = text.encode("utf-16le")
    buf = bytearray(0x0C + len(raw) + 2)
    struct.pack_into("<Q", buf, 0x00, mt)
    struct.pack_into("<i", buf, 0x08, len(text))
    buf[0x0C : 0x0C + len(raw)] = raw
    assert mp.write(obj_addr, buf)
    return obj_addr


def _write_model_instance(mp, field_addr, sn_ptr, empty_ptr, model_ptr):
    # UserCenterPluginModel layout around CurrentDeviceSN (field_addr):
    # +0: CurrentDeviceSN, +8: empty, +16: CurrentDeviceModel, +24/+32/+40: strings
    ptrs = struct.pack("<6Q", sn_ptr, empty_ptr, model_ptr, empty_ptr, empty_ptr, empty_ptr)
    assert mp.write(field_addr, ptrs)
    return field_addr


def _make_base_process(on_refresh=None):
    mp = FakeMemProcess(pid=4242, on_refresh=on_refresh)
    mp.add_region(IMAGE_BASE, 0x1000, prot=0x20, typ=auto_inject.MEM_IMAGE)
    return mp


def test_scan_finds_string_straddling_chunk_boundary():
    mp = FakeMemProcess(pid=1001)
    base = 0x10000000
    chunk = 64
    mp.add_region(base, 0x100)
    needle = "G835LX".encode("utf-16le")
    target_addr = base + (chunk - 4)
    assert mp.write(target_addr, needle)

    hits = mp.scan(needle, chunk=chunk)

    assert hits == [target_addr]


def test_run_for_pid_refreshes_regions_during_discovery(monkeypatch):
    model_region = 0x20000000
    field_addr = model_region + 0x400

    def on_refresh(mp, call_num):
        if call_num == 2 and model_region not in mp._mem:
            mp.add_region(model_region, 0x1000)
            empty_ptr = _write_dotnet_string(mp, model_region + 0x100, "")
            model_ptr = _write_dotnet_string(mp, model_region + 0x200, "G835LX")
            _write_model_instance(mp, field_addr, empty_ptr, empty_ptr, model_ptr)

    mp = _make_base_process(on_refresh=on_refresh)
    mp.add_region(0x10000000, 0x1000)

    now = [1000.0]

    def fake_sleep(dt):
        now[0] += dt

    monkeypatch.setattr(auto_inject, "time", types.SimpleNamespace(time=lambda: now[0], sleep=fake_sleep))
    monkeypatch.setattr(auto_inject, "MemProcess", lambda pid: mp)

    args = argparse.Namespace(
        sn="TESTSN000000001",
        model="G835LX",
        model_override="TESTMODEL",
        discover_models="",
        interval=0.5,
    )
    # Attempt 1 -> sleep(2) -> now=1002; Attempt 2 -> finds region & patches;
    # Watcher runs a couple of 0.5s ticks and exits when now > 1003.0.
    auto_inject.run_for_pid(4242, args, deadline=1003.0)

    assert mp.refresh_calls >= 2
    sn_ptr = mp.q(field_addr)
    model_ptr = mp.q(field_addr + 16)
    assert sn_ptr is not None
    assert model_ptr is not None
    assert mp.str_at(sn_ptr, STRING_MT) == "TESTSN000000001"
    assert mp.str_at(model_ptr, STRING_MT) == "TESTMODEL"


def test_run_for_pid_recreates_moved_model_string(monkeypatch):
    mp = _make_base_process()
    heap_base = 0x10000000
    mp.add_region(heap_base, 0x1000)

    empty_ptr = _write_dotnet_string(mp, heap_base + 0x100, "")
    orig_model_ptr = _write_dotnet_string(mp, heap_base + 0x200, "ORIGMODEL")
    managed_override_ptr = _write_dotnet_string(mp, heap_base + 0x300, "TESTMODEL")
    field_addr = _write_model_instance(mp, heap_base + 0x800, empty_ptr, empty_ptr, orig_model_ptr)

    now = [1000.0]
    sleep_count = [0]
    gc_write_index = [None]

    def fake_sleep(dt):
        sleep_count[0] += 1
        now[0] += dt
        if sleep_count[0] == 1:
            # Simulate .NET GC compacting/overwriting the old managed model string
            # and MyASUS resetting CurrentDeviceModel back to ORIGMODEL.
            assert mp.write(managed_override_ptr, b"\x00" * 0x30)
            assert mp.write(field_addr + 16, struct.pack("<Q", orig_model_ptr))
            gc_write_index[0] = len(mp.writes)
        elif sleep_count[0] == 2:
            # Reset field a second time while unmanaged string is valid to verify reuse.
            assert mp.write(field_addr + 16, struct.pack("<Q", orig_model_ptr))

    monkeypatch.setattr(auto_inject, "time", types.SimpleNamespace(time=lambda: now[0], sleep=fake_sleep))
    monkeypatch.setattr(auto_inject, "MemProcess", lambda pid: mp)

    args = argparse.Namespace(
        sn="TESTSN000000001",
        model="ORIGMODEL",
        model_override="TESTMODEL",
        discover_models="",
        interval=0.2,
    )
    auto_inject.run_for_pid(4242, args, deadline=1000.9)

    assert gc_write_index[0] is not None
    post_gc_model_writes = [
        struct.unpack("<Q", raw)[0]
        for addr, raw in mp.writes[gc_write_index[0] :]
        if addr == field_addr + 16 and len(raw) == 8
    ]
    assert post_gc_model_writes, "expected model field to be rewritten after GC reset"
    assert managed_override_ptr not in post_gc_model_writes
    final_model_ptr = mp.q(field_addr + 16)
    assert final_model_ptr not in (None, 0, managed_override_ptr, orig_model_ptr)
    assert mp.str_at(final_model_ptr, STRING_MT) == "TESTMODEL"
    assert mp.str_at(mp.q(field_addr), STRING_MT) == "TESTSN000000001"
    # Unmanaged SN allocated once + unmanaged TESTMODEL allocated once after GC move (reused on tick 3).
    assert mp.alloc_calls == 2


def test_main_reconnects_same_pid_after_run_for_pid_returns(monkeypatch, tmp_path):
    now = [1000.0]
    sleeps = []
    run_calls = []

    def fake_sleep(dt):
        sleeps.append(dt)
        now[0] += dt

    def fake_run_for_pid(pid, args, deadline):
        run_calls.append(pid)
        if len(run_calls) >= 2:
            now[0] = deadline + 1.0

    monkeypatch.setattr(auto_inject, "time", types.SimpleNamespace(time=lambda: now[0], sleep=fake_sleep))
    monkeypatch.setattr(auto_inject, "find_pids", lambda exe="AsusMyASUS.exe": [4242])
    monkeypatch.setattr(auto_inject, "run_for_pid", fake_run_for_pid)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "auto_inject.py",
            "--sn",
            "TESTSN000000001",
            "--duration",
            "10",
            "--log",
            str(tmp_path / "auto_inject.log"),
            "--no-stdout",
        ],
    )

    try:
        rc = auto_inject.main()
    finally:
        for h in list(auto_inject.log.handlers):
            auto_inject.log.removeHandler(h)
            try:
                h.close()
            except Exception:
                pass

    assert rc == 0
    assert run_calls == [4242, 4242]
    assert 2 in sleeps


def test_run_for_pid_drops_gc_reused_field_without_corrupting_other_object(monkeypatch):
    mp = _make_base_process()
    heap_base = 0x10000000
    mp.add_region(heap_base, 0x2000)

    empty_ptr = _write_dotnet_string(mp, heap_base + 0x100, "")
    orig_model_ptr = _write_dotnet_string(mp, heap_base + 0x200, "ORIGMODEL")
    field_addr = heap_base + 0x800
    _write_model_instance(mp, field_addr, empty_ptr, empty_ptr, orig_model_ptr)

    # Simulate another .NET object (e.g. WPF AutomationPeer) with a different MethodTable.
    other_mt = IMAGE_BASE + 0x2000
    other_obj_ptr = heap_base + 0x1200
    mp.write(other_obj_ptr, struct.pack("<Q", other_mt))

    now = [1000.0]
    gc_reused = [False]

    def fake_sleep(dt):
        now[0] += dt
        if not gc_reused[0]:
            # Simulate .NET GC moving UserCenterPluginModel away and reusing field_addr for AutomationPeer refs.
            mp.write(field_addr, struct.pack("<QQQ", other_obj_ptr, other_obj_ptr, other_obj_ptr))
            gc_reused[0] = True

    monkeypatch.setattr(auto_inject, "MemProcess", lambda pid: mp)
    monkeypatch.setattr(auto_inject, "time", types.SimpleNamespace(time=lambda: now[0], sleep=fake_sleep))

    args = types.SimpleNamespace(
        sn="TESTSN000000001",
        model="ORIGMODEL",
        model_override="TESTMODEL",
        discover_models="",
        interval=0.01,
    )
    auto_inject.run_for_pid(19496, args, deadline=1010.0)

    assert gc_reused[0] is True
    # Must NOT overwrite the GC-reused AutomationPeer slot with a System.String pointer!
    assert mp.q(field_addr) == other_obj_ptr
    assert mp.q(field_addr + 16) == other_obj_ptr


def test_is_valid_model_field_accepts_populated_sibling_strings_after_navigation():
    mp = _make_base_process()
    heap_base = 0x10000000
    mp.add_region(heap_base, 0x2000)

    sn_ptr = _write_dotnet_string(mp, heap_base + 0x100, "TESTSN000000001")
    populated_sibling_ptr = _write_dotnet_string(mp, heap_base + 0x200, "ACTIVE_STATE")
    model_ptr = _write_dotnet_string(mp, heap_base + 0x300, "TESTMODEL")
    field_addr = _write_model_instance(mp, heap_base + 0x800, sn_ptr, populated_sibling_ptr, model_ptr)

    assert auto_inject.is_valid_model_field(mp, field_addr, STRING_MT) is True


def test_run_for_pid_discovers_fields_across_all_models_not_just_first(monkeypatch):
    mp = _make_base_process()
    heap_base = 0x10000000
    mp.add_region(heap_base, 0x2000)

    empty_ptr = _write_dotnet_string(mp, heap_base + 0x100, "")
    override_model_ptr = _write_dotnet_string(mp, heap_base + 0x200, "TESTMODEL")
    orig_model_ptr = _write_dotnet_string(mp, heap_base + 0x300, "ORIGMODEL")
    field_override = _write_model_instance(mp, heap_base + 0x800, empty_ptr, empty_ptr, override_model_ptr)
    field_orig = _write_model_instance(mp, heap_base + 0x900, empty_ptr, empty_ptr, orig_model_ptr)

    now = [1000.0]

    def fake_sleep(dt):
        now[0] += dt

    monkeypatch.setattr(auto_inject, "MemProcess", lambda pid: mp)
    monkeypatch.setattr(auto_inject, "time", types.SimpleNamespace(time=lambda: now[0], sleep=fake_sleep))

    args = types.SimpleNamespace(
        sn="TESTSN000000001",
        model="ORIGMODEL",
        model_override="TESTMODEL",
        discover_models="",
        interval=0.05,
    )
    auto_inject.run_for_pid(7160, args, deadline=1000.05)

    assert mp.str_at(mp.q(field_override), STRING_MT) == "TESTSN000000001"
    assert mp.str_at(mp.q(field_orig), STRING_MT) == "TESTSN000000001"
    assert mp.str_at(mp.q(field_orig + 16), STRING_MT) == "TESTMODEL"
