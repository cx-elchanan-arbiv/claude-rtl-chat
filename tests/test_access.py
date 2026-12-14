#!/usr/bin/env python3
"""Who may talk to the server (serve.request_allowed, load_key).

WHY (2026-12-06): serve.py runs Claude Code with no permission limits. With CORS "*" and no
key, any web page open in Chrome could start a chat and send to it, and read every
conversation. The rule now: GET needs one of our Hosts; POST needs our Host, our Origin and
the secret key the page is served with.

Run:  python3 tests/test_access.py     (or: python3 tests/run.py)
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run  # noqa: E402
import serve  # noqa: E402

K = "k" * 43
OK_HOST, OK_ORIGIN = "127.0.0.1:7778", "http://127.0.0.1:7778"


def _with_key(fn):
    saved = serve.KEY
    serve.KEY = K
    try:
        fn()
    finally:
        serve.KEY = saved


def test_get_needs_our_host():
    a = serve.request_allowed
    assert a("GET", OK_HOST, None, None)
    assert a("GET", "localhost:7778", None, None)
    assert a("GET", "chat.makeyvid.ai", None, None)
    assert not a("GET", "evil.example:7778", None, None)   # DNS rebinding
    assert not a("GET", None, None, None)


def test_post_needs_host_origin_and_key():
    def body():
        a = serve.request_allowed
        assert a("POST", OK_HOST, OK_ORIGIN, K)
        assert a("POST", "chat.makeyvid.ai", "https://chat.makeyvid.ai", K)
        assert not a("POST", OK_HOST, OK_ORIGIN, None)            # no key
        assert not a("POST", OK_HOST, OK_ORIGIN, "wrong")          # wrong key
        assert not a("POST", OK_HOST, "http://localhost:3000", K)  # another local site
        assert not a("POST", OK_HOST, "https://evil.example", K)   # a web page
        assert not a("POST", OK_HOST, None, K)                     # a script with no Origin
        assert not a("POST", "evil.example", OK_ORIGIN, K)
    _with_key(body)


def test_post_refused_when_no_key_loaded():
    saved = serve.KEY
    serve.KEY = None
    try:
        assert not serve.request_allowed("POST", OK_HOST, OK_ORIGIN, "")
        assert not serve.request_allowed("POST", OK_HOST, OK_ORIGIN, None)
    finally:
        serve.KEY = saved


def test_key_made_once_private_and_kept():
    d = tempfile.mkdtemp(prefix="rtl-key-")
    p = os.path.join(d, "sub", "key")
    k1 = serve.load_key(p)
    assert len(k1) >= 32
    assert (os.stat(p).st_mode & 0o777) == 0o600
    assert serve.load_key(p) == k1


def test_key_not_inside_served_folder():
    assert not os.path.abspath(serve.KEY_FILE).startswith(os.path.abspath(serve.BASE) + os.sep)


def test_read_only_level_is_really_read_only():
    f = serve.PERM_MODES["ro"]
    assert f[f.index("--permission-mode") + 1] == "dontAsk"
    banned = f[f.index("--disallowedTools") + 1].split(",")
    for tool in ("Bash", "Edit", "Write", "Agent"):
        assert tool in banned, tool
    assert "read" in serve.PERM_MODES, "old chats keep their level"


def test_the_page_offers_every_level_the_server_knows():
    import re
    html = open(os.path.join(serve.BASE, "index.html"), encoding="utf-8").read()
    for sel in ("permSel", "permLive"):
        block = html.split('id="' + sel + '"', 1)[1].split("</select>", 1)[0]
        assert set(re.findall(r'value="([a-z]+)"', block)) == set(serve.PERM_MODES), sel


if __name__ == "__main__":
    sys.exit(run.main([sys.argv[0], os.path.basename(__file__)[5:-3]]))
