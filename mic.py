"""Microphone capture and level metering for BOLT Commander.

Desktop (Windows / Linux) uses PortAudio via sounddevice.
Android / Chromebook uses the system SpeechRecognizer for listening
(and AudioRecord only when we need a raw clip for cloud transcription).
"""
from __future__ import annotations

import collections
import threading
import time

from compat import is_android

SAMPLE_RATE = 16000
CHANNELS = 1
BLOCK = 1600  # 100 ms at 16 kHz


def _rms(samples):
    if not samples:
        return 0.0
    try:
        import numpy as np
        a = np.frombuffer(samples, dtype="int16").astype("float32")
        if a.size == 0:
            return 0.0
        return float((a * a).mean() ** 0.5 / 32768.0)
    except Exception:
        # Fallback without numpy
        n = len(samples) // 2
        if n <= 0:
            return 0.0
        import struct
        acc = 0.0
        for i in range(n):
            v = struct.unpack_from("<h", samples, i * 2)[0]
            acc += v * v
        return (acc / n) ** 0.5 / 32768.0


class Mic:
    """Cross-platform mic handle. Safe to construct when no hardware is present."""

    def __init__(self):
        self._lock = threading.Lock()
        self._stream = None
        self._running = False
        self._level = 0.0
        self._device = None
        self._buf = collections.deque(maxlen=50)  # ~5 s of 100ms blocks
        self._error = ""
        self._android_recorder = None
        self._seen = 0

    def devices(self):
        """Return a list of {id, name} input devices. Android returns a single default."""
        if is_android():
            return [{"id": "default", "name": "Default microphone"}]
        try:
            import sounddevice as sd
            out = []
            seen = set()
            for i, dev in enumerate(sd.query_devices()):
                if int(dev.get("max_input_channels") or 0) <= 0:
                    continue
                try:
                    from ui_text import safe_text
                    name = safe_text(dev.get("name") or "Mic %d" % i)
                except Exception:
                    name = str(dev.get("name") or "Mic %d" % i).replace("\x00", "")
                if name in seen:
                    continue
                seen.add(name)
                out.append({"id": i, "name": name})
            if not out:
                out = [{"id": None, "name": "Default microphone"}]
            return out
        except Exception as e:
            self._error = str(e)
            return [{"id": None, "name": "Default microphone"}]

    def start(self, device=None):
        self.stop()
        self._error = ""
        self._device = device
        self._level = 0.0
        self._buf.clear()
        if is_android():
            # Level comes from SpeechRecognizer / a short AudioRecord probe.
            self._running = True
            return True
        try:
            import sounddevice as sd
            kwargs = dict(samplerate=SAMPLE_RATE, channels=CHANNELS, dtype="int16",
                          blocksize=BLOCK, callback=self._sd_callback)
            if device is not None and device != "default":
                try:
                    kwargs["device"] = int(device)
                except (TypeError, ValueError):
                    kwargs["device"] = device
            self._stream = sd.InputStream(**kwargs)
            self._stream.start()
            self._running = True
            return True
        except Exception as e:
            self._error = str(e)
            self._running = False
            return False

    def _sd_callback(self, indata, frames, time_info, status):
        try:
            raw = bytes(indata) if not hasattr(indata, "tobytes") else indata.tobytes()
            with self._lock:
                self._buf.append(raw)
                inst = _rms(raw)
                self._level = (self._level * 0.7) + (inst * 0.3)
        except Exception:
            pass

    def stop(self):
        self._running = False
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        rec, self._android_recorder = self._android_recorder, None
        if rec is not None:
            try:
                rec.stop()
                rec.release()
            except Exception:
                pass

    @property
    def running(self):
        return self._running

    @property
    def error(self):
        return self._error

    @property
    def level(self):
        return max(0.0, min(1.0, self._level))

    def set_level(self, value):
        """Android SpeechRecognizer RMS hook."""
        try:
            v = float(value)
        except (TypeError, ValueError):
            return
        self._level = max(0.0, min(1.0, v))

    def read_recent(self, seconds=4.0):
        """Return concatenated int16 mono PCM from the last `seconds`."""
        need = int(SAMPLE_RATE * 2 * seconds)
        with self._lock:
            data = b"".join(self._buf)
        return data[-need:]

    def clear(self):
        with self._lock:
            self._buf.clear()
            self._level = 0.0
            self._seen = 0

    def read_new(self):
        """Return int16 PCM appended since the last read_new/clear, if any."""
        with self._lock:
            data = b"".join(self._buf)
            seen = getattr(self, "_seen", 0)
            if seen > len(data):
                seen = 0
            chunk = data[seen:]
            self._seen = len(data)
            return chunk
