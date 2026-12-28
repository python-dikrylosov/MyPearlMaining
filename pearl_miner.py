# -*- coding: utf-8 -*-
"""Pearl Miner GUI — запуск OneZeroMiner 1.8.7 (pearlhash) с выбором лимита памяти 10/50/90/100%.

Исходник на Python. Для запуска без окна консоли: pythonw.exe pearl_miner.py
(или собранный PearlMinerGUI.exe — см. build.ps1).
Майнер запускается как дочерний процесс без консольного окна (CREATE_NO_WINDOW).
"""
from __future__ import annotations

import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import tkinter as tk
from tkinter import messagebox
from datetime import datetime
from pathlib import Path

APP_NAME = "Pearl Miner"
APP_VERSION = "1.0.1"
MINER_VERSION = "1.8.7"

if getattr(sys, "frozen", False):
    # Один файл .exe (PyInstaller onefile): майнер и ресурсы распакованы во временную папку _MEIPASS,
    # а настройки храним в %LOCALAPPDATA%\PearlMiner, чтобы они переживали перезапуск и обновление.
    APP_DIR = Path(sys.executable).resolve().parent
    RES_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))
    MINER_DIR = RES_DIR
    MINER_EXE = RES_DIR / "onezerominer.exe"
    try:
        _cfg_dir = Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "PearlMiner"
        _cfg_dir.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH = _cfg_dir / "miner_gui_config.json"
        # OneZeroMiner не умеет работать с cwd внутри _MEIPASS (PermissionDenied),
        # поэтому запускаем его из обычной папки пользователя; там же будут его логи.
        _work_dir = _cfg_dir / "work"
        _work_dir.mkdir(parents=True, exist_ok=True)
        MINER_CWD = _work_dir
    except Exception:
        CONFIG_PATH = APP_DIR / "miner_gui_config.json"
        MINER_CWD = Path(os.environ.get("TEMP") or str(APP_DIR))
else:
    APP_DIR = Path(__file__).resolve().parent
    RES_DIR = APP_DIR
    MINER_DIR = APP_DIR / "onezerominer-win64-1.8.7" / "onezerominer-win64-1.8.7"
    if not (MINER_DIR / "onezerominer.exe").exists():
        MINER_DIR = APP_DIR / "onezerominer"
    MINER_EXE = MINER_DIR / "onezerominer.exe"
    MINER_CWD = MINER_DIR
    CONFIG_PATH = APP_DIR / "miner_gui_config.json"

ASSETS_DIR = RES_DIR / "assets"
API = "http://127.0.0.1:3001"
POOL_API = "https://pool.kryptex.com/prl/api/v1/miner"
POOL_STATS_API = "https://pool.kryptex.com/prl/api/v1/pool/stats"
RATES_API = "https://pool.kryptex.com/api/v1/rates"
CG_API = "https://api.coingecko.com/api/v3/simple/price?ids=pearl-2&vs_currencies=usd,rub"
BAL_REFRESH = 60  # секунд между обновлениями баланса пула

DEFAULTS = {
    "wallet": "prl1pke96hw69h0s63n7sgk0532uyt5ma99kuqh78mkjxqwnk6fdzu5xsyk38e0",
    "pool": "stratum+tcp://prl.kryptex.network:7048",
    "worker": "workername",
    "percent": 10,
}

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
NOISE_RE = re.compile(
    r"TH/s|GH/s|^\s*Total\s|[=\-]{20,}|#\s+Name\s+Hashrate|OneZeroMiner v1\.8\.7"
    r"|Uptime 0d|Failed to protect console|^\s*$"
)
CREATE_NO_WINDOW = 0x08000000

# palette
BG = "#16171c"
CARD = "#20222a"
CARD_HI = "#2b2e3a"
SEL_BG = "#4a3a1f"
TEXT = "#e9ebf2"
MUTED = "#8d93a6"
ACCENT = "#f2a33c"
GREEN = "#3ecf8e"
RED = "#e5534b"
BLUE = "#4aa3ff"

FONT = "Segoe UI"


def read_gpu_memory():
    """Занятая и общая видеопамять первой NVIDIA GPU в МБ (как в диспетчере задач).

    Берём у nvidia-smi (идёт с драйвером NVIDIA); если его нет — возвращаем None.
    """
    exe = shutil.which("nvidia-smi")
    if not exe:
        cand = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe"
        if not cand.exists():
            return None
        exe = str(cand)
    try:
        out = subprocess.check_output(
            [exe, "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits", "-i", "0"],
            creationflags=CREATE_NO_WINDOW, text=True, errors="replace", timeout=3,
        )
        first = out.strip().splitlines()[0]
        used_s, total_s = [x.strip() for x in first.split(",")[:2]]
        return float(used_s), float(total_s)
    except Exception:
        return None


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        if CONFIG_PATH.exists():
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k in DEFAULTS:
                    if k in data and data[k] not in (None, ""):
                        cfg[k] = data[k]
    except Exception:
        pass
    try:
        cfg["percent"] = int(cfg.get("percent", 10))
    except Exception:
        cfg["percent"] = 10
    if cfg["percent"] not in (10, 50, 90, 100):
        cfg["percent"] = 10
    return cfg


def fmt_hash(h) -> str:
    try:
        h = float(h or 0)
    except Exception:
        h = 0.0
    if h <= 0:
        return "0 TH/s"
    for unit, div in (("TH/s", 1e12), ("GH/s", 1e9), ("MH/s", 1e6), ("KH/s", 1e3)):
        if h >= div:
            return f"{h / div:.2f} {unit}"
    return f"{h:.0f} H/s"


def short_wallet(w: str) -> str:
    if len(w) <= 20:
        return w
    return w[:12] + "…" + w[-8:]


def fmt_money(v) -> str:
    """Сумма с разумным числом знаков (мелкие суммы не превращаются в 0.00)."""
    try:
        v = float(v)
    except Exception:
        return "—"
    if v <= 0:
        return "0"
    if v >= 1:
        return f"{v:.2f}"
    if v >= 0.1:
        return f"{v:.3f}"
    if v >= 0.01:
        return f"{v:.4f}"
    try:
        dec = min(8, 2 - int(math.floor(math.log10(v))))
        s = f"{v:.{dec}f}"
        return s.rstrip("0").rstrip(".") if "." in s else s
    except Exception:
        return f"{v:.6f}"


class MinerApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.cfg = load_config()
        self.proc = None
        self.q: "queue.Queue[tuple]" = queue.Queue()
        self.running = False
        self.paused = False
        self.stopping = False
        self.started_at = 0.0
        self.log_lines = 0
        self._bal_pct = 0.0
        self._stop = threading.Event()
        self._pool_wake = threading.Event()
        self._hashrate = 0.0            # H/s из API майнера
        self._profit_per_hs_day = 0.0   # PRL в сутки на 1 H/s (estimated_profit_day пула)
        self._prl_usd = 0.0
        self._usd_rub = 0.0
        self.inc_usd_vars: dict[str, tk.StringVar] = {}
        self.inc_rub_vars: dict[str, tk.StringVar] = {}
        self.inc_note_var = tk.StringVar(value="Загрузка курса PRL и статистики пула…")
        for _k in ("sec", "min", "hour", "day"):
            self.inc_usd_vars[_k] = tk.StringVar(value="—")
            self.inc_rub_vars[_k] = tk.StringVar(value="")

        self.percent_var = tk.IntVar(value=self.cfg["percent"])
        self.balance_var = tk.StringVar(value="— PRL")
        self.bal_conf_var = tk.StringVar(value="")
        self.bal_unconf_var = tk.StringVar(value="")
        self.bal_paid_var = tk.StringVar(value="")
        self.bal_last_var = tk.StringVar(value="")
        self.bal_pct_var = tk.StringVar(value="Загрузка баланса с пула…")
        self.hash_var = tk.StringVar(value="— TH/s")
        self.power_var = tk.StringVar(value="— W")
        self.temp_var = tk.StringVar(value="— °C")
        self.fan_var = tk.StringVar(value="— %")
        self.shares_var = tk.StringVar(value="0 / 0 / 0")
        self.clock_var = tk.StringVar(value="— / — МГц")
        self.mem_var = tk.StringVar(value="ПАМЯТЬ GPU: — / — МБ")
        self.footer_var = tk.StringVar(value="")

        self._status_text = "Остановлен"
        self._status_color = MUTED

        root.title(APP_NAME)
        root.geometry(self._initial_geometry(720, 970))
        root.minsize(680, 900)
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        try:
            ico = ASSETS_DIR / "logo.ico"
            if ico.exists():
                root.iconbitmap(default=str(ico))
        except Exception:
            pass

        self._build_ui()
        self._update_footer()
        root.after(100, self._poll_queue)
        root.after(1000, self._tick)
        threading.Thread(target=self._pool_loop, daemon=True).start()

    # ---------------- UI ----------------
    @staticmethod
    def _initial_geometry(w: int, h: int) -> str:
        """Размер + позиция по центру рабочей области (чтобы окно не уезжало под панель задач)."""
        try:
            import ctypes
            from ctypes import wintypes
            rect = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
                ww = rect.right - rect.left
                wh = rect.bottom - rect.top
                x = rect.left + max(0, (ww - w) // 2)
                y = rect.top + max(0, (wh - h - 40) // 2)
                return f"{w}x{h}+{x}+{y}"
        except Exception:
            pass
        return f"{w}x{h}"

    def _build_ui(self):
        root = self.root
        outer = tk.Frame(root, bg=BG)
        outer.pack(fill="both", expand=True, padx=18, pady=10)

        # header
        head = tk.Frame(outer, bg=BG)
        head.pack(fill="x")
        left = tk.Frame(head, bg=BG)
        left.pack(side="left", fill="x", expand=True)
        self._logo_img = None
        try:
            img = tk.PhotoImage(file=str(ASSETS_DIR / "logo_96.png"))
            self._logo_img = img.subsample(2, 2)  # 48x48
            tk.Label(left, image=self._logo_img, bg=BG).pack(side="left", padx=(0, 12))
        except Exception:
            self._logo_img = None
        title_box = tk.Frame(left, bg=BG)
        title_box.pack(side="left", anchor="w")
        tk.Label(title_box, text=APP_NAME, bg=BG, fg=TEXT, font=(FONT, 20, "bold")).pack(anchor="w")
        tk.Label(title_box, text=f"v{APP_VERSION} · OneZeroMiner {MINER_VERSION} · pearlhash · Kryptex", bg=BG, fg=MUTED, font=(FONT, 9)).pack(anchor="w")
        self.status_lbl = tk.Label(head, text="● Остановлен", bg=CARD, fg=MUTED, font=(FONT, 10, "bold"), padx=14, pady=6)
        self.status_lbl.pack(side="right", anchor="n")

        # percent card
        cap_row = tk.Frame(outer, bg=BG)
        cap_row.pack(fill="x", pady=(16, 4))
        tk.Label(cap_row, text="ЛИМИТ ПАМЯТИ  (--max-memory)", bg=BG, fg=MUTED, font=(FONT, 8, "bold")).pack(side="left")
        tk.Label(cap_row, textvariable=self.mem_var, bg=BG, fg=ACCENT, font=(FONT, 8, "bold")).pack(side="right")
        row = tk.Frame(outer, bg=BG)
        row.pack(fill="x")
        self.radio_buttons = []
        options = [
            (10, "10%", "для игр и видео"),
            (50, "50%", "баланс"),
            (90, "90%", "почти максимум"),
            (100, "100%", "максимум"),
        ]
        for i, (val, title, sub) in enumerate(options):
            rb = tk.Radiobutton(
                row, text=f"{title}\n{sub}", value=val, variable=self.percent_var,
                indicatoron=False, command=self._on_percent_change,
                bg=CARD, fg=TEXT, selectcolor=SEL_BG,
                activebackground=CARD_HI, activeforeground=TEXT,
                font=(FONT, 11, "bold"), bd=0, relief="flat",
                padx=10, pady=12, cursor="hand2", justify="center",
            )
            rb.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0))
            row.columnconfigure(i, weight=1, uniform="pct")
            self.radio_buttons.append(rb)
        tk.Label(
            outer, bg=BG, fg=MUTED, font=(FONT, 9), justify="left", wraplength=650, anchor="w",
            text=("10% — майнер резервирует минимум видеопамяти (занято ~1–1,5 ГБ из 16 ГБ). Лимит памяти не ограничивает "
                  "загрузку ядер GPU: во время майнинга видеокарта всё равно работает почти на 100%, поэтому для игры "
                  "надёжнее нажать «Пауза». Лимит применяется при следующем запуске майнера."),
        ).pack(anchor="w", pady=(6, 0))

        # pool balance card
        bal = tk.Frame(outer, bg=CARD, padx=14, pady=10)
        bal.pack(fill="x", pady=(12, 0))
        bal_top = tk.Frame(bal, bg=CARD)
        bal_top.pack(fill="x")
        bal_l = tk.Frame(bal_top, bg=CARD)
        bal_l.pack(side="left", anchor="w")
        tk.Label(bal_l, text="БАЛАНС НА ПУЛЕ KRYPTEX", bg=CARD, fg=MUTED, font=(FONT, 8, "bold")).pack(anchor="w")
        tk.Label(bal_l, textvariable=self.balance_var, bg=CARD, fg=TEXT, font=(FONT, 18, "bold")).pack(anchor="w")
        bal_r = tk.Frame(bal_top, bg=CARD)
        bal_r.pack(side="right", anchor="e")
        for var in (self.bal_conf_var, self.bal_unconf_var, self.bal_paid_var, self.bal_last_var):
            tk.Label(bal_r, textvariable=var, bg=CARD, fg=MUTED, font=(FONT, 9), anchor="e", justify="right").pack(anchor="e")
        self.bal_canvas = tk.Canvas(bal, height=8, bg=CARD, highlightthickness=0, bd=0)
        self.bal_canvas.pack(fill="x", pady=(9, 0))
        self.bal_canvas.bind("<Configure>", lambda e: self._draw_balance_bar())
        tk.Label(bal, textvariable=self.bal_pct_var, bg=CARD, fg=MUTED, font=(FONT, 8), anchor="w").pack(fill="x", pady=(4, 0))

        # income card
        inc = tk.Frame(outer, bg=CARD, padx=14, pady=10)
        inc.pack(fill="x", pady=(12, 0))
        tk.Label(inc, text="ДОХОД В ДЕНЬГАХ  (ОЦЕНКА ПО ТЕКУЩЕМУ ХЕШРЕЙТУ)", bg=CARD, fg=MUTED, font=(FONT, 8, "bold")).pack(anchor="w")
        inc_grid = tk.Frame(inc, bg=CARD)
        inc_grid.pack(fill="x", pady=(6, 0))
        inc_periods = [
            ("sec", "В СЕКУНДУ"),
            ("min", "В МИНУТУ"),
            ("hour", "В ЧАС"),
            ("day", "В СУТКИ"),
        ]
        for i, (key, title) in enumerate(inc_periods):
            cell = tk.Frame(inc_grid, bg=CARD_HI, padx=10, pady=7)
            cell.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0))
            inc_grid.columnconfigure(i, weight=1, uniform="inc")
            tk.Label(cell, text=title, bg=CARD_HI, fg=MUTED, font=(FONT, 8, "bold")).pack(anchor="w")
            tk.Label(cell, textvariable=self.inc_usd_vars[key], bg=CARD_HI, fg=TEXT, font=(FONT, 15, "bold")).pack(anchor="w")
            tk.Label(cell, textvariable=self.inc_rub_vars[key], bg=CARD_HI, fg=GREEN, font=(FONT, 9)).pack(anchor="w")
        tk.Label(
            inc, textvariable=self.inc_note_var, bg=CARD, fg=MUTED, font=(FONT, 8),
            anchor="w", justify="left", wraplength=650,
        ).pack(fill="x", pady=(6, 0))

        # stats grid
        stats = tk.Frame(outer, bg=BG)
        stats.pack(fill="x", pady=(14, 0))
        cards = [
            ("ХЕШРЕЙТ", self.hash_var),
            ("ПОТРЕБЛЕНИЕ", self.power_var),
            ("ТЕМПЕРАТУРА", self.temp_var),
            ("КУЛЕР", self.fan_var),
            ("ШАРЫ  окл / откл / нед", self.shares_var),
            ("ЧАСТОТЫ  ядро / память", self.clock_var),
        ]
        for i, (title, var) in enumerate(cards):
            r, c = divmod(i, 3)
            card = tk.Frame(stats, bg=CARD, padx=14, pady=10)
            card.grid(row=r, column=c, sticky="nsew", padx=(0 if c == 0 else 8, 0), pady=(0, 8))
            stats.columnconfigure(c, weight=1, uniform="st")
            tk.Label(card, text=title, bg=CARD, fg=MUTED, font=(FONT, 8, "bold")).pack(anchor="w")
            tk.Label(card, textvariable=var, bg=CARD, fg=TEXT, font=(FONT, 15, "bold")).pack(anchor="w")

        # controls
        ctl = tk.Frame(outer, bg=BG)
        ctl.pack(fill="x", pady=(4, 0))
        self.btn_start = tk.Button(
            ctl, text="▶  Запустить", command=self.start_mining,
            bg=GREEN, fg="#0c1b13", activebackground="#33b87c", activeforeground="#0c1b13",
            font=(FONT, 11, "bold"), bd=0, relief="flat", padx=18, pady=10, cursor="hand2",
        )
        self.btn_start.pack(side="left")
        self.btn_pause = tk.Button(
            ctl, text="Пауза", command=self.toggle_pause,
            bg=CARD_HI, fg=TEXT, activebackground="#363a49", activeforeground=TEXT,
            font=(FONT, 11, "bold"), bd=0, relief="flat", padx=18, pady=10, cursor="hand2",
            state="disabled",
        )
        self.btn_pause.pack(side="left", padx=(8, 0))
        self.btn_stop = tk.Button(
            ctl, text="■  Остановить", command=self.stop_mining,
            bg=CARD_HI, fg=RED, activebackground="#363a49", activeforeground=RED,
            font=(FONT, 11, "bold"), bd=0, relief="flat", padx=18, pady=10, cursor="hand2",
            state="disabled",
        )
        self.btn_stop.pack(side="left", padx=(8, 0))
        self.btn_set = tk.Button(
            ctl, text="Настройки", command=self.open_settings,
            bg=CARD, fg=MUTED, activebackground=CARD_HI, activeforeground=TEXT,
            font=(FONT, 10), bd=0, relief="flat", padx=14, pady=10, cursor="hand2",
        )
        self.btn_set.pack(side="right")
        self._set_buttons(False)

        # log
        tk.Label(outer, text="ЛОГ", bg=BG, fg=MUTED, font=(FONT, 8, "bold")).pack(anchor="w", pady=(8, 4))
        logfr = tk.Frame(outer, bg=CARD)
        logfr.pack(fill="both", expand=True)
        self.log = tk.Text(
            logfr, bg="#0e0f13", fg="#c9cedb", insertbackground=TEXT, relief="flat",
            font=("Consolas", 9), height=3, wrap="word", padx=8, pady=6,
            state="disabled", highlightthickness=0, bd=0,
        )
        sb = tk.Scrollbar(logfr, command=self.log.yview, bg=CARD, troughcolor=CARD, relief="flat", bd=0)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        self.log.tag_configure("ok", foreground=GREEN)
        self.log.tag_configure("err", foreground=RED)
        self.log.tag_configure("sys", foreground=ACCENT)
        self.log.tag_configure("dim", foreground=MUTED)

        # footer
        tk.Label(outer, textvariable=self.footer_var, bg=BG, fg=MUTED, font=(FONT, 8), anchor="w").pack(fill="x", pady=(8, 0))

    # ---------------- helpers ----------------
    def _update_footer(self):
        self.footer_var.set(f"Кошелёк: {short_wallet(self.cfg['wallet'])}   ·   Пул: {self.cfg['pool']}   ·   воркер: {self.cfg['worker']}")

    def _save_cfg(self):
        try:
            data = dict(self.cfg)
            data["percent"] = int(self.percent_var.get())
            CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _on_percent_change(self):
        self.cfg["percent"] = int(self.percent_var.get())
        self._save_cfg()

    def _set_status(self, text: str, color: str):
        self._status_text = text
        self._status_color = color
        self._render_status()

    def _render_status(self):
        txt = f"● {self._status_text}"
        if self.running and self.started_at and self._status_text in ("Работает", "Пауза"):
            el = int(time.time() - self.started_at)
            txt += f" · {el // 3600:02d}:{(el % 3600) // 60:02d}:{el % 60:02d}"
        self.status_lbl.configure(text=txt, fg=self._status_color)

    def _set_buttons(self, running: bool):
        if running:
            self.btn_start.configure(state="disabled")
            self.btn_pause.configure(state="normal")
            self.btn_stop.configure(state="normal")
        else:
            self.btn_start.configure(state="normal")
            self.btn_pause.configure(state="disabled", text="Пауза")
            self.btn_stop.configure(state="disabled")
        for rb in self.radio_buttons:
            rb.configure(state="disabled" if running else "normal")

    def _reset_stats(self):
        self.hash_var.set("— TH/s")
        self.power_var.set("— W")
        self.temp_var.set("— °C")
        self.fan_var.set("— %")
        self.shares_var.set("0 / 0 / 0")
        self.clock_var.set("— / — МГц")
        self.mem_var.set("ПАМЯТЬ GPU: — / — МБ")
        self._hashrate = 0.0
        self._update_income()

    def _append_log(self, text: str, tag: str | None = None):
        if not text:
            return
        self.log.configure(state="normal")
        if self.log_lines > 350:
            self.log.delete("1.0", "80.0")
            self.log_lines -= 79
        self.log.insert("end", text + "\n", tag if tag else ())
        self.log.see("end")
        self.log.configure(state="disabled")
        self.log_lines += 1

    def _miner_already_running(self) -> bool:
        try:
            out = subprocess.check_output(
                ["tasklist", "/FI", "IMAGENAME eq onezerominer.exe", "/NH"],
                creationflags=CREATE_NO_WINDOW, text=True, errors="replace", timeout=5,
            )
            return "onezerominer.exe" in out.lower()
        except Exception:
            return False

    # ---------------- miner control ----------------
    def _build_args(self, pct: int) -> list[str]:
        c = self.cfg
        return [
            str(MINER_EXE), "-a", "pearl",
            "-w", c["wallet"],
            "-o", c["pool"],
            "--worker", c["worker"],
            "--max-memory", str(pct),
            "--api-control",
            "--stats-interval", "5",
        ]

    def start_mining(self):
        if self.running:
            return
        if not MINER_EXE.exists():
            messagebox.showerror("Pearl Miner", f"Не найден майнер:\n{MINER_EXE}")
            return
        if self._miner_already_running():
            messagebox.showwarning(
                "Pearl Miner",
                "OneZeroMiner уже запущен (возможно, через pearl.bat).\n"
                "Закройте старое окно майнера и нажмите «Запустить» ещё раз.",
            )
            return
        pct = int(self.percent_var.get())
        self.cfg["percent"] = pct
        self._save_cfg()
        self.stopping = False
        self.paused = False
        args = self._build_args(pct)
        self._append_log(f"=== Запуск: --max-memory {pct} ===", "sys")
        try:
            self.proc = subprocess.Popen(
                args, cwd=str(MINER_CWD),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace",
                creationflags=CREATE_NO_WINDOW, bufsize=1,
            )
        except Exception as e:
            messagebox.showerror("Pearl Miner", f"Не удалось запустить майнер:\n{e}")
            self.proc = None
            return
        self.running = True
        self.started_at = time.time()
        self._reset_stats()
        self._set_buttons(True)
        self._set_status("Запуск…", ACCENT)
        proc = self.proc
        threading.Thread(target=self._reader, args=(proc,), daemon=True).start()
        threading.Thread(target=self._stats_loop, args=(proc,), daemon=True).start()

    def _reader(self, proc):
        try:
            for line in proc.stdout:
                self.q.put(("log", ANSI_RE.sub("", line).rstrip("\r\n")))
        except Exception:
            pass
        finally:
            try:
                rc = proc.wait()
            except Exception:
                rc = -1
            self.q.put(("exit", rc))

    def _stats_loop(self, proc):
        while self.running and self.proc is proc and proc.poll() is None:
            try:
                with urllib.request.urlopen(API + "/", timeout=1.5) as r:
                    data = json.loads(r.read().decode("utf-8", "replace"))
                self.q.put(("stats", data))
            except Exception:
                pass
            self.q.put(("mem", read_gpu_memory()))
            time.sleep(1.0)

    def toggle_pause(self):
        if not self.running:
            return
        if not self.paused:
            self.paused = True
            self.btn_pause.configure(text="Продолжить")
            self._set_status("Пауза", BLUE)
            action = "pause"
        else:
            self.paused = False
            self.btn_pause.configure(text="Пауза")
            self._set_status("Работает", GREEN)
            action = "resume"
        self._append_log(f"=== {action} ===", "sys")
        threading.Thread(target=self._post_api, args=(action,), daemon=True).start()

    def _post_api(self, action: str, timeout: float = 8.0):
        try:
            req = urllib.request.Request(f"{API}/{action}", data=b"", method="POST")
            urllib.request.urlopen(req, timeout=timeout).read()
        except Exception as e:
            self.q.put(("api_fail", (action, str(e))))

    def _handle_api_fail(self, action: str, err: str):
        self._append_log(f"API /{action}: {err}", "err")
        # откатываем оптимистичное состояние; если команда всё же дошла, лог майнера это поправит
        if action == "pause" and self.paused:
            self.paused = False
            self.btn_pause.configure(text="Пауза")
            if self.running:
                self._set_status("Работает", GREEN)
        elif action == "resume" and not self.paused:
            self.paused = True
            self.btn_pause.configure(text="Продолжить")
            if self.running:
                self._set_status("Пауза", BLUE)

    def stop_mining(self):
        proc = self.proc
        if not self.running or proc is None:
            return
        self.stopping = True
        self._append_log("=== Остановка… ===", "sys")
        threading.Thread(target=self._stop_worker, args=(proc,), daemon=True).start()

    def _stop_worker(self, proc):
        try:
            req = urllib.request.Request(API + "/exit", data=b"", method="POST")
            urllib.request.urlopen(req, timeout=3).read()
        except Exception:
            pass
        for _ in range(40):
            if proc.poll() is not None:
                break
            time.sleep(0.1)
        if proc.poll() is None:
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    creationflags=CREATE_NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except Exception:
                pass

    # ---------------- pool balance ----------------
    @staticmethod
    def _fmt_prl(v: float) -> str:
        try:
            v = float(v)
        except Exception:
            return "—"
        if v == 0:
            return "0"
        if abs(v) < 0.0001:
            return "<0.0001"
        return f"{v:.4f}"

    def _get_json(self, url: str):
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "PearlMinerGUI/1.0", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read().decode("utf-8", "replace"))

    def _pool_get(self, path: str):
        return self._get_json(f"{POOL_API}{path}")

    def _fill_market(self, payload: dict):
        """Статистика пула (доходность на 1 H/s) и курс PRL/USD/RUB."""
        try:
            payload["pool_stats"] = self._get_json(POOL_STATS_API)
        except Exception:
            pass
        try:
            rates = self._get_json(RATES_API)
            for k, v in (rates.get("crypto") or {}).items():
                if str(k).upper() == "PRL":
                    payload["price_usd"] = float(v or 0)
            for k, v in (rates.get("fiat") or {}).items():
                if str(k).upper() == "RUB":
                    payload["usd_rub"] = float(v or 0)
        except Exception:
            pass
        if payload["price_usd"] <= 0 or payload["usd_rub"] <= 0:
            # запасной источник курса — CoinGecko
            try:
                cg = self._get_json(CG_API) or {}
                p = cg.get("pearl-2") or {}
                u = float(p.get("usd") or 0)
                r = float(p.get("rub") or 0)
                if u > 0:
                    payload["price_usd"] = u
                    if r > 0:
                        payload["usd_rub"] = r / u
            except Exception:
                pass

    def _pool_loop(self):
        while not self._stop.is_set():
            wallet = str(self.cfg.get("wallet") or "").strip()
            if wallet:
                payload = {
                    "balance": None, "stats": {}, "payouts": [],
                    "pool_stats": {}, "price_usd": 0.0, "usd_rub": 0.0,
                }
                try:
                    payload["balance"] = self._pool_get(f"/balance/{wallet}")
                except Exception as e:
                    self.q.put(("pool_err", str(e)))
                if payload["balance"]:
                    try:
                        payload["stats"] = self._pool_get(f"/payouts/{wallet}/stats") or {}
                    except Exception:
                        pass
                    try:
                        pj = self._pool_get(f"/payouts/{wallet}") or {}
                        payload["payouts"] = pj.get("results") or []
                    except Exception:
                        pass
                self._fill_market(payload)
                if payload["balance"] or payload["pool_stats"] or payload["price_usd"] > 0:
                    self.q.put(("pool", payload))
            self._pool_wake.wait(BAL_REFRESH)
            self._pool_wake.clear()

    def _apply_pool(self, payload: dict):
        bal = payload.get("balance")
        stats = payload.get("stats") or {}
        payouts = payload.get("payouts") or []
        if isinstance(bal, dict) and bal:
            try:
                total = float(bal.get("total") or 0)
                conf = float(bal.get("confirmed") or 0)
                unconf = float(bal.get("unconfirmed") or 0)
                thr = float(bal.get("threshold") or 1)
                pct = float(bal.get("reached_pct") or 0)
            except Exception:
                total = conf = unconf = pct = None
            if pct is not None:
                self.balance_var.set(f"{self._fmt_prl(total)} PRL")
                self.bal_conf_var.set(f"Подтверждено: {self._fmt_prl(conf)} PRL")
                self.bal_unconf_var.set(f"В созревании: {self._fmt_prl(unconf)} PRL")
                paid = stats.get("paid")
                if paid is not None:
                    self.bal_paid_var.set(f"Выплачено всего: {self._fmt_prl(paid)} PRL")
                if payouts:
                    try:
                        p = payouts[0]
                        amt = float(p.get("received") or p.get("amount") or 0)
                        ts = int(p.get("date") or 0)
                        when = datetime.fromtimestamp(ts).strftime("%d.%m %H:%M") if ts else ""
                        self.bal_last_var.set(f"Последняя выплата: {self._fmt_prl(amt)} PRL" + (f" ({when})" if when else ""))
                    except Exception:
                        pass
                self.bal_pct_var.set(f"До выплаты: {pct:.0f}%  ·  порог {thr:g} PRL  ·  обновление раз в минуту")
                self._bal_pct = max(0.0, min(100.0, pct))
                self._draw_balance_bar()
        # доходность и курс
        ps = payload.get("pool_stats") or {}
        if ps:
            try:
                r = float(ps.get("estimated_profit_day") or 0)
                if r > 0:
                    self._profit_per_hs_day = r
            except Exception:
                pass
        price_usd = float(payload.get("price_usd") or 0)
        usd_rub = float(payload.get("usd_rub") or 0)
        if price_usd > 0:
            self._prl_usd = price_usd
        if usd_rub > 0:
            self._usd_rub = usd_rub
        self._update_income()

    def _update_income(self):
        """Пересчитывает доход в $ и ₽ по текущему хешрейту и данным пула."""
        if not self.inc_usd_vars:
            return
        h = max(0.0, float(getattr(self, "_hashrate", 0.0) or 0.0))
        r = float(getattr(self, "_profit_per_hs_day", 0.0) or 0.0)
        price = float(getattr(self, "_prl_usd", 0.0) or 0.0)
        usd_rub = float(getattr(self, "_usd_rub", 0.0) or 0.0)
        prl_day = h * r

        parts = []
        if price > 0:
            cur = f"Курс PRL: ${price:.4f}"
            if usd_rub > 0:
                cur += f" (≈ {price * usd_rub:.2f} ₽)"
            parts.append(cur)
        if r > 0:
            parts.append(f"оценка пула: {r * 1e14:.3f} PRL/сутки на 100 TH/s")
        if self.running and prl_day > 0:
            parts.append(f"сейчас ≈ {prl_day:.3f} PRL/сутки")
        self.inc_note_var.set("  ·  ".join(parts) if parts else "Нет данных пула — попробую ещё раз через минуту…")

        factors = (("sec", 1.0 / 86400.0), ("min", 1.0 / 1440.0), ("hour", 1.0 / 24.0), ("day", 1.0))
        if not self.running:
            for key, _ in factors:
                self.inc_usd_vars[key].set("—")
                self.inc_rub_vars[key].set("")
            return
        if r <= 0 or price <= 0:
            for key, _ in factors:
                self.inc_usd_vars[key].set("…")
                self.inc_rub_vars[key].set("")
            return
        day_usd = prl_day * price
        for key, f in factors:
            v_usd = day_usd * f
            self.inc_usd_vars[key].set("$" + fmt_money(v_usd))
            self.inc_rub_vars[key].set(("≈ " + fmt_money(v_usd * usd_rub) + " ₽") if usd_rub > 0 else "")

    def _draw_balance_bar(self):
        c = getattr(self, "bal_canvas", None)
        if c is None:
            return
        try:
            w = max(1, c.winfo_width())
            h = max(1, c.winfo_height())
            c.delete("all")
            c.create_rectangle(0, 0, w, h, fill="#2f3340", outline="")
            fw = int(w * self._bal_pct / 100.0)
            if fw > 0:
                c.create_rectangle(0, 0, fw, h, fill=(GREEN if self._bal_pct >= 100 else ACCENT), outline="")
        except Exception:
            pass

    # ---------------- queue / stats ----------------
    def _poll_queue(self):
        try:
            for _ in range(80):
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self._handle_log(payload)
                elif kind == "stats":
                    self._apply_stats(payload)
                elif kind == "mem":
                    self._apply_mem(payload)
                elif kind == "api_fail":
                    self._handle_api_fail(payload[0], payload[1])
                elif kind == "pool":
                    self._apply_pool(payload)
                elif kind == "pool_err":
                    if self.balance_var.get() in ("— PRL", ""):
                        self.bal_pct_var.set("Нет связи с пулом — попробую ещё раз через минуту…")
                elif kind == "exit":
                    self._handle_exit(payload)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)

    def _handle_log(self, line: str):
        low = line.lower()
        if "paused by api" in low:
            self.paused = True
            self.btn_pause.configure(text="Продолжить")
            self._set_status("Пауза", BLUE)
        elif "resumed by api" in low:
            self.paused = False
            self.btn_pause.configure(text="Пауза")
            self._set_status("Работает", GREEN)
        if NOISE_RE.search(line):
            return
        tag = None
        if "share accepted" in low or "accepted" in low:
            tag = "ok"
        elif any(w in low for w in ("error", "failed", "disconnect", "reconnect", "timeout")):
            tag = "err"
        elif line.strip().startswith("===") or "запуск" in low or "остановка" in low:
            tag = "sys"
        self._append_log(line, tag)

    def _apply_mem(self, info):
        if not self.running:
            return
        if not info:
            self.mem_var.set("ПАМЯТЬ GPU: н/д")
            return
        used, total = info
        pct = (used / total * 100.0) if total else 0.0
        self.mem_var.set(f"ПАМЯТЬ GPU: {used:.0f} / {total:.0f} МБ ({pct:.0f}%)")

    def _apply_stats(self, data: dict):
        if not self.running:
            return
        try:
            devs = data.get("devices") or []
            algos = data.get("algos") or []
            if devs:
                d = devs[0]
                p = d.get("power")
                t = d.get("temp")
                tm = d.get("mem_temp")
                fan = d.get("fan")
                cc = d.get("cclk")
                mc = d.get("mclk")
                self.power_var.set(f"{p:.0f} W" if p is not None else "— W")
                if t is not None:
                    self.temp_var.set(f"{t} °C" + (f" / {tm} °C" if tm is not None else ""))
                else:
                    self.temp_var.set("— °C")
                self.fan_var.set(f"{fan} %" if fan is not None else "— %")
                if cc is not None or mc is not None:
                    self.clock_var.set(f"{cc if cc is not None else '—'} / {mc if mc is not None else '—'} МГц")
            if algos:
                a = algos[0]
                self.hash_var.set(fmt_hash(a.get("total_hashrate")))
                acc = a.get("total_accepted_shares") or 0
                rej = a.get("total_rejected_shares") or 0
                inv = a.get("total_invalid_shares") or 0
                self.shares_var.set(f"{acc} / {rej} / {inv}")
                try:
                    self._hashrate = float(a.get("total_hashrate") or 0)
                except Exception:
                    self._hashrate = 0.0
                self._update_income()
                connected = str(a.get("pool_status", "")).startswith("Connect")
                if self.paused:
                    self._set_status("Пауза", BLUE)
                elif connected:
                    self._set_status("Работает", GREEN)
                elif self._status_text in ("Запуск…", "Подключение…"):
                    self._set_status("Подключение…", ACCENT)
        except Exception:
            pass

    def _handle_exit(self, rc: int):
        was_stopping = self.stopping
        self.running = False
        self.paused = False
        self.proc = None
        self.stopping = False
        self.started_at = 0.0
        self._set_buttons(False)
        self._reset_stats()
        self._append_log(f"=== Майнер остановлен (код {rc}) ===", "sys")
        if was_stopping:
            self._set_status("Остановлен", MUTED)
        else:
            self._set_status(f"Остановлен (код {rc})", RED)

    def _tick(self):
        if self.running:
            self._render_status()
        self.root.after(1000, self._tick)

    # ---------------- settings / close ----------------
    def open_settings(self):
        top = tk.Toplevel(self.root)
        top.title("Настройки")
        top.configure(bg=BG)
        top.geometry("640x260")
        top.transient(self.root)
        top.grab_set()

        def field(label, key, row, show=None):
            tk.Label(top, text=label, bg=BG, fg=MUTED, font=(FONT, 9, "bold")).grid(row=row, column=0, sticky="w", padx=16, pady=(14 if row == 0 else 8, 0))
            var = tk.StringVar(value=self.cfg[key])
            ent = tk.Entry(top, textvariable=var, bg=CARD, fg=TEXT, insertbackground=TEXT, relief="flat", font=("Consolas", 10), width=54)
            ent.grid(row=row + 1, column=0, sticky="we", padx=16, pady=(2, 0))
            return var

        w_var = field("Кошелёк Pearl", "wallet", 0)
        p_var = field("Пул", "pool", 2)
        k_var = field("Воркер", "worker", 4)
        top.columnconfigure(0, weight=1)

        def save():
            w = w_var.get().strip()
            p = p_var.get().strip()
            k = k_var.get().strip() or "workername"
            if not w or not p:
                messagebox.showwarning("Настройки", "Кошелёк и пул не могут быть пустыми.", parent=top)
                return
            wallet_changed = w != self.cfg.get("wallet")
            self.cfg["wallet"] = w
            self.cfg["pool"] = p
            self.cfg["worker"] = k
            self._save_cfg()
            self._update_footer()
            self._append_log("=== Настройки сохранены (применятся при следующем запуске) ===", "sys")
            top.destroy()
            if wallet_changed:
                self.balance_var.set("— PRL")
                self.bal_pct_var.set("Загрузка баланса с пула…")
                self._pool_wake.set()

        btns = tk.Frame(top, bg=BG)
        btns.grid(row=6, column=0, sticky="e", padx=16, pady=16)
        tk.Button(btns, text="Отмена", command=top.destroy, bg=CARD, fg=TEXT, relief="flat", bd=0, padx=14, pady=7, font=(FONT, 10), cursor="hand2").pack(side="left")
        tk.Button(btns, text="Сохранить", command=save, bg=ACCENT, fg="#1b1408", relief="flat", bd=0, padx=14, pady=7, font=(FONT, 10, "bold"), cursor="hand2").pack(side="left", padx=(8, 0))

    def on_close(self):
        self._stop.set()
        self._pool_wake.set()
        if self.running and self.proc is not None:
            if not messagebox.askokcancel("Pearl Miner", "Майнер работает. Остановить и выйти?"):
                return
            self.stopping = True
            try:
                req = urllib.request.Request(API + "/exit", data=b"", method="POST")
                urllib.request.urlopen(req, timeout=2).read()
            except Exception:
                pass
            for _ in range(30):
                if self.proc.poll() is not None:
                    break
                time.sleep(0.1)
            if self.proc.poll() is None:
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(self.proc.pid)],
                        creationflags=CREATE_NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                except Exception:
                    pass
        self.root.destroy()


def main():
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    app = MinerApp(root)
    if "--autostart" in sys.argv:
        root.after(800, app.start_mining)
    root.mainloop()


if __name__ == "__main__":
    main()
