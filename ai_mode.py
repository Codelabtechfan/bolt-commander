"""Hey BOLT AI mode: wake word, speech-to-text, LLM answers, display scroll.

Settings (API key, provider, model) live only in the app data directory
and are never written to logs. The key is masked whenever it is shown.
"""
from __future__ import annotations

import io
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

from compat import is_android
from mic import SAMPLE_RATE

APP_UA = "BOLT-Commander/1.1.2"


def data_dir():
    """Same app data folder as the rest of BOLT Commander (lazy import to avoid a cycle)."""
    from droid_commander import data_dir as _data_dir
    return _data_dir()

SYSTEM_PROMPT = (
    "You are BOLT, a small Sphero robot. Reply in plain text, under 25 words, "
    "no markdown or lists."
)
WAKE_PHRASES = (
    "hey bolt", "hay bolt", "heybolt", "hey bold", "a bolt", "hey ball",
    "hey bol", "hey boats", "hey both", "hey vault", "hey volt",
)
MAX_LISTEN_S = 8.0
SILENCE_S = 1.2
ANSWER_CHUNK = 25

# Default suggestion: Gemini free-tier key from Google AI Studio.
DEFAULTS = {
    "provider": "gemini",          # gemini | openai
    "api_key": "",
    "base_url": "https://api.groq.com/openai/v1",
    "model": "gemini-2.0-flash",
    "openai_model": "llama-3.1-8b-instant",
    "tts": False,
    "ai_on": False,
    "mic_on": False,
    "mic_device": None,
    "sensitivity": 0.55,           # 0..1, higher = easier wake match
    "cloud_stt": True,
    "speak_answers": False,
    "free_roam": False,
    # Distinct from the Drive-tab LED presets (teal/blue/green/yellow/orange/red/pink/purple/white).
    "led_color": [0, 255, 255],
}

# Attention colour shown on the whole BOLT 8x8 / BOLT+ screen only after "Hey BOLT",
# while the app is listening to the question. Not used while idle or roaming.
AI_LED_PRESETS = [
    ("AI cyan", (0, 255, 255)),
    ("Electric violet", (110, 0, 255)),
    ("Magenta", (255, 0, 220)),
    ("Ice", (140, 230, 255)),
]
DEFAULT_AI_LED = (0, 255, 255)

OPENAI_MODELS_HINT = "llama-3.1-8b-instant (Groq) or gpt-4o-mini (OpenAI)"
GEMINI_MODEL_DEFAULT = "gemini-2.0-flash"
HELP_TEXT = (
    "Free option: get a Google Gemini key (no paid plan needed) at "
    "https://aistudio.google.com/apikey — choose Google Gemini and paste the key. "
    "Or use Groq's free tier at https://console.groq.com/keys with provider "
    "OpenAI-compatible, base URL https://api.groq.com/openai/v1, and a model "
    "such as llama-3.1-8b-instant. OpenRouter, OpenAI, and xAI use the same "
    "OpenAI-compatible option with their own base URL and model."
)

_KEY_PAT = re.compile(
    r"(?i)(?:api[_-]?key|authorization|bearer)\s*[:=]\s*\S+"
    r"|(?<![A-Za-z0-9_])(?:sk-[A-Za-z0-9_\-]{8,}|AIza[0-9A-Za-z_\-]{10,}"
    r"|gsk_[A-Za-z0-9]{8,}|xai-[A-Za-z0-9_\-]{8,})"
)


def settings_path():
    return os.path.join(data_dir(), "ai_settings.json")


def load_settings():
    cfg = dict(DEFAULTS)
    path = settings_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return cfg
        from ui_text import safe_text
        for k, default in DEFAULTS.items():
            if k not in data:
                continue
            val = data[k]
            try:
                if k == "led_color":
                    cfg[k] = list(normalize_led(val))
                elif k == "sensitivity":
                    cfg[k] = max(0.15, min(0.95, float(val)))
                elif k == "mic_device":
                    if val in ("", "default"):
                        cfg[k] = None
                    else:
                        cfg[k] = val
                elif isinstance(default, bool):
                    cfg[k] = bool(val)
                elif isinstance(default, str) or k in ("api_key", "base_url", "model", "openai_model", "provider"):
                    if isinstance(val, (bytes, bytearray)):
                        from ui_text import decode_clipboard
                        cfg[k] = decode_clipboard(val)
                    else:
                        cfg[k] = safe_text("" if val is None else str(val))
                else:
                    cfg[k] = val
            except Exception:
                cfg[k] = default
        prov = str(cfg.get("provider") or "gemini").lower().strip()
        cfg["provider"] = prov if prov in ("gemini", "openai") else "gemini"
    except FileNotFoundError:
        pass
    except Exception:
        # Corrupt or unreadable file: keep defaults and do not crash.
        pass
    return cfg


def save_settings(cfg):
    path = settings_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({k: cfg.get(k, DEFAULTS[k]) for k in DEFAULTS}, f, indent=2)
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return True
    except Exception:
        return False


def mask_key(key):
    try:
        from ui_text import safe_text
        key = safe_text(key or "").strip()
    except Exception:
        key = (key or "").replace("\x00", "").strip()
    if not key:
        return ""
    if len(key) <= 8:
        return "•" * len(key)
    return key[:4] + "•" * max(4, len(key) - 8) + key[-4:]


def redact(text, stored_key=""):
    if text is None:
        return text
    s = str(text)
    if stored_key:
        k = stored_key.strip()
        if k and k in s:
            s = s.replace(k, mask_key(k) or "***")
    return _KEY_PAT.sub("***", s)


def _http_json(url, payload=None, headers=None, timeout=25, method=None, raw=None, form=None):
    hdrs = {"User-Agent": APP_UA, "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    data = None
    if raw is not None:
        data = raw
    elif form is not None:
        data = form
    elif payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method or ("POST" if data is not None else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            ctype = resp.headers.get("Content-Type") or ""
            if "application/json" in ctype or (body[:1] in (b"{", b"[")):
                return json.loads(body.decode("utf-8", "replace")), None
            return body, None
    except urllib.error.HTTPError as e:
        err = e.read().decode("utf-8", "replace")[:400]
        return None, "HTTP %s: %s" % (e.code, redact(err))
    except Exception as e:
        return None, redact(str(e))


def _wav_from_pcm16(pcm, rate=16000):
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


# ---------- LLM ----------

def _gemini_url(model, key, method="generateContent"):
    model = (model or GEMINI_MODEL_DEFAULT).strip()
    return (
        "https://generativelanguage.googleapis.com/v1beta/models/%s:%s?key=%s"
        % (model, method, key)
    )


def ask_llm(cfg, prompt):
    key = (cfg.get("api_key") or "").strip()
    if not key:
        return None, "No API key. Open AI settings and paste one."
    provider = (cfg.get("provider") or "gemini").lower()
    prompt = (prompt or "").strip()
    if not prompt:
        return None, "Nothing to ask."
    if provider == "gemini":
        url = _gemini_url(cfg.get("model") or GEMINI_MODEL_DEFAULT, key)
        payload = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"maxOutputTokens": 80, "temperature": 0.5},
        }
        data, err = _http_json(url, payload, timeout=30)
        if err:
            return None, err
        try:
            parts = data["candidates"][0]["content"]["parts"]
            text = " ".join(p.get("text") or "" for p in parts).strip()
        except Exception:
            text = ""
        if not text:
            return None, "Gemini returned an empty answer."
        return _clean_answer(text), None
    # OpenAI-compatible (OpenAI, Groq, OpenRouter, xAI, ...)
    base = (cfg.get("base_url") or "https://api.openai.com/v1").rstrip("/")
    model = (cfg.get("openai_model") or cfg.get("model") or "gpt-4o-mini").strip()
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "max_tokens": 80,
        "temperature": 0.5,
    }
    data, err = _http_json(
        base + "/chat/completions",
        payload,
        headers={"Authorization": "Bearer " + key},
        timeout=30,
    )
    if err:
        return None, err
    try:
        text = (data["choices"][0]["message"]["content"] or "").strip()
    except Exception:
        text = ""
    if not text:
        return None, "The model returned an empty answer."
    return _clean_answer(text), None


def test_llm(cfg):
    return ask_llm(cfg, "Reply with exactly two words: BOLT ready")


def _clean_answer(text):
    text = re.sub(r"[*`#_]+", "", text or "")
    text = re.sub(r"\s+", " ", text).strip()
    # Hard cap so a runaway reply cannot flood the queue.
    if len(text) > 240:
        text = text[:237].rsplit(" ", 1)[0] + "..."
    return text


# ---------- STT ----------

def transcribe_cloud(cfg, pcm, rate=16000):
    """Whisper-style or Gemini audio transcription. Returns (text, error)."""
    key = (cfg.get("api_key") or "").strip()
    if not key:
        return None, "No API key for cloud speech-to-text."
    wav = _wav_from_pcm16(pcm, rate)
    provider = (cfg.get("provider") or "gemini").lower()
    if provider == "gemini":
        import base64
        model = cfg.get("model") or GEMINI_MODEL_DEFAULT
        url = _gemini_url(model, key)
        payload = {
            "contents": [{
                "role": "user",
                "parts": [
                    {"text": "Transcribe the spoken English exactly. Reply with only the words you hear."},
                    {"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(wav).decode("ascii")}},
                ],
            }],
            "generationConfig": {"maxOutputTokens": 120, "temperature": 0},
        }
        data, err = _http_json(url, payload, timeout=40)
        if err:
            return None, err
        try:
            parts = data["candidates"][0]["content"]["parts"]
            text = " ".join(p.get("text") or "" for p in parts).strip()
        except Exception:
            text = ""
        return (text or None), (None if text else "Gemini heard nothing.")
    # OpenAI-compatible /audio/transcriptions (Groq Whisper, OpenAI Whisper)
    base = (cfg.get("base_url") or "https://api.openai.com/v1").rstrip("/")
    boundary = "----BoltCommander%d" % int(time.time() * 1000)
    model = "whisper-large-v3" if "groq.com" in base else "whisper-1"
    parts = []
    def field(name, value, filename=None, ctype=None):
        head = '--%s\r\nContent-Disposition: form-data; name="%s"' % (boundary, name)
        if filename:
            head += '; filename="%s"' % filename
        head += "\r\n"
        if ctype:
            head += "Content-Type: %s\r\n" % ctype
        head += "\r\n"
        if isinstance(value, bytes):
            return head.encode("utf-8") + value + b"\r\n"
        return (head + str(value) + "\r\n").encode("utf-8")
    body = field("model", model) + field("file", wav, "speech.wav", "audio/wav") + (
        "--%s--\r\n" % boundary
    ).encode("utf-8")
    data, err = _http_json(
        base + "/audio/transcriptions",
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "multipart/form-data; boundary=%s" % boundary,
        },
        raw=body,
        timeout=40,
    )
    if err:
        return None, err
    if isinstance(data, dict):
        text = (data.get("text") or "").strip()
        return (text or None), (None if text else "Transcription was empty.")
    return None, "Unexpected transcription response."


_vosk_lock = threading.Lock()
_vosk_model = None
_vosk_model_error = ""
VOSK_URL = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
VOSK_DIRNAME = "vosk-model-small-en-us-0.15"


def vosk_model_dir():
    return os.path.join(data_dir(), "models", VOSK_DIRNAME)


def vosk_ready():
    d = vosk_model_dir()
    return os.path.isdir(d) and os.path.isfile(os.path.join(d, "am", "final.mdl"))


def _ensure_vosk_model(log=None):
    global _vosk_model, _vosk_model_error
    if is_android():
        return None, "Vosk is not used on Android."
    if _vosk_model is not None:
        return _vosk_model, None
    with _vosk_lock:
        if _vosk_model is not None:
            return _vosk_model, None
        try:
            import vosk  # noqa: F401
        except Exception as e:
            _vosk_model_error = (
                "Offline wake word isn't in this install. "
                "Use Push to talk (hold V) with a cloud API key."
            )
            if log:
                try:
                    log("Vosk is not available: %s" % e)
                except Exception:
                    pass
            return None, _vosk_model_error
        if not vosk_ready():
            err = _download_vosk(log)
            if err:
                _vosk_model_error = err
                return None, err
        try:
            import vosk
            vosk.SetLogLevel(-1)
            _vosk_model = vosk.Model(vosk_model_dir())
            return _vosk_model, None
        except Exception as e:
            _vosk_model_error = str(e)
            return None, _vosk_model_error


def _download_vosk(log=None):
    dest_root = os.path.join(data_dir(), "models")
    os.makedirs(dest_root, exist_ok=True)
    zip_path = os.path.join(dest_root, VOSK_DIRNAME + ".zip")
    try:
        if log:
            log("Downloading offline speech model (one-time, about 40 MB)...")
        req = urllib.request.Request(VOSK_URL, headers={"User-Agent": APP_UA})
        with urllib.request.urlopen(req, timeout=120) as resp, open(zip_path, "wb") as f:
            while True:
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                f.write(chunk)
        import zipfile
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(dest_root)
        try:
            os.remove(zip_path)
        except OSError:
            pass
        if not vosk_ready():
            return "The speech model downloaded but looks incomplete."
        if log:
            log("Offline speech model ready.")
        return None
    except Exception as e:
        return "Could not download the offline speech model: %s" % e


def transcribe_vosk(pcm, rate=16000):
    model, err = _ensure_vosk_model()
    if err:
        return None, err
    try:
        import json as _json
        import vosk
        rec = vosk.KaldiRecognizer(model, rate)
        rec.SetWords(True)
        # Feed in modest chunks
        step = rate * 2  # 1 s
        for i in range(0, len(pcm), step):
            rec.AcceptWaveform(pcm[i:i + step])
        data = _json.loads(rec.FinalResult() or "{}")
        text = (data.get("text") or "").strip()
        return (text or None), (None if text else "Heard nothing.")
    except Exception as e:
        return None, str(e)


def transcribe_pcm(cfg, pcm, rate=16000, prefer_cloud=False):
    if not pcm or len(pcm) < rate:  # < 0.5 s
        return None, "Recording was too short."
    if not is_android() and not prefer_cloud:
        text, err = transcribe_vosk(pcm, rate)
        if text:
            return text, None
        if cfg.get("cloud_stt"):
            t2, e2 = transcribe_cloud(cfg, pcm, rate)
            if t2:
                return t2, None
            return None, err or e2
        return None, err
    if cfg.get("cloud_stt", True):
        return transcribe_cloud(cfg, pcm, rate)
    return None, "Cloud speech-to-text is turned off and no offline engine is available."


# ---------- wake word ----------

def _norm_speech(s):
    s = (s or "").lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def split_wake(text, sensitivity=0.55):
    """If `text` contains a Hey BOLT variant, return (matched, remainder)."""
    s = _norm_speech(text)
    if not s:
        return False, ""
    phrases = list(WAKE_PHRASES)
    if sensitivity >= 0.7:
        phrases += ("hey b", "bolt", "hey bolt commander")
    for p in phrases:
        if s == p or s.startswith(p + " "):
            rest = s[len(p):].strip() if s.startswith(p) else ""
            if p == "bolt" and sensitivity < 0.85:
                # bare "bolt" is only a wake at high sensitivity when it starts the phrase
                if not s.startswith("bolt"):
                    continue
            return True, rest
        idx = (" " + s + " ").find(" " + p + " ")
        if idx >= 0:
            rest = s[idx + len(p):].strip()
            # remainder starts after the phrase; drop a leading " "
            if rest.startswith(" "):
                rest = rest[1:]
            # reconstruct properly
            at = s.find(p)
            rest = s[at + len(p):].strip()
            return True, rest
    return False, ""


# ---------- answers on the matrix ----------

def chunk_for_matrix(text, limit=ANSWER_CHUNK):
    text = _clean_answer(text)
    if not text:
        return []
    words = text.split(" ")
    chunks, cur = [], ""
    for w in words:
        if not cur:
            if len(w) <= limit:
                cur = w
            else:
                chunks.append(w[:limit])
                cur = w[limit:]
                while len(cur) > limit:
                    chunks.append(cur[:limit])
                    cur = cur[limit:]
            continue
        if len(cur) + 1 + len(w) <= limit:
            cur = cur + " " + w
        else:
            chunks.append(cur)
            cur = w if len(w) <= limit else ""
            if len(w) > limit:
                rest = w
                while len(rest) > limit:
                    chunks.append(rest[:limit])
                    rest = rest[limit:]
                cur = rest
    if cur:
        chunks.append(cur)
    return chunks


# ---------- TTS (optional) ----------

def speak(text, log=None):
    text = (text or "").strip()
    if not text:
        return
    if is_android():
        try:
            from jnius import autoclass
            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            TextToSpeech = autoclass("android.speech.tts.TextToSpeech")
            Locale = autoclass("java.util.Locale")
            act = PythonActivity.mActivity
            # Reuse a process-wide engine when possible.
            eng = getattr(speak, "_android_tts", None)
            if eng is None:
                eng = TextToSpeech(act, None)
                speak._android_tts = eng
            try:
                eng.setLanguage(Locale.US)
            except Exception:
                pass
            eng.speak(text, TextToSpeech.QUEUE_FLUSH, None, "bolt-ai")
            return
        except Exception as e:
            if log:
                log("Speak skipped: %s" % e)
            return
    try:
        import pyttsx3
        eng = getattr(speak, "_desktop_tts", None)
        if eng is None:
            eng = pyttsx3.init()
            speak._desktop_tts = eng
        eng.say(text)
        eng.runAndWait()
    except Exception:
        pass


# ---------- Android SpeechRecognizer ----------

class AndroidListener:
    """Background recognizer used for wake word + question capture on Android."""

    def __init__(self, on_partial, on_final, on_rms, on_error, log=None):
        self.on_partial = on_partial
        self.on_final = on_final
        self.on_rms = on_rms
        self.on_error = on_error
        self.log = log or (lambda s: None)
        self._rec = None
        self._listener = None
        self._want = False
        self._starting = False

    def available(self):
        try:
            from jnius import autoclass
            SpeechRecognizer = autoclass("android.speech.SpeechRecognizer")
            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            act = PythonActivity.mActivity
            return bool(SpeechRecognizer.isRecognitionAvailable(act))
        except Exception:
            return False

    def start(self):
        self._want = True
        self._start_now()

    def stop(self):
        self._want = False
        rec = self._rec
        self._rec = None
        if rec is None:
            return

        def _cancel():
            try:
                rec.cancel()
            except Exception:
                pass
            try:
                rec.destroy()
            except Exception:
                pass

        _run_on_ui(_cancel)

    def _start_now(self):
        if not self._want or self._starting:
            return
        self._starting = True

        def _go():
            try:
                from jnius import autoclass, PythonJavaClass, java_method
                SpeechRecognizer = autoclass("android.speech.SpeechRecognizer")
                RecognizerIntent = autoclass("android.speech.RecognizerIntent")
                Intent = autoclass("android.content.Intent")
                PythonActivity = autoclass("org.kivy.android.PythonActivity")
                act = PythonActivity.mActivity
                rec = SpeechRecognizer.createSpeechRecognizer(act)
                owner = self

                class Listener(PythonJavaClass):
                    __javainterfaces__ = ["android/speech/RecognitionListener"]
                    __javacontext__ = "app"

                    @java_method("(Landroid/os/Bundle;)V")
                    def onReadyForSpeech(self, params):
                        pass

                    @java_method("(Landroid/os/Bundle;)V")
                    def onBeginningOfSpeech(self):
                        pass

                    @java_method("(F)V")
                    def onRmsChanged(self, rmsdB):
                        try:
                            # Typical values are about -2..10; map into 0..1.
                            v = (float(rmsdB) + 2.0) / 12.0
                            owner.on_rms(max(0.0, min(1.0, v)))
                        except Exception:
                            pass

                    @java_method("([B)V")
                    def onBufferReceived(self, buffer):
                        pass

                    @java_method("()V")
                    def onEndOfSpeech(self):
                        pass

                    @java_method("(I)V")
                    def onError(self, error):
                        try:
                            owner.on_error(int(error))
                        except Exception:
                            pass
                        owner._restart_later()

                    @java_method("(Landroid/os/Bundle;)V")
                    def onResults(self, results):
                        try:
                            owner._emit(results, final=True)
                        except Exception:
                            pass
                        owner._restart_later()

                    @java_method("(Landroid/os/Bundle;)V")
                    def onPartialResults(self, results):
                        try:
                            owner._emit(results, final=False)
                        except Exception:
                            pass

                    @java_method("(ILandroid/os/Bundle;)V")
                    def onEvent(self, eventType, params):
                        pass

                listener = Listener()
                rec.setRecognitionListener(listener)
                intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
                intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL,
                                RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                intent.putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, True)
                intent.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 3)
                try:
                    intent.putExtra("android.speech.extra.DICTATION_MODE", True)
                except Exception:
                    pass
                rec.startListening(intent)
                self._rec = rec
                self._listener = listener
            except Exception as e:
                try:
                    self.on_error(str(e))
                except Exception:
                    pass
            finally:
                self._starting = False

        _run_on_ui(_go)

    def _emit(self, bundle, final):
        try:
            from jnius import autoclass
            SpeechRecognizer = autoclass("android.speech.SpeechRecognizer")
            arr = bundle.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
            if arr is None:
                return
            n = arr.size()
            texts = [arr.get(i) for i in range(n)]
        except Exception:
            return
        if not texts:
            return
        best = texts[0] or ""
        if final:
            self.on_final(best, texts)
        else:
            self.on_partial(best, texts)

    def _restart_later(self):
        if not self._want:
            return

        def _again():
            time.sleep(0.25)
            if self._want:
                self._start_now()

        threading.Thread(target=_again, name="bolt-sr-restart", daemon=True).start()


def _run_on_ui(fn):
    try:
        from jnius import autoclass, PythonJavaClass, java_method
        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        act = PythonActivity.mActivity

        class R(PythonJavaClass):
            __javainterfaces__ = ["java/lang/Runnable"]
            __javacontext__ = "app"

            @java_method("()V")
            def run(self):
                try:
                    fn()
                except Exception:
                    pass

        act.runOnUiThread(R())
    except Exception:
        try:
            fn()
        except Exception:
            pass




# ---------- attention lights (only after Hey BOLT, while listening) ----------

def normalize_led(value):
    try:
        rgb = tuple(int(c) for c in value[:3])
        if len(rgb) == 3 and all(0 <= c <= 255 for c in rgb):
            return rgb
    except Exception:
        pass
    return DEFAULT_AI_LED


def led_in_drive_presets(rgb):
    try:
        import bots
        drive = {tuple(c) for _n, c in bots.LED_COLORS}
        return tuple(rgb) in drive
    except Exception:
        return False


def snapshot_matrix(brain):
    """Best-effort copy of the current 8x8 drawing so we can restore it."""
    ed = getattr(brain, "_mx_editor", None)
    if ed is not None and hasattr(ed, "grid"):
        try:
            return [row[:] for row in ed.grid]
        except Exception:
            return None
    return None


def apply_attention_lights(brain, rgb):
    """Fill the whole display and front/back LEDs. Call only in the post-wake listen/think state."""
    if brain is None:
        return
    rgb = normalize_led(rgb)
    if getattr(brain, "_ai_led_saved", None) is None:
        brain._ai_led_saved = {
            "led": tuple(getattr(brain.d, "led_color", (0, 200, 180)) or (0, 200, 180)),
            "matrix": snapshot_matrix(brain),
        }
    try:
        if hasattr(brain.d, "lights"):
            brain.d.lights(rgb)
    except Exception:
        pass
    try:
        if hasattr(brain.d, "matrix_cmd"):
            brain.d.matrix_cmd(("fill", rgb))
    except Exception:
        pass


def restore_lights(brain):
    """Put back the LEDs and display from before attention, if we changed them."""
    if brain is None:
        return
    saved = getattr(brain, "_ai_led_saved", None)
    brain._ai_led_saved = None
    if not saved:
        return
    try:
        if hasattr(brain.d, "lights"):
            brain.d.lights(saved.get("led") or (0, 200, 180))
    except Exception:
        pass
    grid = saved.get("matrix")
    try:
        if grid is not None and hasattr(brain.d, "matrix_cmd"):
            brain.d.matrix_cmd(("frame", grid))
        elif hasattr(brain.d, "matrix_cmd"):
            brain.d.matrix_cmd(("clear",))
    except Exception:
        pass


# ---------- session (wake word, PTT, ask, answer) ----------

IDLE = "idle"
LISTENING = "listening"      # capturing the question after wake / PTT
THINKING = "thinking"
SPEAKING = "speaking"        # scrolling / TTS in progress


class AiSession:
    """Owns the Hey BOLT loop. The app calls tick() from the main loop."""

    def __init__(self, mic, get_cfg, set_cfg, log, stop_bots, queue_scroll,
                 on_update=None, request_mic_perm=None, on_abort=None):
        self.mic = mic
        self.get_cfg = get_cfg
        self.set_cfg = set_cfg
        self.log = log
        self.stop_bots = stop_bots
        self.queue_scroll = queue_scroll
        self.on_update = on_update or (lambda: None)
        self.request_mic_perm = request_mic_perm
        self.on_abort = on_abort or (lambda: None)
        self.state = IDLE
        self.heard = ""
        self.answer = ""
        self.status = "AI is off."
        self.error = ""
        self._lock = threading.Lock()
        self._worker = None
        self._android = None
        self._wake_rec = None
        self._ptt = False
        self._ptt_started = 0.0
        self._listen_started = 0.0
        self._last_voice = 0.0
        self._pcm = bytearray()
        self._vosk_ok = False
        self._vosk_tried = False
        self._last_partial = ""
        self._want_mic = False
        self._want_wake = False
        self.enabled = False
        self._wake_tick_t = 0.0

    def set_enabled(self, on, mic_on=True):
        self.enabled = bool(on)
        if on and mic_on:
            self._start_listening()
        else:
            self._stop_listening(keep_ptt=False)
            if not on:
                self.state = IDLE
                self.status = "AI is off."
                try:
                    self.on_abort()
                except Exception:
                    pass
        self.on_update()

    def is_busy(self):
        """True from Hey BOLT / PTT until the answer has finished scrolling."""
        return self.state in (LISTENING, THINKING, SPEAKING)

    def is_attention(self):
        """True only while we have the user's attention after the wake/PTT (listen + think)."""
        return self.state in (LISTENING, THINKING)

    def _cfg(self):
        return self.get_cfg() or {}

    def _start_listening(self):
        self._want_mic = True
        self._want_wake = True
        if self.request_mic_perm:
            try:
                self.request_mic_perm()
            except Exception:
                pass
        cfg = self._cfg()
        if not self.mic.running:
            ok = self.mic.start(cfg.get("mic_device"))
            if not ok and self.mic.error:
                self.error = self.mic.error
                self.status = "Mic failed: %s" % self.mic.error
                self.log("Mic failed: %s" % self.mic.error)
        if is_android():
            self._start_android()
        else:
            self._prepare_vosk()
        if self.state == IDLE:
            self.status = "Listening for Hey BOLT." if self.enabled else "Mic on."

    def _stop_listening(self, keep_ptt=False):
        self._want_wake = False
        if not keep_ptt:
            self._want_mic = False
            if is_android() and self._android:
                try:
                    self._android.stop()
                except Exception:
                    pass
                self._android = None
            # Keep the PortAudio stream only if the UI still wants a level meter.
            cfg = self._cfg()
            if not cfg.get("mic_on"):
                self.mic.stop()
        self._wake_rec = None

    def _prepare_vosk(self):
        if self._vosk_tried or is_android():
            return
        self._vosk_tried = True

        def _job():
            model, err = _ensure_vosk_model(self.log)
            self._vosk_ok = model is not None
            if err and not self._vosk_ok:
                self.status = err
                try:
                    self.log(err)
                except Exception:
                    pass
            else:
                if self.enabled:
                    self.status = "Listening for Hey BOLT."
            self.on_update()

        threading.Thread(target=_job, name="bolt-vosk", daemon=True).start()

    def _start_android(self):
        if self._android is not None:
            return
        listener = AndroidListener(
            on_partial=self._on_android_partial,
            on_final=self._on_android_final,
            on_rms=self.mic.set_level,
            on_error=self._on_android_error,
            log=self.log,
        )
        if not listener.available():
            self.status = (
                "Android speech recognition is not available on this device. "
                "Use push-to-talk with a cloud API key."
            )
            self.log("SpeechRecognizer not available; PTT/cloud STT only.")
            return
        self._android = listener
        listener.start()
        self.status = "Listening for Hey BOLT." if self.enabled else "Mic on."

    def _on_android_error(self, code):
        # 6 = speech timeout, 7 = no match, 8 = busy: just restart.
        if code in (6, 7, 8, 5):
            return
        if code == 9:
            self.error = "Microphone permission is needed for AI mode."
        elif code == 3:
            self.error = "Audio recording failed. Check the microphone permission."

    def _on_android_partial(self, text, _all):
        self._last_partial = text or ""
        if self.state == LISTENING:
            self.heard = text or self.heard
            self.on_update()
            return
        if self.state != IDLE or not self.enabled:
            return
        hit, rest = split_wake(text, self._cfg().get("sensitivity", 0.55))
        if hit:
            self._begin_question(rest, source="wake")

    def _on_android_final(self, text, _all):
        if self.state == LISTENING:
            self._finish_question(text)
            return
        if self.state != IDLE or not self.enabled:
            return
        hit, rest = split_wake(text, self._cfg().get("sensitivity", 0.55))
        if hit:
            if rest:
                self._begin_question(rest, source="wake", already_final=True)
            else:
                self._begin_question("", source="wake")

    def push_to_talk(self, down):
        """Hold-to-talk. Starts on press, finishes on release."""
        if down:
            if self._ptt:
                return
            self._ptt = True
            if self.state in (THINKING, SPEAKING):
                return
            self._begin_question("", source="ptt")
        else:
            if not self._ptt:
                return
            self._ptt = False
            if self.state == LISTENING:
                # Finish with whatever we have (desktop PCM or last Android partial).
                if is_android():
                    text = self._last_partial or self.heard
                    self._finish_question(text)
                else:
                    self._finish_from_pcm()

    def _begin_question(self, already, source="wake", already_final=False):
        with self._lock:
            if self.state in (THINKING, SPEAKING):
                return
            self.state = LISTENING
            self.heard = already or ""
            self.answer = ""
            self.error = ""
            self._listen_started = time.time()
            self._last_voice = time.time()
            self._pcm = bytearray()
            if not is_android():
                self.mic.clear()
        try:
            self.stop_bots()
        except Exception as e:
            self.log("Stop for AI failed: %s" % e)
        if source == "wake":
            self.status = "Yes? Listening..."
            self.log("Hey BOLT — stopped and listening.")
        else:
            self.status = "Push-to-talk: listening..."
            self.log("Push-to-talk — listening.")
        self.on_update()
        if already_final and (already or "").strip():
            self._finish_question(already)
            return
        if already and len(already.split()) >= 3:
            # The question arrived in the same utterance as the wake word.
            self._finish_question(already)

    def _finish_question(self, text):
        text = (text or "").strip()
        # If this came after a wake word, strip a leftover wake phrase.
        hit, rest = split_wake(text, self._cfg().get("sensitivity", 0.55))
        if hit:
            text = rest or text
        with self._lock:
            if self.state != LISTENING:
                return
            self.heard = text
            if not text:
                self.state = IDLE
                self.status = "I didn't catch that. Try again."
                self._run_abort(); self.on_update()
                return
            self.state = THINKING
            self.status = "Thinking..."
        self.on_update()
        self._ask(text)

    def _finish_from_pcm(self):
        pcm = self.mic.read_recent(MAX_LISTEN_S)
        if self._pcm:
            pcm = bytes(self._pcm) if len(self._pcm) > len(pcm or b"") else pcm
        with self._lock:
            if self.state != LISTENING:
                return
            self.state = THINKING
            self.status = "Thinking..."
        self.on_update()

        def _job():
            text, err = transcribe_pcm(self._cfg(), pcm or b"", prefer_cloud=False)
            if not text:
                self.state = IDLE
                self.status = err or "I didn't catch that."
                self.error = err or ""
                self.log(self.status)
                self._run_abort(); self.on_update()
                return
            hit, rest = split_wake(text, self._cfg().get("sensitivity", 0.55))
            if hit and rest:
                text = rest
            self.heard = text
            self._ask(text)

        threading.Thread(target=_job, name="bolt-stt", daemon=True).start()

    def _ask(self, text):
        self.heard = text
        self.status = "Thinking..."
        self.on_update()

        def _job():
            answer, err = ask_llm(self._cfg(), text)
            if not answer:
                self.state = IDLE
                self.status = err or "No answer."
                self.error = err or ""
                self.log("AI error: %s" % (err or "empty"))
                self._run_abort(); self.on_update()
                return
            self.answer = answer
            self.state = SPEAKING
            self.status = "Answer: " + answer
            self.log("AI: " + answer)
            try:
                self.queue_scroll(answer)
            except Exception as e:
                self.log("Could not scroll the answer on the BOLT: %s" % e)
            if self._cfg().get("speak_answers") or self._cfg().get("tts"):
                try:
                    speak(answer, log=self.log)
                except Exception:
                    pass
            # Stay in SPEAKING briefly so the user can read it, then go back to listen.
            time.sleep(0.4)
            self.state = IDLE
            if self.enabled:
                self.status = "Listening for Hey BOLT."
            self.on_update()

        threading.Thread(target=_job, name="bolt-llm", daemon=True).start()

    def test_key(self, done=None):
        def _job():
            text, err = test_llm(self._cfg())
            if done:
                try:
                    done(text, err)
                except Exception:
                    pass

        threading.Thread(target=_job, name="bolt-test-ai", daemon=True).start()

    def tick(self):
        """Called from the UI loop: silence detection for desktop listen-after-wake."""
        if self.state != LISTENING:
            return
        if self._ptt:
            return
        now = time.time()
        if is_android():
            if now - self._listen_started > MAX_LISTEN_S or (
                now - self._listen_started > 1.6 and now - self._last_voice > SILENCE_S
                and not (self._last_partial or self.heard)
            ):
                self._finish_question(self._last_partial or self.heard)
            elif self._last_partial or self.heard:
                self._last_voice = now
            return
        level = self.mic.level
        # Sensitivity: lower threshold when sensitivity is high.
        sens = float(self._cfg().get("sensitivity") or 0.55)
        thresh = 0.035 - (sens * 0.02)
        if level >= max(0.008, thresh):
            self._last_voice = now
        if now - self._listen_started > MAX_LISTEN_S or now - self._last_voice > SILENCE_S:
            if now - self._listen_started < 0.45:
                return
            self._finish_from_pcm()

    def desktop_wake_tick(self):
        """Feed recent mic audio through Vosk and look for Hey BOLT."""
        if is_android() or not self.enabled or self.state != IDLE:
            return
        if not self._vosk_ok:
            return
        pcm = self.mic.read_recent(2.2)
        if not pcm or len(pcm) < SAMPLE_RATE:
            return
        # Cheap gate so we don't hammer the recognizer on silence.
        if self.mic.level < 0.01:
            return
        chunk = self.mic.read_new()
        if not chunk:
            return
        try:
            import json as _json
            import vosk
            if self._wake_rec is None:
                model, err = _ensure_vosk_model()
                if err:
                    return
                rec = vosk.KaldiRecognizer(model, SAMPLE_RATE)
                rec.SetWords(True)
                self._wake_rec = rec
            rec = self._wake_rec
            got_final = rec.AcceptWaveform(chunk)
            text = ""
            if got_final:
                try:
                    text = (_json.loads(rec.Result() or "{}").get("text") or "").strip()
                except Exception:
                    text = ""
            if not text:
                try:
                    text = (_json.loads(rec.PartialResult() or "{}").get("partial") or "").strip()
                except Exception:
                    text = ""
            if not text:
                return
            self._last_partial = text
            hit, rest = split_wake(text, self._cfg().get("sensitivity", 0.55))
            if hit:
                self._wake_rec = None
                self._begin_question(rest, source="wake")
        except Exception:
            self._wake_rec = None

    def _run_abort(self):
        try:
            self.on_abort()
        except Exception:
            pass

    def cancel(self):
        self._ptt = False
        if self.state == LISTENING:
            self.state = IDLE
            self.status = "Cancelled."
            self._run_abort()
            self.on_update()

