#!/usr/bin/env python3
"""Guards for ⌨️ תיקון עברית — the wrong-keyboard-layout fixer.

THE BUG (2026-10-07): pasting a long answer that was ALREADY Hebrew into the fixer
came out full of ץ and ת. convertKbLayout() mapped every , . ; ' / to its Hebrew key
regardless of context, so "בדקתי." became "בדקתיץ" and "4." became "4ץ". The same
function backs the ⌨️→ button in the compose box, so a message that mixed real Hebrew
with a gibberish tail was damaged there too.

The rule now: only a word with a Latin letter in it was typed on the wrong layout. Inside
such a word the punctuation keys still convert ("t,v" → "את", "dhrx/" → "גירס."); a word
with no Latin letter is left exactly as it was.

Also static: both boxes pick their direction per line, so a Hebrew line in the input
keeps its period on the left (it used to be forced LTR → ".בדקתי").

NOT covered here (needs a real browser): the 📥 button actually reading the clipboard.

Run:  python3 tests/test_kbfix.py     (or: python3 tests/run.py)
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jsbridge  # noqa: E402
import run  # noqa: E402


def _convert(*texts):
    if not jsbridge.node_available():
        raise run.SkipTest("node is not installed")
    return jsbridge.run(["KB_EN2HE", "convertKbLayout"],
                        "console.log(JSON.stringify(%s.map(convertKbLayout)));" % json.dumps(texts))


def test_gibberish_becomes_hebrew():
    """The job itself — punctuation keys inside a gibberish word are letters."""
    got = _convert("tbh rumv ksg, thzv nusk t,v uthzv dhrx t,v")
    assert got == ["אני רוצה לדעת איזה מודל אתה ואיזה גירס אתה"], got


def test_slash_ends_the_sentence_inside_a_gibberish_word():
    got = _convert("dhrx t,v/")
    assert got == ["גירס אתה."], got


def test_text_that_is_already_hebrew_is_untouched():
    """The bug: "בדקתי." → "בדקתיץ", "4." → "4ץ"."""
    src = "קראתי את הקוד, ובדרך מצאתי. בשוט 4. \"מי\"; ו/או 'כן'"
    got = _convert(src)
    assert got == [src], f"already-Hebrew text must come back unchanged, got {got[0]!r}"


def test_mixed_line_converts_only_the_gibberish():
    got = _convert("שלום, tbh rumv")
    assert got == ["שלום, אני רוצה"], got


def test_whitespace_and_line_breaks_survive():
    src = "  ● t,v\n\n8. מה נכנס\t"
    got = _convert(src)
    assert got == ["  ● אתה\n\n8. מה נכנס\t"], got


def test_both_boxes_choose_direction_per_line():
    """The input used to be `direction: ltr`, which put a Hebrew line's period first."""
    with open(jsbridge.INDEX, encoding="utf-8") as fh:
        html = fh.read()
    for el in ("kbfixIn", "kbfixOut"):
        tag = re.search(r'<[a-z]+ id="%s"[^>]*>' % el, html)
        assert tag and 'dir="auto"' in tag.group(0), f"#{el} needs dir=\"auto\": {tag and tag.group(0)}"
    style = re.sub(r"/\*.*?\*/", "", re.search(r"<style>(.*?)</style>", html, re.S).group(1), flags=re.S)
    rule = re.search(r"#kbfixIn\s*\{([^}]*)\}", style).group(1)
    assert "direction" not in rule, "#kbfixIn must not force a direction — dir=auto decides"
    assert re.search(r"#kbfixIn, #kbfixOut \{[^}]*unicode-bidi: plaintext", style), \
        "both boxes need unicode-bidi: plaintext so each line picks its own direction"


def test_output_scrolls_instead_of_stretching_the_rail():
    with open(jsbridge.INDEX, encoding="utf-8") as fh:
        html = fh.read()
    rule = re.search(r"^\s*#kbfixOut\s*\{([^}]*)\}", html, re.M).group(1)   # not the shared rule
    assert "max-height" in rule and "overflow-y: auto" in rule, \
        "a long result must scroll inside its own box, not grow the left rail"


def test_empty_input_keeps_the_placeholder_rtl():
    """dir=auto on an EMPTY textarea resolves to LTR — the Hebrew placeholder was cut off."""
    with open(jsbridge.INDEX, encoding="utf-8") as fh:
        html = fh.read()
    rule = re.search(r"#kbfixIn:placeholder-shown\s*\{([^}]*)\}", html)
    assert rule and "direction: rtl" in rule.group(1), \
        "#kbfixIn:placeholder-shown must force RTL, or the placeholder renders LTR and clips"


def test_click_pastes_only_into_an_empty_box():
    """A click on text you're editing must stay a click — pasting over it would lose it."""
    with open(jsbridge.INDEX, encoding="utf-8") as fh:
        html = fh.read()
    hook = re.search(r"inEl\.addEventListener\('click',([^\n]*)", html)
    assert hook, "the input box lost its click-to-paste handler"
    assert "!inEl.value.trim()" in hook.group(1) and "pasteFromClipboard" in hook.group(1), \
        f"click-to-paste must be guarded by an empty-box check: {hook.group(1).strip()}"


if __name__ == "__main__":
    sys.exit(run.main([sys.argv[0], os.path.basename(__file__)[5:-3]]))
