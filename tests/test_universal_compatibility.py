import sys
import os
import unittest
from PyQt6 import QtWidgets, QtCore, QtGui

# Ensure project root is in sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.hotkey import parse_hotkey, HotkeyWorker
from core.ai import GeminiClient, DEFAULT_PREFERRED_MODELS
from core.capture_guard import get_protection_status, protect_window
from core.config import load_config, save_config, DEFAULT_CONFIG
from ui.overlay import GhostOverlay

class TestUniversalCompatibility(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Create headless QApplication for UI and screen tests
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_01_hotkey_parsing(self):
        """Verify dynamic hotkey parser supports various modifier and key combinations."""
        # Standard default hotkey
        mods, vk = parse_hotkey("ctrl+shift+s")
        self.assertEqual(mods, 0x4000 | 0x0002 | 0x0004) # MOD_NOREPEAT | MOD_CONTROL | MOD_SHIFT
        self.assertEqual(vk, ord('S'))

        # Show/Hide hotkey
        mods, vk = parse_hotkey("ctrl+shift+h")
        self.assertEqual(mods, 0x4000 | 0x0002 | 0x0004)
        self.assertEqual(vk, ord('H'))

        # Alt + Space
        mods, vk = parse_hotkey("alt+space")
        self.assertEqual(mods, 0x4000 | 0x0001)
        self.assertEqual(vk, 0x20)

        # Function key F9
        mods, vk = parse_hotkey("f9")
        self.assertEqual(mods, 0x4000)
        self.assertEqual(vk, 0x78)

        # Invalid string fallback
        mods, vk = parse_hotkey("")
        self.assertEqual((mods, vk), (0, 0))

    def test_02_screen_clamping(self):
        """Verify that out-of-bounds overlay coordinates are clamped safely to available screens."""
        overlay = GhostOverlay()
        # Set extreme out-of-bounds coordinates (e.g., disconnected monitor)
        overlay.move(99999, 99999)
        overlay.clamp_to_screens()
        
        # Verify window was moved into viewable area
        primary = self.app.primaryScreen()
        avail = primary.availableGeometry()
        self.assertTrue(avail.contains(overlay.pos()) or avail.intersects(overlay.frameGeometry()))
        overlay.close()

    def test_03_non_stealing_stealth_mode(self):
        """Verify overlay initializes with frameless, topmost, and non-stealing capabilities."""
        overlay = GhostOverlay()
        flags = overlay.windowFlags()
        self.assertTrue(bool(flags & QtCore.Qt.WindowType.FramelessWindowHint))
        self.assertTrue(bool(flags & QtCore.Qt.WindowType.WindowStaysOnTopHint))
        self.assertTrue(bool(flags & QtCore.Qt.WindowType.Tool))

        # Verify show_stealth method exists and executes without error
        overlay.show_stealth(activate=False)
        self.assertTrue(overlay.isVisible())
        overlay.hide()
        overlay.close()

    def test_04_ai_error_formatting_and_models(self):
        """Verify low-latency model priorities and user-friendly error formatting."""
        client = GeminiClient()
        
        # Verify fastest models are prioritised first
        self.assertEqual(DEFAULT_PREFERRED_MODELS[0], "models/gemini-flash-lite-latest")
        self.assertEqual(DEFAULT_PREFERRED_MODELS[1], "models/gemini-flash-latest")

        # Verify quota error gives actionable guidance
        quota_err = client._format_api_error("429 Resource has been exhausted (e.g. check quota).")
        self.assertIn("Free Quota Limit Reached (429)", quota_err)
        self.assertIn("Settings (⚙)", quota_err)

        # Verify auth error formatting
        auth_err = client._format_api_error("403 API_KEY_INVALID: API key not valid.")
        self.assertIn("API Key Authentication Error", auth_err)

    def test_05_capture_guard_status(self):
        """Verify get_protection_status adheres to Windows API without exceptions."""
        overlay = GhostOverlay()
        hwnd = int(overlay.winId())
        success, desc = get_protection_status(hwnd)
        self.assertIsInstance(success, bool)
        self.assertIsInstance(desc, str)
        self.assertTrue(len(desc) > 0)
        overlay.close()

    def test_06_config_hotkeys_defaults(self):
        """Verify all configurable hotkeys exist in default config."""
        config = load_config()
        self.assertIn("hotkey", config)
        self.assertIn("hotkey_toggle", config)
        self.assertIn("hotkey_stealth", config)
        self.assertIn("hotkey_snip", config)

    def test_07_synchronized_audio_mixer(self):
        """Verify AudioStreamMixer synchronizes dual audio streams without inserting gaps or zeros."""
        import numpy as np
        from core.speech import AudioStreamMixer

        mixer = AudioStreamMixer(block_size=512, loopback_weight=1.2)
        # Feed 1024 samples of mic and loopback
        mic_data = np.ones(1024, dtype=np.int16) * 150
        loop_data = np.ones(1024, dtype=np.int16) * 300
        mixer.feed_mic(mic_data)
        mixer.feed_loopback(loop_data)

        blocks = mixer.get_mixed_blocks(dual_mode=True)
        self.assertEqual(len(blocks), 2)
        # Check first block size
        chunk, active_rms = blocks[0]
        self.assertEqual(len(chunk), 512)
        self.assertGreater(active_rms, 0)
        # Verify buffers drained
        self.assertEqual(len(mixer.mic_buf), 0)
        self.assertEqual(len(mixer.loop_buf), 0)

    def test_08_interview_mode_desktop_audio_worker(self):
        """Verify AutoPilotSpeechWorker properly initializes in desktop_audio_only mode."""
        from core.speech import AutoPilotSpeechWorker
        worker = AutoPilotSpeechWorker(
            sample_rate=16000,
            silence_seconds=0.85,
            speech_threshold=30,
            desktop_audio_only=True
        )
        self.assertTrue(worker.desktop_audio_only)
        self.assertLessEqual(worker.speech_threshold, 30)
        self.assertEqual(worker.sample_rate, 16000)

    def test_09_gemini_interview_answering(self):
        """Verify ask_interview generates structured, concise technical answers without raising errors."""
        from core.ai import GeminiClient
        client = GeminiClient()
        test_q = "What is the difference between an abstract class and an interface?"
        answer = client.ask_interview(test_q)
        self.assertIsInstance(answer, str)
        self.assertNotIn("[IGNORE]", answer)
        self.assertTrue(len(answer) > 20)

    def test_10_manual_desktop_audio_worker(self):
        """Verify ManualDesktopAudioWorker initializes properly for push-to-toggle earphone hearing."""
        from core.speech import ManualDesktopAudioWorker
        worker = ManualDesktopAudioWorker(sample_rate=16000)
        self.assertFalse(worker._is_recording)
        self.assertEqual(worker.sample_rate, 16000)
        self.assertEqual(len(worker.audio_blocks), 0)

    def test_11_focus_neutral_overlay_and_earphone_btn(self):
        """Verify GhostOverlay has PulsingEarphoneButton, NoFocus buttons, and StrongFocus input."""
        from ui.overlay import GhostOverlay, PulsingEarphoneButton
        overlay = GhostOverlay()
        self.assertTrue(hasattr(overlay, "listen_btn"))
        self.assertIsInstance(overlay.listen_btn, PulsingEarphoneButton)
        self.assertEqual(overlay.listen_btn.focusPolicy(), QtCore.Qt.FocusPolicy.NoFocus)
        self.assertEqual(overlay.input_field.focusPolicy(), QtCore.Qt.FocusPolicy.StrongFocus)
        overlay.close()

if __name__ == "__main__":
    unittest.main()

