"""
alien_brain.py - ALIEN personality edition (ALL 3 modes in one file)

Webcam -> MediaPipe -> this file -> Godot (UDP, 3D model)
                                 -> ESP32 (USB serial: OLED face + LCD text + buttons)
                                 -> speakers: the alien talks (sung through chords)

MODES (keyboard in the webcam window, or ESP32 buttons 1/2/3):
  1 = TALK       hand signs -> reactions  +  QUIZ: it asks questions, you answer with thumbs
                 (thumbs are BACKWARDS on its planet: thumbs DOWN = YES, thumbs UP = NO)
  2 = CHALLENGE  copy the stick figure before time runs out, score + streaks (11 poses)
  3 = MIRROR     it copies your arms + body.  CLAP -> it bounces.  DANCE METER -> party spin.
                 Every ~25 s: FREEZE game (stand still to win)
  R = restart challenge     Q = quit

VOICE
  Windows text-to-speech pushed through a CHORD VOCODER, so every word is sung by a chord.
  First run creates the voice files in the  alien_voice  folder (about 20 seconds, in the background).

RUN:
  python brain.py                         (no ESP32)
  python brain.py --port COM5             (with ESP32 on COM5, running display_bridge.ino)
  python brain.py --say "Hello human"     (just test the voice, no camera)
  python brain.py --no-speech             (chord sounds only)      --mute  (silent)

NEEDS (same folder as this file):
  pose_landmarker_lite.task
  gesture_recognizer.task
pip install mediapipe opencv-python numpy sounddevice pyserial
"""

import argparse
import hashlib
import json
import math
import os
import queue
import random
import socket
import subprocess
import sys
import textwrap
import threading
import time
import wave

import cv2
import numpy as np
import mediapipe as mp
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision

try:
    import sounddevice as sd
except Exception:
    sd = None

try:
    import serial
except Exception:
    serial = None


# =====================================================================
# SETTINGS - change these if needed
# =====================================================================
HERE = os.path.dirname(os.path.abspath(__file__))
POSE_MODEL = os.path.join(HERE, "pose_landmarker_lite.task")
GESTURE_MODEL = os.path.join(HERE, "gesture_recognizer.task")
MEMORY_FILE = os.path.join(HERE, "memory.json")
VOICE_DIR = os.path.join(HERE, "rocky_voice")

GODOT_ADDR = ("127.0.0.1", 4242)
SEND_HZ = 30

# Which limb of the NEW model copies which of YOUR arms (limb1 = front right, limb5 = front left when you
# look at the model from the front). Find out with the Godot test keys (hold 1-5 in the Godot window).
RIGHT_ARM_LIMB = "limb1"
LEFT_ARM_LIMB = "limb5"

MAX_LIFT = 120.0     # limb lift (degrees) when your arm is straight UP
LIFT_CURVE = 1.7     # >1 = gentle for slanted arms, strong only near fully up (1.0 = straight line)
UPPER_GAIN = 0.7     # (old setting, kept for reference) degrees of limb swing per degree of arm raise (arm down = 0 = the model's rest pose)
LOWER_GAIN = 0.6     # how strongly elbow bend moves the lower part
SWING_GAIN = 1.0     # arm reaching toward the camera -> limb turns toward you (1.0 = same angle)
USE_3D_ARMS = True   # ACCURACY: measure arms in 3D (fixes arms pointing at the camera looking "down")
LEAN_SIGN = 1.0      # set to -1.0 if the body leans the wrong way
MIN_VIS = 0.5

# Landmark numbers (MediaPipe Pose)
L_SHOULDER, R_SHOULDER = 11, 12
L_ELBOW, R_ELBOW = 13, 14
L_WRIST, R_WRIST = 15, 16
L_HIP, R_HIP = 23, 24
CONNECTIONS = [(L_SHOULDER, L_ELBOW), (L_ELBOW, L_WRIST), (R_SHOULDER, R_ELBOW),
               (R_ELBOW, R_WRIST), (L_SHOULDER, R_SHOULDER), (L_HIP, R_HIP),
               (L_SHOULDER, L_HIP), (R_SHOULDER, R_HIP)]

MODE_NAMES = {1: "TALK", 2: "TRAINING", 3: "MIRROR DANCE", 4: "AI CHAT", 5: "SONG DANCE"}


# =====================================================================
# ALIEN'S PERSONALITY: curious, warm-hearted alien science buddy.
# Original Project Hail Mary-inspired dialogue: short, curious, joyful,
# loyal, and fascinated by humans, stars, science, and teamwork.
# L() registers voice lines for the chord vocoder.
# =====================================================================
LINE_MOOD = {}


def L(text, mood="neutral"):
    assert not any(c in text for c in '"$`'), "keep lines simple (no quotes / $ / backtick)"
    LINE_MOOD[text] = mood
    return text


# Mode 1: gesture -> (message on screen, mood, reaction, chord sound, what it says)
# Alien logic: thumbs DOWN means YES; thumbs UP means NO.
REACTIONS = {
    "Thumb_Down": ("YES! AMAZE!", "happy", "nod", "yes", L("Yes! Amaze, amaze, amaze! Human answer is good!", "happy")),
    "Thumb_Up": ("NO? I LEARN!", "confused", "headshake", "no", L("No? Interesting. Alien learn. Why no, Grace?", "confused")),
    "Open_Palm": ("HELLO, HUMAN!", "happy", "wave", "hello", L("Hello, human! Alien happy you are here. We do science together?", "happy")),
    "Closed_Fist": ("FRIEND FIST BUMP!", "excited", "bump", "happy", L("AMAZE! AMAZE! AMAZE! HUMAN FRIEND! FIST MY BUMP!", "excited")),
    "Pointing_Up": ("LOOK! STARS!", "confused", "point", "point", L("You point at stars? Stars are beautiful. We must save stars!", "confused")),
    "Victory": ("AMAZE! SUCCESS!", "happy", "vee", "happy", L("Amaze! You did it! Alien very proud of human friend!", "happy")),
    "ILoveYou": ("FRIENDSHIP!", "excited", "cheer", "love", L("Alien feel friendship. Human friend is best friend!", "excited")),
    "JAZZ": ("HAPPY DANCE!", "excited", "wiggle", "excited", L("Music! Dance! Amaze! Alien dance with Grace!", "excited")),
}
FRIEND_GESTURE = "Closed_Fist"

SAY_MODE = {1: L("Hello, Grace! Alien has many questions. You have questions too?", "happy"),
            2: L("Training mission! We learn, we improve, we save the stars!", "excited"),
            3: L("Alien copy human movements. This is fun. Amaze!", "happy")}
SAY_MODE[4] = L("AI chat mode! Just talk to me, human friend.", "excited")
SAY_MODE[5] = L("Dance mode! Music, please!", "excited")
SAY_OK = [L("Amaze! That was correct! Alien very happy!", "happy"),
          L("Good work, Grace. Human brain is impressive!", "happy"),
          L("We solve problem together. This is how friends work!", "excited"),
          L("Success! Alien celebrate with happy noise!", "happy")]
SAY_SLOW = [L("Wait. Alien need more time to think. Thinking is important!", "confused"),
            L("Not enough time. We try again, together, yes?", "confused")]
SAY_OVER = L("Mission pause. Not mission end. We can try again, Grace!", "confused")
SAY_DANCE = L("Human dance is strange and wonderful. AMAZE!", "excited")
SAY_LOST = L("Grace? Human friend? Alien cannot see you. Where did you go?", "confused")
SAY_BACK = L("Grace is back! Alien happy! Amaze, amaze, amaze!", "excited")
SAY_BEST = L("Best human friend! Alien gives many happy sounds!", "excited")
SAY_START = L("Alien ready! Questions ready! Stars waiting!", "happy")

# Extra alien personality: spontaneous thoughts and the signature DIRTY catchphrase.
# These are deliberately short so they work well with the existing voice renderer.
ALIEN_RANDOM_LINES = [
    L("AMAZE! AMAZE! AMAZE! HUMAN FRIEND!", "excited"),
    L("DIRTY! DIRTY! DIRTY! WHAT IS HAPPENING?!", "confused"),
    L("WHY HUMANS HAVE SO MANY SHOES?", "confused"),
    L("I AM NOT A TOASTER! I AM ALIEN!", "happy"),
    L("SCIENCE! SCIENCE! MY BRAIN IS SPARKLING!", "excited"),
    L("DIRTY! DIRTY! DIRTY! HUMAN, EXPLAIN THIS MYSTERY!", "confused"),
    L("DO STARS HAVE FRIENDS? I HOPE YES!", "curious"),
    L("ZORP ZORP! BLORP AMAZE!", "happy"),
    L("HUMAN! I HAVE IMPORTANT QUESTION! WHY PILLOWS?", "curious"),
    L("DIRTY! DIRTY! DIRTY! MY ALIEN BRAIN IS CONFUSED!", "confused"),
    L("FIST MY BUMP! TEAMWORK IS POWERFUL!", "excited"),
    L("FIVE MORE SPACE MINUTES. PLEASE.", "sleep"),
]

# Mode 1 quiz: (question, correct answer). Answer with thumbs: DOWN = yes, UP = no.
QUIZ = [(L(q, "neutral"), a) for q, a in [
    ("Question: Is fire hot, Grace?", True),
    ("Question: Can fish ride bicycles?", False),
    ("Question: Is the Sun a star? Amaze if yes!", True),
    ("Question: Do humans have three heads?", False),
    ("Question: Can teamwork solve difficult problems?", True),
    ("Question: Can a cat pilot a spaceship?", False),
    ("Question: Do stars make their own light?", True),
    ("Question: Is ice hot?", False),
    ("Question: Do cows lay eggs?", False),
    ("Question: Can friends help save the world?", True),
]]
SAY_QUIZ_OK = L("Correct! Amaze! Human knowledge grows!", "happy")
SAY_QUIZ_BAD = L("Incorrect. This is okay. Alien also learns by trying!", "confused")
SAY_QUIZ_LATE = L("Time finished. Question still interesting. We try another!", "confused")

# Mode 3 extras
SAY_CLAP = L("Clap detected! Alien hears celebration!", "happy")
SAY_PARTY = L("Dance party! Amaze! Alien is very happy!", "excited")
SAY_FREEZE = L("Freeze, Grace! Alien detects movement. Be still, friend!", "excited")
SAY_FREEZE_OK = L("Perfect stillness! Human control is amaze!", "happy")
SAY_FREEZE_BAD = L("Movement detected! No problem. We try again, friend!", "confused")

# =====================================================================
# Small helpers
# =====================================================================
def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def angle_between(v1, v2):
    l1, l2 = math.hypot(*v1), math.hypot(*v2)
    if l1 == 0 or l2 == 0:
        return None
    c = clamp((v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2), -1.0, 1.0)
    return math.degrees(math.acos(c))


def vec(a, b):
    return (b.x - a.x, b.y - a.y)


def visible(*lms):
    return all(lm.visibility >= MIN_VIS for lm in lms)


def arm_angles(lms, s, e, w, h):
    """(raise, elbow): raise 0 = arm down, 90 = sideways, 180 = up.
    elbow 180 = straight."""
    S, E, W, H = lms[s], lms[e], lms[w], lms[h]
    if not visible(S, E, W):
        return None, None
    down = vec(S, H) if visible(H) else (0.0, 1.0)        # hips out of view -> use straight down
    return angle_between(down, vec(S, E)), angle_between(vec(E, S), vec(E, W))


def upper_angle(raise_deg):
    """arm raise (0 down .. 180 up) -> limb lift. Curved: a slanted arm only lifts the limb a little."""
    r = clamp(raise_deg / 180.0, 0.0, 1.0)
    return MAX_LIFT * r ** LIFT_CURVE


def lower_angle(elbow_deg):
    return (180.0 - elbow_deg) * LOWER_GAIN


# =====================================================================
# Tracking (pose + hands)
# =====================================================================
class Tracker:
    def __init__(self):
        self.pose = vision.PoseLandmarker.create_from_options(
            vision.PoseLandmarkerOptions(
                base_options=mp_python.BaseOptions(model_asset_path=POSE_MODEL),
                running_mode=vision.RunningMode.VIDEO,
                num_poses=1))
        self.gest = vision.GestureRecognizer.create_from_options(
            vision.GestureRecognizerOptions(
                base_options=mp_python.BaseOptions(model_asset_path=GESTURE_MODEL),
                running_mode=vision.RunningMode.VIDEO,
                num_hands=2))
        self.last_ts = 0
        self.hip_avg = None
        self.prev = None
        self.energy = 0.0
        self.stand_y = None             # shoulder height when you stand normally (for crouch)
        self.swing = {"l": 0.0, "r": 0.0}

    def _ts(self):
        ts = int(time.monotonic() * 1000)
        if ts <= self.last_ts:
            ts = self.last_ts + 1
        self.last_ts = ts
        return ts

    def process(self, frame, want_gestures):
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
        ts = self._ts()
        res = self.pose.detect_for_video(img, ts)
        lms = res.pose_landmarks[0] if res.pose_landmarks else None
        world = res.pose_world_landmarks[0] if getattr(res, "pose_world_landmarks", None) else None

        gestures, hands = [], []
        if want_gestures:
            g = self.gest.recognize_for_video(img, ts)
            for cats in g.gestures:
                if cats and cats[0].score >= 0.6:
                    gestures.append(cats[0].category_name)
                else:
                    gestures.append("None")
            hands = g.hand_landmarks
        return self._measure(lms, world), gestures, hands

    def _arm3d(self, side, world, lms, s, e, w):
        """ACCURACY: raise / elbow / reach from MediaPipe's 3D points (metres, hips = centre).
        raise 0 = arm down, 90 = level (sideways OR pointing at the camera), 180 = up.
        reach 0 = arm to the side, +90 = pointing straight at the camera, -90 = behind you."""
        if world is None or not visible(lms[s], lms[e], lms[w]):
            return None
        S, E, W = world[s], world[e], world[w]
        ux, uy, uz = E.x - S.x, E.y - S.y, E.z - S.z            # upper arm
        fx, fy, fz = W.x - E.x, W.y - E.y, W.z - E.z            # forearm
        lu = math.sqrt(ux * ux + uy * uy + uz * uz)
        lf = math.sqrt(fx * fx + fy * fy + fz * fz)
        if lu < 1e-4 or lf < 1e-4:
            return None
        raise_deg = math.degrees(math.acos(clamp(uy / lu, -1.0, 1.0)))     # y points DOWN in MediaPipe
        bend = clamp((-ux * fx - uy * fy - uz * fz) / (lu * lf), -1.0, 1.0)
        elbow_deg = math.degrees(math.acos(bend))                           # 180 = straight
        reach = math.degrees(math.atan2(-uz, abs(ux) + 1e-6))                # toward the camera = +
        reach *= clamp(math.sin(math.radians(raise_deg)) * 1.6, 0.0, 1.0)   # arm hanging down: no reach
        self.swing[side] += (clamp(reach, -80.0, 80.0) - self.swing[side]) * 0.5
        return raise_deg, elbow_deg, self.swing[side]

    def _swing(self, side, world, s, e):
        """forward (+) / back (-) reach of the upper arm, in degrees, from MediaPipe's 3D points"""
        if world is None:
            return self.swing[side]
        S, E = world[s], world[e]
        flat = math.hypot(E.x - S.x, E.y - S.y)
        raw = clamp(math.degrees(math.atan2(-(E.z - S.z), flat + 1e-6)), -60.0, 60.0)
        self.swing[side] += (raw - self.swing[side]) * 0.25        # depth is noisy -> smooth it
        return self.swing[side]

    def _measure(self, lms, world=None):
        m = {"ok": False, "lms": lms}
        if lms is None:
            return m
        lr, le = arm_angles(lms, L_SHOULDER, L_ELBOW, L_WRIST, L_HIP)
        rr, re_ = arm_angles(lms, R_SHOULDER, R_ELBOW, R_WRIST, R_HIP)
        ls, rs, lh, rh = lms[L_SHOULDER], lms[R_SHOULDER], lms[L_HIP], lms[R_HIP]

        if visible(lh, rh):
            cx, cy = (lh.x + rh.x) / 2, (lh.y + rh.y) / 2
        elif visible(ls, rs):
            cx, cy = (ls.x + rs.x) / 2, (ls.y + rs.y) / 2 + 0.3
        else:
            return m

        body_x = (1.0 - cx - 0.5) * 2.0          # -1 (screen left) .. +1 (screen right)
        lean = 0.0
        if visible(ls, rs):
            lean = math.degrees(math.atan2(ls.y - rs.y, ls.x - rs.x))

        if self.hip_avg is None:
            self.hip_avg = cy
        self.hip_avg += (cy - self.hip_avg) * 0.05
        bounce = clamp((self.hip_avg - cy) * 8.0, 0.0, 1.0)

        # UPGRADE: crouch 0 (standing) .. 1 (deep squat), from how far your shoulders dropped
        crouch = 0.0
        if visible(ls, rs):
            sy = (ls.y + rs.y) / 2
            if self.stand_y is None or sy < self.stand_y:
                self.stand_y = sy                                   # standing taller -> new reference
            else:
                self.stand_y += (sy - self.stand_y) * 0.001         # adapts slowly if you move the camera
            crouch = clamp((sy - self.stand_y - 0.04) / 0.22, 0.0, 1.0)

        now = (lr or 0, rr or 0, body_x * 100)
        if self.prev is not None:
            move = sum(abs(a - b) for a, b in zip(now, self.prev))
            self.energy += (move - self.energy) * 0.1
        self.prev = now

        m.update(l_swing=self._swing("l", world, L_SHOULDER, L_ELBOW),
                 r_swing=self._swing("r", world, R_SHOULDER, R_ELBOW))
        if USE_3D_ARMS:                                    # ACCURACY: 3D replaces the flat 2D numbers
            for side, s_, e_, w_ in (("l", L_SHOULDER, L_ELBOW, L_WRIST), ("r", R_SHOULDER, R_ELBOW, R_WRIST)):
                a3 = self._arm3d(side, world, lms, s_, e_, w_)
                if a3 is not None:
                    m[side + "_raise3"], m[side + "_elbow3"], m[side + "_swing"] = a3
        m.update(ok=True, l_raise=lr, l_elbow=le, r_raise=rr, r_elbow=re_,
                 body_x=body_x, lean=lean, bounce=bounce, crouch=crouch, energy=self.energy)
        return m


# =====================================================================
# Sound 1: the alien's chord "voice" (sound effects), generated in code
# =====================================================================
SR = 22050


class Voice:
    SR = SR
    # name: (notes in Hz, total seconds, delay between notes)
    PRESETS = {
        "yes": ([523.25, 659.25, 783.99], 0.55, 0.08),
        "no": ([311.13, 293.66, 261.63], 0.6, 0.14),
        "hello": ([440.0, 659.25], 0.5, 0.15),
        "happy": ([523.25, 659.25, 783.99, 1046.5], 0.6, 0.06),
        "excited": ([659.25, 783.99, 987.77, 1318.5, 1568.0], 0.7, 0.05),
        "confused": ([392.0, 415.3, 369.99], 0.6, 0.12),
        "point": ([880.0, 987.77], 0.35, 0.1),
        "love": ([523.25, 783.99, 659.25, 1046.5], 0.8, 0.12),
        "score": ([783.99, 1046.5], 0.3, 0.06),
        "miss": ([220.0, 207.65], 0.45, 0.12),
        "start": ([392.0, 523.25, 659.25], 0.5, 0.1),
    }

    def __init__(self, mute=False):
        self.enabled = sd is not None and not mute
        self.cache = {}
        if sd is None:
            print("[sound] sounddevice not installed -> no sound (pip install sounddevice)")

    def _make(self, name):
        notes, dur, step = self.PRESETS[name]
        n = int(self.SR * dur)
        t = np.arange(n) / self.SR
        out = np.zeros(n, dtype=np.float32)
        for i, f in enumerate(notes):
            tt = t - i * step
            on = tt >= 0
            vib = 1.0 + 0.004 * np.sin(2 * np.pi * 6 * tt)       # little wobble
            ph = 2 * np.pi * f * vib * tt
            tone = np.sin(ph) + 0.35 * np.sin(2 * ph) + 0.15 * np.sin(3 * ph)
            env = np.where(on, (1 - np.exp(-tt.clip(0) * 200)) * np.exp(-tt.clip(0) * 4.0), 0)
            out += (tone * env).astype(np.float32)
        peak = np.max(np.abs(out)) or 1.0
        return (out / peak * 0.3).astype(np.float32)

    def array(self, name):
        if name not in self.PRESETS:
            return None
        if name not in self.cache:
            self.cache[name] = self._make(name)
        return self.cache[name]

    def play(self, name):
        arr = self.array(name)
        if not self.enabled or arr is None:
            return
        try:
            sd.play(arr, self.SR)
        except Exception as e:
            print("[sound] error:", e)
            self.enabled = False


# =====================================================================
# Sound 2: ALIEN SPEAKS  (text-to-speech -> chord vocoder)
# =====================================================================
CHORDS = {   # the chord each mood is "sung" in (Hz)
    "happy": [261.63, 329.63, 392.00, 523.25],
    "excited": [329.63, 415.30, 493.88, 659.25],
    "confused": [261.63, 277.18, 369.99, 392.00],
    "neutral": [196.00, 246.94, 293.66, 392.00],
    "sleep": [146.83, 174.61, 220.00],
}


def vocode(speech, carrier, n=1024, hop=256, n_bands=28):
    """channel vocoder: the loudness pattern of `speech` (per frequency band, per moment) is imposed on `carrier`"""
    L0 = len(speech)
    total = n + L0 + n + (-(L0 + 2 * n)) % hop
    s = np.zeros(total); s[n:n + L0] = speech
    c = np.zeros(total); c[n:n + L0] = carrier
    win = np.hanning(n)
    nf = (total - n) // hop + 1
    idx = np.arange(n)[None, :] + hop * np.arange(nf)[:, None]
    S = np.fft.rfft(s[idx] * win, axis=1)
    C = np.fft.rfft(c[idx] * win, axis=1)
    edges = np.unique(np.r_[0, np.geomspace(4, n // 2, n_bands).astype(int), n // 2 + 1])
    widths = np.diff(edges)
    ps = np.add.reduceat(np.abs(S) ** 2, edges[:-1], axis=1) / widths
    pc = np.add.reduceat(np.abs(C) ** 2, edges[:-1], axis=1) / widths
    ratio = np.sqrt(ps / (pc + 1e-12))
    Y = C * np.repeat(ratio, widths, axis=1)
    y = np.fft.irfft(Y, n, axis=1) * win
    out = np.zeros(total)
    np.add.at(out, idx, y)
    out /= 1.5                                                    # hann^2 overlap-add gain at 75% overlap
    return out[n:n + L0]


def rockify(raw, mood):
    """plain TTS audio (float, SR) -> translator voice: words sung by a chord"""
    nz = np.nonzero(np.abs(raw) > 0.01 * (np.abs(raw).max() + 1e-9))[0]
    if len(nz) == 0:
        return np.zeros(1, np.float32)
    sp = raw[max(nz[0] - 200, 0):nz[-1] + 200]
    sp = sp / (np.abs(sp).max() + 1e-9)
    t = np.arange(len(sp)) / SR
    tt = t + 0.0012 * np.sin(2 * np.pi * 5.5 * t)                 # vibrato
    rng = np.random.default_rng(1)
    carrier = np.zeros(len(sp))
    for f in CHORDS.get(mood, CHORDS["neutral"]):
        for k in range(1, int(9000 / f) + 1):
            carrier += np.sin(2 * np.pi * k * f * tt) / k
    carrier = carrier / np.abs(carrier).max() + 0.25 * rng.standard_normal(len(sp)) * 0.3   # + a little hiss for s / t / sh
    voc = vocode(sp, carrier)
    voc /= np.abs(voc).max() + 1e-9
    out = np.tanh(1.4 * (0.78 * voc + 0.22 * sp))
    return (out / np.abs(out).max() * 0.75).astype(np.float32)


def _wav_name(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()[:10] + ".wav"


def _read_wav(path):
    with wave.open(path, "rb") as f:
        sr, ch, data = f.getframerate(), f.getnchannels(), f.readframes(f.getnframes())
    a = np.frombuffer(data, np.int16).astype(np.float64) / 32768.0
    if a.size == 0 or sr <= 0 or ch <= 0:
        raise ValueError("The generated speech WAV is empty or invalid: " + path)
    if ch > 1:
        a = a.reshape(-1, ch).mean(1)
    if sr != SR:
        a = np.interp(np.arange(int(len(a) * SR / sr)) * sr / SR, np.arange(len(a)), a)
    return a


class AlienVoice:
    """Translator voice. Windows only (uses the built-in System.Speech voices, nothing to install)."""

    def __init__(self, enabled=True, mute=False):
        self.can_tts = enabled and not mute and sd is not None and os.name == "nt"
        self.cache = {}                  # text -> processed audio
        self.pending = set()
        self.lock = threading.Lock()
        self.render_lock = threading.Lock()   # FIX: only ONE PowerShell render at a time
        self.ready = False
        if enabled and not mute and os.name != "nt":
            print("[voice] Speech needs Windows text-to-speech - chord sounds only on this OS.")

    # ---- creating the voice files
    def _render(self, lines):
        """one PowerShell run that writes a wav per line into the voice folder.
        FIX: each line is written to a .tmp file first and only renamed to .wav when complete,
        so quitting in the middle can never leave a broken .wav behind."""
        with self.render_lock:
            self._render_locked(lines)

    def _render_locked(self, lines):
        lines = [t for t in lines if not self._good_wav(os.path.join(VOICE_DIR, _wav_name(t)))]
        if not lines:
            return
        os.makedirs(VOICE_DIR, exist_ok=True)
        ps = ["Add-Type -AssemblyName System.Speech",
              "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer",
              "$s.Rate = -1",
              "$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(%d, "
              "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)" % SR]
        def ps_quote(value):
            # PowerShell single-quoted strings escape an apostrophe by doubling it.
            return "'" + str(value).replace("'", "''") + "'"

        for text in lines:
            tmp_path = os.path.join(VOICE_DIR, _wav_name(text) + ".tmp")
            ps += ["$s.SetOutputToWaveFile(%s, $fmt)" % ps_quote(tmp_path),
                   "$s.Speak(%s)" % ps_quote(text), "$s.SetOutputToNull()"]
        # FIX: a unique script name per run, so two renders never overwrite each other's script
        path = os.path.join(VOICE_DIR, "make_voice_%d_%d.ps1" % (os.getpid(), threading.get_ident()))
        with open(path, "w", encoding="utf-8-sig") as f:
            f.write("\n".join(ps))
        result = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", path],
            timeout=180,
            creationflags=(0x08000000 if os.name == "nt" else 0),
            capture_output=True,
            text=True,
        )
        try:
            os.remove(path)
        except OSError:
            pass
        for text in lines:                       # finished files: .tmp -> .wav
            wav_path = os.path.join(VOICE_DIR, _wav_name(text))
            tmp_path = wav_path + ".tmp"
            if self._good_wav(tmp_path):
                os.replace(tmp_path, wav_path)
            elif os.path.exists(tmp_path):
                os.remove(tmp_path)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or "PowerShell speech synthesis failed.")

    @staticmethod
    def _good_wav(path):
        """True if the file exists and is a real, non-empty wav"""
        try:
            if os.path.getsize(path) <= 44:
                return False
            with wave.open(path, "rb") as f:
                return f.getnframes() > 0
        except Exception:
            return False

    def _load(self, text):
        p = os.path.join(VOICE_DIR, _wav_name(text))
        if not os.path.exists(p):
            return False
        try:
            audio = rockify(_read_wav(p), LINE_MOOD.get(text, "neutral"))
        except Exception as e:
            # FIX: a broken / half-written file is deleted and made again, instead of killing the voice
            print("[voice] broken voice file, remaking it:", text[:40], "(%s)" % e)
            try:
                os.remove(p)
            except OSError:
                pass
            return False
        with self.lock:
            self.cache[text] = audio
        return True

    def prepare(self, extra=()):
        """make (if needed) and load every line. Runs in a background thread so the game starts at once."""
        lines = list(LINE_MOOD) + [t for t in extra if t not in LINE_MOOD]
        self.pending.update(lines)               # FIX: request() will not start a 2nd render of these
        try:
            for attempt in range(2):             # 2nd pass remakes any file that turned out broken
                missing = [t for t in lines if not self._good_wav(os.path.join(VOICE_DIR, _wav_name(t)))]
                if missing:
                    print("[voice] creating %d voice lines (only when lines are new, ~%d s) ..."
                          % (len(missing), max(5, len(missing) // 2)))
                    try:
                        self._render(missing)
                    except Exception as e:
                        print("[voice] text-to-speech error:", e)
                broken = [t for t in lines if not self._load(t)]
                if not broken:
                    break
            if not self.cache:
                print("[voice] no voice lines could be made -> chord sounds only. "
                      "Try:  py brain.py --say hello")
                self.can_tts = False
            else:
                self.ready = True
                print("[voice] Voice is ready (%d of %d lines)." % (len(self.cache), len(lines)))
        finally:
            self.pending.difference_update(lines)

    def start(self):
        if self.can_tts:
            threading.Thread(target=self.prepare, daemon=True).start()

    def request(self, text):
        """a line that was not prepared: render it in the background; it is usable next time"""
        if text in self.pending or not self.can_tts:
            return
        self.pending.add(text)

        def job():
            try:
                self._render([text])
                self._load(text)
            except Exception as e:
                print("[voice] line failed:", e)
            finally:
                self.pending.discard(text)
        threading.Thread(target=job, daemon=True).start()

    # ---- speaking
    def say(self, text, intro=None):
        """play the line (after an optional chord sting). Returns seconds of audio started, 0 if not ready."""
        if not self.can_tts:
            return 0.0
        with self.lock:
            arr = self.cache.get(text)
        if arr is None:
            self.request(text)
            return 0.0
        out = arr
        if intro is not None:
            lead = max(len(intro) - int(0.12 * SR), 0)
            out = np.zeros(lead + len(arr), np.float32)
            out[:len(intro)] += intro
            out[lead:] += arr
        try:
            sd.stop()                            # never two lines on top of each other
            sd.play(out, SR)
        except Exception as e:
            print("[voice] playback error (will retry next line):", e)
            return 0.0
        return len(out) / SR



# =====================================================================
# ALIEN MUSIC: little tunes made in code - THEREMIN + HANDPAN + VIBRAPHONE (+ glitch "error" effects)
# =====================================================================
# HAPPY: C major pentatonic (no sad or scary notes): C4 D4 E4 G4 A4 C5 D5 E5 G5 A5
ALIEN_SCALE = [261.63, 293.66, 329.63, 392.00, 440.00, 523.25, 587.33, 659.25, 783.99, 880.00]
HAPPY_CHORDS = [[261.63, 329.63, 392.00], [392.00, 493.88, 587.33], [220.00, 261.63, 329.63],
                [349.23, 440.00, 523.25]]          # C  G  Am  F  - the classic happy loop


class Music:
    SR = SR

    def __init__(self, enabled=True):
        self.enabled = enabled and sd is not None

    # ---- instruments
    def _t(self, secs):
        return np.arange(int(self.SR * secs)) / self.SR

    def handpan(self, f, secs=1.6):
        """bell-like hit: fundamental + octave + compound fifth, soft attack, long ring"""
        t = self._t(secs)
        tone = (np.sin(2 * np.pi * f * t) + 0.5 * np.sin(2 * np.pi * 2 * f * t) * np.exp(-t * 3)
                + 0.3 * np.sin(2 * np.pi * 3.01 * f * t) * np.exp(-t * 4)
                + 0.08 * np.sin(2 * np.pi * 5.4 * f * t) * np.exp(-t * 9))
        env = (1 - np.exp(-t * 300)) * np.exp(-t * 2.2)
        return (tone * env).astype(np.float32)

    def vibraphone(self, f, secs=1.4):
        """metal bar: partials 1 : 4 : 10 with the vibraphone's motor tremolo"""
        t = self._t(secs)
        tone = (np.sin(2 * np.pi * f * t) + 0.25 * np.sin(2 * np.pi * 4 * f * t) * np.exp(-t * 6)
                + 0.07 * np.sin(2 * np.pi * 10 * f * t) * np.exp(-t * 12))
        trem = 1 - 0.3 * (0.5 + 0.5 * np.sin(2 * np.pi * 5.5 * t))
        env = (1 - np.exp(-t * 400)) * np.exp(-t * 2.8)
        return (tone * env * trem).astype(np.float32)

    def theremin(self, notes, note_secs=0.32):
        """one continuous wobbly voice that GLIDES between notes"""
        n_each = int(self.SR * note_secs)
        target = np.repeat(np.array(notes, dtype=np.float64), n_each)
        glide = np.zeros_like(target)
        f = target[0]
        for i, g in enumerate(target):                    # smooth slide (portamento)
            f += (g - f) * 0.006                          # quick, bouncy slides (slow slides sound spooky)
            glide[i] = f
        t = np.arange(len(glide)) / self.SR
        freq = glide * (1 + 0.005 * np.sin(2 * np.pi * 6.5 * t))      # gentle vibrato
        phase = 2 * np.pi * np.cumsum(freq) / self.SR
        tone = np.sin(phase) + 0.25 * np.sin(2 * phase) + 0.08 * np.sin(3 * phase)
        notes_env = 0.75 + 0.25 * np.cos(2 * np.pi * (t / note_secs))           # little pulse per note
        env = np.minimum(1, t * 20) * np.minimum(1, (t[-1] - t) * 6 + 0.001) * notes_env
        return (tone * env).astype(np.float32)

    # ---- effects
    def bleep(self, f, secs=0.09):
        t = self._t(secs)
        return (np.sign(np.sin(2 * np.pi * f * t)) * 0.25 * np.exp(-t * 25)).astype(np.float32)

    def boing(self, secs=0.35):
        """cartoon spring: pitch jumps UP with a wobble"""
        t = self._t(secs)
        f = 300 + 700 * (1 - np.exp(-t * 18)) + 60 * np.sin(2 * np.pi * 18 * t) * np.exp(-t * 6)
        return (np.sin(2 * np.pi * np.cumsum(f) / self.SR) * np.exp(-t * 5) * 0.5).astype(np.float32)

    def glitch(self, audio):
        """cute 'XXXEERROR' effect: robot bleeps + quick stutter + boing, then the happy tune"""
        bleeps = np.concatenate([self.bleep(random.choice([880, 1046, 1318, 1568])) for _ in range(5)])
        cut = audio[: int(self.SR * 0.08)]
        stutter = np.concatenate([cut] * 3)
        return np.concatenate([bleeps, stutter, self.boing(), audio]).astype(np.float32)

    @staticmethod
    def _mix(parts, length):
        out = np.zeros(length, np.float32)
        for start, a in parts:
            end = min(length, start + len(a))
            if end > start:
                out[start:end] += a[: end - start]
        return out

    # ---- songs
    def _melody(self, n, low=3, high=9):
        """friendly melody: mostly small steps up/down the happy scale, ends on a happy note"""
        i = random.randint(low, low + 2)
        notes = []
        for _ in range(n - 1):
            i = int(clamp(i + random.choice([-2, -1, 1, 1, 2, 0]), low, high))
            notes.append(ALIEN_SCALE[i])
        notes.append(random.choice([ALIEN_SCALE[5], ALIEN_SCALE[7]]))       # C5 or E5: sounds "finished"
        return notes

    def tune(self, kind=None):
        kind = kind or random.choice(["trio", "trio", "handpan", "vibes", "theremin", "error"])
        beat = 0.22                                                           # bouncy tempo
        if kind == "handpan":
            notes = self._melody(8, 0, 6)
            parts = [(int(i * beat * self.SR * (1.0 if i % 2 == 0 else 1.15)), self.handpan(f, 1.0))
                     for i, f in enumerate(notes)]
            out = self._mix(parts, int((len(notes) * beat * 1.1 + 1.0) * self.SR))
        elif kind == "vibes":
            notes = self._melody(8, 3, 9)
            parts = [(int(i * beat * self.SR), self.vibraphone(f, 1.0)) for i, f in enumerate(notes)]
            out = self._mix(parts, int((len(notes) * beat + 1.0) * self.SR))
        elif kind == "theremin":
            out = self.theremin(self._melody(7, 4, 9), 0.26)
        else:                                                                 # "trio" and "error"
            melody = self._melody(12, 3, 9)
            bar = 4 * beat
            length = int((len(melody) * beat + 1.2) * self.SR)
            parts = []
            for b_i in range(3):                                              # vibraphone chords C G Am F
                for f in HAPPY_CHORDS[b_i % 4]:
                    parts.append((int(b_i * bar * self.SR), 0.35 * self.vibraphone(f, 1.2)))
            for i in range(len(melody)):                                      # handpan "boom-tik" groove
                root = HAPPY_CHORDS[(i // 4) % 4][0] / 2
                parts.append((int(i * beat * self.SR),
                              (0.7 * self.handpan(root, 0.6)) if i % 2 == 0 else
                              (0.35 * self.handpan(root * 3, 0.3))))
            parts.append((0, 0.4 * self.theremin(melody, beat)))              # sweet theremin melody
            out = self._mix(parts, length)
            if kind == "error":
                out = self.glitch(out)
        peak = float(np.abs(out).max()) or 1.0
        level = 0.4 if kind == "theremin" else 0.55
        return (out / peak * level).astype(np.float32), kind

    def play(self, kind=None):
        """plays a tune, returns its length in seconds (0 if no sound)"""
        audio, kind = self.tune(kind)
        if not self.enabled:
            return 0.0, kind
        try:
            sd.stop()
            sd.play(audio, self.SR)
        except Exception as e:
            print("[music] error:", e)
            return 0.0, kind
        return len(audio) / self.SR, kind


# what the screen says during a music moment (original lines)
MUSIC_BANNERS = {
    "error": ["XXXEEEERRROR! ...MUSIC MODE?!", "*BZZT* GLITCH! ALIEN RADIO ON!", "ERR-ERR-ERROR... PLAYING HAPPY CODE"],
    "trio": ["*BZZT* SONG FROM HOME PLANET!", "ALIEN BAND: THEREMIN + HANDPAN + VIBES!", "SPACE JAM INCOMING!"],
    "handpan": ["BONG BONG! ROCK DRUM SONG!", "HANDPAN TIME!"],
    "vibes": ["SHIMMER SHIMMER... VIBES!", "TWINKLE SONG!"],
    "theremin": ["WOOOOooo... THEREMIN!", "SPOOKY SPACE WHISTLE!"],
}

# Mode 1: each hand sign picks one of these body moves (variety!)
REACT_POOL = {
    "Thumb_Down": ["nod", "clap", "starjump"],
    "Thumb_Up": ["headshake", "headshake", "bow"],
    "Open_Palm": ["wave", "bow", "wave"],
    "Closed_Fist": ["bump", "flex", "bump"],
    "Pointing_Up": ["point", "dab"],
    "Victory": ["vee", "dab", "pose"],
    "ILoveYou": ["cheer", "dance"],
    "JAZZ": ["wiggle", "dance", "starjump"],
}
IDLE_MOVES = ["look", "wiggle", "nod", "point", "clap", "dab", "flex", "pose", "dance"]



# =====================================================================
# ERROR MOMENTS (mode 1): garbled ERROR text + YOUR alien sound effects (python/alien_sfx/*.wav)
# =====================================================================
SFX_DIR = os.path.join(HERE, "alien_sfx")
GLITCH_CHARS = "X8*E#!%@0&$?"


def glitch_text():
    """random garbled error text like  XXX88**EE####"""
    def junk(n):
        return "".join(random.choice(GLITCH_CHARS) for _ in range(n))
    style = random.randint(0, 3)
    if style == 0:
        return "XXX" + junk(2) + "**EE" + "#" * random.randint(3, 6)
    if style == 1:
        return "E" + junk(1) + "R" + junk(1) + "OR!! " + junk(random.randint(6, 10))
    if style == 2:
        return junk(4) + " ERR0R " + junk(4)
    return "##" + junk(random.randint(8, 12)) + "##"


class SFX:
    """plays the alien sound effects EXACTLY as they are (original sample rate, stereo)"""

    def __init__(self, enabled=True):
        self.enabled = enabled and sd is not None
        self.sounds = []                       # (name, audio, sample_rate)
        if not os.path.isdir(SFX_DIR):
            print("[sfx] folder not found:", SFX_DIR, "-> error moments will be silent")
            return
        for name in sorted(os.listdir(SFX_DIR)):
            if not name.lower().endswith(".wav"):
                continue
            try:
                with wave.open(os.path.join(SFX_DIR, name), "rb") as f:
                    sr, ch, data = f.getframerate(), f.getnchannels(), f.readframes(f.getnframes())
                a = np.frombuffer(data, np.int16).astype(np.float32) / 32768.0
                if ch > 1:
                    a = a.reshape(-1, ch)
                self.sounds.append((name, a, sr))
            except Exception as e:
                print("[sfx] could not load", name, e)
        print("[sfx] %d alien sounds loaded" % len(self.sounds))
        self.last = None

    def play(self):
        """random sound (never the same twice in a row). Returns seconds."""
        if not self.sounds:
            return 0.0
        options = [s for s in self.sounds if s[0] != self.last] or self.sounds
        name, audio, sr = random.choice(options)
        self.last = name
        if self.enabled:
            try:
                sd.stop()
                sd.play(audio, sr)
            except Exception as e:
                print("[sfx] play error:", e)
                return 0.0
        return len(audio) / sr


# =====================================================================
# ESP32 console - works with display_bridge.ino (no firmware change)
# =====================================================================
class Console:
    """Talks to YOUR display_bridge.ino (unchanged).
    Sends: 'F' + 1024 bytes (OLED picture), 'L0text\\n' / 'L1text\\n' (LCD rows).
    Receives: 'B01' = left button pressed, 'B11' = middle, 'B21' = right."""

    BAUD = 921600

    def __init__(self, port):
        self.ser = None
        self.buf = ""
        self.face_name = "neutral"
        self.held = {1: False, 2: False, 3: False}      # True while a button is held down
        self.last_lcd = None
        self.last_frame = 0.0
        if not port:
            return
        if serial is None:
            print("[esp32] pyserial not installed -> pip install pyserial")
            return
        try:
            self.ser = serial.Serial(port, self.BAUD, timeout=0)
            time.sleep(2)          # ESP32 restarts when the port opens
            print("[esp32] connected on", port)
        except Exception as e:
            print("[esp32] could not open", port, "->", e)

    def _write(self, data):
        if self.ser:
            try:
                self.ser.write(data)
            except Exception as e:
                print("[esp32] write error:", e)
                self.ser = None

    # ---- OLED pixel faces (drawn here, sent as a 128x64 picture)
    @staticmethod
    def draw_face(name, now, speaking=False):
        img = np.zeros((64, 128), dtype=np.uint8)
        W = 255
        if name == "happy":
            cv2.ellipse(img, (40, 30), (10, 8), 0, 180, 360, W, 3)
            cv2.ellipse(img, (88, 30), (10, 8), 0, 180, 360, W, 3)
            cv2.ellipse(img, (64, 40), (22, 12), 0, 20, 160, W, 3)
        elif name == "excited":
            b = int(now * 8) % 2
            for x in (40, 88):
                cv2.circle(img, (x, 24 - b), 11, W, -1)
                cv2.circle(img, (x + 4, 20 - b), 3, 0, -1)
            cv2.circle(img, (64, 50), 9, W, -1)
            cv2.circle(img, (64, 47), 6, 0, -1)
        elif name == "confused":
            cv2.circle(img, (40, 26), 9, W, -1)
            cv2.circle(img, (88, 28), 5, W, -1)
            pts = np.array([[44, 50], [54, 54], [64, 50], [74, 54], [84, 50]], np.int32)
            cv2.polylines(img, [pts], False, W, 2)
            cv2.putText(img, "?", (108, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.7, W, 2)
        elif name == "listening":                       # big open eyes + sound waves coming in
            cv2.circle(img, (40, 26), 10, W, 2)
            cv2.circle(img, (88, 26), 10, W, 2)
            cv2.circle(img, (40, 26), 4, W, -1)
            cv2.circle(img, (88, 26), 4, W, -1)
            cv2.ellipse(img, (64, 48), (6, 4), 0, 0, 360, W, 2)
            k = int(now * 4) % 3
            for i in range(k + 1):
                cv2.ellipse(img, (8, 30), (4 + i * 4, 8 + i * 4), 0, -60, 60, W, 1)
        elif name == "thinking":                        # eyes look up + dots
            cv2.circle(img, (40, 28), 9, W, 2)
            cv2.circle(img, (88, 28), 9, W, 2)
            cv2.circle(img, (42, 22), 3, W, -1)
            cv2.circle(img, (90, 22), 3, W, -1)
            cv2.line(img, (56, 50), (72, 48), W, 2)
            for i in range(int(now * 3) % 4):
                cv2.circle(img, (100 + i * 8, 10), 2, W, -1)
        elif name == "sleep":
            cv2.rectangle(img, (30, 28), (50, 30), W, -1)
            cv2.rectangle(img, (78, 28), (98, 30), W, -1)
            cv2.line(img, (56, 48), (72, 48), W, 1)
            z = int(now * 2) % 3
            cv2.putText(img, "z", (100, 22 - z * 4), cv2.FONT_HERSHEY_SIMPLEX, 0.4, W, 1)
            cv2.putText(img, "Z", (110, 12 - z * 2), cv2.FONT_HERSHEY_SIMPLEX, 0.5, W, 1)
        else:  # neutral, blinks every 4 seconds
            if (now % 4.0) < 0.15:
                cv2.rectangle(img, (30, 26), (50, 28), W, -1)
                cv2.rectangle(img, (78, 26), (98, 28), W, -1)
            else:
                cv2.circle(img, (40, 26), 8, W, -1)
                cv2.circle(img, (88, 26), 8, W, -1)
            cv2.line(img, (54, 48), (74, 48), W, 1)
        if speaking and name != "sleep":                      # NEW: sound waves next to his face while he talks
            h = 3 + int(abs(math.sin(now * 14)) * 7)
            for k, x in enumerate((112, 118, 124)):
                hk = max(2, h - k * 2)
                cv2.line(img, (x, 40 - hk), (x, 40 + hk), W, 1)
        return img

    @staticmethod
    def pack(img):
        """128x64 image -> 1024 bytes, 1 bit per pixel, row by row (what drawBitmap wants)."""
        return np.packbits(img > 0, axis=1).tobytes()

    def face(self, name, speaking=False):
        self.face_name = name
        if not self.ser:
            return
        now = time.time()
        if now - self.last_frame >= 0.1:          # 10 pictures a second (animation)
            self.last_frame = now
            self._write(b"F" + self.pack(self.draw_face(name, now, speaking)))

    def lcd(self, line1, line2):
        text = (line1[:16], line2[:16])
        if text != self.last_lcd:
            self.last_lcd = text
            self._write(("L0%s\n" % text[0]).encode("ascii", "replace"))
            self._write(("L1%s\n" % text[1]).encode("ascii", "replace"))

    def buttons(self):
        """Returns pressed buttons as 1 (left), 2 (middle), 3 (right)."""
        pressed = []
        if not self.ser:
            return pressed
        try:
            n = self.ser.in_waiting
            if n:
                self.buf += self.ser.read(n).decode(errors="ignore")
        except Exception:
            return pressed
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            line = line.strip()
            if len(line) == 3 and line[0] == "B" and line[1] in "012" and line[2] in "01":
                self.held[int(line[1]) + 1] = line[2] == "1"
                if line[2] == "1":
                    pressed.append(int(line[1]) + 1)
        return pressed


# =====================================================================
# Memory: remembers how often you did each gesture
# =====================================================================
class Memory:
    def __init__(self):
        self.data = {"sessions": 0, "gestures": {}}
        try:
            with open(MEMORY_FILE) as f:
                self.data.update(json.load(f))
        except Exception:
            pass
        self.data["sessions"] += 1
        self.save()

    def count(self, gesture):
        g = self.data["gestures"]
        g[gesture] = g.get(gesture, 0) + 1
        self.save()
        return g[gesture]

    def get(self, gesture):
        return self.data["gestures"].get(gesture, 0)

    def save(self):
        try:
            with open(MEMORY_FILE, "w") as f:
                json.dump(self.data, f, indent=2)
        except Exception as e:
            print("[memory] save error:", e)


# =====================================================================
# MODE 1: TALK
# =====================================================================
class Talk:
    """Hand signs -> reactions.  Every ~12 s of quiet it asks a yes/no QUIZ question:
    answer with thumbs (DOWN = yes, UP = no on its planet)."""

    def __init__(self):
        self.cand = None
        self.count = 0
        self.last_fired = None
        self.last_time = 0.0
        self.msg = "LET US GO, CHAMP! SHOW ME YOUR SIGN!"
        self.sub = ""
        self.seen = ""
        self.quiz = None            # (question, answer, start time)
        self.next_quiz = time.time() + 12.0
        self.order = random.sample(QUIZ, len(QUIZ))
        self.score = 0
        self.asked = 0

    @staticmethod
    def pick(gestures):
        real = [g for g in gestures if g != "None"]
        if len(real) >= 2 and real[0] == "Open_Palm" and real[1] == "Open_Palm":
            return "JAZZ"
        return real[0] if real else None

    def reset_timer(self, now):
        self.next_quiz = now + 12.0

    def update(self, gestures, now, memory, events):
        g = self.pick(gestures)
        self.seen = g or ""
        if g == self.cand:
            self.count += 1
        else:
            self.cand, self.count = g, 1
        stable = self.count >= 8

        # ---- quiz running: wait for a thumbs answer
        if self.quiz is not None:
            question, answer, t0 = self.quiz
            left = 8.0 - (now - t0)
            self.msg = question.replace("Question time! ", "").upper()
            self.sub = "Thumbs DOWN = YES   |   Thumbs UP = NO      %.0fs   QUIZ SCORE %d/%d" % (
                max(left, 0), self.score, self.asked)
            if stable and g in ("Thumb_Down", "Thumb_Up") and now - t0 > 1.0:
                said_yes = g == "Thumb_Down"
                self.asked += 1
                if said_yes == answer:
                    self.score += 1
                    self.msg = "THAT IS THE WAY, CHAMP!"
                    events.append(("jump", "yes", "happy", SAY_QUIZ_OK))
                else:
                    self.msg = "NOT THIS ROUND. RESET AND GO!"
                    events.append(("shake", "no", "confused", SAY_QUIZ_BAD))
                self.quiz, self.last_time, self.last_fired = None, now, g
                self.next_quiz = now + 12.0
            elif left <= 0:
                self.quiz = None
                self.msg = "BELL RANG! NEXT ROUND!"
                events.append(("look", "confused", "confused", SAY_QUIZ_LATE))
                self.next_quiz = now + 15.0
            return

        self.sub = ("I see: " + self.seen) if self.seen else "Your corner is ready. Show thumbs, a fist, a peace sign, or point up."

        # ---- time for a question?
        if now > self.next_quiz and now - self.last_time > 4.0:
            if not self.order:
                self.order = random.sample(QUIZ, len(QUIZ))
            question, answer = self.order.pop()
            self.quiz = (question, answer, now)
            events.append(("look", "point", "neutral", question))
            return

        # ---- normal hand-sign reactions
        if g not in REACTIONS or not stable:
            return
        if now - self.last_time < 1.5:
            return
        if g == self.last_fired and now - self.last_time < 3.0:
            return
        self.last_fired, self.last_time = g, now
        self.next_quiz = max(self.next_quiz, now + 8.0)
        msg, mood, react, sound, say = REACTIONS[g]
        react = random.choice(REACT_POOL.get(g, [react]))        # a different cool move each time
        n = memory.count(g)
        if g == FRIEND_GESTURE and n % 5 == 0:
            msg, mood, react, sound, say = ("BEST CREW MATE! x%d" % n, "excited", "spin", "excited", SAY_BEST)
        self.msg = msg
        events.append((react, sound, mood, say))


# =====================================================================
# MODE 3 extras: clap, dance meter, freeze game
# =====================================================================
class Party:
    def __init__(self):
        self.meter = 0.0
        self.last_clap = 0.0
        self.hands_apart = 0.0
        self.freeze = None              # start time of a freeze round
        self.next_freeze = time.time() + 25.0
        self.freeze_wins = 0
        self.banner = ""
        self.banner_until = 0.0

    def reset(self, now):
        self.meter = 0.0
        self.freeze = None
        self.next_freeze = now + 25.0

    def _say(self, text, now, secs=2.0):
        self.banner, self.banner_until = text, now + secs

    def update(self, m, now, dt, events):
        energy = m.get("energy", 0.0)
        lms = m.get("lms")

        # ---- clap: wrists far apart, then together quickly
        if lms is not None and visible(lms[L_WRIST], lms[R_WRIST]):
            d = math.hypot(lms[L_WRIST].x - lms[R_WRIST].x, lms[L_WRIST].y - lms[R_WRIST].y)
            if d > 0.18:
                self.hands_apart = now
            elif d < 0.07 and now - self.hands_apart < 0.5 and now - self.last_clap > 0.7:
                self.last_clap = now
                self._say("THAT IS THE BELL!", now, 1.0)
                events.append(("bounce", "score", "happy", SAY_CLAP if random.random() < 0.4 else ""))

        # ---- freeze game
        if self.freeze is not None:
            el = now - self.freeze
            if el > 0.8 and energy > 3.0:
                self.freeze = None
                self._say("KEEP YOUR FOCUS, CHAMP!", now)
                events.append(("shake", "no", "confused", SAY_FREEZE_BAD))
                self.next_freeze = now + 25.0
            elif el > 3.5:
                self.freeze = None
                self.freeze_wins += 1
                self._say("UNSHAKABLE CHAMPION!", now)
                events.append(("jump", "yes", "happy", SAY_FREEZE_OK))
                self.next_freeze = now + 25.0
            return
        if m["ok"] and now > self.next_freeze and energy > 2.0:
            self.freeze = now
            self.meter = 0.0
            events.append(("look", "point", "excited", SAY_FREEZE))
            return

        # ---- dance meter
        if energy > 4.0:
            self.meter += energy * dt * 3.0
        else:
            self.meter -= 15.0 * dt
        self.meter = clamp(self.meter, 0.0, 100.0)
        if self.meter >= 100.0:
            self.meter = 0.0
            self._say("LET US GO, CHAMP!", now, 2.5)
            events.append(("spin", "excited", "excited", SAY_PARTY))

    def texts(self, now):
        if self.freeze is not None:
            return "HOLD YOUR GROUND!", "Stay focused...  %.1fs" % max(0.0, 3.5 - (now - self.freeze))
        bar = "#" * int(self.meter / 10) + "-" * (10 - int(self.meter / 10))
        sub = "DANCE METER [%s]   CLAP = bounce   FREEZE WINS %d" % (bar, self.freeze_wins)
        return (self.banner if now < self.banner_until else ""), sub


# =====================================================================
# MODE 2: CHALLENGE
# =====================================================================
def _both(m, lo, hi, key_l="l_raise", key_r="r_raise"):
    a, b = m.get(key_l), m.get(key_r)
    return a is not None and b is not None and lo <= a <= hi and lo <= b <= hi


def _crossed(m):
    lms = m.get("lms")
    if lms is None or not visible(lms[L_WRIST], lms[R_WRIST], lms[L_HIP], lms[R_HIP]):
        return False
    lw, rw = lms[L_WRIST], lms[R_WRIST]
    hip_y = (lms[L_HIP].y + lms[R_HIP].y) / 2
    return lw.x < rw.x and lw.y < hip_y and rw.y < hip_y


def _arm(m, side, lo, hi, elbow_min=0, elbow_max=180):
    r, e = m.get(side + "_raise"), m.get(side + "_elbow")
    return r is not None and e is not None and lo <= r <= hi and elbow_min <= e <= elbow_max


def _wrists_above_shoulders(m):
    lms = m.get("lms")
    if lms is None or not visible(lms[L_WRIST], lms[R_WRIST], lms[L_SHOULDER], lms[R_SHOULDER]):
        return False
    return lms[L_WRIST].y < lms[L_SHOULDER].y and lms[R_WRIST].y < lms[R_SHOULDER].y


# name, check, demo pose (raise, elbow) for YOUR left arm, YOUR right arm, how-to hint
# "left" = your real left arm (it is on the LEFT side of the mirrored webcam picture)
POSES = [
    ("T POSE", lambda m: _arm(m, "l", 65, 115, 140) and _arm(m, "r", 65, 115, 140),
     (90, 180), (90, 180), "Both arms straight out to the sides"),
    ("HANDS UP", lambda m: _arm(m, "l", 140, 180) and _arm(m, "r", 140, 180),
     (170, 180), (170, 180), "Both arms straight up high"),
    ("LEFT HAND UP", lambda m: _arm(m, "l", 140, 180) and _arm(m, "r", 0, 50),
     (170, 180), (15, 180), "Only your LEFT arm up, right arm down"),
    ("RIGHT HAND UP", lambda m: _arm(m, "r", 140, 180) and _arm(m, "l", 0, 50),
     (15, 180), (170, 180), "Only your RIGHT arm up, left arm down"),
    ("MUSCLES", lambda m: _arm(m, "l", 60, 120, 0, 110) and _arm(m, "r", 60, 120, 0, 110),
     (90, 80), (90, 80), "Arms out, bend elbows, fists up (show muscles)"),
    ("CROSS ARMS", _crossed, (40, 60), (40, 60), "Cross your arms in front of your chest"),
    ("HANDS ON HEAD", lambda m: _arm(m, "l", 90, 180, 0, 100) and _arm(m, "r", 90, 180, 0, 100)
     and _wrists_above_shoulders(m), (150, 40), (150, 40), "Put both hands on top of your head"),
    ("LEFT ARM OUT", lambda m: _arm(m, "l", 65, 115, 140) and _arm(m, "r", 0, 50),
     (90, 180), (15, 180), "Only your LEFT arm out to the side"),
    ("RIGHT ARM OUT", lambda m: _arm(m, "r", 65, 115, 140) and _arm(m, "l", 0, 50),
     (15, 180), (90, 180), "Only your RIGHT arm out to the side"),
    ("SUPERHERO", lambda m: _arm(m, "l", 140, 180) and _arm(m, "r", 65, 115, 140),
     (170, 180), (90, 180), "LEFT arm up, RIGHT arm out to the side"),
    ("ARMS DOWN", lambda m: _arm(m, "l", 0, 35) and _arm(m, "r", 0, 35),
     (10, 180), (10, 180), "Relax, both arms down"),
]
POSE_SAY = {p[0]: L(p[0].replace("!", "").capitalize() + "!", "neutral") for p in POSES}   # "Arms out!", "Flex!" ...


class Challenge:
    def __init__(self):
        self.reset(time.time())

    def reset(self, now):
        self.score, self.streak, self.lives, self.round = 0, 0, 3, 0
        self.best = getattr(self, "best", 0)
        self.phase, self.t0 = "ready", now
        self.pose, self.hold = None, None
        self.result = ""

    def mult(self):
        return 1.0 + 0.25 * min(self.streak, 8)

    def limit(self):
        return max(2.5, 5.0 - 0.1 * self.round)      # starts at 5 s, gets faster slowly

    def time_left(self, now):
        return max(0.0, self.limit() - (now - self.t0)) if self.phase == "pose" else 0.0

    def _next(self, now, events):
        self.round += 1
        choices = [p for p in POSES if p is not self.pose]
        self.pose = random.choice(choices)
        self.phase, self.t0, self.hold = "pose", now, None
        events.append(("", "", "", POSE_SAY[self.pose[0]]))          # calls out the pose

    def update(self, m, now, events):
        if self.phase == "ready":
            if now - self.t0 > 2.0:
                self._next(now, events)
        elif self.phase == "pose":
            left = self.time_left(now)
            if m["ok"] and self.pose[1](m):
                if self.hold is None:
                    self.hold = now
                if now - self.hold >= 0.3:
                    bonus = int(50 * left / self.limit())
                    gained = int((100 + bonus) * self.mult())
                    self.score += gained
                    self.streak += 1
                    self.best = max(self.best, self.score)
                    self.result = "+%d  CHAMPION MOVE!" % gained
                    events.append(("bounce", "score", "happy", random.choice(SAY_OK)))
                    self.phase, self.t0 = "result", now
                    return
            else:
                self.hold = None
            if left <= 0:
                self.lives -= 1
                self.streak = 0
                if self.lives <= 0:
                    self.result = "ROUND OVER! SCORE %d" % self.score
                    self.phase = "over"
                    events.append(("shake", "no", "confused", SAY_OVER))
                else:
                    self.result = "MISSED THE BELL!"
                    self.phase = "result"
                    events.append(("shake", "miss", "confused", random.choice(SAY_SLOW)))
                self.t0 = now
        elif self.phase == "result":
            if now - self.t0 > 1.0:
                self._next(now, events)

    def demo_limbs(self):
        """The alien shows the pose you must copy."""
        if self.phase != "pose" or self.pose is None:
            return {}
        left, right = self.pose[2], self.pose[3]
        return {
            LEFT_ARM_LIMB: [upper_angle(left[0]), lower_angle(left[1]), 0.0],
            RIGHT_ARM_LIMB: [upper_angle(right[0]), lower_angle(right[1]), 0.0],
        }

    def target(self):
        """(left arm, right arm, name) for the little stick-figure guide"""
        if self.phase == "pose" and self.pose is not None:
            return self.pose[2], self.pose[3], self.pose[0]
        return None

    def texts(self, now):
        if self.phase == "ready":
            return "MISSION TRAINING!", "Copy Alien pose. Teamwork saves stars!"
        if self.phase == "pose":
            return self.pose[0], "%s   %.1fs" % (self.pose[4], self.time_left(now))
        if self.phase == "over":
            return self.result, "Press R (or button 2) to play again"
        return self.result, ""


# =====================================================================
# MODE 3: MIRROR
# =====================================================================
def mirror_limbs(m):
    """your arms -> the model's arm-limbs: [lift, elbow, reach toward camera]"""
    limbs = {}
    if not m["ok"]:
        return limbs
    for side, limb in (("r", RIGHT_ARM_LIMB), ("l", LEFT_ARM_LIMB)):
        raise_deg = m.get(side + "_raise3", m.get(side + "_raise"))
        elbow = m.get(side + "_elbow3", m.get(side + "_elbow"))
        if raise_deg is None:
            continue
        if elbow is None:
            elbow = 180
        limbs[limb] = [upper_angle(raise_deg), lower_angle(elbow), m.get(side + "_swing", 0.0) * SWING_GAIN]
    return limbs



# =====================================================================
# MODE 4: AI CHAT  - you talk, the alien understands, thinks (Ollama on the GPU) and answers out loud.
# Uses alien_chat.py (AI + memory) and voice_test.py (ears) from this folder.
# Everything loads in the background, so the webcam / Godot never freeze.
# =====================================================================
AI_CHORD = {"happy": "happy", "excited": "excited", "curious": "neutral",
            "confused": "confused", "sleepy": "sleep"}
AI_REACT = {"happy": "bounce", "excited": "jump", "curious": "look", "confused": "shake", "sleepy": ""}
AI_STING = {"happy": "happy", "excited": "excited", "curious": "point", "confused": "confused",
            "sleepy": "miss"}
AI_FACE = {"happy": "happy", "excited": "excited", "curious": "neutral", "confused": "confused",
           "sleepy": "sleep"}


class AITalk:
    """states: off -> loading -> ready -> listening -> thinking -> ready ... (or error)"""

    MAX_LISTEN = 12.0          # seconds, then it stops by itself
    IDLE_LISTEN = 8.0          # nobody spoke for this long -> quietly start a fresh listen (no reaction)
    TURN_GAP = 1.5             # seconds after it finishes speaking before the mic turns on again
    SILENCE_STOP = 1.4         # seconds of quiet after you spoke -> stops by itself
    LOUD = 0.03                # mic level that counts as "talking"

    def __init__(self, mic=None):
        self.mic = mic
        self.state = "off"
        self.error = ""
        self.heard = ""
        self.reply = ""
        self.results = queue.Queue()
        self.chat = self.vt = self.ears = self.rec = self.mem = self.alien = None
        self.listen_t0 = self.last_loud = 0.0
        self.voice_seen = False
        self.by_button = False          # True when started with the ESP32 middle button (hold-to-talk)
        self.last_ping = 0.0            # keeps the AI loaded while brain.py runs (it unloads 1 min after closing)
        self.auto = True                # conversation ON: the mic turns on by itself after each answer
        self.next_listen = 0.0

    # ---- loading (background thread)
    def load(self, alien):
        if self.state not in ("off", "error"):
            return
        self.state, self.alien = "loading", alien
        threading.Thread(target=self._load, daemon=True).start()

    def _load(self):
        try:
            if HERE not in sys.path:
                sys.path.insert(0, HERE)
            import alien_chat
            import voice_test
            self.chat, self.vt = alien_chat, voice_test
            alien_chat.ensure_ollama()
            alien_chat.warm_up()
            self.ears = voice_test.load_model("base.en")
            self.rec = voice_test.Recorder(self.mic)
            self.mem = alien_chat.load_memory()
            self.state = "ready"
            print("[ai] AI chat ready - just talk! (SPACE or the middle ESP32 button = pause / resume)")
        except Exception as e:
            self.error = str(e).splitlines()[0][:70]
            self.state = "error"
            print("[ai] could not start AI chat:", e)

    # ---- listening
    def start_listening(self, now):
        if self.state != "ready":
            return False
        self.rec.start()
        self.state, self.listen_t0, self.last_loud, self.voice_seen = "listening", now, now, False
        self.by_button = False
        return True

    def stop_listening(self):
        if self.state != "listening":
            return
        audio = self.rec.stop()
        self.state = "thinking"
        threading.Thread(target=self._think, args=(audio,), daemon=True).start()

    def cancel(self):
        """stop listening and throw the audio away (pause / leaving mode 4)"""
        if self.state == "listening":
            self.rec.stop()
            self.state = "ready"

    def toggle_pause(self, now):
        """SPACE / middle button: pause or resume the conversation"""
        self.auto = not self.auto
        if self.auto:
            self.next_listen = now
        else:
            self.cancel()
        return self.auto

    def update(self, now, speak_until=0.0):
        """turns the mic on by itself after each answer, stops when you stop talking,
        quietly restarts if nobody speaks. Also keeps the AI awake."""
        if self.state == "ready" and now - self.last_ping > 40.0:
            self.last_ping = now
            threading.Thread(target=self._ping, daemon=True).start()
        if self.state == "ready" and self.auto and now >= self.next_listen \
                and now > speak_until + self.TURN_GAP:
            self.start_listening(now)
            return
        if self.state != "listening":
            return
        chunks = self.rec.chunks[-4:]
        level = float(max(np.abs(c).max() for c in chunks)) if chunks else 0.0
        if level > self.LOUD:
            self.voice_seen, self.last_loud = True, now
        if not self.voice_seen and now - self.listen_t0 > self.IDLE_LISTEN:
            self.cancel()                       # nobody talked: just listen again, no reaction
            self.next_listen = now
            return
        if (self.voice_seen and now - self.last_loud > self.SILENCE_STOP) or \
                now - self.listen_t0 > self.MAX_LISTEN:
            self.stop_listening()

    def _ping(self):
        try:
            self.chat.warm_up()
        except Exception:
            pass

    # ---- thinking (background thread): ears -> AI -> make the voice file
    def _think(self, audio):
        try:
            text = self.vt.transcribe(self.ears, audio)
            if not text:
                self.results.put(("nothing", "", "confused"))
                return
            self.heard = text
            say, mood = self.chat.chat_once(self.mem, text)
            clean = "".join(c for c in say if c not in '"$`')
            LINE_MOOD[clean] = AI_CHORD.get(mood, "neutral")
            if self.alien is not None and self.alien.can_tts and not self.alien._load(clean):
                self.alien._render([clean])
                self.alien._load(clean)
            self.results.put(("reply", clean, mood))
        except Exception as e:
            self.results.put(("error", str(e).splitlines()[0][:70], "confused"))

    def poll(self):
        """one finished answer for the main loop, or None"""
        try:
            kind, text, mood = self.results.get_nowait()
        except queue.Empty:
            return None
        self.state = "ready" if self.rec is not None else "error"
        self.next_listen = time.time()
        if kind == "reply":
            self.reply = text
        elif kind == "error":
            self.error = text
        return kind, text, mood

    def texts(self):
        """(big message, small line) for the screens"""
        if self.state == "loading":
            return "WAKING UP MY BIG BRAIN...", "Loading the AI (about 10 s the first time)"
        if self.state == "error":
            return "AI PROBLEM", self.error
        if self.state == "listening":
            return "LISTENING... YOUR TURN!", "Just talk - it answers when you stop.   SPACE = pause"
        if not self.auto and self.state == "ready":
            return "PAUSED", ("Last: " + self.reply[:60] + "   |   " if self.reply else "") + "SPACE = talk again"
        if self.state == "thinking":
            return "THINKING...", ("You: " + self.heard) if self.heard else ""
        msg = self.reply.upper() if self.reply else "SAY SOMETHING TO ME, HUMAN!"
        sub = ("You: " + self.heard + "   |   " if self.heard else "") + "Mic turns on by itself.  SPACE = pause"
        return msg, sub

    def shutdown(self):
        if self.rec is not None:
            try:
                self.rec.close()
            except Exception:
                pass
        if self.chat is not None:
            self.chat.shutdown()



# =====================================================================
# MODE 5: SONG DANCE  - put songs in  python/songs/ . Each song is analysed ONCE (beats, tempo, energy),
# then the alien dances exactly on the beat. Short files (< 75 s) play whole, long songs play the best part.
# Needs:  py -m pip install librosa
# =====================================================================
SONG_DIR = os.path.join(HERE, "songs")
SONG_EXT = (".mp3", ".wav", ".ogg", ".flac", ".m4a")
DANCE_OFFSET = 0.08          # seconds the moves run ahead, to cancel speaker + screen delay
DANCE_POOLS = {"low": ["sway", "bounce", "nodbeat"],
               "mid": ["clap", "pump", "point", "sway", "bounce"],
               "high": ["starjump", "dab", "pump", "spin", "wiggle", "clap"]}


def analyze_song(path):
    """beats, tempo, energy per beat, bar phase and the most energetic 16-bar section"""
    import librosa
    y, sr = librosa.load(path, sr=22050, mono=True)
    duration = len(y) / sr
    onset = librosa.onset.onset_strength(y=y, sr=sr)
    tempo, beat_frames = librosa.beat.beat_track(onset_envelope=onset, sr=sr, tightness=120)
    tempo = float(np.atleast_1d(tempo)[0])
    beats = librosa.frames_to_time(beat_frames, sr=sr)
    rms = librosa.feature.rms(y=y)[0]
    rms_t = librosa.frames_to_time(np.arange(len(rms)), sr=sr)
    e = np.array([rms[(rms_t >= b - 0.1) & (rms_t < b + 0.3)].mean() if b < duration - 0.3 else rms[-5:].mean()
                  for b in beats])
    e = np.convolve(e, np.ones(4) / 4, mode="same")
    lo, hi = np.percentile(e, 10), np.percentile(e, 95)
    energy = np.clip((e - lo) / (hi - lo + 1e-9), 0, 1)
    ob = onset[np.minimum(beat_frames, len(onset) - 1)]
    phase = int(np.argmax([ob[k::4].mean() for k in range(4)]))
    win = 64
    best_i, best_v = phase, -1.0
    for i in range(phase, max(phase + 1, len(beats) - win), 4):
        v = float(energy[i:i + win].mean())
        if v > best_v:
            best_i, best_v = i, v
    end_i = min(best_i + win, len(beats) - 1)
    return {"tempo": round(tempo, 1), "beats": [round(float(b), 4) for b in beats],
            "energy": [round(float(x), 3) for x in energy], "phase": phase,
            "duration": round(duration, 2),
            "best": [round(float(beats[best_i]), 2) if len(beats) else 0.0,
                     round(float(beats[end_i]), 2) if len(beats) else duration]}


class DanceMode:
    """states: idle -> loading -> ready -> playing -> done (or error / nosongs)"""

    def __init__(self, enabled=True):
        self.enabled = enabled and sd is not None
        self.songs = []
        self.idx = 0
        self.state = "idle"
        self.error = ""
        self.info = None
        self.audio = None
        self.sr = 44100
        self.full = False
        self.t0 = self.start = self.end = 0.0
        self.block = -1
        self.move = ""
        self.recent = []
        self.ended = False
        self.scan()

    def scan(self):
        os.makedirs(SONG_DIR, exist_ok=True)
        self.songs = sorted(f for f in os.listdir(SONG_DIR) if f.lower().endswith(SONG_EXT))

    def name(self):
        if not self.songs:
            return ""
        base = os.path.splitext(self.songs[self.idx])[0]
        return base.replace("_", " ").replace("-", " ").strip()[:28]

    # ---- loading (background)
    def load(self, idx=None):
        self.scan()
        if not self.songs:
            self.state = "nosongs"
            return
        if idx is not None:
            self.idx = idx % len(self.songs)
        self.stop()
        self.state = "loading"
        threading.Thread(target=self._load, args=(self.songs[self.idx],), daemon=True).start()

    def _load(self, fname):
        try:
            import librosa
            path = os.path.join(SONG_DIR, fname)
            cache_dir = os.path.join(SONG_DIR, ".beats")
            os.makedirs(cache_dir, exist_ok=True)
            st = os.stat(path)
            cache = os.path.join(cache_dir, "%s_%d_%d.json" % (fname, st.st_size, int(st.st_mtime)))
            if os.path.exists(cache):
                with open(cache) as f:
                    info = json.load(f)
            else:
                print("[dance] analysing %s (only the first time, ~10-20 s) ..." % fname)
                info = analyze_song(path)
                with open(cache, "w") as f:
                    json.dump(info, f)
            audio, sr = librosa.load(path, sr=44100, mono=False)
            audio = audio.T.astype(np.float32) if audio.ndim == 2 else audio.astype(np.float32)
            if fname != self.songs[self.idx]:
                return                                   # user already switched to another song
            self.info, self.audio, self.sr = info, audio, sr
            self.state = "ready"
            print("[dance] %s ready: %.0f BPM, %d beats" % (fname, info["tempo"], len(info["beats"])))
        except Exception as e:
            self.error = str(e).splitlines()[0][:70]
            self.state = "error"
            print("[dance] could not load song:", e)

    # ---- playing
    def section(self):
        d = self.info["duration"]
        if self.full or d <= 75:
            return 0.0, d
        return self.info["best"][0], self.info["best"][1]

    def play(self, now):
        if self.state not in ("ready", "done") or self.audio is None:
            return False
        self.start, self.end = self.section()
        a = self.audio[int(self.start * self.sr):int(self.end * self.sr)]
        if self.enabled:
            try:
                sd.stop()
                sd.play(a, self.sr)
            except Exception as e:
                print("[dance] play error:", e)
        self.t0, self.block, self.recent, self.ended = now, -1, [], False
        self.state = "playing"
        return True

    def stop(self):
        if self.state == "playing":
            try:
                sd.stop()
            except Exception:
                pass
            self.state = "ready"

    def toggle(self, now):
        if self.state == "playing":
            self.stop()
        else:
            self.play(now)

    def _pick(self, energy):
        pool = DANCE_POOLS["high" if energy > 0.66 else "mid" if energy > 0.33 else "low"]
        options = [m for m in pool if m not in self.recent[-2:]] or pool
        m = random.choice(options)
        self.recent.append(m)
        return m

    def update(self, now):
        """dance info for Godot while playing (or None). Sets self.ended when the song finishes."""
        if self.state != "playing":
            return None
        t = now - self.t0 + self.start + DANCE_OFFSET
        if now - self.t0 > self.end - self.start:
            self.state, self.ended = "done", True
            return None
        beats = self.info["beats"]
        bpm = self.info["tempo"] or 120.0
        i = int(np.searchsorted(beats, t, side="right")) - 1
        if i < 0 or not beats:                                    # before the first beat: gentle sway
            gap = 60.0 / bpm
            ph = (t % gap) / gap
            return {"move": "sway", "phase": ph, "beat": 0, "bar": 0, "energy": 0.2, "bpm": bpm}
        b0 = beats[i]
        b1 = beats[i + 1] if i + 1 < len(beats) else b0 + 60.0 / bpm
        phase = clamp((t - b0) / max(b1 - b0, 1e-3), 0.0, 0.999)
        k = i - self.info["phase"]
        beat_in_bar, bar = k % 4, k // 4
        energy = self.info["energy"][i]
        block = bar // 2                                          # new move every 2 bars
        if block != self.block:
            self.block = block
            self.move = self._pick(energy)
        move = self.move
        if self.end - t < 4 * 60.0 / bpm:                         # last bar: strike a pose
            move = "pose"
        return {"move": move, "phase": round(phase, 3), "beat": int(beat_in_bar), "bar": int(bar),
                "energy": round(float(energy), 2), "bpm": bpm}

    def texts(self):
        if self.state == "nosongs":
            return "NO SONGS YET!", "Put mp3 files in  python\\songs\\  then press 5 again"
        if self.state == "error":
            return "SONG PROBLEM", self.error
        if self.state == "loading":
            return "LOADING: " + self.name().upper(), "First time: finding the beats (~10-20 s)"
        part = "full song" if (self.full or (self.info and self.info["duration"] <= 75)) else "best part"
        bpm = ("%.0f BPM" % self.info["tempo"]) if self.info else ""
        if self.state == "playing":
            return "DANCING: " + self.name().upper(), "%s  |  %s  |  SPACE stop  N next song  B full/best part" % (bpm, part)
        if self.state == "done":
            return "THANK YOU, HUMAN!", "SPACE = again  |  N = next song"
        return "READY: " + self.name().upper(), "%s  |  %s  |  SPACE = play  N = next song  B = full/best part" % (bpm, part)


# =====================================================================
# Webcam window drawing
# =====================================================================
def put(img, text, x, y, scale=0.7, color=(255, 255, 255)):
    cv2.putText(img, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), 4, cv2.LINE_AA)
    cv2.putText(img, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, scale, color, 1, cv2.LINE_AA)


def draw_guide(display, target):
    """small stick figure in the top-right corner showing the pose to copy"""
    (la, le), (ra, re_), name = target
    h, w = display.shape[:2]
    x0, y0, size = w - 170, 10, 160
    cv2.rectangle(display, (x0, y0), (x0 + size, y0 + size), (40, 40, 40), -1)
    cv2.rectangle(display, (x0, y0), (x0 + size, y0 + size), (0, 255, 255), 2)
    cx = x0 + size // 2
    head = (cx, y0 + 38)
    neck, hip = (cx, y0 + 52), (cx, y0 + 110)
    col = (255, 255, 255)
    cv2.circle(display, head, 12, col, 2)
    cv2.line(display, neck, hip, col, 3)
    cv2.line(display, hip, (cx - 15, y0 + 148), col, 3)
    cv2.line(display, hip, (cx + 15, y0 + 148), col, 3)
    for side, raise_deg, elbow_deg in ((-1, la, le), (1, ra, re_)):
        sh = (cx + side * 18, y0 + 58)
        r = math.radians(raise_deg)
        ux, uy = side * math.sin(r), math.cos(r)               # upper arm direction (screen)
        el = (int(sh[0] + ux * 30), int(sh[1] + uy * 30))
        b = math.radians(180 - elbow_deg) * -side              # bend the forearm inwards / up
        fx, fy = ux * math.cos(b) - uy * math.sin(b), ux * math.sin(b) + uy * math.cos(b)
        wr = (int(el[0] + fx * 26), int(el[1] + fy * 26))
        if name == "CROSS ARMS":                               # forearms go across the chest
            wr = (cx - side * 26, y0 + 72 + (side + 1) * 4)
        cv2.line(display, sh, el, (0, 255, 200), 4)
        cv2.line(display, el, wr, (0, 255, 200), 4)
        cv2.circle(display, wr, 4, (255, 0, 200), -1)
    cv2.line(display, (cx - 18, y0 + 58), (cx + 18, y0 + 58), col, 3)
    put(display, "COPY ME", x0 + 40, y0 + size + 22, 0.6, (0, 255, 255))


def draw(display, m, hands, mode, title, msg, sub, fps, target=None):
    h, w = display.shape[:2]
    lms = m.get("lms")
    if lms is not None:
        def px(i):
            return int((1.0 - lms[i].x) * w), int(lms[i].y * h)
        for a, b in CONNECTIONS:
            if visible(lms[a], lms[b]):
                cv2.line(display, px(a), px(b), (0, 255, 200), 3)
    for hand in hands:
        for lm in hand:
            cv2.circle(display, (int((1.0 - lm.x) * w), int(lm.y * h)), 3, (255, 0, 200), -1)

    put(display, "MODE %d: %s" % (mode, title), 10, 30, 0.8, (0, 255, 255))
    lines = textwrap.wrap(msg, 46)[:3] or [""]
    for i, line in enumerate(lines):
        put(display, line, 10, 65 + i * 32, 0.9)
    if sub:
        put(display, sub[:90], 10, 98 + (len(lines) - 1) * 32, 0.65)
    if target is not None:
        draw_guide(display, target)
    put(display, "1 Talk  2 Challenge  3 Mirror  4 AI Chat  5 Song Dance  P Pose  M Music  E Error  R Restart  Q Quit   FPS %.0f" % fps,
        10, h - 15, 0.5)


# =====================================================================
# MAIN
# =====================================================================
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="", help="ESP32 serial port, e.g. COM5")
    ap.add_argument("--cam", type=int, default=0, help="webcam number")
    ap.add_argument("--mic", type=int, default=None, help="microphone number for AI chat (mode 4)")
    ap.add_argument("--say", default="", help="just test the voice with this sentence, then exit")
    ap.add_argument("--no-speech", action="store_true", help="chord sounds only, no talking")
    ap.add_argument("--mute", action="store_true", help="no sound at all")
    ap.add_argument("--rebuild-voice", action="store_true",
                    help="delete all saved voice files and make them again (fixes a broken voice)")
    ap.add_argument("--self-test", action="store_true",
                    help="test core angle and challenge logic without camera/ESP32")
    args = ap.parse_args()

    if args.self_test:
        assert abs(upper_angle(180) - MAX_LIFT) < 1e-6 and upper_angle(90) < 0.5 * MAX_LIFT
        assert lower_angle(0) == 180 * LOWER_GAIN
        sample = {"l_raise": 160.0, "r_raise": 0.0, "l_elbow": 175.0, "r_elbow": 175.0}
        assert POSES[2][1](sample), "LEFT HAND UP should accept a measured 0-degree right arm"
        sample = {"l_raise": 0.0, "r_raise": 160.0, "l_elbow": 175.0, "r_elbow": 175.0}
        assert POSES[3][1](sample), "RIGHT HAND UP should accept a measured 0-degree left arm"
        mirrored = {
            "ok": True, "r_raise": 90.0, "r_elbow": 0.0,
            "l_raise": 90.0, "l_elbow": 180.0
        }
        limbs = mirror_limbs(mirrored)
        assert limbs[RIGHT_ARM_LIMB][1] == lower_angle(0.0)
        assert limbs[LEFT_ARM_LIMB][1] == lower_angle(180.0)
        print("Self-test passed: angle mapping, zero-angle poses, and mirror elbows.")
        return

    if args.rebuild_voice and os.path.isdir(VOICE_DIR):
        import shutil
        shutil.rmtree(VOICE_DIR, ignore_errors=True)
        print("[voice] old voice files deleted - they will be made again now.")

    voice = Voice(mute=args.mute)
    music = Music(enabled=not args.mute)
    sfx = SFX(enabled=not args.mute)
    alien = AlienVoice(enabled=not args.no_speech, mute=args.mute)
    if not args.no_speech and not args.mute and not alien.can_tts:
        print("[voice] speech is OFF: needs Windows + sounddevice (py -m pip install sounddevice)")

    if args.say:                                        # voice test, no camera needed
        if not alien.can_tts:
            print("The voice needs Windows + sounddevice (pip install sounddevice).")
            return
        alien.prepare(extra=[args.say])
        secs = alien.say(args.say, voice.array(LINE_MOOD.get(args.say, "") or "happy"))
        time.sleep(secs + 0.5)
        return

    for path in (POSE_MODEL, GESTURE_MODEL):
        if not os.path.exists(path):
            print("MISSING:", path)
            print("Download it and put it next to brain.py (see instructions).")
            sys.exit(1)

    tracker = Tracker()
    console = Console(args.port)
    memory = Memory()
    talk = Talk()
    challenge = Challenge()
    party = Party()
    ai = AITalk(args.mic)
    dance = DanceMode(enabled=not args.mute)
    dance_autoplay = False
    pose_held, held_limbs, held_body = False, {}, {}
    last_frame_t = time.time()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    alien.start()

    cam = cv2.VideoCapture(args.cam)
    if not cam.isOpened():
        print("Could not open webcam", args.cam)
        sys.exit(1)

    mode = 3
    react, react_id = "", 0
    forced_mood, mood_until = "neutral", 0.0
    banner, banner_until = "", 0.0
    hand_open_until = 0.0
    speak_until = 0.0
    last_seen = time.time()
    last_send = 0.0
    last_dance_say = 0.0
    lost_said = False
    # Random personality comments: spaced out, and never interrupt active speech.
    next_random_line = time.time() + random.uniform(25.0, 45.0)
    next_fidget = time.time() + random.uniform(10.0, 18.0)       # mode 1: small idle body moves
    next_error = time.time() + random.uniform(20.0, 35.0)        # mode 1: ERROR moments
    fps, fps_t = 0.0, time.time()

    def fire(name, sound, mood, now, hold=1.5, say=""):
        """one reaction: animation + chord sound + (if available) speech"""
        nonlocal react, react_id, forced_mood, mood_until, hand_open_until, speak_until
        if name:
            react, react_id = name, react_id + 1
            if name == "wave":
                hand_open_until = now + 1.5                  # open hand while waving hello
        if mood:
            forced_mood, mood_until = mood, now + hold
        dur = 0.0
        if say:
            dur = alien.say(say, voice.array(sound) if (sound and voice.enabled) else None)
        if dur:
            speak_until = now + dur
        elif sound:
            voice.play(sound)

    def music_moment(now, kind=None):
        """random alien music: glitch text on screen + theremin / handpan / vibraphone tune + dance"""
        nonlocal speak_until, banner, banner_until
        dur, kind = music.play(kind)
        banner = random.choice(MUSIC_BANNERS.get(kind, MUSIC_BANNERS["trio"]))
        banner_until = now + max(dur, 2.5)
        speak_until = now + dur                       # no talking on top of the music
        fire(random.choice(["dance", "wiggle", "cheer", "dance"]), "", "excited", now, hold=max(dur, 2.0))
        print("[music]", kind, "%.1fs" % dur)

    def error_moment(now):
        """mode 1: garbled ERROR text + one of your alien sounds + glitchy body"""
        nonlocal speak_until, banner, banner_until
        dur = sfx.play()
        banner = glitch_text()
        banner_until = now + max(dur, 2.0)
        speak_until = now + dur                       # nothing talks over the sound
        fire("glitch", "", "confused", now, hold=max(dur, 2.0))
        print("[error]", banner, "%.1fs" % dur)

    def set_mode(new_mode, now):
        nonlocal mode
        mode = new_mode
        if mode == 1:
            talk.reset_timer(now)
        if mode == 2:
            challenge.reset(now)
        if mode == 3:
            party.reset(now)
        nonlocal dance_autoplay
        if mode == 5:
            dance.load()
            dance_autoplay = True                        # starts by itself after the greeting
        else:
            dance.stop()
            dance_autoplay = False
        if mode == 4:
            ai.load(alien)
            ai.auto, ai.next_listen = True, now
        else:
            ai.cancel()
        fire("bounce", "start", "happy", now, 1.0, SAY_MODE[mode])
        print("Mode", mode, MODE_NAMES[mode])

    # Memory greeting
    now = time.time()
    if memory.get(FRIEND_GESTURE) >= 5:
        banner, banner_until = "MY FRIEND IS BACK!", now + 3.0
        fire("spin", "excited", "excited", now, 3.0, SAY_BACK)
    else:
        fire("bounce", "start", "happy", now, 1.5, SAY_START)

    print("ALIEN ONLINE! Click the webcam window. Press 1 / 2 / 3 / 4. Q to quit.")

    while True:
        ok, frame = cam.read()
        if not ok:
            print("Camera frame failed.")
            break
        now = time.time()

        m, gestures, hands = tracker.process(frame, want_gestures=(mode == 1))
        if m["ok"]:
            last_seen = now
            lost_said = False

        # ---- input: keyboard + ESP32 buttons
        key = cv2.waitKey(1) & 0xFF
        if key in (ord("q"), ord("Q")):
            break
        if key in (ord("1"), ord("2"), ord("3"), ord("4"), ord("5")):
            set_mode(key - ord("0"), now)
        if mode == 5:                                     # SPACE play/stop, N next song, B full song / best part
            if key == 32:
                dance_autoplay = False
                dance.toggle(now)
            elif key in (ord("n"), ord("N")):
                dance.load(dance.idx + 1)
                dance_autoplay = True
            elif key in (ord("b"), ord("B")):
                dance.full = not dance.full
                if dance.state == "playing":
                    dance.play(now)
        if key == 32 and mode == 4:                      # SPACE = pause / resume the conversation
            print("[ai] conversation", "ON" if ai.toggle_pause(now) else "PAUSED")
        if key in (ord("e"), ord("E")) and not (mode == 4 and ai.state == "listening"):
            error_moment(now)                             # E = ERROR moment (for the demo video)
        if key in (ord("m"), ord("M")) and not (mode == 4 and ai.state == "listening"):
            music_moment(now)                             # M = alien music moment (great for the demo video)
        if key in (ord("p"), ord("P")) and mode in (3, 4):   # UPGRADE: hold / release the current pose
            pose_held = not pose_held
            print("[pose]", "HELD" if pose_held else "released")
        if key in (ord("r"), ord("R")) and mode == 2:
            challenge.reset(now)
        for b in console.buttons():
            if mode == 5 and b == 2:                     # in song dance the middle button = play / stop
                dance_autoplay = False
                dance.toggle(now)
                continue
            if mode == 4 and b == 2:                     # in AI chat the middle button = pause / resume
                ai.toggle_pause(now)
                continue
            if b in (1, 2, 3):
                if b == 2 and mode == 2 and challenge.phase == "over":
                    challenge.reset(now)
                else:
                    set_mode(b, now)


        # ---- mode logic
        frame_dt = min(now - last_frame_t, 0.1)
        last_frame_t = now
        events = []
        limbs = {}
        dance_info = None
        title = MODE_NAMES[mode]
        default_mood = "neutral"
        if mode == 1:
            talk.update(gestures, now, memory, events)
            msg = talk.msg
            sub = talk.sub
            lcd2 = msg
            default_mood = "neutral" if talk.quiz is None else "excited"
        elif mode == 2:
            challenge.update(m, now, events)
            limbs = challenge.demo_limbs()
            msg, sub = challenge.texts(now)
            sub = ("%s   SCORE %d   x%.2f   LIVES %d" %
                   (sub, challenge.score, challenge.mult(), challenge.lives)).strip()
            lcd2 = "S%d x%.1f L%d" % (challenge.score, challenge.mult(), challenge.lives)
        elif mode == 5:
            if dance_autoplay and dance.state == "ready" and now > speak_until:
                dance_autoplay = False
                dance.play(now)
            dance_info = dance.update(now)
            if dance.ended:
                dance.ended = False
                fire("bow", "", "happy", now, hold=2.0)
            msg, sub = dance.texts()
            default_mood = "excited" if dance.state == "playing" else "happy"
            if dance_info:
                lcd2 = "%3.0fBPM bar %d" % (dance_info["bpm"], dance_info["bar"] + 1)
            else:
                lcd2 = msg
        elif mode == 4:
            limbs = mirror_limbs(m)                      # it still moves with you while you chat
            ai.update(now, speak_until)
            done = ai.poll()
            if done:
                kind, text, ai_mood = done
                if kind == "reply":
                    fire(AI_REACT.get(ai_mood, ""), AI_STING.get(ai_mood, "happy"),
                         AI_FACE.get(ai_mood, "happy"), now, hold=4.0, say=text)
                elif kind == "nothing":
                    pass                                 # only noise: quietly listen again
                else:
                    fire("shake", "no", "confused", now, hold=2.0)
            msg, sub = ai.texts()
            default_mood = {"listening": "listening", "thinking": "thinking",
                            "loading": "thinking", "error": "confused"}.get(ai.state, "happy")
            lcd2 = {"listening": "LISTENING...", "thinking": "THINKING...",
                    "loading": "LOADING AI..."}.get(ai.state, msg)
        else:
            limbs = mirror_limbs(m)
            party.update(m, now, frame_dt, events)
            energy = m.get("energy", 0.0)
            if energy > 6:
                default_mood, msg = "excited", "FIGHT FOR THAT RHYTHM, CHAMP!"
                if now - last_dance_say > 8.0 and now > speak_until:
                    last_dance_say = now
                    events.append(("", "excited", "", SAY_DANCE))
            elif m["ok"]:
                default_mood, msg = "happy", "RIGHT BESIDE YOU, TEAMMATE!"
            else:
                msg = "STEP INTO THE RING, CHAMP"
            party_msg, sub = party.texts(now)
            if party_msg:
                msg = party_msg
            lcd2 = msg

        for name, sound, mood, say in events:
            fire(name, sound, mood, now, say=say)

        # Occasional spontaneous alien thoughts. Never interrupt another spoken line.
        if mode == 1 and now >= next_fidget:
            next_fidget = now + random.uniform(10.0, 20.0)
            if now > speak_until + 2.0 and now > mood_until and not events and talk.quiz is None:
                fire(random.choice(IDLE_MOVES), "", "", now)

        if mode == 1 and now >= next_error:
            next_error = now + random.uniform(25.0, 45.0)
            if now > speak_until + 1.5 and now > mood_until and not events and talk.quiz is None:
                error_moment(now)
                next_random_line = max(next_random_line, now + 10.0)
        if now >= next_random_line and now > speak_until and not events and mode not in (4, 5):
            random_line = random.choice(ALIEN_RANDOM_LINES)
            fire(random.choice(IDLE_MOVES),
                 "excited" if LINE_MOOD.get(random_line) == "excited" else "happy",
                 LINE_MOOD.get(random_line, "happy"), now, hold=2.5, say=random_line)
            next_random_line = now + random.uniform(40.0, 75.0)

        if now - last_seen > 3.0 and mode not in (1, 4, 5):
            default_mood, msg = "sleep", "YOUR CORNER IS WAITING, CHAMP..."
            if not lost_said:                                # ask once per absence
                lost_said = True
                fire("", "confused", "", now, say=SAY_LOST)
        if now < banner_until:
            msg = banner
            lcd2 = banner
        mood = forced_mood if now < mood_until else default_mood
        if mode == 4 and ai.state in ("listening", "thinking", "loading"):
            mood = default_mood
        speaking = now < speak_until

        # ---- send to Godot
        if now - last_send >= 1.0 / SEND_HZ:
            last_send = now
            packet = {
                "mode": mode,
                "title": title,
                "msg": msg,
                "sub": sub,
                "mood": mood,
                "react": react,
                "react_id": react_id,
                "limbs": limbs,
                "arm_limbs": [RIGHT_ARM_LIMB, LEFT_ARM_LIMB],
                "hand_open": now < hand_open_until,          # NEW: Godot shows the open hand of limb 1
                "speaking": speaking,                        # NEW: true while it is talking
                "body": {
                    "ok": m["ok"],
                    "x": m.get("body_x", 0.0) if mode in (3, 4) else 0.0,
                    "lean": m.get("lean", 0.0) * LEAN_SIGN if mode in (3, 4) else 0.0,
                    "bounce": m.get("bounce", 0.0) if mode == 3 else 0.0,
                    "crouch": m.get("crouch", 0.0) if mode in (3, 4) else 0.0,
                },
                "held": pose_held,
                "dance": dance_info or {},
            }
            if pose_held and mode in (3, 4):           # UPGRADE: frozen pose for screenshots / video
                if not held_limbs:
                    held_limbs, held_body = dict(limbs), dict(packet["body"])
                packet["limbs"], packet["body"] = held_limbs, held_body
            else:
                held_limbs, held_body = {}, {}
            try:
                sock.sendto(json.dumps(packet).encode(), GODOT_ADDR)
            except OSError:
                pass

        # ---- ESP32
        console.face(mood, speaking)
        console.lcd(MODE_NAMES[mode], lcd2)

        # ---- webcam window
        dt = now - fps_t
        fps_t = now
        if dt > 0:
            fps = fps * 0.9 + (1.0 / dt) * 0.1
        display = cv2.flip(frame, 1)
        draw(display, m, hands, mode, title, msg, sub, fps,
             challenge.target() if mode == 2 else None)
        cv2.imshow("ALIEN - ALIEN COMPANION", display)

    dance.stop()
    ai.shutdown()
    memory.save()
    cam.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()