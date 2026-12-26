"""Capability protocol: decide how an operation may run on the real device.

The rules follow ADR-0001. A device always reports its physical compute
capability. A profile lists what openCUDA can offer on it, and never changes
what the device claims to be. Anything the profile does not list is refused.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .runtime import Capability

PROTOCOL_VERSION = 1


class CapabilityError(ValueError):
    """The request or profile does not follow the protocol."""


@dataclass(frozen=True, slots=True)
class PhysicalDevice:
    """What the hardware is, as the driver reported it."""

    name: str
    compute_capability: tuple[int, int]
    memory_bytes: int


@dataclass(frozen=True, slots=True)
class Rule:
    """How one operation is provided on one physical compute capability."""

    operation: str
    capability: Capability
    reason: str
    requires: str = ""


@dataclass(frozen=True, slots=True)
class Profile:
    """Operations openCUDA offers on a physical compute capability.

    ``profile_id`` names an openCUDA profile. It is deliberately not a CUDA
    compute capability and must not look like one.
    """

    profile_id: str
    compute_capability: tuple[int, int]
    rules: Mapping[str, Rule]


@dataclass(frozen=True, slots=True)
class Decision:
    """The answer to one request. ``accepted`` is false for every refusal."""

    operation: str
    capability: Capability
    accepted: bool
    reason: str
    requires: str
    physical_compute_capability: tuple[int, int]
    profile_id: str


def _object(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CapabilityError(f"{where} must be an object")
    return value


def _fields(value: Any, where: str, required: set[str], optional: set[str]) -> dict[str, Any]:
    document = _object(value, where)
    missing = required - document.keys()
    unknown = document.keys() - required - optional
    if missing:
        raise CapabilityError(f"{where} is missing {', '.join(sorted(missing))}")
    if unknown:
        raise CapabilityError(f"{where} has unknown fields {', '.join(sorted(unknown))}")
    return document


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise CapabilityError(f"{where} must be a non-empty string")
    return value


def _version(document: Mapping[str, Any], where: str) -> None:
    version = document["protocol_version"]
    if type(version) is not int or version != PROTOCOL_VERSION:
        raise CapabilityError(f"{where} uses an unsupported protocol_version")


def parse_compute_capability(value: Any, where: str) -> tuple[int, int]:
    """Parse ``"3.7"``. Numbers are refused because 3.10 and 3.1 would collide."""

    major, separator, minor = _text(value, where).partition(".")
    if not (separator and major.isascii() and major.isdigit()):
        raise CapabilityError(f"{where} must look like 3.7")
    if not (minor.isascii() and minor.isdigit()):
        raise CapabilityError(f"{where} must look like 3.7")
    return int(major), int(minor)


def parse_profile(value: Any) -> Profile:
    document = _fields(
        value,
        "profile",
        {"protocol_version", "profile_id", "compute_capability", "operations"},
        set(),
    )
    _version(document, "profile")
    profile_id = _text(document["profile_id"], "profile_id")
    if not profile_id.startswith("opencuda-"):
        raise CapabilityError("profile_id must start with opencuda-")
    rules: dict[str, Rule] = {}
    for operation, raw in _object(document["operations"], "operations").items():
        where = f"operations.{operation}"
        entry = _fields(raw, where, {"capability", "reason"}, {"requires"})
        try:
            capability = Capability(entry["capability"])
        except ValueError as error:
            raise CapabilityError(f"{where} has an unknown capability") from error
        requires = _text(entry["requires"], f"{where}.requires") if "requires" in entry else ""
        if capability in {Capability.LOWERABLE, Capability.FALLBACK} and not requires:
            raise CapabilityError(f"{where} must state what it requires to stay correct")
        rules[operation] = Rule(
            operation, capability, _text(entry["reason"], f"{where}.reason"), requires
        )
    return Profile(
        profile_id,
        parse_compute_capability(document["compute_capability"], "compute_capability"),
        rules,
    )


def parse_device(value: Any) -> PhysicalDevice:
    document = _fields(value, "device", {"name", "compute_capability", "memory_bytes"}, set())
    memory = document["memory_bytes"]
    if type(memory) is not int or memory <= 0:
        raise CapabilityError("device.memory_bytes must be a positive integer")
    return PhysicalDevice(
        _text(document["name"], "device.name"),
        parse_compute_capability(document["compute_capability"], "device.compute_capability"),
        memory,
    )


def classify(
    operation: str,
    device: PhysicalDevice,
    profile: Profile,
    *,
    allow_fallback: bool,
) -> Decision:
    """Classify an operation, refusing whatever is not explicitly provided."""

    if device.compute_capability != profile.compute_capability:
        raise CapabilityError("profile does not describe this device's compute capability")

    rule = profile.rules.get(operation)
    if rule is None:
        rule = Rule(operation, Capability.UNSUPPORTED, "not listed in the profile")
    accepted = rule.capability is not Capability.UNSUPPORTED
    reason = rule.reason
    if rule.capability is Capability.FALLBACK and not allow_fallback:
        accepted = False
        reason = f"needs CPU fallback, which this request does not allow; {rule.reason}"
    return Decision(
        operation,
        rule.capability,
        accepted,
        reason,
        rule.requires,
        device.compute_capability,
        profile.profile_id,
    )


def respond(request: Any, profile: Profile) -> dict[str, Any]:
    """Answer one protocol request. The device identity is echoed unchanged."""

    document = _fields(
        request,
        "request",
        {"protocol_version", "device", "operations", "allow_fallback"},
        set(),
    )
    _version(document, "request")
    device = parse_device(document["device"])
    allow_fallback = document["allow_fallback"]
    if type(allow_fallback) is not bool:
        raise CapabilityError("allow_fallback must be true or false")
    operations = document["operations"]
    if not isinstance(operations, list) or not operations:
        raise CapabilityError("operations must be a non-empty list")

    decisions = [
        classify(_text(name, "operations[]"), device, profile, allow_fallback=allow_fallback)
        for name in operations
    ]
    return {
        "protocol_version": PROTOCOL_VERSION,
        "device": {
            "name": device.name,
            "compute_capability": "{}.{}".format(*device.compute_capability),
            "memory_bytes": device.memory_bytes,
        },
        "profile_id": profile.profile_id,
        "accepted": all(decision.accepted for decision in decisions),
        "decisions": [
            {
                "operation": decision.operation,
                "capability": decision.capability.value,
                "accepted": decision.accepted,
                "reason": decision.reason,
                "requires": decision.requires,
            }
            for decision in decisions
        ],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Answer an openCUDA capability request.")
    parser.add_argument("request", type=Path)
    parser.add_argument("--profile", type=Path, required=True)
    arguments = parser.parse_args(argv)
    try:
        profile = parse_profile(json.loads(arguments.profile.read_text(encoding="utf-8")))
        response = respond(json.loads(arguments.request.read_text(encoding="utf-8")), profile)
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(json.dumps(response, indent=2))
    return 0 if response["accepted"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
