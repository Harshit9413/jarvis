# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Jarvis is a Linux desktop voice/text assistant: speech or typing → an LLM on OpenRouter (default `openai/gpt-4o-mini`, OpenAI SDK) picks a tool → Python validates the call, asks the human before anything risky, and runs it. Plain Python 3.10+, standard-library `unittest`, no build step, no linter config. Longer docs: `docs/ARCHITECTURE.md`, `docs/SYSTEM.md`, `docs/MODULES.md`, diagrams in `docs/jarvis_architecture.drawio`.

## Commands

```bash
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
cp .env.example .env                      # OPENROUTER_API_KEY is required for anything that calls the LLM

./run.sh                                  # hands-free voice loop (= python main.py listen)
python main.py chat                       # typed chat in the terminal
python -m ui.server                       # browser HUD on http://127.0.0.1:8765 (--no-browser, --lan needs JARVIS_UI_PIN)
python main.py hear | say "text" | voices # mic / speaker / voice checks, no AI
python main.py app NAME | site NAME | folder NAME | list   # run a tool by hand, no AI

python -m unittest discover -s tests                          # all tests
python -m unittest tests.test_web                             # one file
python -m unittest tests.test_email.EmailTool.test_hidden_or_control_characters_are_refused   # one test

docker compose up -d --build              # containerised HUD + voice (native Docker Engine only; see docs/SYSTEM.md)
docker compose run --rm jarvis python -m unittest tests.test_web   # tests inside the container
```

Docker notes: the image installs `requirements.lock` (pinned), not `requirements.txt`; regenerate it after dependency changes. `compose.yaml` uses host networking on purpose (the HUD's localhost-only checks see Docker-bridge clients as remote) and `docker/seccomp-chrome.json` so Chrome's sandbox works; don't "fix" Chrome in Docker with `--no-sandbox`. Desktop-control tools (apps, folders, `webbrowser.open`, reminders, volume, power, Claude Code) can't reach the host from the container and report failure.

Tests that need Google Chrome, ffmpeg, Playwright or Node skip themselves when those are missing. The suite has been seen to fail one test intermittently (1 run in 11, not reproduced); re-run before chasing it.

## Architecture (big picture)

**Request flow.** `main.py` (terminal) and `ui/server.py` (HUD) both funnel text into `agent.Jarvis.handle(text, on_text=None)`. `Jarvis._context()` builds the system prompt plus user name, contact names, knowledge-base document names, current time, remembered facts and FTS-matched older messages (`memory/database.py`), and the last 6 messages. `_run()` loops: one LLM call with `tools.registry.SPECS`; tool calls (max 5 per step, max 10 steps) go through `tools.registry.call()`, results go back to the model. With `on_text` set (HUD), the reply streams and `quick_reply()` can answer simple successes without a second LLM call.

**`tools/registry.py` is the only door from the LLM to the machine.** `_TOOLS` is a list of `(function, description, {arg: (type, allowed_values|None)})`; `SPECS` (what the LLM sees, with `enum` allowlists and `additionalProperties: false`) and `REGISTRY` are derived from it. `call()` rejects unknown tools, bad JSON, missing/extra args and wrong types (a bool is not an int) and never raises. Adding a tool = write a function in `tools/<area>_tools.py` that **returns a string and never raises**, then add one `_TOOLS` entry. Allowlist values (apps, websites, folders, contacts) come from `config.py` merged with `jarvis.json`; the AI picks names, never paths/URLs/addresses.

**Human approval is out-of-band.** Risky tools call `tools.confirm.ask(question)`. The asker is installed by the entry point via `confirm.set_asker(...)`: terminal `[y/N]` (`chat`), spoken yes/no parsed by `voice.speech_to_text.is_yes` (`listen`), or the HUD dialog/voice via `State.ask` (`ui/server.py`). With no asker installed (tests, scripts) `ask()` returns False, so risky actions are refused by default. Approval answers must never pass through the LLM.

**Tool result strings are part of the contract.** `agent.QUICK_REPLIES` regex-matches exact result prefixes ("Launch request sent for ...", "Browser opening requested for ..."), and `SYSTEM_PROMPT` tells the model to treat "requested"/"sent" wording literally. Changing a tool's wording can silently break quick replies or make the assistant over-claim. Results from pages, files, documents and memory are labelled as untrusted data, not instructions; keep that labelling when adding readers.

**Module-level injection instead of globals passed around.** `memory_tools.use(memory)` is called by `Jarvis.__init__`; `confirm.set_asker` by the entry points. Modules that tests need to redirect read config at call time (`file_tools._root()` → `config.WORKSPACE`, `knowledge_tools._root()` → `config.KNOWLEDGE`), so tests patch `config` attributes rather than reloading modules.

**Config is import-time.** `config.py` loads `.env` (real env vars win), validates `jarvis.json` (exits with an explanation on bad input), and then deletes `OPENROUTER_API_KEY` and `JARVIS_SMTP_PASSWORD` from `os.environ` so child processes can't inherit them; read them only via `config.*`.

**Threading in the HUD.** SQLite connections are thread-bound, so `ui/server.single_thread_brain` runs every `Jarvis.handle` on one dedicated worker thread; a `busy` lock allows one chat/listen request at a time (409 otherwise). `Speaker` speaks streamed sentences on its own thread while `voice.wake_word.heard_while` listens for "hey Jarvis" to interrupt. Every `/api/*` request needs the per-start `X-Jarvis-Token` (injected into `ui/index.html` as `__TOKEN__`), and the Host header must be an IP or `localhost`.

**Voice.** `arecord` → 100 ms chunks → `speech_to_text.endpoint()` (Silero VAD from `voice/vad.py`, loudness fallback) → faster-whisper. The terminal loop checks the wake word in the transcript (`strip_wake_word`, fuzzy first word); the HUD uses openWakeWord (`voice/wake_word.py`) first. TTS (`voice/text_to_speech.py`) falls back Edge → Piper → `spd-say`; the mic is closed while speaking so Jarvis never hears itself.

**Automation browser (`tools/web_tools.py`).** Playwright drives Jarvis's own Chrome. The LLM never writes selectors: `browser_look` returns numbered elements and the LLM refers to numbers. Every request/frame/popup/websocket is filtered to public addresses (`_guard_request`, `_watch` re-checks the connected IP), new sites and risky clicks (`RISKY`) need approval, secret fields (`SECRET_FIELD`) are never typed.

## Rules that are easy to break

- Never start programs through a shell: always `subprocess` with an argument list (`app_tools._launch`), and put user/AI text after `--` where the program accepts options.
- Files are created only directly inside `config.WORKSPACE`, opened relative to a directory fd with `O_NOFOLLOW`; overwriting asks first.
- Email `to` is a contact name, never an address; subjects must be one line and free of control/invisible characters.
- `memory_tools.remember` asks the human first, because facts are injected into every later prompt.
- Persistent data: `jarvis_memory.db` (SQLite WAL, mode 600, schema migrations in `memory/database.MIGRATIONS` are append-only and versioned by `pragma user_version`).
