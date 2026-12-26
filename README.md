<div align="center">

# PillGuard AI

**An accessible, voice-enabled web assistant that turns handwritten prescriptions into verified daily medication schedules for elderly and visually impaired users.**

Team project (Aug–Sep 2026) · v2.0 refinement (Nov 2026)

[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/Backend-Flask-000000?style=flat-square&logo=flask&logoColor=white)](https://flask.palletsprojects.com/)
[![OpenAI](https://img.shields.io/badge/AI-GPT--4o%20%C2%B7%20GPT--4o--mini%20%C2%B7%20Whisper-412991?style=flat-square&logo=openai&logoColor=white)](https://platform.openai.com/docs)
[![Frontend](https://img.shields.io/badge/Frontend-Tailwind%20CSS%20%C2%B7%20Vanilla%20ES6%2B-06B6D4?style=flat-square&logo=tailwindcss&logoColor=white)](#features)
[![Google Calendar](https://img.shields.io/badge/Google%20Calendar-OAuth%202.0-4285F4?style=flat-square&logo=googlecalendar&logoColor=white)](#features)
[![Safety](https://img.shields.io/badge/Safety-Human--in--the--loop-16A34A?style=flat-square)](#features)
[![Tests](https://img.shields.io/badge/Tests-83%20passing-16A34A?style=flat-square)](#tests)
[![Status](https://img.shields.io/badge/Status-Working%20Prototype-F59E0B?style=flat-square)](#limitations)

[Live Demo (Render)](https://pillguard-ai.onrender.com/) · [Changelog](./CHANGELOG.md)

</div>

---

## Overview

PillGuard AI simplifies managing prescriptions into **three steps** with large text, tap-friendly controls, and a minimal two-item navigation bar:

1. **Scan** — Photograph or upload a prescription; `gpt-4o` transcribes visible text into structured rows.
2. **Verify** — Users review, edit, and confirm every row before saving (flagged/uncertain rows are highlighted; nothing saves without a name and time slot).
3. **Schedule** — Generates a four-slot daily checklist (Morning, Noon, Afternoon, Evening) saved locally, with optional one-click sync to Google Calendar.

v2.0 closes v1's unfinished buttons, adds interaction and label checks, hardens security/validation, and introduces 83 automated tests. See [CHANGELOG.md](./CHANGELOG.md) for the full defect-fix list.

> **Disclaimer:** PillGuard AI is a student prototype, **not** a medical device. It does not diagnose, prescribe, or replace a pharmacist or physician.

---

## Features

| Feature | How it works |
| :--- | :--- |
| **Prescription OCR** | `ocr_engine.py` normalizes uploads (EXIF rotation, white background for alpha, ≤2048 px JPEG) and calls `gpt-4o` (`temperature: 0`, JSON mode). Extracts raw text verbatim first, never fills missing fields with defaults, and flags uncertain/incomplete rows for review. |
| **Human-in-the-Loop Verification** | Editable table with orange warning highlights; blocks saving rows missing a name or time slot and asks whether to keep or replace an existing schedule. |
| **Daily Schedule** | Four time groups (`morning`, `noon`, `afternoon`, `evening`; Vietnamese labels accepted) with per-day tick state stored in browser `localStorage` (records older than 30 days are pruned). |
| **Google Calendar Sync** | Runs entirely client-side via Google Identity Services (`calendar.events` scope); tokens never touch Flask. Default slots 06:00 / 12:00 / 15:00 / 20:00 (`Asia/Ho_Chi_Minh`), 30-min events, 10-min popup, today only or daily for 7/14/30/90 days. |
| **Package Label Check** | `gpt-4o` reads printed box/blister text only (no shape/color pill ID). Deterministic matching in `pill_scan.py` strips diacritics, converts `g`↔`mg`, and classifies as `match`, `strength_mismatch`, `possible`, `no_match`, or `unreadable`. |
| **Interaction Screening** | `gpt-4o-mini` (JSON mode) screens a new medicine against the current schedule. Uses cautious wording (best result: *"No interaction flagged by the AI"*) with a mandatory non-database disclaimer. |
| **Bilingual Voice Assistant** | Vietnamese/English voice & text chat: `MediaRecorder` (`webm`/`mp4`/`ogg`) → `whisper-1` STT → `gpt-4o-mini` (last 6 messages, emergency `115` guidance) → optional Edge-TTS MP3 (4 allow-listed VI/EN voices). |
| **Health Log Export** | Converts chat into an editable structured log (`"not mentioned"` for missing info, no diagnosis) saved locally as `.txt` and reloadable (including v1 logs). |

---

## Architecture

```text
Browser (Tailwind CSS + Vanilla ES6+, MediaRecorder, localStorage, Google Identity Services)
  ├── /api/* (same-origin) ──▶ Flask (app.py: validation, rate limit, security headers, masked errors)
  │                              ├── common.py     (lazy OpenAI client, slot normalization, rate limiter)
  │                              ├── ocr_engine.py (image prep, GPT-4o OCR, strict JSON parsing)
  │                              ├── pill_scan.py  (label OCR + deterministic schedule matching)
  │                              ├── openai_ai.py  (GPT-4o-mini DDI screening)
  │                              └── worker.py     (Whisper STT, chat, Edge-TTS, health-log JSON)
  └── OAuth 2.0 direct ──────▶ Google Calendar REST API (tokens never reach Flask)
```

---

## API Reference

| Endpoint | Input | Success response |
| :--- | :--- | :--- |
| `GET /` | — | Single-page UI (`templates/index.html`) |
| `GET /healthz` | — | `{status, openai_configured}` |
| `POST /api/ocr` | multipart `image` (or `file`) | `{success, raw_text, drugs[{name, dose, times[], note, needs_review}]}` |
| `POST /api/scan-pill` | multipart `image` + `schedule` JSON | `{success, label{name, strength, legible}, match{status, score, matched, candidates[]}}` |
| `POST /api/check-ddi` | JSON `{current[], new_drug, lang}` | `{success, level, reason, recommendation, disclaimer}` |
| `POST /api/speech-to-text` | raw audio body (`Content-Type`) | `{success, text}` |
| `POST /api/chat` | JSON `{message, history[], voice}` | `{success, reply, audio}` (base64 MP3 or `""`) |
| `POST /api/generate-memo` | JSON `{conversation}` | `{success, memo{...}}` |

Errors return `{"success": false, "error": "..."}` with HTTP `400`, `413`, `429` (`Retry-After`), `502`, or `503`.

---

## Project Structure

```text
PillGuard-AI/
├── app.py                  # Flask routes, validation, rate limiter, headers
├── common.py               # OpenAI client, slot normalization, errors
├── ocr_engine.py           # Image prep & prescription OCR
├── pill_scan.py            # Package label reading & deterministic matching
├── openai_ai.py            # DDI screening
├── worker.py               # STT, chat, TTS, health-log generation
├── templates/index.html    # Accessible single-page UI
├── static/script.js        # Camera, verification, schedule, Calendar, voice, memo
├── tests/                  # conftest.py, test_backend.py (56), test_e2e.py (27)
├── requirements.txt        # Runtime dependencies (+ requirements-dev.txt)
└── CHANGELOG.md            # Detailed v1 → v2 changes
```

---

## Getting Started

**Prerequisites:** Python 3.12+, an OpenAI API key (`gpt-4o`, `gpt-4o-mini`, `whisper-1`), and optionally a Google Cloud OAuth 2.0 Web client with the Calendar API enabled.

```bash
git clone https://github.com/lenghiemgiaphu/pillguard-prescription-assistant.git
cd PillGuard-AI
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt

export OPENAI_API_KEY="your-openai-key"               # PowerShell: $env:OPENAI_API_KEY="..."
python app.py                                       # [http://127.0.0.1:5000](http://127.0.0.1:5000)
```

> Camera and microphone require `https://` or `localhost`. For production or **Render** (Build: `pip install -r requirements.txt`), start with:
> ```bash
> gunicorn app:app --workers 1 --threads 4 --timeout 120
> ```
> One worker keeps the in-memory rate limiter accurate; `--timeout 120` covers slow vision requests.

### Environment Variables

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `OPENAI_API_KEY` | — | Required for AI routes (returns HTTP `503` if unset) |
| `GOOGLE_CLIENT_ID` | Project client ID | Replace with your own OAuth Web client ID when deploying elsewhere |
| `PILLGUARD_VISION_MODEL` / `PILLGUARD_CHAT_MODEL` / `PILLGUARD_STT_MODEL` | `gpt-4o` / `gpt-4o-mini` / `whisper-1` | Override default OpenAI models |
| `RATE_LIMIT_PER_MIN` / `MAX_UPLOAD_MB` | `20` / `10` | Per-client AI request limit and max upload size |
| `TRUST_PROXY` | `1` on Render, else `0` | Read `X-Forwarded-For` behind a reverse proxy |
| `FLASK_DEBUG` / `HOST` / `PORT` | `0` / `127.0.0.1` / `5000` | Dev server options |

**Google Calendar setup:** Enable the Google Calendar API in Google Cloud Console, create an OAuth Web Client ID, add your origins under *Authorized JavaScript origins* (and test users if in *Testing* mode), and set `GOOGLE_CLIENT_ID`.

---

## Tests

```bash
pip install -r requirements-dev.txt
playwright install chromium   # Optional: required for Chromium E2E tests
pytest
```

- **`tests/test_backend.py` (56 tests):** slot normalization, image prep, OCR parsing/flagging, label & unit matching, DDI/injection escaping, chat/voice/memo helpers, rate limit, upload cap, and masked errors.
- **`tests/test_e2e.py` (27 tests):** Chromium flows with mock camera/mic covering scan → verify → schedule persistence, XSS safety, error handling, label/DDI verdicts, voice round trip, memo save/reload (incl. v1 format), Calendar payloads, and keyboard access.

*Note:* The suite uses a fake OpenAI client and fake Google script—it validates app logic, security, and UI flows, **not** live AI accuracy, real OAuth, or Safari/iOS recording. Run a manual smoke test with real keys before demos.

---

## Limitations

- **Clinical safety:** Not a medical device. Always compare OCR output with the paper prescription and consult a pharmacist/physician for interactions. No accuracy benchmark has been run on real labelled prescriptions.
- **Label matching:** Text-similarity only—cannot recognize loose pills, multiple products in one photo, or link brand names to generics.
- **Privacy & storage:** Photos, chats, and voice go to OpenAI, Microsoft Edge-TTS, and Google Calendar, but nothing is stored on Flask. Schedules live only in browser `localStorage` (no cross-device sync).
- **Prototype hardening:** No authentication, in-memory rate limiter, no CSP header (Tailwind CDN), non-idempotent Calendar sync (clicking twice creates duplicates), and English UI (Vietnamese slot names + bilingual assistant replies). All public traffic consumes the host's OpenAI quota.

---

## Team

- **Lê Nghiêm Gia Phú** (High School for the Gifted, VNU-HCM) — accessible UI, Flask AI & Google Calendar OAuth 2.0 integration, three-step workflow, Render deployment.
- **Đỗ Lê Chí Hùng** — co-developer.
- **Phạm Thiên Uy** — co-developer.

*v2.0 refactoring, tests, and documentation were prepared with Claude (Anthropic).*
