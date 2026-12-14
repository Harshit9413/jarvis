# Jarvis audit

Date: 2026-10-21. Machine: Ubuntu 24.04.5 LTS, GNOME Shell 46.0, X11 session, Python 3.12.3, Logitech C270 webcam
(`/dev/video0`, user has access through the session ACL), Lenovo USB headset.

Every claim below is backed by something run on this machine today, or is marked **NOT VERIFIED**.
"Mock test" means an automated test with faked hardware or network; it is not a live test.

> Two other Claude sessions (the hologram session and `jarvis-58`) edit this repository at the same time.
> Their files are described here but were not changed by this audit.

## 1. Current architecture

```
 Browser HUD (ui/index.html)  ── HTTP, 127.0.0.1:8765, per-start token ──  Python server (ui/server.py)
   listen/think/speak loop,                                                  /api/listen  mic → openWakeWord → Whisper
   orb animation, log, approvals,                                            /api/chat    agent.py → OpenRouter (GPT-4o mini)
   STOP/Esc, wake toggle, briefing timer,                                    /api/speak   Speaker → Piper/Edge → aplay
   Hologram Mode (ui/holo/*)                                                 /api/confirm human yes/no (tap or voice)
                                                                             /api/state   log + pending question (polled)
 agent.py:  system prompt + relevant memory (memory/database.py, SQLite) + tool menu (tools/registry.py, ~33 tools)
 tools/*:   allowlisted actions; risky ones call tools/confirm.py, answered only by the human
```

Entry points:

| Command | What starts |
|---|---|
| `python -m ui.server [--lan] [--no-browser]` | The HUD (main way to use Jarvis) |
| `./run.sh` / `python main.py listen` | Terminal hands-free loop (separate code path from the HUD loop) |
| `python main.py chat` | Typed chat |
| `python main.py hear / say / voices / list / contact` | Diagnostics and setup |

Nothing starts automatically: there is no `~/.config/autostart` entry and no systemd user unit (checked).

## 2. Features and evidence

| Feature | Status | Evidence |
|---|---|---|
| Open allowlisted apps / websites / folders | Working | Unit tests; live log on this machine shows `open_application(calculator)`, `open_website(github)` succeeded |
| LLM tool calling with validation (unknown tool, bad JSON, wrong types rejected) | Working | `tests/test_phase2.py`, `test_registry_tools.py` |
| Wake word "hey jarvis" (openWakeWord 0.4.0) | Working (mock + synthetic audio) | `test_wake_stop.py`; 4 synthetic voices score 1.00, normal talk/noise ≈ 0.00. **Live mic: NOT VERIFIED by me** |
| Speech to text (faster-whisper base.en) | Working | Live: user's transcripts in HUD log; synthetic: "Open Claude Code" transcribed exactly |
| Text to speech (Piper; Edge optional) | Working | Live: `/api/speak` played a test sentence on the running HUD (5.1 s call) |
| Interrupt: STOP button / Esc / "Hey Jarvis" while talking | Working (Esc in real Chrome, 0.07 s); voice barge-in **NOT VERIFIED live** | `test_wake_stop.py`, Playwright run |
| Streaming + quick replies | Working | Measured "open youtube": 2.47 s → 1.46 s to first speech (real LLM, faked tool) |
| Human approval for risky tools (email, shutdown, Claude Code, new sites, risky clicks) | Working | `test_ui.py` (first answer wins), `test_power.py`, `test_claude_code.py`, Playwright click test |
| Memory (SQLite, relevant-only retrieval) | Working | `test_memory.py` (40 tests) |
| Reminders (systemd user timers + notify-send) | Working | Live: a 5-second reminder fired on this desktop; list/cancel worked |
| System status, volume | Working (volume: mock only) | `test_reminders_system.py`; status output matched the machine |
| Weather, Wikipedia | Working (mock) | `test_info.py`. **Live API call NOT VERIFIED** |
| Morning briefing (voice + timed) | Working | Real LLM called weather+reminders+status; Playwright: timed briefing fired once per day |
| Shutdown / restart (1-min countdown, cancel) | Working (mock) | `test_power.py`; `CanPowerOff`/`CanReboot` = yes. **Real shutdown NOT VERIFIED** (deliberately) |
| Open Claude Code with a spoken task | Working (mock) | `test_claude_code.py`; real LLM routed the sentence correctly |
| Browser automation (Playwright, guarded) | Mostly working | `test_web.py` 45/46; see bug B3 |
| Send email | Partial | Without SMTP settings it only opens a Gmail compose draft (`.env` has no SMTP keys) |
| HUD on LAN with PIN | Working (mock) | `test_ui.py` Lan tests. **From a real phone NOT VERIFIED** |
| Hand-controlled hologram (browser MediaPipe + three.js) | Built by the hologram session | `test_hologram.py` 50 OK, JS tests 77 OK; `test_hologram_e2e.py` timed out (B4). **Live camera NOT VERIFIED by me** |
| **Read email (unread count, subjects, summaries)** | **Missing** | No code reads mail |
| **Calendar** | **Missing** | No code |
| **Face presence detection** | **Missing** | No code |
| **Autostart after login** | **Missing** | No unit or autostart file |
| **Notification summary** | **Missing** (and see 4.3) | No code |
| **"What should I do today?" planning** | **Missing** (briefing covers weather/reminders/status only) | — |

Test run today (each file separately, 150 s limit): 19 Python files, **283 tests passed**; `test_web` 1 failure;
`test_hologram_e2e` timed out; Node tests: 77 passed, 0 failed.

## 3. Bugs and root causes

| # | Bug | Root cause | Severity |
|---|---|---|---|
| B1 | Jarvis went silent after an update | New page talked to an old server process (Python loads code once). Fixed: page falls back to `/api/speak {text}` | Fixed |
| B2 | No git history: nothing is committed (`git status` shows everything untracked) | Repo initialised but never committed; three sessions edit concurrently | **High** (work can be lost) |
| B3 | `test_web.test_chrome_runs_with_its_sandbox_on` fails | The test counts *every* Chrome on the machine with `--remote-debugging-pipe`; other sessions' Playwright runs (sandbox off) were running at the same time. **Inconclusive**: rerun with no other sessions active | Medium |
| B4 | `test_hologram_e2e` hangs > 150 s | Not diagnosed (hologram session's file, under active edit) | Medium |
| B5 | OpenRouter 402 shown as "check the model name" | `agent._explain` maps every APIStatusError to that text; 402 = out of credit | Low, but misleading |
| B6 | OpenRouter account rejects every model except GPT-4o mini with 402 | Low credit | **High** (Jarvis stops if credit runs out) |
| B7 | `jarvis.json` contains an absolute path (`/home/harshit-jangid/.local/bin/claude`) | Added for Claude Code; works here, breaks portability | Low |
| B8 | Two voice loops: `main.py listen_forever` (terminal) and the HUD loop | Built at different times; wake-word engine, barge-in and streaming exist only in the HUD path | Medium (duplication) |
| B9 | Wake word occasionally fires on look-alikes ("Hey Travis" up to 0.84 in noise) | Model limitation; threshold knob `JARVIS_WAKE_THRESHOLD` exists | Low |

## 4. Missing features and feasibility

### 4.1 Email and calendar
No reading code. Research (official Google/Microsoft docs, see plan) supports Gmail API + Google Calendar with
`gmail.labels` (unread count, non-sensitive), `gmail.metadata` (headers, history-based dedup) and
`calendar.events.readonly`, polling `history.list` every 60–120 s. **Provider must be confirmed by the user**
(personal Gmail, Google Workspace, or Microsoft 365).

### 4.2 Face presence
No code. Webcam is present and accessible. Approach in the plan. Identity recognition must not be used as
authentication (2D webcam recognition is defeated by photos/screens).

### 4.3 "Summarize my notifications"
Reading other applications' notifications on GNOME is **unsupported**: it needs D-Bus monitoring
(`BecomeMonitor`), a debugging interface; GNOME Shell's notification history has no public API. It would also
expose 2FA codes and chats to the LLM. Recommendation: summarise Jarvis's own notifications plus email/calendar
data from official APIs.

### 4.4 Autostart
No mechanism. Research recommends a systemd user unit bound to `graphical-session.target`
(restart on failure, journald logs, stops at logout, never runs before login).

## 5. Dependencies and compatibility

| Package | Installed | Note |
|---|---|---|
| openai | 3.35.1 | Client for OpenRouter |
| faster-whisper | 1.2.1 | CPU int8 |
| onnxruntime | 1.31.0 | Used by openWakeWord |
| openwakeword | 0.4.0 | Newer versions need tflite-runtime (no Python 3.12 wheel); 0.4.0 bundles the "hey jarvis" ONNX model. Model licence CC BY-NC-SA (personal use OK) |
| playwright | 1.64.0 | Browser automation + e2e tests |
| numpy | 2.5.4 | |
| opencv / mediapipe (Python) | not installed | Hologram uses MediaPipe **in the browser** (vendored), so Python needs neither today |
| Node | 22.23.3 | Only for JS tests |

`requirements.txt` lists unpinned names except openwakeword; versions above are what works today.

## 6. Security review

| Area | Finding |
|---|---|
| Secrets | `.env` is mode 600, git-ignored; only `OPENROUTER_API_KEY` is set. Good |
| Tool access | No shell tool; allowlists; argument validation; human approval for risky actions. Good |
| HUD | Loopback by default, random token per start, Host check; `--lan` adds PIN + lockout but is **plain HTTP** (PIN visible on shared Wi-Fi) |
| Prompt injection | Web/tool text labelled untrusted in the prompt; risky tools still need a human yes. Email reading (future) must follow the same rule |
| Concurrency | Three agent sessions writing the same files with no commits: biggest practical risk (B2) |
| Camera | Hologram camera stays in the browser; frames are not sent anywhere (per its code comments). Face presence (future) must stay local and keep no images |

## 7. Recommended architecture (keep, extend, don't rewrite)

Keep the browser HUD + Python server split: it works, restarts cleanly, and already hosts the hologram.
Add, in the existing style (one module per job, tools registered in `tools/registry.py`):

- `integrations/google_mail.py`, `integrations/google_calendar.py` (or Microsoft equivalents after the user decides),
  read-only, with a background poller for new-mail notifications.
- `presence/` face-presence detector (local, no images stored), feeding a small state machine.
- A `jarvis.service` systemd user unit + install/uninstall script.
- A `plan_my_day` tool that gathers calendar + email + reminders, with facts and recommendations kept separate.

## 8. Prioritized plan (details in `docs/jarvis_implementation_plan.md`)

0. Commit the current work (needs the user's OK; other sessions are active).
1. Autostart (systemd user unit), single instance, logging.
2. Email + calendar read-only (after the user picks the provider and does the one-time Google/Microsoft setup).
3. "What should I do today?" planner on real data.
4. Face presence (greet once, show HUD), camera on/off switch.
5. Hologram hardening: owned by the hologram session; coordinate rather than duplicate.
6. Clean-ups: B5, B7, B8; pin dependency versions.
