#!/usr/bin/env python3
"""Each browser tab is its own place; switching chats is one render at a time; long
messages fold (index.html pickStartChat, docTitle, serialOnce, msgHiddenLines).

WHY (2026-12-06): with two tabs open on two chats, the page's self-reload (it reloads when
index.html changes, which agents do often) put BOTH tabs on the chat picked last in either
one. Every tab's title said "● עובד…" whenever any chat ran, so the tabs looked the same.
A click on a chat waited for the next 1s tick, and two overlapping ticks could paint the
chat you had just left over the one you picked. The rules worth guarding:
  - a page load opens ?id= first, then THIS tab's chat, then the one picked last anywhere
  - the title names the tab's own chat and says its own state, trimmed to fit a tab
  - ticks never overlap: calls during a run become one more run after it
  - a message of yours folds from 30 lines up, showing 10 at each end

The scroll place per chat (sessionStorage), the draft kept in step between two tabs (a
'storage' listener) and the fold itself (it measures the laid-out page) need a real
browser; they were checked in one, not here.

Run:  python3 tests/test_tab_state.py     (or: python3 tests/run.py)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jsbridge  # noqa: E402
import run  # noqa: E402


def js(symbols, body):
    if not jsbridge.node_available():
        raise run.SkipTest("node not installed")
    return jsbridge.run(symbols, body)


def test_a_tab_comes_back_to_its_own_chat():
    r = js(["pickStartChat"], """
      console.log(JSON.stringify([
        pickStartChat(null, 'mine', 'other-tabs'),
        pickStartChat(null, null, 'other-tabs'),
        pickStartChat('from-url', 'mine', 'other-tabs'),
        pickStartChat(null, null, null),
      ]));
    """)
    assert r == ["mine", "other-tabs", "from-url", None], r


def test_the_title_names_this_tabs_chat():
    r = js(["docTitle"], """
      console.log(JSON.stringify([
        docTitle('תקן את הדף', 'idle'),
        docTitle('תקן את הדף', 'work'),
        docTitle('תקן את הדף', 'done'),
        docTitle('', 'idle'),
        docTitle('א'.repeat(60), 'idle').length,
        docTitle('שורה\\n  שנייה', 'idle'),
      ]));
    """)
    assert r[0] == "תקן את הדף · RTL Chat"
    assert r[1] == "● עובד… · תקן את הדף · RTL Chat"
    assert r[2] == "✓ מוכן · תקן את הדף · RTL Chat"
    assert r[3] == "RTL Chat", "a chat with no name yet"
    assert r[4] == 41 + len(" · RTL Chat"), "40 characters and an ellipsis"
    assert r[5] == "שורה שנייה · RTL Chat", "one line in a tab"


def test_ticks_never_overlap():
    r = js(["serialOnce"], """
      let running = 0, most = 0, runs = 0, release = [];
      const job = () => new Promise(res => {
        runs++; running++; most = Math.max(most, running);
        release.push(() => { running--; res(); });
      });
      const go = serialOnce(job, 10000);
      go(); go(); go(); go();                 // one runs, three calls wait as ONE more run
      const step = () => new Promise(r => setTimeout(r, 0));
      (async () => {
        await step(); release.shift()();      // finish the first run
        await step(); await step();
        const afterFirst = runs;
        release.shift()();                    // finish the rerun
        await step(); await step();
        console.log(JSON.stringify({ most, afterFirst, runs, left: release.length }));
      })();
    """)
    assert r["most"] == 1, f"two runs at once: {r}"
    assert r["afterFirst"] == 2 and r["runs"] == 2, f"the waiting calls make exactly one more run: {r}"
    assert r["left"] == 0, r


def test_a_stuck_run_stops_blocking():
    r = js(["serialOnce"], """
      let runs = 0;
      const go = serialOnce(() => { runs++; return new Promise(() => {}); }, 0);   // never ends
      go(); go();
      setTimeout(() => console.log(JSON.stringify(runs)), 5);
    """)
    assert r == 2, "past staleMs a hung run no longer holds the next one back"


def test_long_messages_fold_from_30_lines():
    # MSG_HEAD's statement declares MSG_TAIL and MSG_LONG with it
    r = js(["MSG_HEAD", "msgHiddenLines"], """
      console.log(JSON.stringify([msgHiddenLines(12), msgHiddenLines(29),
                                  msgHiddenLines(30), msgHiddenLines(250)]));
    """)
    assert r == [0, 0, 10, 230], r


if __name__ == "__main__":
    sys.exit(run.main([sys.argv[0], os.path.basename(__file__)[5:-3]]))
