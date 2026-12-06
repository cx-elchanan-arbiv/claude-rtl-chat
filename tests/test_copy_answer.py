#!/usr/bin/env python3
"""What a reply's 📋 button copies (index.html answerStart / isWorkRow).

WHY (2026-12-06): "📋 העתק הכל" copied the whole reply box: every tool call opened up,
its output, the "בודק…" lines between calls, and only then the answer. He wanted the
message written to him, the way Claude.ai and ChatGPT copy a reply. The rules worth
guarding:
  - with tool calls, the copy starts right after the last call (a single row or a fold)
  - text before the first call and between calls is left out
  - a reply with no calls is copied whole
  - when nothing with text follows the last call, there is no answer to pick out:
    keep all the text and drop only the calls (-1)
  - a plan or question (details.plan) is for him to read: it is not a call

Shift+click still copies everything; that path doesn't go through answerStart.

Run:  python3 tests/test_copy_answer.py     (or: python3 tests/run.py)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jsbridge  # noqa: E402
import run  # noqa: E402

# just enough of an element for the rules: tag, classes and text
FAKE = """
function el(tag, cls, text) {
  const set = new Set((cls || '').split(' ').filter(Boolean));
  return { tagName: tag, textContent: text || '', classList: { contains: c => set.has(c) } };
}
const tool = s => el('DETAILS', 'tool', s);
const fold = s => el('DETAILS', 'toolgroup', s);
const plan = s => el('DETAILS', 'tool plan', s);
const p = s => el('P', '', s);
"""


def js(body):
    if not jsbridge.node_available():
        raise run.SkipTest("node not installed")
    return jsbridge.run(["isToolRow", "isWorkRow", "answerStart"], FAKE + body)


def test_the_answer_starts_after_the_last_fold():
    r = js("""
      const kids = [fold('🧰 6 פעולות'), p('סידרתי. מעכשיו…'), p('שני דברים לא השתנו:')];
      console.log(JSON.stringify(answerStart(kids)));
    """)
    assert r == 1, f"the fold and everything in it stay out: {r}"


def test_intro_and_lines_between_calls_are_left_out():
    r = js("""
      const kids = [p('בודק את הקוד.'), tool('📖 קרא a'), p('א'.repeat(400)),
                    fold('🧰 3 פעולות'), tool('💻 tests'), p('הנה התשובה.')];
      console.log(JSON.stringify(answerStart(kids)));
    """)
    assert r == 5, f"only what follows the last call, a lone row counts too: {r}"


def test_a_reply_without_calls_is_copied_whole():
    r = js("""
      console.log(JSON.stringify(answerStart([p('שלום'), p('עוד שורה')])));
    """)
    assert r == 0, r


def test_nothing_after_the_last_call_keeps_all_the_text():
    r = js("""
      const kids = [p('מתחיל לבדוק.'), tool('💻 ls'), p('   ')];
      console.log(JSON.stringify(answerStart(kids)));
    """)
    assert r == -1, f"no answer to pick out, so keep the text and drop the calls: {r}"


def test_a_plan_is_not_a_call():
    r = js("""
      const kids = [tool('💻 ls'), plan('📋 התוכנית'), p('מה דעתך?')];
      console.log(JSON.stringify([answerStart(kids), isWorkRow(plan('x')), isWorkRow(fold('x'))]));
    """)
    assert r == [1, False, True], f"the plan after the last call is part of the answer: {r}"


if __name__ == "__main__":
    sys.exit(run.main([sys.argv[0], os.path.basename(__file__)[5:-3]]))
