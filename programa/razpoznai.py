"""
Разпознава колата: чете 21 03 от двигателя (7E0/7E8) и казва дали е CR3 (E-класа W211:
OM646 / OM647 / OM648) или CR4 (ML W164: OM642) и кои режими да ползваш.
САМО ЧЕТЕ: 21 03 и при нужда сесия 10 92 / 10 81 (не-програмиращи). Нищо не записва в колата.

    python razpoznai.py
"""

import sys

from obd_logger import find_j2534_dlls
from ml_logger import Conn, E_2103, decode as decode_cr4
from mb_logger import DEF_2103, decode as decode_cr3

NEG = {0x10: "общ отказ", 0x11: "услугата не се поддържа", 0x12: "блокът не се поддържа", 0x22: "условията не са изпълнени",
       0x31: "извън обхват", 0x33: "иска достъп (security)", 0x78: "чака", 0x80: "не в тази сесия"}


def score(v):
    """Колко от стойностите изглеждат правдоподобно (атм. налягане, вода, въздух, обороти, буст)."""
    s = 0
    atm = v.get("atm_hPa")
    if atm is not None and 600 < atm < 1100:
        s += 2
    if v.get("coolant_C") is not None and -40 < v["coolant_C"] < 130:
        s += 1
    if v.get("iat_T1_C") is not None and -40 < v["iat_T1_C"] < 90:
        s += 1
    if v.get("rpm") is not None and 0 <= v["rpm"] < 6000:
        s += 1
    b = v.get("boost_hPa")
    if b is not None and (atm or 900) - 150 < b < 3500:
        s += 1
    return s


def show(name, v):
    f = lambda k, d=0: "–" if v.get(k) is None else f"{v[k]:.{d}f}"
    print(f"  като {name}: атм {f('atm_hPa')} hPa, вода {f('coolant_C', 1)} °C, въздух T1 {f('iat_T1_C', 1)} °C, "
          f"обороти {f('rpm')}, буст {f('boost_hPa')} hPa")


def main():
    dlls = find_j2534_dlls()
    if not dlls:
        sys.exit("Няма J2534 драйвер. Адаптерът включен ли е и драйверът инсталиран ли е?")
    print("Ползвам:", dlls[0][1])
    j = Conn(dlls[0][1], 0x7E0, 0x7E8)
    j.open()
    try:
        st, body = j.request_raw([0x21, 0x03], 500)
        if st != "ok":
            print(f"21 03 без сесия: {st} {NEG.get(body, '') if st == 'neg' else ''} -> пробвам сесия 10 92 / 10 81")
            for s in (0x92, 0x81):
                s2, _ = j.request_raw([0x10, s], 500)
                if s2 == "ok":
                    break
            st, body = j.request_raw([0x21, 0x03], 500)
        if st != "ok" or body[:2] != b"\x61\x03":
            why = f"отказ 0x{body:02X} ({NEG.get(body, '?')})" if st == "neg" else "няма отговор"
            sys.exit(f"[!] Двигателят не отговаря на 21 03: {why}. Контакт ON? Xentry/Star затворен?")
        print("21 03 OK, дължина", len(body))
        cr3, cr4 = decode_cr3(body, DEF_2103), decode_cr4(body, E_2103)
        show("CR3 (E-класа)", cr3)
        show("CR4 (ML)", cr4)
        a, b = score(cr3), score(cr4)
        print(f"  точки: CR3 {a}/6, CR4 {b}/6")
        if a >= 5 and a > b:
            print("*** Разпознато: CR3 – E-класа W211 (OM646 / OM647 / OM648). Ползвай режимите „Двигател …“ горе или „Моя“.")
        elif b >= 5 and b > a:
            print("*** Разпознато: CR4 – ML W164 (OM642). Ползвай режимите в „ML320 CDI (W164)“.")
        else:
            print("*** Не можах да разпозная със сигурност. Прати ми редовете отгоре.")
    finally:
        j.close()


if __name__ == "__main__":
    main()
