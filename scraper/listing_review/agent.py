"""
The listing review agent: one tool-using LLM loop per listing.

The model gets the listing, the deterministic signals and three read-only tools
(comparables, price history, possible duplicates). It decides which tools it
needs, then must finish with `submit_review`. The loop is bounded; if the model
hasn't submitted after `max_steps`, a final call forces `submit_review`.
Everything it returns is validated in code (see schema.validate_review).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol

from .schema import REASONS, SUBMIT_TOOL, ReviewResult, validate_review
from .signals import listing_text

DEFAULT_MODEL = "claude-haiku-5-5"

SYSTEM_PROMPT = f"""You review Colombian real-estate listings that a price-scoring system ranked among the best deals in their city.
High scores attract data errors: a terrace counted as built area, a missing zero in the price, a rental posted as a sale, a project's "desde" price, coordinates in the wrong place, the same flat posted twice.
Your job: decide if this listing's data can be trusted for price comparison.

How to work:
- Read the listing (Spanish) and the deterministic signals. Signals are computed facts; trust them.
- Use the tools only when they help you decide: comparables to judge if the price/m2 is plausible, price history for sudden changes, possible duplicates when the signal says so.
- Finish by calling submit_review exactly once.

Verdicts:
- ok: nothing clearly wrong. Being cheap is not an error by itself; real bargains exist.
- suspect: something is off and a human should look.
- exclude: the data is clearly wrong or the listing is not a sale, so the score is meaningless.

Rules:
- Evidence: quote the listing text verbatim (max ~200 characters) and set evidence_source to listing_text. If your evidence is a signal or a tool result, say which in evidence and set evidence_source accordingly. Never invent quotes.
- suggested_changes only for area problems, in m2, and only when the text states the correct number (for example "area construida 85 m2, terraza 60 m2" while area_built_m2 is 145 -> area_built_m2: 85).
- explanation: one or two plain English sentences for the site owner.
- Reasons: {", ".join(f"{k} ({v})" for k, v in REASONS.items())}
"""

TOOLS = [
    {
        "name": "get_comparables",
        "description": "Similar active listings (same city and type, area within 30%, same barrio first) with price/m2.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "get_price_history",
        "description": "Recorded asking-price changes for this listing, newest first.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "find_possible_duplicates",
        "description": "Active listings with near-identical area and price within ~300 m or the same conjunto.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    SUBMIT_TOOL,
]

_HIDDEN_FIELDS = {"id", "source_fingerprint", "url"}


class Backend(Protocol):
    def comparables(self) -> list[dict[str, Any]]: ...
    def price_history(self) -> list[dict[str, Any]]: ...
    def possible_duplicates(self) -> list[dict[str, Any]]: ...


@dataclass
class AgentRun:
    result: ReviewResult
    usage: dict[str, int] = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0})
    tool_calls: list[str] = field(default_factory=list)
    forced_submit: bool = False


def build_prompt(listing: dict[str, Any], signals: dict[str, Any], city_median_ppm2: Optional[float]) -> str:
    facts = {k: v for k, v in listing.items() if v not in (None, "", []) and k not in _HIDDEN_FIELDS}
    return (
        "Listing:\n" + json.dumps(facts, ensure_ascii=False, default=str, indent=1)
        + "\n\nDeterministic signals:\n" + json.dumps(signals, ensure_ascii=False, indent=1)
        + f"\n\nCity median price/m2 for this property type: {round(city_median_ppm2) if city_median_ppm2 else 'unknown'} COP"
    )


def _block_to_dict(block: Any) -> dict[str, Any]:
    """Convert a response block for the next request WITHOUT dropping fields.

    Thinking blocks must be sent back exactly as received (text and signature),
    or the API rejects the next turn. SDK objects are dumped whole."""
    if isinstance(block, dict):
        return block
    if hasattr(block, "model_dump"):
        return block.model_dump(exclude_none=True)
    return {k: v for k, v in vars(block).items() if v is not None}


def review_listing(
    client: Any,
    listing: dict[str, Any],
    signals: dict[str, Any],
    backend: Backend,
    *,
    city_median_ppm2: Optional[float] = None,
    model: str = DEFAULT_MODEL,
    max_steps: int = 5,
) -> AgentRun:
    tools: dict[str, Callable[[], Any]] = {
        "get_comparables": backend.comparables,
        "get_price_history": backend.price_history,
        "find_possible_duplicates": backend.possible_duplicates,
    }
    text = listing_text(listing)
    run = AgentRun(result=ReviewResult("suspect", "other", "", "tool", "no decision"))
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": build_prompt(listing, signals, city_median_ppm2)}
    ]

    def call(**extra: Any):
        resp = client.messages.create(
            model=model, max_tokens=1024, system=SYSTEM_PROMPT, tools=TOOLS,
            messages=messages, **extra,
        )
        run.usage["input_tokens"] += getattr(resp.usage, "input_tokens", 0) or 0
        run.usage["output_tokens"] += getattr(resp.usage, "output_tokens", 0) or 0
        return [_block_to_dict(b) for b in resp.content]

    for _ in range(max_steps):
        content = call()
        uses = [b for b in content if b.get("type") == "tool_use"]
        for b in uses:
            if b["name"] == "submit_review":
                run.result = validate_review(b.get("input") or {}, text, signals)
                return run
        messages.append({"role": "assistant", "content": content})
        if not uses:
            messages.append({"role": "user", "content": "Call submit_review now."})
            continue
        results = []
        for b in uses:
            run.tool_calls.append(b["name"])
            fn = tools.get(b["name"])
            payload = fn() if fn else {"error": f"unknown tool {b['name']}"}
            results.append({
                "type": "tool_result",
                "tool_use_id": b["id"],
                "content": json.dumps(payload, ensure_ascii=False, default=str)[:6000],
            })
        messages.append({"role": "user", "content": results})

    run.forced_submit = True
    if messages[-1]["role"] == "assistant":
        messages.append({"role": "user", "content": "Call submit_review now."})
    try:
        content = call(tool_choice={"type": "tool", "name": "submit_review"})
    except Exception as exc:
        # Forcing a specific tool isn't allowed while the model is thinking;
        # fall back to asking for it.
        if "tool_choice" not in str(exc) and "thinking" not in str(exc):
            raise
        content = call()
    for b in content:
        if b.get("type") == "tool_use" and b["name"] == "submit_review":
            run.result = validate_review(b.get("input") or {}, text, signals)
            run.result.validation_notes.append("submit forced after step limit")
            return run
    run.result.validation_notes.append("model never submitted a review")
    return run
