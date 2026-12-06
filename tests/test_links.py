#!/usr/bin/env python3
"""Which link clicks open a new browser tab (index.html linkOpensNewTab).

WHY (2026-12-06): a link in a reply replaced the chat in the same tab, and he lost his
place. Now a click on a link to another page opens it in a new tab. The rules worth
guarding:
  - any http(s) link to another page opens in a new tab, on this server or another
  - a #anchor within this very page only scrolls: no tab for it
  - the same path with another ?query is another page
  - mailto:, javascript: and anything else that isn't the web is left alone
Cmd/Ctrl/Shift/Alt/middle-click and links that already name a target are filtered out
before this function, in the click listener itself.

Run:  python3 tests/test_links.py     (or: python3 tests/run.py)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jsbridge  # noqa: E402
import run  # noqa: E402

HERE = "http://127.0.0.1:7778/"


def opens(href, here=HERE):
    if not jsbridge.node_available():
        raise run.SkipTest("node not installed")
    return jsbridge.run(["linkOpensNewTab"],
                        f"console.log(JSON.stringify(linkOpensNewTab({href!r}, {here!r})));")


def test_another_page_opens_in_a_new_tab():
    assert opens("http://127.0.0.1:8000/report.html") is True
    assert opens("https://example.com/") is True
    assert opens("/sites.json") is True, "same server, another path"


def test_a_link_to_this_page_with_a_hash_only_scrolls():
    assert opens("#decide") is False
    assert opens("http://127.0.0.1:7778/#x") is False


def test_another_query_is_another_page():
    assert opens("/?id=abc#x") is True


def test_non_web_links_are_left_alone():
    assert opens("mailto:someone@example.com") is False
    assert opens("javascript:alert(1)") is False


if __name__ == "__main__":
    sys.exit(run.main([sys.argv[0], os.path.basename(__file__)[5:-3]]))
