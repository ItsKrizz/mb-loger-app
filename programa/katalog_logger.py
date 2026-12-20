"""
Логер за режим „Моя“: чете избраните стойности от katalog.json (E-класа или ML, двигател или кутия).
САМО ЧЕТЕ: 21 xx (четене), 3E (tester present), 10 81 / 10 92 (не-програмиращи сесии).

    python katalog_logger.py --kola e  --ecu m --koloni rpm,boost_rel_bar,lambda_maf
    python katalog_logger.py --kola ml --ecu g --koloni gear_txt,atf_temp_C

katalog.json е изваден локално от CBF на Daimler и НЕ е в GitHub - копира се ръчно до този файл.
"""

import argparse
import csv
import datetime
import json
import os
import sys
import time
from collections import deque

from obd_logger import find_j2534_dlls
from ml_logger import Conn, derive_engine as ml_derive_engine, derive_gearbox as ml_derive_gearbox

HERE = os.path.dirname(os.path.abspath(__file__))
KAT_PATH = os.path.join(HERE, "katalog.json")
NEG = {0x10: "общ отказ", 0x11: "услугата не се поддържа", 0x12: "блокът не се поддържа", 0x22: "условията не са изпълнени",
       0x31: "извън обхват", 0x33: "иска достъп (security)", 0x78: "чака", 0x80: "не в тази сесия"}
ADDR = {"m": (0x7E0, 0x7E8, "Двигателят"), "g": (0x7E1, 0x7E9, "Кутията")}

# изчислени колони и от какво зависят (формулите са като в mb_logger.py / ml_logger.py)
DERIVED = {
    ("e", "m"): {"boost_rel_bar": ["boost_hPa", "atm_hPa"], "boost_des_rel_bar": ["boost_des_hPa", "atm_hPa"],
                 "maf_mg_hub_from_kgh": ["maf_kgh", "rpm"], "maf_norm_mg_hub": ["maf_norm_kgh", "rpm"],
                 "air_sd_mg_hub": ["boost_hPa", "charge_T2_C"], "fuel_real_mm3_hub": ["fuel_mm3_hub", "rail_bar"],
                 "fuel_kgh": ["fuel_real_mm3_hub", "rpm"], "afr_maf": ["maf_kgh", "fuel_kgh"],
                 "lambda_ecu": ["air_mg_hub", "fuel_mm3_hub", "rail_bar"], "lambda_maf": ["maf_mg_hub_from_kgh", "fuel_mm3_hub", "rail_bar"],
                 "lambda_norm": ["maf_norm_mg_hub", "fuel_mm3_hub", "rail_bar"], "lambda_sd": ["air_sd_mg_hub", "fuel_mm3_hub", "rail_bar"],
                 "inj_main_deg": ["inj_main_us", "rpm"], "eoi_deg_atdc": ["inj_main_deg", "soi_main_deg"], "gear_calc": ["rpm", "speed_kmh"]},
    ("e", "g"): {"conv_slip_rpm": ["engine_rpm", "turbine_rpm"]},
    ("ml", "m"): {"boost_rel_bar": ["boost_hPa", "atm_hPa"], "boost_des_rel_bar": ["boost_des_hPa", "atm_hPa"],
                  "p3_p2_ratio": ["p3_hPa", "boost_hPa"], "lambda_ecu": ["air_mg_hub", "fuel_mm3_hub"], "maf_kgh": ["maf1_kgh", "maf2_kgh"]},
    ("ml", "g"): {"conv_slip_rpm": ["engine_rpm", "turbine_rpm"], "gear_txt": ["gear_actual"], "gear_target_txt": ["gear_target"],
                  "selector_txt": ["selector"], "program_txt": ["program"], "tcc_txt": ["tcc_status"]},
}


def load_katalog():
    with open(KAT_PATH, encoding="utf-8") as f:
        return json.load(f)


def defs_for(kat, kola, ecu):
    """{блок: [(колона, байт, бит в байта, бита, множител, константа, със знак)]}"""
    out = {}
    for bhex, rows in kat[kola][ecu].items():
        out[int(bhex, 16)] = [(r[0], r[3], r[4], r[5], r[6], r[7], r[8]) for r in rows]
    return out


def decode(body, defs):
    row = {}
    for k, b0, bit, ln, mul, add, sg in defs:
        if ln in (16, 32):
            n = ln // 8
            if b0 + n > len(body):
                continue
            raw = int.from_bytes(body[b0:b0 + n], "big")
            if sg and raw >= 1 << (ln - 1):
                raw -= 1 << ln
        elif ln == 8:
            if b0 >= len(body):
                continue
            raw = body[b0]
            if sg and raw >= 0x80:
                raw -= 0x100
        else:
            if b0 >= len(body):
                continue
            raw = (body[b0] >> bit) & ((1 << ln) - 1)
        v = raw * mul + add
        row[k] = round(v, 4) if (mul != 1 or add) else raw
    return row


def derive(kola, ecu, row):
    if (kola, ecu) == ("ml", "m"):
        ml_derive_engine(row)
    elif (kola, ecu) == ("ml", "g"):
        ml_derive_gearbox(row)
    elif (kola, ecu) == ("e", "g"):
        if row.get("engine_rpm") is not None and row.get("turbine_rpm") is not None:
            row["conv_slip_rpm"] = row["engine_rpm"] - row["turbine_rpm"]
    else:
        import mb_logger as mb
        atm, rpm = row.get("atm_hPa"), row.get("rpm")
        if row.get("boost_hPa") is not None and atm:
            row["boost_rel_bar"] = round((row["boost_hPa"] - atm) / 1000, 3)
            if row.get("boost_des_hPa") is not None:
                row["boost_des_rel_bar"] = round((row["boost_des_hPa"] - atm) / 1000, 3)
        if row.get("maf_kgh") and rpm:
            row["maf_mg_hub_from_kgh"] = round(row["maf_kgh"] * 1e6 / (rpm * mb.STROKES), 1)
        if row.get("maf_norm_kgh") and rpm:
            row["maf_norm_mg_hub"] = round(row["maf_norm_kgh"] * 1e6 / (rpm * mb.STROKES), 1)
        if row.get("fuel_mm3_hub") is not None:
            row["fuel_real_mm3_hub"] = round(row["fuel_mm3_hub"] * mb.hidden_factor(row["fuel_mm3_hub"], row.get("rail_bar")), 2)
        row["air_sd_mg_hub"] = mb.air_speed_density(row.get("boost_hPa"), row.get("charge_T2_C"))
        if row.get("fuel_real_mm3_hub") and rpm:
            row["fuel_kgh"] = round(row["fuel_real_mm3_hub"] * 0.835 * rpm * mb.STROKES / 1e6, 2)
            if row.get("maf_kgh") and row["fuel_kgh"] > 0.3:
                row["afr_maf"] = round(row["maf_kgh"] / row["fuel_kgh"], 1)
        for k, air in (("lambda_ecu", "air_mg_hub"), ("lambda_maf", "maf_mg_hub_from_kgh"),
                       ("lambda_norm", "maf_norm_mg_hub"), ("lambda_sd", "air_sd_mg_hub")):
            row[k] = mb.lambda_from(row.get(air), row.get("fuel_mm3_hub"), row.get("rail_bar"))
        if row.get("inj_main_us") and rpm:
            row["inj_main_deg"] = round(row["inj_main_us"] * rpm * 6 / 1e6, 2)
            if row.get("soi_main_deg") is not None:
                row["eoi_deg_atdc"] = round(row["inj_main_deg"] - row["soi_main_deg"], 2)
        if "speed_kmh" in row:
            row["gear_calc"] = mb.gear_from(rpm, row.get("speed_kmh"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kola", choices=["e", "ml"], required=True)
    ap.add_argument("--ecu", choices=["m", "g"], required=True, help="m = двигател, g = кутия")
    ap.add_argument("--koloni", required=True, help="колоните, в този ред, със запетаи")
    ap.add_argument("--pulls", action="store_true", help="само дърпанията (педал >= 85%%), 2 s преди и след")
    ap.add_argument("--dll")
    ap.add_argument("--out")
    args = ap.parse_args()

    try:
        kat = load_katalog()
    except (OSError, ValueError):
        sys.exit("[!] Няма katalog.json до katalog_logger.py. Копирай го в папката programa.")
    defs = defs_for(kat, args.kola, args.ecu)
    der = DERIVED[(args.kola, args.ecu)]
    key2blk = {d[0]: b for b, ds in defs.items() for d in ds}
    want = [c.strip() for c in args.koloni.split(",") if c.strip()]
    need = set()

    def walk(k):
        if k in der:
            for x in der[k]:
                walk(x)
        elif k in key2blk:
            need.add(key2blk[k])
    for k in want:
        walk(k)
    if args.pulls:
        walk("pedal_pct")
    miss = [k for k in want if k not in key2blk and k not in der]
    if miss:
        print("[!] Тези колони ги няма и ги пропускам:", ", ".join(miss))
    if not need:
        sys.exit("[!] Не е избрана нито една стойност, която логерът може да чете.")
    blocks = [(b, defs[b]) for b in sorted(need)]
    req, resp, name = ADDR[args.ecu]
    print(f"„Моя“: {len(want) - len(miss)} стойности от {len(blocks)} блока:", " ".join(f"21 {b:02X}" for b, _ in blocks))

    dlls = find_j2534_dlls()
    dll = args.dll or (dlls[0][1] if dlls else None)
    if not dll:
        sys.exit("[!] Няма J2534 драйвер. Адаптерът включен ли е и драйверът инсталиран ли е?")
    print("Ползвам:", dll, f" адрес {req:03X}/{resp:03X}")
    j = Conn(dll, req, resp)
    j.open()
    session = False
    try:
        def probe():
            ok = []
            for blk, d in blocks:
                try:
                    s, b = j.request_raw([0x21, blk], 500)
                except Exception as e:
                    s, b = "err", str(e)
                if s == "ok" and b[:2] == bytes([0x61, blk]):
                    ok.append((blk, d))
                else:
                    txt = f"отказ 0x{b:02X} ({NEG.get(b, '?')})" if s == "neg" else ("няма отговор" if s == "none" else f"{s} {b}")
                    print(f"[!] 21 {blk:02X}: {txt} - пропускам го")
            return ok
        good = probe()
        if not good:
            for sess in (0x92, 0x81):
                s2, _ = j.request_raw([0x10, sess], 500)
                if s2 == "ok":
                    session = True
                    print(f"Сесия 10 {sess:02X} OK, пробвам пак")
                    good = probe()
                    if good:
                        break
        if not good:
            sys.exit(f"[!] {name} ({req:03X}/{resp:03X}) не отговаря на нито един от блоковете. Контакт ON? Xentry затворен?")
        blocks = good
        prefix = ("ml_" if args.kola == "ml" else "") + ("kutiq" if args.ecu == "g" else "dvigatel") + "_moya"
        if args.kola == "e" and args.ecu == "m":
            prefix = "mb_log_moya"           # за да се вижда като „Двигател“ в списъка с логове
        fname = args.out or datetime.datetime.now().strftime(prefix + "_%Y%m%d_%H%M%S.csv")
        have = {d[0] for _, ds in blocks for d in ds} | set(der)
        cols = ["time_s"] + (["pull"] if args.pulls else []) + [k for k in want if k in have]
        t0 = time.time(); last_tp = time.time()
        buf, active, below, pull_id, n, fails = deque(), False, None, 0, 0, 0
        with open(fname, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            print(f"Записвам в {fname}. Ctrl+C за край.")
            while True:
                row = {"time_s": round(time.time() - t0, 3)}
                got = False
                for blk, d in blocks:
                    try:
                        st, body = j.request_raw([0x21, blk])
                    except Exception as e:
                        st, body = "err", str(e)
                    if st == "ok" and body[:2] == bytes([0x61, blk]):
                        row.update(decode(body, d))
                        got = True
                if not got:
                    fails += 1
                    if fails in (5, 20):
                        print(f"\n[!] {name} не отговаря - продължавам да питам...")
                    time.sleep(0.05)
                    continue
                fails = 0
                if session and time.time() - last_tp > 2.0:
                    j.request_raw([0x3E, 0x01], 100)
                    last_tp = time.time()
                derive(args.kola, args.ecu, row)
                if args.pulls:
                    ped = row.get("pedal_pct") or 0
                    if not active:
                        buf.append(row)
                        while buf and row["time_s"] - buf[0]["time_s"] > 2.0:
                            buf.popleft()
                        if ped >= 85:
                            active, below, pull_id = True, None, pull_id + 1
                            print(f"\n>>> Дърпане #{pull_id}")
                            for b in buf:
                                b["pull"] = pull_id
                                w.writerow(b)
                            buf.clear()
                        continue
                    row["pull"] = pull_id
                    if ped < 75:
                        below = below or row["time_s"]
                        if row["time_s"] - below >= 2.0:
                            active = False
                            print(f"\n<<< Дърпане #{pull_id} записано")
                    else:
                        below = None
                w.writerow(row)
                n += 1
                if n % 4 == 0:
                    fh.flush()
                    show = [k for k in want if k in row][:5]
                    print("\r" + "  ".join(f"{k}={row[k]}" for k in show) + "   ", end="", flush=True)
    except KeyboardInterrupt:
        print("\nСпряно.")
    finally:
        j.close()


if __name__ == "__main__":
    main()
