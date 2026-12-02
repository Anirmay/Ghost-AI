import sys
import os
import logging
import ctypes
from ctypes import wintypes

from PyQt6 import QtCore, QtGui, QtWidgets
from PyQt6.QtWidgets import (
    QApplication, QSystemTrayIcon, QMenu
)
from PyQt6.QtCore import QObject, pyqtSignal, QThread

# Setup structured application logger
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("GhostAI.Main")

# Import modules
from core.config import load_config, save_config, load_memory
from core.speech import SpeechWorker, AutoPilotSpeechWorker, ManualDesktopAudioWorker
from core.ai import GeminiClient
from core.hotkey import HotkeyWorker
from core.cursor_guard import restore_system_cursors
from ui.overlay import GhostOverlay
from ui.settings import SettingsDialog

class AIWorker(QThread):
    """Background worker thread to request content from Gemini without freezing the UI."""
    finished = pyqtSignal(str)

    def __init__(self, client: GeminiClient, question: str):
        super().__init__()
        self.client = client
        self.question = question

    def run(self):
        try:
            answer = self.client.ask(self.question)
        except Exception as e:
            answer = f"❌ **AI Error:** {str(e)}"
        self.finished.emit(answer)


class AIImageWorker(QThread):
    """Background worker to request multimodal vision content from Gemini for image snippets."""
    finished = pyqtSignal(str)

    def __init__(self, client: GeminiClient, image_bytes: bytes, prompt: str = ""):
        super().__init__()
        self.client = client
        self.image_bytes = image_bytes
        self.prompt = prompt

    def run(self):
        try:
            answer = self.client.ask_image(self.image_bytes, self.prompt)
        except Exception as e:
            answer = f"❌ **Vision AI Error:**\n\n{str(e)}"
        self.finished.emit(answer)


class AutoPilotAIWorker(QThread):
    """Background worker to request content from Gemini in Auto-Pilot mode."""
    finished = pyqtSignal(str)

    def __init__(self, client: GeminiClient, question: str):
        super().__init__()
        self.client = client
        self.question = question

    def run(self):
        try:
            answer = self.client.ask_autopilot(self.question)
        except Exception as e:
            answer = f"❌ **Auto-Pilot Error:** {str(e)}"
        self.finished.emit(answer)


class InterviewAIWorker(QThread):
    """Background AI worker for Interview Mode — always answers, never ignores.
    
    NOTE: Kept in a list (not single variable) to prevent Python GC from
    destroying running threads when the next phrase triggers a new worker.
    """
    finished = pyqtSignal(str)

    def __init__(self, client: GeminiClient, question: str):
        super().__init__()
        self.client = client
        self.question = question

    def run(self):
        try:
            answer = self.client.ask_interview(self.question)
        except Exception as e:
            answer = f"❌ **Interview AI Error:**\n\n{str(e)}"
        self.finished.emit(answer)


class InterviewAudioAIWorker(QThread):
    """Background AI worker for direct multimodal audio processing in Interview Mode."""
    finished = pyqtSignal(str)

    def __init__(self, client: GeminiClient, audio_bytes: bytes):
        super().__init__()
        self.client = client
        self.audio_bytes = audio_bytes

    def run(self):
        try:
            answer = self.client.ask_interview_audio(self.audio_bytes)
        except Exception as e:
            answer = f"❌ **Interview AI Error:**\n\n{str(e)}"
        self.finished.emit(answer)


class GhostApp(QObject):
    """Main application coordinator managing overlay UI, hotkeys, workers, and settings."""
    
    def __init__(self):
        super().__init__()
        self.config = load_config()
        self.ai_client = GeminiClient()
        
        # 1. Initialize main overlay and settings dialog
        self.overlay = GhostOverlay()
        self.settings_dialog = SettingsDialog(self.overlay)
        
        # Initialize screen region snipper overlay
        from core.snipper import ScreenSnipperOverlay
        self.snipper_overlay = ScreenSnipperOverlay()
        self.snipper_overlay.snippet_captured.connect(self.on_snippet_captured)
        self.snipper_overlay.cancelled.connect(self.on_snip_cancelled)
        self.snipper_overlay.capture_failed.connect(self.on_snip_capture_failed)

        # Connect settings & overlay signals
        self.settings_dialog.config_updated.connect(self.on_config_updated)
        self.overlay.settings_requested.connect(self.show_settings)
        self.overlay.clear_requested.connect(self.clear_assistant)
        self.overlay.mic_clicked.connect(self.toggle_voice_capture)
        self.overlay.listen_clicked.connect(self.toggle_manual_desktop_listen)
        self.overlay.autopilot_clicked.connect(self.toggle_autopilot)
        self.overlay.interview_clicked.connect(self.toggle_interview_mode)
        self.overlay.snip_clicked.connect(self.trigger_screen_snip)
        self.overlay.text_submitted.connect(self.on_text_submitted)

        # Monitor display topology changes (multi-monitor, resolution, fullscreen)
        q_app = QApplication.instance()
        if q_app:
            q_app.screenAdded.connect(self.on_display_changed)
            q_app.screenRemoved.connect(self.on_display_changed)
            for scr in q_app.screens():
                scr.geometryChanged.connect(self.on_display_changed)

        # 2. Setup background native global hotkey thread worker
        self.hotkey_worker = HotkeyWorker(config=self.config)
        self.hotkey_worker.mic_triggered.connect(self.toggle_voice_capture)
        self.hotkey_worker.stealth_triggered.connect(self.overlay.toggle_click_through)
        self.hotkey_worker.snip_triggered.connect(self.trigger_screen_snip)
        self.hotkey_worker.toggle_triggered.connect(self.toggle_overlay_visibility)
        self.hotkey_worker.registration_failed.connect(self.on_hotkey_conflict)
        self.hotkey_worker.start()

        # Background worker tracking lists (prevents premature GC)
        self.speech_worker = None
        self.autopilot_worker = None
        self.interview_worker = None
        self.manual_desktop_worker = None
        self.ai_worker = None
        self.autopilot_ai_worker = None
        self._interview_ai_workers = []
        self._image_ai_workers = []
        self._text_ai_workers = []
        self._interview_active = False
        
        # 3. System Tray configuration
        self.setup_tray_icon()
        
        # Show overlay safely without stealing focus
        self.overlay.show_stealth(activate=False)
        
        # Set initial status
        mic_hk = self.config.get("hotkey", "ctrl+shift+s").upper()
        self.overlay.set_status(f"GhostAI Ready • Voice: [{mic_hk}]", "#00ffcc")

    def on_display_changed(self, *args):
        """Re-clamps overlay window when display resolution or monitor setup changes."""
        logger.info("[*] Display topology change detected. Re-clamping overlay coordinates...")
        if hasattr(self, "overlay") and self.overlay:
            self.overlay.clamp_to_screens()

    def toggle_overlay_visibility(self):
        """Toggles the visibility of the overlay without stealing keyboard focus."""
        if self.overlay.isVisible():
            self.overlay.hide()
        else:
            self.overlay.show_stealth(activate=False)

    def on_hotkey_conflict(self, name: str, reason: str):
        """Displays informative notice when another application blocks a hotkey."""
        logger.warning(f"[-] Hotkey conflict: {name} - {reason}")
        self.overlay.show_temporary_warning("Hotkey Conflict", reason, 6000)

    def on_snip_capture_failed(self, msg: str):
        """Displays notice when screen capture cannot be completed."""
        self.overlay.show_stealth(activate=False)
        self.overlay.show_temporary_warning("Screen Capture Notice", msg, 5000)

    def setup_tray_icon(self):
        """Creates an elegant programmatic tray icon and contextual menu."""
        self.tray_icon = QSystemTrayIcon(self)
        
        # Draw high-res glowing cyan orb for the tray
        pixmap = QtGui.QPixmap(64, 64)
        pixmap.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(pixmap)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        
        grad = QtGui.QRadialGradient(32, 32, 28)
        grad.setColorAt(0.0, QtGui.QColor(0, 240, 255, 255))
        grad.setColorAt(0.7, QtGui.QColor(0, 160, 255, 200))
        grad.setColorAt(1.0, QtGui.QColor(0, 0, 0, 0))
        painter.setBrush(QtGui.QBrush(grad))
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.drawEllipse(4, 4, 56, 56)
        painter.end()
        
        self.tray_icon.setIcon(QtGui.QIcon(pixmap))
        self.tray_icon.setToolTip("GhostAI Stealth Assistant")
        
        # Create Tray Menu
        tray_menu = QMenu()
        
        show_action = tray_menu.addAction("Show Assistant")
        show_action.triggered.connect(lambda: self.overlay.show_stealth(activate=True))
        
        hide_action = tray_menu.addAction("Hide Assistant")
        hide_action.triggered.connect(self.overlay.hide)
        
        tray_menu.addSeparator()
        
        click_action = tray_menu.addAction("Toggle Click-Through")
        click_action.triggered.connect(self.overlay.toggle_click_through)
        
        clear_action = tray_menu.addAction("Clear Screen")
        clear_action.triggered.connect(self.clear_assistant)
        
        settings_action = tray_menu.addAction("Settings & Memory")
        settings_action.triggered.connect(self.show_settings)
        
        tray_menu.addSeparator()
        
        exit_action = tray_menu.addAction("Exit GhostAI")
        exit_action.triggered.connect(self.quit_app)
        
        self.tray_icon.setContextMenu(tray_menu)
        self.tray_icon.show()
        
        # Double clicking the tray icon shows/hides the overlay
        self.tray_icon.activated.connect(self.on_tray_activated)

    def on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            if self.overlay.isVisible():
                self.overlay.hide()
            else:
                self.overlay.show_stealth(activate=True)

    def show_settings(self):
        """Displays the settings dialog."""
        self.settings_dialog.load_values()
        self.settings_dialog.show()
        self.settings_dialog.activateWindow()

    def on_config_updated(self):
        """Triggered when settings are successfully saved."""
        self.config = load_config()
        
        # Update overlay parameters dynamically
        self.overlay.setWindowOpacity(self.config.get("opacity", 0.9))
        
        # Dynamically reload hotkeys in the background thread without restarting
        if hasattr(self, "hotkey_worker") and self.hotkey_worker:
            self.hotkey_worker.set_config(self.config)

    def on_text_submitted(self, text):
        """Triggered when the user types a message manually and presses Enter."""
        self.overlay.add_chat_message("user", text)
        self.overlay.start_loading_status("Generating answer")
        
        worker = AIWorker(self.ai_client, text)
        self._text_ai_workers.append(worker)
        worker.finished.connect(self.on_ai_answered)
        worker.finished.connect(lambda: self._cleanup_text_worker(worker))
        worker.start()

    def _cleanup_text_worker(self, worker):
        if worker in self._text_ai_workers:
            self._text_ai_workers.remove(worker)

    def toggle_autopilot(self):
        """Toggles continuous Meeting Auto-Pilot Mode."""
        if self.autopilot_worker and self.autopilot_worker.isRunning():
            self.overlay.stop_loading_status("Auto-Pilot Stopping...", "#ffaa00")
            self.autopilot_worker.stop()
            self.overlay.set_autopilot_active(False)
            self.overlay.mic_btn.set_recording(False)
            self.overlay.mic_btn.set_volume(0.0)
        else:
            if self.speech_worker and self.speech_worker.isRunning():
                self.speech_worker.stop_recording()
                
            self.autopilot_worker = AutoPilotSpeechWorker(
                sample_rate=16000,
                silence_seconds=0.75,
                speech_threshold=110
            )
            self.autopilot_worker.started.connect(self.on_autopilot_started)
            self.autopilot_worker.volume_changed.connect(self.overlay.mic_btn.set_volume)
            self.autopilot_worker.phrase_completed.connect(self.on_autopilot_phrase)
            self.autopilot_worker.status_changed.connect(self.overlay.set_status)
            self.autopilot_worker.error.connect(self.on_autopilot_error)
            self.autopilot_worker.start()
            
            self.overlay.set_autopilot_active(True)

    def on_autopilot_started(self):
        self.overlay.mic_btn.set_recording(True)

    def on_autopilot_phrase(self, text):
        """Processes a continuous speech phrase automatically."""
        self.overlay.add_chat_message("user", text)
        self.overlay.start_loading_status("Analyzing question")
        
        self.autopilot_ai_worker = AutoPilotAIWorker(self.ai_client, text)
        self.autopilot_ai_worker.finished.connect(lambda ans: self.on_autopilot_ai_answered(ans, text))
        self.autopilot_ai_worker.start()

    def on_autopilot_ai_answered(self, answer, text):
        """Processes the copilot analysis from Gemini."""
        if answer.strip() == "[IGNORE]":
            if hasattr(self.overlay, "chat_history") and self.overlay.chat_history:
                if self.overlay.chat_history[-1]["text"] == text:
                    self.overlay.chat_history.pop()
                    self.overlay.refresh_chat_display()
            self.overlay.stop_loading_status("Auto-Pilot Listening...", "#00ffcc")
            return
            
        self.overlay.stop_loading_status("Answer Generated!", "#00ffcc")
        self.overlay.add_chat_message("ai", answer)

    def on_autopilot_error(self, err_msg):
        self.overlay.mic_btn.set_recording(False)
        self.overlay.mic_btn.set_volume(0.0)
        self.overlay.set_autopilot_active(False)
        self.overlay.stop_loading_status("Auto-Pilot Error", "#ff5555")

    def toggle_interview_mode(self):
        """Toggles fully hands-free Interview Mode."""
        if self._interview_active:
            self._interview_active = False
            if self.interview_worker and self.interview_worker.isRunning():
                self.interview_worker.stop()
                self.interview_worker = None
            self.overlay.set_interview_active(False)
            self.overlay.mic_btn.set_recording(False)
            self.overlay.mic_btn.set_volume(0.0)
        else:
            if self.speech_worker and self.speech_worker.isRunning():
                self.speech_worker.stop_recording()
            if self.autopilot_worker and self.autopilot_worker.isRunning():
                self.autopilot_worker.stop()
                self.overlay.set_autopilot_active(False)

            self._interview_active = True
            self.interview_worker = AutoPilotSpeechWorker(
                sample_rate=16000,
                silence_seconds=0.45,
                speech_threshold=25,
                desktop_audio_only=True
            )
            self.interview_worker.started.connect(self.on_interview_started)
            self.interview_worker.volume_changed.connect(self.overlay.mic_btn.set_volume)
            self.interview_worker.phrase_completed.connect(self.on_interview_phrase)
            self.interview_worker.audio_phrase_completed.connect(self.on_interview_audio_phrase)
            self.interview_worker.status_changed.connect(self._on_interview_status)
            self.interview_worker.error.connect(self.on_interview_error)
            self.interview_worker.start()

            self.overlay.set_interview_active(True)

    def on_interview_started(self):
        self.overlay.mic_btn.set_recording(True)
        self.overlay.set_status("🔴 Interview Mode • Desktop Audio Active", "#ff4466")

    def _on_interview_status(self, text, color):
        if not self._interview_active:
            return
        if "Listening" in text or "ACTIVE" in text or "Off" in text:
            self.overlay.set_status("🔴 Interview Mode • Desktop Audio Active", "#ff4466")
        elif "Hearing" in text:
            self.overlay.set_status("🔴 Interview Mode • Hearing meeting audio...", "#ffaa44")
        elif "Processing" in text:
            self.overlay.set_status("🔴 Interview Mode • Transcribing...", "#00ffcc")
            QtCore.QTimer.singleShot(5000, self._check_interview_watchdog)

    def _check_interview_watchdog(self):
        """Watchdog to ensure UI status never gets stuck on 'Transcribing...' indefinitely."""
        if self._interview_active and hasattr(self.overlay, "status_label"):
            txt = self.overlay.status_label.text()
            if "Transcribing" in txt:
                self.overlay.set_status("🔴 Interview Mode • Desktop Audio Active", "#ff4466")

    def on_interview_phrase(self, text):
        if not self._interview_active:
            return

        if not text or not text.strip():
            self.overlay.set_status("🔴 Interview Mode • Desktop Audio Active", "#ff4466")
            return

        self.overlay.add_chat_message("user", f"🔊 **Speaker:** {text}")
        self.overlay.set_status("🔴 Interview Mode • Generating answer...", "#ffaa44")

        worker = InterviewAIWorker(self.ai_client, text)
        self._interview_ai_workers.append(worker)
        worker.finished.connect(
            lambda answer, w=worker: self._on_interview_ai_done(answer, w)
        )
        worker.start()

    def on_interview_audio_phrase(self, audio_bytes: bytes):
        if not self._interview_active:
            return

        self.overlay.set_status("🔴 Interview Mode • Transcribing & Answering...", "#ffaa44")
        worker = InterviewAudioAIWorker(self.ai_client, audio_bytes)
        self._interview_ai_workers.append(worker)
        worker.finished.connect(
            lambda answer, w=worker: self._on_interview_ai_done(answer, w)
        )
        worker.start()

    def _on_interview_ai_done(self, answer, worker):
        if worker in self._interview_ai_workers:
            self._interview_ai_workers.remove(worker)
        self.on_interview_ai_answered(answer)

    def on_interview_ai_answered(self, answer):
        if not self._interview_active:
            return
        if not answer or answer.strip() == "[IGNORE]":
            self.overlay.set_status("🔴 Interview Mode • Desktop Audio Active", "#ff4466")
            return
        self.overlay.add_chat_message("ai", answer)
        self.overlay.set_status("🔴 Interview Mode • Desktop Audio Active", "#ff4466")

    def on_interview_error(self, err_msg):
        self._interview_active = False
        self.overlay.mic_btn.set_recording(False)
        self.overlay.mic_btn.set_volume(0.0)
        self.overlay.set_interview_active(False)
        self.overlay.set_status("Interview Mode Error", "#ff5555")

    def toggle_manual_desktop_listen(self):
        """Toggles manual earphone/meeting audio hearing (push to start, push again to answer)."""
        if self.manual_desktop_worker and self.manual_desktop_worker.isRunning():
            self.overlay.listen_btn.set_recording(False)
            self.overlay.listen_btn.set_volume(0.0)
            self.overlay.start_loading_status("Transcribing meeting audio")
            self.manual_desktop_worker.stop_recording()
        else:
            # Stop any other active recording worker
            if self.speech_worker and self.speech_worker.isRunning():
                self.speech_worker.stop_recording()
            if self.autopilot_worker and self.autopilot_worker.isRunning():
                self.autopilot_worker.stop()
            if self._interview_active:
                self.toggle_interview_mode()

            self.manual_desktop_worker = ManualDesktopAudioWorker()
            self.manual_desktop_worker.started.connect(self.on_manual_desktop_started)
            self.manual_desktop_worker.volume_changed.connect(self.overlay.listen_btn.set_volume)
            self.manual_desktop_worker.finished.connect(self.on_manual_desktop_transcribed)
            self.manual_desktop_worker.audio_finished.connect(self.on_manual_desktop_audio_transcribed)
            self.manual_desktop_worker.error.connect(self.on_manual_desktop_error)
            self.manual_desktop_worker.start()

    def on_manual_desktop_started(self):
        self.overlay.listen_btn.set_recording(True)
        self.overlay.set_status("🎧 Hearing meeting audio... (Click button again to stop & answer)", "#c084fc")

    def on_manual_desktop_transcribed(self, text):
        self.overlay.listen_btn.set_recording(False)
        self.overlay.listen_btn.set_volume(0.0)
        if not text or not text.strip():
            self.overlay.stop_loading_status("No speech recognized", "#ffaa44")
            return
        self.overlay.add_chat_message("user", f"🔊 **Speaker:** {text}")
        self.overlay.start_loading_status("Generating answer")

        worker = InterviewAIWorker(self.ai_client, text)
        self._interview_ai_workers.append(worker)
        worker.finished.connect(
            lambda answer, w=worker: self._on_manual_desktop_ai_done(answer, w)
        )
        worker.start()

    def on_manual_desktop_audio_transcribed(self, audio_bytes: bytes):
        self.overlay.listen_btn.set_recording(False)
        self.overlay.listen_btn.set_volume(0.0)
        self.overlay.start_loading_status("Transcribing & Answering audio")

        worker = InterviewAudioAIWorker(self.ai_client, audio_bytes)
        self._interview_ai_workers.append(worker)
        worker.finished.connect(
            lambda answer, w=worker: self._on_manual_desktop_ai_done(answer, w)
        )
        worker.start()

    def _on_manual_desktop_ai_done(self, answer, worker):
        if worker in self._interview_ai_workers:
            self._interview_ai_workers.remove(worker)
        if not answer or answer.strip() == "[IGNORE]":
            self.overlay.stop_loading_status("GhostAI Ready", "#00ffcc")
            return
        self.overlay.add_chat_message("ai", answer)
        self.overlay.stop_loading_status("Answer Generated!", "#00ffcc")

    def on_manual_desktop_error(self, err_msg):
        self.overlay.listen_btn.set_recording(False)
        self.overlay.listen_btn.set_volume(0.0)
        self.overlay.stop_loading_status("Error", "#ff5555")
        self.overlay.set_status(f"⚠️ {err_msg}", "#ff5555")

    def toggle_voice_capture(self):
        """Toggles the microphone recording thread."""
        if self._interview_active:
            self.toggle_interview_mode()
            return

        if self.ai_worker and self.ai_worker.isRunning():
            return

        if self.speech_worker and self.speech_worker.isRunning():
            self.overlay.set_status("Processing speech...", "#ffaa00")
            self.speech_worker.stop_recording()
        else:
            self.speech_worker = SpeechWorker()
            self.speech_worker.started.connect(self.on_speech_started)
            self.speech_worker.volume_changed.connect(self.overlay.mic_btn.set_volume)
            self.speech_worker.finished.connect(self.on_speech_transcribed)
            self.speech_worker.error.connect(self.on_speech_error)
            self.speech_worker.start()

    def on_speech_started(self):
        self.overlay.mic_btn.set_recording(True)
        self.overlay.set_status("Hearing... Speak now!", "#00ffcc")

    def on_speech_error(self, err_msg):
        self.overlay.mic_btn.set_recording(False)
        self.overlay.mic_btn.set_volume(0.0)
        self.overlay.set_status("Error", "#ff5555")
        self.overlay.text_browser.setHtml(
            f"<div style='color: #ff5555; text-align: center; margin-top: 50px;'>"
            f"⚠️ <b>Recording Error!</b><br><br>"
            f"{err_msg}"
            f"</div>"
        )

    def on_speech_transcribed(self, text):
        self.overlay.mic_btn.set_recording(False)
        self.overlay.mic_btn.set_volume(0.0)
        self.overlay.add_chat_message("user", text)
        self.overlay.start_loading_status("Generating answer")
        
        self.ai_worker = AIWorker(self.ai_client, text)
        self.ai_worker.finished.connect(self.on_ai_answered)
        self.ai_worker.start()

    def on_ai_answered(self, answer):
        self.overlay.stop_loading_status("Completed", "#00ffcc")
        self.overlay.add_chat_message("ai", answer)

    def trigger_screen_snip(self):
        """Launches the interactive screen region snipper canvas."""
        self.overlay.set_status("📸 Select screen area to snip...", "#00ffcc")
        self.snipper_overlay.start_snipping()

    def on_snip_cancelled(self):
        """Restores overlay without stealing focus if snipping was cancelled."""
        self.overlay.show_stealth(activate=False)
        self.overlay.set_status("Snipping cancelled", "#ffaa00")

    def on_snippet_captured(self, img_bytes: bytes):
        """Triggered when a screen region snippet selection is completed."""
        # Restore overlay without stealing focus from active application
        self.overlay.show_stealth(activate=False)

        if not img_bytes:
            self.overlay.set_status("Snipping cancelled", "#ffaa00")
            return

        self.overlay.add_chat_message("user", "📸 *[Screen Snippet Captured]*")
        self.overlay.start_loading_status("Analyzing Image Snippet")
        
        worker = AIImageWorker(self.ai_client, img_bytes)
        self._image_ai_workers.append(worker)
        worker.finished.connect(self.on_ai_answered)
        worker.finished.connect(lambda: self._cleanup_image_worker(worker))
        worker.start()

    def _cleanup_image_worker(self, worker):
        if worker in self._image_ai_workers:
            self._image_ai_workers.remove(worker)

    def clear_assistant(self):
        """Wipes current overlay text and rolling history."""
        self.ai_client.clear_history()
        if hasattr(self.overlay, "chat_history"):
            self.overlay.chat_history = []
        self.overlay._chat_started = False
        self.overlay.text_browser.setHtml(
            "<div style='color: #888899; text-align: center; margin-top: 50px;'>"
            "🧹 <b>Screen & History Cleared!</b><br><br>"
            "Context reset successfully. Ready for new questions."
            "</div>"
        )
        self.overlay.set_status("GhostAI Cleared", "#00ffcc")

    def quit_app(self):
        """Wipes hotkeys, restores system cursors, and gracefully exits."""
        if hasattr(self, "overlay") and hasattr(self.overlay, "cursor_controller"):
            self.overlay.cursor_controller.cleanup()
        restore_system_cursors(force=True)
        self.tray_icon.hide()
        if hasattr(self, "hotkey_worker") and self.hotkey_worker:
            self.hotkey_worker.stop()
            self.hotkey_worker.wait()
        QApplication.quit()


def main():
    # Enable Windows Per-Monitor High DPI V2 awareness before QApplication initialization
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        logger.info("[+] Set Per-Monitor High DPI V2 awareness successfully.")
    except Exception:
        try:
            # Fallback for earlier Windows 10 versions: PROCESS_PER_MONITOR_DPI_AWARE = 2
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
            logger.info("[+] Set Per-Monitor DPI awareness via shcore fallback.")
        except Exception as e:
            logger.warning(f"[-] DPI awareness configuration fallback: {e}")

    QtCore.QCoreApplication.setAttribute(QtCore.Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.aboutToQuit.connect(restore_system_cursors)
    
    ghost_app = GhostApp()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
