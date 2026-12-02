import time
import logging
import ctypes
from ctypes import wintypes
from PyQt6 import QtCore

logger = logging.getLogger("GhostAI.Hotkey")

# Declare Windows native API bindings
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.RegisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL

user32.UnregisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL

user32.PeekMessageW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, wintypes.UINT, wintypes.UINT]
user32.PeekMessageW.restype = wintypes.BOOL

user32.TranslateMessage.argtypes = [ctypes.c_void_p]
user32.TranslateMessage.restype = wintypes.BOOL

user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
user32.DispatchMessageW.restype = ctypes.c_void_p

user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL

kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD

WM_HOTKEY = 0x0312
WM_USER = 0x0400
WM_RELOAD_HOTKEYS = WM_USER + 1

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

SPECIAL_VK_MAP = {
    'space': 0x20,
    'tab': 0x09,
    'enter': 0x0D,
    'return': 0x0D,
    'esc': 0x1B,
    'escape': 0x1B,
    'backspace': 0x08,
    'insert': 0x2D,
    'delete': 0x2E,
    'home': 0x24,
    'end': 0x23,
    'pageup': 0x21,
    'pagedown': 0x22,
    'up': 0x26,
    'down': 0x28,
    'left': 0x25,
    'right': 0x27,
}
for i in range(1, 25):
    SPECIAL_VK_MAP[f'f{i}'] = 0x70 + (i - 1)


def parse_hotkey(hotkey_str: str) -> tuple[int, int]:
    """
    Parses a hotkey string (e.g. 'ctrl+shift+s', 'alt+space', 'f9') into
    Win32 modifiers and virtual key code.
    Returns:
        (modifiers, vk_code) or (0, 0) if invalid.
    """
    if not hotkey_str or not isinstance(hotkey_str, str):
        return 0, 0

    modifiers = MOD_NOREPEAT
    vk_code = 0
    parts = [p.strip().lower() for p in hotkey_str.split('+') if p.strip()]

    for p in parts:
        if p in ('ctrl', 'control'):
            modifiers |= MOD_CONTROL
        elif p == 'alt':
            modifiers |= MOD_ALT
        elif p == 'shift':
            modifiers |= MOD_SHIFT
        elif p in ('win', 'windows'):
            modifiers |= MOD_WIN
        elif p in SPECIAL_VK_MAP:
            vk_code = SPECIAL_VK_MAP[p]
        elif len(p) == 1:
            c = p.upper()
            if 'A' <= c <= 'Z' or '0' <= c <= '9':
                vk_code = ord(c)

    return modifiers, vk_code


class HotkeyWorker(QtCore.QThread):
    """
    Background worker thread running a dedicated Win32 message loop.
    Supports dynamic hotkey configuration, live reload without thread restarts,
    debouncing, and conflict detection with user notifications.
    """
    mic_triggered = QtCore.pyqtSignal()
    stealth_triggered = QtCore.pyqtSignal()
    snip_triggered = QtCore.pyqtSignal()
    toggle_triggered = QtCore.pyqtSignal()
    registration_failed = QtCore.pyqtSignal(str, str)  # (action_name, error_reason)
    status_message = QtCore.pyqtSignal(str)

    def __init__(self, config=None, parent=None):
        super().__init__(parent)
        self._is_running = False
        self._thread_id = None
        self._config = config or {}
        self._registered_ids = set()

    def set_config(self, config: dict):
        """Updates internal config and signals thread to re-register hotkeys."""
        self._config = dict(config)
        if self._thread_id and self._is_running:
            user32.PostThreadMessageW(self._thread_id, WM_RELOAD_HOTKEYS, 0, 0)

    def stop(self):
        """Gracefully shuts down the message pump loop."""
        self._is_running = False

    def _unregister_all(self):
        """Unregisters all currently registered hotkeys on this thread."""
        for hid in list(self._registered_ids):
            user32.UnregisterHotKey(None, hid)
        self._registered_ids.clear()

    def _register_hotkey_entry(self, hid: int, name: str, key_str: str, default_str: str):
        """Safely parses and registers a single hotkey, emitting failure signals on conflict."""
        effective_key = key_str.strip().lower() if key_str else default_str
        mods, vk = parse_hotkey(effective_key)

        if not vk:
            logger.warning(f"[-] Invalid hotkey syntax for '{name}': '{effective_key}'. Falling back to default '{default_str}'")
            effective_key = default_str
            mods, vk = parse_hotkey(default_str)

        success = user32.RegisterHotKey(None, hid, mods, vk)
        if success:
            self._registered_ids.add(hid)
            logger.info(f"[+] Hotkey '{name}' registered successfully as [{effective_key.upper()}] (ID={hid})")
        else:
            err = ctypes.get_last_error()
            if err == 1409:
                reason = f"Shortcut [{effective_key.upper()}] is already in use by another application."
            elif err == 5:
                reason = f"Access denied registering [{effective_key.upper()}] by current system permissions."
            else:
                reason = f"Failed to register shortcut [{effective_key.upper()}] (Win32 Error: {err})."
            logger.warning(f"[-] Hotkey '{name}' registration failed: {reason}")
            self.registration_failed.emit(name, reason)

    def _apply_all_hotkeys(self):
        """Registers all defined application hotkeys."""
        self._unregister_all()

        mic_key = self._config.get("hotkey", "ctrl+shift+s")
        stealth_key = self._config.get("hotkey_stealth", "ctrl+shift+c")
        snip_key = self._config.get("hotkey_snip", "ctrl+shift+x")
        toggle_key = self._config.get("hotkey_toggle", "ctrl+shift+h")

        self._register_hotkey_entry(1, "Voice Assistant", mic_key, "ctrl+shift+s")
        self._register_hotkey_entry(2, "Click-Through / Stealth", stealth_key, "ctrl+shift+c")
        self._register_hotkey_entry(3, "Screen Region Snip", snip_key, "ctrl+shift+x")
        self._register_hotkey_entry(4, "Show/Hide Overlay", toggle_key, "ctrl+shift+h")

    def run(self):
        self._is_running = True
        self._thread_id = kernel32.GetCurrentThreadId()
        logger.info(f"[+] Native Hotkey Thread started with TID: {self._thread_id}")

        self._apply_all_hotkeys()

        last_fire_times = {1: 0.0, 2: 0.0, 3: 0.0, 4: 0.0}
        debounce_interval = 0.5  # 500ms debounce window

        msg = wintypes.MSG()
        while self._is_running:
            # PM_REMOVE = 0x0001
            if user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0x0001):
                if msg.message == WM_HOTKEY:
                    hid = msg.wParam
                    current_time = time.time()
                    if current_time - last_fire_times.get(hid, 0.0) > debounce_interval:
                        last_fire_times[hid] = current_time
                        if hid == 1:
                            self.mic_triggered.emit()
                        elif hid == 2:
                            self.stealth_triggered.emit()
                        elif hid == 3:
                            self.snip_triggered.emit()
                        elif hid == 4:
                            self.toggle_triggered.emit()
                elif msg.message == WM_RELOAD_HOTKEYS:
                    logger.info("[*] Hotkey thread received reload request. Updating shortcuts...")
                    self._apply_all_hotkeys()

                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            else:
                self.msleep(15)  # Lightweight sleep to preserve CPU efficiency

        self._unregister_all()
        logger.info("[+] Native Hotkey Thread stopped and cleaned up.")
