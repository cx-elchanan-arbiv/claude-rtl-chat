#!/usr/bin/env python3
"""find_running_turns(): after a server restart, a turn the old server started is still
running (claude runs in its own session). We find it in `ps` so the page shows it working
again instead of looking finished with no answer (6.12.2026).

Run:  python3 tests/test_running_turns.py     (or: python3 tests/run.py)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run  # noqa: E402
import serve  # noqa: E402

A = "34f6792d-dc19-46d0-a890-015b3d5d13a6"
B = "11111111-1111-1111-1111-111111111111"
PS = f"""
 6094      46:51 /Users/x/.local/bin/claude -p אני מבקש --resume {A} --add-dir /u --model opus
 7001   01:02:03 /Users/x/.local/bin/claude -p hi --session-id {B} --model opus
 7002      00:05 /Users/x/.local/bin/claude --resume {B}
 7003      00:09 /usr/bin/python3 serve.py --resume {A} -p x
 7004   2-00:00:01 /Users/x/.local/bin/claude -p old --resume 22222222-2222-2222-2222-222222222222
"""


def test_finds_only_our_headless_turns():
    got = serve.find_running_turns(PS, {A, B})
    assert got == {A: (6094, 46 * 60 + 51), B: (7001, 3723)}, got


def test_not_owned_is_ignored():
    assert serve.find_running_turns(PS, {A}) == {A: (6094, 2811)}


def test_etime_with_days():
    assert serve._etime_secs("2-00:00:01") == 2 * 86400 + 1


def test_prompt_text_cannot_point_at_another_chat():
    ps = f" 9 00:01 /x/claude -p please --resume {B} now --resume {A}\n"
    assert serve.find_running_turns(ps, {A, B}) == {A: (9, 1)}


def test_steps_from_transcript_after_the_turn_started():
    import json
    def a(ts, *blocks, out=0):
        return json.dumps({"type": "assistant", "timestamp": ts,
                           "message": {"content": list(blocks), "usage": {"output_tokens": out}}})
    lines = [
        a("2026-12-06T09:00:00Z", {"type": "text", "text": "before the turn"}, out=99),
        a("2026-12-06T09:43:00Z", {"type": "text", "text": "אני בודק\nאת הדף"}, out=10),
        a("2026-12-06T09:44:00Z", {"type": "tool_use", "name": "Bash",
                                   "input": {"command": "ls", "description": "List files"}}, out=5),
        json.dumps({"type": "user", "timestamp": "2026-12-06T09:45:00Z"}),
        "not json",
    ]
    since = serve._iso_secs("2026-12-06T09:42:00Z")
    steps, tok = serve.steps_from_transcript(lines, since)
    assert tok == 15
    assert [s.get("text") or s.get("tool") for s in steps] == ["אני בודק את הדף", "Bash"]
    assert steps[1]["target"] == "List files"


def test_one_message_written_as_several_lines_counts_once():
    import json
    def a(ts, mid, block, out):
        return json.dumps({"type": "assistant", "timestamp": ts, "message":
                           {"id": mid, "content": [block], "usage": {"output_tokens": out}}})
    lines = [a("2026-12-06T10:00:00Z", "m1", {"type": "text", "text": "x"}, 40),
             a("2026-12-06T10:00:01Z", "m1", {"type": "tool_use", "name": "Read", "input": {}}, 40)]
    steps, tok = serve.steps_from_transcript(lines, 0, set())
    assert tok == 40 and len(steps) == 2


def test_add_step_keeps_the_newest():
    sid = "44444444-4444-4444-4444-444444444444"
    serve.set_status(sid, state="thinking", steps=[])
    try:
        for i in range(serve.MAX_STEPS + 5):
            serve.add_step(sid, tool="Read", target=f"f{i}")
        serve.add_step(sid, text="   ")                    # an empty line is not a step
        st = serve._status[sid]["steps"]
        assert len(st) == serve.MAX_STEPS
        assert st[-1]["target"] == f"f{serve.MAX_STEPS + 4}"
    finally:
        serve.clear_status(sid)


if __name__ == "__main__":
    sys.exit(run.main([sys.argv[0], os.path.basename(__file__)[5:-3]]))
