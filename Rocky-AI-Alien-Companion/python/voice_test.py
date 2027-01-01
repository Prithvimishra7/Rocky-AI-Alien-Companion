"""
voice_test.py - STEP 2: the alien HEARS you  (speech -> text with faster-whisper)

  py voice_test.py              press ENTER, talk, press ENTER again -> your words as text
  py voice_test.py --chat       same, but your words also go to Zib (alien_chat.py) and it replies
  py voice_test.py --list       show microphones          --mic 3   use microphone number 3
  py voice_test.py --model base.en   smaller / faster model (default: small.en)

Install once:   py -m pip install faster-whisper sounddevice numpy
The speech model downloads on the first run (~480 MB for small.en) into  ..\\AI\\whisper_models
"""

import argparse
import os
import sys
import threading
import time

import numpy as np
import sounddevice as sd

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL_DIR = os.path.join(HERE, "..", "AI", "whisper_models")    # keeps everything in your AI folder
RATE = 16000                                                     # whisper wants 16 kHz mono


def _add_nvidia_dlls():
    """GPU support on Windows: if you installed  nvidia-cublas-cu12  and  nvidia-cudnn-cu12  with pip,
    their DLLs live inside site-packages\\nvidia\\...\\bin. Tell Windows where to find them."""
    if os.name != "nt":
        return
    import site
    for base in site.getsitepackages() + [site.getusersitepackages()]:
        nv = os.path.join(base, "nvidia")
        if not os.path.isdir(nv):
            continue
        for sub in os.listdir(nv):
            b = os.path.join(nv, sub, "bin")
            if os.path.isdir(b):
                os.add_dll_directory(b)
                os.environ["PATH"] = b + os.pathsep + os.environ.get("PATH", "")


def _warm_up(m):
    """the first transcription is always slow (setup). Do it now, not while you wait for an answer."""
    list(m.transcribe(np.zeros(RATE, np.float32), language="en")[0])
    return m


def load_model(name):
    from faster_whisper import WhisperModel
    os.makedirs(MODEL_DIR, exist_ok=True)
    _add_nvidia_dlls()
    try:
        m = _warm_up(WhisperModel(name or "small.en", device="cuda", compute_type="float16",
                                  download_root=MODEL_DIR))
        print("[ears] using the NVIDIA GPU (model %s)" % (name or "small.en"))
        return m
    except Exception as e:
        cpu_name = name or "base.en"            # on the CPU the smaller model is ~3x faster
        print("[ears] GPU not available (%s)" % str(e).splitlines()[0][:70])
        print("[ears] -> using the CPU with model %s" % cpu_name)
        threads = max(4, (os.cpu_count() or 8) // 2)
        return _warm_up(WhisperModel(cpu_name, device="cpu", compute_type="int8",
                                     cpu_threads=threads, download_root=MODEL_DIR))


class Recorder:
    """The mic stream stays open the whole time (re-opening it is what gave '0.0 s audio');
    audio is only kept between start() and stop()."""

    def __init__(self, mic=None):
        self.chunks = []
        self.active = False
        if mic is not None:
            try:
                info = sd.query_devices(mic)
                ok = info["max_input_channels"] > 0
            except Exception:
                info, ok = None, False
            if not ok:
                print("[ears] device %s is not a microphone%s -> using the default microphone"
                      % (mic, " (%s)" % info["name"] if info else ""))
                mic = None
        name = sd.query_devices(mic if mic is not None else sd.default.device[0])["name"]
        print("[ears] microphone:", name)
        self.stream = sd.InputStream(samplerate=RATE, channels=1, dtype="float32",
                                     device=mic, callback=self._cb)
        self.stream.start()

    def _cb(self, data, frames, t, status):
        if self.active:
            self.chunks.append(data.copy())

    def start(self):
        self.chunks = []
        self.active = True

    def stop(self):
        time.sleep(0.15)                 # keep the last word
        self.active = False
        if not self.chunks:
            return np.zeros(0, np.float32)
        return np.concatenate(self.chunks)[:, 0]

    def close(self):
        self.stream.stop()
        self.stream.close()


def transcribe(model, audio):
    if len(audio) < RATE * 0.3:
        return ""
    peak = float(np.abs(audio).max())
    if peak < 0.01:
        print("[ears] that was almost silent - is the right microphone selected? (try --list)")
        return ""
    audio = audio / peak * 0.9                                   # normalise quiet mics
    segments, _ = model.transcribe(audio, language="en", beam_size=1, vad_filter=True,
                                   condition_on_previous_text=False)
    return " ".join(s.text.strip() for s in segments).strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true", help="list microphones")
    ap.add_argument("--mic", type=int, default=None, help="microphone number from --list")
    ap.add_argument("--model", default="", help="tiny.en / base.en / small.en (default: small.en on GPU, base.en on CPU)")
    ap.add_argument("--chat", action="store_true", help="send what you say to Zib")
    args = ap.parse_args()

    if args.list:
        print(sd.query_devices())
        print("\nInput devices have 'in' > 0. Default input:", sd.default.device[0])
        return

    chat = mem = None
    if args.chat:
        sys.path.insert(0, HERE)
        import alien_chat as chat
        mem = chat.load_memory()

    print("[ears] loading the speech model (first time downloads it) ...")
    model = load_model(args.model)
    rec = Recorder(args.mic)
    print("\nPress ENTER to start talking, ENTER again to stop.  Type q + ENTER to quit.\n")

    while True:
        if input("[ENTER = talk] ").strip().lower() == "q":
            break
        rec.start()
        print("  listening... (ENTER to stop)")
        input()
        audio = rec.stop()
        t0 = time.time()
        text = transcribe(model, audio)
        print("  You said: %s   (%.1f s audio, understood in %.2f s)"
              % (text or "(nothing)", len(audio) / RATE, time.time() - t0))
        if text and chat is not None:
            t1 = time.time()
            try:
                say, mood = chat.chat_once(mem, text)
                print("  Zib (%s): %s   (%.2f s)\n" % (mood, say, time.time() - t1))
            except Exception as e:
                print("  [chat error] Is Ollama running?", e)
    rec.close()


if __name__ == "__main__":
    main()
