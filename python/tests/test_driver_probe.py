"""The driver probe's source and its published symbol list must agree."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / "src/probe/driver_probe.c").read_text(encoding="utf-8")
SYMBOLS = json.loads((ROOT / "config/driver-probe-symbols.json").read_text(encoding="utf-8"))


def _body(name: str) -> str:
    match = re.search(rf"^int {name}\(.*?^}}", SOURCE, flags=re.MULTILINE | re.DOTALL)
    assert match, name
    return match.group(0)


def test_symbol_list_matches_the_source() -> None:
    in_source = re.findall(r"^    X\((cu\w+),", SOURCE, flags=re.MULTILINE)
    assert in_source == [symbol["name"] for symbol in SYMBOLS["symbols"]]


def test_recorded_fields_match_the_source() -> None:
    for symbol in SYMBOLS["symbols"]:
        fields = re.findall(r'put_(?:text_)?field\(&out, "(\w+)"', _body(symbol["name"]))
        assert sorted(fields) == sorted(symbol["recorded"] + symbol.get("redacted", []))
        for field in symbol.get("redacted", []):
            assert f'"{field}", 16, "redacted")' in _body(symbol["name"])
