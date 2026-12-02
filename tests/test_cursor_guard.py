import os
import sys
import unittest
from PyQt6 import QtCore, QtGui, QtWidgets

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.cursor_guard import (
    CursorStealthController,
    capture_system_arrow_cursor,
    hide_system_cursors,
    restore_system_cursors,
)
from ui.overlay import GhostOverlay


class TestCursorGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)

    def tearDown(self):
        # Always ensure system cursors are restored after every test
        restore_system_cursors(force=True)

    def test_01_capture_system_arrow_cursor(self):
        img, hx, hy = capture_system_arrow_cursor()
        self.assertFalse(img.isNull())
        self.assertGreaterEqual(img.width(), 16)
        self.assertGreaterEqual(img.height(), 16)
        self.assertGreaterEqual(hx, 0)
        self.assertGreaterEqual(hy, 0)

    def test_02_hide_and_restore_system_cursors(self):
        self.assertTrue(hide_system_cursors())
        self.assertTrue(restore_system_cursors(force=True))

    def test_03_controller_pause_resume_lifecycle(self):
        controller = CursorStealthController()
        try:
            self.assertFalse(controller.is_paused)

            # Pause cursor at a deterministic screen coordinate
            toggled_on = controller.toggle(freeze_pos=QtCore.QPoint(250, 250))
            self.assertTrue(toggled_on)
            self.assertTrue(controller.is_paused)
            self.assertTrue(controller.decoy_cursor.isVisible())
            self.assertTrue(controller.local_cursor.isVisible())
            self.assertTrue(controller.local_cursor._is_protected)

            # Verify overlays have click-through / no-activate flags
            self.assertTrue(
                bool(controller.decoy_cursor.windowFlags() & QtCore.Qt.WindowType.WindowTransparentForInput)
            )
            self.assertTrue(
                bool(controller.local_cursor.windowFlags() & QtCore.Qt.WindowType.WindowTransparentForInput)
            )

            # Resume cursor
            toggled_off = controller.toggle()
            self.assertFalse(toggled_off)
            self.assertFalse(controller.is_paused)
            self.assertFalse(controller.decoy_cursor.isVisible())
            self.assertFalse(controller.local_cursor.isVisible())
        finally:
            controller.cleanup()

    def test_04_overlay_cursor_button_integration(self):
        overlay = GhostOverlay()
        overlay.show()
        try:
            self.assertEqual(overlay.cursor_btn.focusPolicy(), QtCore.Qt.FocusPolicy.NoFocus)
            self.assertFalse(overlay.cursor_controller.is_paused)

            # Click to pause cursor
            overlay.toggle_cursor_pause()
            self.assertTrue(overlay.cursor_controller.is_paused)
            self.assertEqual(overlay.cursor_btn.text(), "⏸️")
            self.assertIn("CURSOR PAUSED", overlay.status_label.text())

            # Click again to resume cursor
            overlay.toggle_cursor_pause()
            self.assertFalse(overlay.cursor_controller.is_paused)
            self.assertEqual(overlay.cursor_btn.text(), "🖱️")
            self.assertIn("CURSOR RESUMED", overlay.status_label.text())
        finally:
            overlay.close()


if __name__ == "__main__":
    unittest.main()
