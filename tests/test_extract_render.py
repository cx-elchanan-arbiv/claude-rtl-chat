#!/usr/bin/env python3
"""How extract.render() turns one transcript into the page's markdown (2026-12-01).

  - ONE ROW PER ACTION. A tool call and its output live on different transcript lines
    (the output comes back in the next user message), and the page showed them as two
    rows: the call, then a bare "↳ פלט". Now the output joins its call's row by id, the
    way the terminal shows `Bash(…)` with `⎿ output` under it. A failed call is marked,
    a call with no output yet is "pending" (the page draws ⏳ or "ללא פלט"), and an
    output whose call we never saw still shows on its own.
  - PASTES. The terminal wraps pasted text in <pasted_content id="…"> tags. Shown raw,
    the tags were copied straight back out of the page into new messages; a message
    that STARTED with a paste vanished entirely (anything starting with "<" was taken
    for system text). Now: a quote box, and the tags never reach the page or the list.
  - PICTURES. "[Image #4]" pointed at nothing (🖼️). The terminal keeps the picture in
    the transcript, so it's written to img/ and shown; a picture attached in this page
    (the "[קבצים מצורפים …]" line) shows as a thumbnail from uploads/.
  - A change to the output must re-render cached sessions (RENDER_VERSION).

Run:  python3 tests/test_extract_render.py     (or: python3 tests/run.py)
"""
import base64
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import extract  # noqa: E402
import run  # noqa: E402

PNG = base64.b64encode(bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")).decode()


class Box:
    """extract.BASE in a temp dir (img/ follows it) and a transcript to render."""

    def __enter__(self):
        self.dir = tempfile.mkdtemp(prefix="rtl-render-")
        self.saved = extract.BASE
        extract.BASE = self.dir
        return self

    def __exit__(self, *a):
        extract.BASE = self.saved
        shutil.rmtree(self.dir, ignore_errors=True)

    def render(self, events):
        path = os.path.join(self.dir, "t.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            for e in events:
                fh.write(json.dumps(e, ensure_ascii=False) + "\n")
        return extract.render(path)


def user(content, **extra):
    return dict({"type": "user", "message": {"content": content}}, **extra)


def assistant(*blocks):
    return {"type": "assistant", "message": {"content": list(blocks), "usage": {}}}


def call(tid, cmd="ls", desc="List files"):
    return {"type": "tool_use", "id": tid, "name": "Bash",
            "input": {"command": cmd, "description": desc}}


def result(tid, text, err=False):
    return {"type": "tool_result", "tool_use_id": tid, "content": text, "is_error": err}


def test_a_call_and_its_output_are_one_row():
    with Box() as b:
        md, *_ = b.render([
            user("תריץ"),
            assistant({"type": "text", "text": "מריץ."}, call("t1")),
            user([result("t1", "file-a\nfile-b")]),
            assistant({"type": "text", "text": "סיימתי."}),
        ])
    assert md.count("<details") == 1, f"call and output should be ONE row:\n{md}"
    assert "↳ פלט</summary>" not in md, "the bare output row is back"
    assert "↳ פלט:&#10;file-a&#10;file-b" in md, "the output is not inside the call's row"
    assert 'data-tool="Bash"' in md and " pending" not in md


def test_failed_pending_and_orphan_outputs():
    with Box() as b:
        md, *_ = b.render([
            user("go"),
            assistant(call("bad"), call("still-running")),
            user([result("bad", "boom", err=True), result("ghost", "from a cut transcript")]),
        ])
    assert 'class="tool err"' in md and "❌" in md, "a failed call is not marked"
    assert 'class="tool pending"' in md, "a call with no output yet must say so"
    assert "↳ פלט</summary><pre>from a cut transcript" in md, \
        "an output whose call we never saw must still show"


def test_pasted_text_is_a_quote_box_and_its_tags_are_gone():
    text = ('לגבי זה\n\n<pasted_content id="e12e">\n      18. שורה מהטרמינל          \n'
            '      19. ועוד אחת\n</pasted_content id="e12e">\n\nוזה שלי')
    with Box() as b:
        md, turns, snippet, tok, out, title, *_ = b.render([user(text)])
    assert "pasted_content" not in md, f"a raw tag reached the page:\n{md}"
    assert '<div class="pasted">' in md and "📋 הודבק" in md
    assert "18. שורה מהטרמינל&#10;19. ועוד אחת" in md, "indent and padding should go"
    assert "pasted_content" not in title + snippet, (title, snippet)


def test_a_message_that_starts_with_a_paste_is_shown():
    with Box() as b:
        md, turns, *_ = b.render([
            user('\n\n<pasted_content id="ab12">\nטקסט שהדבקתי\n</pasted_content id="ab12">\n'),
            assistant({"type": "text", "text": "קיבלתי"}),
        ])
    assert "טקסט שהדבקתי" in md and turns == 2, f"the message vanished:\n{md}"


def test_system_text_still_hidden():
    with Box() as b:
        md, *_ = b.render([
            user("<command-name>/status</command-name>"),
            user([{"type": "text", "text": "[Image: source: /private/tmp/x/images/4.png]"}],
                 isMeta=True),
        ])
    assert "command-name" not in md and "source:" not in md and "🖼️" not in md, md


def test_a_terminal_picture_is_shown_where_it_was_pasted():
    with Box() as b:
        md, *rest = b.render([user(
            [{"type": "text", "text": "תראה [Image #4] ו-[Image #1]"},
             {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                          "data": PNG}}],
            imagePasteIds=[4])])
        imgs = rest[-1]
        assert len(imgs) == 1 and os.path.exists(os.path.join(b.dir, "img", imgs[0]))
    assert f'<img src="img/{imgs[0]}"' in md, md
    assert md.index("תראה") < md.index("<img") < md.index("ו-🖼️"), \
        "the picture belongs where [Image #4] was; #1 (no data) stays 🖼️"


def test_a_picture_the_text_never_points_at_still_shows():
    with Box() as b:
        md, *rest = b.render([user(
            [{"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                          "data": PNG}}])])
    assert "<img" in md and "🧑 אתה" in md, f"an image-only message vanished:\n{md}"


def test_pictures_attached_in_this_page_become_thumbnails():
    with Box() as b:
        up = os.path.join(b.dir, "uploads")
        line = (f"[קבצים מצורפים — קרא אותם עם הכלי Read: {up}/1a2b3c4d_shot.png, "
                f"{up}/5e6f7a8b_notes.txt]")
        md, turns, snippet, tok, out, title, *_ = b.render([user("תסתכל\n\n" + line)])
    assert '<img src="uploads/1a2b3c4d_shot.png"' in md, md
    assert "📎 <code>5e6f7a8b_notes.txt</code>" in md, md
    assert "קבצים מצורפים" not in md and "קבצים מצורפים" not in title + snippet


def test_a_new_render_format_rerenders_the_cache():
    # a finished session's transcript never changes again — without the version bump it
    # would keep its old-format page forever
    with Box() as b:
        saved = (extract.INDEX, extract.CACHE, extract.OWNED, extract.HIDDEN,
                 extract.PROJECTS, extract.live_session_ids, extract.live_counts)
        try:
            extract.INDEX = os.path.join(b.dir, "sessions.json")
            extract.CACHE = os.path.join(b.dir, "_cache.json")
            extract.OWNED = os.path.join(b.dir, "owned.json")
            extract.HIDDEN = os.path.join(b.dir, "hidden.json")
            extract.PROJECTS = os.path.join(b.dir, "projects")
            extract.live_session_ids = lambda: set()
            extract.live_counts = lambda: {}
            os.makedirs(os.path.join(extract.PROJECTS, "-p"))
            with open(os.path.join(extract.PROJECTS, "-p", "s1.jsonl"), "w") as fh:
                fh.write(json.dumps(user("היי")) + "\n")
            extract.main()
            md = os.path.join(b.dir, "s-s1.md")
            with open(md, "w") as fh:
                fh.write("OLD FORMAT")
            extract.main()                       # same transcript, same version → cached
            with open(md) as fh:
                assert fh.read() == "OLD FORMAT"
            with open(extract.CACHE) as fh:
                cache = json.load(fh)
            cache["s1"]["v"] = extract.RENDER_VERSION - 1
            with open(extract.CACHE, "w") as fh:
                json.dump(cache, fh)
            extract.main()                       # older version → re-rendered
            with open(md) as fh:
                assert "היי" in fh.read(), "an old-version cache entry was not re-rendered"
        finally:
            (extract.INDEX, extract.CACHE, extract.OWNED, extract.HIDDEN,
             extract.PROJECTS, extract.live_session_ids, extract.live_counts) = saved


if __name__ == "__main__":
    sys.exit(run.main([sys.argv[0], os.path.basename(__file__)[5:-3]]))
