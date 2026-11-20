# Changelog

## 2.0.0 - November 2026 (refinement of the original August-September 2026 version)

### Security and privacy
- Secrets are read only from environment variables. The OpenAI client is created lazily, so the app starts without a key and answers AI routes with a clear HTTP 503 instead of crashing at import time. Bytecode, `.env` and local data are git-ignored.
- Removed the unauthenticated server-side memo storage (`/api/save-memo`, `/api/search-memos`): any visitor could search every stored health log. Health logs are now created and kept on the user's own device.
- AI answers and transcribed speech are rendered with `textContent` only (no `innerHTML`), closing an HTML-injection hole in the chat.
- Removed open CORS (the UI is served by the same Flask app) and made Flask debug mode opt-in (`FLASK_DEBUG=1`).
- Added a per-client rate limit (default 20 requests/minute), an upload size cap (default 10 MB), allow-listed TTS voices, sanitized chat history, and masked error messages (provider errors and stack traces stay in the server log).
- Security headers: `X-Content-Type-Options`, `Referrer-Policy`, `Permissions-Policy`.
- Drug names are passed to the interaction prompt as JSON data, with an instruction to ignore any instructions inside them.

### Correctness
- OCR no longer fails on PNGs with transparency or palette images (flattened onto white); images are EXIF-rotated and down-scaled to 2048 px before upload.
- OCR now requests a strictly valid JSON object (`response_format=json_object`) instead of a schema that mixed a field into an array.
- OCR failures are reported as errors. Previously a failed call returned `[]` with `success: true`, which looked like an empty prescription.
- Missing doses or times are no longer filled with invented defaults (`1 viên`, `Sáng`, `Uống sau ăn`). Incomplete or model-flagged rows are highlighted, and the confirm step refuses rows without a name or a time slot.
- Time slots are normalized to four canonical values (morning, noon, afternoon, evening), accepting Vietnamese or English input, with or without diacritics.
- Google Calendar: events were dated from the UTC date, which is the previous day in Vietnam between 00:00 and 07:00; they now use the local date. The success message no longer ignores HTTP errors (403, quota ...). The two conflicting versions of the upload function were merged into one.
- Voice input: the audio file suffix now follows the recorded format, so Safari/iOS recordings (`audio/mp4`) are accepted.
- The page no longer requests the non-existent `/api/list-memos` on load.

### New features
- Camera capture for prescriptions and packages (the buttons existed but had no handlers).
- Editable verification table with a checkbox per time slot, "add a medicine", and the choice to keep or replace the existing schedule.
- "Today's schedule" with one tick box per dose, daily progress, and persistence on the device (`localStorage`).
- Interaction screening is now available in the UI. Results never read plainly "safe"; the best case is "no interaction flagged by the AI".
- Package label check (`/api/scan-pill`): the vision model only reads the printed text; matching against the schedule is deterministic (diacritic folding, string similarity, strength comparison with unit normalization).
- Google Calendar reminders: editable times per slot, repeat for 1/7/14/30/90 days, 10-minute popup reminder.
- Chat keeps the last six messages as context; the assistant prompt now includes safety rules (no diagnosis, no dose changes, emergency number 115).
- "Read aloud" buttons on result cards; accessibility improvements (skip link, labelled controls, dialogs with Escape and focus restore, live status regions).

### Tooling
- 83 automated tests: 56 backend unit/API tests and 27 browser end-to-end tests (Chromium with fake camera and microphone, fake OpenAI and Google services).
- jQuery and Font Awesome removed; the front end is plain ES6+ plus Tailwind CSS (CDN).
- `requirements.txt` cleaned (removed unused `google-genai` and `flask-cors`); `requirements-dev.txt` added.

### Breaking changes
| v1 | v2 |
| :--- | :--- |
| `POST /speech-to-text` | `POST /api/speech-to-text` |
| `POST /process-message` (`userMessage`, `voice`) | `POST /api/chat` (`message`, `history`, `voice`) |
| `/api/save-memo`, `/api/search-memos` | removed |
| OCR response field `tts_text` | removed (unused) |
| OCR drug field `time` (string) | `times` (list of canonical slots) plus `needs_review` |
| `gunicorn app:app` | `gunicorn app:app --workers 1 --threads 4 --timeout 120` (AI calls can exceed the 30 s default) |

When upgrading an existing repository, delete: old `README.md`, `static/Untitled-1.html`, and any committed `__pycache__/` directory.
