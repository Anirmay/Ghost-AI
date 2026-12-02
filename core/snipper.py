import io
import logging
from PyQt6 import QtCore, QtGui, QtWidgets
from PyQt6.QtCore import Qt, QPoint, QRect, pyqtSignal
from PyQt6.QtGui import QPainter, QColor, QPen
from core.capture_guard import protect_window

logger = logging.getLogger("GhostAI.Snipper")

class ScreenSnipperOverlay(QtWidgets.QWidget):
    """
    Stealth Multi-Monitor Screen Region Snipper with Capture-Protected Selection Box.
    - Automatically detects the active monitor based on cursor position.
    - Applies WDA_EXCLUDEFROMCAPTURE so selection box is visible ONLY to you on your monitor,
      and completely invisible on Zoom, Teams, Meet, Discord screen shares & recordings.
    - Natural screen brightness (no dimming/tint).
    - Mouse cursor stays as standard ArrowCursor (no crosshair/plus pointer).
    - Fully handles high-DPI scaling across different displays.
    """
    snippet_captured = pyqtSignal(bytes)
    cancelled = pyqtSignal()
    capture_failed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint |
            Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCursor(QtGui.QCursor(Qt.CursorShape.ArrowCursor))
        
        self.start_point = QPoint()
        self.current_point = QPoint()
        self.is_selecting = False
        self.screen_pixmap = None
        self._target_screen = None

    def showEvent(self, event):
        """Applies Windows Display Affinity protection to keep selection box hidden on screen shares."""
        super().showEvent(event)
        try:
            protect_window(int(self.winId()))
        except Exception as e:
            logger.warning(f"[-] Could not apply display affinity to snipper: {e}")

    def start_snipping(self):
        """
        Detects the screen under the mouse cursor, captures it,
        and opens the protected snipper canvas over that monitor.
        """
        cursor_pos = QtGui.QCursor.pos()
        screen = QtWidgets.QApplication.screenAt(cursor_pos) or QtWidgets.QApplication.primaryScreen()
        if not screen:
            logger.warning("[-] No active screen detected for snipping.")
            self.cancelled.emit()
            return

        self._target_screen = screen
        geo = screen.geometry()

        try:
            # Grab screenshot of the target monitor
            self.screen_pixmap = screen.grabWindow(0)
            if not self.screen_pixmap or self.screen_pixmap.isNull():
                logger.warning("[-] Screen grab returned empty pixmap (active window may block capture).")
                self.capture_failed.emit("Screen capture was blocked or unavailable on this display.")
                self.cancelled.emit()
                return
        except Exception as e:
            logger.error(f"[-] Error capturing screen: {e}")
            self.capture_failed.emit(f"Screen capture error: {e}")
            self.cancelled.emit()
            return

        # Position and size overlay exactly to the target screen
        self.setGeometry(geo)
        self.start_point = QPoint()
        self.current_point = QPoint()
        self.is_selecting = False
        self.show()
        self.activateWindow()
        logger.info(f"[+] Screen snipper active on display {screen.name()} ({geo.width()}x{geo.height()})")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.start_point = event.pos()
            self.current_point = event.pos()
            self.is_selecting = True
            self.update()

    def mouseMoveEvent(self, event):
        if self.is_selecting:
            self.current_point = event.pos()
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.is_selecting:
            self.is_selecting = False
            self.current_point = event.pos()
            self.hide()

            selection_rect = QRect(self.start_point, self.current_point).normalized()
            if selection_rect.width() >= 10 and selection_rect.height() >= 10:
                if self.screen_pixmap and not self.screen_pixmap.isNull():
                    # Handle device pixel ratio scaling if present
                    dpr = self._target_screen.devicePixelRatio() if self._target_screen else 1.0
                    if dpr > 1.0:
                        scaled_rect = QRect(
                            int(selection_rect.x() * dpr),
                            int(selection_rect.y() * dpr),
                            int(selection_rect.width() * dpr),
                            int(selection_rect.height() * dpr)
                        )
                    else:
                        scaled_rect = selection_rect

                    cropped_pixmap = self.screen_pixmap.copy(scaled_rect)
                    buffer = QtCore.QBuffer()
                    buffer.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
                    cropped_pixmap.save(buffer, "PNG")
                    img_bytes = bytes(buffer.data())
                    buffer.close()
                    if img_bytes:
                        logger.info(f"[+] Snippet captured successfully: {len(img_bytes)} bytes")
                        self.snippet_captured.emit(img_bytes)
                    else:
                        self.cancelled.emit()
                else:
                    self.cancelled.emit()
            else:
                self.cancelled.emit()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            self.cancelled.emit()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # 1. Seamless background screen screenshot
        if self.screen_pixmap and not self.screen_pixmap.isNull():
            painter.drawPixmap(0, 0, self.screen_pixmap)

        # 2. Draw glowing cyan selection box (Visible ONLY to user via WDA_EXCLUDEFROMCAPTURE)
        if self.is_selecting and not self.start_point.isNull():
            rect = QRect(self.start_point, self.current_point).normalized()
            pen = QPen(QColor(0, 240, 255, 230), 1.5, Qt.PenStyle.SolidLine)
            painter.setPen(pen)
            painter.drawRect(rect)
