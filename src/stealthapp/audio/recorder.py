"""
AudioRecorder — captures microphone and/or WASAPI loopback audio,
performs VAD-based auto-chunking, and emits raw 16 kHz PCM bytes.
"""

from __future__ import annotations

from collections import deque
import platform
import threading
import time
import numpy as np
from PyQt6.QtCore import QObject, pyqtSignal
from stealthapp.core.logger import get_logger

logger = get_logger(__name__)

try:
    import sounddevice as sd
    _HAS_SD = True
except ImportError:
    _HAS_SD = False

try:
    import pyaudiowpatch as pyaudio
    _HAS_PYAUDIO_WPATCH = True
except ImportError:
    pyaudio = None
    _HAS_PYAUDIO_WPATCH = False

try:
    from scipy import signal
    _HAS_SCIPY = True
except ImportError:
    _HAS_SCIPY = False

_WARNED_NO_SCIPY = False

VALID_SOURCE_MODES = ("mic", "system", "both")


def mix_audio_streams(mic_f32: np.ndarray, sys_f32: np.ndarray) -> np.ndarray:
    """Pad shorter buffer to matching sample count and mix safely to float32 [-1, 1]."""
    if len(mic_f32) == 0 and len(sys_f32) == 0:
        return np.empty(0, dtype=np.float32)
    target_len = max(len(mic_f32), len(sys_f32))
    if len(mic_f32) < target_len:
        mic_f32 = np.pad(mic_f32, (0, target_len - len(mic_f32)))
    if len(sys_f32) < target_len:
        sys_f32 = np.pad(sys_f32, (0, target_len - len(sys_f32)))
    return np.clip((mic_f32 + sys_f32) * 0.5, -1.0, 1.0).astype(np.float32)


class _VadChunker:
    """Monitors frame RMS to auto-chunk speech after silence or max duration."""

    def __init__(
        self,
        *,
        continuous: bool = True,
        vad_threshold: float = 0.015,
        silence_secs: float = 1.0,
        max_chunk_secs: float = 5.0,
    ) -> None:
        self.continuous = continuous
        self.vad_threshold = vad_threshold
        self.silence_secs = silence_secs
        self.max_chunk_secs = max_chunk_secs
        self._speech_active = False
        self._chunk_start = 0.0
        self._last_speech = 0.0
        self._frames: list[np.ndarray] = []
        self._pre_roll: deque[np.ndarray] = deque(maxlen=3)

    def feed(self, samples: np.ndarray, now: float) -> np.ndarray | None:
        if len(samples) == 0:
            if self.continuous and self._speech_active:
                if (now - self._last_speech >= self.silence_secs) or (
                    now - self._chunk_start >= self.max_chunk_secs
                ):
                    return self.flush()
            return None

        if not self.continuous:
            self._frames.append(samples)
            return None

        rms = float(np.sqrt(np.mean(samples ** 2)))
        if rms >= self.vad_threshold:
            if not self._speech_active:
                self._speech_active = True
                self._chunk_start = now
                self._frames.extend(self._pre_roll)
                self._pre_roll.clear()
            self._last_speech = now

        if self._speech_active:
            self._frames.append(samples)
            if (now - self._last_speech >= self.silence_secs) or (
                now - self._chunk_start >= self.max_chunk_secs
            ):
                return self.flush()
        else:
            self._pre_roll.append(samples)
        return None

    def flush(self) -> np.ndarray | None:
        if not self._frames:
            self._speech_active = False
            return None
        out = np.concatenate(self._frames)
        self._frames.clear()
        self._pre_roll.clear()
        self._speech_active = False
        return out


class AudioRecorder(QObject):
    # Emits (pcm_bytes: bytes, sample_rate: int) when a chunk is ready
    chunk_ready = pyqtSignal(bytes, int)
    level_changed = pyqtSignal(float)   # 0.0 – 1.0 RMS level for VU meter
    error_occurred = pyqtSignal(str)
    devices_updated = pyqtSignal(list)  # Emits list of available devices

    def __init__(self, config):
        super().__init__()
        self.config = config
        self._target_rate: int = int(config.get("audio_sample_rate", 16000))
        self._chunk_secs: float = float(config.get("audio_chunk_seconds", 5))
        self._continuous_mode: bool = bool(config.get("audio_continuous_mode", True))
        self._vad_threshold: float = float(config.get("audio_vad_threshold", 0.015))
        self._silence_secs: float = float(config.get("audio_silence_seconds", 1.0))

        mode = str(config.get("audio_source_mode", "mic") or "mic").lower()
        self._source_mode: str = mode if mode in VALID_SOURCE_MODES else "mic"

        self._device = config.get("audio_device_index", None)
        self._loopback_device = config.get("audio_loopback_device_index", None)
        self._auto_resample = config.get("audio_auto_resample", True)
        self._recording = False
        self._stream = None
        self._current_device_rate = None
        logger.info(
            f"initialized, target_rate={self._target_rate}, source_mode={self._source_mode}, "
            f"continuous={self._continuous_mode}, chunk_secs={self._chunk_secs}"
        )

    # ── Public API ────────────────────────────────────────────────────────────

    def start(self):
        if self._source_mode in ("mic", "both") and not _HAS_SD:
            self.error_occurred.emit("sounddevice not installed.\nRun: pip install sounddevice")
            return
        if self._source_mode in ("system", "both") and (
            platform.system() != "Windows" or not _HAS_PYAUDIO_WPATCH
        ):
            self.error_occurred.emit(
                "WASAPI system loopback requires Windows and PyAudioWPatch."
            )
            return
        if self._recording:
            return
        self._recording = True
        logger.info(f"start() called (source_mode={self._source_mode})")
        threading.Thread(target=self._record_loop, daemon=True).start()

    def stop(self):
        self._recording = False

    def get_source_mode(self) -> str:
        return self._source_mode

    def set_source_mode(self, mode: str) -> bool:
        mode = (mode or "mic").lower()
        if mode not in VALID_SOURCE_MODES:
            logger.warning(f"Invalid source_mode: {mode}")
            return False
        if self._recording:
            logger.warning("Cannot change source mode while recording")
            return False
        self._source_mode = mode
        self.config.set("audio_source_mode", mode)
        logger.info(f"Source mode set to: {mode}")
        return True

    def is_continuous_mode(self) -> bool:
        return self._continuous_mode

    def set_continuous_mode(self, enabled: bool) -> None:
        self._continuous_mode = bool(enabled)
        self.config.set("audio_continuous_mode", self._continuous_mode)

    @staticmethod
    def list_devices() -> list[dict]:
        """Get detailed list of available microphone input devices."""
        if not _HAS_SD:
            return []
        try:
            devs = sd.query_devices()
            default_input = sd.default.device[0]
            devices = []
            for i, d in enumerate(devs):
                if d["max_input_channels"] > 0:
                    devices.append({
                        "index": i,
                        "name": d["name"],
                        "channels": d["max_input_channels"],
                        "default_rate": int(d.get("default_samplerate", 44100)),
                        "is_default": i == default_input,
                        "is_loopback": False,
                    })
            return devices
        except Exception as e:
            logger.error(f"Failed to list devices: {e}")
            return []

    @staticmethod
    def list_loopback_devices() -> list[dict]:
        """Enumerate WASAPI loopback output devices on Windows via PyAudioWPatch."""
        if platform.system() != "Windows" or not _HAS_PYAUDIO_WPATCH:
            return []
        p = pyaudio.PyAudio()
        devices: list[dict] = []
        try:
            default_idx = None
            try:
                default_lb = p.get_default_wasapi_loopback()
                if default_lb:
                    default_idx = default_lb.get("index")
            except Exception as exc:
                logger.warning(f"Could not query default WASAPI loopback: {exc}")

            for d in p.get_loopback_device_info_generator():
                devices.append({
                    "index": d["index"],
                    "name": d["name"],
                    "channels": int(d.get("maxInputChannels", 2)),
                    "default_rate": int(d.get("defaultSampleRate", 48000)),
                    "is_default": d["index"] == default_idx,
                    "is_loopback": True,
                })
        except Exception as e:
            logger.error(f"Failed to list WASAPI loopback devices: {e}")
        finally:
            p.terminate()
        return devices

    def set_device(self, device_index: int) -> bool:
        """Set the microphone recording device. Returns True if successful."""
        if self._recording:
            logger.warning("Cannot change device while recording")
            return False

        devices = self.list_devices()
        device = next((d for d in devices if d["index"] == device_index), None)
        if not device:
            logger.error(f"Device {device_index} not found")
            return False

        self._device = device_index
        self._current_device_rate = device["default_rate"]
        self.config.set("audio_device_index", device_index)
        logger.info(f"Mic device set to: {device['name']} @ {self._current_device_rate}Hz")
        return True

    def set_loopback_device(self, device_index: int) -> bool:
        """Set the WASAPI loopback device. Returns True if successful."""
        if self._recording:
            logger.warning("Cannot change loopback device while recording")
            return False
        devices = self.list_loopback_devices()
        device = next((d for d in devices if d["index"] == device_index), None)
        if not device:
            logger.error(f"Loopback device {device_index} not found")
            return False
        self._loopback_device = device_index
        self.config.set("audio_loopback_device_index", device_index)
        logger.info(f"Loopback device set to: {device['name']} @ {device['default_rate']}Hz")
        return True

    def get_device_info(self, device_index: int = None) -> dict:
        """Get information about the active device for the current source mode."""
        if self._source_mode == "system":
            return self.get_loopback_device_info(device_index)
        if self._source_mode == "both":
            mic = self._find_mic_device(device_index)
            sys_dev = self.get_loopback_device_info()
            mic_name = mic.get("name", "Mic")
            sys_name = sys_dev.get("name", "System")
            return {"name": f"{mic_name} + {sys_name}", "default_rate": self._target_rate}
        return self._find_mic_device(device_index)

    def _find_mic_device(self, device_index: int = None) -> dict:
        if device_index is None:
            device_index = self._device
        devices = self.list_devices()
        device = next((d for d in devices if d["index"] == device_index), None)
        if device is None:
            device = next((d for d in devices if d.get("is_default")), None)
        return device or {}

    def get_loopback_device_info(self, device_index: int = None) -> dict:
        if device_index is None:
            device_index = self._loopback_device
        devices = self.list_loopback_devices()
        device = next((d for d in devices if d["index"] == device_index), None)
        if device is None:
            device = next((d for d in devices if d.get("is_default")), None)
        return device or {}

    def _resample_audio(self, audio_data: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
        """Resample float32 audio data from source_rate to target_rate."""
        if source_rate == target_rate or len(audio_data) == 0:
            return audio_data.astype(np.float32, copy=False)

        ratio = target_rate / source_rate
        new_length = max(1, int(round(len(audio_data) * ratio)))

        if not _HAS_SCIPY:
            global _WARNED_NO_SCIPY
            if not _WARNED_NO_SCIPY:
                logger.warning("Scipy not available, using linear interpolation resampling")
                _WARNED_NO_SCIPY = True
            indices = np.linspace(0, len(audio_data) - 1, new_length)
            return np.interp(indices, np.arange(len(audio_data)), audio_data).astype(np.float32)

        try:
            return signal.resample(audio_data, new_length).astype(np.float32)
        except Exception as e:
            logger.error(f"Scipy resampling failed: {e}, falling back to simple resampling")
            indices = np.linspace(0, len(audio_data) - 1, new_length)
            return np.interp(indices, np.arange(len(audio_data)), audio_data).astype(np.float32)

    def _emit_chunk(self, pcm_f32: np.ndarray) -> None:
        if len(pcm_f32) == 0:
            return
        clipped = np.clip(pcm_f32, -1.0, 1.0)
        pcm_bytes = (clipped * 32767.0).astype(np.int16).tobytes()
        logger.info(f"Emitting audio chunk: {len(pcm_bytes)} bytes at {self._target_rate}Hz")
        self.chunk_ready.emit(pcm_bytes, self._target_rate)

    # ── Recording loop ────────────────────────────────────────────────────────

    def _record_loop(self):
        mode = self._source_mode
        use_mic = mode in ("mic", "both")
        use_sys = mode in ("system", "both")

        mic_lock = threading.Lock()
        mic_pending: list[np.ndarray] = []
        sys_lock = threading.Lock()
        sys_pending: list[np.ndarray] = []

        mic_stream = None
        pa_inst = None
        sys_stream = None
        mic_rate = self._target_rate
        sys_rate = self._target_rate

        chunker = _VadChunker(
            continuous=self._continuous_mode,
            vad_threshold=self._vad_threshold,
            silence_secs=self._silence_secs,
            max_chunk_secs=self._chunk_secs,
        )

        try:
            if use_mic:
                mic_info = self._find_mic_device()
                mic_rate = int(mic_info.get("default_rate", 44100))

                def mic_callback(indata: np.ndarray, frames: int, time_info, status):
                    if status:
                        logger.warning(f"Mic audio status: {status}")
                    mono = indata[:, 0] if indata.ndim > 1 else indata.flatten()
                    with mic_lock:
                        mic_pending.append(mono.copy())

                mic_stream = sd.InputStream(
                    samplerate=mic_rate,
                    channels=1,
                    dtype="float32",
                    device=self._device,
                    blocksize=1024,
                    callback=mic_callback,
                )
                mic_stream.start()
                logger.info(f"Mic InputStream opened at {mic_rate}Hz")

            if use_sys:
                pa_inst = pyaudio.PyAudio()
                lb_info = self.get_loopback_device_info()
                if not lb_info:
                    lb_info = pa_inst.get_default_wasapi_loopback()
                sys_idx = int(lb_info["index"])
                sys_ch = max(1, int(lb_info.get("channels") or lb_info.get("maxInputChannels", 2)))
                sys_rate = int(lb_info.get("default_rate") or lb_info.get("defaultSampleRate", 48000))

                def sys_callback(in_data, frame_count, time_info, status):
                    if status:
                        logger.warning(f"Loopback audio status: {status}")
                    arr = np.frombuffer(in_data, dtype=np.float32)
                    if sys_ch > 1 and len(arr) >= sys_ch:
                        mono = arr.reshape(-1, sys_ch).mean(axis=1)
                    else:
                        mono = arr
                    with sys_lock:
                        sys_pending.append(mono.copy())
                    return (None, pyaudio.paContinue)

                sys_stream = pa_inst.open(
                    format=pyaudio.paFloat32,
                    channels=sys_ch,
                    rate=sys_rate,
                    input=True,
                    input_device_index=sys_idx,
                    frames_per_buffer=1024,
                    stream_callback=sys_callback,
                )
                sys_stream.start_stream()
                logger.info(f"WASAPI loopback stream opened on idx={sys_idx} ({sys_ch}ch @ {sys_rate}Hz)")

            while self._recording:
                time.sleep(0.1)

                mic_slice = np.empty(0, dtype=np.float32)
                if use_mic:
                    with mic_lock:
                        if mic_pending:
                            mic_slice = np.concatenate(mic_pending)
                            mic_pending.clear()
                    if len(mic_slice) > 0 and self._auto_resample and mic_rate != self._target_rate:
                        mic_slice = self._resample_audio(mic_slice, mic_rate, self._target_rate)

                sys_slice = np.empty(0, dtype=np.float32)
                if use_sys:
                    with sys_lock:
                        if sys_pending:
                            sys_slice = np.concatenate(sys_pending)
                            sys_pending.clear()
                    if len(sys_slice) > 0 and self._auto_resample and sys_rate != self._target_rate:
                        sys_slice = self._resample_audio(sys_slice, sys_rate, self._target_rate)

                if mode == "mic":
                    combined = mic_slice
                elif mode == "system":
                    combined = sys_slice
                else:
                    combined = mix_audio_streams(mic_slice, sys_slice)

                if len(combined) > 0:
                    rms = float(np.sqrt(np.mean(combined ** 2)))
                    self.level_changed.emit(min(rms * 10.0, 1.0))

                ready = chunker.feed(combined, time.monotonic())
                if ready is not None:
                    self._emit_chunk(ready)

            # Flush any remaining buffered speech on stop
            tail = chunker.flush()
            if tail is not None:
                self._emit_chunk(tail)
        except Exception as e:
            logger.error(f"exception in record loop: {e}", exc_info=True)
            self.error_occurred.emit(str(e))
            self._recording = False
        finally:
            if mic_stream is not None:
                try:
                    mic_stream.stop()
                    mic_stream.close()
                except Exception:
                    pass
            if sys_stream is not None:
                try:
                    sys_stream.stop_stream()
                    sys_stream.close()
                except Exception:
                    pass
            if pa_inst is not None:
                try:
                    pa_inst.terminate()
                except Exception:
                    pass
