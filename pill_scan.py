"""Medicine-package label check.

The vision model is used ONLY to read the printed text on a package or blister pack.
Deciding whether that text matches the user's schedule is done here, deterministically,
with string similarity - never by asking the model to judge or to recognise a pill by its
shape or colour.
"""
from __future__ import annotations

import json
import re
import unicodedata
from difflib import SequenceMatcher

import common
from ocr_engine import _extract_json, prepare_image

MATCH_THRESHOLD = 0.85
POSSIBLE_THRESHOLD = 0.60
MAX_SCHEDULE_ITEMS = 60

LABEL_PROMPT = """\
You are reading the PRINTED TEXT on a photo of a medicine package or blister pack.
Do NOT identify a medicine by the shape, colour or imprint of a pill, and do NOT guess.
Copy only what is printed and legible. Return one valid JSON object and nothing else:
{
  "name": "brand or generic name exactly as printed, empty string if unreadable",
  "strength": "strength as printed, e.g. 500 mg; empty string if not printed",
  "legible": true
}
Set "legible" to false if the name cannot be read with confidence.
"""

_STRENGTH_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(mg|mcg|µg|μg|g|ml|iu|ui|%)", re.I)


# --------------------------------------------------------------------------- text helpers
def _fold(text: str) -> str:
    """Lower-case and strip diacritics (Vietnamese letters included)."""
    text = unicodedata.normalize("NFD", (text or "").lower().replace("đ", "d"))
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn")


def _strengths(*texts: str) -> set[tuple[float, str]]:
    """Extract (value, unit) pairs, converting grams to milligrams for comparison."""
    found = set()
    for text in texts:
        for value, unit in _STRENGTH_RE.findall(text or ""):
            number = float(value.replace(",", "."))
            unit = unit.lower().replace("µ", "mc").replace("μ", "mc")
            if unit == "g":
                number, unit = number * 1000, "mg"
            if unit == "ui":
                unit = "iu"
            found.add((round(number, 4), unit))
    return found


def _base_name(text: str) -> str:
    """Name with strengths, bracketed text and punctuation removed."""
    text = re.sub(r"\([^)]*\)", " ", text or "")
    text = _STRENGTH_RE.sub(" ", text)
    text = re.sub(r"[^0-9a-z\s]", " ", _fold(text))
    return re.sub(r"\s+", " ", text).strip()


def name_similarity(a: str, b: str) -> float:
    a, b = _base_name(a), _base_name(b)
    if not a or not b:
        return 0.0
    ratio = SequenceMatcher(None, a, b).ratio()
    ta, tb = set(a.split()), set(b.split())
    shorter, longer = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if shorter and shorter <= longer:  # every word of the shorter name appears in the longer one
        ratio = max(ratio, 0.95)
    return ratio


# --------------------------------------------------------------------------- label reading
def parse_label(text: str) -> dict:
    try:
        data = _extract_json(text)
    except (json.JSONDecodeError, ValueError, TypeError) as exc:
        raise common.AIServiceError("The AI answer could not be understood. Please try another photo.") from exc
    if not isinstance(data, dict):
        raise common.AIServiceError("The AI answer had an unexpected format.")
    name = common.clean_text(data.get("name"), 120)
    strength = common.clean_text(data.get("strength"), 60)
    legible = data.get("legible") is not False and bool(name)
    return {"name": name, "strength": strength, "legible": legible}


def read_label(data: bytes) -> dict:
    image_b64 = prepare_image(data)
    client = common.get_client()
    try:
        response = client.chat.completions.create(
            model=common.VISION_MODEL,
            temperature=0,
            max_tokens=300,
            response_format={"type": "json_object"},
            messages=[{
                "role": "user",
                "content": [
                    {"type": "text", "text": LABEL_PROMPT},
                    {"type": "image_url",
                     "image_url": {"url": f"data:image/jpeg;base64,{image_b64}", "detail": "high"}},
                ],
            }],
        )
        content = response.choices[0].message.content or ""
    except common.PillGuardError:
        raise
    except Exception as exc:
        common.log.warning("Label request failed: %s", type(exc).__name__)
        raise common.AIServiceError("The AI service could not read the label. Please try again.") from exc
    return parse_label(content)


# --------------------------------------------------------------------------- matching
def parse_schedule(raw) -> list[dict]:
    """Validate the schedule sent by the browser (JSON string or list)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else []
        except json.JSONDecodeError as exc:
            raise common.BadRequest("The schedule is not valid JSON.") from exc
    if not isinstance(raw, list):
        raise common.BadRequest("The schedule must be a list.")
    items = []
    for entry in raw[:MAX_SCHEDULE_ITEMS]:
        if not isinstance(entry, dict):
            continue
        name = common.clean_text(entry.get("name"), 120)
        if not name:
            continue
        items.append({
            "id": common.clean_text(entry.get("id"), 40),
            "name": name,
            "dose": common.clean_text(entry.get("dose"), 80),
            "times": common.normalize_slots(entry.get("times")),
            "note": common.clean_text(entry.get("note"), 200),
        })
    return items


def match_schedule(label: dict, schedule: list[dict]) -> dict:
    """Compare a read label with the schedule.

    ``status`` is one of: ``unreadable``, ``no_schedule``, ``match``, ``strength_mismatch``,
    ``possible``, ``no_match``.
    """
    if not label.get("legible") or not label.get("name"):
        return {"status": "unreadable", "score": 0.0, "matched": None, "candidates": []}
    if not schedule:
        return {"status": "no_schedule", "score": 0.0, "matched": None, "candidates": []}

    label_text = f"{label['name']} {label.get('strength', '')}"
    scored = sorted(
        ((name_similarity(label["name"], item["name"]), item) for item in schedule),
        key=lambda pair: pair[0],
        reverse=True,
    )
    candidates = [
        {"name": item["name"], "score": round(score, 2)} for score, item in scored[:3] if score >= POSSIBLE_THRESHOLD
    ]
    best_score, best = scored[0]

    if best_score < POSSIBLE_THRESHOLD:
        return {"status": "no_match", "score": round(best_score, 2), "matched": None, "candidates": candidates}

    label_strengths = _strengths(label_text)
    item_strengths = _strengths(best["name"], best["dose"])
    mismatch = bool(label_strengths and item_strengths and not (label_strengths & item_strengths))

    if best_score >= MATCH_THRESHOLD:
        status = "strength_mismatch" if mismatch else "match"
    else:
        status = "possible"
    return {"status": status, "score": round(best_score, 2), "matched": best, "candidates": candidates}
