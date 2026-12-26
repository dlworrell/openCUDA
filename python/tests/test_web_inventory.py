"""The vendor link inventory, with a pretend web site."""

from __future__ import annotations

from typing import Any

import pytest
from scripts.preservation.web_inventory import Robots, compare, crawl, main, read_page

PAGES = {
    "https://a.test/robots.txt": "User-agent: *\nDisallow: /Private/",
    "https://a.test/": '<title>Home\n page</title><a href="two.html#x">2</a>'
    '<a href="/private/x">p</a><a href="https://b.test/">b</a><a href="mailto:x@a.test">m</a>',
    "https://a.test/two.html": '<a href="/">back</a><a href="file 1.pdf">f</a>',
}
FILES = {"https://a.test/file%201.pdf"}


def _get(url: str, want_text: bool) -> dict[str, Any]:
    if url in PAGES:
        kind = "text/plain" if url.endswith(".txt") else "text/html"
        answer: dict[str, Any] = {"status": "live", "type": kind, "sha256": "0"}
        return answer | ({"text": PAGES[url]} if want_text else {})
    if url in FILES:
        return {"status": "live", "type": "application/pdf", "sha256": "1"}
    return {"status": "gone", "http": 404}


def _crawl(**changes: Any) -> dict[str, dict[str, Any]]:
    options: dict[str, Any] = {"maximum": 50, "delay": 0} | changes
    records = crawl(["https://a.test/"], ["https://a.test/private/doc"], _get, **options)
    return {record["url"]: record for record in records}


def test_links_are_followed_on_the_listed_site_only() -> None:
    found = _crawl()
    assert found["https://a.test/"]["title"] == "Home page"
    assert found["https://a.test/file%201.pdf"]["status"] == "live"
    assert found["https://a.test/file%201.pdf"]["found_on"] == ["https://a.test/two.html"]
    assert found["https://b.test/"]["status"] == "not-visited"
    assert not any(url.startswith("mailto") for url in found)


def test_robots_rules_ignore_letter_case_unless_asked() -> None:
    assert _crawl()["https://a.test/private/x"]["status"] == "robots-disallowed"
    assert _crawl(exact_case=True)["https://a.test/private/x"]["status"] == "gone"


def test_an_address_a_person_listed_is_read_but_not_followed() -> None:
    assert _crawl()["https://a.test/private/doc"]["status"] == "gone"


def test_the_request_limit_is_kept_and_shown() -> None:
    assert _crawl(maximum=3)["https://a.test/two.html"]["status"] == "not-visited"


def test_unknown_robots_rules_stop_the_crawl() -> None:
    records = crawl(
        ["https://a.test/"], [], lambda *_: {"status": "unreachable"}, maximum=9, delay=0
    )
    assert [record["status"] for record in records] == ["robots-disallowed"]


def test_robots_groups_and_longest_match() -> None:
    rules = Robots("User-agent: x\nDisallow: /\n\nUser-agent: *\nDisallow: /a\nAllow: /a/b # c")
    assert rules.allows("https://a.test/") and rules.allows("https://a.test/a/b/c")
    assert not rules.allows("https://a.test/a/c")


def test_broken_links_do_not_stop_a_page() -> None:
    assert read_page('<a href="http://[bad">x</a><img src="/i.gif">', "https://a.test/")[1] == [
        "https://a.test/i.gif"
    ]


def test_changes_are_described() -> None:
    old = {"status": "live", "type": "application/pdf", "sha256": "1"}
    assert compare(old, old) is None
    assert compare(old, {"status": "gone"}) == "was live, now gone"
    assert compare(old, old | {"sha256": "2"}) == "the contents changed"
    assert compare(old, {"status": "unreachable"}) is None
    page = old | {"type": "text/html"}
    assert compare(page, page | {"sha256": "2"}) is None


def test_a_short_delay_is_refused() -> None:
    with pytest.raises(SystemExit):
        main(["--delay", "0", "check", "none.json"])
