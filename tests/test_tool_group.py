#!/usr/bin/env python3
"""Folding a reply's work under one row (index.html toolRuns / toolGroupSummary).

WHY (2026-12-01): a reply that ran 30 tools showed 30 rows before its answer — 60,
until extract.py put each output inside its call's row. He asked for all of it under
one fold that opens to the rows as before. The rules worth guarding:
  - consecutive tool rows fold together; a lone call stays a plain row
  - a short progress line between two calls ("בודק…") folds in with them
  - a long paragraph, a list or a heading stays visible and splits the fold
  - text before the first call and the answer after the last are never folded
  - plans and questions (details.plan) are never folded
  - the fold's summary counts the calls by kind, the failed ones, and while the last
    call has no output yet, says what runs now

Run:  python3 tests/test_tool_group.py     (or: python3 tests/run.py)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jsbridge  # noqa: E402
import run  # noqa: E402

# just enough of an element for the rules: tag, classes, text, and a summary child
FAKE = """
function el(tag, cls, text, extra) {
  const set = new Set((cls || '').split(' ').filter(Boolean));
  const summary = tag === 'DETAILS' ? { textContent: text } : null;
  return Object.assign({
    tagName: tag, textContent: text || '',
    classList: { contains: c => set.has(c) },
    querySelector: sel => (sel === ':scope > summary' ? summary : null),
  }, extra || {});
}
const tool = (s, more) => el('DETAILS', 'tool ' + (more || ''), s);
const plan = s => el('DETAILS', 'tool plan', s);
const p = s => el('P', '', s);
const list = () => el('UL', '', 'א\\nב');
"""


def js(body):
    if not jsbridge.node_available():
        raise run.SkipTest("node not installed")
    return jsbridge.run(["NARRATION_MAX", "isToolRow", "isNarration", "toolRuns",
                         "toolGroupSummary"], FAKE + body)


def test_progress_lines_between_calls_fold_in():
    r = js("""
      const kids = [p('אני בודק את הקוד.'), tool('📖 קרא a'), p('בודק עוד…'), tool('💻 ls'),
                    tool('📖 קרא b'), p('הנה התשובה.')];
      console.log(JSON.stringify(toolRuns(kids)));
    """)
    assert r == [[1, 4]], f"intro and answer stay out, the progress line folds in: {r}"


def test_a_real_message_splits_the_fold():
    r = js("""
      const long = p('א'.repeat(NARRATION_MAX + 1));
      const kids = [tool('📖 a'), tool('📖 b'), long, tool('💻 c'), tool('💻 d'),
                    list(), tool('🔧 e'), tool('🔧 f')];
      console.log(JSON.stringify(toolRuns(kids)));
    """)
    assert r == [[0, 1], [3, 4], [6, 7]], r


def test_a_lone_call_and_a_plan_stay_out():
    r = js("""
      const kids = [tool('📖 a'), p('ועכשיו תוכנית'), plan('📋 תוכנית'), tool('💻 b'),
                    p('קצר'), plan('❓ שאלה'), tool('💻 c')];
      console.log(JSON.stringify(toolRuns(kids)));
    """)
    assert r == [], f"nothing here has two calls in a row: {r}"


def test_narration_after_the_last_call_is_the_answer():
    r = js("""
      const kids = [tool('📖 a'), p('בודק'), tool('📖 b'), p('קצר — וזו התשובה.')];
      console.log(JSON.stringify(toolRuns(kids)));
    """)
    assert r == [[0, 2]], r


def test_the_summary_counts_kinds_failures_and_what_runs_now():
    r = js("""
      const done = toolGroupSummary([tool('📖 קרא a'), tool('💻 ls', 'err'), tool('📖 קרא b')]);
      const busy = toolGroupSummary([tool('📖 קרא a'), tool('💻 Run the tests', 'pending')]);
      console.log(JSON.stringify({ done, busy }));
    """)
    assert r["done"]["text"] == "🧰 3 פעולות · 📖 2 · 💻 1 · ❌ 1 נכשלו", r["done"]
    assert r["done"]["now"] == "", r["done"]
    assert r["busy"]["now"] == " · עכשיו: 💻 Run the tests ⏳", r["busy"]


if __name__ == "__main__":
    sys.exit(run.main([sys.argv[0], os.path.basename(__file__)[5:-3]]))
