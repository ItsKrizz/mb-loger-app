"""
Mercedes ML320 CDI W164 (OM642, CR4 / EDC16CP31 + кутия 722.9 VGS-NAG2) логер през J2534 (Scanmatik), CAN 500 kbit.
Дефиниции извадени локално от cr4.cbf и VGSNAG2-3.CBF (cbf files ecu/cbfparse.py).
САМО ЧЕТЕ. Позволени команди: 21 xx (четене), 3E (tester present), 10 81 / 10 92 (не-програмиращи сесии).

Пускане:
    python ml_logger.py                 # двигател: буст, VNT, P3, рейл, гориво, температури, масло
    python ml_logger.py --dyuzi         # + корекции на дюзите (21 06), за празен ход
    python ml_logger.py --kutiq         # кутия 722.9: предавки, обороти на турбината, приплъзване, налягания
    python ml_logger.py --kutiq --req 7E1 --resp 7E9   # друг адрес, ако кутията не отговаря
"""

import argparse
import csv
import json
import os
import ctypes
import datetime
import struct
import sys
import time

from obd_logger import (J2534, PASSTHRU_MSG, make_msg, find_j2534_dlls, ISO15765,
                        ISO15765_FRAME_PAD, TX_MSG_TYPE, START_OF_MESSAGE, STATUS_NOERROR,
                        CLEAR_RX_BUFFER, FLOW_CONTROL_FILTER)


def allowed(payload):
    if not payload:
        return False
    sid = payload[0]
    if sid in (0x21, 0x3E):
        return True
    if sid == 0x10 and len(payload) == 2 and payload[1] in (0x81, 0x92):
        return True
    return False


# (колона, байт в отговора (61 xx = байт 0-1), бит в байта, битове, множител, константа, със знак)
# ---- двигател CR4 (cr4.cbf, еднакво за всички варианти CR4_Diag_43h..47h) ----
E_2103 = [
    ("egr_pct",          2, 0, 16, 0.01,    0.0, 1),
    ("fuel_mm3_hub",     4, 0, 16, 0.01,    0.0, 1),
    ("p1_hPa",           6, 0, 16, 1.0,     0.0, 1),
    ("iat_T1_C",         8, 0, 16, 0.1, -273.14, 1),
    ("atm_hPa",         10, 0, 16, 1.0,     0.0, 1),
    ("throttle_pct",    12, 0, 16, 0.01,    0.0, 1),
    ("swirl_pct",       14, 0, 16, 0.01,    0.0, 1),
    ("boost_hPa",       17, 0, 16, 1.0,     0.0, 1),
    ("boost_des_hPa",   19, 0, 16, 1.0,     0.0, 1),
    ("vnt_pct",         21, 0, 16, 0.01,    0.0, 1),
    ("charge_T2_C",     23, 0, 16, 0.1, -273.14, 1),
    ("air_mg_hub",      25, 0, 16, 0.1,     0.0, 1),
    ("air_des_mg_hub",  27, 0, 16, 0.1,     0.0, 1),
    ("rpm",             29, 0, 16, 1.0,     0.0, 1),
    ("pedal_pct",       31, 0, 16, 0.012207031, 0.0, 1),
    ("coolant_C",       37, 0, 16, 0.1, -273.14, 1),
    ("meter_unit_pct",  39, 0, 16, 0.01,    0.0, 1),
    ("maf1_kgh",        45, 0, 16, 0.1,     0.0, 1),
    ("maf2_kgh",        47, 0, 16, 0.1,     0.0, 1),
]
E_2105 = [
    ("rail_valve_pct",   6, 0, 16, 0.01,    0.0, 1),
    ("speed_kmh",        8, 0, 16, 0.01,    0.0, 1),
    ("gear_info",       10, 0, 8,  1.0,     0.0, 0),
    ("fuel_temp_C",     11, 0, 16, 0.1, -273.14, 1),
    ("oil_temp_C",      19, 0, 16, 0.1, -273.14, 1),
    ("rail_bar",        23, 0, 16, 0.1,     0.0, 1),
    ("rail_des_bar",    25, 0, 16, 0.1,     0.0, 1),
]
E_2108 = [
    ("p3_hPa",           2, 0, 16, 1.0,     0.0, 1),
    ("egt_pre_cat_C",    4, 0, 16, 0.1, -273.14, 1),
    ("egt_post_cat_C",   6, 0, 16, 0.1, -273.14, 1),
    ("ambient_C",       14, 0, 16, 0.1, -273.14, 1),
    ("battery_V",       16, 0, 16, 0.01955, 0.0, 1),
    ("fuel_lp_hPa",     18, 0, 16, 1.0,     0.0, 1),
    ("lambda_pre_cat",  26, 0, 16, 0.001,   0.0, 1),
    ("lambda_post_cat", 28, 0, 16, 0.001,   0.0, 1),
    ("oil_quality",     32, 0, 16, 0.00390625, 0.0, 1),
    ("oil_level_mm",    34, 0, 16, 0.1,     0.0, 1),
    ("dpf_dp_hPa",      38, 0, 16, 1.0,     0.0, 1),
    ("rail_peak_bar",   46, 0, 16, 0.1,     0.0, 1),
    ("ecu_temp_C",      52, 0, 16, 0.1, -273.14, 1),
]
# корекции на дюзите: индекс 1..6 по реда на ECU (може да е по реда на впръскване, не по номер на цилиндъра)
E_2106 = ([(f"cyl_rpm_{i+1}", 8 + 2 * i, 0, 16, 1.0, 0.0, 1) for i in range(6)]
          + [(f"fbc_{i+1}_mm3", 20 + 2 * i, 0, 16, 0.01, 0.0, 1) for i in range(6)])

# ---- кутия 722.9 (VGSNAG2-3.CBF) ----
G_2130 = [
    ("tcc_slip_rpm",     2, 0, 16, 1.0,   0.0, 0),
    ("tcc_status",       8, 0, 8,  1.0,   0.0, 0),
    ("selector",         9, 0, 8,  1.0,   0.0, 0),
    ("program",         10, 0, 8,  1.0,   0.0, 0),
    ("gear_actual",     12, 0, 4,  1.0,   0.0, 0),
    ("gear_target",     12, 4, 4,  1.0,   0.0, 0),
    ("atf_temp_C",      13, 0, 8,  1.0, -50.0, 0),
    ("engine_nm",       14, 0, 16, 1.0,   0.0, 1),
    ("engine_nm_conv",  16, 0, 16, 1.0,   0.0, 1),
]
G_2131 = [
    ("output_rpm",       4, 0, 16, 1.0, 0.0, 0),
    ("turbine_rpm",      6, 0, 16, 1.0, 0.0, 0),
    ("engine_rpm",       8, 0, 16, 1.0, 0.0, 0),
    ("speed_rear_kmh",  18, 0, 16, 0.1, 0.0, 0),
    ("speed_front_kmh", 20, 0, 16, 0.1, 0.0, 0),
]
G_2133 = [
    ("p_K1_mbar",        2, 0, 16, 1.0, 0.0, 0),
    ("p_B1_mbar",        4, 0, 16, 1.0, 0.0, 0),
    ("p_B3_mbar",        6, 0, 16, 1.0, 0.0, 0),
    ("p_K3_mbar",        8, 0, 16, 1.0, 0.0, 0),
    ("p_K2_mbar",       10, 0, 16, 1.0, 0.0, 0),
    ("p_B2_mbar",       12, 0, 16, 1.0, 0.0, 0),
    ("p_work_mbar",     14, 0, 16, 1.0, 0.0, 0),
    ("p_tcc_mbar",      16, 0, 16, 1.0, 0.0, 0),
]
# 21 34: при VGS1/2 маслото е байт 12 (-50), при VGS3 байт 11-12 x0.1 - пишем и двете, ще видим коя е правдоподобна
G_2134 = [
    ("battery_tcu_V",    2, 0, 16, 0.025, 0.0, 0),
    ("atf_temp34_C",    12, 0, 8,  1.0, -50.0, 0),
    ("atf_temp34_vgs3_C", 11, 0, 16, 0.1, 0.0, 0),
]
GEAR = {0: "N", 1: "1", 2: "2", 3: "3", 4: "4", 5: "5", 6: "6", 7: "7", 10: "R3", 11: "R1", 12: "R2", 13: "P", 14: "без момент", 15: "-"}
SELECTOR = {0: "init", 7: "D", 8: "N", 9: "R", 10: "P", 11: "N-D", 12: "R-N", 13: "P-R", 99: "-", 101: "+", 255: "-"}
PROGRAM = {0: "S", 1: "C", 2: "A", 3: "M"}
TCC = {0: "отворена", 1: "отв->плъзга", 2: "плъзга->отв", 3: "плъзга", 4: "плъзга->затв", 5: "затв->плъзга", 6: "затворена"}


def decode(body, defs):
    out = {}
    for name, b0, bit, ln, mul, add, signed in defs:
        if ln == 16:
            if b0 + 2 > len(body):
                continue
            raw = (body[b0] << 8) | body[b0 + 1]
            if signed and raw >= 0x8000:
                raw -= 0x10000
        elif ln == 8:
            if b0 + 1 > len(body):
                continue
            raw = body[b0]
            if signed and raw >= 0x80:
                raw -= 0x100
        else:
            if b0 + 1 > len(body):
                continue
            raw = (body[b0] >> bit) & ((1 << ln) - 1)
        v = raw * mul + add
        out[name] = round(v, 4) if (mul != 1 or add) else raw
    return out


class Conn(J2534):
    def __init__(self, dll, req, resp):
        super().__init__(dll)
        self.req, self.resp = req, resp

    def open(self):
        self._chk(self.d.PassThruOpen(None, ctypes.byref(self.dev)), "PassThruOpen")
        self._chk(self.d.PassThruConnect(self.dev, ISO15765, 0, 500000, ctypes.byref(self.ch)), "PassThruConnect")
        mask = make_msg(0xFFFFFFFF, flags=ISO15765_FRAME_PAD)
        patt = make_msg(self.resp, flags=ISO15765_FRAME_PAD)
        fc = make_msg(self.req, flags=ISO15765_FRAME_PAD)
        fid = ctypes.c_ulong()
        self._chk(self.d.PassThruStartMsgFilter(self.ch, FLOW_CONTROL_FILTER, ctypes.byref(mask),
                                                ctypes.byref(patt), ctypes.byref(fc), ctypes.byref(fid)),
                  "PassThruStartMsgFilter")
        self.d.PassThruIoctl(self.ch, CLEAR_RX_BUFFER, None, None)

    def request_raw(self, payload, timeout_ms=300):
        if not allowed(bytes(payload)):
            raise RuntimeError(f"БЛОКИРАНА команда {bytes(payload).hex()}")
        self.d.PassThruIoctl(self.ch, CLEAR_RX_BUFFER, None, None)
        m = make_msg(self.req, bytes(payload), ISO15765_FRAME_PAD)
        n = ctypes.c_ulong(1)
        rc = self.d.PassThruWriteMsgs(self.ch, ctypes.byref(m), ctypes.byref(n), 500)
        if rc != STATUS_NOERROR:
            return "err", rc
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
            if struct.unpack(">I", data[:4])[0] != self.resp:
                continue
            body = data[4:]
            if body[0] == 0x7F:
                if len(body) >= 3 and body[2] == 0x78:
                    t_end = time.time() + 1.0
                    continue
                return "neg", body[2] if len(body) >= 3 else 0
            return "ok", body
        return "none", None


# ---- режим „Моя“: всички четими стойности от ml_katalog.json (извадени локално от CBF, не са в GitHub) ----
KAT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ml_katalog.json")
BUILTIN = {"m": {0x03: E_2103, 0x05: E_2105, 0x08: E_2108, 0x06: E_2106},
           "g": {0x30: G_2130, 0x31: G_2131, 0x33: G_2133, 0x34: G_2134}}
DER_ML = {"m": {"boost_rel_bar": ["boost_hPa", "atm_hPa"], "boost_des_rel_bar": ["boost_des_hPa", "atm_hPa"],
                "p3_p2_ratio": ["p3_hPa", "boost_hPa"], "lambda_ecu": ["air_mg_hub", "fuel_mm3_hub"], "maf_kgh": ["maf1_kgh", "maf2_kgh"]},
          "g": {"conv_slip_rpm": ["engine_rpm", "turbine_rpm"], "gear_txt": ["gear_actual"], "gear_target_txt": ["gear_target"],
                "selector_txt": ["selector"], "program_txt": ["program"], "tcc_txt": ["tcc_status"]}}


def load_katalog():
    try:
        with open(KAT_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def all_defs(e, kat=None):
    """{блок: [(колона, байт, бит, дължина, множител, константа, със знак)]} = вградените + каталога."""
    kat = kat if kat is not None else load_katalog()
    out = {b: list(d) for b, d in BUILTIN[e].items()}
    for bhex, rows in ((kat or {}).get(e) or {}).items():
        blk = int(bhex, 16)
        have = {d[0] for d in out.get(blk, [])}
        out.setdefault(blk, []).extend((k, b0, 0, ln, mul, add, sg) for k, n, u, b0, ln, mul, add, sg in rows if k not in have)
    return out


def derive_engine(row):
    atm = row.get("atm_hPa")
    if row.get("boost_hPa") is not None and atm:
        row["boost_rel_bar"] = round((row["boost_hPa"] - atm) / 1000, 3)
        if row.get("boost_des_hPa") is not None:
            row["boost_des_rel_bar"] = round((row["boost_des_hPa"] - atm) / 1000, 3)
    if row.get("p3_hPa") and row.get("boost_hPa"):
        row["p3_p2_ratio"] = round(row["p3_hPa"] / row["boost_hPa"], 2)     # противоналягане / буст
    f, a = row.get("fuel_mm3_hub"), row.get("air_mg_hub")
    if f and a and f > 1:
        row["lambda_ecu"] = round(a / (f * 0.835 * 14.5), 3)
    if row.get("maf1_kgh") is not None and row.get("maf2_kgh") is not None:
        row["maf_kgh"] = round(row["maf1_kgh"] + row["maf2_kgh"], 1)


def derive_gearbox(row):
    if row.get("engine_rpm") is not None and row.get("turbine_rpm") is not None:
        row["conv_slip_rpm"] = row["engine_rpm"] - row["turbine_rpm"]
    row["gear_txt"] = GEAR.get(row.get("gear_actual"), row.get("gear_actual"))
    row["gear_target_txt"] = GEAR.get(row.get("gear_target"), row.get("gear_target"))
    row["selector_txt"] = SELECTOR.get(row.get("selector"), row.get("selector"))
    row["program_txt"] = PROGRAM.get(row.get("program"), row.get("program"))
    row["tcc_txt"] = TCC.get(row.get("tcc_status"), row.get("tcc_status"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dll")
    ap.add_argument("--kutiq", action="store_true", help="кутия 722.9 вместо двигател")
    ap.add_argument("--dyuzi", action="store_true", help="двигател + корекции на дюзите (21 06)")
    ap.add_argument("--req", help="адрес на заявката, hex (двигател 7E0, кутия 7E1)")
    ap.add_argument("--resp", help="адрес на отговора, hex (двигател 7E8, кутия 7E9)")
    ap.add_argument("--koloni", default="", help="режим „Моя“: само тези колони (запетаи); блоковете се избират сами")
    ap.add_argument("--out")
    args = ap.parse_args()

    if args.kutiq:
        blocks = [(0x30, G_2130), (0x31, G_2131), (0x33, G_2133), (0x34, G_2134)]
        req, resp, prefix, name = 0x7E1, 0x7E9, "ml_kutiq", "Кутията"
        derived = ["conv_slip_rpm", "gear_txt", "gear_target_txt", "selector_txt", "program_txt", "tcc_txt"]
        derive = derive_gearbox
    else:
        blocks = [(0x03, E_2103), (0x05, E_2105), (0x08, E_2108)] + ([(0x06, E_2106)] if args.dyuzi else [])
        req, resp, prefix, name = 0x7E0, 0x7E8, "ml_dvigatel", "Двигателят"
        derived = ["boost_rel_bar", "boost_des_rel_bar", "p3_p2_ratio", "lambda_ecu", "maf_kgh"]
        derive = derive_engine
    if args.koloni:                      # „Моя“: само нужните блокове и избраните колони, в избрания ред
        e = "g" if args.kutiq else "m"
        defs = all_defs(e)
        if not os.path.exists(KAT_PATH):
            print("[!] Няма ml_katalog.json до ml_logger.py - има само основните стойности.")
        key2blk = {d[0]: b for b, ds in defs.items() for d in ds}
        want = [c.strip() for c in args.koloni.split(",") if c.strip()]
        need = set()

        def walk(k):
            if k in DER_ML[e]:
                for x in DER_ML[e][k]:
                    walk(x)
            elif k in key2blk:
                need.add(key2blk[k])
        for k in want:
            walk(k)
        miss = [k for k in want if k not in key2blk and k not in DER_ML[e]]
        if miss:
            print("[!] Тези колони ги няма и ги пропускам:", ", ".join(miss))
        if not need:
            sys.exit("Не е избрана нито една стойност, която логерът може да чете.")
        blocks = [(b, defs[b]) for b in sorted(need)]
        derived = [k for k in want if k in DER_ML[e]]
        prefix = ("ml_kutiq" if args.kutiq else "ml_dvigatel") + "_moya"
        print(f"„Моя“: {len(want) - len(miss)} стойности от {len(blocks)} блока:", " ".join(f"21 {b:02X}" for b, _ in blocks))
    if args.req:
        req = int(args.req, 16)
    if args.resp:
        resp = int(args.resp, 16)
    first = blocks[0][0]

    dlls = find_j2534_dlls()
    dll = args.dll or (dlls[0][1] if dlls else None)
    if not dll:
        sys.exit("Няма J2534 драйвер. Дай --dll път.")
    print("Ползвам:", dll, f" адрес {req:03X}/{resp:03X}")
    j = Conn(dll, req, resp)
    j.open()
    session = False
    NEG = {0x10: "общ отказ", 0x11: "услугата не се поддържа", 0x12: "блокът не се поддържа", 0x22: "условията не са изпълнени",
           0x31: "извън обхват", 0x33: "иска достъп (security)", 0x78: "чака", 0x80: "не в тази сесия"}

    def probe():
        ok = []
        for blk, defs in blocks:
            try:
                s, b = j.request_raw([0x21, blk], 500)
            except Exception as e:
                s, b = "err", str(e)
            if s == "ok" and b[:2] == bytes([0x61, blk]):
                print(f"  21 {blk:02X}: OK, дължина {len(b)}")
                ok.append((blk, defs))
            else:
                txt = f"{s} 0x{b:02X} ({NEG.get(b, '?')})" if s == "neg" else f"{s} {b if b is not None else ''}"
                print(f"  21 {blk:02X}: {txt}")
        return ok

    try:
        print("Проба без сесия:")
        good = probe()
        if not good:
            for sess in (0x92, 0x81):
                s2, b2 = j.request_raw([0x10, sess], 500)
                print(f"Сесия 10 {sess:02X}:", s2, b2.hex() if s2 == "ok" else (f"0x{b2:02X} ({NEG.get(b2, '?')})" if s2 == "neg" else b2))
                if s2 == "ok":
                    session = True
                    print("Проба със сесия:")
                    good = probe()
                    if good:
                        break
        if not good:
            sys.exit(f"{name} ({req:03X}/{resp:03X}) не отговаря на нито един блок. Контакт ON? Star/Xentry затворен? "
                     "Прати ми редовете отгоре.")
        blocks = good
        first = blocks[0][0]
        print("Ще чета:", " ".join(f"21 {b:02X}" for b, _ in blocks))

        fname = args.out or datetime.datetime.now().strftime(prefix + "_%Y%m%d_%H%M%S.csv")
        cols = ["time_s"] + [d[0] for _, defs in blocks for d in defs] + derived
        if args.koloni:
            have = set(cols)
            cols = ["time_s"] + [k for k in want if k in have and k != "time_s"]
        t0 = time.time(); last_tp = time.time()
        with open(fname, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            print(f"Записвам в {fname}. Ctrl+C за край.")
            n = 0
            fails = 0
            while True:
                row = {"time_s": round(time.time() - t0, 3)}
                got = False
                for blk, defs in blocks:
                    try:
                        st, body = j.request_raw([0x21, blk])
                    except Exception as e:
                        st, body = "err", str(e)
                    if st == "ok" and body[:2] == bytes([0x61, blk]):
                        row.update(decode(body, defs))
                        got = got or blk == first
                if not got:
                    fails += 1
                    if fails in (5, 20):
                        print(f"\n[!] {name} не отговаря - продължавам да питам...")
                    if fails % 40 == 0:
                        print("\n[!] Преконектвам адаптера...")
                        try:
                            j.close()
                        except Exception:
                            pass
                        time.sleep(1.0)
                        try:
                            j.open()
                            if session:
                                j.request_raw([0x10, 0x92])
                        except Exception as e:
                            print("   неуспешно:", e)
                    time.sleep(0.05)
                    continue
                fails = 0
                if session and time.time() - last_tp > 2.0:
                    j.request_raw([0x3E, 0x01], 100)
                    last_tp = time.time()
                derive(row)
                w.writerow(row)
                n += 1
                if n % 4 == 0:
                    fh.flush()
                    if args.kutiq:
                        print(f"\rлост {row.get('selector_txt','-')} пред {row.get('gear_txt','-')}->{row.get('gear_target_txt','-')} "
                              f"дв {row.get('engine_rpm',0):5} турб {row.get('turbine_rpm',0):5} пл {row.get('conv_slip_rpm',0):5} "
                              f"масло {row.get('atf_temp_C','-')}°C раб {row.get('p_work_mbar',0):5} B3 {row.get('p_B3_mbar',0):5} mbar   ",
                              end="", flush=True)
                    else:
                        print(f"\r{row.get('rpm',0):5.0f}rpm пед{row.get('pedal_pct',0):4.0f}% гор{row.get('fuel_mm3_hub',0):5.1f} "
                              f"буст{row.get('boost_rel_bar',0) or 0:5.2f}/{row.get('boost_des_rel_bar',0) or 0:4.2f} "
                              f"VNT{row.get('vnt_pct',0):4.0f}% P3 {row.get('p3_hPa',0):5.0f} рейл{row.get('rail_bar',0):5.0f} "
                              f"масло {row.get('oil_temp_C',0):3.0f}°C   ", end="", flush=True)
    except KeyboardInterrupt:
        print("\nСпряно.")
    finally:
        j.close()


if __name__ == "__main__":
    main()
