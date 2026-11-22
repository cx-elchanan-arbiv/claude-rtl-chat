#!/usr/bin/env python3
"""Regression tests for the live "working" line under the chat.

WHY THIS EXISTS (2026-11-21): asked whether "מהרהר… שוקל… מעבד…" was real, the answer was:
half. The state was real, but the words rotated every 3 seconds from a fixed list while the
state never changed; the tools showed no target ("קורא קובץ" — which file?); and the token
count was the last API step's, frozen through the next step. Now:
  - serve.tool_target() says what a tool works on (a file name, the command's description,
    the search, the site)
  - thinking is just "חושב…", and the count covers the whole reply

Run:  python3 tests/test_live_line.py     (or: python3 tests/run.py)
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jsbridge  # noqa: E402
import run  # noqa: E402
import serve  # noqa: E402


def test_file_tools_show_the_file_name_not_the_path():
    assert serve.tool_target("Read", {"file_path": "/Users/x/Projects/a/index.html"}) == "index.html"
    assert serve.tool_target("Edit", {"file_path": "/tmp/serve.py"}) == "serve.py"
    assert serve.tool_target("NotebookEdit", {"notebook_path": "/a/b.ipynb"}) == "b.ipynb"


def test_bash_prefers_the_human_description():
    assert serve.tool_target("Bash", {"command": "ls -la", "description": "List files"}) == "List files"
    assert serve.tool_target("Bash", {"command": "ls -la"}) == "ls -la"


def test_a_multi_line_command_stays_on_one_short_line():
    out = serve.tool_target("Bash", {"command": "python3 - <<'EOF'\n" + "x = 1\n" * 40 + "EOF"})
    assert "\n" not in out
    assert len(out) <= 71 and out.endswith("…")


def test_searches_and_pages():
    assert serve.tool_target("Grep", {"pattern": "def main"}) == "def main"
    assert serve.tool_target("WebFetch", {"url": "https://parks.org.il/a/b?c=1"}) == "parks.org.il"
    assert serve.tool_target("WebSearch", {"query": "קמפינג בגליל"}) == "קמפינג בגליל"
    assert serve.tool_target("Agent", {"description": "Find the tests"}) == "Find the tests"


def test_unknown_or_broken_input_shows_nothing():
    assert serve.tool_target("TodoWrite", {"todos": []}) == ""
    assert serve.tool_target("Read", None) == ""
    assert serve.tool_target(None, "not a dict") == ""


def _label(st):
    if not jsbridge.node_available():
        raise run.SkipTest("node is not installed")
    import json
    return jsbridge.run(["friendlyTool", "workLabel"],
                        "console.log(JSON.stringify(workLabel(%s)));" % json.dumps(st))


def test_the_line_says_what_the_tool_works_on():
    assert _label({"state": "tool", "detail": "Read", "target": "serve.py"}) == "🔧 קורא קובץ: \u2068serve.py\u2069", \
        "the target must be bidi-isolated, or an English one drags the next number beside the verb"
    assert _label({"state": "tool", "detail": "Read", "target": ""}) == "🔧 קורא קובץ"


def test_thinking_is_one_honest_word():
    assert _label({"state": "thinking"}) == "🤔 חושב…"
    with open(jsbridge.INDEX, encoding="utf-8") as fh:
        html = fh.read()
    assert not re.search(r"THINK_WORDS|'מהרהר'|'שוקל'", html), \
        "the rotating verbs are back — they looked like progress and weren't"



# ---- the page reloads itself when index.html changes ----------------------------------

def _reload(**p):
    if not jsbridge.node_available():
        raise run.SkipTest("node is not installed")
    import json
    base = {"loaded": 100, "current": 200, "stillMs": 60000, "running": False, "busy": False}
    base.update(p)
    return jsbridge.run(["PAGE_STILL_MS", "shouldReloadPage"],
                        "console.log(JSON.stringify(shouldReloadPage(%s)));" % json.dumps(base))


def test_a_changed_page_reloads_once_it_is_safe():
    assert _reload() is True


def test_nothing_changed_means_no_reload():
    assert _reload(current=100) is False
    assert _reload(current=None) is False, "an older server sends no version"


def test_it_waits_for_the_file_to_settle():
    """Claude edits index.html in several steps; a page loaded between two of them can be
    half-built, with no working tick left to reload it again."""
    assert _reload(stillMs=3000) is False


def test_it_never_reloads_under_a_running_reply_or_your_hands():
    assert _reload(running=True) is False, "a reply being written is also when the file is edited"
    assert _reload(busy=True) is False, "typing / pad open / attachment pending / dragging"


def test_the_index_carries_the_page_version():
    with open(os.path.join(os.path.dirname(jsbridge.INDEX), "extract.py"), encoding="utf-8") as fh:
        src = fh.read()
    assert '"page": page' in src, "extract.py must publish index.html's version in sessions.json"
    with open(jsbridge.INDEX, encoding="utf-8") as fh:
        html = fh.read()
    assert "checkPageVersion(data.page)" in html, "tick() must watch the version"


if __name__ == "__main__":
    sys.exit(run.main([sys.argv[0], os.path.basename(__file__)[5:-3]]))
