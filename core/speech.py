import ctypes
import numpy as np
import sounddevice as sd
import soundcard as sc
import io
import wave
import speech_recognition as sr
import queue
import threading
import collections
from PyQt6.QtCore import QThread, pyqtSignal


# ─────────────────────────────────────────────────────────────────────────────
#  Device Discovery
# ─────────────────────────────────────────────────────────────────────────────

def find_audio_devices():
    """
    Discovers the best devices for capturing:
      1. Your voice   → physical microphone via sounddevice
      2. System audio → WASAPI loopback via soundcard (captures ALL app audio:
                        YouTube, Zoom, Teams, VLC, etc. regardless of headphone state)

    Returns:
        mic_idx     (int|None)  : sounddevice index for the microphone
        sc_loopback (sc.Microphone|None) : soundcard loopback object for system audio
    """
    # Ensure Windows COM is initialized on the calling thread for WASAPI
    try:
        ctypes.windll.ole32.CoInitialize(None)
    except Exception:
        pass
    # ── Microphone (sounddevice default) ─────────────────────────────────────
    mic_idx = None
    try:
        mic_idx = sd.default.device[0]
        devices = sd.query_devices()
        print(f"[+] Microphone: index {mic_idx} = {devices[mic_idx].get('name')}")
    except Exception as e:
        print(f"[-] Default microphone lookup failed: {e}")
        mic_idx = None

    # ── System Audio Loopback (soundcard WASAPI) ──────────────────────────────
    # KEY: We use sc.default_speaker() to find whichever output Windows is
    # currently routing audio through — this automatically follows:
    #   • Headphones when plugged in   → Headphone (Realtek® Audio)
    #   • Speakers when no headphones  → Speaker (Realtek® Audio)
    sc_loopback = None
    try:
        # Get the currently active Windows audio output
        default_spk = sc.default_speaker()
        print(f"[+] Active audio output: {default_spk.name}")

        # Find its matching loopback capture device
        all_loopbacks = sc.all_microphones(include_loopback=True)
        all_speaker_names = {s.name for s in sc.all_speakers()}
        loopback_devices = [m for m in all_loopbacks if m.name in all_speaker_names]

        # Match by name to the default speaker — this is the one Windows plays audio through
        matched = next((m for m in loopback_devices if m.name == default_spk.name), None)

        if matched:
            sc_loopback = matched
            print(f"[+] System Audio Loopback -> {sc_loopback.name} (matched default output)")
        elif loopback_devices:
            # Fallback: use first available loopback speaker
            sc_loopback = loopback_devices[0]
            print(f"[+] System Audio Loopback -> {sc_loopback.name} (fallback, could not match default)")
        else:
            print("[-] No loopback speaker devices found.")
    except Exception as e:
        print(f"[-] Soundcard loopback discovery failed: {e}")
        sc_loopback = None

    return mic_idx, sc_loopback


# ─────────────────────────────────────────────────────────────────────────────
#  Shared audio helpers
# ─────────────────────────────────────────────────────────────────────────────

def _fit_block(block, size):
    """Pad or trim a 1-D numpy array to exactly `size` samples."""
    block = np.asarray(block).flatten()
    if len(block) < size:
        return np.pad(block, (0, size - len(block)))
    return block[:size]


def _safe_rms(arr):
    """Returns RMS of a float array as a safe finite Python float."""
    arr = np.asarray(arr, dtype=np.float64)
    if arr.size == 0:
        return 0.0
    val = float(np.sqrt(np.mean(arr ** 2)))
    return val if np.isfinite(val) else 0.0


def _normalize_audio(audio_int16):
    """
    Peak-normalise int16 audio to ~73% of full scale (target peak = 24 000).
    Boost is capped at 40× so pure silence / noise floors are not amplified.
    """
    float_audio = audio_int16.astype(np.float64)
    max_val = np.max(np.abs(float_audio))
    if max_val > 50.0:
        norm_factor = min(40.0, 24000.0 / max_val)
        float_audio = float_audio * norm_factor
        print(f"[+] Audio normalised: {norm_factor:.2f}×")
    return np.clip(float_audio, -32768, 32767).astype(np.int16)


class AudioStreamMixer:
    """
    Synchronously mixes two independent audio streams (Microphone and WASAPI Loopback).
    Maintains sample-accurate alignment, preventing clock drift or zero-insertion stutter.
    """
    def __init__(self, block_size=512, loopback_weight=1.2):
        self.block_size = block_size
        self.loopback_weight = loopback_weight
        self.mic_buf = np.empty(0, dtype=np.int16)
        self.loop_buf = np.empty(0, dtype=np.int16)

    def feed_mic(self, samples: np.ndarray):
        if samples is not None and len(samples) > 0:
            flat = np.asarray(samples).flatten().astype(np.int16)
            self.mic_buf = np.append(self.mic_buf, flat)

    def feed_loopback(self, samples: np.ndarray):
        if samples is not None and len(samples) > 0:
            flat = np.asarray(samples).flatten().astype(np.int16)
            self.loop_buf = np.append(self.loop_buf, flat)

    def get_mixed_blocks(self, dual_mode=True):
        """
        Extracts synchronized, mixed audio blocks of length `block_size`.
        Returns list of tuples: (mixed_block_int16, active_rms_float)
        """
        blocks = []
        if dual_mode:
            # Prevent clock drift buildup (> 0.5s = 8000 samples at 16kHz)
            if len(self.mic_buf) > 8000 and len(self.loop_buf) < 1000:
                self.mic_buf = self.mic_buf[-2000:]
            elif len(self.loop_buf) > 8000 and len(self.mic_buf) < 1000:
                self.loop_buf = self.loop_buf[-2000:]

            n = min(len(self.mic_buf), len(self.loop_buf))
            num_blocks = n // self.block_size
            if num_blocks > 0:
                k = num_blocks * self.block_size
                m_slice = self.mic_buf[:k]
                l_slice = self.loop_buf[:k]
                self.mic_buf = self.mic_buf[k:]
                self.loop_buf = self.loop_buf[k:]

                for i in range(0, k, self.block_size):
                    m_b = m_slice[i:i + self.block_size].astype(np.float32)
                    l_b = l_slice[i:i + self.block_size].astype(np.float32)
                    m_rms = _safe_rms(m_b)
                    l_rms = _safe_rms(l_b)
                    active_rms = max(m_rms, l_rms)

                    # Dynamic voice isolation:
                    # If loopback (interviewer / YouTube) has speech and mic is low ambient noise:
                    if l_rms > 100 and m_rms < 85:
                        mixed_f = l_b
                    # If mic (candidate voice) has speech and loopback is quiet:
                    elif m_rms > 100 and l_rms < 85:
                        mixed_f = m_b
                    else:
                        mixed_f = m_b + (l_b * self.loopback_weight)

                    mixed_i16 = np.clip(mixed_f, -32768, 32767).astype(np.int16)
                    blocks.append((mixed_i16, active_rms))
        else:
            active_buf = self.mic_buf if len(self.mic_buf) > 0 else self.loop_buf
            num_blocks = len(active_buf) // self.block_size
            if num_blocks > 0:
                k = num_blocks * self.block_size
                slice_data = active_buf[:k]
                if len(self.mic_buf) > 0:
                    self.mic_buf = self.mic_buf[k:]
                else:
                    self.loop_buf = self.loop_buf[k:]
                for i in range(0, k, self.block_size):
                    b = slice_data[i:i + self.block_size]
                    rms = _safe_rms(b.astype(np.float32))
                    blocks.append((b, rms))

        return blocks


def _loopback_capture_thread(sc_mic, samplerate, block_size, loopback_q, stop_event):
    """
    Background thread that continuously reads from a soundcard loopback mic.
    Captures stereo channels, averages to mono, and applies broadcast headroom scaling
    to compensate for Windows hardware volume attenuation on headphones.
    """
    # Initialise Windows COM for this thread (required by soundcard/WASAPI)
    ctypes.windll.ole32.CoInitialize(None)
    try:
        channels = [0, 1] if getattr(sc_mic, 'channels', 1) >= 2 else 1
        with sc_mic.recorder(samplerate=samplerate, channels=channels, blocksize=block_size) as recorder:
            print(f"[+] Soundcard loopback thread started: {sc_mic.name} (channels={channels})")
            while not stop_event.is_set():
                # record() blocks for one blocksize worth of audio
                data = recorder.record(numframes=block_size)  # shape (block_size, channels)
                mono_float = np.mean(data, axis=1) if (data.ndim > 1 and data.shape[1] > 1) else data.flatten()
                # Apply 8.0x digital gain to match microphone level (Windows attenuates loopback on headphones)
                mono_int16 = np.clip(mono_float * 32767.0 * 8.0, -32768, 32767).astype(np.int16)
                loopback_q.put(mono_int16)
    except Exception as e:
        print(f"[-] Loopback capture thread error: {e}")
    finally:
        ctypes.windll.ole32.CoUninitialize()


# ─────────────────────────────────────────────────────────────────────────────
#  Push-to-Talk Worker
# ─────────────────────────────────────────────────────────────────────────────

class SpeechWorker(QThread):
    """
    Push-to-Talk (PTT) recording worker.

    Simultaneously captures:
      • Your microphone (sounddevice)
      • All system audio – YouTube, apps, calls (soundcard WASAPI loopback)

    Mixes both streams synchronously at 16kHz without stutter or zero-insertion,
    normalises amplitude, and transcribes via Google STT.
    """
    started        = pyqtSignal()
    volume_changed = pyqtSignal(float)  # Normalised 0.0 – 1.0 for UI animation
    finished       = pyqtSignal(str)    # Final transcription text
    error          = pyqtSignal(str)    # Error message string

    def __init__(self, sample_rate=16000):
        super().__init__()
        self.sample_rate = sample_rate
        self._is_recording = False
        self.audio_blocks = []

    def stop_recording(self):
        """Stop recording and trigger transcription."""
        self._is_recording = False

    def run(self):
        try:
            ctypes.windll.ole32.CoInitialize(None)
        except Exception:
            pass
        self._is_recording = True
        self.audio_blocks = []
        self.started.emit()

        block_size = 512
        mic_q      = queue.Queue()
        loopback_q = queue.Queue()
        stop_event = threading.Event()
        mixer      = AudioStreamMixer(block_size=block_size, loopback_weight=1.2)

        # Discover devices
        mic_idx, sc_loopback = find_audio_devices()

        # ── Mic callback (sounddevice) ──────────────────────────────────────
        def mic_callback(indata, frames, time_info, status):
            if not self._is_recording:
                return
            if status:
                print(f"[!] Mic status: {status}")
            mono = np.mean(indata, axis=1) if indata.ndim > 1 else indata.flatten()
            mic_q.put(mono)

        opened_dual = False
        loopback_thread = None

        if mic_idx is not None and sc_loopback is not None:
            try:
                # Start soundcard loopback reader in a background thread
                loopback_thread = threading.Thread(
                    target=_loopback_capture_thread,
                    args=(sc_loopback, self.sample_rate, block_size, loopback_q, stop_event),
                    daemon=True
                )
                loopback_thread.start()

                # Open mic stream
                with sd.InputStream(
                    device=mic_idx,
                    channels=1,
                    samplerate=self.sample_rate,
                    blocksize=block_size,
                    dtype='int16',
                    callback=mic_callback
                ):
                    opened_dual = True
                    print("[+] PTT Dual-Stream (Mic + System Audio) ready at 16kHz.")
                    while self._is_recording:
                        while not mic_q.empty():
                            mixer.feed_mic(mic_q.get_nowait())
                        while not loopback_q.empty():
                            mixer.feed_loopback(loopback_q.get_nowait())

                        mixed_blocks = mixer.get_mixed_blocks(dual_mode=True)
                        for mixed_chunk, active_rms in mixed_blocks:
                            self.audio_blocks.append(mixed_chunk)
                            self.volume_changed.emit(min(1.0, float(active_rms) / 1500.0))

                        self.msleep(15)

            except Exception as e:
                print(f"[-] PTT Dual-Stream failed: {e}. Falling back to mic only…")
                opened_dual = False
            finally:
                stop_event.set()

        if not opened_dual:
            stop_event.set()  # ensure loopback thread stops
            # ── Mic-only fallback ───────────────────────────────────────────
            print(f"[*] PTT Mic-Only (device={mic_idx})")

            def callback(indata, frames, time, status):
                if status:
                    print(f"[!] Mic status: {status}")
                if self._is_recording:
                    mono = np.mean(indata, axis=1) if indata.ndim > 1 else indata.flatten()
                    mic_q.put(mono)

            try:
                with sd.InputStream(
                    device=mic_idx,
                    samplerate=self.sample_rate,
                    channels=1,
                    blocksize=block_size,
                    dtype='int16',
                    callback=callback
                ):
                    while self._is_recording:
                        while not mic_q.empty():
                            mixer.feed_mic(mic_q.get_nowait())
                        mixed_blocks = mixer.get_mixed_blocks(dual_mode=False)
                        for mixed_chunk, active_rms in mixed_blocks:
                            self.audio_blocks.append(mixed_chunk)
                            self.volume_changed.emit(min(1.0, float(active_rms) / 1500.0))
                        self.msleep(15)
            except Exception as e:
                self.error.emit(f"Microphone access error: {str(e)}")
                return

        # ── Transcribe ──────────────────────────────────────────────────────
        if not self.audio_blocks:
            self.error.emit("No voice data detected.")
            return

        print("[+] Capture stopped. Transcribing…")
        try:
            full_audio = np.concatenate(self.audio_blocks, axis=0)
            if full_audio.ndim > 1:
                full_audio = full_audio[:, 0]
            full_audio = full_audio.astype(np.int16)

            duration = len(full_audio) / self.sample_rate
            if duration < 0.5:
                self.error.emit("Recording too short. Please speak clearly.")
                return

            full_audio = _normalize_audio(full_audio)

            wav_io = io.BytesIO()
            with wave.open(wav_io, 'wb') as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(self.sample_rate)
                wf.writeframes(full_audio.tobytes())
            wav_io.seek(0)

            recognizer = sr.Recognizer()
            with sr.AudioFile(wav_io) as source:
                audio_data = recognizer.record(source)
            text = recognizer.recognize_google(audio_data)
            self.finished.emit(text)

        except sr.UnknownValueError:
            self.error.emit("Could not recognize your voice. Please try again.")
        except sr.RequestError as e:
            self.error.emit(f"Google speech server error: {e}")
        except Exception as e:
            self.error.emit(f"Audio processing error: {str(e)}")


# ─────────────────────────────────────────────────────────────────────────────
#  Manual Earphone / Meeting Audio Worker (Push-to-Toggle)
# ─────────────────────────────────────────────────────────────────────────────

class ManualDesktopAudioWorker(QThread):
    """
    Manual Earphone / Meeting Audio Recorder Worker.
    
    Captures ONLY system/desktop audio (Google Meet, YouTube, Zoom, Teams)
    through earphones/headphones using WASAPI loopback with 8.0x digital gain.
    Completely ignores room microphone noise.

    Push-to-toggle operation:
      1. Click starts recording continuously without cutting speech mid-sentence.
      2. Click again stops recording, normalizes audio, transcribes the complete question,
         and emits finished(text) or audio_finished(wav_bytes).
    """
    started        = pyqtSignal()
    volume_changed = pyqtSignal(float)
    finished       = pyqtSignal(str)   # Transcribed question text
    audio_finished = pyqtSignal(bytes) # Multimodal audio fallback
    error          = pyqtSignal(str)

    def __init__(self, sample_rate=16000):
        super().__init__()
        self.sample_rate = sample_rate
        self._is_recording = False
        self.audio_blocks = []

    def stop_recording(self):
        """Signals worker to stop capture and begin transcription."""
        self._is_recording = False

    def run(self):
        try:
            ctypes.windll.ole32.CoInitialize(None)
        except Exception:
            pass

        self._is_recording = True
        self.audio_blocks = []
        self.started.emit()

        block_size = 512
        loopback_q = queue.Queue()
        stop_event = threading.Event()

        # Discover active speaker loopback device
        _, sc_loopback = find_audio_devices()

        if sc_loopback is None:
            self.error.emit("No active speaker loopback device found.")
            return

        try:
            loopback_thread = threading.Thread(
                target=_loopback_capture_thread,
                args=(sc_loopback, self.sample_rate, block_size, loopback_q, stop_event),
                daemon=True
            )
            loopback_thread.start()
            print(f"[+] Manual Desktop Listening on: {sc_loopback.name} (Room mic ignored)")

            while self._is_recording:
                while not loopback_q.empty():
                    chunk = loopback_q.get_nowait()
                    self.audio_blocks.append(chunk)
                    rms = _safe_rms(chunk)
                    self.volume_changed.emit(min(1.0, float(rms) / 1000.0))
                self.msleep(15)

        except Exception as e:
            self.error.emit(f"Loopback recording error: {e}")
            return
        finally:
            stop_event.set()

        # ── Transcribe Captured Meeting Audio ────────────────────────────
        if not self.audio_blocks:
            self.error.emit("No audio data was captured.")
            return

        try:
            full_audio = np.concatenate(self.audio_blocks, axis=0)
            if full_audio.ndim > 1:
                full_audio = full_audio[:, 0]
            full_audio = full_audio.astype(np.int16)

            duration = len(full_audio) / float(self.sample_rate)
            if duration < 0.4:
                self.error.emit("Audio recording was too short.")
                return

            full_audio = _normalize_audio(full_audio)

            wav_io = io.BytesIO()
            with wave.open(wav_io, 'wb') as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(self.sample_rate)
                wf.writeframes(full_audio.tobytes())
            wav_bytes = wav_io.getvalue()
            wav_io.seek(0)

            # 1. Fast Google Web Speech
            recognized_text = None
            try:
                recognizer = sr.Recognizer()
                with sr.AudioFile(wav_io) as source:
                    audio_data = recognizer.record(source)
                text = recognizer.recognize_google(audio_data)
                if text and text.strip():
                    recognized_text = text.strip()
            except Exception as stt_err:
                print(f"[*] Google STT fallback to Gemini audio ({stt_err})...")

            if recognized_text:
                self.finished.emit(recognized_text)
            else:
                # 2. Fallback to Gemini Multimodal Audio
                self.audio_finished.emit(wav_bytes)

        except Exception as e:
            self.error.emit(f"Audio processing error: {e}")


# ─────────────────────────────────────────────────────────────────────────────
#  Auto-Pilot (continuous VAD) Worker
# ─────────────────────────────────────────────────────────────────────────────

class AutoPilotSpeechWorker(QThread):
    """
    Continuous Meeting Auto-Pilot Speech Worker.

    Captures system audio + microphone simultaneously using WASAPI loopback.
    VAD detects speech in EITHER the mic OR the system audio stream, so it
    correctly transcribes:
      • Your voice through the microphone
      • Audio from YouTube, Zoom, Teams, any app playing through speakers/headphones

    Automatically slices and transcribes each sentence when silence is detected.
    Provides automatic fallback to Gemini Multimodal Audio if Google Web STT fails.
    """
    started                = pyqtSignal()
    volume_changed         = pyqtSignal(float)
    phrase_completed       = pyqtSignal(str)     # Fast recognized text
    audio_phrase_completed = pyqtSignal(bytes)   # Fallback: WAV bytes for direct Gemini audio
    status_changed         = pyqtSignal(str, str) # (status_text, color_hex)
    error                  = pyqtSignal(str)

    def __init__(self, sample_rate=16000, silence_seconds=0.85, speech_threshold=30, desktop_audio_only=True):
        super().__init__()
        self.sample_rate        = sample_rate
        self.silence_seconds    = silence_seconds
        # In desktop audio mode, silence is ~5 RMS, so 30 RMS captures even quiet voices cleanly
        self.speech_threshold   = speech_threshold if not desktop_audio_only else min(speech_threshold, 30)
        self.desktop_audio_only = desktop_audio_only # When True, ignores physical mic & captures only app/desktop audio
        self._is_running        = False
        self._transcription_threads = []  # Keep refs — prevents GC of running threads

        self.block_size          = 512
        self.chunks_per_second   = self.sample_rate / float(self.block_size)
        self.silent_chunks_limit = max(10, int(self.chunks_per_second * self.silence_seconds))

        self.mic_device_index  = None
        self.sc_loopback       = None

    def stop(self):
        self._is_running = False

    def run(self):
        try:
            ctypes.windll.ole32.CoInitialize(None)
        except Exception:
            pass
        self._is_running = True
        self.started.emit()
        mode_label = "Desktop Audio" if self.desktop_audio_only else "Mic + Desktop"
        self.status_changed.emit(f"Auto-Pilot ACTIVE • Listening to {mode_label}…", "#00ffcc")

        # Re-discover devices every time Auto-Pilot starts so we always
        # capture from whichever output is currently active (speakers / headphones)
        self.mic_device_index, self.sc_loopback = find_audio_devices()

        audio_blocks  = []
        pre_roll      = collections.deque(maxlen=15)
        has_spoken    = False
        silent_chunks = 0
        block_size    = self.block_size

        mic_q      = queue.Queue()
        loopback_q = queue.Queue()
        stop_event = threading.Event()
        mixer      = AudioStreamMixer(block_size=block_size, loopback_weight=1.2)
        max_blocks = int(self.chunks_per_second * 6.0)

        # ── Mode A: Pure Desktop Audio Only (Google Meet, YouTube, Zoom, Teams) ──
        if self.desktop_audio_only and self.sc_loopback is not None:
            try:
                loopback_thread = threading.Thread(
                    target=_loopback_capture_thread,
                    args=(self.sc_loopback, self.sample_rate, block_size, loopback_q, stop_event),
                    daemon=True
                )
                loopback_thread.start()
                print(f"[+] Desktop-Audio-Only listening on: {self.sc_loopback.name} (Room mic ignored)")

                while self._is_running:
                    while not loopback_q.empty():
                        chunk = loopback_q.get_nowait()
                        active_rms = _safe_rms(chunk)
                        self.volume_changed.emit(min(1.0, float(active_rms) / 1000.0))

                        # VAD logic on pure digital desktop audio
                        if active_rms > self.speech_threshold:
                            if not has_spoken:
                                has_spoken = True
                                self.status_changed.emit("Hearing desktop audio…", "#00ffaa")
                                audio_blocks.extend(pre_roll)
                            audio_blocks.append(chunk)
                            silent_chunks = 0
                            
                            # Automatically cut phrase if continuous speech reaches 6 seconds
                            if len(audio_blocks) >= max_blocks:
                                self.status_changed.emit("Processing speech…", "#ffaa00")
                                phrase_blocks = list(audio_blocks)
                                audio_blocks.clear()
                                pre_roll.clear()
                                has_spoken    = False
                                silent_chunks = 0
                                self.transcribe_phrase_async(phrase_blocks)
                        else:
                            if has_spoken:
                                audio_blocks.append(chunk)
                                silent_chunks += 1
                                if silent_chunks >= self.silent_chunks_limit:
                                    self.status_changed.emit("Processing speech…", "#ffaa00")
                                    phrase_blocks = list(audio_blocks)
                                    audio_blocks.clear()
                                    pre_roll.clear()
                                    has_spoken    = False
                                    silent_chunks = 0
                                    self.transcribe_phrase_async(phrase_blocks)
                            else:
                                pre_roll.append(chunk)

                    self.msleep(15)

            except Exception as e:
                print(f"[-] Desktop audio loopback failed: {e}")
            finally:
                stop_event.set()

            self.status_changed.emit("Auto-Pilot Off", "#00ffcc")
            return

        # ── Mode B: Dual Stream (Mic + Desktop) or Mic Fallback ──────────────────
        def mic_callback(indata, frames, time_info, status):
            if not self._is_running:
                return
            if status:
                print(f"[!] Mic status: {status}")
            mono = np.mean(indata, axis=1) if indata.ndim > 1 else indata.flatten()
            mic_q.put(mono)

        opened_dual   = False
        loopback_thread = None

        if self.mic_device_index is not None and self.sc_loopback is not None:
            try:
                loopback_thread = threading.Thread(
                    target=_loopback_capture_thread,
                    args=(self.sc_loopback, self.sample_rate, block_size, loopback_q, stop_event),
                    daemon=True
                )
                loopback_thread.start()

                with sd.InputStream(
                    device=self.mic_device_index,
                    channels=1,
                    samplerate=self.sample_rate,
                    blocksize=block_size,
                    dtype='int16',
                    callback=mic_callback
                ):
                    opened_dual = True
                    print("[+] AutoPilot Dual-Stream (Mic + System Audio) ready at 16kHz.")

                    while self._is_running:
                        while not mic_q.empty():
                            mixer.feed_mic(mic_q.get_nowait())
                        while not loopback_q.empty():
                            mixer.feed_loopback(loopback_q.get_nowait())

                        mixed_blocks = mixer.get_mixed_blocks(dual_mode=True)
                        for mixed_chunk, active_rms in mixed_blocks:
                            self.volume_changed.emit(min(1.0, float(active_rms) / 1500.0))

                            # VAD logic
                            if active_rms > self.speech_threshold:
                                if not has_spoken:
                                    has_spoken = True
                                    self.status_changed.emit("Hearing conversation…", "#00ffaa")
                                    audio_blocks.extend(pre_roll)
                                audio_blocks.append(mixed_chunk)
                                silent_chunks = 0
                            else:
                                if has_spoken:
                                    audio_blocks.append(mixed_chunk)
                                    silent_chunks += 1
                                    if silent_chunks >= self.silent_chunks_limit:
                                        self.status_changed.emit("Processing speech…", "#ffaa00")
                                        phrase_blocks = list(audio_blocks)
                                        audio_blocks.clear()
                                        pre_roll.clear()
                                        has_spoken    = False
                                        silent_chunks = 0
                                        self.transcribe_phrase_async(phrase_blocks)
                                else:
                                    pre_roll.append(mixed_chunk)

                        self.msleep(15)

            except Exception as e:
                print(f"[-] AutoPilot Dual-Stream failed: {e}. Falling back to mic only…")
                opened_dual = False
            finally:
                stop_event.set()

        if not opened_dual:
            stop_event.set()
            # ── Mic-only AutoPilot fallback ─────────────────────────────────
            try:
                print(f"[*] AutoPilot Mic-Only (device={self.mic_device_index})")

                def callback(indata, frames, time, status):
                    if not self._is_running:
                        return
                    if status:
                        print(f"[!] Mic status: {status}")
                    mono = np.mean(indata, axis=1) if indata.ndim > 1 else indata.flatten()
                    mic_q.put(mono)

                with sd.InputStream(
                    device=self.mic_device_index,
                    samplerate=self.sample_rate,
                    channels=1,
                    blocksize=block_size,
                    dtype='int16',
                    callback=callback
                ):
                    print("[+] AutoPilot Mic-Only initialized.")
                    while self._is_running:
                        while not mic_q.empty():
                            mixer.feed_mic(mic_q.get_nowait())

                        mixed_blocks = mixer.get_mixed_blocks(dual_mode=False)
                        for mixed_chunk, active_rms in mixed_blocks:
                            self.volume_changed.emit(min(1.0, float(active_rms) / 1500.0))

                            if active_rms > self.speech_threshold:
                                if not has_spoken:
                                    has_spoken = True
                                    self.status_changed.emit("Hearing conversation…", "#00ffaa")
                                    audio_blocks.extend(pre_roll)
                                audio_blocks.append(mixed_chunk)
                                silent_chunks = 0
                            else:
                                if has_spoken:
                                    audio_blocks.append(mixed_chunk)
                                    silent_chunks += 1
                                    if silent_chunks >= self.silent_chunks_limit:
                                        self.status_changed.emit("Processing speech…", "#ffaa00")
                                        phrase_blocks = list(audio_blocks)
                                        audio_blocks.clear()
                                        pre_roll.clear()
                                        has_spoken    = False
                                        silent_chunks = 0
                                        self.transcribe_phrase_async(phrase_blocks)
                                else:
                                    pre_roll.append(mixed_chunk)

                        self.msleep(15)

            except Exception as e:
                self.error.emit(f"Audio recording failed: {str(e)}")
                self.status_changed.emit("Auto-Pilot Error", "#ff5555")
                return

        self.status_changed.emit("Auto-Pilot Off", "#00ffcc")

    def transcribe_phrase_async(self, phrase_blocks):
        """Spawns a background thread to transcribe a completed audio phrase.
        
        Tries ultra-fast Google Web STT first. If STT encounters accents,
        YouTube background music, or server failure, it immediately forwards
        the raw WAV bytes to Gemini Multimodal Audio so no query is ever lost.
        """
        def _worker():
            try:
                if not phrase_blocks:
                    self.phrase_completed.emit("")
                    return

                full_audio = np.concatenate(phrase_blocks, axis=0)
                if full_audio.ndim > 1:
                    full_audio = full_audio[:, 0]

                duration = len(full_audio) / float(self.sample_rate)
                if duration < 0.5:
                    # Transient noise or glitch, clear status without hanging
                    self.phrase_completed.emit("")
                    return

                full_audio = _normalize_audio(full_audio.astype(np.int16))

                wav_io = io.BytesIO()
                with wave.open(wav_io, 'wb') as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(self.sample_rate)
                    wf.writeframes(full_audio.tobytes())
                wav_bytes = wav_io.getvalue()
                wav_io.seek(0)

                # 1. Fast Google Web Speech
                recognized_text = None
                try:
                    recognizer = sr.Recognizer()
                    with sr.AudioFile(wav_io) as source:
                        audio_data = recognizer.record(source)
                    text = recognizer.recognize_google(audio_data)
                    if text and text.strip():
                        recognized_text = text.strip()
                except Exception as stt_err:
                    print(f"[*] Google STT bypass ({stt_err}), forwarding audio to Gemini...")

                if recognized_text:
                    self.phrase_completed.emit(recognized_text)
                else:
                    # 2. Fallback to Gemini Multimodal Audio
                    self.audio_phrase_completed.emit(wav_bytes)

            except Exception as e:
                print(f"[-] transcribe_phrase_async error: {e}")
                self.phrase_completed.emit("")

        t = threading.Thread(target=_worker, daemon=True)
        t.start()

