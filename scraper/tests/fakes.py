"""A scripted stand-in for anthropic.Anthropic used by tests and the eval dry run."""
from types import SimpleNamespace


def tool_use(name, input=None, id=None):
    return SimpleNamespace(type="tool_use", name=name, input=input or {}, id=id or f"tu_{name}")


def text(t):
    return SimpleNamespace(type="text", text=t)


class FakeClient:
    """Returns the scripted responses in order; records every request."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []
        self.messages = self

    def create(self, **kwargs):
        self.requests.append(kwargs)
        content = self.responses.pop(0)
        return SimpleNamespace(content=content, usage=SimpleNamespace(input_tokens=100, output_tokens=20))


class StaticBackend:
    def __init__(self, comparables=None, history=None, duplicates=None):
        self._c, self._h, self._d = comparables or [], history or [], duplicates or []
        self.calls = []

    def comparables(self):
        self.calls.append("comparables")
        return self._c

    def price_history(self):
        self.calls.append("price_history")
        return self._h

    def possible_duplicates(self):
        self.calls.append("possible_duplicates")
        return self._d
