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
        fields = set()
        mt = None
        for model in discover:
            found, mt2 = ai.find_model_fields(mp, model, mt, None)
            print("model %r fields %s mt %s" % (model, [hex(f) for f in found], hex(mt2) if mt2 else None), flush=True)
            fields.update(found)
            if mt2:
                mt = mt2
        if not fields or not mt:
            print("no model instances found", flush=True)
            return 2

        sn_objs, _ = mp.find_string_objects(args.sn)
        if sn_objs:
            sn_obj = sn_objs[0]
        else:
            sn_obj = mp.create_remote_string(args.sn, mt)
        mod_objs, _ = mp.find_string_objects(args.model)
        if mod_objs:
            model_obj = mod_objs[0]
        else:
            model_obj = mp.create_remote_string(args.model, mt)
        print("watching %d fields; sn_obj=%#x model_obj=%#x" % (len(fields), sn_obj, model_obj), flush=True)

        end = time.time() + args.duration if args.duration > 0 else None
        while end is None or time.time() < end:
            for field in list(fields):
                try:
                    cur = mp.q(field)
                    if cur is None:
                        fields.discard(field)
                        continue
                    if mp.str_at(cur, mt) != args.sn:
                        mp.write(field, struct.pack("<Q", sn_obj))
                        print("SN rewrite %#x" % field, flush=True)
                    cur_model = mp.q(field + 16)
                    if cur_model is None:
                        fields.discard(field)
                        continue
                    if mp.str_at(cur_model, mt) != args.model:
                        mp.write(field + 16, struct.pack("<Q", model_obj))
                        print("MODEL rewrite %#x" % field, flush=True)
                except Exception:
                    pass
            time.sleep(args.interval)
        print("watch done", flush=True)
        return 0
    finally:
        mp.close()


if __name__ == "__main__":
    sys.exit(main())
