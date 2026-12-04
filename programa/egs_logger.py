"""
Mercedes EGS52 (722.6) логер през J2534 (Scanmatik), CAN 500 kbit.
Чете живите данни на кутията (KWP2000 21 30..21 33), дефиниции от egs52.cbf.
САМО ЧЕТЕ. Позволени команди: 21 xx (четене), 3E (tester present), 10 81 / 10 92.

Кутията е на друг адрес от двигателя: заявка 0x7E1, отговор 0x7E9.

Пускане (Command Prompt в папката):
    python egs_logger.py              # запис в egs_log_дата_час.csv, Ctrl+C за край
    python egs_logger.py --fast       # само 21 30 + 21 31 (по-бързо)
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

EGS_REQ = 0x7E1
EGS_RESP = 0x7E9


def allowed(payload):
    if not payload:
        return False
    sid = payload[0]
    if sid in (0x21, 0x3E):
        return True
    if sid == 0x10 and len(payload) == 2 and payload[1] in (0x81, 0x92):
        return True
    return False


# (колона, бит, дължина, множител, със знак)
# Битове от CBF: байт = бит // 8, в байта броено от най-младшия бит (проверено по таблиците в egs52.cbf)
DEF_2130 = [
    ("tcc_slip_rpm",        16, 16, 1.0, True),    # приплъзване на преобразувателя (реално)
    ("tcc_slip_des_rpm",    32, 16, 1.0, True),    # приплъзване на преобразувателя (желано)
    ("tcc_pressure_mbar",   48, 16, 1.0, False),   # желано налягане на блокировката на преобразувателя
    ("tcc_status",          64,  8, 1.0, False),   # 0 отворен .. 6 затворен
    ("selector",            72,  8, 1.0, False),   # лост
    ("program",             80,  8, 1.0, False),   # програма 0=S 1=W 2=A 3=M
    ("gear_detect",         88,  8, 1.0, False),   # разпозната предавка
    ("gear_actual",         96,  4, 1.0, False),   # текуща предавка (младшият полубайт)
    ("gear_target",        100,  4, 1.0, False),   # целева предавка (старшият полубайт)
    ("oil_temp_raw",       104,  8, 1.0, False),   # температура на маслото в кутията (сурово, мащабът ще се провери)
    ("engine_nm",          112, 16, 1.0, True),    # момент на двигателя
    ("engine_nm_conv",     128, 16, 1.0, True),    # момент на двигателя след преобразувателя
    ("output_rpm",         144, 16, 1.0, False),   # обороти на изхода
    ("kickdown",           160,  1, 1, False),
    ("ws_button",          168,  1, 1, False),     # бутон W/S
    ("lever_plus",         169,  1, 1, False),     # WH_PLUS (лост +)
    ("lever_minus",        170,  1, 1, False),     # WH_MINUS (лост -)
    ("no_shift_bit",       171,  1, 1, False),     # забрана за смяна
    ("protect_bit",        172,  1, 1, False),     # защита на кутията
    ("tcc_open_req",       173,  1, 1, False),
    ("downshift",          176,  1, 1, False),     # смяна надолу
    ("upshift",            177,  1, 1, False),     # смяна нагоре
    ("dyn0_amr",           178,  1, 1, False),
    ("dyn1_egs",           179,  1, 1, False),
    ("shift_release",      180,  1, 1, False),     # смяната е разрешена
    ("paddle_plus",        181,  1, 1, False),     # перо +
    ("paddle_minus",       182,  1, 1, False),     # перо -
    ("tcc_active",         183,  1, 1, False),     # блокировка на преобразувателя
    ("fault_now",          184,  1, 1, False),
    ("limp_mode",          185,  1, 1, False),     # авариен режим
    ("asr_active",         186,  1, 1, False),
    ("protect_ack",        187,  1, 1, False),
    ("shift_abort",        190,  1, 1, False),
    ("double_shift",       191,  1, 1, False),
]
DEF_2131 = [
    ("n2_rpm",        16, 16, 1.0, False),
    ("n3_rpm",        32, 16, 1.0, False),
    ("turbine_rpm",   48, 16, 1.0, False),
    ("engine_rpm",    64, 16, 1.0, False),
    ("speed_rear_kmh", 144, 16, 0.1, False),
]
DEF_2132 = [
    ("pedal_raw",        16,  8, 1.0, False),
    ("shiftline_up",     24, 16, 1.0, True),
    ("shiftline_down",   40, 16, 1.0, True),
    ("slope",            64, 16, 0.001, True),     # наклон
    ("drive_state",      80,  8, 1.0, False),
    ("gear_min",         96,  8, 1.0, False),      # най-ниска разрешена предавка
    ("gear_max",        104,  8, 1.0, False),      # най-висока разрешена предавка
]
DEF_2133 = [
    ("shift_pressure_mbar",   32, 16, 1.0, False),
    ("mod_pressure_mbar",     48, 16, 1.0, False),
    ("tcc_duty",             128,  8, 1.0, False),
]

# --vse: напрежения, входове, какво кутията праща по CAN към двигателя (218) и таблото (418)
DEF_2134 = [
    ("bat_V",            16, 16, 0.025,  False),
    ("ask_supply_V",     32, 16, 0.0049, False),
    ("sensor_supply_V",  48, 16, 0.0075, False),
    ("valve_supply_V",   64, 16, 0.025,  False),
    ("din_whs",          80,  8, 1.0,    False),   # цифров вход лост (сурово)
    ("din_ask_ws_kd",    96,  8, 1.0,    False),   # ASK / W-S бутон / кикдаун (сурово)
    ("dout_status",     104,  8, 1.0,    False),
]
DEF_2135 = [
    ("can230_ewm",       16,  8, 1.0, False),      # лостът (EWM) по CAN
    ("can608_tc",        24,  8, 1.0, False),
]
DEF_2136 = [                                       # CAN 218: кутия -> двигател
    ("c218_torque_req",  24,  8, 1.0, False),      # искане за момент от кутията
    ("c218_torque_egs",  32,  8, 1.0, False),
    ("c218_gear_code",   40,  8, 1.0, False),
    ("c218_status1",     48,  8, 1.0, False),
    ("c218_status2",     56,  8, 1.0, False),
    ("c218_status3",     64,  8, 1.0, False),
]
DEF_2137 = [                                       # CAN 418: кутия -> табло
    ("c418_gear_act",    24,  4, 1.0, False),
    ("c418_gear_target", 28,  4, 1.0, False),
    ("c418_prog_code",   32,  8, 1.0, False),      # код на програмата за таблото (буква)
    ("c418_temp_raw",    40,  8, 1.0, False),
    ("c418_status1",     48,  8, 1.0, False),
    ("c418_gcod",        56,  8, 1.0, False),
    ("c418_m_verl",      64,  8, 1.0, False),
    ("c418_status2",     72,  8, 1.0, False),
]
DEF_2138 = [
    ("c338_out_rpm",     24, 16, 1.0, False),
]
VSE_BLOCKS = [(0x34, DEF_2134), (0x35, DEF_2135), (0x36, DEF_2136), (0x37, DEF_2137), (0x38, DEF_2138)]
ADAPT_BLOCKS = [0xC0, 0xC1, 0xC2, 0xC3]          # Adaptionsdaten Block 2..5 (по 32 байта)

PROGRAM = {0: "S", 1: "W", 2: "A", 3: "M"}
SELECTOR = {1: "1", 2: "2", 3: "3", 4: "4", 5: "D", 6: "N", 7: "R", 8: "P", 9: "+", 10: "-"}


def decode(body, defs):
    out = {}
    for name, bit, ln, mul, signed in defs:
        b0 = bit // 8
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
            raw = (body[b0] >> (bit % 8)) & ((1 << ln) - 1)
        out[name] = round(raw * mul, 3) if mul != 1 else raw
    return out


class EGS(J2534):
    def open(self):
        self._chk(self.d.PassThruOpen(None, ctypes.byref(self.dev)), "PassThruOpen")
        self._chk(self.d.PassThruConnect(self.dev, ISO15765, 0, 500000, ctypes.byref(self.ch)), "PassThruConnect")
        mask = make_msg(0xFFFFFFFF, flags=ISO15765_FRAME_PAD)
        patt = make_msg(EGS_RESP, flags=ISO15765_FRAME_PAD)
        fc = make_msg(EGS_REQ, flags=ISO15765_FRAME_PAD)
        fid = ctypes.c_ulong()
        self._chk(self.d.PassThruStartMsgFilter(self.ch, FLOW_CONTROL_FILTER, ctypes.byref(mask),
                                                ctypes.byref(patt), ctypes.byref(fc), ctypes.byref(fid)),
                  "PassThruStartMsgFilter")
        self.d.PassThruIoctl(self.ch, CLEAR_RX_BUFFER, None, None)

    def request_raw(self, payload, timeout_ms=300):
        if not allowed(bytes(payload)):
            raise RuntimeError(f"БЛОКИРАНА команда {bytes(payload).hex()}")
        self.d.PassThruIoctl(self.ch, CLEAR_RX_BUFFER, None, None)
        m = make_msg(EGS_REQ, bytes(payload), ISO15765_FRAME_PAD)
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
            if struct.unpack(">I", data[:4])[0] != EGS_RESP:
                continue
            body = data[4:]
            if body[0] == 0x7F:
                if len(body) >= 3 and body[2] == 0x78:
                    t_end = time.time() + 1.0
                    continue
                return "neg", body[2] if len(body) >= 3 else 0
            return "ok", body
        return "none", None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dll")
    ap.add_argument("--fast", action="store_true", help="само 21 30 + 21 31")
    ap.add_argument("--vse", action="store_true", help="+ напрежения, входове и CAN към двигателя/таблото (21 34..38)")
    ap.add_argument("--adapt", action="store_true", help="прочита адаптациите веднъж и записва в txt (без логване)")
    ap.add_argument("--out")
    args = ap.parse_args()

    blocks = [(0x30, DEF_2130), (0x31, DEF_2131)]
    if not args.fast:
        blocks += [(0x32, DEF_2132), (0x33, DEF_2133)]
    if args.vse:
        blocks += VSE_BLOCKS

    dlls = find_j2534_dlls()
    dll = args.dll or (dlls[0][1] if dlls else None)
    if not dll:
        sys.exit("Няма J2534 драйвер. Дай --dll път.")
    print("Ползвам:", dll)
    j = EGS(dll)
    j.open()
    session = False
    try:
        st, body = j.request_raw([0x21, 0x30])
        if st != "ok":
            print(f"21 30 без сесия: {st} {body if st == 'neg' else ''} -> пробвам сесия 10 92")
            s2, b2 = j.request_raw([0x10, 0x92])
            if s2 != "ok":
                s2, b2 = j.request_raw([0x10, 0x81])
            print("Сесия:", s2, b2.hex() if s2 == "ok" else b2)
            session = s2 == "ok"
            st, body = j.request_raw([0x21, 0x30])
        if st != "ok":
            sys.exit(f"Кутията не отговаря на 21 30 ({st} {body}). Контакт ON? Xentry/Vediamo затворени?")
        print("21 30 OK, дължина", len(body))

        if args.adapt:
            fname = args.out or datetime.datetime.now().strftime("egs_adaptacii_%Y%m%d_%H%M%S.txt")
            lines = []
            for blk in ADAPT_BLOCKS:
                st, b = j.request_raw([0x21, blk])
                txt = b[2:].hex(" ").upper() if st == "ok" else f"{st} {b}"
                lines.append(f"21 {blk:02X}: {txt}")
                print(lines[-1])
            with open(fname, "w") as fa:
                fa.write("Адаптации EGS52 (сурово, 21 C0..C3). Сравнявай с по-стар файл - промяната показва износване/учене.\n")
                fa.write("\n".join(lines) + "\n")
            print("Записано в", fname)
            return

        fname = args.out or datetime.datetime.now().strftime("egs_log_%Y%m%d_%H%M%S.csv")
        cols = ["time_s"] + [d[0] for _, defs in blocks for d in defs] + ["program_txt", "selector_txt"] + (["c418_prog_txt"] if args.vse else [])
        t0 = time.time(); last_tp = time.time()
        with open(fname, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            print(f"Записвам в {fname}. Ctrl+C за край.")
            n = 0
            fails = 0
            while True:
                row = {"time_s": round(time.time() - t0, 3)}
                for blk, defs in blocks:
                    try:
                        st, body = j.request_raw([0x21, blk])
                    except Exception as e:
                        st, body = "err", str(e)
                    if st == "ok" and body[:2] == bytes([0x61, blk]):
                        row.update(decode(body, defs))
                if "gear_actual" not in row:
                    fails += 1
                    if fails in (5, 20):
                        print(f"\n[!] Кутията не отговаря - продължавам да питам...")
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
                row["program_txt"] = PROGRAM.get(row.get("program"), row.get("program"))
                row["selector_txt"] = SELECTOR.get(row.get("selector"), row.get("selector"))
                if "c418_prog_code" in row:
                    pc = row["c418_prog_code"]
                    row["c418_prog_txt"] = chr(pc) if 32 < pc < 127 else pc
                w.writerow(row)
                n += 1
                if n % 4 == 0:
                    fh.flush()
                    flags = "".join(k for k, f in (("КД ", "kickdown"), ("ЗАЩ ", "protect_bit"), ("ВДИГ ", "upshift"),
                                                   ("СВАЛ ", "downshift"), ("П+ ", "paddle_plus"), ("П- ", "paddle_minus"),
                                                   ("Л+ ", "lever_plus"), ("Л- ", "lever_minus"), ("АВАР ", "limp_mode"))
                                    if row.get(f))
                    print(f"\rпрог {row['program_txt']} лост {row['selector_txt']} "
                          f"пред {row.get('gear_actual','-')}->{row.get('gear_target','-')} "
                          f"{row.get('engine_rpm',0):5}rpm {row.get('engine_nm',0):4}Nm "
                          f"масло {row.get('oil_temp_raw','-')} {flags:<30}", end="", flush=True)
    except KeyboardInterrupt:
        print("\nСпряно.")
    finally:
        j.close()


if __name__ == "__main__":
    main()
