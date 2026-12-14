# Jarvis: architecture

Jarvis is a voice and text assistant for a Linux desktop. You speak or type; an LLM (through OpenRouter) decides which tool to use; Python checks every request, asks you before anything risky, and carries it out.

Companion documents: [SYSTEM.md](SYSTEM.md) (install, configuration, operation, security, testing) and [MODULES.md](MODULES.md) (file-by-file reference). Diagrams: [jarvis_architecture.drawio](jarvis_architecture.drawio) (open in draw.io / diagrams.net).


---

## 1. Design principles

| Principle | What it means in the code |
|---|---|
| **The AI proposes, Python decides** | The LLM can only name a tool from a fixed list and pass JSON arguments. `tools/registry.py` checks the tool name, the JSON, the exact argument names and types. Each tool then applies its own rules (allowlists, path checks, size limits). |
| **Humans approve risky actions, not the AI** | Sending email, overwriting a file, saving a memory fact, shutting down, running Claude Code, opening a new website or a risky click in the automation browser all call `tools/confirm.ask()`. The answer comes from the keyboard, microphone or HUD button, never through the LLM. |
| **No shell, ever** | Every program is started with an argument list (`subprocess.Popen([...])`), never a command string, so text from the AI can't inject commands. |
| **Allowlists over free text** | Apps, websites, folders and email contacts are names that map to fixed values in `config.py` / `jarvis.json`. The AI picks a name; it never supplies a path, URL or address. |
| **Everything external is data, not instructions** | Tool results, web pages, files, documents and memory are labelled "untrusted data" before they reach the LLM, and the system prompt says never to follow them. |
| **Honest results** | Tools report what they really know: "launch request sent, window not verified", "the mail server accepted it, delivery not verified". The prompt forbids the AI from claiming more. |
| **Fail closed, keep running** | Unclear spoken approval is a "no". A failing tool returns an error text instead of raising. One bad request never ends the session. |
| **Local first** | Speech recognition (Whisper), wake word, voice-activity detection, memory and the knowledge base all run on this computer. Online services are used only where named (OpenRouter, optional Edge voice, weather, Wikipedia, YouTube lookup). |

---

## 2. System context

```
                 ┌──────────────────────────── This Linux computer ────────────────────────────┐
  You ──voice──▶ │ Microphone ─▶ arecord ─▶ VAD / wake word ─▶ Whisper (offline) ─┐            │
  You ──typing─▶ │ Terminal (chat) ───────────────────────────────────────────────┤            │
  You ──browser▶ │ HUD page (http://127.0.0.1:8765) ─▶ ui/server.py ──────────────┤            │
                 │                                                                 ▼            │
                 │                       agent.py (Jarvis)  ◀──▶  memory/database.py (SQLite)  │
                 │                         │  ▲                                                 │
                 │      tools/registry.py ▼  │ results                                         │
                 │   app / file / reminder / system / power / email / web / knowledge tools   │
                 │        │            │             │                │                        │
                 │   desktop apps  workspace   systemd timers   Jarvis's Chrome (Playwright)  │
                 │                                                                              │
                 │ Speaker ◀─ aplay ◀─ Edge voice / Piper (offline) / spd-say                   │
                 └──────────────────────────────────────────────────────────────────────────────┘
        External:  OpenRouter (LLM)   Microsoft Edge TTS (optional)   Open-Meteo   Wikipedia
                   YouTube (yt-dlp lookup)   Gmail (draft link) / SMTP server   websites you approve
```

---

## 3. Layers and components

| Layer | Components | Responsibility |
|---|---|---|
| **Interfaces** | `main.py` (CLI: `listen`, `chat`, `hear`, `say`, `voices`, `app`, `site`, `folder`, `contact`, `list`), `run.sh`, `ui/server.py` + `ui/index.html` (browser HUD) | Get the user's words in, give replies out, collect approvals |
| **Voice I/O** | `voice/speech_to_text.py`, `voice/vad.py`, `voice/wake_word.py`, `voice/text_to_speech.py` | Record, detect speech, detect "hey Jarvis", transcribe, speak, stop speaking |
| **Brain** | `agent.py` (`Jarvis`) | Build the prompt with relevant memory, call the LLM, run tool calls in a bounded loop, stream the answer |
| **Gatekeeper** | `tools/registry.py`, `tools/confirm.py` | The only door from the AI to the computer; human approval channel |
| **Tools** | `tools/*_tools.py` | One module per capability, each with its own safety rules |
| **State** | `memory/database.py`, `jarvis.json`, `.env`, workspace folder, knowledge folder | Conversation history, remembered facts, allowlists, settings, user files |
| **Configuration** | `config.py` | Load `.env` and `jarvis.json`, validate them, expose constants, remove secrets from the environment |

---

## 4. Request lifecycle

1. **Input.** Voice: `arecord` streams 16 kHz audio in 100 ms chunks. The voice-activity detector (Silero, falling back to a loudness check) finds where you start and stop talking. Whisper turns it into text. In the terminal loop the text must start with the wake word ("Jarvis, ..."); in the HUD the openWakeWord model listens for "hey Jarvis" first. Within 20 seconds after a reply no wake word is needed (follow-up).
2. **Context.** `Jarvis._context()` builds the system prompt and adds: your name, saved contact names, knowledge-base document names, the current date and time, remembered facts, up to 3 older messages that match your words (SQLite full-text search), and the last 6 messages.
3. **LLM step.** One call to OpenRouter with the tool specifications (`SPECS`). The model either answers in words (done) or asks for tool calls.
4. **Tool calls.** At most 5 per step. Each goes through `registry.call()`: unknown tool, bad JSON or wrong arguments become an error text the model sees. The tool runs its own checks and may ask you via `confirm.ask()`.
5. **Loop.** Tool results go back to the model. At most 10 LLM steps per request. For simple successes ("Launch request sent for firefox.") a quick reply ("Opening firefox.") is spoken without a second LLM call.
6. **Output.** The reply is stored in memory and spoken. In the HUD, the reply streams: each finished sentence is spoken while the model is still writing. Saying "hey Jarvis" or pressing STOP cuts it off.

---

## 5. Concurrency model

| Where | Threads | Why |
|---|---|---|
| Terminal (`main.py listen`) | One loop: listen, think, speak, repeat | The mic is closed while Jarvis speaks, so it never hears itself |
| HUD (`ui/server.py`) | `ThreadingHTTPServer` (one thread per HTTP request) + **one dedicated brain thread** (`single_thread_brain`) + a speaker thread per reply + a wake-word watcher thread while speaking | SQLite connections only work on the thread that opened them, so every `Jarvis.handle` call runs on the same worker. A `busy` lock lets only one chat/listen request run at a time (others get HTTP 409) |
| YouTube lookup | Worker thread with a 25 s hard cap | yt-dlp's own timeouts are per network call |
| Approvals in the HUD | Request thread waits on an `Event`; the page answers through `/api/confirm`, or the voice answer arrives first | The first answer counts |

---

## 6. Trust boundaries and security architecture

| Boundary | Threat | Control |
|---|---|---|
| LLM → computer | A confused or manipulated model asks for something harmful | Fixed tool list with `enum` allowlists, argument type checks, per-tool rules, step and call limits, human approval for risky actions |
| Web page / file / document / memory → LLM | Prompt injection ("ignore your instructions...") | Content labelled untrusted; system prompt rule; remembering a fact needs human approval so a page can't plant permanent instructions |
| Other websites in your browser → HUD | Cross-site requests driving Jarvis | Random per-start token required on every `/api` call; Host header must be an IP or `localhost` (blocks DNS rebinding); CSP limits page connections to this server |
| Other devices → HUD | Remote control over the network | Listens on 127.0.0.1 only; `--lan` requires a 6+ character PIN, 5 wrong tries lock for 60 s |
| Automation browser → network | A page reaching your router, localhost or cloud metadata | Every request, frame, popup and websocket checked: public addresses only, IPv6-wrapped IPv4 caught, connected IP re-checked after DNS; new sites need approval; risky clicks and non-search submits need approval; secret fields never typed; downloads off; sandbox on |
| AI-written email | Mailing strangers, hidden header injection | Recipient is a contact name from `jarvis.json`; subject must be one line; control and invisible characters refused; you approve the exact text |
| AI-written files | Writing outside the workspace, symlink tricks | One plain file name only; `O_NOFOLLOW` + directory fd; overwrite needs approval; files are never run |
| Secrets | Leaking API key / SMTP password to child programs or logs | Removed from the environment at startup; password scrubbed from error text; `.env` and memory DB are mode 600 |

---

## 7. Data architecture

| Store | Location | Contents | Lifetime |
|---|---|---|---|
| Memory DB (SQLite, WAL, `secure_delete`) | `JARVIS_MEMORY` (default `~/jarvis/jarvis_memory.db`) | `messages` (role, content ≤ 4000 chars), `facts` (key ≤ 50, value ≤ 200, max 100), `shortcuts`, FTS5 index `fts` | Pruned to the newest 2000 messages at start; deletes are scrubbed (index rebuilt, `VACUUM`) |
| Settings | `.env` | API key, model, voice, mic, paths, SMTP | Read at start |
| Allowlists | `jarvis.json` (merged over defaults in `config.py`) | apps, websites, folders, contacts | Read at start; `python main.py contact` writes it atomically (mode 600) |
| Workspace | `JARVIS_WORKSPACE` (default `~/jarvis_workspace`) | Files Jarvis creates | Permanent |
| Knowledge base | `JARVIS_KNOWLEDGE` (default `~/jarvis_knowledge`) | Your PDFs, Word, HTML, text files (read only) | Indexed per question in an in-memory SQLite FTS5 table; extracted text cached by modification time |
| Reminders | systemd user timers `jarvis-reminder-*` | Time and message | Until they fire or are cancelled; survive Jarvis closing |
| Automation browser | Throwaway profile, or `JARVIS_BROWSER_PROFILE` | Cookies and logins only if a profile folder is set | Session, or permanent with a profile |

---

## 8. External dependencies

| Dependency | Used for | Online? |
|---|---|---|
| OpenRouter (`openai` SDK, default model `openai/gpt-4o-mini`) | The LLM | Yes, required |
| faster-whisper (`base.en` default) + its Silero VAD | Speech to text, voice-activity detection | Offline after first download |
| openWakeWord 0.4.0 (`hey_jarvis`) | Wake word in the HUD | Offline; model licence is non-commercial |
| edge-tts + PyAV | Natural voice | Yes: reply text goes to Microsoft |
| piper-tts (`voices/*.onnx`) | Offline voice, fallback | Offline |
| spd-say | Last-resort voice | Offline |
| Playwright + Google Chrome | Automation browser | Visits sites you ask for |
| yt-dlp | YouTube search (nothing downloaded) | Yes |
| Open-Meteo, Wikipedia (stdlib `urllib`) | Weather, facts | Yes, no keys |
| arecord / aplay (alsa-utils), wpctl, systemd-run, notify-send, gio, xdg-open, shutdown, pdftotext | Mic, speaker, volume, reminders, apps, folders, power, PDFs | Local programs |

---

## 9. Key decisions and trade-offs

| Decision | Why | Cost / limit |
|---|---|---|
| Tools as plain Python functions + one registry list | Easy to read, test and audit; adding a tool is one line in `_TOOLS` | No plugin system (not needed) |
| Approval goes through a pluggable `confirm.set_asker` | Same tools work in terminal, voice and HUD; tests install their own asker | With no asker installed, everything risky is refused |
| Memory search = SQLite FTS5 keywords, not embeddings | No extra model or service, fast, private | Finds word matches, not meaning |
| Knowledge index rebuilt per question | Always current, nothing stale on disk | Slower with hundreds of large documents (capped at 500 files) |
| Streaming replies spoken sentence by sentence | First words come out about a second sooner | Tool-call turns stay silent until the final answer |
| Terminal loop uses the wake word inside Whisper's text; the HUD uses openWakeWord | The terminal works without the extra package; the HUD gets a cheaper always-on detector and can be interrupted by voice | Two wake paths to keep in mind |
| Desktop mouse/keyboard control deliberately left out | Typing into any window could run commands in a terminal | Jarvis can't operate arbitrary desktop apps |
