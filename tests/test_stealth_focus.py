import sys
import os
import unittest
from PyQt6 import QtWidgets, QtCore, QtGui
import ctypes
from ctypes import wintypes

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ui.overlay import GhostOverlay, GetWindowLongPtr, GWL_EXSTYLE, WS_EX_NOACTIVATE

class TestStealthFocus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)

    def test_01_button_focus_policies(self):
        overlay = GhostOverlay()
        overlay.show()
        
        # Verify that all buttons have Qt.FocusPolicy.NoFocus
        for btn in [
            overlay.stealth_btn, overlay.snip_btn, overlay.interview_btn, overlay.autopilot_btn,
            overlay.click_copy_btn, overlay.lock_btn, overlay.clear_btn,
            overlay.settings_btn, overlay.minimize_btn, overlay.mic_btn,
            overlay.listen_btn, overlay.sizegrip, overlay.text_browser
        ]:
            self.assertEqual(btn.focusPolicy(), QtCore.Qt.FocusPolicy.NoFocus)

        overlay.close()

    def test_02_stealth_toggle_button(self):
        """
        Verify that clicking the 🥷 toggle button toggles Complete Stealth Focus Neutrality:
        - ON: WS_EX_NOACTIVATE set, input_field disabled, MA_NOACTIVATE (3) returned
        - OFF: WS_EX_NOACTIVATE cleared, input_field enabled, MA_ACTIVATE (1) returned
        """
        overlay = GhostOverlay()
        overlay.show()
        hwnd = int(overlay.winId())

        # 1. Turn Stealth Mode ON
        overlay.set_stealth_focus(True)
        self.assertTrue(overlay.config.get("stealth_focus"))
        self.assertFalse(overlay.input_field.isEnabled())
        curr_style = GetWindowLongPtr(hwnd, GWL_EXSTYLE)
        self.assertTrue(bool(curr_style & WS_EX_NOACTIVATE), "WS_EX_NOACTIVATE must be set when Stealth is ON!")
        self.assertEqual(overlay._handle_mouse_activate(), 3, "Must return MA_NOACTIVATE (3) when Stealth is ON!")

        # 2. Turn Stealth Mode OFF (Typing Mode)
        overlay.set_stealth_focus(False)
        self.assertFalse(overlay.config.get("stealth_focus"))
        self.assertTrue(overlay.input_field.isEnabled())
        curr_style = GetWindowLongPtr(hwnd, GWL_EXSTYLE)
        self.assertFalse(bool(curr_style & WS_EX_NOACTIVATE), "WS_EX_NOACTIVATE must be removed when Stealth is OFF!")
        self.assertEqual(overlay._handle_mouse_activate(), 1, "Must return MA_ACTIVATE (1) when Stealth is OFF!")

        # 3. Test toggle_stealth_focus method
        overlay.toggle_stealth_focus()
        self.assertTrue(overlay.config.get("stealth_focus"))
        overlay.toggle_stealth_focus()
        self.assertFalse(overlay.config.get("stealth_focus"))

        overlay.close()

    def test_03_input_field_submission_and_yield(self):
        overlay = GhostOverlay()
        overlay.show()
        overlay.set_stealth_focus(False) # Typing mode
        overlay._last_external_hwnd = 123456 # Dummy external hwnd
        
        received_text = []
        overlay.text_submitted.connect(lambda t: received_text.append(t))
        overlay.input_field.setText("Explain QuickSort algorithm")
        overlay.on_input_submitted()
        
        # Check text was submitted and field cleared
        self.assertEqual(received_text, ["Explain QuickSort algorithm"])
        self.assertEqual(overlay.input_field.text(), "")
        overlay.close()

if __name__ == "__main__":
    unittest.main()
