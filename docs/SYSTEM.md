# Jarvis: system documentation

How to install, configure, run, operate, secure and test Jarvis. For the design see [ARCHITECTURE.md](ARCHITECTURE.md); for each file see [MODULES.md](MODULES.md). Diagrams: [jarvis_architecture.drawio](jarvis_architecture.drawio).


---

## 1. Requirements

| Need | Why | Install (Ubuntu/Debian) |
|---|---|---|
| Linux with systemd user session and a desktop | Apps, reminders, notifications | — |
| Python 3.10+ | Jarvis itself | `sudo apt install python3 python3-venv` |
| `arecord` / `aplay` | Microphone and speaker | `sudo apt install alsa-utils` |
| Google Chrome | Automation browser (and the HUD) | from google.com/chrome |
| `wpctl` | Volume control | `sudo apt install wireplumber` |
| `notify-send` | Reminder pop-ups | `sudo apt install libnotify-bin` |
| `pdftotext` | PDFs in the knowledge base | `sudo apt install poppler-utils` |
| `gnome-terminal` + `claude` | "Open Claude Code" tool | optional |
| `spd-say` | Last-resort voice | `sudo apt install speech-dispatcher` (optional) |
| An OpenRouter API key | The LLM | https://openrouter.ai/keys |
| Node.js | Only for some JavaScript tests | optional |

Python packages (`requirements.txt`): faster-whisper, piper-tts, edge-tts, yt-dlp, playwright, openai, openwakeword 0.4.0, numpy, av.

## 2. Installation

```bash
cd ~/jarvis
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env && chmod 600 .env       # then put your OPENROUTER_API_KEY in it
python main.py contact manager your.manager@company.com   # optional: someone Jarvis may email
```

The first voice use downloads the Whisper model (about 150 MB for `base.en`).

## 3. Configuration

### 3.1 `.env` (all optional except the key)

`.env` is read at start; real environment variables win. Empty values count as not set. Write comments on their own lines.

| Variable | Default | Meaning |
|---|---|---|
| `OPENROUTER_API_KEY` | — (required) | LLM access. Removed from the environment after loading |
| `JARVIS_MODEL` | `openai/gpt-4o-mini` | Any OpenRouter model with tool calling |
| `JARVIS_USER_NAME` | — | Your name; used to sign emails |
| `JARVIS_WAKE_WORD` | `jarvis` | One word; sentences must start with it. Empty = answer everything |
| `JARVIS_WAKE_THRESHOLD` | `0.5` | openWakeWord sensitivity (HUD). Higher = fewer false wakes |
| `JARVIS_MIC` | `default` | ALSA device (`arecord -L`) |
| `JARVIS_VAD` | `neural` | `neural` (Silero) or `energy` (loudness) |
| `JARVIS_STT_MODEL` | `base.en` | `tiny.en` faster, `small.en` more accurate |
| `JARVIS_TTS` | `edge` | `edge` (online, natural) or `piper` (offline) |
| `JARVIS_EDGE_VOICE` | `en-GB-RyanNeural` | Edge voice name |
| `JARVIS_VOICE` | `en_GB-alan-medium` | Piper voice file in `voices/` (without `.onnx`) |
| `JARVIS_WORKSPACE` | `~/jarvis_workspace` | The only folder Jarvis creates files in |
| `JARVIS_KNOWLEDGE` | `~/jarvis_knowledge` | Documents Jarvis answers from (read only). This install sets it to `~/jarvis/knowledge` (the `knowledge/` folder in the project) |
| `JARVIS_MEMORY` | `~/jarvis/jarvis_memory.db` | Memory database |
| `JARVIS_SMTP_HOST` / `_PORT` / `_USER` / `_PASSWORD` | — / 587 | Real sending. Without a host, Jarvis opens a Gmail draft instead |
| `JARVIS_BROWSER_HEADLESS` | off | `1` hides the automation browser |
| `JARVIS_BROWSER_PROFILE` | — | Keep logins between runs (riskier) |
| `JARVIS_UI_PIN` | — | Required (6+ characters) for `python -m ui.server --lan` |

Relative paths are taken from your home folder, never from wherever Jarvis was started.

### 3.2 `jarvis.json` (allowlists)

Copy `jarvis.example.json` to `jarvis.json`. Entries are merged over the defaults and validated at start; a broken file stops Jarvis with an explanation.

```json
{
  "apps":     { "browser": ["firefox"], "terminal": ["gnome-terminal"] },
  "websites": { "docs": "https://docs.python.org/3/" },
  "folders":  { "projects": "~/projects" },
  "contacts": { "manager": "your.manager@example.com" }
}
```

| Section | Rule | Defaults |
|---|---|---|
| `apps` | Name → command as a **list** (program, then arguments) | `vscode`, `calculator`, `file_manager` |
| `websites` | Name → http(s) URL | `youtube`, `google`, `github` |
| `folders` | Name → folder path | `jarvis` (the project folder) |
| `contacts` | Name → one email address | none |

Installed desktop apps (from `.desktop` files) can be opened by name without listing them.

## 4. Running

| Command | What it does |
|---|---|
| `./run.sh` or `python main.py listen` | Hands-free: say "Jarvis, ..." (Ctrl+C or "Jarvis, stop listening" quits; "bye" pauses) |
| `python main.py chat` | Type instead of talk |
| `python -m ui.server` | Browser HUD at http://127.0.0.1:8765 (`--no-browser`, `--lan`) |
| `python main.py hear` | Microphone test (no AI) |
| `python main.py say "Hello"` | Speaker test |
| `python main.py voices` | Hear every voice |
| `python main.py app NAME` / `site NAME` / `folder NAME` | Run one tool by hand, no AI |
| `python main.py contact NAME EMAIL` | Allow Jarvis to email this person |
| `python main.py list` | Show allowed apps, sites, folders |

### Browser HUD

Shows the conversation, a system log of every tool call, request/tool counts, last response time and session time. Buttons: mic (pause/resume hands-free), STOP (or `Esc`: stop talking), WAKE WORD on/off. Approvals appear as a dialog with yes/no buttons; a spoken yes/no also works. A daily **morning briefing** can be scheduled with the checkbox and time field (weather, reminders, notable system problems).

### Running in Docker

Files: `Dockerfile`, `compose.yaml`, `.dockerignore`, `docker/asound.conf` (sound through the host's PipeWire/PulseAudio), `docker/seccomp-chrome.json` (Docker's default seccomp profile plus user namespaces: without it Chrome's sandbox can't start in a container, and Jarvis never runs Chrome without its sandbox), `requirements.lock` (exact tested package versions).

Verified 2026-10-23 by building the image and running it under Docker Desktop: inside the container 310 of 311 tests pass (the one failure is the Claude Code test, because the `claude` command isn't in the image); the automation-browser tests pass with Chrome's sandbox on; the HUD serves its page; the memory database is created in the `jarvis-data` volume with mode 600. **Not yet verified: microphone and speaker in the container**, which need the native Docker Engine.

**What works in the container:** browser HUD, typed chat, voice (mic + speaker through your PipeWire/PulseAudio socket), the AI, memory, workspace files, knowledge base, email, weather, Wikipedia, the automation browser (headless).
**What doesn't:** anything that controls this desktop: opening your apps and folders, opening pages in your own browser (search, YouTube, Gmail draft), reminder pop-ups, volume, shutdown, Claude Code in a terminal. A container is isolated from your desktop; Jarvis reports these as failed instead of pretending.

It needs the **native Docker Engine** (not Docker Desktop: its VM can't reach your mic, speakers or 127.0.0.1).

One-time setup:

```bash
sudo usermod -aG docker $USER          # then log out and back in
docker context use default             # the native engine instead of Docker Desktop
mkdir -p ~/jarvis_workspace knowledge
cp -n jarvis.example.json jarvis.json  # if you don't have one; .env must exist with OPENROUTER_API_KEY
```

Use it:

```bash
docker compose up -d --build                          # HUD at http://127.0.0.1:8765 (voice + typing)
docker compose logs -f                                # what it's doing
docker compose run --rm jarvis python main.py chat    # type in the terminal
docker compose run --rm jarvis python main.py hear    # microphone test
docker compose run --rm jarvis python main.py say "Hello"   # speaker test
docker compose down                                   # stop (data is kept)
```

If your user ID isn't 1000 (check with `id -u`), set `JARVIS_UID` and `JARVIS_GID` before building.

**Persistent data (Docker volumes):**

| Volume / mount | Holds | Survives `down` and rebuilds |
|---|---|---|
| `jarvis-data` (named volume) → `/data` | Memory database (conversations, facts) | Yes |
| `jarvis-models` (named volume) → `~/.cache` | Downloaded Whisper and voice-detection models | Yes |
| `~/jarvis_workspace` (bind mount) | Files Jarvis creates, visible on the host | Yes (your folder) |
| `./knowledge` (bind mount, read only) | Your documents (PDF, Word, HTML, text) | Yes (your folder) |
| `./jarvis.json`, `./voices` (bind mounts, read only) | Allowlists and contacts, offline voices | Yes (your files) |

`docker compose down -v` **deletes** the named volumes (memory and models).

Move your existing memory into the volume (once, with Jarvis stopped):

```bash
docker compose run --rm -v "$PWD":/host jarvis sh -c 'cp /host/jarvis_memory.db* /data/'
```

Back up the memory volume (after `docker compose stop`, so no recent changes are still in the database's write-ahead log):

```bash
docker compose run --rm -v "$PWD":/host jarvis cp /data/jarvis_memory.db /host/jarvis_memory.backup.db
```

`.env` is read at start and never copied into the image. `jarvis.json` is mounted read only, so add contacts by editing it on the host (or `python main.py contact ...` outside Docker), then `docker compose restart`.

## 5. Capabilities

| Area | Tools | Safeguard |
|---|---|---|
| Apps and folders | `open_application`, `open_project_folder` | Allowlist + installed `.desktop` apps; argument lists, no shell |
| Web (your browser) | `open_website`, `search_web`, `play_youtube` | Approved sites; fixed Google host with encoded query; YouTube URL built from an 11-character id |
| Email | `send_email` | Saved contacts only; you approve the text; Gmail draft if no SMTP |
| Files | `create_file`, `read_file`, `list_files` | Workspace only, plain names, no symlinks, overwrite asks, 200 KB limit |
| Knowledge base | `search_documents`, `list_documents`, `read_document` | Read only, symlinks skipped, untrusted label |
| Memory | `remember`, `forget` | Saving asks you first |
| Reminders | `set_reminder`, `list_reminders`, `cancel_reminder` | systemd timers, 1 s to 7 days, message escaped |
| Info | `get_weather`, `wikipedia_summary` | Read only |
| System | `system_status`, `set_volume`, `power` | Shutdown/restart asks, 1-minute countdown, cancellable |
| Coding | `run_claude_code` | Approved folder, you approve the task |
| Automation browser | `browser_open`, `browser_look`, `browser_read`, `browser_click`, `browser_type`, `browser_close` | See section 7 |

## 6. Operations

**Where things are:** memory DB (`jarvis_memory.db`, mode 600), settings (`.env`, `jarvis.json`), created files (`~/jarvis_workspace`), documents (`knowledge/` in the project, set by `JARVIS_KNOWLEDGE`), reminders (`systemctl --user list-timers 'jarvis-reminder-*'`).

**Logs:** tool calls are printed to the terminal (`[tool] name(args) -> result`, non-printable characters replaced) and, in the HUD, shown in the System Log.

**Resetting memory:** delete `jarvis_memory.db` (and its `-wal`/`-shm` files), or say "forget my name". The newest 2000 messages are kept automatically.

**Privacy:** speech recognition, wake word, memory and documents stay on this computer. Sent out: the conversation context to OpenRouter; spoken replies to Microsoft when `JARVIS_TTS=edge`; city names to Open-Meteo; topics to Wikipedia; song queries to YouTube; pages you ask the automation browser to visit.

## 7. Security model (summary)

1. The AI can only call the tools in `tools/registry.py`, with checked argument names and types; names come from allowlists.
2. Risky actions ask **you** through `tools/confirm.py`; the AI never sees or gives the answer. Spoken approval must be a short, clear yes; anything else is no.
3. No shell anywhere; programs get argument lists; secrets are removed from the environment.
4. Untrusted text (pages, files, documents, memory, tool results) is labelled as data.
5. HUD: localhost only by default, a random token on every API call, Host-header check, CSP; `--lan` needs a PIN with lockout.
6. Automation browser: public addresses only (checked for every request, frame, popup and websocket, and again after connecting), new sites ask, risky clicks ask, password/card/code fields never typed, downloads off, sandbox on, at most 6 tabs.

Known limits: a redirect chain through a private address can still send one GET before it is stopped; a lying page can mislabel the button you are asked to approve; with a saved browser profile Jarvis can act inside those accounts.

## 8. Testing

```bash
source .venv/bin/activate
python -m unittest discover -s tests          # everything (some tests skip without Chrome, ffmpeg or Node)
python -m unittest tests.test_web             # one area
```

| Test file | Covers |
|---|---|
| `test_phase1.py`, `test_apps_discovery.py` | Apps, websites, folders, `.desktop` discovery, config validation |
| `test_phase2.py`, `test_registry_tools.py` | Agent loop, registry checks, tool specs |
| `test_files.py` | Workspace file rules, symlink and path attacks |
| `test_email.py` | Contacts, header injection, hidden characters, SMTP and draft paths |
| `test_memory.py` | Schema, FTS search, pruning, secure deletion |
| `test_knowledge.py` | Document extraction and search |
| `test_media.py`, `test_info.py` | YouTube lookup, weather, Wikipedia |
| `test_reminders_system.py`, `test_power.py` | Reminder timers, volume, status, shutdown |
| `test_claude_code.py` | Claude Code launcher |
| `test_voice.py`, `test_vad.py`, `test_wake_stop.py` | Endpointing, VAD, wake word, yes/no/goodbye parsing, stop |
| `test_speed_briefing.py` | Streaming, quick replies, morning briefing |
| `test_web.py` | Automation browser guards (hostile pages, private addresses, risky clicks, secrets) |
| `test_ui.py` | HUD server: token, host check, PIN, approvals |
| `test_review_fixes.py` | Regressions from security reviews |

**Latest run:** see [section 10](#10-verification-status).

## 9. Troubleshooting

| Symptom | Check |
|---|---|
| "No API key" | `.env` exists in the project folder with `OPENROUTER_API_KEY=...` |
| "OpenRouter rejected the API key" / "out of credit" / "doesn't know that model" | Key, credit, `JARVIS_MODEL` |
| "Could not record from mic" | `arecord -L`, set `JARVIS_MIC`; test with `python main.py hear` |
| Jarvis ignores you | Start with the wake word ("Jarvis, ..."); the System Log shows what it heard; set `JARVIS_WAKE_WORD=` to answer everything |
| Wakes by mistake (HUD) | Raise `JARVIS_WAKE_THRESHOLD` (e.g. 0.7) |
| Misheard words | `JARVIS_STT_MODEL=small.en` |
| No natural voice | Internet needed for Edge; it falls back to Piper, then spd-say |
| "Port 8765 is busy" | The HUD is already running |
| Email login refused | Gmail needs an app password; Microsoft 365 may block SMTP; the Gmail draft route still works |
| Automation browser won't start | Install Google Chrome, or `playwright install chrome` |
| Reminders don't pop up | `systemctl --user` works and `notify-send` is installed |
| A PDF has no text | Scanned PDFs need OCR first |

## 10. Verification status

Latest local run, 2026-10-23, all the test files listed in section 8: **311 tests, all passed, none skipped** (about 62 s). Run 11 times in a row: 10 runs fully passed; one run had a single failure that did not come back in the next 9 runs, so one test is probably timing-sensitive (it could not be identified yet). If a run fails, run it again and note which test failed.

```bash
python -m unittest tests.test_apps_discovery tests.test_claude_code tests.test_email tests.test_files tests.test_info tests.test_knowledge tests.test_media tests.test_memory tests.test_phase1 tests.test_phase2 tests.test_power tests.test_registry_tools tests.test_reminders_system tests.test_review_fixes tests.test_speed_briefing tests.test_ui tests.test_vad tests.test_voice tests.test_wake_stop tests.test_web
```

Automated tests use fakes for the microphone, speaker, LLM and mail server where needed. Speech quality, wake-word reliability in your room, and real email delivery depend on your hardware and accounts, so they are best confirmed by using Jarvis.
