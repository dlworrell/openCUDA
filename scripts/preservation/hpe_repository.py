"""Fill the DL380p Gen8 manifest from the package lists HPE publishes.

It reads HPE's repository metadata: names, versions, dates and checksums. It
downloads a package only when asked with ``--hash``, to confirm HPE's checksum
and add a SHA-256, and then deletes it. Records written by hand are kept.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
import time
import urllib.request
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE = "https://downloads.linux.hpe.com/SDR/repo/"
USER_AGENT = "public-link-inventory/1.0"
NAMES = {
    "c": "http://linux.duke.edu/metadata/common",
    "r": "http://linux.duke.edu/metadata/repo",
}
# Published for this server's own ROM, management chip and usual disk controller.
FOR_THIS_MODEL = ("system-p70", "firmware-ilo4", "smartarray-46a4d957a7", "powerpic-gen8")
MAX_LIST = 64 << 20


def get(url: str) -> bytes:
    if not url.startswith(BASE):
        raise ValueError(f"not an HPE repository address: {url}")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:
        return bytes(response.read())


def parse_xml(data: bytes) -> ElementTree.Element:
    """Parse a list. One with a document type could expand without limit."""
    if b"<!DOCTYPE" in data[:4096] or len(data) > MAX_LIST:
        raise ValueError("unexpected package list")
    return ElementTree.fromstring(data)


def primary_list(index: bytes) -> tuple[str, str, str]:
    """Return the address, checksum type and checksum of the main package list."""
    for item in parse_xml(index).findall("r:data", NAMES):
        if item.get("type") == "primary":
            place, checksum = item.find("r:location", NAMES), item.find("r:checksum", NAMES)
            if place is not None and checksum is not None:
                return str(place.get("href")), str(checksum.get("type")), str(checksum.text)
    raise ValueError("the repository has no package list")


def _hash(kind: str, data: bytes) -> str:
    # HPE's lists say "sha" for SHA-1, as older repository tools did.
    return hashlib.new({"sha": "sha1"}.get(kind, kind), data).hexdigest()


def _family(name: str) -> str:
    if "firmware" in name:
        return "firmware"
    if name.startswith("kmod-") or "-kmp-" in name:
        return "driver"
    return "utility"


def records(listing: bytes, repository: str, os_family: str, today: str) -> list[dict[str, Any]]:
    result = []
    for package in parse_xml(listing):

        def text(tag: str, item: ElementTree.Element = package) -> str:
            return " ".join((item.findtext(f"c:{tag}", "", NAMES)).split())

        version, checksum = package.find("c:version", NAMES), package.find("c:checksum", NAMES)
        place, built = package.find("c:location", NAMES), package.find("c:time", NAMES)
        if version is None or checksum is None or place is None or built is None:
            raise ValueError("a package record is incomplete")
        name, family = text("name"), _family(text("name"))
        date = datetime.fromtimestamp(int(built.get("build", "0")), timezone.utc)
        result.append(
            {
                "component_family": family,
                "hardware_model": None,
                "os_family": os_family,
                "support_class": "firmware-only" if family == "firmware" else "hpe-proprietary",
                "asset_name": f"{name} ({text('arch')}): {text('summary')}"[:300],
                "version": f"{version.get('ver')}-{version.get('rel')}",
                "release_date": date.strftime("%Y-%m-%d"),
                "vendor_id": None,
                "source_url": f"{BASE}{repository}/{place.get('href')}",
                "retrieval_date": today,
                "checksum_algorithm": {"sha": "sha1"}.get(
                    str(checksum.get("type")), checksum.get("type")
                ),
                "checksum": checksum.text,
                "hardware_identifiers": [],
                "redistribution_status": "metadata-only",
                "availability": "live",
                "archive_url": None,
                "reference_host_applicability": (
                    "candidate" if any(part in name for part in FOR_THIS_MODEL) else "unknown"
                ),
                "notes": "Listed by HPE. The date is the package build date.",
            }
        )
    return result


def merge(old: Iterable[Mapping[str, Any]], new: list[dict[str, Any]]) -> list[Mapping[str, Any]]:
    """Replace what this program wrote before. Keep everything else."""
    by_hand = [item for item in old if not str(item["source_url"]).startswith(BASE)]
    unique = {item["source_url"]: item for item in new}
    return by_hand + [unique[url] for url in sorted(unique)]


def write_manifest(path: Path, manifest: Mapping[str, Any]) -> None:
    """Write one record on each line, so that a change is easy to review."""
    head = {key: value for key, value in manifest.items() if key != "records"}
    lines = ",\n".join("    " + json.dumps(record) for record in manifest["records"])
    body = json.dumps(head | {"records": []}, indent=2)
    path.write_text(body.replace('"records": []', f'"records": [\n{lines}\n  ]') + "\n", "utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Update the DL380p Gen8 manifest from HPE.")
    parser.add_argument("manifest", type=Path)
    parser.add_argument(
        "--repository", action="append", nargs=2, metavar=("PATH", "OS"), required=True
    )
    parser.add_argument("--hash", action="store_true", help="download and hash candidate files")
    options = parser.parse_args(argv)
    manifest = json.loads(options.manifest.read_text(encoding="utf-8"))
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    found: list[dict[str, Any]] = []
    for repository, os_family in options.repository:
        place, kind, expected = primary_list(get(f"{BASE}{repository}/repodata/repomd.xml"))
        packed = get(f"{BASE}{repository}/{place}")
        if _hash(kind, packed) != expected:
            raise ValueError(f"{repository}: the package list does not match its checksum")
        found += records(gzip.decompress(packed), repository, os_family, today)
        print(f"{repository}: {len(found)} records so far", file=sys.stderr)
        time.sleep(1)
    if options.hash:
        for record in found:
            if record["reference_host_applicability"] != "candidate":
                continue
            data = get(record["source_url"])
            if _hash(record["checksum_algorithm"], data) != record["checksum"]:
                raise ValueError(f"{record['source_url']}: does not match HPE's checksum")
            record["notes"] += (
                f" The file matched HPE's {record['checksum_algorithm']} {record['checksum']}."
            )
            record["checksum_algorithm"] = "sha256"
            record["checksum"] = hashlib.sha256(data).hexdigest()
            time.sleep(1)
    manifest["records"] = merge(manifest["records"], found)
    manifest["generated_or_updated"] = today
    write_manifest(options.manifest, manifest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
