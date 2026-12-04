"""
ДЕМО: повтаря стар лог на двигателя в реално време, все едно колата е закачена.
Не говори с адаптер и с колата - само за проба на прозореца у дома.
Пише в logove/_demo/demo_log.csv (презаписва се всеки път).
Взима programa/ui/demo_log.csv, а ако го няма - най-новия mb_log_*.csv от logove.
"""
import csv
import glob
import os
import sys
import time

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "demo_log.csv")


def pick_source():
    """demo_log.csv до скрипта, иначе най-новият mb_log_*.csv от папка logove."""
    if os.path.exists(SRC):
        return SRC
    logs = sorted(glob.glob("mb_log_*.csv"), key=os.path.getmtime)
    if not logs:
        sys.exit("Няма лог за демото. Сложи някой mb_log_*.csv в папка logove "
                 "(или като programa/ui/demo_log.csv).")
    return logs[-1]


def main():
    src = pick_source()
    os.makedirs("_demo", exist_ok=True)
    out = os.path.join("_demo", "demo_log.csv")
    with open(src, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
        cols = list(rows[0].keys()) if rows else []
    if not rows:
        sys.exit("Няма данни в demo_log.csv")
    print("ДЕМО - без кола, повтаря стар лог.")
    print("Записвам в _demo/demo_log.csv. Ctrl+C за край.")
    t0 = time.time()
    shift = 0.0
    n = 0
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        while True:
            base = float(rows[0]["time_s"])
            for r in rows:
                t = float(r["time_s"]) - base + shift
                wait = t - (time.time() - t0)
                if wait > 0:
                    time.sleep(wait)
                r = dict(r)
                r["time_s"] = round(t, 3)
                w.writerow(r)
                n += 1
                if n % 5 == 0:
                    fh.flush()
                    print(f"\rДЕМО {float(r.get('rpm') or 0):5.0f}rpm пед{float(r.get('pedal_pct') or 0):4.0f}% "
                          f"гор{float(r.get('fuel_mm3_hub') or 0):5.1f}   ", end="", flush=True)
            shift = t + 0.1


if __name__ == "__main__":
    main()
