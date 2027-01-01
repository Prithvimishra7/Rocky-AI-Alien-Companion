# Rocky – AI Alien Companion

A real-time interactive alien companion that lives on my desk.

- A **webcam** watches me. **MediaPipe** finds my body pose and hand signs.
- A **3D alien in Godot** copies my movements live, reacts to hand signs and plays games with me.
- An **ESP32** console shows his animated **face on an OLED**, text on an **LCD**, and has **3 buttons**.
- I can **talk to him by voice**: **Whisper** hears me, a **local LLM (Llama 3.1 8B via Ollama)** thinks, and he answers in a musical **chord voice**.
- Everything runs **offline on the laptop**: no cloud and no API keys.

📁 **All project files are in the [`Rocky-AI-Alien-Companion/`](Rocky-AI-Alien-Companion) folder.**

*Inspired by Rocky from Project Hail Mary (fan project, not affiliated with the book or film).*

![demo](Rocky-AI-Alien-Companion/docs/demo.gif)

| Mirror mode | Challenge mode |
|---|---|
| ![mirror](Rocky-AI-Alien-Companion/docs/screenshot_mirror.png) | ![challenge](Rocky-AI-Alien-Companion/docs/screenshot_challenge.png) |

![ESP32 console](Rocky-AI-Alien-Companion/docs/wiring.png)

---

## Contents

1. [What it can do](#1-what-it-can-do)
2. [How it works](#2-how-it-works)
3. [The files](#3-the-files)
4. [Hardware and wiring](#4-hardware-and-wiring)
5. [Installation, step by step](#5-installation-step-by-step)
6. [How to run it](#6-how-to-run-it)
7. [Controls](#7-controls)
8. [Settings you can tune](#8-settings-you-can-tune)
9. [Troubleshooting](#9-troubleshooting)
10. [Tech used](#10-tech-used)
11. [Roadmap](#11-roadmap)

---

## 1. What it can do

| Mode | Key | What happens |
|---|---|---|
| **1 · TALK** | `1` | Reacts to hand signs: 👍 👎 ✊ ✌️ ☝️ 🤟, and two open palms = jazz hands. Every ~12 s he asks a **yes/no quiz** question. On his planet, **thumbs down = YES** and **thumbs up = NO**. Random "glitch" moments with alien sounds |
| **2 · CHALLENGE** | `2` | Rocky shows a pose (11 poses: T-pose, hands up, superhero, cross arms…) and you copy it before the timer runs out. Score, streak multiplier, 3 lives, and it speeds up each round |
| **3 · MIRROR** | `3` | Copies your **arms in 3D**, body lean, position, bounce and crouch. **Clap** → he bounces. A **dance meter** fills when you move a lot → party spin. Every ~25 s a **freeze game**: stand still to win |
| **4 · AI CHAT** | `4` | Just talk. The mic turns on by itself, it stops when you stop speaking, and he answers out loud with a mood (face, chord, body move). He **remembers facts about you** between sessions |
| **5 · SONG DANCE** | `5` | Put mp3s in a folder. Each song is analysed once (tempo, beats, energy), then he dances **exactly on the beat**, with bigger moves in louder parts |

He also has **memory**: he counts how often you do each gesture, and after 5 fist bumps he greets you with *"Grace is back!"*. He says random thoughts now and then, and asks *"Where did you go?"* when you leave the camera.

---

## 2. How it works

```
                 ┌─── UDP · JSON · 30 Hz ───► Godot 4 (rig_controller.gd) ──► 3D Rocky
                 │
Webcam ──► brain.py ── MediaPipe pose (33 points) + gesture recogniser
                 │
                 ├─── USB serial 921600 ────► ESP32 (display_bridge.ino) ──► OLED face + LCD text
                 │◄── USB serial ───────────── ESP32 buttons
                 │
                 ├─── alien_chat.py ──► Ollama  (llama3.1:8b, runs on the laptop)
                 ├─── voice_test.py ──► faster-whisper (speech → text)
                 └─── speakers ───────  chord-vocoder voice + music made in code
```

**brain.py is the only part that thinks.** Godot and the ESP32 just show what it sends.

### The main loop (brain.py, about 30 times a second)

1. **Camera:** OpenCV reads a frame.
2. **Tracker:** MediaPipe finds the body points. The hand-sign AI runs **only in mode 1**, to keep the FPS high.
3. **Input:** keys and ESP32 buttons.
4. **Mode logic:** the current mode decides **events** (move + sound + mood + sentence).
5. **`fire()`** plays each event.
6. **Send:** a JSON packet to Godot over **UDP** (`127.0.0.1:4242`, 30 Hz), and the face picture + LCD text to the ESP32.
7. **Show:** the webcam window with your skeleton drawn on it.

### Body tracking maths

- Body points → **vectors** (shoulder→elbow, elbow→wrist).
- **Dot product** → the shoulder-**raise** angle (0° = arm down, 90° = sideways, 180° = up) and the **elbow** angle (180° = straight).
- Measured in **3D** (MediaPipe world points, so an arm pointing at the camera is read correctly), with a **2D fallback**.
- Mapped to Rocky's limbs: `lift = MAX_LIFT × (raise/180)^1.7`, `bend = (180 − elbow) × 0.6`.
- `visible()` ignores points MediaPipe is less than 50% sure about. `clamp()` keeps every value in safe limits. **Smoothing** removes jitter.
- Also measured: body position, **lean**, **bounce** (hips vs their slow average), **crouch** and movement **energy**.

### Godot side (rig_controller.gd)

- Listens for UDP packets on port **4242** and reads the JSON.
- The model has 5 limbs (`Limb1…5_Shoulder`, `LimbN_Elbow`). Each limb gets its **own lift axis**, worked out from the direction it points, so every limb swings up and down correctly.
- Every joint moves with **spring physics** (stiffness + damping) for smooth, natural motion. Mirror mode and song dance use stiffer springs, so there's less lag.
- 20+ hand-animated reactions: nod, wave, dab, flex, star jump, bow, glitch…
- An on-screen HUD shows the mode, message and hints.

### Voice and music (no recorded audio)

- **Voice:** Windows text-to-speech says each line, then a **channel vocoder** (FFT, 28 frequency bands) puts the loudness of the speech onto a **chord**. So Rocky **sings his words**, and the chord changes with his mood (happy, excited, confused, neutral, sleep). Voice files are made once and cached.
- **Music:** theremin, handpan and vibraphone sounds generated with NumPy, playing a happy C-G-Am-F progression.

### The AI (mode 4)

- **Ears: faster-whisper** turns your speech into text. brain.py uses the `base.en` model, on an NVIDIA GPU if there is one, otherwise the CPU.
- **Brain: Ollama** runs **Llama 3.1 8B** locally. `alien_chat.py` sends a personality prompt, your last 8 messages, and the facts he remembers about you.
- The AI must answer in **JSON**: `{"say": "...", "mood": "...", "remember": "..."}`.
  - `say` is sung with the chord voice (cut to about 28 words).
  - `mood` sets his face, chord and body move.
  - `remember` is a new lasting fact about you, saved in `chat_memory.json`.
- Ollama is **started automatically** if it isn't running, and the model is **unloaded from the GPU** when you quit.

### ESP32 (display_bridge.ino)

- The laptop sends `F` + 1024 bytes (one 128×64 OLED picture, 1 bit per pixel) at 10 fps, and `L0text` / `L1text` for the 2 LCD rows.
- The ESP32 sends `B01`/`B11`/`B21` when a button is pressed (30 ms debounce).
- It shows *"Waiting for PC…"* if nothing arrives for 4 seconds.

---

## 3. The files

```
(repo)
├── README.md
├── .gitignore
├── LICENSE
└── Rocky-AI-Alien-Companion/
    ├── python/
    │   ├── brain.py           ← main program: tracking, 5 modes, voice, music, sends to Godot + ESP32
    │   ├── alien_chat.py      ← AI chat + memory (Ollama). Can also run alone in the terminal
    │   ├── voice_test.py      ← speech-to-text (faster-whisper). Can also run alone to test the mic
    │   └── requirements.txt
    ├── godot/
    │   ├── project.godot
    │   ├── MAIN.tscn          ← scene: model, light, camera, floor
    │   ├── rig_controller.gd  ← receives the UDP packets and animates Rocky
    │   └── icon.svg
    ├── esp32/
    │   └── display_bridge/display_bridge.ino
    └── docs/                  ← demo GIF, screenshots, wiring
```

**Not in the repo (you add them):** the MediaPipe `.task` models, the 3D model `statue.glb`, songs, and sound effects. Files made on the first run: `rocky_voice/`, `memory.json`, `chat_memory.json`, `AI/whisper_models/`.

---

## 4. Hardware and wiring

The ESP32 part is **optional**. Everything else works without it.

| Part | Connection |
|---|---|
| ESP32 DevKit | USB cable to the laptop |
| 0.96" SSD1306 OLED (I2C, 128×64) | SDA → **G21** · SCL → **G22** · VCC → 3V3 · GND → GND |
| 16×2 LCD with I2C backpack | SDA → **G21** · SCL → **G22** · VCC → 5V · GND → GND (shares the I2C bus) |
| 3 push buttons | **G25** (left) / **G26** (middle) / **G27** (right) → button → GND. Internal pull-ups, no resistors needed |

The wiring diagram is in [`docs/wiring.png`](Rocky-AI-Alien-Companion/docs/wiring.png). The OLED and LCD addresses are found automatically.

---

## 5. Installation, step by step

Tested on **Windows** (the talking voice uses Windows' built-in speech).

### Step 1: Python

Install **Python 3.10, 3.11 or 3.12** from [python.org](https://www.python.org/downloads/). Tick **"Add Python to PATH"** during install.

### Step 2: Python packages

```
cd Rocky-AI-Alien-Companion/python
pip install -r requirements.txt
```

This installs mediapipe, opencv-python, numpy, sounddevice, pyserial, faster-whisper and librosa.

### Step 3: MediaPipe models

Download both files and put them in `python/`, next to brain.py:
- [pose_landmarker_lite.task](https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/latest/pose_landmarker_lite.task): body pose, 33 points
- [gesture_recognizer.task](https://storage.googleapis.com/mediapipe-models/gesture_recognizer/gesture_recognizer/float16/latest/gesture_recognizer.task): hand signs

### Step 4: Godot and the 3D model

1. Install **Godot 4** (the standard version, not .NET) from [godotengine.org](https://godotengine.org/download).
2. The Rocky model is **not included**, because it belongs to its creators. Get it from its official source, convert it to `.glb` if needed, and save it as **`godot/statue.glb`**.
   The script needs these node names in the model: `Torso`, `Limb1_Shoulder` … `Limb5_Shoulder`, `Limb1_Elbow` … `Limb5_Elbow`, and optionally `Limb1_Elbow_Open` (the open hand).
3. In Godot, click **Import**, choose `godot/project.godot`, and open it.

### Step 5: ESP32 (optional)

1. Install the **Arduino IDE** and the **ESP32 board package** (Boards Manager → "esp32" by Espressif).
2. Library Manager → install **Adafruit SSD1306**, **Adafruit GFX Library** and **LiquidCrystal I2C**.
3. Open `esp32/display_bridge/display_bridge.ino`, select **ESP32 Dev Module** and your COM port, and upload.
4. **Close the Serial Monitor** afterwards, because brain.py needs the port.

### Step 6: AI chat (optional, for mode 4)

1. **Install Ollama:** download it from [ollama.com/download](https://ollama.com/download) and install it. It runs AI models locally, for free.
2. **Download the model** in a terminal (about 4.7 GB, once):
   ```
   ollama pull llama3.1:8b
   ```
3. **Check it works:**
   ```
   ollama list
   ```
   `llama3.1:8b` should be listed. You can also chat in the terminal with `python alien_chat.py`.
4. **Speech-to-text:** nothing to install. faster-whisper downloads its model by itself the first time (into `AI/whisper_models/`).
   - Test your microphone: `python voice_test.py --list` shows the mic numbers, and `python voice_test.py` lets you talk and see the text.
   - *Optional, faster on an NVIDIA GPU:* `pip install nvidia-cublas-cu12 nvidia-cudnn-cu12`
5. **Recommended hardware:** an NVIDIA GPU with 8 GB of VRAM makes answers fast (a few seconds). On CPU only it works, but slower.
6. **A smaller model** for weaker laptops: `ollama pull llama3.2:3b`, then change `MODEL = "llama3.2:3b"` in `alien_chat.py`.

### Step 7: Songs (optional, for mode 5)

Put your own `.mp3`/`.wav` files in `python/songs/`. Each song is analysed once (10–20 s) and cached.

### Step 8: Alien sound effects (optional, for mode 1)

Put `.wav` files in `python/alien_sfx/`. They play during "glitch" moments.

---

## 6. How to run it

1. **Open the Godot project and press Play (F5).** It shows *"Waiting for brain.py …"*.
2. **Start brain.py** in a terminal inside `Rocky-AI-Alien-Companion/python/`:

```
python brain.py                          # webcam + Godot (no ESP32)
python brain.py --port COM5              # with the ESP32 on COM5 (check the port in the Arduino IDE)
python brain.py --port COM5 --mic 2      # choose microphone 2 for AI chat
python brain.py --cam 1                  # use webcam number 1 (e.g. a USB webcam)
```

3. **Click the webcam window** so it gets your key presses. Rocky starts in **mode 3 (Mirror)**.

**Other options:**

```
python brain.py --say "Hello human"      # test the voice only (no camera)
python brain.py --self-test              # check the angle maths (no camera)
python brain.py --no-speech              # chord sounds only, no talking
python brain.py --mute                   # no sound at all
python brain.py --rebuild-voice          # remake all voice files (if the voice sounds broken)
python brain.py -h                       # list every option
```

The first run takes about 20 seconds in the background to make the voice files. After that they're cached.

---

## 7. Controls

**Webcam window (brain.py)**

| Key | Action |
|---|---|
| `1`–`5` | Switch mode |
| `Q` | Quit |
| `M` | Alien music moment |
| `E` | Glitch / error moment |
| `P` | Freeze the current pose (modes 3, 4) for screenshots |
| `R` | Restart the challenge (mode 2) |
| `SPACE` | Mode 4: pause / resume the conversation · Mode 5: play / stop |
| `N` / `B` | Mode 5: next song / full song vs best part |

**ESP32 buttons:** left / middle / right = modes 1 / 2 / 3. The middle button also pauses AI chat (mode 4), plays/stops the song (mode 5), and restarts a finished challenge.

**Godot window (testing):** hold `1`–`5` to test a limb, `F` to flip a limb that moves the wrong way, `H` to open or close the hand.

---

## 8. Settings you can tune

**brain.py (top of the file)**

| Setting | Default | Meaning |
|---|---|---|
| `RIGHT_ARM_LIMB` / `LEFT_ARM_LIMB` | `limb1` / `limb5` | Which of Rocky's limbs copies which of your arms |
| `MAX_LIFT` | 120 | Limb lift (°) when your arm is straight up |
| `LIFT_CURVE` | 1.7 | Higher = small arm raises move the limb less |
| `LOWER_GAIN` | 0.6 | How strongly your elbow bend moves the lower limb |
| `LEAN_SIGN` | 1.0 | Set to `-1.0` if he leans the wrong way |
| `SEND_HZ` | 30 | Packets per second to Godot |
| `mode = 3` (in `main()`) | 3 | The mode it starts in |

**alien_chat.py:** `MODEL` (which Ollama model), `PERSONALITY` (how he talks), `HISTORY_TURNS` (how much of the chat he sees).

**rig_controller.gd:** `stiffness`, `damping`, `mirror_stiffness`, `max_lift_deg`, `move_strength`, `dance_strength`, and `FLIP` for each limb.

---

## 9. Troubleshooting

| Problem | Fix |
|---|---|
| `MISSING: pose_landmarker_lite.task` | Download the 2 `.task` files (Step 3) into `python/` |
| Godot says "Waiting for brain.py…" | Start brain.py. Both must run on the same laptop (port 4242) |
| A limb moves down instead of up | In Godot, hold its number key, press `F`, and copy the printed value into `FLIP` |
| "could not open COM5" | Wrong port, or the Arduino Serial Monitor is still open |
| No voice, only chords | The voice needs Windows + `sounddevice`. Try `python brain.py --say hello` |
| The voice sounds broken | `python brain.py --rebuild-voice` |
| AI chat: "AI PROBLEM" | Is Ollama installed? Run `ollama pull llama3.1:8b`, and test with `python alien_chat.py` |
| AI doesn't hear me | `python voice_test.py --list`, then run brain.py with `--mic <number>` |
| Low FPS | Close other apps. Hand signs only run in mode 1, so other modes are faster |

---

## 10. Tech used

| Area | Tools |
|---|---|
| Computer vision | OpenCV, MediaPipe Pose Landmarker + Gesture Recognizer |
| Maths | Vectors, dot product, 3D joint angles, smoothing, spring–damper physics |
| AI | Ollama + Llama 3.1 8B (local LLM, JSON output, memory), faster-whisper (speech-to-text) |
| Audio / DSP | NumPy FFT channel vocoder, synthesised instruments, librosa beat tracking |
| 3D | Godot 4, GDScript, procedural rig animation |
| Embedded | ESP32, Arduino C++, I2C OLED + LCD, buttons with debounce |
| Communication | UDP (JSON, 30 Hz), USB serial (921600 baud) |

---

## 11. Roadmap

- [ ] **Digital twin:** sync Rocky with my self-designed, **3D-printed 4-DOF robotic arm**, so the real arm copies me too
- [ ] 3D-printed case for the ESP32 console
- [ ] Wireless ESP32 (WiFi/UDP instead of USB)
- [ ] Demo video + wiring photos in `docs/`

---

## License

Code: **MIT**, see [LICENSE](LICENSE).
The 3D model, sound effects, songs and MediaPipe models are **not included** and not covered by this licence. They belong to their owners.
