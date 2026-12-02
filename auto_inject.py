#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Auto-inject CurrentDeviceSN into MyASUS (UserCenterPluginModel).
Survives MyASUS restarts: detects new AsusMyASUS.exe PIDs, rediscovers the
managed field, injects the target SN, and keeps it patched.

Usage:
  python auto_inject.py --sn <SN> --interval 0.003
  python auto_inject.py --sn <SN> --model "<MODEL>" --duration 3600
"""
import argparse, ctypes, ctypes.wintypes as wt, logging, os, struct, subprocess, sys, time
from collections import Counter

kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
PROCESS_VM_WRITE = 0x0020
PROCESS_VM_OPERATION = 0x0008
MEM_COMMIT = 0x1000
MEM_RESERVE = 0x2000
MEM_RELEASE = 0x8000
PAGE_NOACCESS = 0x01
PAGE_GUARD = 0x100
PAGE_READWRITE = 0x04
TH32CS_SNAPPROCESS = 0x00000002
MEM_IMAGE = 0x1000000

class MBI(ctypes.Structure):
    _fields_ = [("BaseAddress", ctypes.c_void_p), ("AllocationBase", ctypes.c_void_p),
                ("AllocationProtect", wt.DWORD), ("PartitionId", wt.WORD),
                ("RegionSize", ctypes.c_size_t), ("State", wt.DWORD),
                ("Protect", wt.DWORD), ("Type", wt.DWORD)]

class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wt.DWORD),
                ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD),
                ("pcPriClassBase", wt.LONG), ("dwFlags", wt.DWORD),
                ("szExeFile", wt.WCHAR * 260)]

kernel32.OpenProcess.restype = wt.HANDLE
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.VirtualQueryEx.restype = ctypes.c_size_t
kernel32.VirtualQueryEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.POINTER(MBI), ctypes.c_size_t]
kernel32.ReadProcessMemory.restype = wt.BOOL
kernel32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
kernel32.WriteProcessMemory.restype = wt.BOOL
kernel32.WriteProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
kernel32.VirtualAllocEx.restype = ctypes.c_void_p
kernel32.VirtualAllocEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wt.DWORD, wt.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
kernel32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.CloseHandle.argtypes = [wt.HANDLE]

log = logging.getLogger('auto_inject')

def setup_logging(path, console=True):
    for h in list(log.handlers):
        log.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
    log.setLevel(logging.DEBUG)
    fmt = logging.Formatter('%(asctime)s %(levelname)s %(message)s', '%H:%M:%S')
    if console:
        sh = logging.StreamHandler(sys.stdout); sh.setFormatter(fmt); log.addHandler(sh)
    if path:
        log_dir = os.path.dirname(os.path.abspath(path))
        if log_dir:
            os.makedirs(log_dir, exist_ok=True)
        fh = logging.FileHandler(path, encoding='utf-8'); fh.setFormatter(fmt); log.addHandler(fh)

def find_pids(exe='AsusMyASUS.exe'):
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == wt.HANDLE(-1).value or not snap:
        return []
    pe = PROCESSENTRY32W(); pe.dwSize = ctypes.sizeof(pe)
    pids = []
    ok = kernel32.Process32FirstW(snap, ctypes.byref(pe))
    while ok:
        if pe.szExeFile.lower() == exe.lower():
            pids.append(int(pe.th32ProcessID))
        ok = kernel32.Process32NextW(snap, ctypes.byref(pe))
    kernel32.CloseHandle(snap)
    return pids

def detect_model():
    try:
        out = subprocess.check_output(
            ['powershell', '-NoProfile', '-Command',
             '(Get-CimInstance Win32_BaseBoard -ErrorAction SilentlyContinue).Product'],
            stderr=subprocess.DEVNULL, timeout=20)
        txt = out.decode('utf-8', 'ignore').strip().splitlines()
        if txt:
            m = txt[-1].strip().lstrip('\ufeff')
            if m:
                return m
    except Exception:
        pass
    return ''

class MemProcess:
    def __init__(self, pid):
        self.pid = pid
        self.h = kernel32.OpenProcess(
            PROCESS_QUERY_INFORMATION | PROCESS_VM_READ | PROCESS_VM_WRITE | PROCESS_VM_OPERATION,
            False, pid)
        if not self.h:
            raise OSError('OpenProcess failed: %d' % ctypes.get_last_error())
        self.refresh_regions()

    def refresh_regions(self):
        self.regions = []
        addr = 0
        while addr < 0x7FFFFFFFFFFF:
            m = MBI()
            if kernel32.VirtualQueryEx(self.h, ctypes.c_void_p(addr), ctypes.byref(m), ctypes.sizeof(m)) == 0:
                break
            base = m.BaseAddress or 0
            size = m.RegionSize or 0
            if size == 0:
                break
            if m.State == MEM_COMMIT and (m.Protect & (PAGE_NOACCESS | PAGE_GUARD)) == 0:
                self.regions.append((base, size, m.Protect, m.Type))
            addr = base + size
        self._bases = [r[0] for r in self.regions]
        return self.regions

    def region_of(self, addr):
        # small linear scan is fine; regions count ~3k
        best = None
        for base, size, prot, typ in self.regions:
            if base <= addr < base + size:
                return (base, size, prot, typ)
            if base > addr:
                break
        return None

    def read(self, addr, size):
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t(0)
        if not kernel32.ReadProcessMemory(self.h, ctypes.c_void_p(addr), buf, size, ctypes.byref(got)):
            return None
        return buf.raw[:got.value]

    def write(self, addr, data):
        buf = ctypes.create_string_buffer(data, len(data))
        got = ctypes.c_size_t(0)
        ok = kernel32.WriteProcessMemory(self.h, ctypes.c_void_p(addr), buf, len(data), ctypes.byref(got))
        return bool(ok) and got.value == len(data)

    def alloc(self, size):
        p = kernel32.VirtualAllocEx(self.h, None, size, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE)
        if not p:
            raise OSError('VirtualAllocEx failed: %d' % ctypes.get_last_error())
        return p

    def q(self, addr):
        if not addr:
            return None
        d = self.read(addr, 8)
        return struct.unpack('<Q', d)[0] if d and len(d) == 8 else None

    def i32(self, addr):
        d = self.read(addr, 4)
        return struct.unpack('<i', d)[0] if d and len(d) == 4 else None

    def plausible_mt(self, ptr):
        if not ptr or ptr % 8:
            return False
        r = self.region_of(ptr)
        return bool(r and r[3] == MEM_IMAGE)

    def str_at(self, obj, mt=None):
        if not obj:
            return None
        m = self.q(obj)
        if m is None:
            return None
        if mt is not None and m != mt:
            return None
        ln = self.i32(obj + 8)
        if ln is None or ln < 0 or ln > 4096:
            return None
        if ln == 0:
            return ''
        d = self.read(obj + 0x0C, ln * 2)
        if d is None or len(d) != ln * 2:
            return None
        try:
            return d.decode('utf-16le')
        except Exception:
            return None

    def scan(self, needle_bytes, chunk=4 * 1024 * 1024):
        if not needle_bytes:
            return []
        overlap = max(0, len(needle_bytes) - 1)
        hits = set()
        for base, size, prot, typ in self.regions:
            off = 0
            while off < size:
                sz = min(chunk, size - off)
                d = self.read(base + off, sz)
                if d:
                    pos = 0
                    while True:
                        i = d.find(needle_bytes, pos)
                        if i < 0:
                            break
                        hits.add(base + off + i)
                        pos = i + 1
                if off + sz >= size:
                    break
                off += max(1, sz - overlap)
        return sorted(hits)

    def scan_qword(self, value, chunk=4 * 1024 * 1024):
        pat = struct.pack('<Q', value)
        return [a for a in self.scan(pat, chunk) if a % 8 == 0]

    def find_string_objects(self, text):
        """Return (object_addresses, method_table) for real .NET strings matching text."""
        hits = self.scan(text.encode('utf-16le'))
        cand = []
        for p in hits:
            obj = p - 0x0C
            mt = self.q(obj)
            ln = self.i32(obj + 8)
            if mt and ln == len(text) and self.plausible_mt(mt):
                if self.str_at(obj, mt) == text:
                    cand.append((obj, mt))
        if not cand:
            return [], None
        best_mt = Counter(mt for _, mt in cand).most_common(1)[0][0]
        objs = sorted({obj for obj, mt in cand if mt == best_mt})
        return objs, best_mt

    def create_remote_string(self, text, mt):
        """Create a valid out-of-GC-heap System.String in the target process."""
        raw = text.encode('utf-16le')
        size = max(0x100, ((0x1C + len(raw) + 2 + 15) // 16) * 16)
        alloc = self.alloc(size)
        obj = alloc + 0x10
        buf = bytearray(size)
        struct.pack_into('<Q', buf, 0x10, mt)
        struct.pack_into('<i', buf, 0x18, len(text))
        buf[0x1C:0x1C + len(raw)] = raw
        buf[0x1C + len(raw):0x1C + len(raw) + 2] = b'\0\0'
        if not self.write(alloc, bytes(buf)):
            raise OSError('failed to write remote string at %#x' % alloc)
        return obj

    def close(self):
        if self.h:
            kernel32.CloseHandle(self.h)
            self.h = None

def find_model_fields(mp, model, mt_hint=None, sn_expected=None):
    """Find UserCenterPluginModel.CurrentDeviceSN field addresses."""
    objs, mt = mp.find_string_objects(model)
    if mt_hint:
        mt = mt_hint or mt
    if not objs or not mt:
        return [], mt
    refs = []
    for obj in objs:
        refs.extend(mp.scan_qword(obj))
    fields = []
    for ref in sorted(set(refs)):
        vals = [mp.q(ref - 16), mp.q(ref - 8), mp.q(ref), mp.q(ref + 8), mp.q(ref + 16), mp.q(ref + 24)]
        if any(v is None or v == 0 for v in vals):
            continue
        if vals[2] not in objs:
            continue
        if mp.q(vals[0]) != mt or mp.q(vals[1]) != mt:
            continue
        s0 = mp.str_at(vals[0], mt)
        s1 = mp.str_at(vals[1], mt)
        if s1 != '':
            continue
        if sn_expected is not None and s0 not in ('', sn_expected):
            continue
        ok = True
        for v in vals[3:]:
            if mp.q(v) != mt or mp.str_at(v, mt) is None:
                ok = False
                break
        if ok:
            fields.append(ref - 16)
    return sorted(set(fields)), mt

def ensure_remote_string(mp, obj_addr, expected_text, mt):
    """Validate an existing remote System.String and recreate unmanaged if moved/invalid."""
    if obj_addr and mp.str_at(obj_addr, mt) == expected_text:
        return obj_addr, False
    return mp.create_remote_string(expected_text, mt), True

def is_valid_model_field(mp, field_addr, mt):
    """Verify field_addr still matches the 6-string UserCenterPluginModel layout (GC-move guard)."""
    vals = [mp.q(field_addr + off) for off in (0, 8, 16, 24, 32, 40)]
    if any(v is None for v in vals):
        return False
    # Slot 0 (CurrentDeviceSN) may be null (0) or a valid System.String; slots 1..5 must be valid System.Strings.
    if vals[0] != 0 and (mp.q(vals[0]) != mt or mp.str_at(vals[0], mt) is None):
        return False
    if any(v == 0 for v in vals[1:]):
        return False
    if mp.q(vals[1]) != mt or mp.str_at(vals[1], mt) != '':
        return False
    for v in vals[2:]:
        if mp.q(v) != mt or mp.str_at(v, mt) is None:
            return False
    return True

def run_for_pid(pid, args, deadline):
    log.info('attaching to AsusMyASUS pid=%d', pid)
    try:
        mp = MemProcess(pid)
    except Exception as e:
        log.warning('attach failed: %s', e)
        return
    try:
        model = args.model or detect_model()
        extra_models = [x.strip() for x in (args.discover_models or '').split(',') if x.strip()]
        models = [args.model_override, model] + extra_models
        models = [m for m in models if m]
        models = list(dict.fromkeys(models))
        log.info('model for discovery: %r (override=%r)', model, args.model_override)
        mt = None
        fields = []
        # Wait for the app to create UserCenterPluginModel (member center data load)
        for attempt in range(1, 121):
            if deadline and time.time() > deadline:
                return
            mp.refresh_regions()
            for m in models:
                fields, mt = find_model_fields(mp, m, mt, None)
                if fields:
                    break
            if fields:
                break
            if attempt % 3 == 0:
                log.info('waiting for model instance (attempt %d) ...', attempt)
            time.sleep(2)
        if not fields:
            log.warning('model instance not found; will retry after process restart')
            return
        log.info('found %d candidate SN field(s): %s', len(fields), ', '.join('%#x' % f for f in fields))
        # Prefer a real managed SN string if present, else build an unmanaged one.
        sn_objs, _ = mp.find_string_objects(args.sn)
        if sn_objs:
            sn_obj = sn_objs[0]
            log.info('using existing managed string object %#x', sn_obj)
        else:
            sn_obj = mp.create_remote_string(args.sn, mt)
            log.info('created unmanaged string object %#x (mt=%#x)', sn_obj, mt)
        model_obj = None
        if args.model_override:
            mod_objs, _ = mp.find_string_objects(args.model_override)
            if mod_objs:
                model_obj = mod_objs[0]
                log.info('using existing managed model string %#x (%r)', model_obj, args.model_override)
            else:
                model_obj = mp.create_remote_string(args.model_override, mt)
                log.info('created unmanaged model string %#x (%r)', model_obj, args.model_override)
        for f in fields:
            ok = mp.write(f, struct.pack('<Q', sn_obj))
            if model_obj:
                mp.write(f + 16, struct.pack('<Q', model_obj))
            log.info('write %#x <- %#x ok=%s readback=%r model=%r', f, sn_obj, ok,
                     mp.str_at(mp.q(f) or 0, mt), mp.str_at(mp.q(f + 16) or 0, mt))
        # watcher
        last_good = sn_obj
        while True:
            if deadline and time.time() > deadline:
                log.info('duration elapsed; stopping watcher for pid %d', pid)
                return
            for f in list(fields):
                cur = mp.q(f)
                if cur is None:
                    log.warning('field %#x unreadable (process exited or GC moved object)', f)
                    fields.remove(f)
                    continue
                s = mp.str_at(cur, mt)
                if s == args.sn:
                    last_good = cur
                    continue
                if not is_valid_model_field(mp, f, mt):
                    log.warning('field %#x no longer matches UserCenterPluginModel (GC moved object); dropping', f)
                    fields.remove(f)
                    continue
                try:
                    last_good, recreated = ensure_remote_string(mp, last_good, args.sn, mt)
                    if recreated:
                        log.info('recreated unmanaged SN string %#x', last_good)
                except Exception as e:
                    log.warning('create string failed: %s', e)
                    fields.remove(f)
                    continue
                ok = mp.write(f, struct.pack('<Q', last_good))
                log.info('rewrite %#x (was %r) ok=%s', f, s, ok)
            if args.model_override:
                for f in list(fields):
                    mf = f + 16
                    curm = mp.q(mf)
                    if curm is None:
                        continue
                    curm_str = mp.str_at(curm, mt)
                    if curm_str != args.model_override:
                        if not is_valid_model_field(mp, f, mt):
                            log.warning('field %#x no longer matches UserCenterPluginModel (GC moved object); dropping', f)
                            fields.remove(f)
                            continue
                        try:
                            model_obj, recreated = ensure_remote_string(mp, model_obj, args.model_override, mt)
                            if recreated:
                                log.info('recreated unmanaged model string %#x (%r)', model_obj, args.model_override)
                        except Exception as e:
                            log.warning('create model string failed: %s', e)
                            fields.remove(f)
                            continue
                        okm = mp.write(mf, struct.pack('<Q', model_obj))
                        log.info('rewrite model %#x (was %r) ok=%s', mf, curm_str, okm)
            if not fields:
                log.info('no fields left; returning to reconnect loop')
                return
            time.sleep(args.interval)
    finally:
        mp.close()

def watch_loop(args, deadline):
    launched = False
    last_pid = None
    while True:
        if deadline and time.time() > deadline:
            log.info('overall duration elapsed')
            return 0
        pids = find_pids()
        if not pids:
            if getattr(args, 'launch', False) and not launched:
                log.info('MyASUS not running; launching via shell:AppsFolder')
                subprocess.Popen(['explorer.exe', r'shell:AppsFolder\B9ECED6F.ASUSPCAssistant_qmba6cd70vzyy!App'])
                launched = True
            if last_pid is not None:
                log.info('AsusMyASUS exited')
                last_pid = None
            time.sleep(2)
            continue
        pid = pids[0]
        if pid != last_pid:
            last_pid = pid
            run_for_pid(pid, args, deadline)
            if deadline and time.time() > deadline:
                log.info('overall duration elapsed')
                return 0
            last_pid = None
            time.sleep(2)
            continue
        time.sleep(1)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sn', default='')
    ap.add_argument('--model', default=None, help='WMI Win32_BaseBoard.Product; auto-detect by default')
    ap.add_argument('--model-override', default=None, help='also patch CurrentDeviceModel to this value')
    ap.add_argument('--discover-models', default='', help='comma-separated extra model strings for discovery')
    ap.add_argument('--interval', type=float, default=0.003)
    ap.add_argument('--duration', type=float, default=0, help='0 = forever')
    ap.add_argument('--log', default=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'auto_inject.log'))
    ap.add_argument('--no-stdout', action='store_true', help='do not mirror logs to stdout')
    ap.add_argument('--launch', action='store_true', help='launch MyASUS if it is not running')
    args = ap.parse_args()
    setup_logging(args.log, console=not args.no_stdout)
    if not args.sn:
        log.error('--sn is required')
        return 2
    log.info('=== auto_inject start sn=%s interval=%.3fs duration=%s ===', args.sn, args.interval, args.duration or 'forever')
    deadline = time.time() + args.duration if args.duration > 0 else None
    return watch_loop(args, deadline)

if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log.info('interrupted')
        sys.exit(0)
