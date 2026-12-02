#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Keep every discovered UserCenterPluginModel instance patched.

This is an optional workaround for MyASUS versions that create a new
UserCenterPluginModel instance (with an empty CurrentDeviceSN) when entering
the User Center page.

Usage:
  python watch_all_models.py --pid 1234 --sn YOUR_SN --model YOUR_MODEL
  python watch_all_models.py --pid 1234 --sn YOUR_SN --model YOUR_MODEL --duration 0
"""
import argparse
import os
import struct
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import auto_inject as ai  # noqa: E402


def _scan_fields(mp, discover, mt=None, log_found=True):
    """Refresh memory regions and discover UserCenterPluginModel SN fields."""
    mp.refresh_regions()
    fields = set()
    for dmodel in discover:
        found, mt2 = ai.find_model_fields(mp, dmodel, mt, None)
        if log_found:
            print(
                "model %r fields %s mt %s"
                % (dmodel, [hex(f) for f in found], hex(mt2) if mt2 else None),
                flush=True,
            )
        fields.update(found)
        if mt2:
            mt = mt2
    return fields, mt


def _patch_field_slot(mp, addr, obj_addr, expected_text, mt, label, base_field):
    """Ensure a model string field points to a valid remote string with expected_text."""
    cur = mp.q(addr)
    if cur is None:
        return obj_addr, False
    if mp.str_at(cur, mt) != expected_text:
        if not ai.is_valid_model_field(mp, base_field, mt):
            print("%s field %#x moved by GC; dropping" % (label, base_field), flush=True)
            return obj_addr, False
        obj_addr, recreated = ai.ensure_remote_string(mp, obj_addr, expected_text, mt)
        if recreated:
            print("%s recreated remote string %#x" % (label, obj_addr), flush=True)
        if not mp.write(addr, struct.pack("<Q", obj_addr)):
            print("%s write failed %#x" % (label, base_field), flush=True)
            return obj_addr, False
        print("%s rewrite %#x" % (label, base_field), flush=True)
    return obj_addr, True


def watch_models(
    mp,
    sn,
    model,
    discover,
    duration=300,
    interval=0.005,
    rescan_interval=3.0,
    is_alive_fn=None,
):
    """Watch and keep all discovered UserCenterPluginModel instances patched."""
    if is_alive_fn is None:
        def is_alive_fn():
            return mp.pid in ai.find_pids()
    if not is_alive_fn():
        print("process exited; stopping watch", flush=True)
        return 0

    fields, mt = _scan_fields(mp, discover, mt=None, log_found=True)
    if not is_alive_fn():
        print("process exited; stopping watch", flush=True)
        return 0
    if not fields or not mt:
        print("no model instances found", flush=True)
        return 2

    sn_objs, _ = mp.find_string_objects(sn)
    sn_obj = sn_objs[0] if sn_objs else mp.create_remote_string(sn, mt)
    mod_objs, _ = mp.find_string_objects(model)
    model_obj = mod_objs[0] if mod_objs else mp.create_remote_string(model, mt)
    print("watching %d fields; sn_obj=%#x model_obj=%#x" % (len(fields), sn_obj, model_obj), flush=True)

    now = time.time()
    end = now + duration if duration > 0 else None
    last_rescan = now
    while end is None or time.time() < end:
        if not is_alive_fn():
            print("process exited; stopping watch", flush=True)
            return 0
        cur_time = time.time()
        if rescan_interval > 0 and (cur_time - last_rescan) >= rescan_interval:
            last_rescan = cur_time
            found, mt2 = _scan_fields(mp, discover, mt=mt, log_found=False)
            if mt2:
                mt = mt2
            new_fields = found - fields
            if new_fields:
                fields.update(new_fields)
                print(
                    "rescan discovered %d new field(s): %s"
                    % (len(new_fields), [hex(f) for f in sorted(new_fields)]),
                    flush=True,
                )
        for field in list(fields):
            try:
                sn_obj, ok_sn = _patch_field_slot(mp, field, sn_obj, sn, mt, "SN", field)
                if not ok_sn:
                    fields.discard(field)
                    continue
                model_obj, ok_model = _patch_field_slot(mp, field + 16, model_obj, model, mt, "MODEL", field)
                if not ok_model:
                    fields.discard(field)
                    continue
            except Exception:
                fields.discard(field)
        if not is_alive_fn():
            print("process exited; stopping watch", flush=True)
            return 0
        time.sleep(interval)
    print("watch done", flush=True)
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pid", type=int, required=True)
    ap.add_argument("--sn", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument(
        "--models",
        default="",
        help="comma-separated model strings used for discovery (auto-detected if omitted)",
    )
    ap.add_argument("--duration", type=float, default=300, help="0 = forever")
    ap.add_argument("--interval", type=float, default=0.005)
    ap.add_argument(
        "--rescan-interval",
        type=float,
        default=3.0,
        help="seconds between region/model rescans (0 disables)",
    )
    args = ap.parse_args()
    discover = [x.strip() for x in args.models.split(",") if x.strip()]
    if not discover:
        detected = ai.detect_model()
        discover = [m for m in (args.model, detected) if m]
        discover = list(dict.fromkeys(discover))
    if not discover:
        print("no model strings available for discovery; pass --models", flush=True)
        return 2

    mp = ai.MemProcess(args.pid)
    try:
        return watch_models(
            mp,
            args.sn,
            args.model,
            discover,
            duration=args.duration,
            interval=args.interval,
            rescan_interval=args.rescan_interval,
        )
    finally:
        mp.close()


if __name__ == "__main__":
    sys.exit(main())
