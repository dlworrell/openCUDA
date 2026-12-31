"""Record which public vendor files still exist, without keeping copies.

``crawl`` follows links inside the listed sites. ``check`` visits the addresses
already in an inventory and reports what changed. Both keep addresses, sizes
and SHA-256 values only. The files themselves are read and thrown away.

Following links obeys robots.txt. An address that a person put in the ``listed``
part of the configuration is read once even if robots.txt disallows it, because
choosing one known page is not crawling. Its links are not followed.

The program waits between requests, checks certificates, and
stops at a bot check instead of trying to pass it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import quote, urldefrag, urljoin, urlsplit

USER_AGENT = "public-link-inventory/1.0"
CHUNK = 1 << 16
MAX_PAGE = 2 << 20
CHALLENGES = (b"sgcaptcha", b"cf-challenge", b"/cdn-cgi/challenge-platform")

Fetch = Callable[[str, bool], dict[str, Any]]


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._in_title = tag == "title"
        for name, value in attrs:
            if value and name in ("href", "src"):
                self.links.append(value.strip())

    def handle_endtag(self, tag: str) -> None:
        self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data


def read_page(text: str, base: str) -> tuple[str, list[str]]:
    """Return the title and every web address the page links to."""
    parser = _Links()
    parser.feed(text)
    found: dict[str, None] = {}
    for link in parser.links:
        try:
            address = urldefrag(urljoin(base, link)).url
            parts = urlsplit(address)
            port = parts.port
        except ValueError:
            continue
        if parts.scheme in ("http", "https") and parts.hostname and port is None:
            found[quote(address, safe="%/:=&?~#+!$,;'@()*[]")] = None
    return " ".join(parser.title.split())[:200], list(found)


class Robots:
    """The rules for all robots. Paths match in any letter case unless told otherwise.

    The standard compares letter case. Ignoring it is stricter, which suits a
    site whose rule names /Support/ while its files are under /support/.
    """

    def __init__(self, text: str, *, exact_case: bool = False) -> None:
        self._exact = exact_case
        self._rules: list[tuple[str, bool]] = []
        applies = in_agents = False
        for line in text.splitlines():
            key, _, value = line.partition("#")[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if key == "user-agent":
                applies = value == "*" or (in_agents and applies)
                in_agents = True
            elif key in ("allow", "disallow"):
                in_agents = False
                if applies and value:
                    self._rules.append((self._fold(value.rstrip("*")), key == "allow"))

    def _fold(self, path: str) -> str:
        return path if self._exact else path.lower()

    def allows(self, url: str) -> bool:
        path = self._fold(urlsplit(url).path or "/")
        matches = [(len(rule), allowed) for rule, allowed in self._rules if path.startswith(rule)]
        return max(matches)[1] if matches else True


def fetch(url: str, want_text: bool, *, limit: int = 1 << 30) -> dict[str, Any]:
    """Read one address and describe it. ``text`` is present only for a page."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            digest, size, kept = hashlib.sha256(), 0, b""
            while block := response.read(CHUNK):
                digest.update(block)
                size += len(block)
                if len(kept) < MAX_PAGE:
                    kept += block
                if size > limit:
                    return {"status": "too-large", "http": response.status}
            kind = response.headers.get_content_type()
            result: dict[str, Any] = {
                "status": "live",
                "http": response.status,
                "type": kind,
                "bytes": size,
                "sha256": digest.hexdigest(),
                "modified": response.headers.get("Last-Modified"),
            }
            if response.url != url:
                result["redirected_to"] = response.url
            if size < 10_000 and any(mark in kept for mark in CHALLENGES):
                return {"status": "bot-check", "http": response.status}
            if want_text and kind in ("text/html", "text/plain"):
                charset = response.headers.get_content_charset() or "utf-8"
                try:
                    result["text"] = kept[:MAX_PAGE].decode(charset, "replace")
                except LookupError:
                    result["text"] = kept[:MAX_PAGE].decode("utf-8", "replace")
            return result
    except urllib.error.HTTPError as error:
        return {"status": "gone" if error.code in (404, 410) else "refused", "http": error.code}
    except (OSError, ValueError) as error:
        reason = str(getattr(error, "reason", error))
        return {"status": "unreachable", "reason": reason[:200]}


def crawl(
    starts: list[str],
    listed: list[str],
    get: Fetch,
    *,
    maximum: int,
    delay: float,
    exact_case: bool = False,
    log: Callable[[str], None] = lambda _: None,
) -> list[dict[str, Any]]:
    """Follow links from ``starts``. Addresses in ``listed`` are read but not followed.

    robots.txt applies to ``starts`` and to every link, but not to ``listed``. A
    person chose those one by one, as they would in a browser.
    """
    hosts = {urlsplit(start).hostname for start in starts}
    robots: dict[str, Robots] = {}
    records: dict[str, dict[str, Any]] = {}
    queue = deque([(url, False) for url in listed] + [(url, True) for url in starts])
    queued = {url for url, _ in queue}
    requests = 0

    def visit(url: str, want_text: bool) -> dict[str, Any]:
        nonlocal requests
        if requests:
            time.sleep(delay)
        requests += 1
        log(f"{requests} {url}")
        return get(url, want_text)

    def allowed(url: str) -> bool:
        parts = urlsplit(url)
        site = f"{parts.scheme}://{parts.netloc}"
        if site not in robots:
            answer = visit(f"{site}/robots.txt", True)
            # No file means no rules. Any other failure means the rules are unknown.
            if answer["status"] == "live":
                robots[site] = Robots(answer.get("text", ""), exact_case=exact_case)
            elif answer["status"] == "gone":
                robots[site] = Robots("")
            else:
                robots[site] = Robots("User-agent: *\nDisallow: /")
        return robots[site].allows(url)

    while queue:
        url, follow = queue.popleft()
        record: dict[str, Any] = {"url": url, "found_on": []}
        if follow and not allowed(url):
            records[url] = record | {"status": "robots-disallowed"}
            continue
        if requests >= maximum:
            records[url] = record | {"status": "not-visited"}
            continue
        answer = visit(url, True)
        text = answer.pop("text", None)
        record |= answer
        if text is not None and answer["type"] == "text/html":
            record["title"], links = read_page(text, answer.get("redirected_to", url))
            record["links"] = links
            for link in links:
                if link not in queued and urlsplit(link).hostname in hosts and follow:
                    queued.add(link)
                    queue.append((link, True))
        records[url] = record

    for url, record in list(records.items()):
        for link in record.get("links", []):
            target = records.setdefault(
                link, {"url": link, "found_on": [], "status": "not-visited"}
            )
            target["found_on"].append(url)
    for record in records.values():
        record.pop("links", None)
        record["found_on"] = sorted(set(record["found_on"]))
    return [records[url] for url in sorted(records)]


def compare(old: Mapping[str, Any], new: Mapping[str, Any]) -> str | None:
    """Say what changed at one address, or None."""
    if new["status"] in ("live", "gone") and old["status"] != new["status"]:
        return f"was {old['status']}, now {new['status']}"
    if new["status"] != "live":
        return None
    if old.get("sha256") != new.get("sha256") and old.get("type") != "text/html":
        return "the contents changed"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inventory public vendor files by address.")
    parser.add_argument("--delay", type=float, default=2.0, help="seconds between requests")
    commands = parser.add_subparsers(dest="command", required=True)
    crawler = commands.add_parser("crawl")
    crawler.add_argument("--config", type=Path, required=True)
    crawler.add_argument("--output", type=Path, required=True)
    crawler.add_argument("--maximum", type=int, default=1000, help="most requests to make")
    crawler.add_argument(
        "--exact-case", action="store_true", help="compare robots.txt paths by letter case"
    )
    checker = commands.add_parser("check")
    checker.add_argument("inventory", type=Path)
    options = parser.parse_args(argv)
    if options.delay < 1:
        parser.error("wait at least one second between requests")

    if options.command == "crawl":
        config = json.loads(options.config.read_text(encoding="utf-8"))
        records = crawl(
            config["crawl"],
            config["listed"],
            fetch,
            maximum=options.maximum,
            delay=options.delay,
            exact_case=options.exact_case,
            log=lambda line: print(line, file=sys.stderr, flush=True),
        )
        document = {
            "schema_version": 1,
            "issue": config["issue"],
            "retrieved": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "robots_letter_case": "exact" if options.exact_case else "ignored",
            "redistribution": "not established, so no file is copied into the repository",
        }
        # One record on each line, so that a change is easy to review.
        lines = ",\n".join("    " + json.dumps(record) for record in records)
        body = json.dumps(document | {"records": []}, indent=2)
        body = body.replace('"records": []', f'"records": [\n{lines}\n  ]')
        options.output.write_text(body + "\n", encoding="utf-8")
        return 0

    changes = unknown = 0
    inventory = json.loads(options.inventory.read_text(encoding="utf-8"))
    wanted = [
        record
        for record in inventory["records"]
        if record["status"] == "live" and not record["type"].startswith("image/")
    ]
    for index, record in enumerate(wanted):
        if index:
            time.sleep(options.delay)
        now = fetch(record["url"], False)
        difference = compare(record, now)
        if difference:
            changes += 1
            print(f"{record['url']}: {difference}")
        elif now["status"] != "live":
            unknown += 1
            print(f"{record['url']}: could not be checked ({now['status']})")
    print(f"{len(wanted)} addresses, {changes} changed, {unknown} not checked")
    return 1 if changes else 0


if __name__ == "__main__":
    raise SystemExit(main())
