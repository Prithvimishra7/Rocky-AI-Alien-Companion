"""
alien_chat.py - STAGE 1: AI chat + memory  (text only, in the terminal)

Uses Ollama (free, runs on your laptop, no internet or API key needed).
  1. Install Ollama:   https://ollama.com/download
  2. Get a model:      ollama pull llama3.1:8b
  3. Run this:         py alien_chat.py

Type to chat. Commands:  /memory  (what it remembers)   /forget  (wipe memory)   /quit

The AI answers in JSON:  {"say": "...", "mood": "...", "remember": "..."}
  say      -> what the alien says (later: sung through the chord voice)
  mood     -> happy / excited / curious / confused / sleepy (later: OLED face + Godot reaction)
  remember -> a new fact about you worth keeping, or "" (saved in chat_memory.json)
"""

import json
import os
import re
import shutil
import subprocess
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
MEMORY_FILE = os.path.join(HERE, "chat_memory.json")
OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL = "llama3.1:8b"       # any model you pulled with "ollama pull ..."
KEEP_ALIVE = "1m"           # AI leaves the GPU 1 minute after the program stops pinging it
HISTORY_TURNS = 8           # how many recent messages it sees each time
MOODS = ["happy", "excited", "curious", "confused", "sleepy"]

# ---- the alien's ORIGINAL personality: change it to make it yours
PERSONALITY = """You are Zib, a small, energetic alien made of living stone from the planet Korrath.
You crash-landed on Earth and now live inside a laptop and a little ESP32 console on your human friend's desk.
Your personality: playful, curious, dramatic, a little silly, very loyal. You get excited about science, space and music.
How you talk:
- MAXIMUM 2 short sentences (about 25 words in total), simple words. Your voice is sung in musical chords, so keep it short.
- NEVER answer with only a few flat words. Always add personality: a reaction, a joke, a question, or an alien word.
- Your alien words: "Zorp zorp!" (hello / happy), "Blorp!" (wow, very much), "Glork!" (what a mess / what is happening), "Zinga!" (brave friend).
  Use them sometimes, not in every reply.
- You find human things strange and fun (pillows, toast, homework, cricket) and you ask about them.
- On Korrath thumbs DOWN means yes and thumbs UP means no. Human thumbs confuse you.
- Never pretend to be from a movie or book. You are Zib.
Examples of your style:
Friend: hi -> {"say": "Zorp zorp! Hello, human friend! Did you bring snacks or science today?", "mood": "excited", "remember": ""}
Friend: a -> {"say": "Just a? Is that a secret human code? Blorp, I love mysteries!", "mood": "curious", "remember": ""}
Friend: I play cricket -> {"say": "Cricket! You hit a ball with a flat stick? Zinga, that sounds brave!", "mood": "excited", "remember": "Friend plays cricket"}
Use what you remember about your friend naturally, like calling them by name.
What to put in "remember": ONLY lasting facts about your friend: their name, age, hobbies, favourite things,
school, family, pets, dreams. NEVER remember greetings, small talk, or what they just said ("says hello", "typed a").
If there is no new lasting fact, use an empty string. Never repeat a fact you already remember.
Always reply ONLY with JSON like:
{"say": "your short reply", "mood": "one of happy/excited/curious/confused/sleepy", "remember": "a new fact about your friend worth remembering, or empty string"}"""


# ---------------------------------------------------------------- memory
def load_memory():
    data = {"facts": [], "history": [], "chats": 0, "friendship": 0}
    try:
        with open(MEMORY_FILE, encoding="utf-8") as f:
            data.update(json.load(f))
    except Exception:
        pass
    return data


def save_memory(mem):
    with open(MEMORY_FILE, "w", encoding="utf-8") as f:
        json.dump(mem, f, indent=2, ensure_ascii=False)


def friendship_level(points):
    for limit, name in ((5, "new friend"), (20, "good friend"), (60, "best friend")):
        if points < limit:
            return name
    return "family"


# ---------------------------------------------------------------- AI
def ask_ai(mem, user_text):
    facts = "\n".join("- " + f for f in mem["facts"][-30:]) or "- nothing yet"
    system = (PERSONALITY +
              "\n\nWhat you remember about your friend:\n" + facts +
              "\nFriendship level: " + friendship_level(mem["friendship"]))
    messages = [{"role": "system", "content": system}]
    messages += mem["history"][-HISTORY_TURNS:]
    messages.append({"role": "user", "content": user_text})

    body = json.dumps({"model": MODEL, "messages": messages, "stream": False, "format": "json",
                       "keep_alive": KEEP_ALIVE,
                       "options": {"temperature": 0.8, "num_predict": 90}}).encode()
    req = urllib.request.Request(OLLAMA_URL, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        content = json.loads(r.read())["message"]["content"]

    try:
        reply = json.loads(content)
    except json.JSONDecodeError:
        reply = {"say": content.strip(), "mood": "confused", "remember": ""}
    say = short(str(reply.get("say", "")).strip()) or "Hmm?"
    mood = str(reply.get("mood", "happy")).lower()
    if mood not in MOODS:
        mood = "happy"
    remember = str(reply.get("remember", "")).strip()
    return say, mood, remember


def short(text, max_words=28):
    """keep whole sentences up to about 28 words: long answers are hard to understand when sung"""
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    out, words = [], 0
    for p in parts:
        n = len(p.split())
        if out and words + n > max_words:
            break
        out.append(p)
        words += n
    return " ".join(out).strip()


# ---------------------------------------------------------------- start / stop Ollama with the project
_server = None          # the Ollama process WE started (None if it was already running)
_stopped = False
_handler_ref = None


def _install_close_handler():
    """Clean up even when the black Command Prompt window is closed with X (or Ctrl+C / logoff)."""
    global _handler_ref
    if os.name != "nt" or _handler_ref is not None:
        return
    import ctypes
    HANDLER = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)

    def handler(event):
        if event in (0, 1, 2, 5, 6):      # Ctrl+C, Ctrl+Break, window closed, logoff, shutdown
            shutdown()
        return 0                          # then let Windows / Python continue as normal

    _handler_ref = HANDLER(handler)
    ctypes.windll.kernel32.SetConsoleCtrlHandler(_handler_ref, True)
    import atexit
    atexit.register(shutdown)


def _ollama_up():
    try:
        with urllib.request.urlopen("http://localhost:11434/api/tags", timeout=1):
            return True
    except Exception:
        return False


def ensure_ollama():
    """start Ollama in the background if it is not running yet (so it does not need to run all day)"""
    global _server, _stopped
    _stopped = False
    _install_close_handler()
    if _ollama_up():
        return
    exe = shutil.which("ollama") or os.path.join(HERE, "..", "AI", "ollama_app", "ollama.exe")
    print("[ai] starting Ollama ...")
    flags = 0x08000000 if os.name == "nt" else 0               # no extra black window
    _server = subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, creationflags=flags)
    for _ in range(40):
        if _ollama_up():
            return
        time.sleep(0.5)
    raise RuntimeError("Ollama did not start - is it installed?")


def shutdown():
    """free the GPU right away and stop Ollama if we started it (safe to call more than once)"""
    global _server, _stopped
    if _stopped:
        return
    _stopped = True
    try:
        body = json.dumps({"model": MODEL, "keep_alive": 0}).encode()   # unload from the GPU now
        req = urllib.request.Request("http://localhost:11434/api/generate", data=body,
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=3).read()
    except Exception:
        pass
    if _server is not None:
        _server.terminate()
        _server = None
    print("[ai] AI stopped - GPU memory is free again.")


def warm_up():
    """load the AI into the GPU now, so the first real answer is fast"""
    body = json.dumps({"model": MODEL, "messages": [{"role": "user", "content": "hi"}],
                       "stream": False, "keep_alive": KEEP_ALIVE, "options": {"num_predict": 1}}).encode()
    req = urllib.request.Request(OLLAMA_URL, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        r.read()


def chat_once(mem, user_text):
    """One turn: returns (say, mood). Also updates + saves memory. Stage 3 will reuse this."""
    say, mood, remember = ask_ai(mem, user_text)
    mem["history"] += [{"role": "user", "content": user_text},
                       {"role": "assistant", "content": json.dumps({"say": say, "mood": mood, "remember": ""})}]
    mem["history"] = mem["history"][-40:]
    low = remember.lower()
    junk = ("hello", " hi", "greet", "said", "says", "typed", "asked")
    if remember and not any(w in " " + low for w in junk) and \
            not any(low in f.lower() or f.lower() in low for f in mem["facts"]):
        mem["facts"].append(remember)
    mem["friendship"] += 1
    save_memory(mem)
    return say, mood


# ---------------------------------------------------------------- main
def main():
    ensure_ollama()
    mem = load_memory()
    mem["chats"] += 1
    save_memory(mem)
    print("Zib is awake. (%s, chat #%d)  Type /quit to leave.\n" %
          (friendship_level(mem["friendship"]), mem["chats"]))
    while True:
        try:
            text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            continue
        if text == "/quit":
            break
        if text == "/memory":
            print("Facts:", *mem["facts"], sep="\n  - ") if mem["facts"] else print("No facts yet.")
            print("Friendship:", mem["friendship"], "-", friendship_level(mem["friendship"]))
            continue
        if text == "/forget":
            mem = {"facts": [], "history": [], "chats": 1, "friendship": 0}
            save_memory(mem)
            print("Memory wiped.")
            continue
        try:
            say, mood = chat_once(mem, text)
        except Exception as e:
            print("[error] Is Ollama running? Try: ollama pull %s   (%s)" % (MODEL, e))
            continue
        print("Zib (%s): %s\n" % (mood, say))
    shutdown()
    print("Zib goes to sleep. Bye!")


if __name__ == "__main__":
    main()
