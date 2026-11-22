#!/usr/bin/env python3
"""Every element the main script looks up must exist BEFORE the main script runs.

WHY THIS EXISTS (2026-11-22): moving the 📝 tasks panel out of the left rail put its HTML
after the main <script>. The script's first getElementById('notes…') returned null, threw,
and took the whole page down with it: no chat list, a status line stuck on "מתחבר…". The
unit tests all passed, because none of them loads the page. This one reads the page the
way the browser does: top to bottom.

Elements the script creates itself (the optimistic echo, the stop button, …) never appear
as static HTML, so they're left alone; only ids that DO exist in the markup are checked.

Run:  python3 tests/test_page_structure.py     (or: python3 tests/run.py)
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jsbridge  # noqa: E402
import run  # noqa: E402


def _page():
    with open(jsbridge.INDEX, encoding="utf-8") as fh:
        return fh.read()


def _static_ids(html):
    """id -> position of its static markup, scripts and styles blanked out first."""
    blank = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", lambda m: " " * len(m.group(0)), html, flags=re.S)
    return {m.group(1): m.start() for m in re.finditer(r'\bid="([^"]+)"', blank)}


# looked up only inside a function that runs long after load, and null-guarded there
LATE_OK = {
    "pad": "pageBusy() reads it on a tick, after the whole page exists, and checks for null",
}


def test_the_main_script_finds_everything_it_looks_up():
    html = _page()
    start = re.search(r"<script>(?!\s*</script>)", html).start()      # the first inline script
    end = html.index("</script>", start)
    script = html[start:end]
    wanted = set(re.findall(r"getElementById\('([^']+)'\)", script)) | \
        set(re.findall(r"\$\('([^']+)'\)", script))
    static = _static_ids(html)
    late = sorted(i for i in wanted if i in static and static[i] > start and i not in LATE_OK)
    assert not late, (
        f"these elements sit AFTER the main <script> that looks them up, so the lookup "
        f"returns null and the page dies on load: {late}"
    )


if __name__ == "__main__":
    sys.exit(run.main([sys.argv[0], os.path.basename(__file__)[5:-3]]))
