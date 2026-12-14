#!/usr/bin/env python3
"""The real server, end to end, on a spare port — for the two things that broke on 6.12.2026
and are easy to break again without noticing:

  1. WHO MAY TALK TO IT. The page must still be able to send (it gets the key baked in), and
     anything else — another site, a script without the key, a strange Host — gets 403, with
     no CORS header that would let another origin read the answer.
  2. A RESTART DURING A TURN. The turn keeps running (claude has its own session), and the
     new server must show it as working again, and clear that when the process ends.

Run:  python3 tests/test_live_server.py     (or: python3 tests/run.py)
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run  # noqa: E402
import serve  # noqa: E402

HOST = f"127.0.0.1:{serve.PORT}"          # what the browser sends as Host
ORIGIN = f"http://127.0.0.1:{serve.PORT}"
SID = "33333333-3333-3333-3333-333333333333"


class Live:
    """serve.Handler on a free port, with its own key."""

    def __enter__(self):
        self.saved_key = serve.KEY
        serve.KEY = "test-key-" + "x" * 40
        self.srv = serve.Server(("127.0.0.1", 0), serve.Handler)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *a):
        self.srv.shutdown()
        self.srv.server_close()
        serve.KEY = self.saved_key

    def req(self, method, path, headers=None, body=None):
        h = {"Host": HOST}
        h.update(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data,
                                   headers=h, method=method)
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


POST_OK = {"Origin": ORIGIN, "Content-Type": "application/json"}
HARMLESS = ("/dismiss-interrupted", {"id": "00000000-0000-0000-0000-000000000000"})


def test_the_page_gets_its_key_and_can_send():
    with Live() as s:
        code, hdr, html = s.req("GET", "/")
        assert code == 200
        m = re.search(r'name="chat-key" content="([^"]*)"', html)
        assert m and m.group(1) == serve.KEY, "the page must carry the server's key"
        assert "__CHAT_KEY__" not in html
        code, _, _ = s.req("POST", HARMLESS[0], dict(POST_OK, **{"X-Chat-Key": m.group(1)}), HARMLESS[1])
        assert code == 200, "the page's own send must go through"


def test_everyone_else_is_refused():
    with Live() as s:
        k = serve.KEY
        cases = {
            "no key": dict(POST_OK),
            "wrong key": dict(POST_OK, **{"X-Chat-Key": "nope"}),
            "another site": {"Origin": "https://evil.example", "X-Chat-Key": k},
            "another local site": {"Origin": "http://localhost:3000", "X-Chat-Key": k},
            "a script (no Origin)": {"X-Chat-Key": k},
            "strange Host": dict(POST_OK, **{"X-Chat-Key": k, "Host": "evil.example:7778"}),
        }
        for name, h in cases.items():
            code, _, _ = s.req("POST", "/new", h, {"cwd": "/tmp", "perm": "full"})
            assert code == 403, f"{name}: got {code}"
        code, _, _ = s.req("GET", "/status", {"Host": "evil.example:7778"})
        assert code == 403, "DNS rebinding: a strange Host can't even read"
        code, _, _ = s.req("OPTIONS", "/send")
        assert code == 403


def test_no_cors_header_anywhere():
    with Live() as s:
        for path in ("/", "/status", "/dirs"):
            _, hdr, _ = s.req("GET", path, {"Origin": "https://evil.example"})
            assert not any(k.lower().startswith("access-control") for k in hdr), path


def test_every_post_in_the_page_goes_through_the_key_wrapper():
    """The key is added by one fetch wrapper; a POST that bypasses fetch, or goes to an
    absolute address, would silently lose it."""
    html = open(os.path.join(serve.BASE, "index.html"), encoding="utf-8").read()
    assert "X-Chat-Key" in html and 'name="chat-key"' in html
    assert "XMLHttpRequest" not in html and "sendBeacon" not in html
    for url in re.findall(r"fetch\(\s*['\"`]([^'\"`]+)", html):
        if "method: 'POST'" in html.split(url, 1)[1][:300]:
            assert url.startswith("/"), f"POST to a non-relative address: {url}"


def test_a_turn_still_running_after_restart_shows_as_working():
    d = tempfile.mkdtemp(prefix="rtl-orphan-")
    saved = (serve.OWNED, serve.extract.main)
    serve.OWNED = os.path.join(d, "owned.json")
    serve.extract.main = lambda: None
    with open(serve.OWNED, "w") as fh:
        json.dump({SID: {"cwd": "/tmp", "perm": "read"}}, fh)
    p = subprocess.Popen(["sleep", "30"])        # stands in for the running claude turn
    try:
        # what ps shows for a turn the previous server started (pid = our stand-in)
        serve.adopt_running_turns(
            f"{p.pid}  05:00 /Users/x/.local/bin/claude -p hello --resume {SID} --model opus\n")
        for _ in range(20):
            if SID in serve._status:
                break
            time.sleep(0.1)
        assert SID in serve._status, "the running turn must show as working"
        assert serve._orphans.get(SID) == p.pid
        p.terminate()
        p.wait()
        for _ in range(50):
            if SID not in serve._status:
                break
            time.sleep(0.1)
        assert SID not in serve._status, "when it ends, the working line must go"
    finally:
        if p.poll() is None:
            p.kill()
        serve.OWNED, serve.extract.main = saved
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(run.main([sys.argv[0], os.path.basename(__file__)[5:-3]]))
