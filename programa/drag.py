"""
"Драги" от лога: времена за ускорение (60-100, 80-120, 100-140 ...) + приблизителна мощност на колелата.
Ползва speed_kmh и time_s от mb_log_*.csv (логерът на двигателя).

Пускане:
    python drag.py файл.csv                 # всички стандартни отсечки
    python drag.py файл.csv --masa 1850     # маса с хората вътре, kg (по подразбиране 1800)
    python drag.py файл.csv --ot 80 --do 120
Или плъзни CSV файла върху 9_DRAG.bat
"""
import argparse
import csv
import glob
import os

SEGMENTS = [(0, 100), (60, 100), (80, 120), (100, 140), (100, 160)]
CDA = 0.62      # W211: Cd ~0.27 x челна площ ~2.3 m2
CRR = 0.012     # търкаляне
RHO = 1.12      # въздух ~850 m


def load(fn):
    rows = []
    with open(fn, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                t = float(r["time_s"]); v = float(r["speed_kmh"])
            except (KeyError, ValueError, TypeError):
                continue
            def num(k):
                try:
                    return float(r[k])
                except (KeyError, ValueError, TypeError):
                    return None
            rows.append({"t": t, "v": v, "rpm": num("rpm"), "ped": num("pedal_pct"),
                         "gear": r.get("gear_info") or r.get("gear_calc") or ""})
    return rows


def runs(rows, v0, v1):
    """Намира всички чисти ускорения от v0 до v1 (скоростта расте, педалът е натиснат)."""
    out = []
    i = 0
    n = len(rows)
    while i < n - 1:
        a, b = rows[i], rows[i + 1]
        if a["v"] < v0 <= b["v"] and b["t"] > a["t"]:
            t_start = a["t"] + (v0 - a["v"]) * (b["t"] - a["t"]) / (b["v"] - a["v"])
            j = i + 1
            ok = True
            peak = b["v"]
            while j < n - 1:
                c, d = rows[j], rows[j + 1]
                if d["v"] < peak - 3 or d["t"] - c["t"] > 1.0:   # спира да ускорява / дупка в лога
                    ok = False
                    break
                peak = max(peak, d["v"])
                if c["v"] < v1 <= d["v"]:
                    t_end = c["t"] + (v1 - c["v"]) * (d["t"] - c["t"]) / (d["v"] - c["v"])
                    seg = rows[i:j + 2]
                    ped = [s["ped"] for s in seg if s["ped"] is not None]
                    gears = sorted({str(s["gear"]).split(".")[0] for s in seg if s["gear"] not in ("", None)})
                    if ped and min(ped) >= 50:      # само чисти ускорения (без отпускане на газта)
                        out.append({"start": round(t_start, 2), "time": round(t_end - t_start, 2),
                                    "pedal_min": round(min(ped)), "gears": "/".join(gears)})
                    break
                j += 1
            i = j if ok else i + 1
        else:
            i += 1
    return out


def wheel_power(rows, mass):
    """Мощност на колелата от ускорението: P = (m*a + съпротивления) * v.
    Ускорението е от прозорец ~1 s, само когато през целия прозорец педалът е >= 95%."""
    pts = []
    n = len(rows)
    for k in range(n):
        c = rows[k]
        if (c["ped"] or 0) < 95 or c["v"] < 30:
            continue
        lo = k
        while lo > 0 and c["t"] - rows[lo - 1]["t"] <= 0.5:
            lo -= 1
        hi = k
        while hi < n - 1 and rows[hi + 1]["t"] - c["t"] <= 0.5:
            hi += 1
        win = rows[lo:hi + 1]
        dt = rows[hi]["t"] - rows[lo]["t"]
        if dt < 0.7 or any((w["ped"] or 0) < 95 for w in win):
            continue
        a = (rows[hi]["v"] - rows[lo]["v"]) / 3.6 / dt
        if a <= 0:
            continue
        v = c["v"] / 3.6
        f = mass * a + 0.5 * RHO * CDA * v * v + CRR * mass * 9.81
        pts.append((c["rpm"] or 0, f * v / 1000 * 1.36))   # к.с.
    return pts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    ap.add_argument("--masa", type=float, default=1800, help="маса с хората, kg")
    ap.add_argument("--ot", type=float)
    ap.add_argument("--do", type=float)
    args = ap.parse_args()
    files = args.files or sorted(glob.glob("mb_log_*.csv"), key=os.path.getmtime)[-1:]
    segs = [(args.ot, args.do)] if args.ot is not None and args.do is not None else SEGMENTS
    for fn in files:
        rows = load(fn)
        print(f"\n=== {os.path.basename(fn)}  ({len(rows)} реда със скорост)")
        if not rows:
            print("  Няма колона speed_kmh. Трябва лог от новия mb_logger.py.")
            continue
        for v0, v1 in segs:
            rs = runs(rows, v0, v1)
            for r in rs:
                note = "" if (r["pedal_min"] or 0) >= 90 else f"  (педал е падал до {r['pedal_min']}%)"
                print(f"  {v0:3.0f}-{v1:3.0f} км/ч: {r['time']:5.2f} s   (от {r['start']} s, предавки {r['gears'] or '?'}){note}")
        pts = wheel_power(rows, args.masa)
        if pts:
            pts.sort(key=lambda x: x[1])
            k = int(len(pts) * 0.9)                      # 90-и перцентил, за да не хване шум
            top = pts[max(0, k - 5):k + 5]
            avg = sum(p for _, p in top) / len(top)
            rpm = sum(r for r, _ in top) / len(top)
            print(f"  Мощност на колелата (оценка, маса {args.masa:.0f} kg): ~{avg:.0f} к.с. около {rpm:.0f} об/мин")
            print("  (без смените на предавки и наклона; на колянов вал е ~15-20% повече)")
    print("\nНаклонът влияе много: за сравнение карай на едно и също място, или в двете посоки и вземи средното.")


if __name__ == "__main__":
    main()
