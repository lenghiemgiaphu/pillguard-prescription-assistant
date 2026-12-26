<div align="center">

# PillGuard AI

**An accessible, voice-enabled web assistant that turns a handwritten prescription into a verified daily medication schedule for elderly and visually impaired users**

Team project, Aug–Sep 2026 | v2.0 refinement, Nov 2026

[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/Backend-Flask-000000?style=flat-square&logo=flask&logoColor=white)](https://flask.palletsprojects.com/)
[![OpenAI](https://img.shields.io/badge/AI-GPT--4o%20%C2%B7%20GPT--4o--mini%20%C2%B7%20Whisper-412991?style=flat-square&logo=openai&logoColor=white)](https://platform.openai.com/docs)
[![Frontend](https://img.shields.io/badge/Frontend-Tailwind%20CSS%20%C2%B7%20Vanilla%20ES6%2B-06B6D4?style=flat-square&logo=tailwindcss&logoColor=white)](#3-core-features--methodology)
[![Google Calendar](https://img.shields.io/badge/Google%20Calendar-OAuth%202.0-4285F4?style=flat-square&logo=googlecalendar&logoColor=white)](#34-google-calendar-reminders-oauth-20)
[![Safety](https://img.shields.io/badge/Safety-Human--in--the--loop-16A34A?style=flat-square)](#32-human-in-the-loop-verification)
[![Tests](https://img.shields.io/badge/Automated%20Tests-83%20passing-16A34A?style=flat-square)](#5-verification--test-results)
[![Status](https://img.shields.io/badge/Status-Working%20Prototype-F59E0B?style=flat-square)](#8-scope-limitations--caveats)

[🌐 Live Demo (Render)]([https://YOUR-APP-NAME.onrender.com](https://pillguard-ai.onrender.com/)) • [📝 Changelog](./CHANGELOG.md)

</div>

---

## 1. Overview

Reading a handwritten prescription, remembering which pill belongs to which meal, and checking whether a new medicine is compatible are everyday obstacles for people with low vision or limited digital literacy. PillGuard AI reduces the core workflow to **three steps**:

1. **Scan** — photograph or upload a prescription; a vision-language model transcribes the medicine list.
2. **Verify** — a person reviews and edits every extracted row before anything is saved (human-in-the-loop).
3. **Schedule** — the confirmed list becomes a four-slot daily timetable with one tick box per dose, optionally pushed to Google Calendar as recurring reminders.

Two further safety aids build on the schedule: an **interaction screening** of a new medicine against the current ones, and a **package label check** that reads the printed label of a box and compares it with the schedule. A bilingual (Vietnamese / English) **voice assistant** and a **health-log generator** complete the app. The interface uses large type, large tap targets, labelled controls and a two-item bottom navigation.

> **Scope.** PillGuard AI is a student prototype. It transcribes and organizes information; it does **not** diagnose, prescribe, or replace a pharmacist or physician. [Section 8](#8-scope-limitations--caveats) lists the exact limits.

**What changed in v2.** The first version (v1, Aug–Sep 2026) had unfinished buttons, no interaction or label check in the UI, several safety and security gaps, and no tests. v2 closes those gaps; see the [changelog](./CHANGELOG.md) and the defect table in [Section 5](#52-defects-fixed-in-v2).

---

## 2. System Architecture

```text
 +--------------------------------------------------------------------------------------+
 | Browser  (Tailwind CSS + vanilla ES6+, no jQuery)                                    |
 |  camera / upload  .  verification table  .  daily schedule (localStorage)            |
 |  MediaRecorder    .  Web Speech "read aloud"  .  Google Identity Services (OAuth 2.0)|
 +---+--------+----------+-----------+----------+-----------+-----------------+--------+
     |        |          |           |          |           |                 |
 /api/ocr  /api/scan-pill /api/check-ddi /api/chat /api/speech- /api/generate-   |  direct, token never
     |        |          |           |          | to-text   memo               |  reaches the server
     v        v          v           v          v           v                 v
 +--------------------------------------------------------------------------+  +-------------------+
 | Flask app (app.py)  validation . rate limit . masked errors . headers    |  | Google Calendar   |
 |                                                                          |  | REST API          |
 |  ocr_engine.py     pill_scan.py          openai_ai.py     worker.py      |  | POST /calendars/  |
 |  prepare image     read label (LLM)      DDI screening    STT  Whisper   |  |  primary/events   |
 |  GPT-4o vision     match schedule        (GPT-4o-mini,    chat GPT-4o-mi.|  +-------------------+
 |  strict JSON       (deterministic)       JSON output)     TTS  Edge-TTS  |
 |  normalize slots                                          memo (JSON)    |
 +---------------------------------+----------------------------------------+
                                   |
                       common.py: lazy OpenAI client, slot normalization,
                                  error types, sliding-window rate limiter

 Prescription flow
 -----------------
 photo --> prepare_image (EXIF, flatten alpha, <= 2048 px, JPEG) --> GPT-4o vision (T = 0, JSON)
       --> {raw_text, drugs[{name, dose, times[], note, needs_review}]}
       --> verification table: edit . tick slots . flagged rows highlighted     <-- human confirms
       --> daily schedule (Morning | Noon | Afternoon | Evening, tick per dose)
       --> Google Calendar: one recurring event per slot, 10-minute popup

 Package label flow
 ------------------
 photo --> GPT-4o reads printed text only {name, strength, legible}
       --> deterministic match against the schedule --> match | strength_mismatch | possible | no_match | unreadable
```

---

## 3. Core Features & Methodology

### 3.1 Prescription OCR with Constrained Prompting

`ocr_engine.py` validates the upload, then sends it to **`gpt-4o`** (`detail: "high"`, `temperature: 0`, `response_format: json_object`). The prompt is engineered for *transcription*, not interpretation:

- **Image preparation.** EXIF rotation is applied, transparency is flattened onto white, the longest side is limited to 2048 px, and the result is re-encoded as JPEG, so common phone and screenshot formats do not break the request.
- **Two-step instruction.** The model first copies every visible line verbatim into `raw_text_extracted`, then structures only that text into `{name, dose, times, note, uncertain}` records.
- **No inference allowed.** The prompt forbids inventing or "correcting" illegible text and frames the task as OCR, not medical advice.
- **Closed vocabulary for timing.** `times` may only contain `morning`, `noon`, `afternoon`, `evening` (Vietnamese labels Sáng, Trưa, Chiều, Tối are accepted and normalized, with or without diacritics).
- **Self-reported uncertainty.** The model sets `uncertain: true` when any field is hard to read. The server also marks `needs_review` for any record with an empty dose or time. Missing values are **never** filled with defaults.
- **Defensive parsing.** Code fences and surrounding prose are tolerated; unparseable output becomes a clear error rather than an empty result.

### 3.2 Human-in-the-Loop Verification

OCR output is never saved silently. Rows open in an **editable verification table**: medicine name and strength, dose, one large checkbox per time slot, a note, and *Remove*. Rows the model was unsure about, or that are incomplete, get an orange border and a warning line. **Confirm & save** refuses rows without a name or without at least one time slot, so every saved dose has a time. When a schedule already exists, the user chooses to keep or replace it. The handwriting-error risk on names and doses is why this gate exists.

### 3.3 Daily Schedule

The confirmed list is rendered as four groups (Morning, Noon, Afternoon, Evening) with one tick box per dose and a progress line ("Taken today: 2 of 5"). The tick state is stored **per calendar day** and resets automatically each morning. Medicines and tick state are kept in the browser's `localStorage` on that device only; tick records older than 30 days are pruned.

### 3.4 Google Calendar Reminders (OAuth 2.0)

Calendar sync runs **entirely in the browser** with Google Identity Services: the user grants the `calendar.events` scope, receives a short-lived access token, and the page posts events directly to the Calendar REST API. No Google token ever reaches the Flask server.

| Setting | Behaviour |
| :--- | :--- |
| Slot times | Defaults 06:00, 12:00, 15:00, 20:00; editable per slot and remembered |
| Events | One event per slot that contains medicines, 30 minutes long, listing every medicine, dose and note |
| Repeat | Today only, or daily for 7 / 14 / 30 / 90 days (`RRULE:FREQ=DAILY;COUNT=n`) |
| Reminder | Popup 10 minutes before |
| Time zone | `Asia/Ho_Chi_Minh`; the start date is the **local** date |
| Result reporting | Each request's HTTP status is checked; failures show the Google error message |

### 3.5 Package Label Check

The vision model is used **only to read the printed text** on a box or blister pack (`name`, `strength`, `legible`). It is told not to identify pills by shape or colour. Whether that text belongs to the user's schedule is decided by deterministic code in `pill_scan.py`:

1. Names are lower-cased, stripped of diacritics (including `đ`), brackets and strengths.
2. Similarity is the maximum of `difflib.SequenceMatcher` ratio and a containment score of 0.95 when every word of the shorter name appears in the longer one.
3. Strengths are extracted (`mg`, `mcg`/`µg`, `g`, `ml`, `IU`/`UI`, `%`); grams are converted to milligrams before comparison.

| Status | Rule | Message shown |
| :--- | :--- | :--- |
| `match` | similarity ≥ 0.85 and no strength conflict | "This label matches your schedule" |
| `strength_mismatch` | similarity ≥ 0.85 but strengths differ | "Same name but a different strength - do not take it yet" |
| `possible` | 0.60 ≤ similarity < 0.85 | "Possible match - please check carefully" |
| `no_match` | similarity < 0.60 | "This medicine is not on your schedule" |
| `unreadable` / `no_schedule` | label not legible / empty schedule | guidance to retake the photo / add a prescription |

### 3.6 Interaction Screening

`/api/check-ddi` sends the schedule's medicine names and a new medicine to `gpt-4o-mini` (`temperature: 0`, JSON output) and returns `level` (`safe`, `caution`, `danger`, `unknown`), a short reason and a recommendation, in Vietnamese or English. Names are passed as a JSON payload with an instruction to ignore any instructions inside them. Any unexpected `level` is mapped to `unknown`. The UI never states that a combination is "safe": the most reassuring result reads **"No interaction flagged by the AI"**, and every result carries the disclaimer that it is not checked against a drug database.

### 3.7 Bilingual Voice Assistant

| Stage | Implementation |
| :--- | :--- |
| Capture | Browser `MediaRecorder`; the container (`webm`, `mp4`, `ogg`) is detected so Safari recordings work |
| Speech-to-text | OpenAI **`whisper-1`** (language auto-detected) |
| Reply | **`gpt-4o-mini`** with the last six messages as context and a safety prompt: brief answers in the user's language, no diagnosis, no dose changes, emergency number 115 for severe symptoms |
| Speech synthesis | **Edge-TTS**, four allow-listed voices: `en-US-AriaNeural`, `en-US-GuyNeural`, `vi-VN-HoaiMyNeural`, `vi-VN-NamMinhNeural`; audio is optional and the text answer is returned even if synthesis fails |
| Output | MP3 as base64 in the JSON response, with a replay button on every answer |

### 3.8 Health Log

`/api/generate-memo` turns the conversation into a structured log (JSON mode) with `date`, `main_concern`, `symptoms`, `timing_duration`, `severity`, `medication_mentioned`, `side_effects`, `what_helped`, `questions_for_doctor`, `follow_up`. The prompt enforces: **no diagnosis**, **no advice to change or stop medication**, **nothing that was not said**, and the literal `"not mentioned"` for missing fields (shown as empty fields in the editor). The user edits the log and saves it as a `.txt` file on their own device (`Memo_<date>_(<n>)_<concern>.txt`, ending with a "not a medical diagnosis" notice). Saved logs, including those created by v1, can be loaded back. No health log is stored on the server.

### 3.9 Security & Reliability Measures

| Area | Measure |
| :--- | :--- |
| Secrets | Read from environment variables only; the OpenAI client is created lazily; bytecode, `.env` and local data are git-ignored |
| Abuse and cost | Per-client sliding-window rate limit (default 20 requests/min), upload cap (default 10 MB), bounded text lengths, allow-listed voices, sanitized chat history |
| Injection | AI and user text rendered with `textContent` only; drug names and conversations sent to models as delimited data |
| Errors | Provider errors and stack traces stay in the server log; users get short, actionable messages |
| Privacy | No server-side storage of images, chats or health logs; schedule kept in the user's browser |
| Platform | Same-origin app (no open CORS), debug mode opt-in, security headers, proxy-aware client addresses when `TRUST_PROXY=1` (set automatically on Render) |

---

## 4. HTTP API Reference

| Method & route | Purpose | Request | Success response |
| :--- | :--- | :--- | :--- |
| `GET /` | Single-page app | — | `templates/index.html` |
| `GET /healthz` | Liveness and configuration check | — | `{status, openai_configured}` |
| `POST /api/ocr` | Prescription OCR | multipart `image` (or `file`) | `{success, raw_text, drugs[{name, dose, times[], note, needs_review}]}` |
| `POST /api/scan-pill` | Package label check | multipart `image` + `schedule` (JSON list) | `{success, label{name, strength, legible}, match{status, score, matched, candidates[]}}` |
| `POST /api/check-ddi` | Interaction screening | JSON `{current[], new_drug, lang}` | `{success, level, reason, recommendation, disclaimer}` |
| `POST /api/speech-to-text` | Whisper transcription | raw audio body with its `Content-Type` | `{success, text}` |
| `POST /api/chat` | Chat reply and speech | JSON `{message, history[], voice}` | `{success, reply, audio}` (`audio` is base64 MP3 or `""`) |
| `POST /api/generate-memo` | Conversation to health log | JSON `{conversation}` | `{success, memo{...}}` |

Errors always have the shape `{"success": false, "error": "..."}` with status 400 (bad input), 413 (too large), 429 (rate limit, with `Retry-After`), 502 (AI service problem), or 503 (server key not configured).

---

## 5. Verification & Test Results

### 5.1 Automated Tests

| Suite | Tests | What it covers |
| :--- | :---: | :--- |
| `tests/test_backend.py` | 56 | Slot normalization (Vietnamese/English/diacritics); image preparation for RGB, RGBA, palette, huge and corrupt files; OCR parsing and flagging; label matching incl. strength and gram/milligram handling; interaction levels and prompt-injection escaping; chat history sanitizing; audio suffix detection; memo defaults; rate limiter; masked errors; upload limit; removed routes |
| `tests/test_e2e.py` | 27 | Real Chromium with fake camera and microphone: scan → verify → schedule → reload persistence; keep/replace schedule; HTML-injection attempts; failure and offline messages; interaction and label verdicts; chat context; voice round trip; health-log save and reload (including a v1-format file); Calendar payloads, local-date handling and error reporting; camera release on navigation; keyboard access |

**Scope of this verification.** The tests run against a **fake OpenAI client and a fake Google script**, so they verify the application logic, validation, security behaviour and UI flows, **not the quality of the AI models**. Real OpenAI responses, real Google sign-in, Tailwind styling from its CDN and Safari/iOS recording were not exercised by the suite; run a manual smoke test with your own keys before any demo.

### 5.2 Defects Fixed in v2

| Area | v1 behaviour | v2 behaviour |
| :--- | :--- | :--- |
| Upload | PNG with transparency returned HTTP 500 | Flattened onto white; EXIF-rotated; down-scaled |
| OCR failure | API error returned `[]` with `success: true` (looked like an empty prescription) | Clear error message and HTTP 502 |
| Missing data | Missing dose/time replaced by `1 viên`, `Sáng`, `Uống sau ăn` | Left empty, row flagged, confirm requires a time slot |
| OCR contract | Example schema mixed a field into a JSON array | Strict JSON object, validated and normalized |
| Buttons | Camera, Save and Add-medication buttons had no handlers | Camera capture and add-row implemented |
| Interaction check | Backend route only | Available in the UI with colour-coded, non-reassuring wording |
| Label check | Front-end handler without a backend route | `/api/scan-pill` with deterministic matching |
| Calendar date | UTC date: wrong day in Vietnam between 00:00 and 07:00 | Local date |
| Calendar result | Success message even when Google returned 403 | Per-event status and Google's error text |
| Calendar scope | Today only, fixed times, two conflicting function versions | Repeat 1–90 days, editable times, single implementation |
| Health logs | Public routes could store logs on the server and search every stored log | Routes removed; logs stay on the user's device |
| Chat rendering | AI text inserted as HTML | `textContent` only |
| Hardening | Open CORS, debug mode on, no limits | Same-origin, debug opt-in, rate limit, size limits, masked errors |
| Voice | Always saved audio as `.webm` | Suffix follows the recorded format (Safari `mp4`) |
| Schedule | Lost on page reload | Persisted per device, tick state per day |
| Deployment | Default 30 s worker timeout could cut slow vision calls | `--timeout 120` documented |

---

## 6. Repository Structure

```text
PillGuard-AI/
├── README.md
├── CHANGELOG.md
├── requirements.txt          # runtime dependencies
├── requirements-dev.txt      # + pytest, playwright
├── .gitignore
├── app.py                    # Flask app: routes, validation, rate limit, error handling, headers
├── common.py                 # lazy OpenAI client, slot normalization, error types, rate limiter
├── ocr_engine.py             # image preparation, GPT-4o prescription OCR, strict parsing
├── pill_scan.py              # label reading (LLM) + deterministic schedule matching
├── openai_ai.py              # interaction screening (GPT-4o-mini, JSON output)
├── worker.py                 # Whisper STT, chat, Edge-TTS, health-log extraction
├── templates/
│   └── index.html            # single-page UI (welcome, home, scan, schedule, assistant, label check, dialogs)
├── static/
│   └── script.js             # UI logic: camera, verification, schedule, Calendar, voice, health log
└── tests/
    ├── conftest.py           # fake OpenAI client and fixtures
    ├── test_backend.py       # 56 unit and API tests
    └── test_e2e.py           # 27 browser end-to-end tests
```

---

## 7. Installation & Usage

### 7.1 Prerequisites

- Python 3.12 or newer
- An **OpenAI API key** with access to `gpt-4o`, `gpt-4o-mini` and `whisper-1`
- *(Optional, for calendar sync)* a Google Cloud OAuth 2.0 **Web** client with the Calendar API enabled

### 7.2 Install

```bash
git clone https://github.com/<your-username>/PillGuard-AI.git
cd PillGuard-AI
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 7.3 Configure (never commit keys)

```bash
# macOS / Linux
export OPENAI_API_KEY="your-openai-key"

# Windows PowerShell
$env:OPENAI_API_KEY="your-openai-key"
```

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `OPENAI_API_KEY` | — (required for AI routes) | The app starts without it; AI routes answer HTTP 503 until it is set |
| `GOOGLE_CLIENT_ID` | the project's public OAuth client ID | Use your own client ID when you fork or deploy elsewhere (a client ID is not a secret) |
| `PILLGUARD_VISION_MODEL` / `PILLGUARD_CHAT_MODEL` / `PILLGUARD_STT_MODEL` | `gpt-4o` / `gpt-4o-mini` / `whisper-1` | Override the models |
| `RATE_LIMIT_PER_MIN` | `20` | Requests per client per minute on AI routes |
| `MAX_UPLOAD_MB` | `10` | Maximum request size |
| `TRUST_PROXY` | `1` on Render, else `0` | Use `X-Forwarded-For` for client addresses behind a reverse proxy |
| `FLASK_DEBUG` / `HOST` / `PORT` | `0` / `127.0.0.1` / `5000` | Development server options |

### 7.4 Run

```bash
python app.py
```

Open `http://127.0.0.1:5000`. Camera and microphone need `https://` or `localhost`. For a production-style process:

```bash
gunicorn app:app --workers 1 --threads 4 --timeout 120
```

One worker with several threads keeps the in-memory rate limiter accurate; the long timeout covers slow vision requests.

### 7.5 Run the tests

```bash
pip install -r requirements-dev.txt
playwright install chromium          # needed only for the browser tests
pytest                               # 83 tests; the browser suite is skipped if Chromium is missing
```

### 7.6 Enable Google Calendar sync

1. In Google Cloud Console, enable the **Google Calendar API** and create an **OAuth client ID (Web application)**.
2. Add every origin you use under *Authorized JavaScript origins* (for example `http://localhost:5000`, `http://127.0.0.1:5000` and your deployed URL). While the consent screen is in *Testing* mode, add your Google account as a test user.
3. Set `GOOGLE_CLIENT_ID` to the new client ID.

### 7.7 Deploy on Render

Create a **Web Service** from the repository with **Build Command** `pip install -r requirements.txt` and **Start Command** `gunicorn app:app --workers 1 --threads 4 --timeout 120`. Add `OPENAI_API_KEY` (and optionally `GOOGLE_CLIENT_ID`) as environment variables. The app keeps no data on the server, so Render's ephemeral disk is not a concern.

---

## 8. Scope, Limitations & Caveats

**Clinical safety**

1. **Not a medical device.** Output is an AI transcription and summary and must always be compared with the paper prescription. The interaction screening is a language-model opinion with no pharmacological database behind it; a pharmacist or physician should review any result.
2. **No accuracy evaluation.** OCR, label reading and interaction screening have not been measured against labelled real-world data, so error rates are unknown. The test suite uses fake AI responses.
3. **Label matching is string similarity.** It does not know that a brand name and a generic name are the same medicine, handles one product per photo, and cannot recognize loose pills. A "no match" is therefore a prompt to ask a pharmacist, not a verdict.
4. **Handwriting and photo quality** strongly affect OCR; the verification step exists because errors are expected.

**Product limits**

5. **Data lives in one browser.** The schedule and tick state are stored in `localStorage` on that device: no account, no sync across devices, and clearing browser data deletes them. Shared devices share the schedule.
6. **Calendar sync is not idempotent.** Pressing *Add to Google Calendar* twice creates duplicate recurring events; editing the schedule later does not update existing events.
7. **English interface.** Buttons and labels are English with Vietnamese slot names; assistant answers follow the user's language, but result cards and "Read aloud" use English. Full localization is not implemented.
8. **Browser coverage.** Camera, microphone and speech features depend on the browser and need a secure context; they were exercised in Chromium only.

**Security and privacy**

9. **Data leaves the device.** Prescription and label photos, chat text and voice recordings are sent to third-party services (OpenAI; Microsoft's Edge TTS endpoint; Google for Calendar). Nothing is stored on the Flask server.
10. **Prototype-grade hardening.** There is no user authentication, the rate limiter is in memory (per process), and no Content-Security-Policy is set because the page loads Tailwind from its CDN. Add authentication and a build-time Tailwind pipeline before any public or clinical deployment.
11. **Cost exposure.** A deployed instance spends the owner's OpenAI quota on every request; keep the rate limit enabled.

---

## 9. Team & Author

Three-member student team, Aug–Sep 2026 (v1); v2.0 refinement, Nov 2026:

* **Lê Nghiêm Gia Phú** (High School for the Gifted, VNU-HCM): designed the large-type, accessible front end and integrated it with the Flask AI back end and the Google Calendar API (OAuth 2.0) through REST calls, reducing prescription digitization to the three-step *scan → verify → schedule* flow; deployed the live demo on Render.
* **Đỗ Lê Chí Hùng** — co-developer.
* **Phạm Thiên Uy** — co-developer.

**AI assistance.** The v2 refactor, the automated tests and this documentation were prepared with Claude (Anthropic). Behaviour was checked with the test suite described in [Section 5](#5-verification--test-results) and still needs a manual smoke test with real API keys.
