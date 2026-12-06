#!/usr/bin/env python3
"""Scan Claude sessions and feed the RTL mirror.

Writes:
  * sessions.json  — lightweight index (id, project, snippet, last, turns, active,
    origin, bg).
  * s-<id>.md      — full RTL conversation per session, re-rendered ONLY when the
    transcript changed. Conversation text is markdown; tool actions (Edit/Write/
    Bash) and their outputs become collapsible <details> the page renders inline.

active  = held open by a live claude session process (see live_session_ids).
history = everything else, kept within HISTORY_SECONDS, for recovering a closed session.

last    = timestamp of the last REAL message, not the file's mtime. Claude Code appends
  metadata-only lines (ai-title / agent-name / mode, none of them timestamped) whenever
  its daemon re-claims an old background job, which bumps mtime without adding a word to
  the conversation. Sorting/displaying by mtime therefore floated long-dead jobs to the
  top of the strip wearing today's clock (2026-07-30: three tabs whose last real message
  was 10-12 July). Everything user-facing keys on `last`; mtime stays only as the
  cheap "did the file change" signal for the render cache and the HISTORY_SECONDS sweep.
origin  = who opened it: "web" (this UI, `claude -p` → entrypoint sdk-cli), "terminal"
  (entrypoint cli, incl. background jobs), or "mixed" (a terminal session we adopted and
  then wrote to). Drives the 3-way view filter in the page.
bg      = it's a background job (`sessionKind: "bg"` in the transcript), i.e. an agent
  the terminal spawned — not a chat you sat in front of.
"""
import datetime
import base64
import glob
import hashlib
import html
import json
import os
import re
import subprocess
import tempfile
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
INDEX = os.path.join(BASE, "sessions.json")
CACHE = os.path.join(BASE, "_cache.json")
OWNED = os.path.join(BASE, "owned.json")   # sessions this V2 chat created/manages
HIDDEN = os.path.join(BASE, "hidden.json")  # ids the user hid from history (serve.py /hide)
PROJECTS = os.path.expanduser("~/.claude/projects")

ACTIVE_SECONDS = 30 * 60
HISTORY_SECONDS = 7 * 24 * 3600
MAX_SESSIONS = 30
MAX_RESULT_CHARS = 4000
IMG_MARK = re.compile(r"\[Image[^\]]*\]")
# Bump whenever render()'s OUTPUT changes. The render cache is keyed on the transcript's
# size+mtime, so without this a finished session would keep its old-format .md forever.
RENDER_VERSION = 2


def project_label(project_dir):
    name = os.path.basename(project_dir)
    return name.rstrip("-").split("-")[-1] or name


# Plumbing the Claude Code daemon keeps around: pre-warmed PTY hosts / spares, and the
# daemon itself. They all run with argv[0] == "claude", they OUTLIVE the terminal window
# by design, and every claimed spare leaves a ~/.claude/sessions/<pid>.json still pointing
# at the session it once hosted — so counting them as live sessions marked long-finished
# background jobs "open in a terminal" (2026-07-30: tabs from 10-12 July shown as live).
HELPER_MARKERS = ("bg-spare", "bg-pty-host", "daemon run")
# What a real session process looks like: the bare `claude` launcher, or the versioned
# binary it execs (~/.local/share/claude/versions/<v>). The old check compared ps's `comm`
# field to "claude" — but macOS prints comm as a full PATH, so it matched ONLY argv[0]
# == "claude" (the helpers above + terminals started by typing `claude`) and silently
# missed every session running as the versioned binary. Matching on the command line
# fixes both halves: the helpers drop out, the real sessions come in.
CLAUDE_PATH_MARKS = ("/claude/versions/",)


def _claude_procs():
    """pid -> full command line for every live process. None when ps is unusable."""
    try:
        ps = subprocess.run(["ps", "-Ao", "pid=,command="],
                            capture_output=True, text=True, timeout=4).stdout
    except Exception:
        return None
    procs = {}
    for line in ps.splitlines():
        pid, _, cmd = line.strip().partition(" ")
        if pid.isdigit() and cmd.strip():
            procs[pid] = cmd.strip()
    return procs


def _claude_pids():
    """PIDs of live claude SESSION processes — daemon plumbing deliberately excluded.
    Returns None when we can't tell (no ps), so callers can fall back."""
    procs = _claude_procs()
    if procs is None:
        return None
    pids = []
    for pid, cmd in procs.items():
        argv0 = cmd.split(None, 1)[0]
        is_claude = (os.path.basename(argv0) == "claude"
                     or any(m in argv0 for m in CLAUDE_PATH_MARKS))
        if is_claude and not any(m in cmd for m in HELPER_MARKERS):
            pids.append(pid)
    return pids


SESSIONS_DIR = os.path.expanduser("~/.claude/sessions")


def live_sessions():
    """PRECISE 'which sessions are live' signal: Claude Code writes
    ~/.claude/sessions/<pid>.json for every running process, recording its exact
    sessionId + cwd + kind. We read those and keep only the ones whose pid is still a live
    claude SESSION process per _claude_pids (the files linger after a crash, and the
    daemon's spares hold on to theirs long after the job they hosted finished).

    Returns {sessionId: kind} — kind being the daemon's own label, "bg" for a background
    agent and "interactive" for a session someone is sitting in front of — or None when we
    can't tell: no `ps`, can't read the dir, or claude is running yet no session file
    matches (the layout changed), so the caller falls back to live_counts(). An empty dict
    means: ps worked, nothing is live."""
    pids = _claude_pids()
    if pids is None:
        return None
    if not pids:
        return {}                    # definitively nothing live
    live_pids = set(pids)
    try:
        files = os.listdir(SESSIONS_DIR)
    except Exception:
        return None
    out, matched = {}, False
    for fn in files:
        if not fn.endswith(".json") or fn[:-len(".json")] not in live_pids:
            continue                 # not a session file, or stale (pid not running)
        matched = True
        try:
            with open(os.path.join(SESSIONS_DIR, fn), encoding="utf-8") as fh:
                meta = json.load(fh) or {}
        except Exception:
            continue
        sid = meta.get("sessionId")
        if sid:
            out[sid] = meta.get("kind")
    return out if matched else None   # no file matched a live pid → let caller fall back


def live_session_ids():
    """Just the ids from live_sessions() (None when liveness is unknown)."""
    live = live_sessions()
    return None if live is None else set(live)


def live_bg_ids():
    """Sessions a live BACKGROUND AGENT is holding right now. `claude -p --resume` refuses
    those outright ("currently running as a background agent (bg)"), so /adopt uses this to
    stop handing you a chat box that cannot possibly send. Unknown liveness → empty set:
    fail open and let the (now visible) send error speak for itself."""
    live = live_sessions()
    return {sid for sid, kind in (live or {}).items() if kind == "bg"}


def live_counts():
    """FALLBACK 'which terminals are open' signal: map sanitized project-dir ->
    number of live `claude` processes whose cwd is that project. Used only when
    live_session_ids() can't pin the exact ids. Note: a count alone can't say
    *which* sessions are live, so the caller approximates with the most-recent K
    per project — which is why the precise signal above is preferred.
    Returns {} if detection fails → caller falls back to the time window."""
    pids = _claude_pids()
    if not pids:
        return {}
    counts = {}
    for pid in pids:
        try:
            out = subprocess.run(["lsof", "-a", "-p", pid, "-d", "cwd", "-Fn"],
                                capture_output=True, text=True, timeout=4).stdout
        except Exception:
            continue
        cwd = next((ln[1:] for ln in out.splitlines() if ln.startswith("n")), None)
        if cwd:
            key = cwd.replace("/", "-")
            counts[key] = counts.get(key, 0) + 1
    return counts


def esc(s):
    return html.escape(str(s))


def md_text(s):
    """Neutralize raw HTML written INSIDE conversation prose, so a literal tag typed
    in the text (e.g. Claude explaining `<code dir="ltr">` while discussing RTL) can't
    open a real DOM element and swallow the rest of the page. Escaping only `<` keeps
    all Markdown intact (**bold**, lists, `code`, #headers) while disarming every tag
    (no `<` → no tag). extract's OWN structural html (headers, tool <details>) is added
    separately and stays live — this touches only the untrusted message text."""
    return str(s).replace("<", "&lt;")


def details(summary_html, body, cls="tool", is_open=False, attrs=""):
    # collapse to ONE physical line (encode newlines) so a blank line inside a
    # diff can't make marked terminate the HTML block early; <pre> + &#10; still
    # renders real line breaks in the browser.
    one = esc(body).replace("\r", "").replace("\n", "&#10;")
    op = " open" if is_open else ""
    return (f'\n\n<details class="{cls}"{attrs}{op}><summary>{summary_html}</summary>'
            f'<pre>{one}</pre></details>\n\n')


class ToolRow:
    """One tool call AND its output as a single collapsible row, the way the terminal
    shows `Bash(…)` with its `⎿ output` under it. The page used to show two rows per
    action — the call, then a bare "↳ פלט" row — because the two live on different
    transcript lines (the output comes back in the NEXT user message). render() keeps the
    row open-ended and fills it in when a tool_result with the same id arrives.

    No output yet → class "pending": the tool is running now, or the session died
    mid-call. Only the page knows which (is anything live?), so the ⏳ is drawn there."""
    __slots__ = ("id", "name", "summ", "body", "cls", "is_open", "result", "error")

    def __init__(self, tid, name, summ, body, cls, is_open):
        self.id, self.name, self.summ, self.body = tid, name, summ, body
        self.cls, self.is_open = cls, is_open
        self.result, self.error = None, False

    def html(self):
        cls, summ, body = self.cls, self.summ, self.body
        if self.result is None:
            cls += " pending"
        elif self.error:
            cls += " err"
            summ += ' <span class="terr" title="הפעולה נכשלה">❌</span>'
        out = self.result or ""
        if out.strip():
            if len(out) > MAX_RESULT_CHARS:
                out = out[:MAX_RESULT_CHARS] + f"\n… (קוצר — {len(self.result):,} תווים במקור)"
            body = (body + "\n\n" if body else "") + "↳ פלט:\n" + out
        return details(summ, body, cls=cls, is_open=self.is_open,
                       attrs=f' data-tool="{esc(self.name)}"')


def kv_body(inp):
    """Readable input dump that KEEPS real newlines (json.dumps escapes them to
    literal \\n, which renders as garbage). Strings stay raw; dict/list -> indent."""
    parts = []
    for k, v in inp.items():
        if isinstance(v, str):
            parts.append(f"{k}:\n{v}" if "\n" in v else f"{k}: {v}")
        else:
            parts.append(f"{k}: {json.dumps(v, ensure_ascii=False, indent=2)}")
    return "\n".join(parts)


def summarize_tool(name, inp):
    """Return (summary_html, body_text, is_open, cls) for one tool_use."""
    if name in ("Edit", "NotebookEdit"):
        base = os.path.basename(inp.get("file_path", "") or "")
        body = f'- {inp.get("old_string", "")}\n+ {inp.get("new_string", "")}'
        return f'🔧 ערך <code>{esc(base)}</code>', body, False, "tool"
    if name == "Write":
        base = os.path.basename(inp.get("file_path", "") or "")
        return f'📄 כתב <code>{esc(base)}</code>', inp.get("content", ""), False, "tool"
    if name == "Bash":
        cmd = inp.get("command", "")
        desc = inp.get("description", "")
        head = desc or " ".join(cmd.split())[:50]
        return f'💻 <code>{esc(head)}</code>', cmd, False, "tool"
    if name == "Read":
        base = os.path.basename(inp.get("file_path", "") or "")
        return f'📖 קרא <code>{esc(base)}</code>', kv_body(inp), False, "tool"
    # human-text tools → render readable + expanded (like the terminal)
    if name == "ExitPlanMode":
        return '📋 תוכנית', inp.get("plan", ""), True, "tool plan"
    if name == "AskUserQuestion":
        lines = []
        for q in (inp.get("questions") or []):
            lines.append("❓ " + (q.get("question", "")))
            for o in (q.get("options") or []):
                lab, desc = o.get("label", ""), o.get("description", "")
                lines.append(f"  • {lab}" + (f" — {desc}" if desc else ""))
            lines.append("")
        return '❓ שאלה', "\n".join(lines).strip(), True, "tool plan"
    if name == "TodoWrite":
        mark = {"completed": "✓", "in_progress": "▸", "pending": "☐"}
        lines = [f"{mark.get(t.get('status',''), '•')} {t.get('content', t.get('activeForm',''))}"
                 for t in (inp.get("todos") or [])]
        return '✓ משימות', "\n".join(lines), False, "tool"
    # a bare tool name ("Agent", "Grep") says nothing once the rows sit folded in a group;
    # name what each one works on, like the terminal's `Grep(pattern)` line does
    if name in ("Agent", "Task"):
        what = inp.get("description") or inp.get("subagent_type") or ""
        return f'🤖 סוכן <code>{esc(what)}</code>', kv_body(inp), False, "tool"
    if name == "Skill":
        return f'🧩 סקיל <code>{esc(inp.get("skill", ""))}</code>', kv_body(inp), False, "tool"
    if name in ("Grep", "Glob"):
        return f'🔍 חיפוש <code>{esc(inp.get("pattern", ""))}</code>', kv_body(inp), False, "tool"
    return f'🔧 {esc(name)}', kv_body(inp), False, "tool"


def result_text(blk):
    c = blk.get("content", "")
    if isinstance(c, list):
        c = "\n".join(x.get("text", "") for x in c if isinstance(x, dict))
    return str(c)


# Claude Code writes this exact text into the transcript when a turn ends with no
# reply of its own (e.g. it finished via tool calls and added no closing prose). It's
# benign — NOT an error — but raw it reads like "Claude refused to answer". Show a calm,
# clear note instead so it doesn't look broken.
NO_REPLY_TEXT = "No response requested."
NO_REPLY_HTML = ('<div class="noreply">↳ Claude סיים את התור בלי הודעת טקסט '
                 '(בדרך כלל אחרי הרצת כלים). זה תקין — אפשר להמשיך.</div>')


def render_assistant(content):
    """The pieces of one assistant message, in order: markdown for its text, and a
    ToolRow per tool call (render() fills in the output when its result line arrives)."""
    out = []
    for blk in content:
        if not isinstance(blk, dict):
            continue
        if blk.get("type") == "text" and blk.get("text"):
            t = blk["text"].strip()
            if t:
                out.append(NO_REPLY_HTML if t == NO_REPLY_TEXT else md_text(t))
        elif blk.get("type") == "tool_use":
            name = blk.get("name", "")
            summ, body, is_open, cls = summarize_tool(name, blk.get("input", {}) or {})
            out.append(ToolRow(blk.get("id"), name, summ, body, cls, is_open))
    return out


# The terminal (Claude Code ≥ late 2026) wraps pasted text in these tags and writes them
# into the transcript as-is. Shown raw they were copied straight back out of the page
# into new messages (2026-12-01), so they render as a "pasted" box and the tags vanish.
PASTED = re.compile(r'<pasted_content id="([^"]*)">(.*?)</pasted_content(?: id="\1")?>', re.S)
PASTED_TAG = re.compile(r"</?pasted_content\b[^>]*>")
# "[Image #4]" in the text points at the image block the terminal stored for paste #4.
IMG_REF = re.compile(r"\[Image #(\d+)\]")
# The terminal also writes a companion line "[Image: source: /tmp/…/4.png]" per paste —
# not something the user wrote, and it rendered as a stray 🖼️ under the message.
IMG_SOURCE_ONLY = re.compile(r"^\[Image: source: [^\]]*\]$")
# How serve.py tells claude about files attached in this page (see /send).
ATTACHED = re.compile(r"\[קבצים מצורפים — קרא אותם עם הכלי Read: ([^\]]*)\]")
IMG_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp")
MEDIA_EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
             "image/webp": ".webp"}


def img_dir():
    """Where pictures pulled out of transcripts are written (served as img/<name>).
    A function, not a constant, so it follows BASE (the tests move BASE to a temp dir)."""
    return os.path.join(BASE, "img")


_img_names = {}   # (len, head, tail) of a picture's base64 -> its img/ name


def save_image(media_type, data):
    """Write one pasted image (base64 in the transcript) to img/<hash>.<ext>, once.
    Returns the file name, or None when it isn't an image we can show."""
    ext = MEDIA_EXT.get(media_type)
    if not ext or not isinstance(data, str) or not data:
        return None
    # a live session re-renders on every new line; don't re-hash megabytes of the same
    # pictures each time — the length and both ends identify a paste well enough to skip it
    quick = (len(data), data[:96], data[-96:])
    name = _img_names.get(quick)
    if name is None:
        name = hashlib.sha1(data.encode("ascii", "ignore")).hexdigest()[:20] + ext
        if len(_img_names) > 2000:
            _img_names.clear()
        _img_names[quick] = name
    path = os.path.join(img_dir(), name)
    if not os.path.exists(path):
        try:
            raw = base64.b64decode(data)
        except Exception:
            return None
        os.makedirs(img_dir(), exist_ok=True)
        write_atomic(path, raw)
    return name


def thumb(src, title=""):
    """A clickable thumbnail (opens full size in a new tab). Our own trusted html."""
    s = esc(src)
    return (f'<a class="uimg" href="{s}" target="_blank" rel="noopener" title="{esc(title)}">'
            f'<img src="{s}" alt="🖼️ {esc(title)}" loading="lazy"></a>')


def _attached_html(m):
    """The attachment line of a message sent from this page → thumbnails for the images
    it uploaded, a 📎 name for anything else (or a file outside uploads/)."""
    up = os.path.join(BASE, "uploads")
    out = []
    for p in (x.strip() for x in m.group(1).split(",")):
        if not p:
            continue
        base = os.path.basename(p)
        if os.path.dirname(p) == up and base.lower().endswith(IMG_EXTS):
            out.append(thumb("uploads/" + base, base))
        else:
            out.append(f'📎 <code>{esc(base)}</code>')
    return '<span class="uatt">' + " ".join(out) + "</span>"


def pasted_block(s):
    """Pasted text as a quote box, kept verbatim (it's a quote, not markdown). Terminal
    copies come padded with spaces to the window width and indented by the gutter, so
    trailing blanks go and the common indent is removed. One physical line, like
    details(), so a blank line inside can't end marked's html block early."""
    lines = [ln.rstrip() for ln in s.replace("\r", "").split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    ind = min((len(ln) - len(ln.lstrip(" ")) for ln in lines if ln), default=0)
    body = re.sub(r"\n{3,}", "\n\n", "\n".join(ln[ind:] for ln in lines))
    one = esc(body).replace("\n", "&#10;")
    return ('\n\n<div class="pasted"><div class="pasted-h">📋 הודבק</div>'
            f'<div class="pasted-b" dir="auto">{one}</div></div>\n\n')


def render_user_text(text, pasted_imgs, extra_imgs=()):
    """A user message → markdown plus our own html: pasted blocks as a quote box,
    [Image #N] as the picture itself (pasted_imgs: {N: img name}), the page's attachment
    line as thumbnails. extra_imgs: images the message carries that its text never
    points at — shown after it rather than lost."""
    def prose(s):
        s = md_text(s)
        s = IMG_REF.sub(lambda m: (thumb("img/" + pasted_imgs[int(m.group(1))])
                                   if int(m.group(1)) in pasted_imgs else m.group(0)), s)
        s = ATTACHED.sub(_attached_html, s)
        return IMG_MARK.sub("🖼️", s)      # an image whose data the transcript doesn't hold
    pieces, pos = [], 0
    for m in PASTED.finditer(text):
        pieces.append(prose(text[pos:m.start()]))
        pieces.append(pasted_block(m.group(2)))
        pos = m.end()
    pieces.append(prose(text[pos:]))
    if extra_imgs:
        pieces.append('\n\n<span class="uatt">' +
                      " ".join(thumb("img/" + n) for n in extra_imgs) + "</span>")
    return "".join(pieces).strip()


def plain_text(t):
    """A message as one plain line for the chat list (title / snippet): pasted text kept
    but its tags gone, no attachment line, no image markers."""
    t = PASTED_TAG.sub(" ", ATTACHED.sub("", t))
    return " ".join(IMG_MARK.sub("", t).split())


def _system_text(t):
    """User-role text Claude Code itself wrote: slash-command echoes, reminders and task
    notices start with a tag; the image-source companion line. A message that merely
    STARTS with a paste is the user's own words — it used to vanish from the page."""
    return ((t.startswith("<") and not t.startswith("<pasted_content"))
            or bool(IMG_SOURCE_ONLY.match(t)))


def split_user(content):
    """Return (real_text, [(tool_use_id, output, is_error)], [(media_type, b64)])."""
    if isinstance(content, str):
        t = content.strip()
        return ("" if _system_text(t) else t), [], []
    texts, results, images = [], [], []
    for blk in content:
        if not isinstance(blk, dict):
            continue
        if blk.get("type") == "text" and blk.get("text"):
            t = blk["text"].strip()
            if t and not _system_text(t):
                texts.append(t)
        elif blk.get("type") == "tool_result":
            results.append((blk.get("tool_use_id"), result_text(blk), bool(blk.get("is_error"))))
        elif blk.get("type") == "image":
            src = blk.get("source") or {}
            if src.get("type") == "base64":
                images.append((src.get("media_type"), src.get("data")))
    return "\n\n".join(texts), results, images


def ts_epoch(iso):
    """'2026-07-12T14:07:54.713Z' -> epoch seconds, or None if it isn't a timestamp.
    Only real messages carry one; the metadata lines a daemon re-claim appends don't."""
    if not isinstance(iso, str) or not iso:
        return None
    try:
        return int(datetime.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())
    except Exception:
        return None


def render(path):
    """Render one transcript to markdown (+inline tool <details>).

    Also reports, from the same single pass: `last` (epoch of the newest real message),
    `origin` ("web"/"terminal"/"mixed", from each message's entrypoint) and `bg` (is this
    a background job) — see the module docstring for why those don't come from the file."""
    parts, last_user, first_user = [], "", ""
    rows = {}          # tool_use id -> its ToolRow, so the output can join the call
    imgs = set()       # img/ files this session's pictures were written to
    tok_total, tok_out = 0, 0
    last_ts, seen_web, seen_term, is_bg = 0, False, False, False
    speaker = None  # 'user' | 'assistant'

    def header(role):
        # raw <h3> with an explicit data-role so the renderer keys on THIS, not on a
        # text sniff — Claude's own `### heading` inside a reply then stays inline
        # content instead of being mistaken for a turn boundary, and a heading that
        # merely contains the substring "אתה" (e.g. "נראתה") can't become a fake user
        # bubble. This is extract's own trusted html, added outside the escaped text.
        return ('<h3 data-role="user">🧑 אתה</h3>' if role == "user"
                else '<h3 data-role="assistant">🤖 Claude</h3>')

    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except Exception:
                continue
            role = event.get("type")
            if role not in ("user", "assistant"):
                continue                      # metadata line — never counts as activity
            ts = ts_epoch(event.get("timestamp"))
            if ts and ts > last_ts:
                last_ts = ts
            ep = event.get("entrypoint")
            if ep == "sdk-cli":               # our own `claude -p` — a message from this UI
                seen_web = True
            elif ep == "cli":                 # typed in a terminal, or a bg job it spawned
                seen_term = True
            if event.get("sessionKind") == "bg":
                is_bg = True
            content = event.get("message", {}).get("content", [])

            if role == "assistant":
                u = event.get("message", {}).get("usage", {}) or {}
                out = u.get("output_tokens", 0) or 0
                tok_out += out
                tok_total += ((u.get("input_tokens", 0) or 0) + out +
                              (u.get("cache_creation_input_tokens", 0) or 0) +
                              (u.get("cache_read_input_tokens", 0) or 0))
                seg = render_assistant(content)
                if not seg:
                    continue
                if speaker != "assistant":
                    parts.append(header("assistant"))
                    speaker = "assistant"
                for piece in seg:
                    if isinstance(piece, ToolRow) and piece.id:
                        rows[piece.id] = piece
                parts.extend(seg)
            else:
                text, results, images = split_user(content)
                # the terminal numbers each paste ([Image #4]) and lists the numbers of
                # the images this message carries, in order, in imagePasteIds
                ids = event.get("imagePasteIds") or []
                by_num, extra = {}, []
                for i, (mt, data) in enumerate(images):
                    name = save_image(mt, data)
                    if not name:
                        continue
                    imgs.add(name)
                    num = ids[i] if i < len(ids) else None
                    if isinstance(num, int) and f"[Image #{num}]" in text:
                        by_num[num] = name
                    else:
                        extra.append(name)
                if text or extra:
                    if speaker != "user":
                        parts.append(header("user"))
                        speaker = "user"
                    parts.append(render_user_text(text, by_num, extra))
                    if text:
                        last_user = text
                        if not first_user:
                            first_user = text
                # a tool's output goes INTO the row of the call that asked for it; one
                # whose call we never saw (a cut transcript) still shows on its own
                for tid, r, err in results:
                    row = rows.get(tid)
                    if row is not None and row.result is None:
                        row.result, row.error = r, err
                    elif r.strip():
                        parts.append(details("↳ פלט", r[:MAX_RESULT_CHARS], cls="tool result"))

    parts = [p.html() if isinstance(p, ToolRow) else p for p in parts]
    md = "\n\n".join(parts) if parts else "*ממתין לתשובה הראשונה…*"
    turns = sum(1 for p in parts if p.startswith('<h3 data-role='))
    snippet = plain_text(last_user)[:40] or "(תמונה)"
    ftitle = plain_text(first_user)[:38] or "(תמונה)"
    # unknown entrypoint (old transcripts) -> "terminal": not ours until proven otherwise.
    origin = ("mixed" if seen_web and seen_term else "web" if seen_web else "terminal")
    return md, turns, snippet, tok_total, tok_out, ftitle, last_ts, origin, is_bg, sorted(imgs)


def load_cache():
    try:
        with open(CACHE, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def write_atomic(path, text):
    # unique temp name in the SAME dir (os.replace is atomic only within a filesystem).
    # A fixed "<path>.tmp" was racy: main() is called from serve.py's 1s loop AND its
    # /new,/adopt,/close handler threads, so two concurrent writers to the same .tmp
    # could truncate each other and publish a half-written file. mkstemp gives each its own.
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".wtmp-")
    try:
        if isinstance(text, bytes):                  # an image pulled out of a transcript
            with os.fdopen(fd, "wb") as fh:
                fh.write(text)
        else:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


_main_lock = threading.Lock()   # serialize whole-scan runs (1s loop + handler-triggered)


def main():
    # one whole-scan at a time — serve.py fires this from its 1s loop and from the
    # /new,/adopt,/close handlers concurrently; without this they'd race on the shared
    # sessions.json / _cache.json writes (and redo the same work).
    with _main_lock:
        _run()


def _run():
    now = time.time()
    files = glob.glob(os.path.join(PROJECTS, "*", "*.jsonl"))
    # every session that has a transcript at all, before the window below drops the old
    # ones — so an owned placeholder can tell "never said a word" from "spoke long ago"
    has_transcript = {os.path.splitext(os.path.basename(f))[0] for f in files}
    # mtime on purpose here: it's the only signal available without reading the file, so
    # it stays the cheap prefilter/cap. A daemon-touched old job therefore still enters the
    # index — and then sorts by its REAL last message, i.e. way down in history.
    files = [f for f in files if now - os.path.getmtime(f) <= HISTORY_SECONDS]
    files.sort(key=os.path.getmtime, reverse=True)
    files = files[:MAX_SESSIONS]

    cache, new_cache = load_cache(), {}
    sessions, keep = [], set()
    live_ids = live_session_ids()   # exact set of sids live in a terminal (or None)
    live = live_counts() if live_ids is None else {}   # fallback count, only if needed
    # How we know what's open, so the page can SAY when it doesn't really know:
    #   exact   — the session ids a live process actually holds
    #   project — a terminal is open in this project, but not which session (top-K by
    #             recency, i.e. a guess)
    #   time    — no process signal at all; "spoke recently" (also a guess)
    # Presenting a guess as fact is what made dead background jobs look open for weeks.
    liveness = "exact" if live_ids is not None else ("project" if live else "time")
    used = {}                 # how many we've marked active per project so far
    try:
        with open(OWNED, encoding="utf-8") as fh:
            owned = json.load(fh)          # {id: {created, title}}
    except Exception:
        owned = {}
    try:
        with open(HIDDEN, encoding="utf-8") as fh:
            hidden = set(json.load(fh) or [])
    except Exception:
        hidden = set()
    seen_ids, hidden_now = set(), 0

    for path in files:
        sid = os.path.splitext(os.path.basename(path))[0]
        st = os.stat(path)
        mt = int(st.st_mtime)                       # whole seconds — display / sort / active window
        sig = f"{st.st_mtime_ns}:{st.st_size}"      # precise change key: catches sub-second writes
        mdname = f"s-{sid}.md"
        mdpath = os.path.join(BASE, mdname)

        # Hidden from history: skip BEFORE rendering — a hidden 2MB transcript must not be
        # re-rendered every second, and dropping it from `keep` reclaims its s-<id>.md too.
        # It comes back on its own if a live process picks the session up again (unknown
        # liveness counts as "not live", so hidden stays hidden); nothing is ever deleted
        # from ~/.claude/projects — /unhide brings it straight back.
        if sid in hidden and sid not in owned and not (live_ids and sid in live_ids):
            hidden_now += 1
            continue
        keep.add(mdname)

        c = cache.get(sid)
        # "last" in c: an entry written before that field existed re-renders once instead
        # of publishing a session with no real timestamp. "v": the render format changed
        # since (RENDER_VERSION). The pictures it points at must still be on disk.
        if (c and c.get("sig") == sig and os.path.exists(mdpath) and "last" in c
                and c.get("v") == RENDER_VERSION
                and all(os.path.exists(os.path.join(img_dir(), n)) for n in c.get("imgs", []))):
            snippet, turns = c["snippet"], c["turns"]
            tokens, out, title = c["tokens"], c.get("out", 0), c["title"]
            last, origin, bg, imgs = c["last"], c["origin"], c["bg"], c.get("imgs", [])
        else:
            try:
                md, turns, snippet, tokens, out, title, last, origin, bg, imgs = render(path)
            except Exception:
                continue
            write_atomic(mdpath, md)
        last = last or mt      # transcript has no timestamped message at all → file time

        # active = this exact session is held open by a live claude session process.
        # Fallbacks when the precise signal is unavailable: an open terminal in this
        # project (top-K by recency), else "spoke within ACTIVE_SECONDS".
        projdir = os.path.basename(os.path.dirname(path))
        guess = False          # is this session's "open" a guess rather than an observation?
        if live_ids is not None:
            is_active = sid in live_ids
        elif live:
            k = live.get(projdir, 0)
            is_active = used.get(projdir, 0) < k
            if is_active:
                used[projdir] = used.get(projdir, 0) + 1
            guess = is_active
        else:
            is_active = (now - last) <= ACTIVE_SECONDS   # last real message, not mtime
            guess = is_active
        if sid in owned:
            is_active = True   # browser chats stay "open" even when no process runs
            guess = False      # we own it — nothing is being guessed

        new_cache[sid] = {"sig": sig, "mtime": mt, "snippet": snippet, "turns": turns,
                          "tokens": tokens, "out": out, "title": title,
                          "last": last, "origin": origin, "bg": bg,
                          "v": RENDER_VERSION, "imgs": imgs}
        seen_ids.add(sid)
        sessions.append({
            "id": sid, "short": sid[:8],
            "project": project_label(os.path.dirname(path)),
            "snippet": snippet, "title": title, "mtime": mt, "turns": turns,
            "tokens": tokens, "out": out, "last": last, "origin": origin, "bg": bg,
            "active": is_active, "guess": guess, "owned": sid in owned, "md": mdname,
        })

    # owned chats with no transcript yet (just created via /new) → placeholder tab
    for oid, meta in owned.items():
        if oid in seen_ids:
            continue
        sessions.append({
            "id": oid, "short": oid[:8],
            "project": os.path.basename((meta.get("cwd") or "chat").rstrip("/")) or "chat",
            "snippet": "", "title": meta.get("title", "שיחה חדשה"),
            "mtime": meta.get("created", int(now)), "turns": 0,
            "tokens": 0, "out": 0, "last": meta.get("created", int(now)),
            "origin": "web", "bg": False,
            "active": True, "guess": False, "owned": True, "md": None,
            # no message was ever sent in it (a transcript older than the window still
            # counts as "spoke") — the page dims these and serve.py closes them after a day
            "empty": oid not in has_transcript,
        })
    sessions.sort(key=lambda s: s["last"], reverse=True)   # real activity, not file mtime

    # "hidden" = how many we actually held back this run (not the size of hidden.json,
    # which can list ids that already fell out of the window) → the page's restore button.
    # "page" = index.html's version (its mtime). The open page compares it with the one it
    # loaded and reloads itself when they differ, so a change to the page never needs a
    # manual refresh. It rides on this file, which the page fetches every second anyway.
    try:
        page = int(os.path.getmtime(os.path.join(BASE, "index.html")))
    except OSError:
        page = None
    write_atomic(INDEX, json.dumps({"generated": int(now), "hidden": hidden_now,
                                    "liveness": liveness, "page": page, "sessions": sessions},
                                   ensure_ascii=False))
    write_atomic(CACHE, json.dumps(new_cache, ensure_ascii=False))

    for f in glob.glob(os.path.join(BASE, "s-*.md")):
        if os.path.basename(f) not in keep:
            try:
                os.remove(f)
            except OSError:
                pass
    prune_images({n for c in new_cache.values() for n in c.get("imgs", [])}, now)


IMG_GRACE_SECONDS = 24 * 3600


def prune_images(wanted, now):
    """Drop pictures no listed session points at any more (it left the 7-day window or
    was hidden). A day's grace, so a session that blinks out of the index for a moment
    doesn't cost a rewrite; one that comes back later just writes its pictures again."""
    try:
        names = os.listdir(img_dir())
    except OSError:
        return
    for n in names:
        if n in wanted or n.startswith("."):
            continue
        p = os.path.join(img_dir(), n)
        try:
            if now - os.path.getmtime(p) > IMG_GRACE_SECONDS:
                os.remove(p)
        except OSError:
            pass


if __name__ == "__main__":
    main()
