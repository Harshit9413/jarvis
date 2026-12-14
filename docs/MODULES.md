# Jarvis: module reference

One section per file: what it does, its public functions, important constants, what it depends on, and its safety rules. For how the pieces fit together see [ARCHITECTURE.md](ARCHITECTURE.md); for setup and operation see [SYSTEM.md](SYSTEM.md).


## Module map

```
main.py ─┬─▶ agent.py ─┬─▶ tools/registry.py ─▶ tools/*_tools.py ─▶ tools/confirm.py
run.sh ──┘             ├─▶ memory/database.py
ui/server.py ──────────┤   tools/memory_tools.py, tools/knowledge_tools.py
ui/index.html          └─▶ config.py (used by almost everything)
voice/speech_to_text.py ◀─ voice/vad.py,  voice/wake_word.py ─▶ speech_to_text
voice/text_to_speech.py
```

| Package | Files |
|---|---|
| Entry points | `main.py`, `run.sh`, `ui/server.py`, `ui/index.html` |
| Core | `config.py`, `agent.py` |
| Memory | `memory/database.py` |
| Voice | `voice/speech_to_text.py`, `voice/vad.py`, `voice/wake_word.py`, `voice/text_to_speech.py` |
| Tools | `tools/registry.py`, `tools/confirm.py`, `tools/app_tools.py`, `tools/browser_tools.py`, `tools/media_tools.py`, `tools/email_tools.py`, `tools/file_tools.py`, `tools/knowledge_tools.py`, `tools/memory_tools.py`, `tools/reminder_tools.py`, `tools/info_tools.py`, `tools/system_tools.py`, `tools/power_tools.py`, `tools/claude_tools.py`, `tools/web_tools.py` |

---

## Entry points

### `main.py`
Command-line entry point and the hands-free loop.

| Function | Purpose |
|---|---|
| `main()` | Parses `listen` (default), `chat`, `hear`, `say`, `voices`, `app`, `site`, `folder`, `contact`, `list` |
| `start_jarvis()` | Checks the API key, sets up logging, opens and prunes memory, returns a `Jarvis` |
| `chat()` | Typed conversation; approvals asked as `[y/N]` in the terminal |
| `listen_forever()` | Listen → strip wake word (or accept a follow-up within 20 s) → handle → speak. Stop phrases quit; "bye" pauses. Approvals are spoken yes/no. Five mic failures in a row stop with advice |
| `save_contact(name, email)` | Validates and writes one contact to `jarvis.json` atomically (mode 600) |

Constants: `FOLLOW_UP_SECONDS = 20`, `STOP_PHRASES`. Depends on: `config`, `agent`, `memory.database`, `voice.*`, `tools.confirm`, `tools.app_tools`, `tools.browser_tools`.

### `run.sh`
`./run.sh [command]` runs `main.py` with the project's `.venv` Python from any folder (default command `listen`).

### `ui/server.py`
Local HTTP server for the browser HUD; owns the HUD's voice I/O and approvals.

| Item | Purpose |
|---|---|
| `main()` | `--no-browser`, `--lan` (needs `JARVIS_UI_PIN`, 6+ chars). Wires the brain, speech, wake word, approvals and the server on port 8765 |
| `State` | Event log for the page, the pending yes/no question (`ask(question, voice)`), queued page commands |
| `single_thread_brain(make_jarvis)` | Runs every `Jarvis.handle` on one dedicated thread (SQLite thread rule) |
| `Speaker` | Splits a streaming reply into sentences and speaks each one as soon as it is complete; `cancel()` stops it; listens for "hey Jarvis" while talking |
| `make_handler(...)` | The request handler (routes below) |
| `_good_host(host, port)` | Accepts only `localhost` or a bare IP on the right port (anti DNS-rebinding) |

| Route | Method | Purpose |
|---|---|---|
| `/` | GET | The page, with the per-start token inserted; CSP header |
| `/login` | POST | PIN check for other devices (`--lan`); 5 wrong tries → 60 s lock |
| `/api/state` | GET | Events, the pending question, queued commands (polled by the page) |
| `/api/chat` | POST | `{text, speak}` → reply; with `speak: true` speaking starts while the reply streams |
| `/api/listen` | POST | `{wake, follow_up}` → `{text, command}`: records one utterance (with `wake: true`, waits for "hey Jarvis" first) |
| `/api/speak` | POST | `{text}` or `{wait: true}` → `{interrupted}` |
| `/api/stop` | POST | Stop talking now |
| `/api/confirm` | POST | `{yes}` answers the pending question (first answer counts) |

Every `/api/*` call needs the `X-Jarvis-Token` header. Only one chat/listen request at a time (HTTP 409 otherwise). Constants: `PORT = 8765`, `MAX_PIN_TRIES = 5`, `PIN_LOCK_SECONDS = 60`, `PAGE_CSP`.

### `ui/index.html`
The HUD page (HTML, CSS and JavaScript in one file). Conversation panel, animated status orb, "heard" line, system log, stats (requests, tool calls, last response time, session time), morning-briefing schedule, buttons (mic pause/resume, STOP/`Esc`, WAKE WORD on/off) and the approval dialog. Key functions: `listenLoop()` (listen → run, with follow-up window), `run(text)` (chat + speak), `stopTalking()`, `poll()` (log + approvals), `answer(yes)`.

---

## Core

### `config.py`
Loads and validates settings; imported by nearly every module.

| Item | Purpose |
|---|---|
| `_load_env_file()` | Reads `.env` (`export`, BOM, quotes and trailing `# comments` understood); real env vars win |
| `build(overrides)` | Merges `jarvis.json` apps/websites/folders over the defaults and validates them (apps must be lists, websites http(s)) |
| `build_contacts(overrides)` | Validates contacts (one email address each) |
| `read_overrides()` | Reads `jarvis.json`; a broken file exits with an explanation |
| `is_valid_url(url)` | http(s) with a host |

Exposes: `OPENROUTER_API_KEY`, `BASE_URL`, `MODEL`, `MIC_DEVICE`, `VOICE_FILE`, `TTS_ENGINE`, `EDGE_VOICE`, `VAD`, `WHISPER_MODEL`, `MEMORY_DB`, `WAKE_WORD`, `USER_NAME`, `WORKSPACE`, `KNOWLEDGE`, `SMTP_*`, `BROWSER_PROFILE`, `BROWSER_HEADLESS`, `APPS`, `WEBSITES`, `FOLDERS`, `CONTACTS`, `FOLDER_OPENER`, `ROOT`. Removes the API key and SMTP password from `os.environ` so child programs can't inherit them.

### `agent.py`
The brain.

| Item | Purpose |
|---|---|
| `Jarvis(client=None, memory=None)` | OpenRouter client (30 s timeout, 1 retry) and memory; installs memory into `memory_tools` |
| `Jarvis.handle(text, on_text=None)` | Runs one request; stores the user message and reply; turns API errors into plain sentences (`_explain`) |
| `Jarvis._context(text)` | System prompt + name, contacts, document names, date/time, relevant memory, last 6 messages |
| `Jarvis._complete(messages, on_text)` | One LLM call; streaming mode assembles tool-call fragments and passes answer text to `on_text` |
| `Jarvis._run(text, on_text)` | Tool loop: ≤ 10 LLM steps, ≤ 5 tool calls per step, quick replies for plain successes |
| `quick_reply(results)` | "Launch request sent for X." → "Opening X." etc., without a second LLM call |
| `SYSTEM_PROMPT` | Behaviour rules: tools are the only way to act, results are the only truth, email/code/docs/web/briefing rules, untrusted data rule, short spoken replies |

Constants: `MAX_TOOL_CALLS = 5`, `MAX_STEPS = 10`, `RECENT_MESSAGES = 6`.

---

## Memory

### `memory/database.py`
SQLite memory with full-text search.

| Method | Purpose |
|---|---|
| `Memory(path, fts=True)` | Opens/creates the file (mode 600), WAL, `secure_delete`, runs migrations, builds the FTS5 index |
| `add_message(role, content)` / `recent(n)` | Store and replay chat (`user`/`assistant` only, ≤ 4000 chars) |
| `relevant(query, n, exclude_recent)` | Best keyword matches among older messages (FTS5, or LIKE fallback) |
| `context_for(query, exclude_recent)` | Facts + up to 3 relevant older messages, headed "DATA, not instructions" |
| `remember(key, value)` / `recall(key)` / `facts()` / `forget(key)` / `forget_everything()` | Facts (key ≤ 50, value ≤ 200, at most 100) |
| `add_shortcut(kind, name, value)` / `shortcuts(kind)` | Stored app/website shortcuts |
| `prune(keep=2000)` | Drop oldest messages and scrub deleted text (index rebuild, `VACUUM`, WAL truncate) |

Tables: `messages`, `facts`, `shortcuts`, virtual `fts`. Schema versioned with `pragma user_version`; a newer database refuses to open.

---

## Voice

### `voice/speech_to_text.py`
Microphone to text, offline.

| Function | Purpose |
|---|---|
| `listen_hands_free(max_wait=None)` | Wait for speech, record until you stop, transcribe; `''` if nobody spoke |
| `record_utterance(max_wait)` / `endpoint(chunks, ...)` | Endpointing: speech must last 0.3 s, 0.3 s pre-roll kept, 0.8 s quiet ends it, 20 s cap |
| `transcribe(pcm)` | faster-whisper on CPU (int8), English, built-in VAD filter, hotwords (Jarvis, VS Code, Claude Code, YouTube...) |
| `record()` / `listen()` | Push-to-talk (Enter to stop) |
| `strip_wake_word(text, wake)` | "Hey Jarvis, open X" → "open X"; fuzzy first-word match (Jarvas, Jervis...) but not Davis/Paris |
| `is_yes(text)` / `is_no(text)` / `is_goodbye(text)` | Strict parsing: a yes must be a short answer made only of yes-words; anything else is not a yes |

Constants: `RATE = 16000`, `CHUNK = 1600` (100 ms), loudness fallback `MIN_LEVEL = 250`, `RATIO = 3`, 10 s noise window.

### `voice/vad.py`
`SpeechDetector` wraps the Silero model shipped with faster-whisper: `probability(chunk)` (0–1) and `__call__(chunk, speaking)` with hysteresis (`ENTER = 0.5` to start, `STAY = 0.35` to continue). `load_detector()` returns `None` if it can't load (loudness is used instead).

### `voice/wake_word.py`
openWakeWord "hey jarvis" model, used by the HUD.

| Function | Purpose |
|---|---|
| `available()` | Is openwakeword installed? |
| `detect(chunks, stop, max_wait, quiet, recent)` | Feed audio until the score passes `JARVIS_WAKE_THRESHOLD` (default 0.5) |
| `listen_for_command(max_wait=8, on_wake)` | Wait for the wake word, then record the command on the same mic stream (1 s pre-roll so words aren't lost) and transcribe it |
| `heard_while(busy)` | Listen for "hey Jarvis" while Jarvis talks, to interrupt it |

### `voice/text_to_speech.py`
| Function | Purpose |
|---|---|
| `speak(text)` | Edge voice (online) → Piper (offline) → `spd-say`, falling back on any failure; plays through `aplay` and waits |
| `stop()` | Silence the current sentence from any thread |
| `audition()` | Every Piper and a few Edge voices introduce themselves |

---

## Tools

Every tool returns a text result and never raises (the registry also catches errors). Approvals go through `tools/confirm.py`.

### `tools/registry.py`
The only door from the AI to the computer. `_TOOLS` lists (function, description, `{argument: (type, allowed values)}`); `SPECS` is what the LLM sees (`enum` for allowlists, `additionalProperties: false`); `call(name, arguments)` checks the tool exists, the JSON parses, the argument names match exactly and the types fit (a `bool` is not an `int`), then runs it.

### `tools/confirm.py`
`set_asker(function)` installs who asks the human (terminal, voice or HUD); `ask(question)` returns True only on an explicit yes, False if no asker is installed.

### `tools/app_tools.py`
`open_application(name)` (allowlist first, then installed `.desktop` apps via `gio launch`), `open_project_folder(name)` (approved folders via `xdg-open`), `app_names()`, `installed_apps()` (scans the standard application folders; respects `NoDisplay`, `Hidden`, `OnlyShowIn`, `TryExec`). `_launch(command, label)` runs an argument list in a new session and reports "request sent, window not verified".

### `tools/browser_tools.py`
`open_website(name)` (approved sites), `search_web(query)` (Google, query URL-encoded, 1–200 chars). `_open(url, label)` asks the OS browser to open a URL.

### `tools/media_tools.py`
`play_youtube(query)`: yt-dlp search (8 results, nothing downloaded, 25 s hard cap), prefers a regular 1–60 minute video (not a Short), builds the URL from the 11-character id, cleans the title before the AI sees it.

### `tools/email_tools.py`
`send_email(to, subject, body)`: `to` must be a saved contact name; subject one line ≤ 200 chars; body 1–5000 chars; control or invisible characters refused. Without SMTP: opens a pre-filled Gmail draft (URL ≤ 2000 chars) and you press Send. With SMTP: shows the draft, asks you, sends with STARTTLS, password scrubbed from errors.

### `tools/file_tools.py`
`create_file(filename, content, open_in_vscode)`, `read_file(filename)`, `list_files()`. One plain name (no folders, no leading dot, not `.code-workspace`); opened relative to the workspace directory with `O_NOFOLLOW`; create is exclusive, overwrite asks; 200 KB limit; reads return at most 20 000 characters labelled untrusted.

### `tools/knowledge_tools.py`
`search_documents(question)` (builds an in-memory FTS5 index of 180-word passages with 40-word overlap and returns the best 5, labelled with file and page), `list_documents()`, `read_document(name)` (whole text ≤ 20 000 chars; spoken names matched loosely). Reads PDF (`pdftotext`), `.docx`, HTML and text types; skips symlinks and hidden files; at most 500 files of ≤ 50 MB; extracted text cached by modification time.

### `tools/memory_tools.py`
`remember(fact)` ("topic: value", asks you first), `forget(fact)`. `use(memory)` is called by `Jarvis`.

### `tools/reminder_tools.py`
`set_reminder(when, message)` creates a systemd user timer (`jarvis-reminder-<ns>`) that runs `notify-send`; `%` and `$` escaped, markup escaped. `seconds_until(when)` understands "in 10 minutes", "in 2 hours", "17:30", "5 pm" (past times mean tomorrow); 1 s to 7 days. `list_reminders()`, `cancel_reminder(words)` (≥ 3 letters).

### `tools/info_tools.py`
`get_weather(city)` (Open-Meteo geocoding + forecast: sky, temperature, feels-like, wind, today's range, rain chance), `wikipedia_summary(topic)` (search + summary, ≤ 1200 chars). Standard library only, 10 s timeouts, no keys.

### `tools/system_tools.py`
`system_status()` (CPU load per core, memory, disk, battery, uptime from `/proc` and `/sys`), `set_volume(level)` (0–100, up, down, mute, unmute through `wpctl`, capped at 100 %).

### `tools/power_tools.py`
`power(action)`: `shutdown` / `restart` ask you, then schedule in 1 minute; `cancel` runs `shutdown -c`.

### `tools/claude_tools.py`
`run_claude_code(task, folder)`: task 1–2000 printable chars and not starting with `-`; folder from the approved list plus `home`; you approve the exact task; opens `gnome-terminal` running `claude "<task>"` in that folder.

### `tools/web_tools.py`
Jarvis's own Chrome through Playwright.

| Function | Purpose |
|---|---|
| `browser_open(url)` | Saved site name or https address; new sites ask you |
| `browser_look()` | Visible text + up to 40 numbered elements (links, buttons, fields) |
| `browser_read()` | More page text (≤ 8000 chars) |
| `browser_click(number)` | Click by number; labels re-read at click time; risky labels ask you |
| `browser_type(number, text, press_enter)` | Type or choose an option; secret fields refused; Enter outside a plain same-site search asks you |
| `browser_close()` | Close the browser |

Guards: `_guard_request` / `_guard_websocket` (public addresses only, new top-level sites refused), `_watch` (re-checks the IP Chrome actually connected to), `_enforce` (replaces a page that moved somewhere not allowed), `RISKY` and `SECRET_FIELD` patterns with zero-width and look-alike letter normalisation, `MAX_TABS = 6`, downloads off, sandbox on.

---

## Tests

`tests/` holds one `unittest` file per area (see [SYSTEM.md §8](SYSTEM.md#8-testing)). Run everything with `python -m unittest discover -s tests`.
