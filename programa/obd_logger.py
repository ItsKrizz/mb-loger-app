"""
OBD-II логер през J2534 (Scanmatik или друг PassThru адаптер), CAN 500 kbit.
Записва общите OBD параметри в CSV файл.

Пускане (в Command Prompt, в папката на скрипта):
    python obd_logger.py --list            # показва намерените J2534 адаптери
    python obd_logger.py --supported       # показва кои PID-ове поддържа ECU-то
    python obd_logger.py                   # записва, докато не натиснеш Ctrl+C
    python obd_logger.py --dll "C:\\път\\до\\драйвера.dll"   # ако искаш точно определен DLL

Изисква: Windows, Python 3 със същата битовост като J2534 драйвера (обикновено 32-bit).
"""

import argparse
import csv
import ctypes
import datetime
import struct
import sys
import time

# ---------------- J2534 константи ----------------
ISO15765 = 6
FLOW_CONTROL_FILTER = 3
ISO15765_FRAME_PAD = 0x40
CLEAR_RX_BUFFER = 0x08
TX_MSG_TYPE = 0x01
START_OF_MESSAGE = 0x02
STATUS_NOERROR = 0

REQ_ID = 0x7E0   # заявка към двигателното ECU
RESP_ID = 0x7E8  # отговор от двигателното ECU


class PASSTHRU_MSG(ctypes.Structure):
    _fields_ = [
        ("ProtocolID", ctypes.c_ulong),
        ("RxStatus", ctypes.c_ulong),
        ("TxFlags", ctypes.c_ulong),
        ("Timestamp", ctypes.c_ulong),
        ("DataSize", ctypes.c_ulong),
        ("ExtraDataIndex", ctypes.c_ulong),
        ("Data", ctypes.c_ubyte * 4128),
    ]


def make_msg(can_id, payload=b"", flags=0):
    m = PASSTHRU_MSG()
    m.ProtocolID = ISO15765
    m.TxFlags = flags
    data = struct.pack(">I", can_id) + bytes(payload)
    m.DataSize = len(data)
    for i, b in enumerate(data):
        m.Data[i] = b
    return m


def find_j2534_dlls():
    """Чете регистъра на Windows за инсталирани J2534 драйвери."""
    import winreg
    found = []
    for root in (r"SOFTWARE\PassThruSupport.04.04", r"SOFTWARE\WOW6432Node\PassThruSupport.04.04"):
        try:
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root)
        except OSError:
            continue
        i = 0
        while True:
            try:
                name = winreg.EnumKey(k, i)
            except OSError:
                break
            i += 1
            try:
                sk = winreg.OpenKey(k, name)
                lib, _ = winreg.QueryValueEx(sk, "FunctionLibrary")
                found.append((name, lib))
            except OSError:
                pass
    # без дубликати
    seen, out = set(), []
    for n, l in found:
        if l.lower() not in seen:
            seen.add(l.lower())
            out.append((n, l))
    return out


class J2534:
    def __init__(self, dll_path):
        try:
            self.d = ctypes.WinDLL(dll_path)
        except OSError as e:
            bits = struct.calcsize("P") * 8
            sys.exit(f"Не мога да заредя {dll_path}: {e}\n"
                     f"Твоят Python е {bits}-битов. Ако драйверът е 32-битов, инсталирай 32-битов Python.")
        self.dev = ctypes.c_ulong()
        self.ch = ctypes.c_ulong()

    def _chk(self, rc, what):
        if rc != STATUS_NOERROR:
            buf = ctypes.create_string_buffer(256)
            try:
                self.d.PassThruGetLastError(buf)
            except Exception:
                pass
            raise RuntimeError(f"{what} грешка {rc}: {buf.value.decode(errors='ignore')}")

    def open(self):
        self._chk(self.d.PassThruOpen(None, ctypes.byref(self.dev)), "PassThruOpen")
        self._chk(self.d.PassThruConnect(self.dev, ISO15765, 0, 500000, ctypes.byref(self.ch)), "PassThruConnect")
        # J2534: mask, pattern и flow control трябва да са с еднакви DataSize и TxFlags
        mask = make_msg(0xFFFFFFFF, flags=ISO15765_FRAME_PAD)
        patt = make_msg(RESP_ID, flags=ISO15765_FRAME_PAD)
        fc = make_msg(REQ_ID, flags=ISO15765_FRAME_PAD)
        fid = ctypes.c_ulong()
        self._chk(self.d.PassThruStartMsgFilter(self.ch, FLOW_CONTROL_FILTER, ctypes.byref(mask),
                                                ctypes.byref(patt), ctypes.byref(fc), ctypes.byref(fid)),
                  "PassThruStartMsgFilter")
        self.d.PassThruIoctl(self.ch, CLEAR_RX_BUFFER, None, None)

    def close(self):
        try:
            self.d.PassThruDisconnect(self.ch)
        finally:
            self.d.PassThruClose(self.dev)

    def request(self, payload, timeout_ms=150):
        """Праща заявка към ECU и връща отговора (без CAN ID-то) или None."""
        self.d.PassThruIoctl(self.ch, CLEAR_RX_BUFFER, None, None)
        m = make_msg(REQ_ID, payload, ISO15765_FRAME_PAD)
        n = ctypes.c_ulong(1)
        self._chk(self.d.PassThruWriteMsgs(self.ch, ctypes.byref(m), ctypes.byref(n), 100), "PassThruWriteMsgs")
        t_end = time.time() + timeout_ms / 1000
        while time.time() < t_end:
            r = PASSTHRU_MSG()
            n = ctypes.c_ulong(1)
            rc = self.d.PassThruReadMsgs(self.ch, ctypes.byref(r), ctypes.byref(n), 20)
            if rc != STATUS_NOERROR or n.value == 0:
                continue
            if r.RxStatus & (TX_MSG_TYPE | START_OF_MESSAGE) or r.DataSize <= 4:
                continue
            data = bytes(r.Data[:r.DataSize])
            if struct.unpack(">I", data[:4])[0] != RESP_ID:
                continue
            body = data[4:]
            if body[0] == 0x7F:   # отрицателен отговор
                if len(body) >= 3 and body[2] == 0x78:   # "чакай", ECU-то още мисли
                    t_end = time.time() + 1.0
                    continue
                return None
            return body
        return None


# ---------------- OBD mode 01 PID-ове ----------------
# PID: (име в CSV, брой байтове, формула)
PIDS = {
    0x0C: ("rpm", 2, lambda a: (a[0] * 256 + a[1]) / 4),
    0x0B: ("map_abs_hPa", 1, lambda a: a[0] * 10),
    0x33: ("baro_hPa", 1, lambda a: a[0] * 10),
    0x10: ("maf_g_s", 2, lambda a: (a[0] * 256 + a[1]) / 100),
    0x0F: ("iat_C", 1, lambda a: a[0] - 40),
    0x05: ("coolant_C", 1, lambda a: a[0] - 40),
    0x04: ("load_pct", 1, lambda a: a[0] * 100 / 255),
    0x49: ("pedal_pct", 1, lambda a: a[0] * 100 / 255),
    0x0D: ("speed_kmh", 1, lambda a: a[0]),
    0x23: ("rail_bar", 2, lambda a: (a[0] * 256 + a[1]) * 10 / 100),
}
FAST = [0x0C, 0x0B, 0x10, 0x0F, 0x49, 0x23]   # всеки цикъл
SLOW = [0x33, 0x05, 0x04, 0x0D]               # на всеки ~1 s


def supported_pids(j):
    sup = set()
    for base in (0x00, 0x20, 0x40, 0x60):
        r = j.request(bytes([0x01, base]), 500)
        if not r or r[0] != 0x41 or len(r) < 6:
            break
        bits = int.from_bytes(r[2:6], "big")
        for i in range(32):
            if bits & (1 << (31 - i)):
                sup.add(base + i + 1)
        if not (bits & 1):
            break
    return sup


def parse_multi(resp, req_pids):
    """Разчита отговор 41 PID data PID data ..."""
    out = {}
    if not resp or resp[0] != 0x41:
        return out
    i = 1
    while i < len(resp):
        pid = resp[i]
        if pid not in PIDS:
            break
        name, nb, f = PIDS[pid]
        if i + 1 + nb > len(resp):
            break
        out[name] = f(resp[i + 1:i + 1 + nb])
        i += 1 + nb
    return out


def query(j, pids, multi_ok):
    vals = {}
    if multi_ok:
        for k in range(0, len(pids), 6):
            grp = pids[k:k + 6]
            vals.update(parse_multi(j.request(bytes([0x01] + grp)), grp))
    else:
        for p in pids:
            vals.update(parse_multi(j.request(bytes([0x01, p])), [p]))
    return vals


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dll", help="път до J2534 DLL (иначе първият от регистъра)")
    ap.add_argument("--list", action="store_true", help="покажи J2534 адаптерите")
    ap.add_argument("--supported", action="store_true", help="покажи поддържаните PID-ове")
    ap.add_argument("--out", help="име на CSV файла")
    args = ap.parse_args()

    dlls = find_j2534_dlls()
    if args.list or (not args.dll and not dlls):
        print("Намерени J2534 адаптери:")
        for n, l in dlls:
            print(f"  {n}: {l}")
        if not dlls:
            print("  (няма) Инсталирай драйвера на Scanmatik или дай --dll")
        return
    dll = args.dll or dlls[0][1]
    print("Ползвам:", dll)

    j = J2534(dll)
    j.open()
    try:
        sup = supported_pids(j)
        print("Поддържани PID-ове:", " ".join(f"{p:02X}" for p in sorted(sup)) or "(няма отговор, провери контакта)")
        if args.supported:
            for p in sorted(sup):
                if p in PIDS:
                    print(f"  {p:02X} = {PIDS[p][0]}")
            return
        fast = [p for p in FAST if p in sup] or FAST
        slow = [p for p in SLOW if p in sup] or SLOW
        multi_ok = bool(parse_multi(j.request(bytes([0x01] + fast[:2])), fast[:2]).keys() >= {PIDS[fast[0]][0], PIDS[fast[1]][0]})
        print("Няколко PID-а в една заявка:", "да" if multi_ok else "не")

        fname = args.out or datetime.datetime.now().strftime("log_%Y%m%d_%H%M%S.csv")
        cols = ["time_s"] + [PIDS[p][0] for p in fast + slow] + ["boost_rel_bar", "maf_mg_hub"]
        last_slow, slow_vals = 0.0, {}
        t0 = time.time()
        with open(fname, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            print(f"Записвам в {fname}. Ctrl+C за край.")
            n = 0
            while True:
                row = {"time_s": round(time.time() - t0, 3)}
                row.update(query(j, fast, multi_ok))
                if time.time() - last_slow > 1.0:
                    slow_vals = query(j, slow, multi_ok)
                    last_slow = time.time()
                row.update(slow_vals)
                if "map_abs_hPa" in row and "baro_hPa" in row:
                    row["boost_rel_bar"] = round((row["map_abs_hPa"] - row["baro_hPa"]) / 1000, 3)
                if row.get("maf_g_s") and row.get("rpm"):
                    row["maf_mg_hub"] = round(row["maf_g_s"] * 30000 / row["rpm"], 1)
                w.writerow(row)
                n += 1
                if n % 10 == 0:
                    fh.flush()
                    print(f"\r{row.get('rpm', 0):6.0f} rpm  буст {row.get('boost_rel_bar', 0):5.2f} bar  "
                          f"MAF {row.get('maf_mg_hub', 0):6.0f} mg/Hub  IAT {row.get('iat_C', 0):4.0f}°C   ",
                          end="", flush=True)
    except KeyboardInterrupt:
        print("\nСпряно.")
    finally:
        j.close()


if __name__ == "__main__":
    main()
