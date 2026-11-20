/* ==========================================================================
   PillGuard AI - front-end logic (vanilla ES6+, no jQuery)
   Flow: scan prescription -> human verification -> daily schedule -> reminders.
   All text coming from the AI or the user is inserted with textContent (never innerHTML).
   ========================================================================== */
(() => {
  "use strict";

  /* ------------------------------------------------------------------ constants */
  const SLOTS = [
    { key: "morning",   label: "Morning",   vi: "Sáng",  time: "06:00" },
    { key: "noon",      label: "Noon",      vi: "Trưa",  time: "12:00" },
    { key: "afternoon", label: "Afternoon", vi: "Chiều", time: "15:00" },
    { key: "evening",   label: "Evening",   vi: "Tối",   time: "20:00" },
  ];
  const SLOT_KEYS = SLOTS.map((s) => s.key);
  const TIME_ZONE = "Asia/Ho_Chi_Minh";
  const CALENDAR_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events";
  const KEYS = {
    meds: "pillguard.meds.v2",
    taken: "pillguard.taken.v2",
    times: "pillguard.times.v2",
    days: "pillguard.days.v2",
    voice: "pillguard.voice.v2",
  };
  const MAX_HISTORY = 6;

  /* ------------------------------------------------------------------ tiny helpers */
  const $ = (id) => document.getElementById(id);

  /** Create a DOM element: el("div", {class:"x", text:"hi", attrs:{role:"alert"}}, child, ...) */
  function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (value === undefined || value === null || value === false) continue;
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (key === "attrs") for (const [a, v] of Object.entries(value)) node.setAttribute(a, v);
      else if (key === "dataset") Object.assign(node.dataset, value);
      else if (key === "on") for (const [evt, fn] of Object.entries(value)) node.addEventListener(evt, fn);
      else node[key] = value;
    }
    for (const child of children) if (child !== null && child !== undefined) node.append(child);
    return node;
  }

  const store = {
    get(key, fallback) {
      try {
        const raw = window.localStorage.getItem(key);
        return raw === null ? fallback : JSON.parse(raw);
      } catch { return fallback; }
    },
    set(key, value) {
      try { window.localStorage.setItem(key, JSON.stringify(value)); return true; } catch { return false; }
    },
  };

  const newId = () => Date.now().toString(36) + Math.random().toString(36).slice(2, 8);

  /** Local calendar date as YYYY-MM-DD (toISOString() would give the UTC date, which is wrong near midnight). */
  function localISODate(date = new Date()) {
    const pad = (n) => String(n).padStart(2, "0");
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
  }

  /* ------------------------------------------------------------------ state */
  function sanitizeMeds(list) {
    if (!Array.isArray(list)) return [];
    return list
      .filter((m) => m && typeof m.name === "string" && m.name.trim())
      .map((m) => ({
        id: typeof m.id === "string" && m.id ? m.id : newId(),
        name: String(m.name).trim(),
        dose: typeof m.dose === "string" ? m.dose.trim() : "",
        note: typeof m.note === "string" ? m.note.trim() : "",
        times: Array.isArray(m.times) ? SLOT_KEYS.filter((k) => m.times.includes(k)) : [],
      }));
  }

  const state = {
    meds: sanitizeMeds(store.get(KEYS.meds, [])),
    taken: store.get(KEYS.taken, {}) || {},
    pendingScan: null,        // drugs returned by the last OCR run
    history: [],              // chat turns [{role, content}]
    recorder: null,
    cameras: {},              // target -> MediaStream
    lastFocus: null,
    toastTimer: null,
  };

  const saveMeds = () => store.set(KEYS.meds, state.meds);

  function pruneTaken() {
    const valid = new Set(state.meds.flatMap((m) => m.times.map((t) => takenKey(m.id, t))));
    const cutoff = localISODate(new Date(Date.now() - 30 * 86400000));
    for (const day of Object.keys(state.taken)) {
      if (day < cutoff) { delete state.taken[day]; continue; }
      for (const k of Object.keys(state.taken[day])) if (!valid.has(k)) delete state.taken[day][k];
    }
    store.set(KEYS.taken, state.taken);
  }

  const takenKey = (medId, slot) => `${medId}:${slot}`;

  function doseProgress(meds, taken, day = localISODate()) {
    let total = 0, done = 0;
    for (const med of meds) for (const slot of med.times) {
      total += 1;
      if (taken?.[day]?.[takenKey(med.id, slot)]) done += 1;
    }
    return { total, done };
  }

  /* ------------------------------------------------------------------ UI feedback */
  function toast(message, ms = 4500) {
    const node = $("toast");
    node.textContent = message;
    node.classList.remove("hidden");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => node.classList.add("hidden"), ms);
  }

  function setStatus(id, message, kind = "info") {
    const node = $(id);
    if (!node) return;
    node.textContent = message || "";
    node.dataset.kind = kind;
  }

  async function withBusy(buttons, fn) {
    const list = buttons.filter(Boolean);
    list.forEach((b) => { b.disabled = true; b.setAttribute("aria-busy", "true"); });
    try { return await fn(); }
    finally { list.forEach((b) => { b.disabled = false; b.removeAttribute("aria-busy"); }); }
  }

  /* ------------------------------------------------------------------ API helper */
  async function api(path, { json, body, headers = {}, timeoutMs = 90000 } = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetch(path, {
        method: "POST",
        signal: controller.signal,
        headers: { ...(json !== undefined ? { "Content-Type": "application/json" } : {}), ...headers },
        body: json !== undefined ? JSON.stringify(json) : body,
      });
      let data = null;
      try { data = await response.json(); } catch { /* non-JSON error page */ }
      if (!response.ok || !data || data.success === false) {
        throw new Error((data && data.error) || `Server error (${response.status}). Please try again.`);
      }
      return data;
    } catch (err) {
      if (err.name === "AbortError") throw new Error("The request took too long. Please try again.");
      if (err instanceof TypeError) throw new Error("Cannot reach the server. Check your internet connection.");
      throw err;
    } finally { clearTimeout(timer); }
  }

  /* ------------------------------------------------------------------ navigation */
  const PAGES = ["page-1", "page-2", "page-2-1", "page-2-2", "page-3", "page-4"];

  function navTo(pageId) {
    if (!PAGES.includes(pageId)) return;
    PAGES.forEach((id) => $(id).classList.add("hidden"));
    $(pageId).classList.remove("hidden");
    const inApp = pageId !== "page-1";
    $("app").classList.toggle("hidden", !inApp);
    $("nav-home").toggleAttribute("aria-current", pageId !== "page-3");
    $("nav-chat").toggleAttribute("aria-current", pageId === "page-3");
    if (pageId !== "page-3") { /* keep chat state, only stop the microphone */ stopRecording(true); }
    if (pageId !== "page-2-1" && pageId !== "page-4") stopAllCameras();
    if (pageId === "page-2-2") renderSchedule();
    window.scrollTo(0, 0);
  }

  /* ------------------------------------------------------------------ cameras */
  const CAMERA_UI = {
    rx:   { video: "rx-video",   placeholder: "rx-placeholder",   toggle: "rx-cam-toggle",   snap: "rx-snap" },
    pill: { video: "pill-video", placeholder: "pill-placeholder", toggle: "pill-cam-toggle", snap: "pill-snap" },
  };

  function setCameraUi(target, on) {
    const ui = CAMERA_UI[target];
    $(ui.video).classList.toggle("hidden", !on);
    $(ui.placeholder).classList.toggle("hidden", on);
    $(ui.snap).classList.toggle("hidden", !on);
    $(ui.toggle).textContent = on ? "Turn off camera" : "Turn on camera";
  }

  async function toggleCamera(target) {
    if (state.cameras[target]) { stopCamera(target); return; }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      toast("The camera needs a secure (https) connection. Please use Upload image instead.");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" } }, audio: false });
      state.cameras[target] = stream;
      const video = $(CAMERA_UI[target].video);
      video.srcObject = stream;
      await video.play().catch(() => {});
      setCameraUi(target, true);
    } catch (err) {
      toast(err && err.name === "NotAllowedError"
        ? "Camera permission was denied. Allow the camera in your browser, or use Upload image."
        : "The camera could not be started. Please use Upload image instead.");
    }
  }

  function stopCamera(target) {
    const stream = state.cameras[target];
    if (stream) stream.getTracks().forEach((t) => t.stop());
    delete state.cameras[target];
    const video = $(CAMERA_UI[target].video);
    video.srcObject = null;
    setCameraUi(target, false);
  }

  function stopAllCameras() { Object.keys(state.cameras).forEach(stopCamera); }

  function snapPhoto(target) {
    return new Promise((resolve, reject) => {
      const video = $(CAMERA_UI[target].video);
      if (!video.videoWidth) { reject(new Error("The camera is not ready yet. Please wait a second and try again.")); return; }
      const canvas = document.createElement("canvas");
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      canvas.getContext("2d").drawImage(video, 0, 0);
      canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error("Could not take the photo."))), "image/jpeg", 0.92);
    });
  }

  /* ------------------------------------------------------------------ prescription scan */
  async function scanPrescription(file) {
    const form = new FormData();
    form.append("image", file, file.name || "prescription.jpg");
    const buttons = [$("rx-cam-toggle"), $("rx-snap"), $("review-scan")];
    setStatus("scan-status", "Reading your prescription... this can take up to a minute.", "info");
    await withBusy(buttons, async () => {
      try {
        const data = await api("/api/ocr", { body: form });
        state.pendingScan = data.drugs;
        $("review-scan").disabled = false;
        if (data.drugs.length) {
          setStatus("scan-status", `Found ${data.drugs.length} medicine(s). Please check each line.`, "ok");
        } else {
          setStatus("scan-status", "No medicines were found. You can add them by hand in the next step.", "info");
        }
        stopCamera("rx");
        openVerifyModal(data.drugs, { mode: "scan" });
      } catch (err) {
        setStatus("scan-status", err.message, "error");
      }
    });
    $("review-scan").disabled = !state.pendingScan;
  }

  /* ------------------------------------------------------------------ verification modal */
  let verifyMode = "scan";

  function openModal(id) {
    state.lastFocus = document.activeElement;
    const modal = $(id);
    modal.classList.remove("hidden");
    const first = modal.querySelector("input:not([type=checkbox]), button, textarea");
    if (first) first.focus();
  }

  function closeModal(id) {
    $(id).classList.add("hidden");
    if (state.lastFocus && typeof state.lastFocus.focus === "function") state.lastFocus.focus();
  }

  function buildVerifyRow(drug = {}) {
    const row = el("div", { class: "vrow", dataset: { review: String(Boolean(drug.needs_review)), id: drug.id || "" } });
    const name = el("input", { type: "text", class: "v-name", value: drug.name || "", maxLength: 120, attrs: { "aria-label": "Medicine name" } });
    const dose = el("input", { type: "text", class: "v-dose", value: drug.dose || "", maxLength: 80, attrs: { "aria-label": "Dose per intake" } });
    const note = el("input", { type: "text", class: "v-note", value: drug.note || "", maxLength: 200, attrs: { "aria-label": "Note" } });

    const slotWrap = el("div", { attrs: { role: "group", "aria-label": "When to take" } });
    for (const slot of SLOTS) {
      const box = el("input", { type: "checkbox", value: slot.key, checked: (drug.times || []).includes(slot.key) });
      slotWrap.append(el("label", { class: "slotbox" }, box, `${slot.label} (${slot.vi})`));
    }

    row.append(
      el("div", { class: "grid2" },
        el("label", { class: "field" }, "Medicine name and strength", name),
        el("label", { class: "field" }, "Dose each time", dose)),
      el("div", { class: "field", style: "margin-top:10px" }, el("div", { class: "field", text: "When to take it" }), slotWrap),
      el("label", { class: "field", style: "display:block;margin-top:8px" }, "Note (for example: after meals)", note),
      el("div", { style: "display:flex;justify-content:space-between;align-items:center;gap:8px;margin-top:8px" },
        el("p", { class: "flag", text: drug.needs_review ? "Please double-check this line against your paper prescription." : "" }),
        el("button", { class: "btn", type: "button", text: "Remove", on: { click: () => row.remove() } })),
    );
    return row;
  }

  function openVerifyModal(drugs, { mode = "scan" } = {}) {
    verifyMode = mode;
    const rows = $("verify-rows");
    rows.replaceChildren();
    const source = mode === "edit" ? state.meds : drugs;
    source.forEach((d) => rows.append(buildVerifyRow(d)));
    if (!source.length) rows.append(buildVerifyRow());
    $("verify-error").textContent = "";
    $("verify-keep-wrap").classList.toggle("hidden", !(mode === "scan" && state.meds.length > 0));
    $("verify-keep").checked = true;
    $("verify-title").textContent = mode === "edit" ? "✏️ Edit your schedule" : "👁️ Please check each medicine";
    openModal("verify-modal");
  }

  function collectVerifyRows() {
    const rows = [...document.querySelectorAll("#verify-rows .vrow")];
    const result = [];
    let problem = "";
    rows.forEach((row) => {
      row.dataset.invalid = "false";
      const name = row.querySelector(".v-name").value.trim();
      const dose = row.querySelector(".v-dose").value.trim();
      const note = row.querySelector(".v-note").value.trim();
      const times = SLOT_KEYS.filter((k) => row.querySelector(`input[type=checkbox][value="${k}"]`).checked);
      const blank = !name && !dose && !note && !times.length;
      if (blank) return;                                   // ignore completely empty rows
      if (!name) { row.dataset.invalid = "true"; problem ||= "Every row needs a medicine name."; return; }
      if (!times.length) { row.dataset.invalid = "true"; problem ||= `Choose when to take "${name}" (morning, noon, afternoon or evening).`; return; }
      result.push({ id: row.dataset.id || newId(), name, dose, note, times });
    });
    if (!problem && !result.length) problem = "Add at least one medicine, or press Cancel.";
    return { meds: result, problem };
  }

  function confirmVerify() {
    const { meds, problem } = collectVerifyRows();
    $("verify-error").textContent = problem;
    if (problem) return;
    const keep = verifyMode === "scan" && $("verify-keep").checked;
    state.meds = sanitizeMeds(keep ? [...state.meds, ...meds] : meds);
    saveMeds();
    pruneTaken();
    closeModal("verify-modal");
    toast("Schedule saved on this device.");
    navTo("page-2-2");
  }

  /* ------------------------------------------------------------------ schedule view */
  function slotTime(slotKey) {
    const saved = store.get(KEYS.times, {});
    const value = saved && saved[slotKey];
    return /^\d{2}:\d{2}$/.test(value || "") ? value : SLOTS.find((s) => s.key === slotKey).time;
  }

  function renderSchedule() {
    const empty = state.meds.length === 0;
    $("schedule-empty").classList.toggle("hidden", !empty);
    $("schedule-body").classList.toggle("hidden", empty);
    $("today-date").textContent = new Date().toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long", year: "numeric" });
    const list = $("schedule-list");
    list.replaceChildren();
    const today = localISODate();

    for (const slot of SLOTS) {
      const items = state.meds.filter((m) => m.times.includes(slot.key));
      if (!items.length) continue;
      const group = el("section", { class: "slot-group" }, el("h3", { text: `${slot.label} (${slot.vi}) · ${slotTime(slot.key)}` }));
      for (const med of items) {
        const key = takenKey(med.id, slot.key);
        const checkbox = el("input", { type: "checkbox", checked: Boolean(state.taken[today]?.[key]) });
        const text = el("span", { class: "text" },
          el("strong", { text: med.name }), med.dose ? ` – ${med.dose}` : "",
          med.note ? el("small", { style: "display:block;color:#475569", text: med.note }) : null);
        const row = el("label", { class: "dose-row" + (checkbox.checked ? " done" : "") }, checkbox, text);
        checkbox.addEventListener("change", () => {
          state.taken[today] = state.taken[today] || {};
          if (checkbox.checked) state.taken[today][key] = true; else delete state.taken[today][key];
          store.set(KEYS.taken, state.taken);
          row.classList.toggle("done", checkbox.checked);
          renderProgress();
        });
        group.append(row);
      }
      list.append(group);
    }
    renderProgress();
    renderReminderSettings();
  }

  function renderProgress() {
    const { total, done } = doseProgress(state.meds, state.taken);
    $("progress").textContent = total ? `Taken today: ${done} of ${total}` + (done === total ? " ✓ All done!" : "") : "";
  }

  function clearSchedule() {
    if (!window.confirm("Remove all medicines from your schedule on this device?")) return;
    state.meds = [];
    state.taken = {};
    saveMeds();
    store.set(KEYS.taken, state.taken);
    renderSchedule();
    toast("Schedule cleared.");
  }

  /* ------------------------------------------------------------------ Google Calendar */
  function renderReminderSettings() {
    for (const slot of SLOTS) $(`cal-time-${slot.key}`).value = slotTime(slot.key);
    const days = String(store.get(KEYS.days, 7));
    if ([...$("cal-days").options].some((o) => o.value === days)) $("cal-days").value = days;
  }

  function readReminderSettings() {
    const times = {};
    for (const slot of SLOTS) {
      const value = $(`cal-time-${slot.key}`).value;
      times[slot.key] = /^\d{2}:\d{2}$/.test(value) ? value : slot.time;
    }
    const days = Math.max(1, Math.min(365, parseInt($("cal-days").value, 10) || 1));
    store.set(KEYS.times, times);
    store.set(KEYS.days, days);
    return { times, days };
  }

  function addMinutes(hhmm, minutes) {
    const [h, m] = hhmm.split(":").map(Number);
    const total = h * 60 + m + minutes;
    if (total > 23 * 60 + 59) return "23:59";                // never cross midnight
    return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
  }

  /** Build one Google Calendar event per time slot that has medicines. Pure function (unit-tested). */
  function buildCalendarEvents(meds, { date = localISODate(), days = 1, times = {} } = {}) {
    const events = [];
    for (const slot of SLOTS) {
      const items = meds.filter((m) => m.times.includes(slot.key));
      if (!items.length) continue;
      const start = /^\d{2}:\d{2}$/.test(times[slot.key] || "") ? times[slot.key] : slot.time;
      const lines = items.map((m) => `• ${m.name}${m.dose ? " – " + m.dose : ""}${m.note ? " (" + m.note + ")" : ""}`);
      const event = {
        summary: `💊 Take medicine – ${slot.label} (${slot.vi})`,
        description: `Medicines:\n${lines.join("\n")}\n\nCreated by PillGuard AI. Always follow your doctor's instructions.`,
        start: { dateTime: `${date}T${start}:00`, timeZone: TIME_ZONE },
        end: { dateTime: `${date}T${addMinutes(start, 30)}:00`, timeZone: TIME_ZONE },
        reminders: { useDefault: false, overrides: [{ method: "popup", minutes: 10 }] },
      };
      if (days > 1) event.recurrence = [`RRULE:FREQ=DAILY;COUNT=${days}`];
      events.push(event);
    }
    return events;
  }

  /** POST the events and report real per-request results (fetch does not reject on HTTP errors). */
  async function pushCalendarEvents(token, events) {
    let ok = 0;
    const failures = [];
    for (const event of events) {
      try {
        const response = await fetch(CALENDAR_URL, {
          method: "POST",
          headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
          body: JSON.stringify(event),
        });
        if (response.ok) { ok += 1; continue; }
        let detail = `HTTP ${response.status}`;
        try { const body = await response.json(); if (body && body.error && body.error.message) detail = body.error.message; } catch { /* ignore */ }
        failures.push(detail);
      } catch { failures.push("network error"); }
    }
    return { ok, failed: failures.length, failures };
  }

  function addToGoogleCalendar() {
    if (!state.meds.length) { setStatus("calendar-status", "Your schedule is empty.", "error"); return; }
    if (!(window.google && google.accounts && google.accounts.oauth2)) {
      setStatus("calendar-status", "Google sign-in is still loading or is blocked. Check your connection and try again.", "error");
      return;
    }
    const clientId = document.querySelector('meta[name="google-client-id"]')?.content;
    const settings = readReminderSettings();
    const events = buildCalendarEvents(state.meds, { date: localISODate(), days: settings.days, times: settings.times });
    const tokenClient = google.accounts.oauth2.initTokenClient({
      client_id: clientId,
      scope: "https://www.googleapis.com/auth/calendar.events",
      callback: async (response) => {
        if (!response || response.error || !response.access_token) {
          setStatus("calendar-status", "Google did not give access, so nothing was added.", "error");
          return;
        }
        setStatus("calendar-status", "Adding reminders...", "info");
        const result = await pushCalendarEvents(response.access_token, events);
        if (!result.failed) setStatus("calendar-status", `Added ${result.ok} reminder(s) to Google Calendar.`, "ok");
        else setStatus("calendar-status", `Added ${result.ok} of ${events.length}. Problem: ${result.failures[0]}`, "error");
      },
      error_callback: (err) => setStatus("calendar-status", `Google sign-in was cancelled or failed (${(err && err.type) || "error"}).`, "error"),
    });
    tokenClient.requestAccessToken();
  }

  /* ------------------------------------------------------------------ speech output (browser) */
  function speak(text, lang = "en-US") {
    if (!("speechSynthesis" in window) || !text) { toast("Reading aloud is not available in this browser."); return; }
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = lang;
    utterance.rate = 0.9;
    window.speechSynthesis.speak(utterance);
  }

  const voiceLang = () => (($("voice-options").value || "").startsWith("vi-") ? "vi" : "en");

  function resultCard(container, { tone, title, lines, small }) {
    container.replaceChildren(
      el("h4", { text: title }),
      ...lines.filter(Boolean).map((line) => el("p", { text: line })),
      small ? el("small", { text: small }) : null,
      el("button", { class: "btn", type: "button", style: "margin-top:12px", text: "🔊 Read aloud",
        on: { click: () => speak([title, ...lines.filter(Boolean)].join(". "), "en-US") } }),
    );
    container.dataset.tone = tone;
    container.classList.remove("hidden");
  }

  /* ------------------------------------------------------------------ interaction check */
  const DDI_UI = {
    danger:  { tone: "bad",   title: "Serious interaction possible - do not combine without asking" },
    caution: { tone: "warn",  title: "Be careful - ask your pharmacist" },
    safe:    { tone: "info",  title: "No interaction flagged by the AI" },
    unknown: { tone: "muted", title: "The AI could not tell" },
  };

  async function checkInteraction() {
    const newDrug = $("ddi-input").value.trim();
    if (!state.meds.length) { toast("Add your medicines to the schedule first."); return; }
    if (!newDrug) { toast("Type the name of the new medicine."); $("ddi-input").focus(); return; }
    await withBusy([$("ddi-button")], async () => {
      try {
        const data = await api("/api/check-ddi", { json: { current: state.meds.map((m) => m.name), new_drug: newDrug, lang: voiceLang() } });
        const ui = DDI_UI[data.level] || DDI_UI.unknown;
        resultCard($("ddi-result"), {
          tone: ui.tone, title: ui.title,
          lines: [data.reason, data.recommendation && `What to do: ${data.recommendation}`],
          small: data.disclaimer,
        });
      } catch (err) {
        resultCard($("ddi-result"), { tone: "muted", title: "Could not check", lines: [err.message] });
      }
    });
  }

  /* ------------------------------------------------------------------ package label check */
  const slotNames = (times) => times.map((k) => SLOTS.find((s) => s.key === k)?.label).filter(Boolean).join(", ");

  function describeMatch(match) {
    const m = match.matched;
    const detail = m ? `Your schedule: ${m.name}${m.dose ? " – " + m.dose : ""}${m.times?.length ? " · " + slotNames(m.times) : ""}.` : "";
    switch (match.status) {
      case "match": return { tone: "good", title: "This label matches your schedule", lines: [detail] };
      case "strength_mismatch": return { tone: "bad", title: "Same name but a different strength - do not take it yet", lines: [detail, "Ask your pharmacist before taking this package."] };
      case "possible": return { tone: "warn", title: "Possible match - please check carefully", lines: [detail, "The name is similar but not identical. Compare it with your prescription or ask your pharmacist."] };
      case "no_match": return { tone: "bad", title: "This medicine is not on your schedule", lines: ["Do not take it until you have asked your doctor or pharmacist."] };
      case "no_schedule": return { tone: "muted", title: "Your schedule is empty", lines: ["Add your prescription first so the label can be compared with it."] };
      default: return { tone: "muted", title: "The label could not be read", lines: ["Try again with a closer, sharper photo in good light, with the name facing the camera."] };
    }
  }

  async function checkPackage(file) {
    const form = new FormData();
    form.append("image", file, file.name || "label.jpg");
    form.append("schedule", JSON.stringify(state.meds.map(({ id, name, dose, times, note }) => ({ id, name, dose, times, note }))));
    setStatus("pill-status", "Reading the label...", "info");
    await withBusy([$("pill-cam-toggle"), $("pill-snap")], async () => {
      try {
        const data = await api("/api/scan-pill", { body: form });
        setStatus("pill-status", "", "info");
        const ui = describeMatch(data.match);
        const read = data.label.name ? `Label read as: ${data.label.name}${data.label.strength ? " " + data.label.strength : ""}` : "";
        resultCard($("pill-result"), {
          tone: ui.tone, title: ui.title, lines: [read, ...ui.lines],
          small: "PillGuard AI compares printed text only. It cannot tell pills apart by shape or colour. When in doubt, ask your pharmacist.",
        });
        stopCamera("pill");
      } catch (err) {
        setStatus("pill-status", err.message, "error");
      }
    });
  }

  /* ------------------------------------------------------------------ chat & voice */
  function appendMessage(kind, text, audioB64 = "") {
    const bubble = el("div", { class: `bubble ${kind}` }, text);
    if (audioB64) {
      bubble.append(el("br"), el("button", { type: "button", text: "🔊 Replay", on: { click: () => playAudio(audioB64) } }));
    }
    $("message-list").append(bubble);
    $("chat-window").scrollTop = $("chat-window").scrollHeight;
    return bubble;
  }

  function playAudio(b64) {
    if (!b64) return;
    const audio = new Audio("data:audio/mp3;base64," + b64);
    audio.play().catch(() => toast("Tap Replay to hear the answer."));
  }

  async function sendChat(text) {
    const message = text.trim();
    if (!message) return;
    $("message-input").value = "";
    appendMessage("user", message);
    const typing = appendMessage("assistant typing", "Please wait a moment while I think...");
    await withBusy([$("chat-send"), $("chat-mic")], async () => {
      try {
        const data = await api("/api/chat", { json: { message, history: state.history.slice(-MAX_HISTORY), voice: $("voice-options").value } });
        typing.remove();
        appendMessage("assistant", data.reply, data.audio);
        state.history.push({ role: "user", content: message }, { role: "assistant", content: data.reply });
        state.history = state.history.slice(-MAX_HISTORY * 2);
        playAudio(data.audio);
      } catch (err) {
        typing.remove();
        appendMessage("error", err.message);
      }
    });
  }

  function recordingSupported() {
    return Boolean(navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);
  }

  async function startRecording() {
    if (!recordingSupported()) { toast("Voice input is not supported in this browser. Please type your question."); return; }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mimeType = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg"].find((t) => MediaRecorder.isTypeSupported(t));
      const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
      const chunks = [];
      recorder.addEventListener("dataavailable", (e) => e.data.size && chunks.push(e.data));
      recorder.addEventListener("stop", async () => {
        stream.getTracks().forEach((t) => t.stop());
        if (recorder.discard) return;
        const blob = new Blob(chunks, { type: recorder.mimeType || "audio/webm" });
        setStatus("chat-status", "Listening to your recording...", "info");
        try {
          const data = await api("/api/speech-to-text", { body: blob, headers: { "Content-Type": blob.type } });
          setStatus("chat-status", "", "info");
          if (data.text) await sendChat(data.text);
          else setStatus("chat-status", "I could not hear anything. Please try again.", "error");
        } catch (err) { setStatus("chat-status", err.message, "error"); }
      });
      recorder.start();
      state.recorder = recorder;
      $("chat-mic").textContent = "⏹️";
      $("chat-mic").setAttribute("aria-label", "Stop recording and send");
      setStatus("chat-status", "Recording... press the button again to send.", "info");
    } catch {
      toast("The microphone could not be used. Please allow microphone access or type your question.");
    }
  }

  function stopRecording(discard = false) {
    const recorder = state.recorder;
    if (!recorder) return;
    recorder.discard = discard;
    state.recorder = null;
    if (recorder.state !== "inactive") recorder.stop();
    $("chat-mic").textContent = "🎙️";
    $("chat-mic").setAttribute("aria-label", "Record a voice message");
    if (discard) setStatus("chat-status", "", "info");
  }

  /* ------------------------------------------------------------------ health memo */
  const MEMO_FIELDS = [
    { id: "memo-main-concern", marker: "MAIN CONCERN", label: "🎯 VẤN ĐỀ CHÍNH (MAIN CONCERN):" },
    { id: "memo-symptoms", marker: "SYMPTOMS", label: "🤒 TRIỆU CHỨNG XUẤT HIỆN (SYMPTOMS):" },
    { id: "memo-timing", marker: "THỜI ĐIỂM", label: "⏱️ THỜI ĐIỂM & KÉO DÀI:" },
    { id: "memo-medication", marker: "THUỐC LIÊN QUAN", label: "💊 THUỐC LIÊN QUAN:" },
    { id: "memo-side-effects", marker: "TÁC DỤNG PHỤ", label: "⚠️ TÁC DỤNG PHỤ (NGHI NGỜ):" },
    { id: "memo-what-helped", marker: "MẸO", label: "🧘 MẸO / VIỆC ĐÃ LÀM ĐỂ ĐỠ ĐAU:" },
    { id: "memo-questions", marker: "QUESTIONS FOR DOCTOR", label: "❓ CÂU HỎI CẦN HỎI BÁC SĨ (QUESTIONS FOR DOCTOR):" },
  ];
  const MEMO_RULE = "=".repeat(50);

  /** Serialize the memo form values (keyed by element id) to the .txt format. */
  function buildMemoText(v) {
    const parts = [
      MEMO_RULE, "           NHẬT KÝ SỨC KHỎE (HEALTH MEMO)", MEMO_RULE,
      `📅 Ngày ghi nhận: ${v["memo-date"] || ""}`,
      `🚨 Mức độ nghiêm trọng: ${v["memo-severity"] || ""}`, "",
    ];
    for (const f of MEMO_FIELDS) parts.push(f.label, v[f.id] || "", "");
    parts.push("-".repeat(50), "⚠️ CẢNH BÁO: Memo này chỉ ghi nhận thông tin bệnh nhân",
      "trình bày, KHÔNG PHẢI LÀ CHẨN ĐOÁN Y KHOA.", MEMO_RULE);
    return parts.join("\n");
  }

  /** Parse a saved memo (also files written by the first version of the app) back into form values. */
  function parseMemoText(text) {
    const out = {};
    let current = null;
    let buffer = [];
    const flush = () => { if (current) out[current] = buffer.join("\n").trim(); buffer = []; };
    for (const line of String(text).replace(/\r\n/g, "\n").split("\n")) {
      const date = line.match(/^📅[^:]*:\s*(.*)$/);
      const severity = line.match(/^🚨[^:]*:\s*(.*)$/);
      if (date) { flush(); current = null; out["memo-date"] = date[1].trim(); continue; }
      if (severity) { flush(); current = null; out["memo-severity"] = severity[1].trim(); continue; }
      const header = line.trim().endsWith(":") && MEMO_FIELDS.find((f) => line.includes(f.marker));
      if (header) { flush(); current = header.id; continue; }
      if (/^(-{3,}|={3,})/.test(line)) { flush(); current = null; continue; }
      if (current) buffer.push(line);
    }
    flush();
    return out;
  }

  const MEMO_FORM_IDS = ["memo-date", "memo-severity", ...MEMO_FIELDS.map((f) => f.id)];

  function fillMemoForm(values) {
    for (const id of MEMO_FORM_IDS) $(id).value = values[id] || "";
  }

  function readMemoForm() {
    return Object.fromEntries(MEMO_FORM_IDS.map((id) => [id, $(id).value.trim()]));
  }

  const clean = (v) => (!v || /^(not mentioned|không đề cập)$/i.test(v.trim()) ? "" : v);

  async function createMemoFromChat() {
    const conversation = state.history.map((t) => `${t.role === "user" ? "User" : "Assistant"}: ${t.content}`).join("\n");
    if (!conversation) { toast("Chat with the assistant first, then save the health log."); return; }
    setStatus("chat-status", "Creating your health log...", "info");
    try {
      const { memo } = await api("/api/generate-memo", { json: { conversation } });
      const today = new Date().toLocaleDateString("vi-VN");
      fillMemoForm({
        "memo-date": clean(memo.date) || today,
        "memo-severity": clean(memo.severity),
        "memo-main-concern": clean(memo.main_concern),
        "memo-symptoms": clean(memo.symptoms),
        "memo-timing": clean(memo.timing_duration),
        "memo-medication": clean(memo.medication_mentioned),
        "memo-side-effects": clean(memo.side_effects),
        "memo-what-helped": clean(memo.what_helped),
        "memo-questions": clean(memo.questions_for_doctor),
      });
      setStatus("chat-status", "", "info");
      openModal("memo-modal");
    } catch (err) { setStatus("chat-status", err.message, "error"); }
  }

  function saveMemoFile() {
    const values = readMemoForm();
    const date = values["memo-date"] || localISODate();
    const safeDate = date.replace(/[/\\?%*:|"<> ]/g, "-");
    const concern = (values["memo-main-concern"] || "General").replace(/[^a-zA-Z0-9]/g, "_").slice(0, 20).replace(/^_+|_+$/g, "") || "General";
    const counterKey = `pillguard.memo.${safeDate}`;
    const count = (parseInt(store.get(counterKey, 0), 10) || 0) + 1;
    store.set(counterKey, count);
    const blob = new Blob([buildMemoText(values)], { type: "text/plain;charset=utf-8" });
    const link = el("a", { href: URL.createObjectURL(blob), download: `Memo_${safeDate}_(${count})_${concern}.txt` });
    document.body.append(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(link.href);
    closeModal("memo-modal");
  }

  function loadMemoFromFile(file) {
    const reader = new FileReader();
    reader.onload = () => {
      const values = parseMemoText(String(reader.result));
      if (!Object.keys(values).length) { toast("That file does not look like a PillGuard health log."); return; }
      fillMemoForm(values);
      openModal("memo-modal");
    };
    reader.onerror = () => toast("The file could not be read.");
    reader.readAsText(file, "UTF-8");
  }

  /* ------------------------------------------------------------------ wiring */
  const handlers = {
    "camera-toggle": (btn) => toggleCamera(btn.dataset.target),
    "snap": async (btn) => {
      try {
        const blob = await snapPhoto(btn.dataset.target);
        const file = new File([blob], `${btn.dataset.target}-photo.jpg`, { type: "image/jpeg" });
        await (btn.dataset.target === "rx" ? scanPrescription(file) : checkPackage(file));
      } catch (err) { toast(err.message); }
    },
    "review-scan": () => state.pendingScan && openVerifyModal(state.pendingScan, { mode: "scan" }),
    "verify-add-row": () => { const row = buildVerifyRow(); $("verify-rows").append(row); row.querySelector(".v-name").focus(); },
    "verify-cancel": () => closeModal("verify-modal"),
    "verify-confirm": confirmVerify,
    "edit-schedule": () => openVerifyModal([], { mode: "edit" }),
    "clear-schedule": clearSchedule,
    "calendar-add": addToGoogleCalendar,
    "calendar-open": () => window.open("https://calendar.google.com", "_blank", "noopener"),
    "ddi-check": checkInteraction,
    "chat-send": () => sendChat($("message-input").value),
    "chat-mic": () => (state.recorder ? stopRecording(false) : startRecording()),
    "memo-create": createMemoFromChat,
    "memo-close": () => closeModal("memo-modal"),
    "memo-save": saveMemoFile,
  };

  function init() {
    document.addEventListener("click", (event) => {
      const target = event.target.closest("[data-nav],[data-action]");
      if (!target || target.disabled) return;
      if (target.dataset.nav) navTo(target.dataset.nav);
      else if (handlers[target.dataset.action]) handlers[target.dataset.action](target, event);
    });

    // Labels styled as buttons must work from the keyboard too.
    document.querySelectorAll("label.btn[tabindex]").forEach((label) =>
      label.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); label.click(); } }));

    const onFile = (inputId, fn) => $(inputId).addEventListener("change", (e) => {
      const file = e.target.files && e.target.files[0];
      e.target.value = "";                                   // allow choosing the same file again
      if (file) fn(file);
    });
    onFile("rx-file", scanPrescription);
    onFile("pill-file", checkPackage);
    onFile("memo-file", loadMemoFromFile);

    $("message-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); sendChat($("message-input").value); }
    });
    $("ddi-input").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); checkInteraction(); } });

    const savedVoice = store.get(KEYS.voice, "");
    if (savedVoice && [...$("voice-options").options].some((o) => o.value === savedVoice)) $("voice-options").value = savedVoice;
    $("voice-options").addEventListener("change", () => store.set(KEYS.voice, $("voice-options").value));
    for (const slot of SLOTS) $(`cal-time-${slot.key}`).addEventListener("change", readReminderSettings);
    $("cal-days").addEventListener("change", readReminderSettings);

    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      for (const id of ["verify-modal", "memo-modal"]) if (!$(id).classList.contains("hidden")) closeModal(id);
    });
    window.addEventListener("pagehide", () => { stopAllCameras(); stopRecording(true); });

    pruneTaken();
    renderReminderSettings();
  }

  // Test hooks (pure functions and state); harmless in production.
  window.PillGuard = {
    buildCalendarEvents, pushCalendarEvents, localISODate, doseProgress, takenKey,
    buildMemoText, parseMemoText, sanitizeMeds, addMinutes, describeMatch, navTo, state,
  };

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
