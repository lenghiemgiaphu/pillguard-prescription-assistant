"""Browser end-to-end tests (Chromium via Playwright, fake camera/microphone, fake OpenAI).

Skipped automatically when Playwright or Chromium is not installed.
External CDNs (Tailwind, Google Identity Services) are blocked, so these tests exercise
behaviour and DOM structure, not Tailwind styling.
"""
import io
import json
import threading
from types import SimpleNamespace

import pytest
from PIL import Image

sync_api = pytest.importorskip("playwright.sync_api")

import app as app_module  # noqa: E402
import common  # noqa: E402
import worker  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402


def png(mode="RGB", size=(60, 40), color=(230, 230, 230)):
    buf = io.BytesIO()
    Image.new(mode, size, color).save(buf, format="PNG")
    return buf.getvalue()


class SmartFake:
    """Fake OpenAI client that answers according to which prompt it receives."""

    def __init__(self):
        self.calls = []
        self.transcriptions = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._chat))
        self.audio = SimpleNamespace(transcriptions=SimpleNamespace(create=self._stt))
        self.reset()

    def reset(self):
        self.calls.clear()
        self.transcriptions.clear()
        self.fail_next = None
        self.transcript = "Can I take aspirin?"
        self.reply = "Please ask your pharmacist."
        self.ocr = {"raw_text_extracted": "Paracetamol 500mg\nVitamin C", "medications": [
            {"name": "Paracetamol 500mg", "dose": "1 viên", "times": ["morning", "evening"], "note": "sau ăn", "uncertain": False},
            {"name": "Vitamin C", "dose": "", "times": [], "note": "", "uncertain": False},
            {"name": "Metformin 850mg", "dose": "1 viên", "times": ["noon"], "note": "", "uncertain": True},
        ]}
        self.label = {"name": "Paracetamol", "strength": "500 mg", "legible": True}
        self.ddi = {"level": "danger", "reason": "Both can raise bleeding risk.", "recommendation": "Ask your doctor first."}
        self.memo = {"date": "not mentioned", "main_concern": "Headache", "symptoms": "Pain since morning",
                     "timing_duration": "3 hours", "severity": "Mild", "medication_mentioned": "Paracetamol",
                     "side_effects": "not mentioned", "what_helped": "Rest", "questions_for_doctor": "Is it safe daily?",
                     "follow_up": "not mentioned"}

    def _chat(self, **kw):
        self.calls.append(kw)
        if self.fail_next:
            err, self.fail_next = self.fail_next, None
            raise err
        first = kw["messages"][0]["content"]
        text = first if isinstance(first, str) else first[0]["text"]
        payload = None
        if "pure text extraction" in text:
            payload = self.ocr
        elif "PRINTED TEXT" in text:
            payload = self.label
        elif "clinical-pharmacy" in text:
            payload = self.ddi
        elif "health-memo" in text:
            payload = self.memo
        content = json.dumps(payload) if payload is not None else self.reply
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    def _stt(self, **kw):
        self.transcriptions.append(getattr(kw["file"], "name", ""))
        return SimpleNamespace(text=self.transcript)


@pytest.fixture(scope="module")
def server():
    fake = SmartFake()
    mp = pytest.MonkeyPatch()
    mp.setattr(common, "get_client", lambda: fake)
    mp.setattr(worker, "text_to_speech", lambda text, voice="": b"ID3fake")
    srv = make_server("127.0.0.1", 0, app_module.app, threaded=True)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield SimpleNamespace(url=f"http://127.0.0.1:{srv.server_port}", fake=fake)
    srv.shutdown()
    mp.undo()


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
        except Exception as exc:  # pragma: no cover
            pytest.skip(f"Chromium unavailable: {exc}")
        yield b
        b.close()


FAKE_GOOGLE = """
window.__gsi = { tokenRequests: 0, mode: 'ok' };
window.google = { accounts: { oauth2: { initTokenClient: (cfg) => ({
  requestAccessToken: () => { window.__gsi.tokenRequests++;
    if (window.__gsi.mode === 'denied') cfg.callback({ error: 'access_denied' });
    else cfg.callback({ access_token: 'tok-123' }); } }) } } };
"""


@pytest.fixture
def page(browser, server):
    server.fake.reset()
    ctx = browser.new_context(permissions=["camera", "microphone"], timezone_id="Asia/Ho_Chi_Minh",
                              locale="en-US", viewport={"width": 420, "height": 900}, accept_downloads=True)
    ctx.route("**/cdn.tailwindcss.com/**", lambda r: r.fulfill(status=200, content_type="text/javascript", body=""))
    ctx.route("**/accounts.google.com/**", lambda r: r.fulfill(status=200, content_type="text/javascript", body=""))
    pg = ctx.new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on("console", lambda m: pg.errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
    pg.base = server.url
    pg.fake = server.fake
    pg.goto(server.url)
    yield pg
    ctx.close()


def go(pg, page_id):
    """Navigate like a user: welcome button, then the HOME / AI ASSISTANT taskbar or a home card."""
    if pg.is_visible("#page-1"):
        pg.click("text=Get started")
    if page_id == "page-3":
        pg.click("#nav-chat")
    elif page_id == "page-2":
        pg.click("#nav-home")
    else:
        pg.click("#nav-home")
        pg.click(f'#page-2 [data-nav="{page_id}"]')


def start(pg):
    pg.click("text=Get started")
    assert pg.is_visible("#page-2")


def upload_prescription(pg, data=None):
    go(pg, "page-2-1")
    pg.set_input_files("#rx-file", {"name": "rx.png", "mimeType": "image/png", "buffer": data or png("RGBA", color=(0, 0, 0, 0))})
    pg.wait_for_selector("#verify-modal:not(.hidden)")


def confirm_default_schedule(pg):
    """Complete the verify step: give 'Vitamin C' a slot, then confirm."""
    upload_prescription(pg)
    rows = pg.locator("#verify-rows .vrow")
    assert rows.count() == 3
    rows.nth(1).locator('input[type=checkbox][value="afternoon"]').check()
    pg.click('[data-action="verify-confirm"]')
    pg.wait_for_selector("#page-2-2:not(.hidden)")


# ------------------------------------------------------------------ tests
def test_page_loads_without_errors_and_welcome_flow(page):
    assert page.is_visible("#page-1") and not page.is_visible("#app")
    start(page)
    assert page.is_visible("#app") and page.is_visible("#taskbar")
    assert page.errors == []


def test_scan_flow_flags_uncertain_rows_and_requires_slots(page):
    upload_prescription(page)
    rows = page.locator("#verify-rows .vrow")
    flags = [rows.nth(i).get_attribute("data-review") for i in range(3)]
    assert flags == ["false", "true", "true"]                      # incomplete / uncertain rows are highlighted
    assert rows.nth(1).locator(".v-dose").input_value() == ""      # nothing was invented for the empty dose
    assert page.is_checked('#verify-rows .vrow:nth-child(1) input[value="morning"]')
    # Vitamin C has no time slot: confirming must be refused with a clear message
    page.click('[data-action="verify-confirm"]')
    assert "Vitamin C" in page.inner_text("#verify-error")
    assert rows.nth(1).get_attribute("data-invalid") == "true"
    assert page.is_visible("#verify-modal")
    assert page.errors == []


def test_confirm_builds_schedule_and_persists_across_reload(page):
    confirm_default_schedule(page)
    groups = page.locator("#schedule-list .slot-group h3").all_inner_texts()
    assert [g.split(" · ")[0] for g in groups] == ["Morning (Sáng)", "Noon (Trưa)", "Afternoon (Chiều)", "Evening (Tối)"]
    assert page.inner_text("#progress") == "Taken today: 0 of 4"
    page.locator("#schedule-list .dose-row input").first.check()
    assert page.inner_text("#progress") == "Taken today: 1 of 4"
    page.reload()
    go(page, "page-2-2")
    assert page.inner_text("#progress") == "Taken today: 1 of 4"          # meds and "taken" survive a reload
    assert page.locator("#schedule-list .dose-row").count() == 4
    assert page.errors == []


def test_scan_again_can_keep_or_replace_existing_schedule(page):
    confirm_default_schedule(page)
    go(page, "page-2-1")
    page.fake.ocr = {"raw_text_extracted": "x", "medications": [{"name": "Aspirin 81mg", "dose": "1", "times": ["morning"]}]}
    page.set_input_files("#rx-file", {"name": "rx2.png", "mimeType": "image/png", "buffer": png()})
    page.wait_for_selector("#verify-modal:not(.hidden)")
    assert page.is_visible("#verify-keep-wrap") and page.is_checked("#verify-keep")
    page.click('[data-action="verify-confirm"]')
    assert page.locator("#schedule-list .dose-row").count() == 5
    go(page, "page-2-1")
    page.set_input_files("#rx-file", {"name": "rx3.png", "mimeType": "image/png", "buffer": png()})
    page.wait_for_selector("#verify-modal:not(.hidden)")
    page.uncheck("#verify-keep")
    page.click('[data-action="verify-confirm"]')
    assert page.locator("#schedule-list .dose-row").count() == 1


def test_edit_schedule_and_clear(page):
    confirm_default_schedule(page)
    page.click('[data-action="edit-schedule"]')
    assert page.locator("#verify-rows .vrow").count() == 3
    page.locator("#verify-rows .vrow").first.locator(".v-name").fill("Paracetamol 650mg")
    page.click('[data-action="verify-confirm"]')
    assert "Paracetamol 650mg" in page.inner_text("#schedule-list")
    page.once("dialog", lambda d: d.accept())
    page.click('[data-action="clear-schedule"]')
    assert page.is_visible("#schedule-empty")


def test_ai_text_is_never_interpreted_as_html(page):
    evil = '<img src=x onerror="window.__xss=1">'
    page.fake.ocr = {"raw_text_extracted": "", "medications": [
        {"name": evil, "dose": "<b>1</b>", "times": ["morning"], "note": "<script>window.__xss=2</script>"}]}
    upload_prescription(page)
    page.click('[data-action="verify-confirm"]')
    page.wait_for_selector("#schedule-list .dose-row")
    assert evil in page.inner_text("#schedule-list")                  # shown literally
    assert page.locator("#schedule-list img, #schedule-list script, #schedule-list b").count() == 0
    page.fake.reply = '<img src=x onerror="window.__xss=3"> **hi**'
    go(page, "page-3")
    page.fill("#message-input", "hello")
    page.keyboard.press("Enter")
    page.wait_for_selector(".bubble.assistant:not(.typing)")
    assert page.locator("#message-list img").count() == 0
    assert page.evaluate("window.__xss") is None
    assert page.errors == []


def test_ocr_failure_is_reported_not_swallowed(page):
    go(page, "page-2-1")
    page.fake.fail_next = RuntimeError("quota exceeded SECRET-TOKEN-XYZ")
    page.set_input_files("#rx-file", {"name": "rx.png", "mimeType": "image/png", "buffer": png()})
    page.wait_for_function("document.getElementById('scan-status').dataset.kind === 'error'")
    msg = page.inner_text("#scan-status")
    assert "could not read the image" in msg and "SECRET-TOKEN-XYZ" not in msg
    assert not page.is_visible("#verify-modal") and page.is_disabled("#review-scan")
    page.set_input_files("#rx-file", {"name": "bad.png", "mimeType": "image/png", "buffer": b"not an image"})
    page.wait_for_function("document.getElementById('scan-status').textContent.includes('not a readable image')")


def test_no_medicines_found_lets_user_add_manually(page):
    page.fake.ocr = {"raw_text_extracted": "", "medications": []}
    upload_prescription(page)
    assert page.locator("#verify-rows .vrow").count() == 1            # one empty row to fill in
    page.locator(".v-name").fill("Amlodipine 5mg")
    page.locator('input[type=checkbox][value="morning"]').check()
    page.click('[data-action="verify-add-row"]')
    assert page.locator("#verify-rows .vrow").count() == 2
    page.click('[data-action="verify-confirm"]')                      # the blank second row is ignored
    assert page.locator("#schedule-list .dose-row").count() == 1


def test_review_last_scan_button_reopens_modal(page):
    upload_prescription(page)
    page.click('[data-action="verify-cancel"]')
    assert not page.is_visible("#verify-modal")
    page.click('[data-action="review-scan"]')
    assert page.is_visible("#verify-modal") and page.locator("#verify-rows .vrow").count() == 3


def test_escape_closes_modal(page):
    upload_prescription(page)
    page.keyboard.press("Escape")
    assert not page.is_visible("#verify-modal")


def test_interaction_check_ui_and_error_path(page):
    go(page, "page-2-2")
    page.fill("#ddi-input", "Aspirin")
    page.click("#ddi-button")
    page.wait_for_function("document.getElementById('toast') && !document.getElementById('toast').classList.contains('hidden')")
    assert "schedule first" in page.inner_text("#toast")               # empty schedule is refused client-side
    confirm_default_schedule(page)
    page.fill("#ddi-input", "Aspirin 81mg")
    page.click("#ddi-button")
    page.wait_for_selector("#ddi-result:not(.hidden)")
    assert page.get_attribute("#ddi-result", "data-tone") == "bad"
    text = page.inner_text("#ddi-result")
    assert "Serious interaction possible" in text and "bleeding" in text and "Always confirm" in text
    sent = json.loads(page.fake.calls[-1]["messages"][1]["content"].split("\n")[0][len("Data: "):])
    assert "Paracetamol 500mg" in sent["current_medicines"] and sent["new_medicine"] == "Aspirin 81mg"
    page.fake.ddi = {"level": "safe", "reason": "None known.", "recommendation": "Take as directed."}
    page.click("#ddi-button")
    page.wait_for_function("document.getElementById('ddi-result').dataset.tone === 'info'")
    assert "No interaction flagged" in page.inner_text("#ddi-result")
    assert "safe" not in page.inner_text("#ddi-result").lower().split("flagged")[0]   # never claims plain "safe"
    page.fake.fail_next = RuntimeError("down")
    page.click("#ddi-button")
    page.wait_for_function("document.getElementById('ddi-result').dataset.tone === 'muted'")
    assert "Could not check" in page.inner_text("#ddi-result")


@pytest.mark.parametrize("label,tone,expected", [
    ({"name": "Paracetamol", "strength": "500 mg", "legible": True}, "good", "matches your schedule"),
    ({"name": "Paracetamol", "strength": "650 mg", "legible": True}, "bad", "different strength"),
    ({"name": "Ibuprofen", "strength": "400 mg", "legible": True}, "bad", "not on your schedule"),
    ({"name": "", "strength": "", "legible": False}, "muted", "could not be read"),
])
def test_package_check_verdicts(page, label, tone, expected):
    confirm_default_schedule(page)
    page.fake.label = label
    go(page, "page-4")
    page.set_input_files("#pill-file", {"name": "box.png", "mimeType": "image/png", "buffer": png()})
    page.wait_for_selector("#pill-result:not(.hidden)")
    assert page.get_attribute("#pill-result", "data-tone") == tone
    assert expected in page.inner_text("#pill-result")
    assert "shape or colour" in page.inner_text("#pill-result")
    assert page.errors == []


def test_package_check_with_empty_schedule(page):
    go(page, "page-4")
    page.set_input_files("#pill-file", {"name": "box.png", "mimeType": "image/png", "buffer": png()})
    page.wait_for_selector("#pill-result:not(.hidden)")
    assert "schedule is empty" in page.inner_text("#pill-result")


def test_chat_history_and_enter_key(page):
    go(page, "page-3")
    page.fill("#message-input", "What is paracetamol?")
    page.keyboard.press("Enter")
    page.wait_for_selector(".bubble.assistant:not(.typing)")
    assert page.input_value("#message-input") == ""
    page.fill("#message-input", "And at night?")
    page.keyboard.press("Enter")
    page.wait_for_function("document.querySelectorAll('.bubble.assistant:not(.typing)').length === 2")
    sent = page.fake.calls[-1]["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "user"]
    assert sent[1]["content"] == "What is paracetamol?" and sent[-1]["content"] == "And at night?"
    assert page.locator(".bubble button:text('Replay')").count() == 2
    page.fake.fail_next = RuntimeError("down")
    page.fill("#message-input", "again")
    page.keyboard.press("Enter")
    page.wait_for_selector(".bubble.error")
    assert "busy" in page.inner_text(".bubble.error")
    assert page.is_enabled("#chat-send")                                # UI recovers after an error


def test_voice_recording_round_trip(page):
    go(page, "page-3")
    page.click("#chat-mic")
    page.wait_for_function("document.getElementById('chat-mic').textContent.includes('⏹')")
    page.wait_for_timeout(900)
    page.click("#chat-mic")
    page.wait_for_selector(".bubble.user")
    assert page.inner_text(".bubble.user") == "Can I take aspirin?"
    page.wait_for_selector(".bubble.assistant:not(.typing)")
    assert page.fake.transcriptions and page.fake.transcriptions[0].endswith((".webm", ".ogg", ".mp4"))
    assert page.inner_text("#chat-mic") == "🎙️"


def test_health_memo_save_and_reload(page, tmp_path):
    go(page, "page-3")
    page.click('[data-action="memo-create"]')
    assert "Chat with the assistant first" in page.inner_text("#toast")
    page.fill("#message-input", "I have a headache since this morning")
    page.keyboard.press("Enter")
    page.wait_for_selector(".bubble.assistant:not(.typing)")
    page.click('[data-action="memo-create"]')
    page.wait_for_selector("#memo-modal:not(.hidden)")
    assert page.input_value("#memo-main-concern") == "Headache"
    assert page.input_value("#memo-side-effects") == ""                 # "not mentioned" is not shown as data
    assert page.input_value("#memo-date") != ""                         # date falls back to today
    page.fill("#memo-questions", "Line one?\nLine two?")
    with page.expect_download() as dl:
        page.click('[data-action="memo-save"]')
    download = dl.value
    assert download.suggested_filename.startswith("Memo_") and download.suggested_filename.endswith(".txt")
    path = tmp_path / "memo.txt"
    download.save_as(str(path))
    content = path.read_text(encoding="utf-8")
    assert "NHẬT KÝ SỨC KHỎE" in content and "KHÔNG PHẢI LÀ CHẨN ĐOÁN Y KHOA" in content
    page.set_input_files("#memo-file", str(path))
    page.wait_for_selector("#memo-modal:not(.hidden)")
    assert page.input_value("#memo-main-concern") == "Headache"
    assert page.input_value("#memo-questions") == "Line one?\nLine two?"
    page.fill("#memo-main-concern", "")
    page.keyboard.press("Escape")
    junk = tmp_path / "junk.txt"
    junk.write_text("hello world", encoding="utf-8")
    page.set_input_files("#memo-file", str(junk))
    page.wait_for_function("document.getElementById('toast').textContent.includes('does not look like')")


def test_memo_parser_reads_files_saved_by_version_1_of_the_app(page):
    v1 = ("==================================================\n           NHẬT KÝ SỨC KHỎE (HEALTH MEMO)\n"
          "==================================================\n📅 Ngày ghi nhận: 04/10/2026\n🚨 Mức độ nghiêm trọng: Nhẹ\n\n"
          "🎯 VẤN ĐỀ CHÍNH (MAIN CONCERN):\nĐau đầu\n\n🤒 TRIỆU CHỨNG XUẤT HIỆN (SYMPTOMS):\nChóng mặt\nBuồn nôn\n\n"
          "🧘 MẸO / VIỆC ĐÃ LÀM ĐỂ ĐỞ ĐAU:\nNghỉ ngơi\n\n"
          "--------------------------------------------------\n⚠️ CẢNH BÁO: Memo này chỉ ghi nhận thông tin bệnh nhân\n"
          "trình bày, KHÔNG PHẢI LÀ CHẨN ĐOÁN Y KHOA.\n==================================================")
    parsed = page.evaluate("t => window.PillGuard.parseMemoText(t)", v1)
    assert parsed["memo-date"] == "04/10/2026" and parsed["memo-severity"] == "Nhẹ"
    assert parsed["memo-main-concern"] == "Đau đầu" and parsed["memo-symptoms"] == "Chóng mặt\nBuồn nôn"
    assert parsed["memo-what-helped"] == "Nghỉ ngơi"
    assert "memo-questions" not in parsed or parsed["memo-questions"] == ""


def test_google_calendar_events_and_error_reporting(page):
    page.add_init_script(FAKE_GOOGLE)
    page.reload()
    confirm_default_schedule(page)
    posted = []

    def handler(route):
        posted.append(route.request.post_data_json)
        route.fulfill(status=200, content_type="application/json", body="{}")

    page.route("https://www.googleapis.com/calendar/v3/calendars/primary/events", handler)
    page.select_option("#cal-days", "14")
    page.fill("#cal-time-morning", "07:30")
    page.click('[data-action="calendar-add"]')
    page.wait_for_function("document.getElementById('calendar-status').textContent.startsWith('Added')")
    assert page.inner_text("#calendar-status") == "Added 4 reminder(s) to Google Calendar."
    assert [e["summary"].split("– ")[1] for e in posted] == ["Morning (Sáng)", "Noon (Trưa)", "Afternoon (Chiều)", "Evening (Tối)"]
    morning = posted[0]
    assert morning["recurrence"] == ["RRULE:FREQ=DAILY;COUNT=14"]
    assert morning["start"]["dateTime"].endswith("T07:30:00") and morning["start"]["timeZone"] == "Asia/Ho_Chi_Minh"
    assert morning["end"]["dateTime"].endswith("T08:00:00")
    assert morning["reminders"]["overrides"] == [{"method": "popup", "minutes": 10}]
    assert "Paracetamol 500mg – 1 viên (sau ăn)" in morning["description"]
    today = page.evaluate("window.PillGuard.localISODate()")
    assert morning["start"]["dateTime"].startswith(today)
    # API failure must not be reported as success
    page.unroute("https://www.googleapis.com/calendar/v3/calendars/primary/events")
    page.route("https://www.googleapis.com/calendar/v3/calendars/primary/events",
               lambda r: r.fulfill(status=403, content_type="application/json", body='{"error":{"message":"Calendar API has not been used"}}'))
    page.click('[data-action="calendar-add"]')
    page.wait_for_function("document.getElementById('calendar-status').dataset.kind === 'error' && document.getElementById('calendar-status').textContent.includes('Added 0 of 4')")
    assert "Calendar API has not been used" in page.inner_text("#calendar-status")
    page.evaluate("window.__gsi.mode = 'denied'")
    page.click('[data-action="calendar-add"]')
    page.wait_for_function("document.getElementById('calendar-status').textContent.includes('did not give access')")


def test_calendar_without_google_script_gives_clear_message(page):
    confirm_default_schedule(page)
    page.click('[data-action="calendar-add"]')
    assert "Google sign-in is still loading" in page.inner_text("#calendar-status")


def test_local_date_is_not_utc_date(page):
    # 00:30 in Vietnam is still the previous day in UTC: the old toISOString() approach produced the wrong day.
    local, utc = page.evaluate("""() => { const d = new Date(2026, 10, 20, 0, 30);
        return [window.PillGuard.localISODate(d), d.toISOString().split('T')[0]]; }""")
    assert local == "2026-11-20" and utc == "2026-11-19"


def test_pure_calendar_builder_edge_cases(page):
    result = page.evaluate("""() => {
      const meds = [{id:'1', name:'A', dose:'', note:'', times:['evening']}, {id:'2', name:'B', dose:'2', note:'x', times:['evening','morning']}];
      const one = window.PillGuard.buildCalendarEvents(meds, {date:'2026-11-20', days:1, times:{evening:'23:50', morning:'bogus'}});
      return { n: one.length, morning: one[0], evening: one[1], endCap: window.PillGuard.addMinutes('23:50', 30) };
    }""")
    assert result["n"] == 2
    assert result["morning"]["start"]["dateTime"] == "2026-11-20T06:00:00"            # invalid time falls back to default
    assert "recurrence" not in result["morning"]                                         # days=1 -> single event
    assert result["evening"]["end"]["dateTime"] == "2026-11-20T23:59:00" and result["endCap"] == "23:59"


def test_camera_capture_flows_into_ocr(page):
    go(page, "page-2-1")
    page.click("#rx-cam-toggle")
    page.wait_for_selector("#rx-video:not(.hidden)")
    page.wait_for_function("document.getElementById('rx-video').videoWidth > 0")
    assert page.text_content("#rx-cam-toggle") == "Turn off camera" and page.is_visible("#rx-snap")
    page.click("#rx-snap")
    page.wait_for_selector("#verify-modal:not(.hidden)")
    assert page.locator("#verify-rows .vrow").count() == 3
    assert page.text_content("#rx-cam-toggle") == "Turn on camera"                       # camera released after capture
    page.click('[data-action="verify-cancel"]')
    page.click("#rx-cam-toggle")
    page.wait_for_selector("#rx-video:not(.hidden)")
    page.click("#nav-home")                                                              # leaving the page stops the stream
    live = page.evaluate("() => [...document.querySelectorAll('video')].filter(v => v.srcObject).length")
    assert live == 0
    assert page.errors == []


def test_keyboard_activation_of_upload_label(page):
    go(page, "page-2-1")
    with page.expect_file_chooser() as fc:
        page.focus("#rx-upload-label")
        page.keyboard.press("Enter")
    assert fc.value is not None


def test_server_down_message(page, server):
    go(page, "page-2-1")
    page.route("**/api/ocr", lambda r: r.abort())
    page.set_input_files("#rx-file", {"name": "rx.png", "mimeType": "image/png", "buffer": png()})
    page.wait_for_function("document.getElementById('scan-status').dataset.kind === 'error'")
    assert "Cannot reach the server" in page.inner_text("#scan-status")
