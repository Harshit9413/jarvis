# Jarvis implementation plan

Status: **proposal for review.** Nothing in this plan has been built yet. Read with `docs/jarvis_audit.md`.

Research was done on 2026-10-21 by reading official documentation pages (URLs in section 9). Where a page could
not be opened, the item is marked UNVERIFIED.

## 0. Decisions needed from you before work starts

| # | Question | Why it matters | My default if you agree |
|---|---|---|---|
| Q1 | May I make a first git commit of the current project? | Nothing is committed; three agent sessions edit these files. One bad overwrite loses work | Commit everything except `.env`, `jarvis.json`, the database |
| Q2 | Which email/calendar provider: personal Gmail, Google Workspace, or Microsoft 365 (Outlook)? | Different APIs, setup and scopes | Gmail + Google Calendar |
| Q3 | Do you want email **bodies** summarised, or only sender/subject/time? | Bodies need the restricted `gmail.readonly` scope; headers only need `gmail.metadata` | Headers + Gmail's short snippet only |
| Q4 | Should the camera run all the time for presence detection? | Privacy (camera light stays on) and CPU | Off by default; on with a HUD switch; only while the HUD is open |
| Q5 | Optional "recognise me by face" (greeting by name only, never security)? | Biometric data, extra model, false matches | Not built unless you ask |

## 1. Architecture (extend what works)

```
Login ──► systemd user unit jarvis.service (after graphical-session.target, restart on failure)
            └─ python -m ui.server --no-browser      (single instance: port 8765 + lock file)
            └─ opens the HUD as an app window:  google-chrome --app=http://127.0.0.1:8765
HUD page (browser) owns the CAMERA:
   MediaPipe FaceDetector  ──► presence state machine ──► /api/presence (greet once, show HUD)
   MediaPipe HandLandmarker ──► hologram (existing, hologram session)
Python server owns MIC, VOICE, AI, TOOLS, and the new background workers:
   mail/calendar poller (thread) ──► notify-send + HUD log, dedup, quiet hours
   tools: unread_email, recent_email, next_events, open_next_meeting, plan_my_day
```

Why the camera lives in the browser: only one process can hold the webcam. The hologram already uses it from
the page, and the bundled MediaPipe Tasks-Vision library includes a face detector. One owner means no
"device busy" conflicts, and video frames never leave the page.

Slow work never blocks the page: AI calls already run on the brain thread; the mail poller gets its own thread;
camera inference runs in the browser's frame loop.

## 2. Phases, acceptance criteria and tests

Each phase ends with the relevant tests run and results recorded. One phase at a time, after your approval.

### Phase 0: Safety net (small)
- First git commit (Q1). `requirements.txt` pinned to the versions that work today.
- Fix B5: show "out of OpenRouter credit" for HTTP 402.
- Fix B7: find `claude` from PATH at run time instead of a hard-coded path in `jarvis.json`.
- **Accept:** `git log` shows a commit; full suite passes; a 402 shows the credit message (mock test).

### Phase H: Autostart and desktop integration
- `deploy/jarvis.service` (systemd user unit: `PartOf=`/`After=graphical-session.target`, `Restart=on-failure`,
  `RestartSec=5`, start limits) + `scripts/install_autostart.sh` / `uninstall` (user-level only, no sudo).
- Single instance: keep the port check and add `fcntl.flock` on `$XDG_RUNTIME_DIR/jarvis.lock`.
- Logs: journald (`journalctl --user -u jarvis`), with a redaction filter for keys and email text.
- HUD window: open `google-chrome --app=…` once the server is ready (flag UNVERIFIED in official docs; tested live).
- **Never** touches the login screen, PAM or keyring settings.
- **Accept:** after logout/login Jarvis is running (`systemctl --user status jarvis`); `kill -9` → it restarts
  in ~5 s; second launch exits with "already running"; logout stops it.
- **Tests:** unit-file lint (`systemd-analyze --user verify`), lock-file unit test, live login test (you).

### Phase F: Email, calendar and notifications (after Q2/Q3)
- Gmail API, read-only. Unread count via `users.labels.get(INBOX).messagesUnread` (`gmail.labels`, non-sensitive).
  Senders/subjects/times via `messages.get(format=metadata)` (`gmail.metadata`). New mail via `history.list`
  with saved `historyId` (dedup built in); full resync on 404.
- Calendar: `events.list(primary, singleEvents, orderBy=startTime)` with `calendar.events.readonly`;
  "open my next meeting" uses `hangoutLink` or `htmlLink` through the existing safe browser opener.
- OAuth: Google's installed-app flow (`run_local_server`), done once by you. Token stored in the GNOME keyring
  via `keyring` (fallback: `~/.config/jarvis/token.json` mode 600, only if you agree). Never logged.
- Poller: every 90 s, exponential backoff with jitter on 429/403/5xx (cap 64 s); stops and notifies once on
  `invalid_grant`/revoked access. Quiet hours setting suppresses notifications, not polling.
- Prompt-injection rule: only From/Subject/Date/snippet go to the AI, inside a block labelled untrusted;
  email text can never approve or trigger a tool (existing human-approval gate stays).
- **Accept:** with your account: unread count matches Gmail; a test email you send yourself produces exactly one
  notification; revoking access produces one clear message, not a crash loop.
- **Tests:** mocked API (fixtures clearly labelled), dedup, backoff, expired token, quiet hours; then live (you).

### Phase G: "What should I do today?"
- `plan_my_day` tool gathers today's events, unread-important emails (headers), reminders, and your saved
  priorities (memory facts), and returns them as **facts**; the AI then writes the plan and must label inferred
  recommendations separately. Never invents items: empty sources are reported as empty.
- **Accept:** with fixtures, every item in the plan traces to a source; with live data, you confirm it.
- **Tests:** fixture-based, plus a check that an empty calendar yields "no meetings", not invented ones.

### Phase C: Face presence (after Q4)
- In the HUD page, using the already-bundled MediaPipe Tasks-Vision `FaceDetector` (BlazeFace short-range,
  made for webcam distance). Verified: the vendored `vision_bundle.mjs` exports `FaceDetector`; its model file
  (`blaze_face_short_range.tflite`, Google's model storage) is not downloaded yet and would be vendored like the
  hand model. No images stored; nothing leaves the page.
- State machine: present = face in ≥ 4 of last 6 samples (≈ 3 samples/s); absent = no face for 60 s;
  greet only on absent → present, with a 10-minute cooldown. Camera released when switched off or when the
  hologram needs it (one owner, handover).
- **Accept:** you sit down → one greeting; stay → no repeats; leave 1 min and return after cooldown → greeting;
  camera unplugged → "camera unavailable" in the HUD, no crash; switch off → camera light off.
- **Tests:** state machine unit tests with recorded sequences (Node, like the hologram tests); fake-camera
  Playwright test; live checklist (you).

### Phase D: Hand-controlled 3D (owned by the hologram session)
- Already built (browser MediaPipe HandLandmarker + three.js). I will not duplicate it.
- From research, items to check with that session: pinch = thumb-tip/index-tip distance ÷ hand size with
  hysteresis; One Euro filter for smoothing; N-frame debounce; latency overlay using
  `requestVideoFrameCallback`; never call it a physical hologram.

### Phase E: Voice (mostly done)
- Existing: wake word, Whisper, allowlisted tools, argument validation, approvals, interrupt, timeouts.
- To add: email/calendar/plan intents (via the tools above); B8: retire or align the terminal loop.

## 3. Dependencies to add (only when that phase starts)

| Package | Version (PyPI, 2026-10-21) | Phase |
|---|---|---|
| google-api-python-client | 2.201.0 | F |
| google-auth-oauthlib | 1.5.0 | F |
| keyring | 25.7.0 (SecretStorage 3.5.0 on Linux) | F |
| msal | 1.39.0 (only if Microsoft 365) | F |
| None for presence | — (browser MediaPipe already vendored) | C |

Not adding: OpenCV, Python MediaPipe, dlib/face_recognition, PySide6/GTK.

## 4. Risks

| Risk | Mitigation |
|---|---|
| Concurrent agent sessions overwrite each other | Git commit (Q1); file-ownership agreement already in place |
| Google "Testing" apps expire tokens after 7 days | Publish the personal app "In production" (unverified warning accepted), as Google's docs allow for personal use |
| Keyring locked at autostart | Retry quietly until unlocked; don't prompt in a loop |
| Camera contention (presence vs hologram) | Single owner in the page with explicit handover |
| OpenRouter credit runs out | Clear message (Phase 0); you top up |
| Prompt injection from emails | Headers/snippets only, labelled untrusted, no tool authority |

## 5. Performance baseline (measured today)

| Metric | Value |
|---|---|
| Server cold start (imports + wake model + Whisper + Piper) | 8.4 s |
| Wake-word detector CPU | 4.4 % of one core |
| Whisper on a 2.5 s command | 0.7 s |
| Piper time to first audio | 0.15 s |
| "open youtube" → first speech | 1.46 s (was 2.47 s) |
| Running HUD process | 735 MB RSS, 8.3 % average CPU over 3 h |
| Camera frame rate, gesture latency | NOT MEASURED yet (Phase C/D) |

## 6. Test strategy

- Unit tests (Python `unittest`, Node `node --test`) with mocks for camera, mic, network, accounts.
- Integration: real Chrome via Playwright with a fake webcam (as the hologram tests already do).
- Live hardware/account tests are listed as a checklist for you and marked NOT VERIFIED until done.
- Full suite at the end of every phase; failures are reported, never hidden or weakened.

## 7. Manual test checklist (to run after each phase)

- [ ] Log out/in → Jarvis HUD appears (H)
- [ ] `kill -9` the server → back within 10 s (H)
- [ ] "How many unread emails?" matches Gmail (F)
- [ ] Send yourself an email → exactly one notification (F)
- [ ] Quiet hours on → no notification, still counted (F)
- [ ] "What should I do today?" → every item is real (G)
- [ ] Sit down → one greeting; stay 10 min → no repeat (C)
- [ ] Camera switch off → camera light off (C)
- [ ] Each hand gesture separately, then combined (D, hologram session)

## 8. Explicitly out of scope

- Unlocking or bypassing the login screen with the camera (unsafe; webcam face recognition is fooled by photos).
- Reading other apps' notifications through D-Bus monitoring (unsupported, fragile, privacy risk).
- A physical floating hologram: this is an on-screen camera overlay.

## 9. Sources (opened 2026-10-21)

Desktop: freedesktop.org systemd.special(7), systemd.unit(5), systemd.service(5), systemd-xdg-autostart-generator(8),
XDG Autostart / Base Directory / Desktop Notifications specs, D-Bus spec + dbus-daemon(1), docs.gtk.org Gio.Notification,
pygobject.gnome.org, pypi.org PyGObject/PySide6, docs.python.org logging.handlers and fcntl.

Vision: PyPI JSON for opencv-python/contrib, mediapipe 1.1.1, face-recognition, dlib; npm three 0.186.1 and
@mediapipe/tasks-vision 1.1.1; OpenCV `face.hpp`, `videoio.hpp`, `samples/dnn/face_detect.py` (GitHub; docs.opencv.org
was blocked); opencv_zoo YuNet/SFace; developers.google.com MediaPipe guide, hand_landmarker (python, web_js),
gesture_recognizer, face_detector; gery.casiez.net/1euro; MDN requestVideoFrameCallback.

Email: developers.google.com Gmail quickstart, scopes, quota, messages.list/get, Format, labels.get, history.list,
sync and push guides, error handling; Calendar events.list and auth; Google OAuth2 + native-app docs; Google Cloud
support answers 13464321, 13464323, 15549945; learn.microsoft.com Graph permissions, messages, mailFolder,
calendarView, delta, throttling, MSAL token acquisition and cache; keyring docs; OWASP LLM01 prompt injection.
