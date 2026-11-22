#!/usr/bin/env python3
"""Regression tests for closing browser tabs that never got a message (serve.py side).

WHY THIS EXISTS (2026-11-21): an owned (browser-opened) chat counts as "open" with no
process behind it, and nothing ever closed one but its ✕. Months of "➕ שיחה חדשה" that were
never used piled up until the status line read "12 פעילים" while not one Claude was
running. close_empty_owned() closes a tab after a day IF it never got a message.

The rules worth guarding:
  - a chat with a transcript is never touched, however old — closing is for EMPTY tabs only
  - a fresh empty tab stays (you may be about to type in it)
  - a tab with a send in flight stays, even with no transcript yet
  - an entry with no "created" time stays: we can't tell its age, so we don't guess
  - closing only edits owned.json; nothing is deleted from ~/.claude/projects

Run:  python3 tests/test_close_empty.py     (or: python3 tests/run.py)
"""
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run  # noqa: E402
import serve  # noqa: E402

DAY = 24 * 3600
NOW = 1_800_000_000


class Box:
    """owned.json and a fake ~/.claude/projects in a temp dir."""

    def __enter__(self):
        self.dir = tempfile.mkdtemp(prefix="rtl-empty-")
        self.saved = (serve.OWNED, serve.PROJECTS)
        serve.OWNED = os.path.join(self.dir, "owned.json")
        serve.PROJECTS = os.path.join(self.dir, "projects")
        os.makedirs(os.path.join(serve.PROJECTS, "-Users-x"))
        return self

    def __exit__(self, *a):
        serve.OWNED, serve.PROJECTS = self.saved
        with serve._procs_lock:
            serve._procs.clear()
        shutil.rmtree(self.dir, ignore_errors=True)

    def owned(self, d=None):
        if d is not None:
            with open(serve.OWNED, "w", encoding="utf-8") as fh:
                json.dump(d, fh)
        with open(serve.OWNED, encoding="utf-8") as fh:
            return json.load(fh)

    def transcript(self, sid):
        path = os.path.join(serve.PROJECTS, "-Users-x", sid + ".jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{}\n")
        return path


def test_an_old_empty_tab_closes():
    with Box() as b:
        b.owned({"old": {"created": NOW - 2 * DAY}})
        assert serve.close_empty_owned(NOW) == ["old"]
        assert b.owned() == {}


def test_a_tab_that_spoke_is_never_closed():
    with Box() as b:
        b.owned({"spoke": {"created": NOW - 90 * DAY}})
        path = b.transcript("spoke")
        assert serve.close_empty_owned(NOW) == []
        assert "spoke" in b.owned()
        assert os.path.exists(path), "closing must never touch a transcript"


def test_a_fresh_empty_tab_stays():
    with Box() as b:
        b.owned({"fresh": {"created": NOW - DAY + 60}})
        assert serve.close_empty_owned(NOW) == []


def test_a_send_in_flight_keeps_its_tab():
    with Box() as b:
        b.owned({"busy": {"created": NOW - 3 * DAY}})
        with serve._procs_lock:
            serve._procs["busy"] = object()     # a running claude, as far as the rule cares
        assert serve.close_empty_owned(NOW) == []


def test_no_created_time_means_no_guess():
    with Box() as b:
        b.owned({"legacy": {"title": "x"}})
        assert serve.close_empty_owned(NOW) == []


def test_only_the_empty_ones_go():
    with Box() as b:
        b.owned({"old": {"created": NOW - 5 * DAY}, "spoke": {"created": NOW - 5 * DAY},
                 "fresh": {"created": NOW - 60}})
        b.transcript("spoke")
        assert serve.close_empty_owned(NOW) == ["old"]
        assert sorted(b.owned()) == ["fresh", "spoke"]


if __name__ == "__main__":
    sys.exit(run.main([sys.argv[0], os.path.basename(__file__)[5:-3]]))
