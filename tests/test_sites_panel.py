#!/usr/bin/env python3
"""The 🌐 אתרים panel's rows (index.html sitesHtml).

WHY (2026-12-06): a button beside 📝 משימות lists the sites he built for himself, read
from sites.json (kept out of git: the repo is public). The file is edited by hand and by
agents, so the page must not trust it. The rules worth guarding:
  - only http(s) addresses become links: a javascript: address never reaches an href
  - every name, description and title is escaped, so a stray <tag> can't become markup
  - a site on this Mac (local) gets a dot to probe; a site on the web gets 🌍 and no probe
  - a group with no usable site is left out; an empty file gives an empty string

Run:  python3 tests/test_sites_panel.py     (or: python3 tests/run.py)
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jsbridge  # noqa: E402
import run  # noqa: E402


def html(data):
    if not jsbridge.node_available():
        raise run.SkipTest("node not installed")
    return jsbridge.run(["sitesHtml"],
                        f"console.log(JSON.stringify(sitesHtml({json.dumps(data)})));")


def test_local_and_web_sites():
    h = html({"groups": [{"title": "כלים", "sites": [
        {"name": "כלי מקומי", "url": "http://127.0.0.1:8000/", "local": True},
        {"name": "אתר", "url": "https://example.com/"},
    ]}]})
    assert h.count('class="siteRow"') == 2
    assert 'data-probe="http://127.0.0.1:8000/"' in h, "a local site is probed"
    assert h.count("data-probe=") == 1, "a web site is not"
    assert "🌍" in h and 'class="siteDot"' in h
    assert 'target="_blank"' in h and 'rel="noopener"' in h


def test_only_web_addresses_become_links():
    h = html({"groups": [{"title": "x", "sites": [
        {"name": "bad", "url": "javascript:alert(1)"},
        {"name": "file", "url": "file:///etc/passwd"},
        {"name": "ok", "url": "https://example.com/"},
    ]}]})
    assert "javascript:" not in h and "file:" not in h
    assert h.count('class="siteRow"') == 1


def test_text_is_escaped():
    h = html({"groups": [{"title": "<b>t</b>", "sites": [
        {"name": "<img src=x onerror=alert(1)>", "desc": "a \"q\" & 'b'",
         "url": "https://example.com/?a=1&b=\"2\""},
    ]}]})
    assert "<img" not in h and "<b>" not in h
    assert "&lt;img" in h and "&amp;" in h and "&quot;" in h and "&#39;" in h


def test_empty_groups_and_files():
    assert html({"groups": [{"title": "ריק", "sites": []}]}) == ""
    assert html({}) == ""
    assert html(None) == ""


if __name__ == "__main__":
    sys.exit(run.main([sys.argv[0], os.path.basename(__file__)[5:-3]]))
