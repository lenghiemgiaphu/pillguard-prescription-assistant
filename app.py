"""PillGuard AI - Flask application (routes, validation, error handling)."""
from __future__ import annotations

import base64
import logging
import os
from functools import wraps

from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

import common
import ocr_engine
import openai_ai
import pill_scan
import worker

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))

# Public OAuth client ID (not a secret). Override with your own via GOOGLE_CLIENT_ID.
DEFAULT_GOOGLE_CLIENT_ID = "299054550160-lg50bdpaab1k4ch0ptpot7pl5eg4m14g.apps.googleusercontent.com"

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = int(os.getenv("MAX_UPLOAD_MB", "10")) * 1024 * 1024
app.json.ensure_ascii = False
# Behind a reverse proxy (Render sets RENDER=true) the real client address is in X-Forwarded-For.
# Without this, every visitor would share the proxy's address and therefore one rate-limit bucket.
if os.getenv("TRUST_PROXY", "1" if os.getenv("RENDER") else "0") == "1":
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

limiter = common.RateLimiter(limit=int(os.getenv("RATE_LIMIT_PER_MIN", "20")), window_seconds=60)

if not common.openai_configured():
    app.logger.warning("OPENAI_API_KEY is not set: AI features will return HTTP 503 until it is configured.")


# --------------------------------------------------------------------------- helpers
def error_response(message: str, status: int, **extra):
    response = jsonify({"success": False, "error": message, **extra})
    response.status_code = status
    return response


def rate_limited(view):
    """Apply the per-client rate limit to routes that spend OpenAI quota."""

    @wraps(view)
    def wrapper(*args, **kwargs):
        allowed, retry_after = limiter.allow(request.remote_addr or "unknown")
        if not allowed:
            response = error_response("Too many requests. Please wait a moment and try again.", 429)
            response.headers["Retry-After"] = str(retry_after)
            return response
        return view(*args, **kwargs)

    return wrapper


def uploaded_image_bytes() -> bytes:
    file = request.files.get("image") or request.files.get("file")
    if file is None:
        raise common.BadRequest('No image was uploaded (expected a form field named "image").')
    return file.read()


# --------------------------------------------------------------------------- pages
@app.route("/")
def index():
    return render_template("index.html", google_client_id=os.getenv("GOOGLE_CLIENT_ID", DEFAULT_GOOGLE_CLIENT_ID))


@app.route("/healthz")
def healthz():
    return jsonify({"status": "ok", "openai_configured": common.openai_configured()})


# --------------------------------------------------------------------------- prescription OCR
@app.route("/api/ocr", methods=["POST"])
@rate_limited
def api_ocr():
    result = ocr_engine.read_prescription(uploaded_image_bytes())
    return jsonify({"success": True, **result})


# --------------------------------------------------------------------------- package label check
@app.route("/api/scan-pill", methods=["POST"])
@rate_limited
def api_scan_pill():
    schedule = pill_scan.parse_schedule(request.form.get("schedule", "[]"))
    label = pill_scan.read_label(uploaded_image_bytes())
    match = pill_scan.match_schedule(label, schedule)
    return jsonify({"success": True, "label": label, "match": match})


# --------------------------------------------------------------------------- interaction screening
def _as_list(value) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value]
    if isinstance(value, str):
        return [part.strip() for part in value.replace("\n", ",").split(",") if part.strip()]
    return []


@app.route("/api/check-ddi", methods=["POST"])
@rate_limited
def api_check_ddi():
    data = request.get_json(silent=True) or {}
    current = _as_list(data.get("current", data.get("old_drugs")))
    new_drug = data.get("new_drug", data.get("new_drugs", ""))
    result = openai_ai.check_drug_interaction(current, str(new_drug or ""), data.get("lang", "en"))
    return jsonify({"success": True, **result})


# --------------------------------------------------------------------------- voice assistant
@app.route("/api/speech-to-text", methods=["POST"])
@rate_limited
def api_speech_to_text():
    text = worker.speech_to_text(request.get_data(), request.content_type)
    return jsonify({"success": True, "text": text})


@app.route("/api/chat", methods=["POST"])
@rate_limited
def api_chat():
    data = request.get_json(silent=True) or {}
    reply = worker.chat_reply(data.get("message", ""), data.get("history"))
    audio = worker.text_to_speech(reply, data.get("voice", worker.DEFAULT_VOICE))
    return jsonify({
        "success": True,
        "reply": reply,
        "audio": base64.b64encode(audio).decode("ascii") if audio else "",
    })


@app.route("/api/generate-memo", methods=["POST"])
@rate_limited
def api_generate_memo():
    data = request.get_json(silent=True) or {}
    memo = worker.generate_health_memo(data.get("conversation", ""))
    return jsonify({"success": True, "memo": memo})


# --------------------------------------------------------------------------- errors & headers
@app.errorhandler(common.PillGuardError)
def handle_app_error(exc):
    return error_response(str(exc), exc.status_code)


@app.errorhandler(HTTPException)
def handle_http_error(exc):
    if exc.code == 413:
        return error_response("The upload is too large (limit %d MB)." % (app.config["MAX_CONTENT_LENGTH"] // 1048576), 413)
    if request.path.startswith("/api/"):
        return error_response(exc.name, exc.code or 500)
    return exc


@app.errorhandler(Exception)
def handle_unexpected_error(exc):
    app.logger.exception("Unhandled error on %s", request.path)  # details stay in the server log
    return error_response("Something went wrong on the server. Please try again.", 500)


@app.after_request
def set_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(self), geolocation=()")
    if request.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


if __name__ == "__main__":
    app.run(
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "5000")),
        debug=os.getenv("FLASK_DEBUG") == "1",
    )
