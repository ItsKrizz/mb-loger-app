"""
Mercedes CR3 (EDC16, OM646, W211) логер през J2534 (Scanmatik), CAN 500 kbit.
Чете Mercedes живите данни (KWP2000 21 03 и 21 13), дефиниции от cr3.cbf (CR3_Diag_05h/20h).
САМО ЧЕТЕ. Позволени команди: 21 xx (четене), 3E (tester present), 10 81 / 10 92 (не-програмиращи сесии).

Пускане (Command Prompt в папката):
    python mb_logger.py              # запис в CSV, Ctrl+C за край
    python mb_logger.py --no-maf     # без 21 13 (по-бързо, без kg/h)
    python mb_logger.py --dll "C:\\...\\driver.dll"
"""

import argparse
import csv
import ctypes
import datetime
import struct
import sys
import time
from collections import deque

try:
    import cr3_extra
except ImportError:
    cr3_extra = None

from obd_logger import (J2534, PASSTHRU_MSG, make_msg, find_j2534_dlls, ISO15765,
                        ISO15765_FRAME_PAD, TX_MSG_TYPE, START_OF_MESSAGE, STATUS_NOERROR,
                        CLEAR_RX_BUFFER, REQ_ID, RESP_ID)

# ---- защита: само безопасни команди ----
def allowed(payload):
    if not payload:
        return False
    sid = payload[0]
    if sid in (0x21, 0x3E, 0x01):
        return True
    if sid == 0x10 and len(payload) == 2 and payload[1] in (0x81, 0x92):
        return True
    return False

# ---- дефиниции от cr3.cbf ----
# (колона, бит от началото на отговора, дължина, множител, отместване)
DEF_2103 = [
    ("air_mg_hub",      16, 16, 0.1,        0.0),
    ("iat_T1_C",        32, 16, 0.1,     -273.14),
    ("air_des_mg_hub",  48, 16, 0.1,        0.0),
    ("pedal_pct",       64, 16, 0.012207031, 0.0),
    ("atm_hPa",        112, 16, 1.0,        0.0),
    ("vnt_pct",        128, 16, 0.01,       0.0),
    ("boost_hPa",      144, 16, 1.0,        0.0),
    ("coolant_C",      160, 16, 0.1,     -273.14),
    ("egr_pct",        176, 16, 0.01,       0.0),
    ("rpm",            192, 16, 1.0,        0.0),
    ("fuel_temp_C",    208, 16, 0.1,     -273.14),
    ("charge_T2_C",    232, 16, 0.1,     -273.14),
    ("fuel_mm3_hub",   248, 16, 0.01,       0.0),
    ("p1_hPa",         264, 16, 1.0,        0.0),
    ("meter_unit_pct", 280, 16, 0.01,       0.0),
    ("oil_temp_C",     328, 16, 0.1,     -273.14),
    ("boost_des_hPa",  344, 16, 1.0,        0.0),
    ("prv_pct",        360, 16, 0.01,       0.0),
    ("rail_des_bar",   376, 16, 0.1,        0.0),
    ("rail_bar",       392, 16, 0.1,        0.0),
    ("throttle_pct",   408, 16, 0.01,       0.0),
    ("swirl_pct",      424, 16, 0.01,       0.0),
]
DEF_2113 = [
    ("maf_kgh",          128, 16, 0.1, 0.0),
    ("air_cyl_mg_hub",   144, 16, 0.1, 0.0),
    ("maf_norm_kgh",      80, 16, 0.1, 0.0),
]
# --nm: въртящ момент (cr3.cbf DT_21_0C / DT_21_22 / DT_21_1E)
DEF_210C = [
    ("nm_driver_wish_raw",   16, 16, 0.1,       0.0, True),   # Fahrerwunsch ROH (от картата на педала)
    ("battery_mV",          112, 16, 4.8875856, 0.0),   # напрежение на акумулатора (сурово)
]
DEF_2122 = [
    ("nm_engine_out",       112, 16, 0.1, 0.0, True),   # момент на изхода на двигателя
    ("nm_inner_actual",     128, 16, 0.1, 0.0, True),   # вътрешен момент (текущ)
    ("nm_limit_smallest",   144, 16, 0.1, 0.0, True),   # най-ниското текущо ограничение на момента
    ("nm_inner_desired",    160, 16, 0.1, 0.0, True),   # вътрешен момент (искан)
    ("nm_limit",            208, 16, 0.1, 0.0, True),   # ограничение на момента
]
DEF_211E = [
    ("nm_gearbox_in",       120, 16, 0.1, 0.0, True),   # момент на входа на кутията
    ("nm_gearbox_in_max",   136, 16, 0.1, 0.0, True),   # максимален момент на входа на кутията
]
NM_BLOCKS = [(0x0C, DEF_210C), (0x22, DEF_2122), (0x1E, DEF_211E)]
# --zdrave: здраве (cr3.cbf DT_21_06 / DT_21_32 / DT_21_1F)
DEF_2106 = [
    ("cyl1_rpm",        64, 16, 1.0,  0.0),
    ("cyl2_rpm",        80, 16, 1.0,  0.0),
    ("cyl3_rpm",        96, 16, 1.0,  0.0),
    ("cyl4_rpm",       112, 16, 1.0,  0.0),
    ("cyl1_corr_mm3",  160, 16, 0.01, 0.0, True),   # корекция на горивото по цилиндри 1..4 (+/-)
    ("cyl2_corr_mm3",  176, 16, 0.01, 0.0, True),
    ("cyl3_corr_mm3",  192, 16, 0.01, 0.0, True),
    ("cyl4_corr_mm3",  208, 16, 0.01, 0.0, True),
]
DEF_2132 = [
    ("thermal_limit_mm3", 104, 16, 0.01, 0.0),      # ограничение на горивото - термична защита
]
DEF_211F = [
    ("fuel_lph",        96, 16, 0.01, 0.0),         # разход l/h
]
HEALTH_BLOCKS = [(0x06, DEF_2106), (0x32, DEF_2132), (0x1F, DEF_211F)]
# --avans: впръскване (cr3.cbf DT_21_44 / DT_21_0D)
DEF_2144 = [
    ("soi_main_deg",   32, 16, 0.023437481, 0.0, True),   # начало на основното впръскване (° колянов вал)
    ("soi_corr_deg",   48, 16, 0.023437481, 0.0, True),   # корекция на началото на основното впръскване
    ("pilot1_corr_deg", 112, 16, 0.023437481, 0.0, True), # корекция на предвпръскване 1
]
DEF_210D = [
    ("inj_main_us",    72, 16, 1.0, 0.0),                 # продължителност на основното впръскване (µs)
    ("inj_pilot1_us",  88, 16, 1.0, 0.0),
    ("inj_pilot2_us", 104, 16, 1.0, 0.0),
]
INJ_BLOCKS = [(0x44, DEF_2144), (0x0D, DEF_210D)]
# 21 05: предавка (от EGS по CAN) и скорост
DEF_2105 = [
    ("gear_info",   80,  8, 1.0,  0.0),   # предавка
    ("speed_kmh",  136, 16, 0.01, 0.0),   # скорост
]
# --min: основните колони за анализ на дърпане
MIN_COLS = ["time_s", "rpm", "pedal_pct", "speed_kmh", "gear_info", "gear_calc",
            "boost_rel_bar", "boost_des_rel_bar", "vnt_pct", "atm_hPa",
            "fuel_mm3_hub", "fuel_real_mm3_hub", "rail_bar", "rail_des_bar",
            "charge_T2_C", "iat_T1_C", "coolant_C",
            "maf_kgh", "maf_norm_kgh", "lambda_maf", "lambda_ecu", "lambda_norm", "lambda_sd"]
# --kratko: нужното за настройка (измерено + fuel_real_mm3_hub = горивото със скритото от NASTROIKI.txt) (гориво, буст, VNT, рейл, аванс, въздух, T2)
KRATKO_COLS = ["time_s", "rpm", "pedal_pct", "speed_kmh", "gear_info",
               "fuel_mm3_hub", "fuel_real_mm3_hub", "q_wish_mm3", "q_setpoint_mm3",
               "boost_hPa", "boost_des_hPa", "atm_hPa", "vnt_pct",
               "rail_bar", "rail_des_bar", "soi_main_deg", "inj_main_us",
               "maf_kgh", "maf_norm_kgh", "charge_T2_C", "iat_T1_C", "coolant_C"]
# 722.6 (W5A) предавателни числа, мост 2.870, гума ~1.99 m -> предавка по обороти/скорост
import os


def _load_settings():
    """Настройки на колата от ../NASTROIKI.txt (ред: ключ = стойност)."""
    cfg = {"skrito_gorivo_pct": 0.0, "skrito_ot_rail_bar": 1300.0, "skrito_ot_mm3": 35.0,
           "most": 2.870, "guma_m": 1.99, "obem_cc": 2148.0, "cilindri": 4.0}
    fn = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "NASTROIKI.txt")
    try:
        for line in open(fn, encoding="utf-8"):
            line = line.split("#")[0].strip()
            if "=" in line:
                k, v = (x.strip() for x in line.split("=", 1))
                if k in cfg:
                    cfg[k] = float(v.replace(",", "."))
    except OSError:
        pass
    return cfg


CFG = _load_settings()
GEAR_RATIOS = [3.932, 2.408, 1.486, 1.000, 0.830]      # 722.6
AXLE, TYRE_M = CFG["most"], CFG["guma_m"]
CYL = int(CFG["cilindri"])
STROKES = 30 * CYL          # всмуквания на час на 1 об/мин: 60 / 2 (4-тактов) x цилиндри


def gear_from(rpm, kmh):
    if not rpm or not kmh or kmh < 8 or rpm < 900:
        return None
    ratio = rpm * TYRE_M * 60 / (kmh * 1000 * AXLE)
    best = min(range(5), key=lambda g: abs(GEAR_RATIOS[g] - ratio))
    return best + 1 if abs(GEAR_RATIOS[best] - ratio) / GEAR_RATIOS[best] < 0.12 else None


def decode(body, defs):
    out = {}
    for d in defs:
        name, bit, ln, mul, off = d[:5]
        signed = len(d) > 5 and d[5]
        b0 = bit // 8
        if ln == 16 and b0 + 2 <= len(body):
            raw = (body[b0] << 8) | body[b0 + 1]
            if signed and raw >= 0x8000:
                raw -= 0x10000
            out[name] = round(raw * mul + off, 3)
        elif ln == 8 and b0 + 1 <= len(body):
            out[name] = round(body[b0] * mul + off, 3)
        elif ln == 32 and b0 + 4 <= len(body):
            raw = int.from_bytes(body[b0:b0 + 4], "big")
            if signed and raw >= 0x80000000:
                raw -= 0x100000000
            out[name] = round(raw * mul + off, 3)
    return out


class MB(J2534):
    def request_raw(self, payload, timeout_ms=300):
        """Връща ('ok', body) / ('neg', код) / ('none', None). Отказва неразрешени команди."""
        if not allowed(bytes(payload)):
            raise RuntimeError(f"БЛОКИРАНА команда {bytes(payload).hex()}")
        self.d.PassThruIoctl(self.ch, CLEAR_RX_BUFFER, None, None)
        m = make_msg(REQ_ID, bytes(payload), ISO15765_FRAME_PAD)
        n = ctypes.c_ulong(1)
        rc = self.d.PassThruWriteMsgs(self.ch, ctypes.byref(m), ctypes.byref(n), 500)
        if rc != STATUS_NOERROR:
            return "err", rc          # напр. 9 = ERR_TIMEOUT (шината заета / ECU не потвърждава) - не спираме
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
            if body[0] == 0x7F:
                if len(body) >= 3 and body[2] == 0x78:
                    t_end = time.time() + 1.0
                    continue
                return "neg", body[2] if len(body) >= 3 else 0
            return "ok", body
        return "none", None


def hidden_factor(fuel_mm3, rail_bar):
    """Скрито допълнително гориво от картите за време на впръскване (напр. +5% в някои Stage 1 файлове).
    Пълно от skrito_ot_rail_bar и skrito_ot_mm3 нагоре (клетките в картата). ECU-то смята между клетките,
    затова отдолу расте плавно от предишната клетка: 100 bar и 5 mm3 по-ниско (стъпката на осите)."""
    r0, q0 = CFG["skrito_ot_rail_bar"], CFG["skrito_ot_mm3"]
    kr = min(max(((rail_bar or 0) - (r0 - 100)) / 100, 0), 1)
    kq = min(max(((fuel_mm3 or 0) - (q0 - 5)) / 5, 0), 1)
    return 1 + CFG["skrito_gorivo_pct"] / 100 * kr * kq


CYL_M3 = CFG["obem_cc"] * 1e-6 / CYL      # обем на един цилиндър
VE = 0.92                  # приет обемен к.п.д. (оценка)


def air_speed_density(boost_hpa, t2_c):
    """Въздух в цилиндъра по физика: обем x плътност (буст, T2) x VE, mg/ход."""
    if not boost_hpa or t2_c is None:
        return None
    rho = boost_hpa * 100 / (287.05 * (t2_c + 273.15))
    return round(CYL_M3 * rho * VE * 1e6, 1)


def lambda_from(air_mg, fuel_mm3, rail_bar):
    if not air_mg or not fuel_mm3 or fuel_mm3 < 1:
        return None
    return round(air_mg / (fuel_mm3 * hidden_factor(fuel_mm3, rail_bar) * 0.835 * 14.5), 3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dll")
    ap.add_argument("--no-maf", action="store_true", help="без 21 13 (kg/h)")
    ap.add_argument("--zdrave", action="store_true", help="+ цилиндри, термична защита, разход (21 06, 21 32, 21 1F)")
    ap.add_argument("--grupa", action="append", default=[],
                    help="допълнителна група от cr3_extra: turbo, dyuzi, kutiq, pompa, temp (може няколко)")
    ap.add_argument("--avans", action="store_true", help="+ начало и продължителност на впръскването (21 44, 21 0D)")
    ap.add_argument("--nm", action="store_true", help="+ въртящ момент (21 0C, 21 22, 21 1E)")
    ap.add_argument("--pulls", action="store_true", help="записва само дърпанията (педал >= --trig) + време преди/след")
    ap.add_argument("--trig", type=float, default=85.0, help="праг на педала за --pulls, %% (по подразбиране 85)")
    ap.add_argument("--pre", type=float, default=2.0, help="секунди преди дърпането (по подразбиране 2)")
    ap.add_argument("--post", type=float, default=2.0, help="секунди след отпускане (по подразбиране 2)")
    ap.add_argument("--kratko", action="store_true", help="само ~20-те нужни за настройка колони (измерени, без сметки)")
    ap.add_argument("--min", action="store_true", help="само основните колони")
    ap.add_argument("--hz", type=float, default=0.0, help="ограничи скоростта, редове/с (0 = максимум)")
    ap.add_argument("--burzo", action="store_true",
                    help="по-бързо: бавните блокове (скорост/предавка, аванс, допълнителните) се четат по-рядко; "
                         "между прочитанията се записва последната им стойност. Колоните са същите.")
    ap.add_argument("--blok", action="append", default=[],
                    help="допълнителен блок 21 xx (hex, напр. 44), може няколко; ползва се от режим „Моя“")
    ap.add_argument("--koloni", default="",
                    help="само тези колони в CSV, в този ред (запетаи), напр. rpm,boost_rel_bar,lambda_maf")
    ap.add_argument("--out")
    args = ap.parse_args()
    extra_blocks = []
    if args.kratko:
        args.avans = True
        if cr3_extra:
            extra_blocks.append((0x36, [d for d in cr3_extra.BLOCKS[0x36]]))
    for g in args.grupa:
        if not cr3_extra or g not in cr3_extra.GROUPS:
            sys.exit(f"Няма група {g}. Има: " + (", ".join(cr3_extra.GROUPS) if cr3_extra else "липсва cr3_extra.py"))
        for blk in cr3_extra.GROUPS[g]:
            if blk not in [b for b, _ in extra_blocks]:
                extra_blocks.append((blk, cr3_extra.BLOCKS[blk]))

    if args.nm:                           # 21 22 се чете вече от --nm (с повече колони)
        extra_blocks = [b for b in extra_blocks if b[0] != 0x22]
    known = dict(NM_BLOCKS + HEALTH_BLOCKS + INJ_BLOCKS)
    if cr3_extra:
        known.update(cr3_extra.BLOCKS)
    for x in args.blok:
        try:
            blk = int(x, 16)
        except ValueError:
            sys.exit(f"Непознат блок {x} (трябва hex, напр. 44).")
        if blk in (0x03, 0x05, 0x13):
            continue                      # тези се четат винаги (21 13 освен с --no-maf)
        if blk not in known:
            sys.exit(f"Блок 21 {blk:02X} не е описан в логера.")
        if blk not in [b for b, _ in extra_blocks]:
            extra_blocks.append((blk, known[blk]))

    dlls = find_j2534_dlls()
    dll = args.dll or (dlls[0][1] if dlls else None)
    if not dll:
        sys.exit("Няма J2534 драйвер. Дай --dll път.")
    print("Ползвам:", dll)
    j = MB(dll)
    j.open()
    session = False
    try:
        st, body = j.request_raw([0x21, 0x03])
        if st != "ok":
            print(f"21 03 без сесия: {st} {body if st=='neg' else ''} -> пробвам сесия 10 92")
            s2, b2 = j.request_raw([0x10, 0x92])
            if s2 != "ok":
                s2, b2 = j.request_raw([0x10, 0x81])
            print("Сесия:", s2, b2.hex() if s2 == "ok" else b2)
            session = s2 == "ok"
            st, body = j.request_raw([0x21, 0x03])
        if st != "ok":
            sys.exit(f"ECU не отговаря на 21 03 ({st} {body}). Контакт ON? Star затворен?")
        print("21 03 OK, дължина", len(body))

        fname = args.out or datetime.datetime.now().strftime("mb_log_%Y%m%d_%H%M%S.csv")
        cols = (["time_s"] + [d[0] for d in DEF_2103] + ["speed_kmh", "gear_info", "gear_calc"] + ([] if args.no_maf else [d[0] for d in DEF_2113])
                + ([d[0] for _, defs in NM_BLOCKS for d in defs] if args.nm else [])
                + ([d[0] for _, defs in HEALTH_BLOCKS for d in defs] if args.zdrave else [])
                + ([d[0] for _, defs in INJ_BLOCKS for d in defs] + ["inj_main_deg", "eoi_deg_atdc"] if args.avans else [])
                + [d[0] for _, defs in extra_blocks for d in defs]
                + ["boost_rel_bar", "boost_des_rel_bar", "maf_mg_hub_from_kgh", "maf_norm_mg_hub", "air_sd_mg_hub",
           "fuel_real_mm3_hub", "fuel_kgh", "afr_maf",
           "lambda_ecu", "lambda_maf", "lambda_norm", "lambda_sd"])
        if args.kratko:
            cols = [c for c in KRATKO_COLS if c in cols]
        elif args.min:
            cols = [c for c in MIN_COLS if c in cols]
        if args.koloni:                  # режим „Моя“: точно избраните колони, в избрания ред
            want = [c.strip() for c in args.koloni.split(",") if c.strip()]
            pool = set(cols) | {"inj_main_deg", "eoi_deg_atdc", "gear_calc"}
            miss = [c for c in want if c not in pool]
            if miss:
                print("[!] Тези колони ги няма и ги пропускам:", ", ".join(miss))
            cols = ["time_s"] + [c for c in want if c in pool and c != "time_s"]
            if len(cols) == 1:
                sys.exit("Не е избрана нито една колона, която логерът може да чете.")
        if args.pulls:
            cols = cols[:1] + ["pull"] + cols[1:]
            print(f"Режим ДЪРПАНИЯ: записва при педал >= {args.trig:.0f}%, {args.pre:.0f} s преди и {args.post:.0f} s след.")
        buf = deque()
        active = False
        below_since = None
        pull_id = 0
        loops = 0
        held = {}                                 # --burzo: последните стойности на блоковете, които не се четат всеки път
        t0 = time.time(); last_tp = time.time()
        with open(fname, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            print(f"Записвам в {fname}. Ctrl+C за край.")
            n = 0
            fails = 0
            while True:
                t_loop = time.time()
                row = {"time_s": round(time.time() - t0, 3)}
                try:
                    st, body = j.request_raw([0x21, 0x03])
                except Exception as e:          # драйверът гръмна - преконектваме
                    st, body = "err", str(e)
                if st == "ok" and body[:2] == b"\x61\x03":
                    row.update(decode(body, DEF_2103))
                    fails = 0
                else:
                    fails += 1
                    if fails in (5, 20):
                        print(f"\n[!] ECU не отговаря ({st} {body}) - продължавам да питам...")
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
                    continue                     # не записваме празни редове
                def take(dec):
                    (held if args.burzo else row).update(dec)
                if not args.burzo or loops % 4 == 0:      # скорост/предавка се менят бавно
                    st, body = j.request_raw([0x21, 0x05])
                    if st == "ok" and body[:2] == b"\x61\x05":
                        take(decode(body, DEF_2105))
                if not args.no_maf:
                    st, body = j.request_raw([0x21, 0x13])
                    if st == "ok" and body[:2] == b"\x61\x13":
                        row.update(decode(body, DEF_2113))
                blocks = ((NM_BLOCKS if args.nm else []) + (HEALTH_BLOCKS if args.zdrave else [])
                          + (INJ_BLOCKS if args.avans else []) + extra_blocks)
                if blocks and args.burzo:
                    # всеки път: кой реже горивото (0x36) и VNT основа (0x53); аванс/продължителност - през цикъл;
                    # останалите (дублиращи се или бавни) - по един на цикъл, на ред
                    fast = [b for b in blocks if b[0] in (0x36, 0x53, 0x3F)]
                    inj = [b for b in blocks if b[0] in (0x44, 0x0D)]
                    slow = [b for b in blocks if b not in fast and b not in inj]
                    blocks = fast + ([inj[loops % len(inj)]] if inj else []) + ([slow[loops % len(slow)]] if slow else [])
                if blocks:
                    for blk, defs in blocks:
                        st, body = j.request_raw([0x21, blk])
                        if st == "ok" and body[:2] == bytes([0x61, blk]):
                            take(decode(body, defs))
                if args.burzo:
                    row.update({k: v for k, v in held.items() if k not in row})
                if "speed_kmh" in row:
                    row["gear_calc"] = gear_from(row.get("rpm"), row.get("speed_kmh"))
                if session and time.time() - last_tp > 2.0:
                    j.request_raw([0x3E, 0x01], 100)
                    last_tp = time.time()
                if "boost_hPa" in row and "atm_hPa" in row:
                    row["boost_rel_bar"] = round((row["boost_hPa"] - row["atm_hPa"]) / 1000, 3)
                    if "boost_des_hPa" in row:
                        row["boost_des_rel_bar"] = round((row["boost_des_hPa"] - row["atm_hPa"]) / 1000, 3)
                if row.get("maf_kgh") and row.get("rpm"):
                    row["maf_mg_hub_from_kgh"] = round(row["maf_kgh"] * 1e6 / (row["rpm"] * STROKES), 1)
                if row.get("fuel_mm3_hub") is not None:
                    row["fuel_real_mm3_hub"] = round(row["fuel_mm3_hub"] * hidden_factor(row["fuel_mm3_hub"], row.get("rail_bar")), 2)
                rpm = row.get("rpm")
                if row.get("inj_main_us") and rpm:
                    row["inj_main_deg"] = round(row["inj_main_us"] * rpm * 6 / 1e6, 2)   # продължителност в °KW
                    if row.get("soi_main_deg") is not None:
                        # край на впръскването след ГМТ, ако soi е "преди ГМТ" (+). Ще се провери по първия лог.
                        row["eoi_deg_atdc"] = round(row["inj_main_deg"] - row["soi_main_deg"], 2)
                if row.get("maf_norm_kgh") and rpm:
                    row["maf_norm_mg_hub"] = round(row["maf_norm_kgh"] * 1e6 / (rpm * STROKES), 1)
                row["air_sd_mg_hub"] = air_speed_density(row.get("boost_hPa"), row.get("charge_T2_C"))
                if row.get("fuel_real_mm3_hub") and rpm:
                    row["fuel_kgh"] = round(row["fuel_real_mm3_hub"] * 0.835 * rpm * STROKES / 1e6, 2)
                    if row.get("maf_kgh") and row["fuel_kgh"] > 0.3:
                        row["afr_maf"] = round(row["maf_kgh"] / row["fuel_kgh"], 1)
                row["lambda_norm"] = lambda_from(row.get("maf_norm_mg_hub"), row.get("fuel_mm3_hub"), row.get("rail_bar"))
                row["lambda_sd"] = lambda_from(row.get("air_sd_mg_hub"), row.get("fuel_mm3_hub"), row.get("rail_bar"))
                row["lambda_ecu"] = lambda_from(row.get("air_mg_hub"), row.get("fuel_mm3_hub"), row.get("rail_bar"))
                row["lambda_maf"] = lambda_from(row.get("maf_mg_hub_from_kgh"), row.get("fuel_mm3_hub"), row.get("rail_bar"))
                loops += 1
                if args.pulls:
                    t_now = row["time_s"]
                    ped = row.get("pedal_pct") or 0
                    if not active:
                        buf.append(row)
                        while buf and t_now - buf[0]["time_s"] > args.pre:
                            buf.popleft()
                        if ped >= args.trig:
                            active = True
                            pull_id += 1
                            below_since = None
                            print(f"\n>>> Дърпане #{pull_id} - записвам")
                            for b in buf:
                                b["pull"] = pull_id
                                w.writerow(b)
                                n += 1
                            buf.clear()
                    else:
                        row["pull"] = pull_id
                        w.writerow(row)
                        n += 1
                        if ped < args.trig - 10:
                            below_since = below_since or t_now
                            if t_now - below_since >= args.post:
                                active = False
                                below_since = None
                                fh.flush()
                                print(f"\n<<< Дърпане #{pull_id} записано. Чакам следващото...")
                        else:
                            below_since = None
                else:
                    w.writerow(row)
                    n += 1
                if args.hz > 0:
                    rest = 1.0 / args.hz - (time.time() - t_loop)
                    if rest > 0:
                        time.sleep(rest)
                if loops % 5 == 0:
                    fh.flush()
                    print(f"\r{row.get('speed_kmh',0) or 0:4.0f}км/ч г{row.get('gear_calc') or '-'} {row.get('rpm',0):5.0f}rpm пед{row.get('pedal_pct',0):4.0f}% "
                          f"гор{row.get('fuel_mm3_hub',0):5.1f} буст{row.get('boost_rel_bar',0) or 0:5.2f}/"
                          f"{row.get('boost_des_rel_bar',0) or 0:4.2f} VNT{row.get('vnt_pct',0):4.0f}% "
                          f"T2 {row.get('charge_T2_C',0):3.0f}°C λ{row.get('lambda_maf') or 0:5.2f}/{row.get('lambda_ecu') or 0:4.2f}"
                          + (f" {row.get('nm_engine_out',0) or 0:4.0f}Nm" if args.nm else "")
                          + (f" кор4 {row.get('cyl4_corr_mm3',0) or 0:+.1f} {row.get('fuel_lph',0) or 0:4.1f}л/ч" if args.zdrave else "")
                          + (f" нач{row.get('soi_main_deg',0) or 0:5.1f}° край{row.get('eoi_deg_atdc',0) or 0:5.1f}°" if args.avans else "") + "   ",
                          end="", flush=True)
    except KeyboardInterrupt:
        print("\nСпряно.")
    finally:
        j.close()


if __name__ == "__main__":
    main()
