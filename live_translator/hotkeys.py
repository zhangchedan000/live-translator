"""全局快捷键：软件窗口不在最前面（比如正在操作 OBS）时按键也有效。只在 Windows 上可用。"""

from __future__ import annotations

import sys

from PySide6.QtCore import QAbstractNativeEventFilter

KEYS = ["F6", "F7", "F8", "F9", "F10", "F11", "F12"]
_VK_F1 = 0x70
_WM_HOTKEY = 0x0312
_MOD_NOREPEAT = 0x4000

SUPPORTED = sys.platform == "win32"


def virtual_key(name: str) -> int | None:
    name = (name or "").upper()
    if name in KEYS:
        return _VK_F1 + int(name[1:]) - 1
    return None


class GlobalHotkey(QAbstractNativeEventFilter):
    """注册一个系统级快捷键，按下时调用 callback。

    用法：hotkey = GlobalHotkey(app, callback); ok = hotkey.set_key("F9")
    set_key 返回 False 表示注册失败（不是 Windows，或者这个键被别的程序占用了）。
    """

    def __init__(self, app, callback, hotkey_id: int = 0xB001):
        super().__init__()
        self._app = app
        self._callback = callback
        self._id = hotkey_id
        self._registered = False
        self.key = ""
        if SUPPORTED:
            import ctypes

            self._user32 = ctypes.windll.user32
            app.installNativeEventFilter(self)

    def set_key(self, name: str) -> bool:
        self.clear()
        vk = virtual_key(name)
        if not SUPPORTED or vk is None:
            return False
        self._registered = bool(self._user32.RegisterHotKey(None, self._id, _MOD_NOREPEAT, vk))
        self.key = name.upper() if self._registered else ""
        return self._registered

    def clear(self) -> None:
        if SUPPORTED and self._registered:
            self._user32.UnregisterHotKey(None, self._id)
        self._registered = False
        self.key = ""

    def close(self) -> None:
        self.clear()
        if SUPPORTED:
            self._app.removeNativeEventFilter(self)

    def nativeEventFilter(self, event_type, message):
        if self._registered and bytes(event_type) == b"windows_generic_MSG":
            import ctypes
            from ctypes import wintypes

            msg = wintypes.MSG.from_address(int(message))
            if msg.message == _WM_HOTKEY and msg.wParam == self._id:
                self._callback()
                return True, 0
        return False, 0
