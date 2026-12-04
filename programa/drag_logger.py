"""
Засичане на ускорение (като Dragy) + наклон от кутията.
Двигател (0x7E0, блок 21 05: скорост, обороти, педал, буст, гориво, предавка) - всеки цикъл, бързо.
Кутия   (0x7E1, блок 21 32: наклон) - на всеки 4-ти цикъл.
САМО ЧЕТЕ (21 xx, 3E, 10 81/92).

Пускане:  python drag_logger.py            -> drag_log_дата_час.csv, Ctrl+C за край
          python drag_logger.py --ot 80 --do 120
На екрана: когато минеш началната скорост с газ над 90%, тръгва хронометърът; при крайната показва времето.
"""
import argparse
import csv
import ctypes
import datetime
import struct
import sys
import time

from obd_logger import (J2534, PASSTHRU_MSG, make_msg, find_j2534_dlls, ISO15765,
                        ISO15765_FRAME_PAD, TX_MSG_TYPE, START_OF_MESSAGE, STATUS_NOERROR,
                        CLEAR_RX_BUFFER, FLOW_CONTROL_FILTER)

ENG = (0x7E0, 0x7E8)
EGS = (0x7E1, 0x7E9)

# 21 05 (двигател)
DEF_ENG = [("pedal_pct", 16, 16, 0.012207031, 0.0), ("boost_hPa", 32, 16, 1.0, 0.0),
           ("coolant_C", 48, 16, 0.1, -273.14), ("rpm", 64, 16, 1.0, 0.0), ("gear_info", 80, 8, 1.0, 0.0),
           ("fuel_mm3_hub", 88, 16, 0.01, 0.0), ("vnt_pct", 120, 16, 0.012207031, 0.0),
           ("speed_kmh", 136, 16, 0.01, 0.0)]
# 21 32 (кутия): наклон, със знак
SLOPE_BIT, SLOPE_MUL = 64, 0.001
SEGMENTS = [(0, 100), (60, 100), (80, 120), (100, 140)]


def allowed(p):
    return bool(p) and (p[0] in (0x21, 0x3E) or (p[0] == 0x10 and len(p) == 2 and p[1] in (0x81, 0x92)))


def dec(body, defs):
    out = {}
    for name, bit, ln, mul, off in defs:
        b0 = bit // 8
        if ln == 16 and b0 + 2 <= len(body):
            out[name] = round(((body[b0] << 8) | body[b0 + 1]) * mul + off, 3)
        elif ln == 8 and b0 + 1 <= len(body):
            out[name] = round(body[b0] * mul + off, 3)
    return out


class Dual(J2534):
    """Един CAN канал, два филтъра: двигател и кутия."""
    def open(self):
        self._chk(self.d.PassThruOpen(None, ctypes.byref(self.dev)), "PassThruOpen")
        self._chk(self.d.PassThruConnect(self.dev, ISO15765, 0, 500000, ctypes.byref(self.ch)), "PassThruConnect")
        for req, resp in (ENG, EGS):
            mask = make_msg(0xFFFFFFFF, flags=ISO15765_FRAME_PAD)
            patt = make_msg(resp, flags=ISO15765_FRAME_PAD)
            fc = make_msg(req, flags=ISO15765_FRAME_PAD)
            fid = ctypes.c_ulong()
            self._chk(self.d.PassThruStartMsgFilter(self.ch, FLOW_CONTROL_FILTER, ctypes.byref(mask),
                                                    ctypes.byref(patt), ctypes.byref(fc), ctypes.byref(fid)),
                      "PassThruStartMsgFilter")
        self.d.PassThruIoctl(self.ch, CLEAR_RX_BUFFER, None, None)

    def req(self, ids, payload, timeout_ms=250):
        if not allowed(bytes(payload)):
            raise RuntimeError("БЛОКИРАНА команда")
        req_id, resp_id = ids
        self.d.PassThruIoctl(self.ch, CLEAR_RX_BUFFER, None, None)
        m = make_msg(req_id, bytes(payload), ISO15765_FRAME_PAD)
        n = ctypes.c_ulong(1)
        if self.d.PassThruWriteMsgs(self.ch, ctypes.byref(m), ctypes.byref(n), 500) != STATUS_NOERROR:
            return None
        t_end = time.time() + timeout_ms / 1000
        while time.time() < t_end:
            r = PASSTHRU_MSG()
            n = ctypes.c_ulong(1)
            if self.d.PassThruReadMsgs(self.ch, ctypes.byref(r), ctypes.byref(n), 20) != STATUS_NOERROR or n.value == 0:
                continue
            if r.RxStatus & (TX_MSG_TYPE | START_OF_MESSAGE) or r.DataSize <= 4:
                continue
            data = bytes(r.Data[:r.DataSize])
            if struct.unpack(">I", data[:4])[0] != resp_id:
                continue
            body = data[4:]
            if body[0] == 0x7F:
                if len(body) >= 3 and body[2] == 0x78:
                    t_end = time.time() + 1.0
                    continue
                return None
            return body
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dll")
    ap.add_argument("--ot", type=float)
    ap.add_argument("--do", type=float)
    ap.add_argument("--out")
    args = ap.parse_args()
    segs = [(args.ot, args.do)] if args.ot is not None and args.do is not None else SEGMENTS

    dlls = find_j2534_dlls()
    dll = args.dll or (dlls[0][1] if dlls else None)
    if not dll:
        sys.exit("Няма J2534 драйвер.")
    print("Ползвам:", dll)
    j = Dual(dll)
    j.open()
    try:
        if not j.req(ENG, [0x21, 0x05]):
            j.req(ENG, [0x10, 0x92])
            if not j.req(ENG, [0x21, 0x05]):
                sys.exit("Двигателят не отговаря на 21 05. Контакт ON? Xentry затворен?")
        egs_ok = j.req(EGS, [0x21, 0x32]) is not None
        print("Наклон от кутията:", "ДА" if egs_ok else "НЕ (ще засича без наклон)")
        fname = args.out or datetime.datetime.now().strftime("drag_log_%Y%m%d_%H%M%S.csv")
        cols = ["time_s", "speed_kmh", "rpm", "pedal_pct", "gear_info", "boost_hPa", "fuel_mm3_hub",
                "vnt_pct", "coolant_C", "slope_raw"]
        t0 = time.time()
        timers = {s: None for s in segs}       # (t_start, [наклони])
        slope = None
        prev = None
        loops = 0
        results = []
        with open(fname, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            print(f"Записвам в {fname}. Отсечки: " + ", ".join(f"{a:.0f}-{b:.0f}" for a, b in segs) + ". Ctrl+C за край.")
            while True:
                loops += 1
                body = j.req(ENG, [0x21, 0x05])
                if not body or body[:2] != b"\x61\x05":
                    time.sleep(0.02)
                    continue
                row = {"time_s": round(time.time() - t0, 3)}
                row.update(dec(body, DEF_ENG))
                if egs_ok and loops % 4 == 0:
                    b2 = j.req(EGS, [0x21, 0x32])
                    if b2 and b2[:2] == b"\x61\x32" and len(b2) >= 10:
                        raw = (b2[8] << 8) | b2[9]
                        if raw >= 0x8000:
                            raw -= 0x10000
                        slope = round(raw * SLOPE_MUL, 3)
                row["slope_raw"] = slope
                w.writerow(row)
                v, t, ped = row.get("speed_kmh", 0), row["time_s"], row.get("pedal_pct", 0)
                if prev:
                    pv, pt = prev
                    for (a, b), st in list(timers.items()):
                        if st is None and pv < a <= v and ped >= 90:
                            ts = pt + (a - pv) * (t - pt) / (v - pv) if v != pv else t
                            timers[(a, b)] = (ts, [])
                        elif st is not None:
                            if slope is not None:
                                st[1].append(slope)
                            if ped < 50 or v < pv - 3:
                                timers[(a, b)] = None          # отпусна газта - отменено
                            elif pv < b <= v:
                                te = pt + (b - pv) * (t - pt) / (v - pv)
                                sl = sum(st[1]) / len(st[1]) if st[1] else None
                                txt = f"\n*** {a:.0f}-{b:.0f} км/ч: {te - st[0]:.2f} s" + (f"   наклон (сурово) {sl:+.3f}" if sl is not None else "")
                                print(txt)
                                results.append(txt.strip())
                                timers[(a, b)] = None
                prev = (v, t)
                if loops % 5 == 0:
                    fh.flush()
                    run = [f"{a:.0f}-{b:.0f}: {row['time_s'] - st[0]:4.1f}s" for (a, b), st in timers.items() if st]
                    print(f"\r{v:6.1f} км/ч {row.get('rpm', 0):5.0f}rpm пед{ped:4.0f}% пред {row.get('gear_info', '-')}"
                          f" наклон {slope if slope is not None else '-'}  {'  '.join(run):<30}", end="", flush=True)
    except KeyboardInterrupt:
        print("\nСпряно.")
        if 'results' in locals() and results:
            print("Резултати:"); [print("  " + r) for r in results]
    finally:
        j.close()


if __name__ == "__main__":
    main()
