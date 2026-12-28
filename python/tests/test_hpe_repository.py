"""The HPE package list reader, and the manifest it fills."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from scripts.preservation.hpe_repository import (
    BASE,
    get,
    merge,
    parse_xml,
    primary_list,
    records,
    write_manifest,
)

MANIFEST = Path(__file__).resolve().parents[2] / "config/hpe-dl380p-gen8-assets.json"
INDEX = b"""<repomd xmlns="http://linux.duke.edu/metadata/repo">
<data type="other"><checksum type="sha">0</checksum><location href="x"/></data>
<data type="primary"><checksum type="sha">ab</checksum><location href="repodata/p.gz"/></data>
</repomd>"""
LISTING = b"""<metadata xmlns="http://linux.duke.edu/metadata/common"><package type="rpm">
<name>firmware-system-p70</name><arch>i386</arch><version epoch="0" ver="2019.05.24" rel="1.1"/>
<checksum type="sha" pkgid="YES">cd</checksum><summary>DL380p
 Gen8</summary><time file="1" build="1558656000"/><location href="p70.rpm"/></package></metadata>"""


def test_the_package_list_becomes_a_record() -> None:
    assert primary_list(INDEX) == ("repodata/p.gz", "sha", "ab")
    (record,) = records(LISTING, "fwpp-gen8/current", "linux", "2026-01-01")
    assert record["asset_name"] == "firmware-system-p70 (i386): DL380p Gen8"
    assert (record["version"], record["release_date"]) == ("2019.05.24-1.1", "2019-05-24")
    assert record["source_url"] == BASE + "fwpp-gen8/current/p70.rpm"
    assert (record["checksum_algorithm"], record["checksum"]) == ("sha1", "cd")
    assert record["reference_host_applicability"] == "candidate"
    assert set(record) == set(json.loads(MANIFEST.read_text("utf-8"))["record_schema"])


def test_unsafe_input_is_refused() -> None:
    with pytest.raises(ValueError):
        parse_xml(b"<!DOCTYPE x><x/>")
    with pytest.raises(ValueError):
        get("https://example.test/file")


def test_records_written_by_hand_are_kept(tmp_path: Path) -> None:
    by_hand = {"source_url": "https://example.test/guide"}
    old, new = {"source_url": BASE + "old"}, {"source_url": BASE + "new"}
    merged = merge([by_hand, old], [new, dict(new)])
    assert merged == [by_hand, new]
    path = tmp_path / "manifest.json"
    write_manifest(path, {"a": 1, "records": merged, "z": {}})
    assert json.loads(path.read_text("utf-8")) == {"a": 1, "z": {}, "records": merged}


def test_the_manifest_follows_its_own_schema() -> None:
    manifest = json.loads(MANIFEST.read_text("utf-8"))
    schema = manifest["record_schema"]
    urls = [record["source_url"] for record in manifest["records"]]
    assert urls and len(set(urls)) == len(urls)
    for record in manifest["records"]:
        assert set(record) == set(schema), record["asset_name"]
        for field in ("support_class", "redistribution_status", "availability",
                      "reference_host_applicability"):  # fmt: skip
            assert record[field] in schema[field].split("|"), record["asset_name"]
        assert re.fullmatch(r"\d{4}-\d\d-\d\d", record["retrieval_date"])
        assert record["source_url"].startswith("https://")
        assert (record["checksum"] is None) == (record["checksum_algorithm"] is None)
        assert record["redistribution_status"] != "allowed" or "in-tree" in record["support_class"]
