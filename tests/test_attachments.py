#!/usr/bin/env python3
"""Regression tests: a chat's waiting attachments stay with THAT chat.

THE BUG (fixed once in June, back on 2026-12-01): you type a message in a browser chat
and attach pictures, then look at another chat and come back.
  - On a terminal (read-only) chat the compose box is hidden, but the chips of the chat
    you came from stayed on screen, and a screenshot dropped there joined that other chat.
    The switching lived in loadDraft(), which runs only for chats you can write in.
  - After a page reload every chat still had its text (localStorage) and had lost all
    its pictures (they lived only in page memory).
It came back unnoticed because nothing tested it. Now:
  - makeAttachments() holds the rules without the DOM, and keeps each chat's files in
    storage (rtl-files-<id>), so a reload keeps them like it keeps the text;
  - setCompose() hands EVERY chat change to it, read-only chats included.

The DOM side (chips on screen, drop onto the page) still needs a look in the browser
after a change here; the sequence that lost the pictures is walked below.

Run:  python3 tests/test_attachments.py     (or: python3 tests/run.py)
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jsbridge  # noqa: E402
import run  # noqa: E402

INDEX = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "index.html")

# a Map-backed stand-in for localStorage that can outlive one makeAttachments() — the
# second instance over the same storage is what a page reload looks like
STORAGE = """
function fakeStorage() {
  const m = new Map();
  return {
    getItem: k => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => { m.set(k, String(v)); },
    removeItem: k => { m.delete(k); },
    keys: () => Array.from(m.keys()),
  };
}
const A = { id: 'A', owned: true }, B = { id: 'B', owned: true };
const T = { id: 'T', owned: false };          // a terminal chat: read-only, no compose box
const pic = n => ({ path: '/up/' + n + '.png', name: n + '.png', thumb: 'uploads/' + n + '.png' });
const names = l => l.map(f => f.name);
"""


def js(body):
    if not jsbridge.node_available():
        raise run.SkipTest("node not installed")
    return jsbridge.run(["makeAttachments"], STORAGE + body)


def test_the_sequence_that_lost_the_pictures():
    r = js("""
      const st = fakeStorage();
      const at = makeAttachments(st);
      const out = {};
      at.show(A); at.add(at.chat(), pic('one')); at.add(at.chat(), pic('two'));
      at.show(T);                                   // look at a terminal chat
      out.onTerminal = names(at.visible());
      out.dropOnTerminal = at.add(at.chat(), pic('dropped'));   // no box here → refused
      at.show(B);                                   // a brand-new chat
      out.onNew = names(at.visible());
      at.show(A);                                   // and back
      out.backOnA = names(at.visible());
      const reloaded = makeAttachments(st);         // the page reloads
      reloaded.show(A);
      out.afterReload = names(reloaded.visible());
      console.log(JSON.stringify(out));
    """)
    assert r["onTerminal"] == [], f"a terminal chat shows another chat's pictures: {r}"
    assert r["dropOnTerminal"] is False, "a file dropped on a terminal chat joined some chat"
    assert r["onNew"] == [], f"a new chat starts with another chat's pictures: {r}"
    assert r["backOnA"] == ["one.png", "two.png"], f"the pictures left their chat: {r}"
    assert r["afterReload"] == ["one.png", "two.png"], f"a reload dropped the pictures: {r}"


def test_an_upload_lands_in_the_chat_it_started_in():
    # uploadFile() takes the target when it starts; the file arrives after you moved on
    r = js("""
      const at = makeAttachments(fakeStorage());
      at.show(A);
      const target = at.chat();
      at.show(B);                                   // switch while it uploads
      at.add(target, pic('late'));
      const onB = names(at.visible());
      at.show(A);
      console.log(JSON.stringify({ onB, onA: names(at.visible()) }));
    """)
    assert r == {"onB": [], "onA": ["late.png"]}, r


def test_chats_never_share_and_removing_is_per_chat():
    r = js("""
      const st = fakeStorage();
      const at = makeAttachments(st);
      at.add('A', pic('a1')); at.add('A', pic('a2')); at.add('B', pic('b1'));
      at.remove('A', 0);
      const after = { A: names(at.get('A')), B: names(at.get('B')) };
      at.set('A', []); at.remove('B', 0);           // sent / removed the last one
      console.log(JSON.stringify({ after, keys: st.keys() }));
    """)
    assert r["after"] == {"A": ["a2.png"], "B": ["b1.png"]}, r
    assert r["keys"] == [], f"an empty chat should leave no storage entry behind: {r['keys']}"


def test_bad_storage_reads_as_nothing():
    r = js("""
      const st = fakeStorage();
      st.setItem('rtl-files-A', '{not json');
      st.setItem('rtl-files-B', '{"not":"a list"}');
      const at = makeAttachments(st);
      console.log(JSON.stringify([at.get('A'), at.get('B'), at.get(null)]));
    """)
    assert r == [[], [], []], r


def _src():
    with open(INDEX, encoding="utf-8") as fh:
        return fh.read()


def test_every_chat_change_reaches_the_attachments():
    # the glue that broke: setCompose() must hand the chat over BEFORE it branches on
    # "can I write here" — that branch is exactly where the old switching hid
    src = _src()
    body = jsbridge._extract_function(src, "setCompose")
    show = body.find("attachments.show(sel)")
    assert show >= 0, "setCompose() no longer tells the attachments which chat is on screen"
    first_branch = re.search(r"\bif \(|\breturn\b", body)
    assert first_branch is None or show < first_branch.start(), \
        "attachments.show(sel) must run before setCompose() branches or returns"
    assert "elChips.style.display" in body, "the chips must hide on a read-only chat"


def test_no_second_copy_of_the_files_in_page_memory():
    # the old in-memory pair is what a reload wiped; one source of truth only
    src = _src()
    for name in ("pendingFiles", "filesByTab"):
        assert not re.search(r"\b" + name + r"\b", src), f"{name} is back in index.html"


def test_uploads_take_their_chat_at_the_start():
    body = jsbridge._extract_function(_src(), "uploadFile")
    take = body.find("attachments.chat()")
    wait = body.find("await")
    assert 0 <= take < wait, "uploadFile() must pick its chat before it awaits anything"


if __name__ == "__main__":
    sys.exit(run.main([sys.argv[0], os.path.basename(__file__)[5:-3]]))
