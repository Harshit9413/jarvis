"""Jarvis entry point.

    ./run.sh                        start Jarvis hands-free: say "Jarvis, ..." (same as `python main.py listen`)
    python main.py chat             talk to Jarvis by typing
    python main.py hear             test your mic: prints what Jarvis heard, no AI
    python main.py say "Hello"      test Jarvis's speaking voice
    python main.py voices           hear every available voice, each naming itself
    python main.py app vscode       run a Phase 1 tool by hand, no AI involved
    python main.py site youtube
    python main.py folder jarvis
    python main.py contact manager boss@company.com   let Jarvis email this person
    python main.py list
"""
import argparse
import json
import logging
import os
import re
import sys
import tempfile
import time
import traceback

import config
from tools import confirm
from tools.app_tools import open_application, open_project_folder
from tools.browser_tools import open_website

TOOLS = {"app": open_application, "site": open_website, "folder": open_project_folder}
FOLLOW_UP_SECONDS = 20  # after Jarvis speaks you can answer without saying the wake word again
STOP_PHRASES = {"stop listening", "exit", "quit", "shut down"}  # close Jarvis; "bye" only puts it to sleep


def start_jarvis():
    from agent import Jarvis
    from memory.database import Memory

    if not config.OPENROUTER_API_KEY:
        sys.exit("No API key. Copy .env.example to .env and set OPENROUTER_API_KEY.")
    logging.basicConfig(format="  [tool] %(message)s")
    logging.getLogger("jarvis").setLevel(logging.INFO)  # show tool calls, not HTTP chatter
    memory = Memory(config.MEMORY_DB)  # remembers across restarts; the file is private (mode 600)
    memory.prune()
    return Jarvis(memory=memory)


def chat() -> None:
    jarvis = start_jarvis()
    confirm.set_asker(lambda question: input(f"{question} [y/N] ").strip().lower() in ("y", "yes"))
    try:
        while True:
            text = input("You: ").strip()
            if text.lower() in ("q", "quit", "exit"):
                break
            if text:
                try:
                    print("Jarvis:", jarvis.handle(text))
                except Exception as error:  # one bad request must never end the session
                    print(f"Jarvis: Sorry, something went wrong with that one ({type(error).__name__}).")
    except (EOFError, KeyboardInterrupt):
        print()


def listen_forever() -> None:
    """Hands-free loop: wait for speech, act on anything that starts with the wake word, repeat."""
    from voice.speech_to_text import is_goodbye, is_yes, listen_hands_free, strip_wake_word
    from voice.text_to_speech import speak

    jarvis = start_jarvis()

    def say(text: str) -> None:
        print("Jarvis:", text)
        speak(text)

    def ask_by_voice(question: str) -> bool:  # approval comes from your voice, never from the AI
        say(f"{question} Say yes or no.")
        answer = listen_hands_free(max_wait=10)
        print("You said:", answer or "(nothing heard)")
        return is_yes(answer)

    confirm.set_asker(ask_by_voice)
    wake = config.WAKE_WORD
    stop_phrase = f"{wake} stop listening" if wake else "stop listening"
    print(f"Listening. Say \"{wake or 'anything'} ...\". Say \"{stop_phrase}\" or press Ctrl+C to quit.")
    awake_until, failures = 0.0, 0
    while True:
        try:
            heard = listen_hands_free()
        except KeyboardInterrupt:
            print()
            return
        except Exception as error:  # no mic, a speech model that won't load...: retry a few times, then explain and stop
            failures += 1
            print(error if isinstance(error, RuntimeError) else f"Listening failed ({type(error).__name__}: {error})")
            if failures >= 5:
                sys.exit("Giving up: listening keeps failing. Test the microphone with `python main.py hear`.")
            time.sleep(2)
            continue
        failures = 0
        try:
            if not heard:
                continue
            print("You said:", heard)
            command = strip_wake_word(heard, wake)
            if command is None and time.monotonic() < awake_until:
                command = heard  # follow-up to Jarvis's last answer
            if command is None:
                print(f"  (ignored: didn't start with \"{wake}\")")
                continue
            if command.strip(" .!?").lower() in STOP_PHRASES:
                say("Goodbye.")
                return
            if is_goodbye(command):  # pause: stop follow-ups, wait for the wake word again
                say(f"Goodbye. Say {wake or 'anything'} when you need me.")
                awake_until = 0.0
                continue
            say(jarvis.handle(command) if command else "Yes?")
            awake_until = time.monotonic() + FOLLOW_UP_SECONDS
        except KeyboardInterrupt:
            print()
            return
        except Exception:  # one bad request must never kill the assistant (a RuntimeError here is NOT a mic problem)
            traceback.print_exc()
            say("Sorry, something went wrong with that one.")


def save_contact(name: str, email: str) -> str:
    """Add or replace one contact in jarvis.json. Checked first, written all-or-nothing, readable only by you."""
    name = " ".join(name.lower().split())
    if not re.fullmatch(r"[a-z0-9][a-z0-9 _-]{0,39}", name):
        sys.exit("A contact name is 1 to 40 letters, digits, spaces, _ or -, e.g. manager.")
    path = config.ROOT / "jarvis.json"
    data = config.read_overrides()
    contacts = {str(k).lower(): v for k, v in (data.get("contacts") or {}).items()}  # one entry per name, whatever its case
    contacts[name] = email.strip()
    data["contacts"] = contacts
    try:
        config.build_contacts(data)  # rejects anything that isn't one real-looking email address
    except ValueError as error:
        sys.exit(error)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".jarvis.json.")
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(data, indent=2) + "\n")
    os.replace(temp, path)  # mkstemp creates the file with mode 600
    return f"Saved contact '{name}'. Jarvis can now email {email.strip()} (after you approve each email)."


def main() -> None:
    parser = argparse.ArgumentParser(prog="jarvis", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd")
    for cmd in TOOLS:
        sub.add_parser(cmd).add_argument("name")
    for cmd in ("chat", "listen", "hear", "voices", "list"):
        sub.add_parser(cmd)
    sub.add_parser("say").add_argument("text", nargs=argparse.REMAINDER)  # REMAINDER: "say -hello" is text, not an option
    contact = sub.add_parser("contact")
    contact.add_argument("name")
    contact.add_argument("email")

    args = parser.parse_args()
    if args.cmd in (None, "listen"):
        listen_forever()
    elif args.cmd == "chat":
        chat()
    elif args.cmd == "hear":
        from voice.speech_to_text import listen_hands_free

        print("Say something...")
        print("Heard:", listen_hands_free(max_wait=15) or "(nothing)")
    elif args.cmd == "say":
        from voice.text_to_speech import speak

        speak(" ".join(args.text))
    elif args.cmd == "voices":
        from voice.text_to_speech import audition

        audition()
    elif args.cmd == "contact":
        print(save_contact(args.name, args.email))
    elif args.cmd == "list":
        print("apps:   ", ", ".join(sorted(config.APPS)))
        print("sites:  ", ", ".join(sorted(config.WEBSITES)))
        print("folders:", ", ".join(sorted(config.FOLDERS)))
    else:
        print(TOOLS[args.cmd](args.name))


if __name__ == "__main__":
    main()
