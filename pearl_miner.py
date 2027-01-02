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
import ctypes
from ctypes import wintypes
import tkinter as tk
from tkinter import messagebox
from datetime import datetime
from pathlib import Path

APP_NAME = "Pearl Miner"
APP_VERSION = "1.0.3"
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
    "schedule_enabled": False,
    "schedule_start": "21:00",
    "schedule_end": "06:00",
    "close_to_tray": True,
}

HHMM_RE = re.compile(r"^\s*(\d{1,2})\s*[:.\s]?\s*(\d{2})\s*$")
DAY_MINUTES = 24 * 60


def parse_hhmm(value) -> int | None:
    """'21:00' / '9:30' / '2100' → минут от полуночи; None, если формат неверный."""
    if value is None:
        return None
    m = HHMM_RE.match(str(value))
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None
    return hh * 60 + mm


def fmt_hhmm(minutes: int) -> str:
    minutes %= DAY_MINUTES
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def window_contains(start: int, end: int, now: int) -> bool:
    """Попадает ли время now в окно [start, end). Окно через полночь (21:00–06:00) поддерживается."""
    if start == end:
        return False
    if start < end:
        return start <= now < end
    return now >= start or now < end


def minutes_until(target: int, now: int) -> int:
    """Сколько минут осталось до target (0..1439)."""
    return (target - now) % DAY_MINUTES


def fmt_duration(minutes: int) -> str:
    minutes = int(max(0, minutes))
    h, m = divmod(minutes, 60)
    if h and m:
        return f"{h} ч {m:02d} мин"
    if h:
        return f"{h} ч"
    return f"{m} мин"


def now_minutes() -> int:
    t = datetime.now()
    return t.hour * 60 + t.minute

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
NOISE_RE = re.compile(
    r"TH/s|GH/s|^\s*Total\s|[=\-]{20,}|#\s+Name\s+Hashrate|OneZeroMiner v1\.8\.7"
    r"|Uptime 0d|Failed to protect console|^\s*$"
)
CREATE_NO_WINDOW = 0x08000000

# один экземпляр приложения и скрытое окно трея
SINGLE_MUTEX_NAME = "Local\\PearlMinerGUI_SingleInstance_v1"
ERROR_ALREADY_EXISTS = 183
TRAY_CLASS_NAME = "PearlMinerGUI_TrayWnd_v1"
TRAY_WINDOW_TITLE = "Pearl Miner Tray"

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
    cfg["schedule_enabled"] = bool(cfg.get("schedule_enabled", False))
    cfg["close_to_tray"] = bool(cfg.get("close_to_tray", True))
    _s = parse_hhmm(cfg.get("schedule_start"))
    _e = parse_hhmm(cfg.get("schedule_end"))
    if _s is None or _e is None or _s == _e:
        cfg["schedule_start"], cfg["schedule_end"] = "21:00", "06:00"
    else:
        cfg["schedule_start"], cfg["schedule_end"] = fmt_hhmm(_s), fmt_hhmm(_e)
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


def build_tray_tip(status_text: str, running: bool = False, paused: bool = False,
                   hash_text: str = "", power_text: str = "", temp_text: str = "",
                   limit_pct: int | None = None) -> str:
    """Текст всплывающей подсказки иконки в трее (не длиннее 127 символов)."""
    parts = [f"{APP_NAME} — {status_text or 'Остановлен'}"]
    if running and not paused:
        h = str(hash_text or "").strip()
        if h and not h.startswith("—"):
            parts.append(h)
        p = str(power_text or "").strip()
        if p and not p.startswith("—"):
            parts.append(p)
        t = str(temp_text or "").strip()
        if t and not t.startswith("—"):
            parts.append(t.split("/")[0].strip())
    if limit_pct is not None:
        try:
            parts.append(f"лимит {int(limit_pct)}%")
        except Exception:
            pass
    return " · ".join(parts)[:127]


def acquire_single_instance(mutex_name: str = SINGLE_MUTEX_NAME):
    """Захватывает именованный мьютекс «один экземпляр».

    Возвращает handle (держим до выхода), False — экземпляр уже запущен,
    None — проверить не удалось (тогда просто работаем без блокировки).
    """
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        ctypes.set_last_error(0)
        h = k32.CreateMutexW(None, False, mutex_name)
        err = ctypes.get_last_error()
        if not h:
            return None
        if err == ERROR_ALREADY_EXISTS:
            k32.CloseHandle(h)
            return False
        return h
    except Exception:
        return None


def release_single_instance(handle):
    if not handle:
        return
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.CloseHandle(handle)
    except Exception:
        pass


def signal_existing_instance(timeout: float = 3.0) -> bool:
    """Просит уже запущенный экземпляр показать окно (если он ещё поднимается — ждём до timeout)."""
    try:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u32.FindWindowW.restype = wintypes.HWND
        u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u32.PostMessageW.restype = wintypes.BOOL
        deadline = time.time() + timeout
        while True:
            hwnd = u32.FindWindowW(TRAY_CLASS_NAME, None)
            if hwnd:
                u32.PostMessageW(hwnd, TrayIcon.WM_TRAY_WAKE, 0, 0)
                return True
            if time.time() >= deadline:
                return False
            time.sleep(0.1)
    except Exception:
        return False


# ---------------- системный трей Windows (Win32 через ctypes) ----------------
class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", _GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


_LRESULT = ctypes.c_ssize_t
_WNDPROC = ctypes.WINFUNCTYPE(_LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


NIM_ADD, NIM_MODIFY, NIM_DELETE = 0x0, 0x1, 0x2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
NIIF_INFO = 0x1
WM_NULL, WM_DESTROY, WM_CLOSE, WM_TIMER = 0x0000, 0x0002, 0x0010, 0x0113
WM_LBUTTONUP, WM_LBUTTONDBLCLK, WM_RBUTTONUP, WM_CONTEXTMENU = 0x0202, 0x0203, 0x0205, 0x007B
WM_APP = 0x8000
MF_GRAYED = 0x1
MF_SEPARATOR = 0x800
TPM_RETURNCMD, TPM_NONOTIFY, TPM_RIGHTBUTTON = 0x100, 0x80, 0x2


class TrayIcon:
    """Иконка в системном трее: всплывающая подсказка, клики, контекстное меню.

    Работает в отдельном потоке со своим циклом сообщений Windows: скрытое окно принимает
    сообщения трея и меню, действия пользователя кладутся в общую очередь приложения
    (kind="wake" / kind="tray"), а подсказка и состояние меню обновляются из главного потока
    через set_state().
    """

    WM_TRAYICON = WM_APP + 1
    WM_TRAY_WAKE = WM_APP + 2
    WM_TRAY_REFRESH = WM_APP + 3
    WM_TRAY_MENU = WM_APP + 4
    TIMER_ID = 1
    TIMER_MS = 500
    CMD_OPEN, CMD_START, CMD_PAUSE, CMD_STOP, CMD_EXIT = 1001, 1002, 1003, 1004, 1005

    def __init__(self, events: "queue.Queue[tuple]", icon_path: Path | None = None, add_icon: bool = True):
        self._events = events
        self._icon_path = icon_path
        self._add_icon_enabled = bool(add_icon)
        self._lock = threading.Lock()
        self._tip = APP_NAME
        self._state = {"running": False, "paused": False, "waiting": False, "stopping": False}
        self._tip_dirty = False
        self._balloon_req = None
        self._thread = None
        self._hwnd = None
        self._ready = threading.Event()
        self._ok = False
        self._icon_added = False
        self._hicon = None
        self._icon_owned = False
        self._wndproc = None
        self._hinst = None
        self._taskbar_created = 0
        self._u32 = None
        self._shell = None
        self._k32 = None

    # --- вызывается из главного потока ---
    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="PearlMinerTray", daemon=True)
        self._thread.start()

    def available(self) -> bool:
        if not self._ready.is_set():
            self._ready.wait(1.5)
        return bool(self._ok)

    def set_state(self, tip: str, state: dict | None = None):
        with self._lock:
            tip = (tip or APP_NAME)[:127]
            if tip != self._tip:
                self._tip = tip
                self._tip_dirty = True
            if state:
                self._state = dict(state)

    def balloon(self, title: str, text: str):
        with self._lock:
            self._balloon_req = ((title or APP_NAME)[:63], (text or "")[:255])
        self._post(self.WM_TRAY_REFRESH)

    def stop(self):
        self._post(WM_CLOSE)
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)

    def _post(self, msg: int):
        hwnd = self._hwnd
        if hwnd and self._u32 is not None:
            try:
                self._u32.PostMessageW(hwnd, msg, 0, 0)
            except Exception:
                pass

    # --- поток трея ---
    def _setup_api(self):
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        shell = ctypes.WinDLL("shell32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._u32, self._shell, self._k32 = u32, shell, k32
        u32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        u32.RegisterClassExW.restype = wintypes.ATOM
        u32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]
        u32.CreateWindowExW.restype = wintypes.HWND
        u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u32.DefWindowProcW.restype = _LRESULT
        u32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        u32.GetMessageW.restype = wintypes.BOOL
        u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.TranslateMessage.restype = wintypes.BOOL
        u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.DispatchMessageW.restype = _LRESULT
        u32.PostQuitMessage.argtypes = [ctypes.c_int]
        u32.PostQuitMessage.restype = None
        u32.DestroyWindow.argtypes = [wintypes.HWND]
        u32.DestroyWindow.restype = wintypes.BOOL
        u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u32.PostMessageW.restype = wintypes.BOOL
        u32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        u32.RegisterWindowMessageW.restype = wintypes.UINT
        u32.LoadImageW.argtypes = [
            wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        u32.LoadImageW.restype = wintypes.HANDLE
        u32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
        u32.LoadIconW.restype = wintypes.HICON
        u32.DestroyIcon.argtypes = [wintypes.HICON]
        u32.DestroyIcon.restype = wintypes.BOOL
        u32.GetSystemMetrics.argtypes = [ctypes.c_int]
        u32.GetSystemMetrics.restype = ctypes.c_int
        u32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, wintypes.LPVOID]
        u32.SetTimer.restype = ctypes.c_size_t
        u32.CreatePopupMenu.argtypes = []
        u32.CreatePopupMenu.restype = wintypes.HMENU
        u32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
        u32.AppendMenuW.restype = wintypes.BOOL
        u32.SetMenuDefaultItem.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
        u32.SetMenuDefaultItem.restype = wintypes.BOOL
        u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u32.GetCursorPos.restype = wintypes.BOOL
        u32.SetForegroundWindow.argtypes = [wintypes.HWND]
        u32.SetForegroundWindow.restype = wintypes.BOOL
        u32.TrackPopupMenu.argtypes = [
            wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, ctypes.POINTER(wintypes.POINT),
        ]
        u32.TrackPopupMenu.restype = ctypes.c_int
        u32.DestroyMenu.argtypes = [wintypes.HMENU]
        u32.DestroyMenu.restype = wintypes.BOOL
        shell.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(_NOTIFYICONDATAW)]
        shell.Shell_NotifyIconW.restype = wintypes.BOOL
        k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k32.GetModuleHandleW.restype = wintypes.HANDLE

    def _load_icon(self):
        path = self._icon_path
        if path is not None:
            try:
                if Path(path).exists():
                    cx = self._u32.GetSystemMetrics(49) or 16   # SM_CXSMICON
                    cy = self._u32.GetSystemMetrics(50) or 16   # SM_CYSMICON
                    h = self._u32.LoadImageW(self._hinst, str(path), 1, cx, cy, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
                    if h:
                        return h, True
            except Exception:
                pass
        try:
            h = self._u32.LoadIconW(None, ctypes.cast(ctypes.c_void_p(32512), wintypes.LPCWSTR))  # IDI_APPLICATION
            if h:
                return h, False
        except Exception:
            pass
        return None, False

    def _create_window(self):
        self._setup_api()
        self._hinst = self._k32.GetModuleHandleW(None)
        self._wndproc = _WNDPROC(self._window_proc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.style = 0
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = self._hinst
        wc.lpszClassName = TRAY_CLASS_NAME
        self._u32.RegisterClassExW(ctypes.byref(wc))  # 0, если класс уже зарегистрирован в процессе — не ошибка
        hwnd = self._u32.CreateWindowExW(
            0, TRAY_CLASS_NAME, TRAY_WINDOW_TITLE, 0, 0, 0, 0, 0, None, None, self._hinst, None,
        )
        if not hwnd:
            raise OSError(f"CreateWindowExW failed: {ctypes.get_last_error()}")
        self._hwnd = hwnd
        self._taskbar_created = int(self._u32.RegisterWindowMessageW("TaskbarCreated") or 0)
        self._u32.SetTimer(hwnd, self.TIMER_ID, self.TIMER_MS, None)
        self._hicon, self._icon_owned = self._load_icon()

    def _run(self):
        try:
            self._create_window()
            if self._add_icon_enabled:
                self._icon_added = self._add_icon()
            self._ok = bool(self._icon_added or not self._add_icon_enabled)
            self._ready.set()
            if not self._ok:
                return
            with self._lock:
                self._tip_dirty = True
            self._apply_refresh()
            msg = wintypes.MSG()
            while True:
                r = self._u32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r <= 0:
                    break
                self._u32.TranslateMessage(ctypes.byref(msg))
                self._u32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            self._ready.set()
        finally:
            self._cleanup()

    def _cleanup(self):
        try:
            self._remove_icon()
        except Exception:
            pass
        try:
            if self._hicon and self._icon_owned and self._u32 is not None:
                self._u32.DestroyIcon(self._hicon)
        except Exception:
            pass
        self._hicon = None
        self._hwnd = None
        self._icon_added = False
        if not self._ready.is_set():
            self._ok = False
            self._ready.set()

    def _new_nid(self) -> _NOTIFYICONDATAW:
        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        return nid

    def _add_icon(self) -> bool:
        if not self._hwnd or not self._hicon:
            return False
        nid = self._new_nid()
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = self.WM_TRAYICON
        nid.hIcon = self._hicon
        with self._lock:
            tip = self._tip
            self._tip_dirty = False
        nid.szTip = tip[:127]
        ok = bool(self._shell.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
        self._icon_added = ok
        return ok

    def _remove_icon(self):
        if self._icon_added and self._hwnd and self._shell is not None:
            nid = self._new_nid()
            self._shell.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            self._icon_added = False

    def _apply_refresh(self):
        if not self._icon_added or not self._hwnd:
            with self._lock:
                self._balloon_req = None
            return
        with self._lock:
            tip_dirty = self._tip_dirty
            tip = self._tip
            balloon_req = self._balloon_req
            self._tip_dirty = False
            self._balloon_req = None
        if tip_dirty:
            nid = self._new_nid()
            nid.uFlags = NIF_TIP
            nid.szTip = tip[:127]
            self._shell.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
        if balloon_req:
            title, text = balloon_req
            nid = self._new_nid()
            nid.uFlags = NIF_INFO
            nid.szInfoTitle = title
            nid.szInfo = text
            nid.dwInfoFlags = NIIF_INFO
            self._shell.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _show_menu(self, hwnd):
        with self._lock:
            st = dict(self._state)
        running = bool(st.get("running"))
        paused = bool(st.get("paused"))
        waiting = bool(st.get("waiting"))
        stopping = bool(st.get("stopping"))
        u32 = self._u32
        menu = u32.CreatePopupMenu()
        if not menu:
            return
        cmd = 0
        try:
            u32.AppendMenuW(menu, 0, self.CMD_OPEN, "Открыть Pearl Miner")
            u32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            u32.AppendMenuW(
                menu, 0 if (not running and not waiting and not stopping) else MF_GRAYED,
                self.CMD_START, "Запустить майнинг",
            )
            u32.AppendMenuW(
                menu, 0 if (running and not stopping) else MF_GRAYED,
                self.CMD_PAUSE, "Продолжить" if paused else "Пауза",
            )
            u32.AppendMenuW(
                menu, 0 if ((running and not stopping) or waiting) else MF_GRAYED,
                self.CMD_STOP, "Остановить майнинг",
            )
            u32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            u32.AppendMenuW(menu, 0, self.CMD_EXIT, "Выход")
            u32.SetMenuDefaultItem(menu, self.CMD_OPEN, 0)
            pt = wintypes.POINT()
            u32.GetCursorPos(ctypes.byref(pt))
            u32.SetForegroundWindow(hwnd)
            cmd = int(u32.TrackPopupMenu(
                menu, TPM_RETURNCMD | TPM_NONOTIFY | TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd, None,
            ))
            u32.PostMessageW(hwnd, WM_NULL, 0, 0)
        finally:
            u32.DestroyMenu(menu)
        action = {
            self.CMD_OPEN: "open",
            self.CMD_START: "start",
            self.CMD_PAUSE: "pause",
            self.CMD_STOP: "stop",
            self.CMD_EXIT: "exit",
        }.get(cmd)
        if action:
            self._events.put(("tray", action))

    def _window_proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == self.WM_TRAYICON:
                ev = int(lparam) & 0xFFFF
                if ev in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self._events.put(("wake", None))
                elif ev in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._u32.PostMessageW(hwnd, self.WM_TRAY_MENU, 0, 0)
                return 0
            if msg == self.WM_TRAY_MENU:
                self._show_menu(hwnd)
                return 0
            if msg == self.WM_TRAY_WAKE:
                self._events.put(("wake", None))
                return 0
            if msg in (self.WM_TRAY_REFRESH, WM_TIMER):
                self._apply_refresh()
                return 0
            if self._taskbar_created and msg == self._taskbar_created:
                self._add_icon()
                return 0
            if msg == WM_CLOSE:
                self._u32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                self._remove_icon()
                self._u32.PostQuitMessage(0)
                return 0
        except Exception:
            pass
        return self._u32.DefWindowProcW(hwnd, msg, wparam, lparam)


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
        self.sched_enabled_var = tk.BooleanVar(value=bool(self.cfg.get("schedule_enabled")))
        self.sched_start_var = tk.StringVar(value=self.cfg.get("schedule_start", "21:00"))
        self.sched_end_var = tk.StringVar(value=self.cfg.get("schedule_end", "06:00"))
        self.sched_state_var = tk.StringVar(value="")
        self.sched_hint_var = tk.StringVar(value="")
        self._sched_armed = False          # расписание взведено (после ручной остановки снимается)
        self._sched_inside_prev = None     # было ли окно активно на прошлой проверке (для перехода «открылось»)
        self._sched_auto_stop = False      # остановка инициирована расписанием, а не кнопкой
        self._sched_commit_busy = False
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
        self._tray = None
        self._tray_hint_shown = False
        self._hidden_in_tray = False
        self._quitting = False

        root.title(APP_NAME)
        root.geometry(self._initial_geometry(720, 1000))
        root.minsize(680, 940)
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
        self._update_schedule_hint()
        try:
            self._tray = TrayIcon(self.q, ASSETS_DIR / "logo.ico")
            self._tray.start()
        except Exception:
            self._tray = None
        self._update_tray_tip()
        root.after(100, self._poll_queue)
        root.after(600, self._boot)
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
        outer.pack(fill="both", expand=True, padx=18, pady=8)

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
            text=("10% — минимум видеопамяти (~1–1,5 ГБ из 16 ГБ). Ядра GPU лимит памяти не ограничивает: на время "
                  "игры надёжнее «Пауза». Лимит применяется при следующем запуске майнера."),
        ).pack(anchor="w", pady=(6, 0))

        # schedule card
        sched = tk.Frame(outer, bg=CARD, padx=14, pady=8)
        sched.pack(fill="x", pady=(10, 0))
        sch_top = tk.Frame(sched, bg=CARD)
        sch_top.pack(fill="x")
        tk.Checkbutton(
            sch_top, text="ПО РАСПИСАНИЮ", variable=self.sched_enabled_var, command=self._on_schedule_toggle,
            bg=CARD, fg=TEXT, selectcolor=CARD_HI, activebackground=CARD, activeforeground=TEXT,
            font=(FONT, 8, "bold"), bd=0, highlightthickness=0, cursor="hand2",
        ).pack(side="left")
        self.sched_state_lbl = tk.Label(
            sch_top, textvariable=self.sched_state_var, bg=CARD, fg=MUTED, font=(FONT, 9, "bold"),
        )
        self.sched_state_lbl.pack(side="right")
        sch_row = tk.Frame(sched, bg=CARD)
        sch_row.pack(fill="x", pady=(6, 0))
        tk.Label(sch_row, text="Работать с", bg=CARD, fg=MUTED, font=(FONT, 9)).pack(side="left")
        entry_style = dict(
            width=6, justify="center", bg=CARD_HI, fg=TEXT, insertbackground=TEXT, relief="flat",
            font=("Consolas", 11, "bold"), bd=0, highlightthickness=1, highlightbackground=CARD_HI, highlightcolor=ACCENT,
        )
        self.sched_start_entry = tk.Entry(sch_row, textvariable=self.sched_start_var, **entry_style)
        self.sched_start_entry.pack(side="left", padx=(8, 8), ipady=3)
        tk.Label(sch_row, text="до", bg=CARD, fg=MUTED, font=(FONT, 9)).pack(side="left")
        self.sched_end_entry = tk.Entry(sch_row, textvariable=self.sched_end_var, **entry_style)
        self.sched_end_entry.pack(side="left", padx=(8, 0), ipady=3)
        tk.Label(
            sch_row, text="(ЧЧ:ММ, окно может переходить через полночь)", bg=CARD, fg=MUTED, font=(FONT, 8),
        ).pack(side="left", padx=(10, 0))
        for ent in (self.sched_start_entry, self.sched_end_entry):
            ent.bind("<FocusOut>", lambda e: self._commit_schedule_times(False))
            ent.bind("<Return>", lambda e: self._commit_schedule_times(True))
        tk.Label(
            sched, textvariable=self.sched_hint_var, bg=CARD, fg=MUTED, font=(FONT, 8),
            anchor="w", justify="left", wraplength=650,
        ).pack(fill="x", pady=(5, 0))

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
        tk.Label(outer, text="ЛОГ", bg=BG, fg=MUTED, font=(FONT, 8, "bold")).pack(anchor="w", pady=(6, 3))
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
        tk.Label(outer, textvariable=self.footer_var, bg=BG, fg=MUTED, font=(FONT, 8), anchor="w").pack(fill="x", pady=(6, 0))

    # ---------------- helpers ----------------
    def _update_footer(self):
        self.footer_var.set(f"Кошелёк: {short_wallet(self.cfg['wallet'])}   ·   Пул: {self.cfg['pool']}   ·   воркер: {self.cfg['worker']}")

    def _save_cfg(self):
        try:
            data = dict(self.cfg)
            data["percent"] = int(self.percent_var.get())
            data["schedule_enabled"] = bool(self.sched_enabled_var.get())
            s, e = self._sched_times()
            if s is not None:
                data["schedule_start"] = fmt_hhmm(s)
                data["schedule_end"] = fmt_hhmm(e)
            else:
                data["schedule_start"] = self.cfg.get("schedule_start", "21:00")
                data["schedule_end"] = self.cfg.get("schedule_end", "06:00")
            CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _on_percent_change(self):
        self.cfg["percent"] = int(self.percent_var.get())
        self._save_cfg()
        self._update_tray_tip()

    # ---------------- расписание работы ----------------
    def _schedule_enabled(self) -> bool:
        return bool(self.sched_enabled_var.get())

    def _sched_times(self):
        s = parse_hhmm(self.sched_start_var.get())
        e = parse_hhmm(self.sched_end_var.get())
        if s is None or e is None or s == e:
            return None, None
        return s, e

    def _sched_inside_now(self) -> bool:
        s, e = self._sched_times()
        if s is None:
            return False
        return window_contains(s, e, now_minutes())

    def _is_waiting(self) -> bool:
        """Расписание включено и взведено, но сейчас вне окна — ждём начала."""
        if not (self._schedule_enabled() and self._sched_armed and not self.running and not self.stopping):
            return False
        s, e = self._sched_times()
        if s is None:
            return False
        return not window_contains(s, e, now_minutes())

    def _show_waiting_status(self):
        s, _ = self._sched_times()
        self._set_status(f"Ждём {fmt_hhmm(s)}" if s is not None else "Ждём окно", ACCENT)

    def _commit_schedule_times(self, show_error: bool = False) -> bool:
        if self._sched_commit_busy:
            return False
        self._sched_commit_busy = True
        try:
            s = parse_hhmm(self.sched_start_var.get())
            e = parse_hhmm(self.sched_end_var.get())
            if s is None or e is None or s == e:
                if show_error:
                    messagebox.showwarning(
                        "Расписание",
                        "Время указывается в формате ЧЧ:ММ, например 21:00 и 06:00.\n"
                        "Начало и конец не должны совпадать.",
                        parent=self.root,
                    )
                self.sched_start_var.set(self.cfg.get("schedule_start", "21:00"))
                self.sched_end_var.set(self.cfg.get("schedule_end", "06:00"))
                self._update_schedule_hint()
                return False
            ns, ne = fmt_hhmm(s), fmt_hhmm(e)
            changed = ns != self.cfg.get("schedule_start") or ne != self.cfg.get("schedule_end")
            self.sched_start_var.set(ns)
            self.sched_end_var.set(ne)
            if changed:
                self.cfg["schedule_start"] = ns
                self.cfg["schedule_end"] = ne
                self._save_cfg()
                self._append_log(f"=== Расписание: окно {ns}–{ne} ===", "sys")
                if self._schedule_enabled() and self._sched_armed:
                    # пересчитать окно сразу: если сейчас внутри — запустить, если снаружи — остановить
                    inside = window_contains(s, e, now_minutes())
                    self._sched_inside_prev = not inside
                    self._schedule_tick()
            self._update_schedule_hint()
            return True
        finally:
            self._sched_commit_busy = False

    def _on_schedule_toggle(self):
        if self.sched_enabled_var.get():
            s, e = self._sched_times()
            if s is None:
                messagebox.showwarning(
                    "Расписание",
                    "Сначала укажите время в формате ЧЧ:ММ, например 21:00 и 06:00.\n"
                    "Начало и конец не должны совпадать.",
                    parent=self.root,
                )
                self.sched_enabled_var.set(False)
                self._save_cfg()
                self._update_schedule_hint()
                return
            self.cfg["schedule_enabled"] = True
            self._save_cfg()
            self._sched_armed = True
            self._append_log(f"=== Расписание включено: {fmt_hhmm(s)}–{fmt_hhmm(e)} ===", "sys")
            inside = window_contains(s, e, now_minutes())
            self._sched_inside_prev = not inside
            self._schedule_tick()
        else:
            was_waiting = self._is_waiting()
            self.cfg["schedule_enabled"] = False
            self._sched_armed = False
            self._sched_auto_stop = False
            self._save_cfg()
            self._append_log("=== Расписание выключено ===", "sys")
            if was_waiting and not self.running and not self.stopping:
                self._set_status("Остановлен", MUTED)
            self._set_buttons(self.running)
            self._update_schedule_hint()

    def _schedule_tick(self):
        s, e = self._sched_times()
        if s is None:
            self._sched_inside_prev = None
            self._update_schedule_hint(False)
            return
        inside = window_contains(s, e, now_minutes())
        prev = self._sched_inside_prev
        self._sched_inside_prev = inside
        if self._schedule_enabled() and self._sched_armed:
            if inside and prev is False and not self.running and not self.stopping:
                self._append_log("=== Расписание: окно началось — запускаем майнер ===", "sys")
                self.start_mining()
            elif not inside and self.running and not self.stopping:
                self._append_log("=== Расписание: окно закончилось — останавливаем майнер ===", "sys")
                self._sched_auto_stop = True
                self.stop_mining(schedule=True)
            if self._is_waiting():
                st = f"Ждём {fmt_hhmm(s)}"
                if self._status_text != st or self._status_color != ACCENT:
                    self._set_status(st, ACCENT)
                self._set_buttons(False)
        self._update_schedule_hint(inside)

    def _update_schedule_hint(self, inside=None):
        s, e = self._sched_times()
        if s is None:
            self.sched_state_var.set("НЕВЕРНОЕ ВРЕМЯ")
            self.sched_state_lbl.configure(fg=RED)
            self.sched_hint_var.set("Время в формате ЧЧ:ММ, например 21:00 и 06:00 (начало и конец не должны совпадать).")
            return
        now_m = now_minutes()
        if inside is None:
            inside = window_contains(s, e, now_m)
        win = f"{fmt_hhmm(s)}–{fmt_hhmm(e)}"
        if not self._schedule_enabled():
            state, color = "ВЫКЛЮЧЕНО", MUTED
            hint = f"Окно {win}. Включите галочку — майнер сам запустится в начале окна и остановится в конце."
        elif self.stopping:
            state, color = "ОСТАНОВКА…", ACCENT
            hint = f"Окно {win} · останавливаем майнер…"
        elif self.running:
            left = fmt_duration(minutes_until(e, now_m))
            if self.paused:
                state, color = "ПАУЗА", BLUE
                hint = f"Окно {win} · пауза вручную · до остановки {left}"
            else:
                state, color = "В ОКНЕ", GREEN
                hint = f"Окно {win} · до остановки по расписанию {left}"
        elif self._sched_armed:
            if inside:
                state, color = "НЕ ЗАПУЩЕН", RED
                hint = f"Окно {win} · майнер не запущен — нажмите «Запустить»"
            else:
                state, color = f"ЖДЁМ {fmt_hhmm(s)}", ACCENT
                hint = f"Окно {win} · до запуска {fmt_duration(minutes_until(s, now_m))} · майнер остановлен"
        else:
            state, color = "ОСТАНОВЛЕНО", MUTED
            hint = f"Окно {win} · остановлено вручную — «Запустить», чтобы снова ждать окно"
        self.sched_state_var.set(state)
        self.sched_state_lbl.configure(fg=color)
        self.sched_hint_var.set(hint)

    def _boot(self):
        """Старт приложения: если расписание включено — взводим и сразу запускаем/ждём окно."""
        if not self._schedule_enabled():
            return
        s, e = self._sched_times()
        if s is None:
            self._update_schedule_hint()
            return
        self._sched_armed = True
        inside = window_contains(s, e, now_minutes())
        self._sched_inside_prev = inside
        if inside:
            self._append_log("=== Расписание: окно активно — запускаем майнер ===", "sys")
            self.start_mining()
        else:
            self._schedule_tick()

    def _set_status(self, text: str, color: str):
        self._status_text = text
        self._status_color = color
        self._render_status()
        self._update_tray_tip()

    def _render_status(self):
        txt = f"● {self._status_text}"
        if self.running and self.started_at and self._status_text in ("Работает", "Пауза"):
            el = int(time.time() - self.started_at)
            txt += f" · {el // 3600:02d}:{(el % 3600) // 60:02d}:{el % 60:02d}"
        self.status_lbl.configure(text=txt, fg=self._status_color)

    def _set_buttons(self, running: bool):
        waiting = (not running) and self._is_waiting()
        if running:
            self.btn_start.configure(state="disabled")
            self.btn_pause.configure(state="normal")
            self.btn_stop.configure(state="normal")
        elif waiting:
            self.btn_start.configure(state="disabled")
            self.btn_pause.configure(state="disabled", text="Пауза")
            self.btn_stop.configure(state="normal")
        else:
            self.btn_start.configure(state="normal")
            self.btn_pause.configure(state="disabled", text="Пауза")
            self.btn_stop.configure(state="disabled")
        for rb in self.radio_buttons:
            rb.configure(state="disabled" if (running or waiting) else "normal")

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
        if self.running or self.stopping:
            return
        if self._schedule_enabled():
            s, e = self._sched_times()
            if s is None:
                self._show_window()
                messagebox.showwarning(
                    "Расписание",
                    "Исправьте время расписания: формат ЧЧ:ММ, например 21:00 и 06:00.\n"
                    "Начало и конец не должны совпадать.",
                )
                return
            if not window_contains(s, e, now_minutes()):
                # вне окна расписания: не запускаем майнер, а взводим ожидание
                if not self._is_waiting():
                    self._sched_armed = True
                    self._sched_inside_prev = False
                    self._append_log(f"=== Расписание: ждём {fmt_hhmm(s)} ===", "sys")
                    self._show_waiting_status()
                    self._set_buttons(False)
                    self._update_schedule_hint(False)
                return
            self._sched_armed = True
            self._sched_inside_prev = True
        if not MINER_EXE.exists():
            self._show_window()
            messagebox.showerror("Pearl Miner", f"Не найден майнер:\n{MINER_EXE}")
            return
        if self._miner_already_running():
            self._show_window()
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
            self._show_window()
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

    def stop_mining(self, schedule: bool = False):
        if not schedule:
            # ручная остановка снимает расписание с взвода (ждём следующего «Запустить»)
            self._sched_armed = False
            self._sched_auto_stop = False
        if self.stopping:
            return
        proc = self.proc
        if not self.running or proc is None:
            self._set_buttons(False)
            if not schedule:
                self._set_status("Остановлен", MUTED)
                self._update_schedule_hint(False)
            return
        self.stopping = True
        self._update_tray_tip()
        self._append_log("=== Остановка по расписанию… ===" if schedule else "=== Остановка… ===", "sys")
        if schedule:
            self._update_schedule_hint()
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
        if self._quitting:
            return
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
                elif kind == "wake":
                    self._show_window()
                elif kind == "tray":
                    self._handle_tray_action(payload)
                if self._quitting:
                    return
        except queue.Empty:
            pass
        except tk.TclError:
            return
        if not self._quitting:
            try:
                self.root.after(100, self._poll_queue)
            except tk.TclError:
                pass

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
        self._sched_auto_stop = False
        self._set_buttons(False)
        self._reset_stats()
        self._append_log(f"=== Майнер остановлен (код {rc}) ===", "sys")
        if self._is_waiting():
            self._show_waiting_status()
        elif was_stopping:
            self._set_status("Остановлен", MUTED)
        else:
            self._set_status(f"Остановлен (код {rc})", RED)
        self._update_schedule_hint()

    def _tick(self):
        self._schedule_tick()
        if self.running:
            self._render_status()
        self._update_tray_tip()
        self.root.after(1000, self._tick)

    # ---------------- трей / окно / выход ----------------
    def _update_tray_tip(self):
        tray = getattr(self, "_tray", None)
        if tray is None:
            return
        try:
            pct = int(self.percent_var.get())
        except Exception:
            pct = int(self.cfg.get("percent", 10))
        tip = build_tray_tip(
            self._status_text, running=self.running, paused=self.paused,
            hash_text=self.hash_var.get(), power_text=self.power_var.get(),
            temp_text=self.temp_var.get(), limit_pct=pct,
        )
        state = {
            "running": bool(self.running and not self.stopping),
            "paused": bool(self.paused),
            "waiting": bool(self._is_waiting()),
            "stopping": bool(self.stopping),
        }
        try:
            tray.set_state(tip, state)
        except Exception:
            pass

    def _show_window(self):
        try:
            self.root.deiconify()
            self.root.state("normal")
            self.root.lift()
            try:
                self.root.attributes("-topmost", True)
                self.root.after(150, lambda: self.root.attributes("-topmost", False))
            except Exception:
                pass
            self.root.focus_force()
        except Exception:
            pass
        self._hidden_in_tray = False

    def hide_to_tray(self, silent: bool = False):
        """Прячет окно в трей; майнер и расписание продолжают работать.

        silent=True — старт свёрнутым (--minimized/--autostart): без шарика-подсказки;
        если трей недоступен, окно просто остаётся на экране.
        """
        tray = getattr(self, "_tray", None)
        if tray is None or not tray.available():
            if silent:
                return
            self._quit_app(ask=True)
            return
        try:
            self.root.withdraw()
        except Exception:
            return
        self._hidden_in_tray = True
        if silent:
            self._append_log("=== Запуск свёрнутым в трей ===", "sys")
            return
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            try:
                tray.balloon(
                    APP_NAME,
                    "Свёрнуто в трей — майнер продолжает работать. Клик по иконке откроет окно, правый клик — меню.",
                )
            except Exception:
                pass
        self._append_log("=== Окно свёрнуто в трей ===", "sys")

    def _handle_tray_action(self, action: str):
        if action == "open":
            self._show_window()
        elif action == "start":
            self.start_mining()
        elif action == "pause":
            if self.running and not self.stopping:
                self.toggle_pause()
        elif action == "stop":
            if self.running or self._is_waiting():
                self.stop_mining()
        elif action == "exit":
            self._quit_app(ask=True)

    def _stop_tray(self):
        tray = getattr(self, "_tray", None)
        self._tray = None
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass

    # ---------------- settings / close ----------------
    def open_settings(self):
        top = tk.Toplevel(self.root)
        top.title("Настройки")
        top.configure(bg=BG)
        top.geometry("640x330")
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
        tray_var = tk.BooleanVar(value=bool(self.cfg.get("close_to_tray", True)))
        tk.Checkbutton(
            top, text="Закрывать окно (×) в трей — майнер продолжает работать; выход — через меню иконки в трее",
            variable=tray_var, bg=BG, fg=TEXT, selectcolor=CARD, activebackground=BG, activeforeground=TEXT,
            font=(FONT, 9), bd=0, highlightthickness=0, cursor="hand2", anchor="w",
        ).grid(row=6, column=0, sticky="w", padx=16, pady=(16, 0))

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
            self.cfg["close_to_tray"] = bool(tray_var.get())
            self._save_cfg()
            self._update_footer()
            self._append_log("=== Настройки сохранены (применятся при следующем запуске) ===", "sys")
            top.destroy()
            if wallet_changed:
                self.balance_var.set("— PRL")
                self.bal_pct_var.set("Загрузка баланса с пула…")
                self._pool_wake.set()

        btns = tk.Frame(top, bg=BG)
        btns.grid(row=7, column=0, sticky="e", padx=16, pady=16)
        tk.Button(btns, text="Отмена", command=top.destroy, bg=CARD, fg=TEXT, relief="flat", bd=0, padx=14, pady=7, font=(FONT, 10), cursor="hand2").pack(side="left")
        tk.Button(btns, text="Сохранить", command=save, bg=ACCENT, fg="#1b1408", relief="flat", bd=0, padx=14, pady=7, font=(FONT, 10, "bold"), cursor="hand2").pack(side="left", padx=(8, 0))

    def _quit_app(self, ask: bool = True):
        """Полный выход из программы: при работающем майнере — с подтверждением и остановкой."""
        if self.running and self.proc is not None and ask:
            self._show_window()
            if not messagebox.askokcancel("Pearl Miner", "Майнер работает. Остановить и выйти?"):
                return
        self._quitting = True
        if self.running and self.proc is not None:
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
        self._stop.set()
        self._pool_wake.set()
        self._stop_tray()
        try:
            self.root.destroy()
        except Exception:
            pass

    def on_close(self):
        if bool(self.cfg.get("close_to_tray", True)):
            self.hide_to_tray()
        else:
            self._quit_app(ask=True)


def main():
    try:
        if sys.platform == "win32":
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    lock = acquire_single_instance()
    if lock is False:
        # уже запущено — показываем окно существующего экземпляра и выходим
        signal_existing_instance()
        return
    try:
        root = tk.Tk()
        app = MinerApp(root)
        if "--minimized" in sys.argv or "--autostart" in sys.argv:
            app.hide_to_tray(silent=True)
        if "--autostart" in sys.argv:
            root.after(800, app.start_mining)
        root.mainloop()
    finally:
        release_single_instance(lock)


if __name__ == "__main__":
    main()
