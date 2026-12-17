"""Tests for the neutral message types."""

import dataclasses
import typing

import pytest

from evalpin.messages import Message, ProviderRequest, ProviderResponse, Usage


def _request() -> ProviderRequest:
    return ProviderRequest(
        model="m",
        messages=(Message("user", "hi"),),
        params={"temperature": 0},
        timeout_s=5.0,
    )


def _response() -> ProviderResponse:
    return ProviderResponse(
        text="t", usage=Usage(1, 2), finish_reason="stop", model="m", raw={"id": "x"}
    )


def test_construct_each_type() -> None:
    assert Message(role="system", content="c").content == "c"
    assert _request().timeout_s == 5.0
    assert Usage(input_tokens=1, output_tokens=2).output_tokens == 2
    assert _response().raw == {"id": "x"}


@pytest.mark.parametrize(
    ("instance", "field"),
    [
        (Message("user", "a"), "content"),
        (_request(), "model"),
        (Usage(1, 2), "input_tokens"),
        (_response(), "text"),
    ],
)
def test_frozen(instance: object, field: str) -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(instance, field, "other")


@pytest.mark.parametrize("instance", [Message("user", "a"), _request(), Usage(1, 2), _response()])
def test_slots_no_dict(instance: object) -> None:
    assert not hasattr(instance, "__dict__")


def test_value_equality() -> None:
    assert Message("user", "a") == Message("user", "a")
    assert Message("user", "a") != Message("user", "b")
    assert Message("user", "a") != Message("system", "a")
    assert _request() == _request()
    assert Usage(1, 2) == Usage(1, 2)
    assert Usage(1, 2) != Usage(2, 1)
    assert _response() == _response()


@pytest.mark.parametrize("cls", [Message, ProviderRequest, Usage, ProviderResponse])
def test_type_hints_resolve(cls: type) -> None:
    hints = typing.get_type_hints(cls)
    assert hints
    assert set(hints) == {f.name for f in dataclasses.fields(cls)}
