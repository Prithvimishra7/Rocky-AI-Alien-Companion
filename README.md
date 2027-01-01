# Rocky – AI Alien Companion

A real-time interactive alien companion. A webcam tracks your body and hand signs, a 3D alien in **Godot** copies your movements live, an **ESP32** shows his animated face, and you can **talk to him by voice**. The AI runs fully offline on the laptop.

*Inspired by Rocky from Project Hail Mary (fan project, not affiliated with the book or film).*

![demo](docs/demo.gif)

---

## What it can do

| Mode | Key | What happens |
|---|---|---|
| 1 · TALK | `1` | Reacts to hand signs (👍 👎 ✊ ✌️ ☝️ 🤟). Asks yes/no quiz questions. On his planet, thumbs **down = yes** |
| 2 · CHALLENGE | `2` | Shows a pose, and you copy it before time runs out. Score, streaks and 3 lives |
| 3 · MIRROR | `3` | Copies your arms, lean, bounce and crouch live. Clap detection, dance meter, freeze game |
| 4 · AI CHAT | `4` | You talk, **Whisper** turns speech into text, a **local LLM (Ollama)** answers, and Rocky says it in a chord-vocoder voice |
| 5 · SONG DANCE | `5` | Finds the beats of a song (librosa) and dances on the beat |

Other keys: `M` music moment · `E` glitch moment · `P` hold pose · `R` restart challenge · `Q` quit.
The ESP32 buttons switch modes 1–3.

## How it works

```
            ┌──── UDP JSON, 30 Hz ───► Godot (rig_controller.gd) ── 3D Rocky
Webcam ──► brain.py (MediaPipe pose + gestures, 5 modes)
            │   ▲
            │   └── USB serial ◄── ESP32 buttons
            ├──── USB serial ────► ESP32 (display_bridge.ino) ── OLED face + LCD text
            ├──── alien_chat.py ─► Ollama (llama3.1:8b, local)
            ├──── voice_test.py ─► faster-whisper (speech → text)
            └──── speakers ──────  chord-vocoder voice + generated music
```

- **brain.py** does all the thinking. Godot and the ESP32 only display what it sends.
- **Arm angles:** MediaPipe points → vectors → dot product → shoulder-raise and elbow angles, in 3D with a 2D fallback → mapped to limb angles with a gain and a power curve.
- **Godot** moves each limb with **spring physics** (stiffness + damping), so motion is smooth, not jittery.
- **Voice:** Windows text-to-speech is passed through a channel **vocoder**, so each word is "sung" in a chord that matches Rocky's mood.

## Repository layout

```
python/   brain.py · alien_chat.py · voice_test.py · requirements.txt
godot/    project.godot · MAIN.tscn · rig_controller.gd
esp32/    display_bridge/display_bridge.ino
docs/     demo.gif · screenshots · wiring
```

## Hardware

| Part | Connection |
|---|---|
| ESP32 DevKit | USB to the laptop |
| 0.96" SSD1306 OLED (I2C) | SDA → G21 · SCL → G22 · VCC → 3V3 · GND → GND |
| 16×2 LCD with I2C backpack | SDA → G21 · SCL → G22 · VCC → 5V · GND → GND (same I2C bus) |
| 3 push buttons | G25 / G26 / G27 → button → GND (internal pull-ups) |

The wiring diagram is in [`docs/wiring.png`](docs/wiring.png).

## Setup (Windows)

**1. Python packages**

```
cd python
pip install -r requirements.txt
```

**2. MediaPipe models.** Download both into `python/` (next to brain.py):
- [pose_landmarker_lite.task](https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/latest/pose_landmarker_lite.task)
- [gesture_recognizer.task](https://storage.googleapis.com/mediapipe-models/gesture_recognizer/gesture_recognizer/float16/latest/gesture_recognizer.task)

**3. 3D model.** The Rocky model is **not included**, because it belongs to its creators. Download it from its official source, save it as `godot/statue.glb`, and open the `godot/` folder in **Godot 4**. The model needs nodes named `Torso`, `Limb1_Shoulder` … `Limb5_Shoulder` and `LimbN_Elbow`.

**4. ESP32 (optional).** Open `esp32/display_bridge/display_bridge.ino` in the Arduino IDE. Install the **Adafruit SSD1306**, **Adafruit GFX** and **LiquidCrystal I2C** libraries, then upload.

**5. AI chat (optional, mode 4)**
- Install [Ollama](https://ollama.com/download), then run `ollama pull llama3.1:8b`.
- The Whisper speech model downloads by itself the first time mode 4 starts. It uses an NVIDIA GPU if there is one, otherwise the CPU.

**6. Song dance (optional, mode 5).** Put your own mp3 files in `python/songs/`.

## Run

1. Start the Godot scene (`MAIN.tscn`). It shows *"Waiting for brain.py …"*.
2. Then start brain.py:

```
python brain.py                      # without the ESP32
python brain.py --port COM5          # with the ESP32 on COM5
python brain.py --say "Hello human"  # test the voice only
python brain.py --self-test          # test the angle maths, no camera
python brain.py -h                   # all options
```

In Godot, hold `1`–`5` to test each limb, `F` to flip a limb that moves the wrong way, and `H` to open or close the hand.

## Tech

Python · OpenCV · MediaPipe (pose + gesture) · NumPy DSP (vocoder, synthesis) · librosa · faster-whisper · Ollama (Llama 3.1 8B) · Godot 4 (GDScript) · ESP32 (Arduino C++) · UDP · serial

## Roadmap

- [ ] **Digital twin:** sync Rocky with my self-designed, 3D-printed 4-DOF robotic arm, so the real arm copies the user too
- [ ] 3D-printed case for the ESP32 console
- [ ] Wireless link (ESP32 over WiFi/UDP instead of USB)

## License

Code: MIT, see [LICENSE](LICENSE). The 3D model, sound effects and music are **not** covered and are not included.
