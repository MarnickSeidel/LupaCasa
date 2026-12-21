from fakes import FakeClient, StaticBackend, text, tool_use

from listing_review.agent import review_listing

LISTING = dict(id="00000000-0000-0000-0000-000000000001", external_id="1", city="Pereira",
               title="Apartamento con terraza", description="Área construida 85 m2, terraza 60 m2",
               area_m2=145, area_built_m2=145, price_cop=300_000_000, price_per_m2=2_068_966)
SUBMIT = {"verdict": "exclude", "reason": "area_includes_terrace",
          "evidence": "Área construida 85 m2, terraza 60 m2", "evidence_source": "listing_text",
          "explanation": "Built area includes the terrace.", "suggested_changes": {"area_built_m2": 85}}


def test_tool_then_submit():
    client = FakeClient([tool_use("get_comparables")], [tool_use("submit_review", SUBMIT)])
    backend = StaticBackend(comparables=[{"price_per_m2": 4_000_000}])
    run = review_listing(client, LISTING, {}, backend)
    assert run.result.verdict == "exclude"
    assert run.result.suggested_changes == {"area_built_m2": 85.0}
    assert run.tool_calls == ["get_comparables"] and backend.calls == ["comparables"]
    assert run.usage == {"input_tokens": 200, "output_tokens": 40}
    # the tool result was sent back to the model
    last = client.requests[1]["messages"][-1]["content"][0]
    assert last["type"] == "tool_result" and "4000000" in last["content"]


def test_hidden_fields_not_sent_to_model():
    client = FakeClient([tool_use("submit_review", {**SUBMIT, "verdict": "ok"})])
    review_listing(client, {**LISTING, "url": "https://x", "source_fingerprint": "abc"}, {}, StaticBackend())
    prompt = client.requests[0]["messages"][0]["content"]
    assert "https://x" not in prompt and "abc" not in prompt


def test_forced_submit_after_step_limit():
    looping = [tool_use("get_price_history", id=f"t{i}") for i in range(1)]
    client = FakeClient(*([looping] * 3), [tool_use("submit_review", SUBMIT)])
    run = review_listing(client, LISTING, {}, StaticBackend(), max_steps=3)
    assert run.forced_submit
    assert client.requests[-1]["tool_choice"] == {"type": "tool", "name": "submit_review"}
    assert run.result.verdict == "exclude"


def test_text_only_answer_gets_nudged():
    client = FakeClient([text("Looks fine to me.")], [tool_use("submit_review", {**SUBMIT, "verdict": "ok"})])
    run = review_listing(client, LISTING, {}, StaticBackend())
    assert run.result.verdict == "ok"
    assert client.requests[1]["messages"][-1] == {"role": "user", "content": "Call submit_review now."}
