import struct
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = Path(__file__).resolve().parent
for p in (str(ROOT), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import auto_inject  # noqa: E402
import watch_all_models  # noqa: E402
from test_auto_inject import (  # noqa: E402
    STRING_MT,
    _make_base_process,
    _write_dotnet_string,
    _write_model_instance,
)


def test_watch_models_discovers_new_instance_on_periodic_rescan(monkeypatch):
    mp = _make_base_process()
    heap_base = 0x10000000
    mp.add_region(heap_base, 0x1000)

    empty_ptr = _write_dotnet_string(mp, heap_base + 0x100, "")
    orig_model_ptr = _write_dotnet_string(mp, heap_base + 0x200, "ORIGMODEL")
    field1 = _write_model_instance(mp, heap_base + 0x800, empty_ptr, empty_ptr, orig_model_ptr)

    new_region = 0x20000000
    field2 = new_region + 0x400
    now = [1000.0]
    sleep_count = [0]

    def fake_sleep(dt):
        sleep_count[0] += 1
        now[0] += dt
        if sleep_count[0] == 1 and new_region not in mp._mem:
            mp.add_region(new_region, 0x1000)
            empty2 = _write_dotnet_string(mp, new_region + 0x100, "")
            orig_model2 = _write_dotnet_string(mp, new_region + 0x200, "ORIGMODEL")
            _write_model_instance(mp, field2, empty2, empty2, orig_model2)

    monkeypatch.setattr(watch_all_models, "time", types.SimpleNamespace(time=lambda: now[0], sleep=fake_sleep))

    rc = watch_all_models.watch_models(
        mp,
        sn="TESTSN000000001",
        model="TESTMODEL",
        discover=["TESTMODEL", "ORIGMODEL"],
        duration=0.12,
        interval=0.01,
        rescan_interval=0.03,
        is_alive_fn=lambda: True,
    )

    assert rc == 0
    assert mp.refresh_calls >= 2
    assert mp.str_at(mp.q(field1), STRING_MT) == "TESTSN000000001"
    assert mp.str_at(mp.q(field1 + 16), STRING_MT) == "TESTMODEL"
    assert mp.str_at(mp.q(field2), STRING_MT) == "TESTSN000000001"
    assert mp.str_at(mp.q(field2 + 16), STRING_MT) == "TESTMODEL"


def test_watch_models_recreates_moved_sn_and_model_strings(monkeypatch):
    mp = _make_base_process()
    heap_base = 0x10000000
    mp.add_region(heap_base, 0x1000)

    empty_ptr = _write_dotnet_string(mp, heap_base + 0x100, "")
    orig_model_ptr = _write_dotnet_string(mp, heap_base + 0x200, "ORIGMODEL")
    managed_sn_ptr = _write_dotnet_string(mp, heap_base + 0x300, "TESTSN000000001")
    managed_model_ptr = _write_dotnet_string(mp, heap_base + 0x400, "TESTMODEL")
    field_addr = _write_model_instance(mp, heap_base + 0x800, empty_ptr, empty_ptr, orig_model_ptr)

    now = [1000.0]
    sleep_count = [0]
    gc_write_index = [None]

    def fake_sleep(dt):
        sleep_count[0] += 1
        now[0] += dt
        if sleep_count[0] == 1:
            assert mp.write(managed_sn_ptr, b"\x00" * 0x40)
            assert mp.write(managed_model_ptr, b"\x00" * 0x30)
            assert mp.write(field_addr, struct.pack("<Q", empty_ptr))
            assert mp.write(field_addr + 16, struct.pack("<Q", orig_model_ptr))
            gc_write_index[0] = len(mp.writes)
        elif sleep_count[0] == 2:
            assert mp.write(field_addr, struct.pack("<Q", empty_ptr))
            assert mp.write(field_addr + 16, struct.pack("<Q", orig_model_ptr))

    monkeypatch.setattr(watch_all_models, "time", types.SimpleNamespace(time=lambda: now[0], sleep=fake_sleep))

    rc = watch_all_models.watch_models(
        mp,
        sn="TESTSN000000001",
        model="TESTMODEL",
        discover=["TESTMODEL", "ORIGMODEL"],
        duration=0.05,
        interval=0.01,
        rescan_interval=0,
        is_alive_fn=lambda: True,
    )

    assert rc == 0
    assert gc_write_index[0] is not None
    final_sn_ptr = mp.q(field_addr)
    final_model_ptr = mp.q(field_addr + 16)
    assert final_sn_ptr not in (None, 0, empty_ptr, managed_sn_ptr)
    assert final_model_ptr not in (None, 0, orig_model_ptr, managed_model_ptr)
    assert mp.str_at(final_sn_ptr, STRING_MT) == "TESTSN000000001"
    assert mp.str_at(final_model_ptr, STRING_MT) == "TESTMODEL"
    assert mp.alloc_calls == 2


def test_watch_models_exits_cleanly_when_process_dies(monkeypatch):
    mp = _make_base_process()
    heap_base = 0x10000000
    mp.add_region(heap_base, 0x1000)

    empty_ptr = _write_dotnet_string(mp, heap_base + 0x100, "")
    orig_model_ptr = _write_dotnet_string(mp, heap_base + 0x200, "ORIGMODEL")
    _write_model_instance(mp, heap_base + 0x800, empty_ptr, empty_ptr, orig_model_ptr)

    now = [1000.0]
    sleeps = []
    alive = [True]

    def fake_sleep(dt):
        sleeps.append(dt)
        now[0] += dt
        if len(sleeps) == 1:
            mp._mem.pop(heap_base, None)
            mp._meta.pop(heap_base, None)
            mp._sync_regions()
            alive[0] = False

    monkeypatch.setattr(watch_all_models, "time", types.SimpleNamespace(time=lambda: now[0], sleep=fake_sleep))

    rc = watch_all_models.watch_models(
        mp,
        sn="TESTSN000000001",
        model="TESTMODEL",
        discover=["TESTMODEL", "ORIGMODEL"],
        duration=60.0,
        interval=0.01,
        rescan_interval=0.01,
        is_alive_fn=lambda: alive[0],
    )

    assert rc == 0
    assert len(sleeps) == 1
    assert now[0] < 1001.0

    # Also verify default is_alive_fn uses auto_inject.find_pids()
    sleeps.clear()
    monkeypatch.setattr(auto_inject, "find_pids", lambda exe="AsusMyASUS.exe": [])
    rc2 = watch_all_models.watch_models(
        mp,
        sn="TESTSN000000001",
        model="TESTMODEL",
        discover=["TESTMODEL", "ORIGMODEL"],
        duration=60.0,
        interval=0.01,
        rescan_interval=0.01,
    )
    assert rc2 == 0
    assert sleeps == []


def test_patch_field_slot_returns_false_and_logs_on_write_failure(monkeypatch, capsys):
    mp = _make_base_process()
    heap_base = 0x10000000
    mp.add_region(heap_base, 0x1000)

    empty_ptr = _write_dotnet_string(mp, heap_base + 0x100, "")
    orig_model_ptr = _write_dotnet_string(mp, heap_base + 0x200, "ORIGMODEL")
    sn_ptr = _write_dotnet_string(mp, heap_base + 0x300, "TESTSN000000001")
    field_addr = _write_model_instance(mp, heap_base + 0x800, empty_ptr, empty_ptr, orig_model_ptr)

    orig_write = mp.write
    monkeypatch.setattr(
        mp,
        "write",
        lambda addr, data: False if addr == field_addr else orig_write(addr, data),
    )

    new_obj, ok = watch_all_models._patch_field_slot(
        mp,
        field_addr,
        sn_ptr,
        "TESTSN000000001",
        STRING_MT,
        "SN",
        field_addr,
    )
    out = capsys.readouterr().out

    assert ok is False
    assert new_obj == sn_ptr
    assert "SN rewrite" not in out
    assert "failed" in out.lower()


def test_patch_field_slot_drops_gc_reused_field_without_writing(capsys):
    mp = _make_base_process()
    heap_base = 0x10000000
    mp.add_region(heap_base, 0x2000)

    sn_ptr = _write_dotnet_string(mp, heap_base + 0x300, "TESTSN000000001")
    other_mt = 0x7FF000000000 + 0x2000
    other_obj_ptr = heap_base + 0x1200
    mp.write(other_obj_ptr, struct.pack("<Q", other_mt))

    # field_addr holds non-String pointers (GC reused memory for another .NET object).
    field_addr = heap_base + 0x800
    mp.write(field_addr, struct.pack("<QQQ", other_obj_ptr, other_obj_ptr, other_obj_ptr))

    new_obj, ok = watch_all_models._patch_field_slot(
        mp,
        field_addr,
        sn_ptr,
        "TESTSN000000001",
        STRING_MT,
        "SN",
        field_addr,
    )
    out = capsys.readouterr().out

    assert ok is False
    assert new_obj == sn_ptr
    assert mp.q(field_addr) == other_obj_ptr
    assert "SN rewrite" not in out
