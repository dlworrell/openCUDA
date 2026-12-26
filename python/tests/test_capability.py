from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from opencuda.capability import CapabilityError, main, parse_profile, respond

ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / "config" / "capabilities" / "kepler-sm37.json"
FIXTURES = Path(__file__).parent / "fixtures" / "capability"


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def request_document() -> dict[str, Any]:
    document: dict[str, Any] = _load(FIXTURES / "request.json")
    return document


def _respond(request_document: Any) -> dict[str, Any]:
    return respond(request_document, parse_profile(_load(PROFILE)))


def test_recorded_exchange_reproduces(request_document: dict[str, Any]) -> None:
    assert _respond(request_document) == _load(FIXTURES / "response.json")


def test_unsupported_feature_is_refused_on_the_command_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main([str(FIXTURES / "request.json"), "--profile", str(PROFILE)]) == 1
    decisions = json.loads(capsys.readouterr().out)["decisions"]
    refused = {item["operation"] for item in decisions if not item["accepted"]}
    assert "binary.modern-cubin" in refused


def test_an_operation_nobody_listed_is_refused(request_document: dict[str, Any]) -> None:
    request_document["operations"] = ["made.up"]
    response = _respond(request_document)
    assert response["accepted"] is False
    assert response["decisions"][0]["capability"] == "unsupported"


def test_fallback_needs_permission(request_document: dict[str, Any]) -> None:
    request_document["operations"] = ["tensor.matmul.bf16"]
    assert _respond(request_document)["accepted"] is False
    request_document["allow_fallback"] = True
    response = _respond(request_document)
    assert response["accepted"] is True
    assert response["decisions"][0]["capability"] == "fallback"


def test_the_device_is_never_reported_as_something_else(
    request_document: dict[str, Any],
) -> None:
    response = _respond(request_document)
    assert response["device"] == request_document["device"]


def test_a_profile_cannot_be_used_on_other_hardware(request_document: dict[str, Any]) -> None:
    request_document["device"]["compute_capability"] = "7.0"
    with pytest.raises(CapabilityError, match="does not describe this device"):
        _respond(request_document)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("protocol_version",), 2),
        (("protocol_version",), True),
        (("allow_fallback",), "yes"),
        (("operations",), []),
        (("operations",), [3]),
        (("spoof_compute_capability",), "8.0"),
        (("device", "compute_capability"), 3.7),
        (("device", "compute_capability"), "3"),
        (("device", "reported_as"), "8.0"),
        (("device", "memory_bytes"), 0),
    ],
)
def test_malformed_requests_are_errors(
    request_document: dict[str, Any], path: tuple[str, ...], value: Any
) -> None:
    target = request_document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(CapabilityError):
        _respond(request_document)


@pytest.mark.parametrize(
    "change",
    [
        {"profile_id": "cuda-8.0"},
        {"operations": {"a": {"capability": "maybe", "reason": "x"}}},
        {"operations": {"a": {"capability": "lowerable", "reason": "x"}}},
        {"operations": {"a": {"capability": "fallback", "reason": "x"}}},
        {"operations": {"a": {"capability": "native", "reason": ""}}},
        {"report_as": "8.0"},
    ],
)
def test_profiles_that_break_the_rules_are_errors(change: dict[str, Any]) -> None:
    document = copy.deepcopy(_load(PROFILE))
    document.update(change)
    with pytest.raises(CapabilityError):
        parse_profile(document)


def test_bad_input_file_is_reported_without_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = tmp_path / "request.json"
    broken.write_text("[]", encoding="utf-8")
    assert main([str(broken), "--profile", str(PROFILE)]) == 2
    assert capsys.readouterr().err.startswith("error:")
