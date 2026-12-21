"""
Output contract for the listing review agent, and the checks that keep it honest.

The model must answer through the `submit_review` tool, whose input schema is
below. Its answer is then validated in code before anything is stored:

- the reason must come from a fixed list;
- an evidence quote marked as coming from the listing text must really appear
  in that text (after normalising case, accents and whitespace);
- `exclude` needs verifiable support: a quote found in the listing, or a
  deterministic signal of the matching kind. Otherwise it is downgraded to
  `suspect` (a human still sees it);
- corrections are only accepted for area fields, with sane numbers, and only
  for area reasons.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

VERDICTS = ("ok", "suspect", "exclude")

REASONS = {
    "none": "Nothing wrong found.",
    "price_error": "Price looks wrong: missing or extra zeros, price per m2 entered as the price, or similar.",
    "not_for_sale": "Not a sale: rental, already sold, or only for exchange (permuta).",
    "project_from_price": "New project with a 'desde' / starting price, not the price of this unit.",
    "area_includes_terrace": "Built or total area includes a terrace, balcony or patio.",
    "area_error": "Other area problem: lot area on an apartment, typo, units mixed up.",
    "wrong_location": "Coordinates or barrio do not match the address or description.",
    "wrong_property_type": "Listed as the wrong type (for example a lot listed as a house).",
    "duplicate": "Same property already listed (other agency or re-post).",
    "other": "Something else that makes the score unreliable. Explain.",
}

EVIDENCE_SOURCES = ("listing_text", "signals", "tool")

CORRECTABLE_FIELDS = ("area_m2", "area_built_m2", "area_private_m2")
AREA_REASONS = ("area_includes_terrace", "area_error")

# Which deterministic signal can back an `exclude` that has no text quote.
SIGNAL_SUPPORT = {
    "price_error": ("extreme_low_price",),
    "wrong_location": ("location_far_from_barrio", "placeholder_coordinates"),
    "area_includes_terrace": ("terrace_heavy_flag", "terrace_large_share"),
    "area_error": ("area_mismatch_flag",),
    "duplicate": ("possible_duplicate",),
}

SUBMIT_TOOL = {
    "name": "submit_review",
    "description": (
        "Submit your final review of this listing. Call exactly once, at the end."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "verdict": {
                "type": "string",
                "enum": list(VERDICTS),
                "description": "ok = looks fine; suspect = a human should look; exclude = clearly wrong data, hide from deals.",
            },
            "reason": {"type": "string", "enum": list(REASONS)},
            "evidence": {
                "type": "string",
                "description": "Short verbatim quote (max ~200 chars) that proves the problem. Empty for ok.",
            },
            "evidence_source": {"type": "string", "enum": list(EVIDENCE_SOURCES)},
            "explanation": {
                "type": "string",
                "description": "One or two sentences in English for the site owner.",
            },
            "suggested_changes": {
                "type": "object",
                "description": "Only for area problems: corrected values in m2.",
                "properties": {f: {"type": "number"} for f in CORRECTABLE_FIELDS},
                "additionalProperties": False,
            },
        },
        "required": ["verdict", "reason", "evidence", "evidence_source", "explanation"],
        "additionalProperties": False,
    },
}


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower().replace("²", "2")
    return re.sub(r"\s+", " ", text).strip()


def quote_in_text(quote: str, text: str) -> bool:
    q = normalize(quote).strip(" .,;:\"'…")
    return len(q) >= 4 and q in normalize(text)


@dataclass
class ReviewResult:
    verdict: str
    reason: str
    evidence: str
    evidence_source: str
    explanation: str
    suggested_changes: dict[str, float] = field(default_factory=dict)
    validation_notes: list[str] = field(default_factory=list)

    @property
    def needs_human(self) -> bool:
        return self.verdict in ("suspect", "exclude")


def validate_review(
    raw: dict[str, Any], listing_text: str, signals: dict[str, Any]
) -> ReviewResult:
    """Turn the model's tool input into a ReviewResult we are willing to store."""
    notes: list[str] = []
    verdict = raw.get("verdict") if raw.get("verdict") in VERDICTS else "suspect"
    if verdict != raw.get("verdict"):
        notes.append(f"invalid verdict {raw.get('verdict')!r}")
    reason = raw.get("reason") if raw.get("reason") in REASONS else "other"
    if reason != raw.get("reason"):
        notes.append(f"invalid reason {raw.get('reason')!r}")
    source = raw.get("evidence_source") if raw.get("evidence_source") in EVIDENCE_SOURCES else "tool"
    evidence = str(raw.get("evidence") or "").strip()[:300]
    explanation = str(raw.get("explanation") or "").strip()[:600]

    if verdict == "ok":
        return ReviewResult("ok", "none", "", "listing_text", explanation, {}, notes)
    if reason == "none":
        reason = "other"
        notes.append("non-ok verdict with reason none")

    quote_ok = source == "listing_text" and quote_in_text(evidence, listing_text)
    if source == "listing_text" and evidence and not quote_ok:
        notes.append("evidence quote not found in listing text")

    fired = {k for k, v in signals.items() if v is True}
    signal_ok = bool(fired & set(SIGNAL_SUPPORT.get(reason, ())))

    if verdict == "exclude" and not (quote_ok or signal_ok):
        verdict = "suspect"
        notes.append("downgraded exclude -> suspect: no verifiable evidence")

    changes: dict[str, float] = {}
    for key, value in (raw.get("suggested_changes") or {}).items():
        if key not in CORRECTABLE_FIELDS:
            notes.append(f"dropped correction for {key}")
            continue
        if reason not in AREA_REASONS:
            notes.append("dropped correction: reason is not an area problem")
            continue
        try:
            v = float(value)
        except (TypeError, ValueError):
            notes.append(f"dropped non-numeric correction for {key}")
            continue
        if not 10 <= v <= 5000:
            notes.append(f"dropped out-of-range correction {key}={v}")
            continue
        changes[key] = round(v, 2)

    return ReviewResult(verdict, reason, evidence, source, explanation, changes, notes)
