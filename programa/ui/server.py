"""
MB ЛОГЕР - прозорец (в браузъра) върху същите логери.

Логерите в папка programa (mb_logger.py, egs_logger.py ...) се пускат БЕЗ ПРОМЯНА,
като отделен процес - точно както от .bat файловете. Затова скоростта е същата.
Този сървър само:
  - пуска/спира избрания режим,
  - чете CSV-то, което логерът пише, и показва живите стойности,
  - показва логовете, графиките и настройките.

Работи само на този компютър (127.0.0.1). Нищо не се праща навън.
САМО ЧЕТЕ от колата - същите логери, същите разрешени команди.
"""
import codecs
import collections
import csv
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UI = os.path.dirname(os.path.abspath(__file__))
PROG = os.path.dirname(UI)
ROOT = os.path.dirname(PROG)
LOGS = os.path.join(ROOT, "logove")
SETTINGS = os.path.join(ROOT, "NASTROIKI.txt")
PORT = 8765

# ---------------------------------------------------------------- режими
# kind: engine / egs / drag / check (кратка задача без живи стойности)
MODES = [
    # основни (същите като .bat файловете 1..6)
    dict(id="proverka", group="main", title="Проверка", kind="check", script="obd_logger.py", args=["--list"],
         desc="Вижда ли Python адаптера (Scanmatik). Пусни първо това, ако нещо не тръгва."),
    dict(id="razpoznai", group="main", title="Разпознай колата", kind="check", script="razpoznai.py", args=[],
         desc="Чете 21 03 от двигателя и казва дали е CR3 (E-класа: OM646/647/648) или CR4 (ML: OM642) и кои режими да ползваш. Само чете."),
    dict(id="osnoven", group="main", title="Двигател основен", kind="engine", rate="~11–12/с", script="mb_logger.py",
         args=["--grupa", "turbo", "--grupa", "ogranichenia", "--avans", "--burzo"],
         desc="Всичко за дърпания и настройка: буст, гориво (дадено/искано/ограничено), VNT, рейл, аванс, MAF, T2, ламбди "
              "и кой ограничава момента (кутията, ASR, ECU)."),
    dict(id="ezhedneven", group="main", title="Двигател ежедневен", kind="engine", rate="~22/с", script="mb_logger.py", args=[],
         desc="Буст, гориво, рейл, температури, ламбди, предавка. Най-бърз, без аванс и искано гориво."),
    dict(id="zdrave", group="main", title="Двигател здраве", kind="engine", script="mb_logger.py", args=["--zdrave", "--grupa", "dyuzi"],
         desc="Дюзи, цилиндри, прекъсвания, термична защита. Празен ход загрял + спокойно каране."),
    dict(id="kutiq", group="main", title="Кутия", kind="egs", script="egs_logger.py", args=["--vse"],
         desc="Програма, предавки, пера, кикдаун, защита, преобразувател + какво праща към таблото."),
    dict(id="zasichane", group="main", title="Засичане", kind="drag", script="drag_logger.py", args=[],
         desc="0-100, 60-100, 80-120, 100-140 + наклон. Газ над 90%."),
    # други (същите като папка drugi)
    dict(id="podrobno", group="other", title="Двигател подробно", kind="engine", script="mb_logger.py", args=["--grupa", "turbo", "--avans"],
         desc="Като основния, но всеки блок се чете всеки път (по-бавно)."),
    dict(id="za_nastroika", group="other", title="Двигател за настройка", kind="engine", script="mb_logger.py", args=["--kratko"],
         desc="Само ~20-те нужни стойности: гориво, буст, VNT, рейл, аванс, въздух, T2."),
    dict(id="burz", group="other", title="Двигател без MAF", kind="engine", script="mb_logger.py", args=["--no-maf"],
         desc="Най-бързо, без kg/h."),
    dict(id="durpaniya", group="other", title="Само дърпания", kind="engine", script="mb_logger.py", args=["--pulls", "--min", "--hz", "12"],
         desc="Записва само когато газта е над 85%, малко колони. Живите стойности идват само по време на дърпане."),
    dict(id="moment", group="other", title="Двигател + момент", kind="engine", script="mb_logger.py", args=["--nm"],
         desc="Въртящ момент и ограничения."),
    dict(id="kutiq_moment", group="other", title="Двигател + кутия момент", kind="engine", script="mb_logger.py", args=["--grupa", "kutiq", "--nm"],
         desc="Колко реже кутията при смяна."),
    dict(id="pompa", group="other", title="Помпа и рейл", kind="engine", script="mb_logger.py", args=["--grupa", "pompa"],
         desc="Помпа и рейл (износване)."),
    dict(id="temperaturi", group="other", title="Температури", kind="engine", script="mb_logger.py", args=["--grupa", "temp"],
         desc="Катализатор (модел), външна, масло (ниво)."),
    dict(id="vsichko", group="other", title="Двигател всичко", kind="engine", script="mb_logger.py",
         args=["--grupa", "turbo", "--grupa", "dyuzi", "--grupa", "kutiq", "--grupa", "pompa", "--grupa", "temp", "--avans", "--nm", "--zdrave"],
         desc="Всичко наведнъж - много бавно, само на място."),
    dict(id="kutiq_osnoven", group="other", title="Кутия без CAN", kind="egs", script="egs_logger.py", args=[],
         desc="Кутия без CAN данните към двигателя/таблото (по-бързо)."),
    dict(id="kutiq_adaptacii", group="other", title="Кутия адаптации", kind="check", script="egs_logger.py", args=["--adapt"],
         desc="Чете адаптациите веднъж в .txt файл."),
    # ML320 CDI W164 (OM642 + 722.9)
    dict(id="ml_dvigatel", group="ml", title="ML двигател", kind="ml_engine", script="ml_logger.py", args=[],
         desc="Буст реален/желан, VNT, налягане на газовете P3 (пред турбото), рейл, гориво, въздух, T2, масло, ламбда."),
    dict(id="ml_dyuzi", group="ml", title="ML дюзи", kind="ml_engine", script="ml_logger.py", args=["--dyuzi"],
         desc="Като двигателя + корекциите на 6-те дюзи (21 06). Празен ход на загрял двигател, после спокойно каране."),
    dict(id="ml_kutiq", group="ml", title="ML кутия 722.9", kind="ml_egs", script="ml_logger.py", args=["--kutiq"],
         desc="Лост, предавка, обороти двигател/турбина, приплъзване, температура на маслото, наляганията K1/B1/B3/K2/K3/B2, работно, блокировка."),
    dict(id="ml_zadna", group="ml", title="ML студен старт – задна", kind="ml_egs", script="ml_logger.py", args=["--kutiq"],
         desc="За проблема със задната: пусни СТУДЕН, P → R и задръж 10 s на спирачка, после D, пак R. Гледаме работното налягане и B3 спрямо температурата."),
    dict(id="moya", group="custom", title="Моя (избрани стойности)", kind="engine", script="mb_logger.py", args=[],
         desc="Избираш точно кои стойности да записва. Изборът и подредбата се пазят. Колкото по-малко блокове, толкова по-бързо."),
    dict(id="moya_e_m", group="custom", title="Моя · E-класа двигател", kind="engine", script="katalog_logger.py", args=["--kola", "e", "--ecu", "m"]),
    dict(id="moya_e_g", group="custom", title="Моя · E-класа кутия", kind="egs", script="katalog_logger.py", args=["--kola", "e", "--ecu", "g"]),
    dict(id="moya_ml_m", group="custom", title="Моя · ML двигател", kind="ml_engine", script="katalog_logger.py", args=["--kola", "ml", "--ecu", "m"]),
    dict(id="moya_ml_kg", group="custom", title="Моя · ML кутия", kind="ml_egs", script="katalog_logger.py", args=["--kola", "ml", "--ecu", "g"]),
    dict(id="moya_ml", group="custom", title="Моя · ML двигател", kind="ml_engine", script="ml_logger.py", args=[],
         desc="ML320 (OM642): избрани стойности от всичко, което двигателят дава."),
    dict(id="moya_ml_g", group="custom", title="Моя · ML кутия", kind="ml_egs", script="ml_logger.py", args=["--kutiq"],
         desc="ML320 (722.9): избрани стойности от кутията."),
    dict(id="demo", group="demo", title="Демо (без кола)", kind="engine", script="ui/demo_replay.py", args=[],
         desc="Повтаря стар лог, все едно колата е закачена. За проба у дома - не говори с адаптера."),
]
MODE_BY_ID = {m["id"]: m for m in MODES}
# не се показва като бутон: пуска се от списъка с логове (drag.py върху избран лог)
MODE_BY_ID["analiz"] = dict(id="analiz", group="hidden", title="Засичане от лог", kind="check", script="drag.py", args=[])

SETTING_KEYS = [
    ("skrito_gorivo_pct", "Скрито гориво, %", "Ремап с вдигнати карти за продължителност (Stage 1: 5). Сериен файл: 0."),
    ("skrito_ot_rail_bar", "Скритото е пълно от рейл, bar", "Клетката в картите (Stage 1: 1300). Отдолу расте плавно от 100 bar по-ниско."),
    ("skrito_ot_mm3", "Скритото е пълно от гориво, mm³", "Клетката в картите (Stage 1: 35). Отдолу расте плавно от 5 mm³ по-ниско."),
    ("most", "Мост (диференциал)", "W211 E200/E220 CDI: 2.870"),
    ("guma_m", "Обиколка на гумата, m", "По подразбиране 1.99 (търкаляща се обиколка)"),
    ("obem_cc", "Работен обем, cc", "OM646 = 2148, OM647 = 2685, OM648 = 3222"),
    ("cilindri", "Цилиндри", "OM646 = 4, OM647 = 5, OM648 = 6"),
]

WIN = os.name == "nt"


def num(v):
    if v is None or v == "":
        return None
    try:
        f = float(v)
        return int(f) if f.is_integer() and abs(f) < 1e9 else f
    except ValueError:
        return v


# ---------------------------------------------------------------- задача (един логер)
class Job:
    def __init__(self, mode, extra_args=None, title=None):
        self.mode = mode
        self.title = title or mode["title"]
        self.kind = mode["kind"]
        self.lock = threading.Lock()
        self.console = []          # (номер, текст)
        self.cseq = 0
        self.status = ""           # редът, който логерът обновява на място (\r)
        self.results = []          # засичане: "*** 60-100 км/ч: 5.12 s"
        self.rows = collections.deque(maxlen=1500)
        self.rseq = 0
        self.cols = []
        self.csv_rel = None
        self.nrows = 0
        self.started = time.time()
        self.ended = None
        self.rc = None
        self.stopping = False
        script = os.path.join(PROG, mode["script"])
        cmd = [sys.executable, "-u", os.path.join(UI, "runner.py"), script] + mode["args"] + (extra_args or [])
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        os.makedirs(LOGS, exist_ok=True)
        self.proc = subprocess.Popen(cmd, cwd=LOGS, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, env=env,
                                     creationflags=0x08000000 if WIN else 0)   # без отделен черен прозорец
        threading.Thread(target=self._read_out, daemon=True).start()
        threading.Thread(target=self._tail, daemon=True).start()

    # ---- изход на логера
    def _line(self, text):
        text = text.rstrip()
        if not text:
            return
        with self.lock:
            self.cseq += 1
            self.console.append((self.cseq, text))
            del self.console[:-400]
            m = re.search(r"Записвам в (.+?\.csv)", text)
            if m:
                self.csv_rel = m.group(1)
            if text.startswith("***"):
                self.results.append(text.strip("* ").strip())

    def _status(self, text):
        text = text.strip()
        if not text:
            return
        with self.lock:
            self.status = text
            if not self.csv_rel:
                m = re.search(r"Записвам в (.+?\.csv)", text)
                if m:
                    self.csv_rel = m.group(1)

    def _read_out(self):
        # \n = нов ред; \r сам = логерът обновява реда на място (статус).
        # На Windows всеки ред завършва с \r\n - това е нов ред, не статус.
        dec = codecs.getincrementaldecoder("utf-8")("replace")
        cur = ""
        cr = False                     # видяно \r, чакаме да видим дали следва \n
        out = self.proc.stdout
        while True:
            chunk = out.read1(4096) if hasattr(out, "read1") else out.read(1)
            if not chunk:
                break
            for ch in dec.decode(chunk):
                if cr:
                    cr = False
                    if ch == "\n":            # \r\n
                        self._line(cur)
                        cur = ""
                        continue
                    self._status(cur)          # самостоятелно \r
                    cur = ""
                if ch == "\n":
                    self._line(cur)
                    cur = ""
                elif ch == "\r":
                    cr = True
                else:
                    cur += ch
        if cr:
            self._status(cur)
            cur = ""
        if cur.strip():
            self._line(cur)
        self.rc = self.proc.wait()
        with self.lock:
            self.ended = time.time()

    # ---- CSV-то, което логерът пише (flush на всеки ~5 записа)
    def _tail(self):
        pos = 0
        header = None
        rest = b""
        while True:
            done = self.ended is not None
            path = os.path.join(LOGS, self.csv_rel) if self.csv_rel else None
            if path and os.path.exists(path):
                try:
                    with open(path, "rb") as f:
                        f.seek(pos)
                        data = f.read()
                        pos = f.tell()
                except OSError:
                    data = b""
                if data:
                    data = rest + data
                    cut = data.rfind(b"\n")
                    if cut < 0:
                        rest = data
                    else:
                        rest = data[cut + 1:]
                        text = data[:cut + 1].decode("utf-8", "replace")
                        new = []
                        for rec in csv.reader(io.StringIO(text)):
                            if not rec:
                                continue
                            if header is None:
                                header = rec
                                with self.lock:
                                    self.cols = header
                                continue
                            new.append({k: num(v) for k, v in zip(header, rec) if v != ""})
                        if new:
                            with self.lock:
                                for r in new:
                                    self.rseq += 1
                                    r["_n"] = self.rseq
                                    self.rows.append(r)
                                self.nrows += len(new)
            if done:
                break
            time.sleep(0.2)

    def stop(self):
        if self.ended is not None:
            return
        self.stopping = True
        try:
            self.proc.stdin.write(b"stop\n")
            self.proc.stdin.flush()
        except OSError:
            pass

        def _kill_later():
            time.sleep(8)
            if self.proc.poll() is None:
                self.proc.kill()
                self._line("[!] Логерът не спря сам - затворен принудително.")
        threading.Thread(target=_kill_later, daemon=True).start()

    def hz(self):
        rows = list(self.rows)[-30:]
        if len(rows) < 3:
            return None
        dt = (rows[-1].get("time_s") or 0) - (rows[0].get("time_s") or 0)
        return round((len(rows) - 1) / dt, 1) if isinstance(dt, (int, float)) and dt > 0 else None

    def snapshot(self, c_since, r_since):
        with self.lock:
            console = [(n, t) for n, t in self.console if n > c_since]
            rows = [r for r in self.rows if r["_n"] > r_since][-400:]
            return {
                "job": {
                    "mode": self.mode["id"], "title": self.title, "kind": self.kind, "started": self.started,
                    "running": self.ended is None, "stopping": self.stopping and self.ended is None,
                    "elapsed": round((self.ended or time.time()) - self.started, 1),
                    "file": self.csv_rel, "nrows": self.nrows, "hz": self.hz(),
                    "status": self.status, "results": self.results, "rc": self.rc,
                },
                "console": console, "c": self.cseq,
                "rows": rows, "r": self.rseq, "cols": self.cols,
            }


JOB = None
JOB_LOCK = threading.Lock()


def start_job(mode_id, extra=None, title=None):
    global JOB
    mode = MODE_BY_ID.get(mode_id)
    if not mode:
        return False, "Няма такъв режим."
    with JOB_LOCK:
        if JOB and JOB.ended is None:
            return False, "Вече записва. Спри първо."
        JOB = Job(mode, extra, title)
    return True, "ok"


# ---------------------------------------------------------------- режим „Моя“: каталог на колоните
# изчислените колони и от какво зависят (същите формули като в mb_logger.py)
DERIVED = {
    "boost_rel_bar": ["boost_hPa", "atm_hPa"], "boost_des_rel_bar": ["boost_des_hPa", "atm_hPa"],
    "maf_mg_hub_from_kgh": ["maf_kgh", "rpm"], "maf_norm_mg_hub": ["maf_norm_kgh", "rpm"],
    "air_sd_mg_hub": ["boost_hPa", "charge_T2_C"], "fuel_real_mm3_hub": ["fuel_mm3_hub", "rail_bar"],
    "fuel_kgh": ["fuel_real_mm3_hub", "rpm"], "afr_maf": ["maf_kgh", "fuel_kgh"],
    "lambda_ecu": ["air_mg_hub", "fuel_mm3_hub", "rail_bar"], "lambda_maf": ["maf_mg_hub_from_kgh", "fuel_mm3_hub", "rail_bar"],
    "lambda_norm": ["maf_norm_mg_hub", "fuel_mm3_hub", "rail_bar"], "lambda_sd": ["air_sd_mg_hub", "fuel_mm3_hub", "rail_bar"],
    "inj_main_deg": ["inj_main_us", "rpm"], "eoi_deg_atdc": ["inj_main_deg", "soi_main_deg"], "gear_calc": ["rpm", "speed_kmh"],
}
_CATALOG = None


def catalog():
    """{колона: блок (int) или None за изчислените} от дефинициите на mb_logger.py и cr3_extra.py."""
    global _CATALOG
    if _CATALOG is not None:
        return _CATALOG
    out = {}
    try:
        if PROG not in sys.path:
            sys.path.insert(0, PROG)
        import mb_logger as m
        groups = [(0x03, m.DEF_2103), (0x05, m.DEF_2105), (0x13, m.DEF_2113)] + m.NM_BLOCKS + m.HEALTH_BLOCKS + m.INJ_BLOCKS
        if m.cr3_extra:
            groups += sorted(m.cr3_extra.BLOCKS.items())
        for blk, defs in groups:
            for d in defs:
                out.setdefault(d[0], blk)
    except Exception as e:
        print("Каталог на колоните: грешка", e)
    for k in DERIVED:
        out[k] = None
    _CATALOG = out
    return out


KAT_PATH = os.path.join(PROG, "katalog.json")
DER_NAMES = {"boost_rel_bar": "Буст над атмосферното", "boost_des_rel_bar": "Буст желан над атмосферното", "maf_mg_hub_from_kgh": "Въздух от MAF",
             "maf_norm_mg_hub": "Въздух от MAF (нормиран)", "air_sd_mg_hub": "Въздух по буст и T2", "fuel_real_mm3_hub": "Гориво (със скритото)",
             "fuel_kgh": "Гориво kg/h", "afr_maf": "AFR (MAF)", "lambda_ecu": "Ламбда (въздух от ECU)", "lambda_maf": "Ламбда (MAF)",
             "lambda_norm": "Ламбда (MAF нормиран)", "lambda_sd": "Ламбда (буст и T2)", "inj_main_deg": "Продължителност на впръскването в градуси",
             "eoi_deg_atdc": "Край на впръскването", "gear_calc": "Предавка (по скорост и обороти)", "conv_slip_rpm": "Приплъзване (двигател − турбина)",
             "p3_p2_ratio": "P3 / буст", "maf_kgh": "MAF общо (двата реда)", "gear_txt": "Предавка (текст)", "gear_target_txt": "Целева предавка (текст)",
             "selector_txt": "Лост (текст)", "program_txt": "Програма (текст)", "tcc_txt": "Блокировка (текст)"}


def katalog_items(kola, ecu):
    """Всички стойности от katalog.json (локален, не е в GitHub) + изчислените."""
    with open(KAT_PATH, encoding="utf-8") as f:
        kat = json.load(f)
    if PROG not in sys.path:
        sys.path.insert(0, PROG)
    import katalog_logger as kl
    out = [{"k": r[0], "b": int(bh, 16), "n": r[1], "u": r[2], "use": r[9], "g": r[10]}
           for bh, rows in kat[kola][ecu].items() for r in rows]
    have = {x["k"] for x in out}
    for k, dep in kl.DERIVED[(kola, ecu)].items():
        out.insert(0, {"k": k, "b": None, "n": DER_NAMES.get(k, k), "u": "", "use": 1, "g": "Изчислени", "dep": dep})
    return out


def catalog_list(car):
    """car = e_m / e_g / ml_m / ml_g. С katalog.json - всичко; без него - само основните."""
    if car in ("e_m", "e_g", "ml_m", "ml_g"):
        kola, ecu = car.split("_")
        if os.path.exists(KAT_PATH):
            try:
                return {"items": katalog_items(kola, ecu), "full": True}
            except Exception as ex:
                return {"items": [], "full": False, "err": str(ex)}
        if car == "e_g":
            return {"items": [], "full": False}
        car = {"e_m": "e", "ml_m": "ml_m", "ml_g": "ml_g"}[car]
        res = catalog_list_old(car)
        res["full"] = False
        return res
    return catalog_list_old(car)


def catalog_list_old(car):
    """Списък за прозореца: [{k, b (блок или None), n (име), u, d (описание), dep (за изчислените)}]."""
    if car in ("ml_m", "ml_g"):
        e = car[-1]
        try:
            if PROG not in sys.path:
                sys.path.insert(0, PROG)
            import ml_logger as ml
            kat = ml.load_katalog() or {}
            names = {r[0]: (r[1], r[2]) for rows in (kat.get(e) or {}).values() for r in rows}
            out = []
            for blk, defs in sorted(ml.all_defs(e, kat).items()):
                for d in defs:
                    n, u = names.get(d[0], (d[0], ""))
                    out.append({"k": d[0], "b": blk, "n": n, "u": u, "d": ""})
            for k, dep in ml.DER_ML[e].items():
                out.append({"k": k, "b": None, "n": k, "u": "", "d": "[сметнато]", "dep": dep})
            return {"items": out, "full": bool(kat)}
        except Exception as ex:
            return {"items": [], "full": False, "err": str(ex)}
    docs = column_docs()
    return {"items": [{"k": k, "b": b, "n": "", "u": docs.get(k, {}).get("u", ""), "d": docs.get(k, {}).get("d", ""),
                       **({"dep": DERIVED[k]} if b is None else {})} for k, b in catalog().items()], "full": True}


def custom_args(keys, pulls=False):
    """Избраните колони -> аргументи за mb_logger.py (само блокове 21 xx)."""
    cat = catalog()
    keys = [k for k in keys if k in cat]
    if not keys:
        raise ValueError("Не е избрана нито една позната стойност.")
    need, seen = set(), set()

    def walk(k):
        if k in seen:
            return
        seen.add(k)
        if cat.get(k) is None:
            for d in DERIVED.get(k, []):
                walk(d)
        else:
            need.add(cat[k])
    for k in keys:
        walk(k)
    args = ["--koloni", ",".join(keys)]
    if 0x13 not in need:
        args.append("--no-maf")
    for b in sorted(need - {0x03, 0x05, 0x13}):
        args += ["--blok", f"{b:02X}"]
    if pulls:
        args.append("--pulls")
    return args, len(need | {0x03, 0x05})


# ---------------------------------------------------------------- логове и настройки
def log_type(name):
    for p, t in (("mb_log", "Двигател"), ("egs_log", "Кутия"), ("kutiq_moya", "Кутия"), ("ml_dvigatel", "ML двигател"), ("ml_kutiq", "ML кутия"), ("drag_log", "Засичане"),
                 ("egs_adaptacii", "Адаптации"), ("obd_log", "OBD")):
        if name.startswith(p):
            return t
    return "Друго"


def last_time(path):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 4096))
            lines = f.read().splitlines()
        for ln in reversed(lines):
            first = ln.split(b",", 1)[0]
            try:
                return float(first)
            except ValueError:
                continue
    except OSError:
        pass
    return None


def list_logs():
    out = []
    if not os.path.isdir(LOGS):
        return out
    for name in os.listdir(LOGS):
        p = os.path.join(LOGS, name)
        if not os.path.isfile(p) or not name.lower().endswith((".csv", ".txt")):
            continue
        st = os.stat(p)
        out.append({"name": name, "type": log_type(name), "size": st.st_size, "mtime": st.st_mtime,
                    "dur": last_time(p) if name.lower().endswith(".csv") else None})
    out.sort(key=lambda x: -x["mtime"])
    return out


def safe_log(name):
    """Само файлове от logove (и демото). Без ../ и подобни."""
    name = (name or "").replace("\\", "/")
    if name == "_demo/demo_log.csv":
        p = os.path.join(LOGS, "_demo", "demo_log.csv")
    elif "/" in name or name.startswith(".") or not name:
        return None
    else:
        p = os.path.join(LOGS, name)
    return p if os.path.isfile(p) else None


def read_settings():
    vals = {}
    try:
        for line in open(SETTINGS, encoding="utf-8"):
            s = line.split("#")[0].strip()
            if "=" in s:
                k, v = (x.strip() for x in s.split("=", 1))
                vals[k] = v
    except OSError:
        pass
    return [{"key": k, "label": lb, "hint": h, "value": vals.get(k, "")} for k, lb, h in SETTING_KEYS]


def write_settings(new):
    allowed = {k for k, _, _ in SETTING_KEYS}
    clean = {}
    for k, v in new.items():
        if k not in allowed:
            continue
        v = str(v).strip().replace(",", ".")
        try:
            float(v)
        except ValueError:
            raise ValueError(f"{k}: „{v}“ не е число")
        clean[k] = v
    with open(SETTINGS, encoding="utf-8", newline="") as f:
        text = f.read()
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(nl)
    seen = set()
    for i, line in enumerate(lines):
        m = re.match(r"^(\s*)([A-Za-z_]+)(\s*=\s*)([^#]*?)(\s*(#.*)?)$", line)
        if m and m.group(2) in clean:
            lines[i] = m.group(1) + m.group(2) + m.group(3) + clean[m.group(2)] + (m.group(5) or "")
            seen.add(m.group(2))
    for k, v in clean.items():
        if k not in seen:
            lines.append(f"{k} = {v}")
    with open(SETTINGS, "w", encoding="utf-8", newline="") as f:
        f.write(nl.join(lines))


def column_docs():
    """Описанията на колоните от dokumenti/ВСИЧКИ_КОЛОНИ.txt -> {колона: {u: мерна единица, d: описание}}."""
    out = {}
    try:
        lines = open(os.path.join(ROOT, "dokumenti", "ВСИЧКИ_КОЛОНИ.txt"), encoding="utf-8").read().splitlines()
    except OSError:
        return out
    for line in lines:
        if not re.match(r"^\s+[a-z][A-Za-z0-9_]*", line):
            continue
        parts = re.split(r"\s{2,}", line.strip(), maxsplit=2)
        names = re.findall(r"[a-z][A-Za-z0-9_]*", parts[0])
        single = len(names) == 1 and re.fullmatch(r"[a-z][A-Za-z0-9_]*", parts[0])
        unit, desc = "", ""
        if "[С]" in line:
            before, after = line.split("[С]", 1)
            unit = before.strip()[len(parts[0]):].strip() if single else ""
            desc = "[сметнато] " + after.strip()
        elif len(parts) >= 3 and single:
            unit, desc = parts[1], " ".join(parts[2:])
        elif len(parts) >= 2:
            desc = " ".join(parts[1:])
            m = re.match(r"^(hPa абс\.|[^\sА-Яа-я]+)\s+(.*)$", desc)
            if single and m and (m.group(1) == "hPa абс." or not re.search(r"[А-Яа-я]", m.group(1))):
                unit, desc = m.group(1), m.group(2)
        for n in names:
            if len(n) > 2 and n not in out:
                out[n] = {"u": unit, "d": desc}
    return out


def open_folder():
    if WIN:
        os.startfile(LOGS)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", LOGS])
    else:
        subprocess.Popen(["xdg-open", LOGS])


# ---------------------------------------------------------------- HTTP
GRAFIKI_HOOK = """
<script>
/* от MB ЛОГЕР: ?log=име.csv зарежда лога направо от папка logove */
(function(){ const q=new URLSearchParams(location.search).getAll('log'); if(!q.length) return;
  const files=[]; let left=q.length;
  q.forEach(n=>fetch('/logs/'+n.split('/').map(encodeURIComponent).join('/')).then(r=>r.ok?r.blob():null).then(b=>{
    if(b) files.push(new File([b], n.split('/').pop(), {type:'text/csv'}));
    if(--left===0 && files.length){ const dt=new DataTransfer(); files.forEach(f=>dt.items.add(f));
      document.getElementById('drop').dispatchEvent(new DragEvent('drop',{dataTransfer:dt,bubbles:true,cancelable:true})); }
  }));
})();
</script>
"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return {}

    def _same_origin(self):
        # защита: други сайтове в браузъра да не могат да пускат/спират
        org = self.headers.get("Origin")
        return org is None or org in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}")

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = urllib.parse.unquote(u.path)
        if path in ("/", "/index.html"):
            with open(os.path.join(UI, "index.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if path == "/grafiki":
            with open(os.path.join(ROOT, "ГРАФИКИ.html"), encoding="utf-8") as f:
                html = f.read()
            html = html.replace("</body>", GRAFIKI_HOOK + "</body>")
            return self._send(200, html, "text/html; charset=utf-8")
        if path == "/tabela":
            with open(os.path.join(UI, "tabela.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if path == "/api/kolony":
            return self._send(200, column_docs())
        if path == "/api/catalog":
            return self._send(200, catalog_list((q.get("car") or ["e"])[0]))
        if path == "/api/ping":
            return self._send(200, {"ok": True, "app": "mb_loger"})
        if path == "/api/modes":
            return self._send(200, [{k: m.get(k) for k in ("id", "group", "title", "kind", "desc", "rate")} for m in MODES])
        if path == "/api/state":
            c = int((q.get("c") or ["0"])[0]); r = int((q.get("r") or ["0"])[0])
            job = JOB
            if not job:
                return self._send(200, {"job": None, "console": [], "c": 0, "rows": [], "r": 0, "cols": []})
            return self._send(200, job.snapshot(c, r))
        if path == "/api/logs":
            return self._send(200, list_logs())
        if path == "/api/settings":
            return self._send(200, read_settings())
        if path.startswith("/logs/"):
            p = safe_log(path[len("/logs/"):])
            if not p:
                return self._send(404, {"error": "няма такъв файл"})
            with open(p, "rb") as f:
                data = f.read()
            extra = {"Content-Disposition": f"attachment; filename*=UTF-8''{urllib.parse.quote(os.path.basename(p))}"} if "dl" in q else None
            return self._send(200, data, "text/csv; charset=utf-8" if p.endswith(".csv") else "text/plain; charset=utf-8", extra)
        return self._send(404, {"error": "няма"})

    def do_POST(self):
        if not self._same_origin():
            return self._send(403, {"error": "забранено"})
        path = urllib.parse.urlparse(self.path).path
        b = self._body()
        if path == "/api/start" and b.get("mode") == "moya" and b.get("ecu") in ("m", "g") and b.get("car") in ("e", "ml") \
                and os.path.exists(KAT_PATH):
            car, ecu = b["car"], b["ecu"]
            known = {x["k"] for x in catalog_list(f"{car}_{ecu}")["items"]}
            keys = [k for k in (b.get("koloni") or []) if k in known]
            if not keys:
                return self._send(409, {"ok": False, "msg": "Не е избрана нито една позната стойност."})
            mid = {"e_m": "moya_e_m", "e_g": "moya_e_g", "ml_m": "moya_ml_m", "ml_g": "moya_ml_kg"}[f"{car}_{ecu}"]
            extra = ["--koloni", ",".join(keys)] + (["--pulls"] if b.get("pulls") and ecu == "m" else [])
            title = f"Моя · {'E-класа' if car == 'e' else 'ML'} {'двигател' if ecu == 'm' else 'кутия'} · {len(keys)} стойности"
            ok, msg = start_job(mid, extra, title + (" · само дърпания" if "--pulls" in extra else ""))
            return self._send(200 if ok else 409, {"ok": ok, "msg": msg})
        if path == "/api/start" and b.get("mode") == "moya" and b.get("car") == "ml":
            b = dict(b, car="ml_" + (b.get("ecu") or "m"))
        if path == "/api/start" and b.get("mode") == "moya" and b.get("car") in ("ml_m", "ml_g"):
            car = b["car"]
            known = {x["k"] for x in catalog_list(car)["items"]}
            keys = [k for k in (b.get("koloni") or []) if k in known]
            if not keys:
                return self._send(409, {"ok": False, "msg": "Не е избрана нито една позната стойност."})
            mid = "moya_ml" if car == "ml_m" else "moya_ml_g"
            ok, msg = start_job(mid, ["--koloni", ",".join(keys)], f"Моя · ML {'двигател' if car == 'ml_m' else 'кутия'} · {len(keys)} стойности")
            return self._send(200 if ok else 409, {"ok": ok, "msg": msg})
        if path == "/api/start" and b.get("mode") == "moya":
            try:
                extra, nb = custom_args(list(b.get("koloni") or []), bool(b.get("pulls")))
            except ValueError as e:
                return self._send(409, {"ok": False, "msg": str(e)})
            n = len(extra[1].split(","))
            ok, msg = start_job("moya", extra, f"Моя · {n} стойности · {nb} блока" + (" · само дърпания" if b.get("pulls") else ""))
            return self._send(200 if ok else 409, {"ok": ok, "msg": msg})
        if path == "/api/start":
            ok, msg = start_job(b.get("mode"))
            return self._send(200 if ok else 409, {"ok": ok, "msg": msg})
        if path == "/api/stop":
            if JOB:
                JOB.stop()
            return self._send(200, {"ok": True})
        if path == "/api/analyze":
            p = safe_log(b.get("file"))
            if not p:
                return self._send(404, {"ok": False, "msg": "Няма такъв файл."})
            try:
                masa = float(b.get("masa") or 1800)
            except ValueError:
                masa = 1800.0
            ok, msg = start_job("analiz", [p, "--masa", f"{masa:g}"], f"Засичане от лог: {os.path.basename(p)}")
            return self._send(200 if ok else 409, {"ok": ok, "msg": msg})
        if path == "/api/settings":
            try:
                write_settings(b)
            except (ValueError, OSError) as e:
                return self._send(400, {"ok": False, "msg": str(e)})
            return self._send(200, {"ok": True})
        if path == "/api/open_folder":
            try:
                open_folder()
            except Exception as e:
                return self._send(500, {"ok": False, "msg": str(e)})
            return self._send(200, {"ok": True})
        return self._send(404, {"error": "няма"})


def ours(port):
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=0.7) as r:
            return b"mb_loger" in r.read()
    except Exception:
        return False


def main():
    global PORT
    no_browser = "--bez-brauzar" in sys.argv
    srv = None
    for port in range(8765, 8776):
        if ours(port):
            print("Прозорецът вече работи - отварям го.")
            if not no_browser:
                webbrowser.open(f"http://127.0.0.1:{port}/")
            return
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), H)
            PORT = port
            break
        except OSError:
            continue           # портът е зает от друга програма - следващия
    if not srv:
        sys.exit("Няма свободен порт 8765-8775.")
    url = f"http://127.0.0.1:{PORT}/"
    srv.daemon_threads = True
    print("MB ЛОГЕР работи:", url)
    print("Не затваряй този прозорец, докато записваш. Затваряне = край (записът спира).")
    if not no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if JOB and JOB.ended is None:
            JOB.stop()
            for _ in range(60):
                if JOB.ended is not None:
                    break
                time.sleep(0.1)


if __name__ == "__main__":
    main()
