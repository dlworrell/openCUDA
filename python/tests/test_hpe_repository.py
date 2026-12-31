"""The HPE package list reader, and the manifest it fills."""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from pathlib import Path

import pytest
from scripts.preservation import hpe_repository
from scripts.preservation.hpe_repository import (
    BASE,
    get,
    main,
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


def _serve(monkeypatch: pytest.MonkeyPatch, listing_sha1: str) -> None:
    index = INDEX.replace(b">ab<", f">{listing_sha1}<".encode())
    files = {
        BASE + "gen8/repodata/repomd.xml": index,
        BASE + "gen8/repodata/p.gz": PACKED,
        BASE + "gen8/p70.rpm": PACKAGE,
    }
    monkeypatch.setattr(hpe_repository, "get", files.__getitem__)
    monkeypatch.setattr(hpe_repository.time, "sleep", lambda _: None)


PACKAGE = b"a package"
PACKED = gzip.compress(LISTING.replace(b">cd<", f">{hashlib.sha1(PACKAGE).hexdigest()}<".encode()))
PACKED_SHA1 = hashlib.sha1(PACKED).hexdigest()


@pytest.mark.parametrize("hashed", [False, True])
def test_the_program_updates_the_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hashed: bool
) -> None:
    _serve(monkeypatch, PACKED_SHA1)
    path = tmp_path / "manifest.json"
    path.write_text('{"records": []}', encoding="utf-8")
    assert main([str(path), "--repository", "gen8", "linux", *(["--hash"] if hashed else [])]) == 0
    (record,) = json.loads(path.read_text("utf-8"))["records"]
    sha1 = hashlib.sha1(PACKAGE).hexdigest()
    if hashed:
        assert record["checksum_algorithm"] == "sha256"
        assert record["checksum"] == hashlib.sha256(PACKAGE).hexdigest()
        assert record["notes"].endswith(f"matched HPE's sha1 {sha1}.")
    else:
        assert (record["checksum_algorithm"], record["checksum"]) == ("sha1", sha1)


def test_a_wrong_checksum_stops_the_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "manifest.json"
    path.write_text('{"records": []}', encoding="utf-8")
    command = [str(path), "--repository", "gen8", "linux", "--hash"]
    _serve(monkeypatch, "0" * 40)
    with pytest.raises(ValueError, match="package list does not match its checksum"):
        main(command)
    _serve(monkeypatch, PACKED_SHA1)
    monkeypatch.setattr(hpe_repository, "get", lambda url, get=hpe_repository.get: (
        b"changed" if url.endswith(".rpm") else get(url)
    ))  # fmt: skip
    with pytest.raises(ValueError, match="does not match HPE's checksum"):
        main(command)
    assert path.read_text("utf-8") == '{"records": []}'
