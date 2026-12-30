"""The ``fake`` provider: no network, no key. All tests and the demo use it."""

from collections.abc import Iterable
from typing import ClassVar, NamedTuple

from evalpin.messages import ProviderRequest, ProviderResponse, Usage
from evalpin.render import normalize


class _Rule(NamedTuple):
    """One rule: if ``match`` is in the last user message, the reply is ``reply``."""

    match: str
    reply: str


class FakeProvider:
    """A pure function of the request. It counts tokens as whitespace-separated words."""

    type_name: ClassVar[str] = "fake"

    def __init__(self, *, rules: Iterable[tuple[str, str]], default_reply: str) -> None:
        # Each message is normalized, so a text with a different form is never in it.
        self._rules = tuple(_Rule(normalize(m), r) for m, r in rules)
        self._default_reply = default_reply

    def complete(self, request: ProviderRequest) -> ProviderResponse:
        """Reply from the first rule that matches the last user message."""
        reply = self._default_reply
        last_user = next((m.content for m in reversed(request.messages) if m.role == "user"), None)
        if last_user is not None:
            for rule in self._rules:
                if rule.match in last_user:
                    reply = rule.reply
                    break
        input_tokens = sum(len(m.content.split()) for m in request.messages)
        return ProviderResponse(
            text=reply,
            usage=Usage(input_tokens=input_tokens, output_tokens=len(reply.split())),
            finish_reason="stop",
            model=request.model,
            raw={},
        )

    def close(self) -> None:
        """Do nothing. Safe to call more than once."""
