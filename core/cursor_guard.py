import atexit
import ctypes
from ctypes import wintypes
import logging

from PyQt6 import QtCore, QtGui, QtWidgets
from PyQt6.QtCore import Qt, QPoint, QTimer
from PyQt6.QtGui import QPainter, QColor, QPen, QBrush, QPolygonF

from core.capture_guard import get_protection_status

logger = logging.getLogger("GhostAI.CursorGuard")

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

SPI_SETCURSORS = 0x0057
DI_NORMAL = 0x0003
SM_CXCURSOR = 13
SM_CYCURSOR = 14
WM_NCHITTEST = 0x0084
WM_MOUSEACTIVATE = 0x0021
HTTRANSPARENT = -1
MA_NOACTIVATE = 3

# Standard Windows OEM cursor resource IDs
OCR_IDS = [
    32512,  # OCR_NORMAL (Arrow)
    32513,  # OCR_IBEAM (Text select)
    32514,  # OCR_WAIT (Busy)
    32515,  # OCR_CROSS (Crosshair)
    32516,  # OCR_UP (Up arrow)
    32642,  # OCR_SIZENWSE
    32643,  # OCR_SIZENESW
    32644,  # OCR_SIZEWE
    32645,  # OCR_SIZENS
    32646,  # OCR_SIZEALL
    32648,  # OCR_NO
    32649,  # OCR_HAND (Link select)
    32650,  # OCR_APPSTARTING
    32651,  # OCR_HELP
]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


# Explicit 64-bit safe Win32 argtypes / restypes
user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
user32.LoadCursorW.restype = wintypes.HCURSOR
user32.GetIconInfo.argtypes = [wintypes.HICON, ctypes.POINTER(ICONINFO)]
user32.GetIconInfo.restype = wintypes.BOOL
user32.CopyIcon.argtypes = [wintypes.HICON]
user32.CopyIcon.restype = wintypes.HICON
user32.CreateCursor.argtypes = [
    wintypes.HINSTANCE,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_void_p,
    ctypes.c_void_p,
]
user32.CreateCursor.restype = wintypes.HCURSOR
user32.DestroyIcon.argtypes = [wintypes.HICON]
user32.DestroyIcon.restype = wintypes.BOOL
user32.SetSystemCursor.argtypes = [wintypes.HCURSOR, wintypes.DWORD]
user32.SetSystemCursor.restype = wintypes.BOOL
user32.SystemParametersInfoW.argtypes = [
    wintypes.UINT,
    wintypes.UINT,
    ctypes.c_void_p,
    wintypes.UINT,
]
user32.SystemParametersInfoW.restype = wintypes.BOOL
user32.DrawIconEx.argtypes = [
    wintypes.HDC,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HICON,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
    wintypes.HBRUSH,
    wintypes.UINT,
]
user32.DrawIconEx.restype = wintypes.BOOL
user32.SetWindowPos.argtypes = [
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
user32.SetWindowPos.restype = wintypes.BOOL

gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC,
    ctypes.c_void_p,
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    wintypes.HANDLE,
    wintypes.DWORD,
]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL


_cursors_hidden = False


def _create_fallback_arrow_image(size: int = 32) -> QtGui.QImage:
    """Draws a crisp standard arrow fallback if Win32 cursor capture fails."""
    img = QtGui.QImage(size, size, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    poly = QPolygonF([
        QtCore.QPointF(1, 1),
        QtCore.QPointF(1, 19),
        QtCore.QPointF(5.5, 14.5),
        QtCore.QPointF(9, 22),
        QtCore.QPointF(11.5, 20.8),
        QtCore.QPointF(8, 13.5),
        QtCore.QPointF(14, 13.5),
    ])
    painter.setPen(QPen(QColor(0, 0, 0, 240), 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(QBrush(QColor(255, 255, 255, 255)))
    painter.drawPolygon(poly)
    painter.end()
    return img


def capture_system_arrow_cursor() -> tuple[QtGui.QImage, int, int]:
    """
    Captures the current active Windows arrow cursor image and hotspot before
    hiding system cursors, so the frozen decoy cursor looks authentic.
    """
    try:
        hcur = user32.LoadCursorW(None, ctypes.c_void_p(32512))
        if not hcur:
            return _create_fallback_arrow_image(), 1, 1

        ii = ICONINFO()
        hx, hy = 0, 0
        if user32.GetIconInfo(hcur, ctypes.byref(ii)):
            hx = int(ii.xHotspot)
            hy = int(ii.yHotspot)
            if ii.hbmMask:
                gdi32.DeleteObject(ii.hbmMask)
            if ii.hbmColor:
                gdi32.DeleteObject(ii.hbmColor)

        cx = max(16, user32.GetSystemMetrics(SM_CXCURSOR) or 32)
        cy = max(16, user32.GetSystemMetrics(SM_CYCURSOR) or 32)

        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = cx
        bmi.biHeight = -cy  # Top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB

        hdc = gdi32.CreateCompatibleDC(None)
        bits = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not hbmp or not bits.value:
            if hbmp:
                gdi32.DeleteObject(hbmp)
            if hdc:
                gdi32.DeleteDC(hdc)
            return _create_fallback_arrow_image(cx), 1, 1

        old = gdi32.SelectObject(hdc, hbmp)
        ctypes.memset(bits, 0, cx * cy * 4)
        ok = user32.DrawIconEx(hdc, 0, 0, hcur, cx, cy, 0, None, DI_NORMAL)
        buf = (ctypes.c_ubyte * (cx * cy * 4)).from_address(bits.value)
        img = QtGui.QImage(bytes(buf), cx, cy, cx * 4, QtGui.QImage.Format.Format_ARGB32_Premultiplied).copy()

        gdi32.SelectObject(hdc, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc)

        if not ok:
            return _create_fallback_arrow_image(cx), 1, 1
        return img, hx, hy
    except Exception as e:
        logger.warning(f"[-] Failed to capture system arrow cursor: {e}")
        return _create_fallback_arrow_image(), 1, 1


def hide_system_cursors() -> bool:
    """
    Replaces standard Windows OS cursors globally with a 100% transparent cursor
    so screen shares/recordings cannot see the real mouse pointer move.
    """
    global _cursors_hidden
    try:
        and_mask = (ctypes.c_ubyte * 128)(*([0xFF] * 128))
        xor_mask = (ctypes.c_ubyte * 128)(*([0x00] * 128))
        blank = user32.CreateCursor(None, 0, 0, 32, 32, and_mask, xor_mask)
        if not blank:
            return False

        replaced_any = False
        try:
            for ocr_id in OCR_IDS:
                copy_cur = user32.CopyIcon(blank)
                if copy_cur:
                    if user32.SetSystemCursor(copy_cur, ocr_id):
                        replaced_any = True
                    else:
                        user32.DestroyIcon(copy_cur)
        finally:
            user32.DestroyIcon(blank)

        _cursors_hidden = replaced_any
        return replaced_any
    except Exception as e:
        logger.error(f"[-] Failed to hide system cursors: {e}")
        return False


def restore_system_cursors(force: bool = False) -> bool:
    """
    Restores the user's configured Windows cursor scheme via SPI_SETCURSORS.
    Safe to call multiple times and registered with atexit.
    """
    global _cursors_hidden
    if not _cursors_hidden and not force:
        return True
    try:
        ok = bool(user32.SystemParametersInfoW(SPI_SETCURSORS, 0, None, 0))
        if ok:
            _cursors_hidden = False
        return ok
    except Exception as e:
        logger.error(f"[-] Failed to restore system cursors: {e}")
        return False


atexit.register(restore_system_cursors)


class _ClickThroughOverlay(QtWidgets.QWidget):
    """Base click-through, non-activating transparent cursor overlay."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

    def nativeEvent(self, eventType, message):
        if eventType == b"windows_generic_MSG":
            try:
                addr = int(message) if not hasattr(message, "__int__") else message.__int__()
                msg = wintypes.MSG.from_address(addr)
                if msg.message == WM_NCHITTEST:
                    return True, HTTRANSPARENT
                if msg.message == WM_MOUSEACTIVATE:
                    return True, MA_NOACTIVATE
            except Exception:
                pass
        return False, 0


class DecoyCursorOverlay(_ClickThroughOverlay):
    """
    Screen-share VISIBLE frozen cursor placed at the exact coordinate where
    the user paused their cursor. Does NOT apply WDA_EXCLUDEFROMCAPTURE.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cursor_img = _create_fallback_arrow_image(32)
        self._hotspot_x = 1
        self._hotspot_y = 1
        self.resize(32, 32)

    def set_cursor_snapshot(self, img: QtGui.QImage, hx: int, hy: int):
        self._cursor_img = img
        self._hotspot_x = hx
        self._hotspot_y = hy
        screen = QtWidgets.QApplication.primaryScreen()
        dpr = screen.devicePixelRatio() if screen else 1.0
        logical_w = max(16, int(round(img.width() / dpr)))
        logical_h = max(16, int(round(img.height() / dpr)))
        self.resize(logical_w, logical_h)
        self.update()

    def show_frozen_at(self, global_pos: QPoint):
        screen = QtWidgets.QApplication.screenAt(global_pos) or QtWidgets.QApplication.primaryScreen()
        dpr = screen.devicePixelRatio() if screen else 1.0
        hx_l = int(round(self._hotspot_x / dpr))
        hy_l = int(round(self._hotspot_y / dpr))
        self.move(global_pos.x() - hx_l, global_pos.y() - hy_l)
        self.show()
        try:
            user32.SetWindowPos(int(self.winId()), -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0040)
        except Exception:
            pass

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(self.rect(), self._cursor_img)


class LocalCursorOverlay(_ClickThroughOverlay):
    """
    Private local cursor visible ONLY to the user (excluded from screen capture
    via WDA_EXCLUDEFROMCAPTURE) so the user can move and click freely while the
    interviewer sees only the frozen decoy cursor.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(28, 28)
        self._tip_offset = QPoint(2, 2)
        self._is_protected = False
        self._track_timer = QTimer(self)
        self._track_timer.setInterval(8)  # ~120 Hz smooth cursor tracking
        self._track_timer.timeout.connect(self._sync_position)
        self._raise_counter = 0

    def showEvent(self, event):
        super().showEvent(event)
        try:
            ok, _ = get_protection_status(int(self.winId()))
            self._is_protected = ok
        except Exception:
            self._is_protected = False

    def start_tracking(self):
        self._sync_position(force_topmost=True)
        self.show()
        try:
            ok, _ = get_protection_status(int(self.winId()))
            self._is_protected = ok
        except Exception:
            pass
        if not self._track_timer.isActive():
            self._track_timer.start()

    def stop_tracking(self):
        if self._track_timer.isActive():
            self._track_timer.stop()
        self.hide()

    def _sync_position(self, force_topmost: bool = False):
        pos = QtGui.QCursor.pos()
        target = pos - self._tip_offset
        if self.pos() != target:
            self.move(target)

        self._raise_counter += 1
        if force_topmost or self._raise_counter >= 15:
            self._raise_counter = 0
            try:
                user32.SetWindowPos(int(self.winId()), -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
            except Exception:
                pass

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # High-visibility private cyan/white arrow with tip at (2, 2)
        poly = QPolygonF([
            QtCore.QPointF(2, 2),
            QtCore.QPointF(2, 20),
            QtCore.QPointF(6.5, 15.5),
            QtCore.QPointF(10.5, 23),
            QtCore.QPointF(13.2, 21.7),
            QtCore.QPointF(9.2, 14.3),
            QtCore.QPointF(15.5, 14.3),
        ])
        painter.setPen(QPen(QColor(0, 240, 255, 255), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(QBrush(QColor(255, 255, 255, 245)))
        painter.drawPolygon(poly)


class CursorStealthController(QtCore.QObject):
    """Coordinates freezing the screen-shared cursor while keeping local mouse control."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.is_paused = False
        self.decoy_cursor = DecoyCursorOverlay()
        self.local_cursor = LocalCursorOverlay()

    def pause(self, freeze_pos: QPoint = None) -> bool:
        if self.is_paused:
            return True

        pos = freeze_pos if freeze_pos is not None else QtGui.QCursor.pos()
        img, hx, hy = capture_system_arrow_cursor()
        self.decoy_cursor.set_cursor_snapshot(img, hx, hy)
        self.decoy_cursor.show_frozen_at(pos)

        hide_system_cursors()
        self.local_cursor.start_tracking()
        self.is_paused = True
        return True

    def resume(self) -> bool:
        self.local_cursor.stop_tracking()
        self.decoy_cursor.hide()
        restore_system_cursors(force=True)
        self.is_paused = False
        return True

    def toggle(self, freeze_pos: QPoint = None) -> bool:
        if self.is_paused:
            self.resume()
            return False
        else:
            self.pause(freeze_pos=freeze_pos)
            return True

    def cleanup(self):
        if self.is_paused or _cursors_hidden:
            self.resume()
        self.local_cursor.close()
        self.decoy_cursor.close()
