"""Prescription OCR: image preparation, vision-model call and defensive parsing."""
from __future__ import annotations

import base64
import io
import json
import re

from PIL import Image, ImageOps, UnidentifiedImageError

import common

MAX_SIDE = 2048          # longest image side sent to the model
MAX_MEDICATIONS = 40

OCR_PROMPT = """\
Task: pure text extraction (OCR) from a photo of a medical prescription, for personal record keeping.
This is NOT medical advice and NOT a diagnosis. Never invent, correct or guess text that you cannot read.

Step 1 - copy every visible line of text, top to bottom, verbatim into "raw_text_extracted"
(printed and handwritten, drug names, quantities, symbols such as S1, T1, u30p SA).

Step 2 - using ONLY the text from step 1, list the medicines. Ignore patient details, doctor name and letterhead.
Dose and timing instructions usually appear on the line(s) below the drug name.

Return one valid JSON object and nothing else, with exactly this shape:
{
  "raw_text_extracted": "all text that was readable",
  "medications": [
    {
      "name": "drug name and strength exactly as written",
      "dose": "amount per intake, e.g. 1 tablet / 2 viên (may be more than one tablet); empty string if not written",
      "times": ["morning", "noon", "afternoon", "evening"],
      "note": "extra instructions such as after meals, every other day; empty string if none",
      "uncertain": false
    }
  ]
}
Rules:
- "times" may only contain the values morning (sáng), noon (trưa), afternoon (chiều), evening (tối). Use [] if no time of day is written.
- Set "uncertain" to true whenever any part of that medicine (name, dose or time) is hard to read or you are not sure.
- If you cannot find any medicine, return an empty "medications" list.
"""


# --------------------------------------------------------------------------- image handling
def prepare_image(data: bytes) -> str:
    """Validate an upload and return a base64-encoded RGB JPEG (max side ``MAX_SIDE``)."""
    if not data:
        raise common.BadRequest("The uploaded image is empty.")
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise common.BadRequest("The uploaded file is not a readable image.") from exc

    image = ImageOps.exif_transpose(image)
    has_alpha = image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info)
    if has_alpha:  # flatten transparency onto white instead of failing
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        image = background
    else:
        image = image.convert("RGB")

    image.thumbnail((MAX_SIDE, MAX_SIDE))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=90)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


# --------------------------------------------------------------------------- parsing
def _extract_json(text: str):
    text = (text or "").strip()
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S | re.I)
    if fenced:
        text = fenced.group(1)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}|\[.*\]", text, re.S)
        if match:
            return json.loads(match.group(0))
        raise


def normalize_drug(item) -> dict | None:
    """Turn one model-produced record into the API shape; ``None`` if it has no name."""
    if not isinstance(item, dict):
        return None
    name = common.clean_text(item.get("name") or item.get("medication"), 120)
    if not name:
        return None
    dose = common.clean_text(item.get("dose") or item.get("dosage"), 80)
    times = common.normalize_slots(item.get("times", item.get("time", item.get("frequency"))))
    note = common.clean_text(item.get("note") or item.get("instructions"), 200)
    uncertain = item.get("uncertain") is True or str(item.get("uncertain")).lower() == "true"
    return {
        "name": name,
        "dose": dose,
        "times": times,
        "note": note,
        # Flag anything the model was unsure about or that is incomplete. Missing values are
        # NOT filled in with defaults: the user must supply them in the verification step.
        "needs_review": bool(uncertain or not dose or not times),
    }


def parse_ocr_response(text: str) -> dict:
    """Parse the model output into ``{"raw_text": str, "drugs": [..]}``."""
    try:
        data = _extract_json(text)
    except (json.JSONDecodeError, ValueError, TypeError) as exc:
        raise common.AIServiceError(
            "The AI answer could not be understood. Please retake the photo or add the medicines by hand."
        ) from exc

    if isinstance(data, list):
        items, raw_text = data, ""
    elif isinstance(data, dict):
        items = data.get("medications") or data.get("drugs") or []
        raw_text = data.get("raw_text_extracted") or data.get("raw_text") or ""
    else:
        raise common.AIServiceError("The AI answer had an unexpected format.")

    if not isinstance(items, list):
        items = []
    drugs = [d for d in (normalize_drug(i) for i in items[:MAX_MEDICATIONS]) if d]
    return {"raw_text": common.clean_text(raw_text, 6000), "drugs": drugs}


# --------------------------------------------------------------------------- main entry point
def read_prescription(data: bytes) -> dict:
    """Run OCR on raw image bytes. Raises ``PillGuardError`` subclasses on failure."""
    image_b64 = prepare_image(data)
    client = common.get_client()
    try:
        response = client.chat.completions.create(
            model=common.VISION_MODEL,
            temperature=0,
            max_tokens=2500,
            response_format={"type": "json_object"},
            messages=[{
                "role": "user",
                "content": [
                    {"type": "text", "text": OCR_PROMPT},
                    {"type": "image_url",
                     "image_url": {"url": f"data:image/jpeg;base64,{image_b64}", "detail": "high"}},
                ],
            }],
        )
        content = response.choices[0].message.content or ""
    except common.PillGuardError:
        raise
    except Exception as exc:  # network, quota, model errors ...
        common.log.warning("OCR request failed: %s", type(exc).__name__)
        raise common.AIServiceError("The AI service could not read the image. Please try again.") from exc
    return parse_ocr_response(content)
