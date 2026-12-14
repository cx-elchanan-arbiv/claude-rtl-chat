#!/usr/bin/env python3
"""V2 — bidirectional RTL chat. Independent copy of the mirror + a compose layer.

  * thread:   re-render sessions every second   (extract.main)
  * thread:   refresh Max usage every 5 minutes (usage.main, best-effort)
  * main:     serve this folder over http://127.0.0.1:7778
  * POST /new   -> create a browser-owned session id (no claude yet)
  * POST /send  -> run `claude -p` for {id,text}: --session-id (first) / --resume
                   (continue), serialized per id. Reply lands in the transcript and
                   the 1s render loop shows it RTL.

Fully self-contained — shares no files with V1; both only READ ~/.claude/projects.
"""
import base64
import glob
import http.server
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid

BASE = os.path.dirname(os.path.abspath(__file__))
PORT = 7778
# Who may talk to this server (2026-12-06). It runs Claude Code with no permission limits, so
# before this ANY web page open in Chrome could POST /send to it (CORS was "*") and read every
# conversation, and any process on this Mac could drive it. Now:
#   - Host must be one of ours      → a rebinding domain pointing at 127.0.0.1 is refused
#   - every POST needs an allowed Origin AND the secret key the page gets when it's served
#   - no CORS headers at all        → other origins can't read replies (or pass a preflight)
# The key lives OUTSIDE the served folder, so it can't be fetched as a static file.
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}", "chat.makeyvid.ai"}
ALLOWED_ORIGINS = {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}", "https://chat.makeyvid.ai"}
KEY_FILE = os.path.expanduser("~/Library/Application Support/claude-rtl-chat/key")


def load_key(path=None):
    """The secret every POST must carry. Made once, kept across restarts (0600)."""
    path = path or KEY_FILE
    try:
        with open(path, encoding="utf-8") as fh:
            k = fh.read().strip()
        if len(k) >= 32:
            return k
    except OSError:
        pass
    import secrets
    k = secrets.token_urlsafe(32)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(k)
    return k


KEY = None   # loaded in main (tests set it themselves)


def request_allowed(method, host, origin, key):
    """One rule for every request. GET: right Host. POST: right Host + Origin + key."""
    if (host or "").lower() not in ALLOWED_HOSTS:
        return False
    if method == "GET":
        return True
    import hmac
    return (origin in ALLOWED_ORIGINS and bool(KEY) and bool(key)
            and hmac.compare_digest(key, KEY))
OWNED = os.path.join(BASE, "owned.json")
# Sessions the user hid from the history strip. A VIEW list, not a delete: the transcripts
# stay in ~/.claude/projects exactly as Claude Code wrote them (they're that terminal's data
# too — resumable, and not ours to remove). extract.py skips these, /unhide brings them back.
HIDDEN = os.path.join(BASE, "hidden.json")
PROJECTS = os.path.expanduser("~/.claude/projects")

# launchd runs with a minimal PATH, so resolve claude absolutely + give it a real PATH.
CLAUDE_BIN = (os.path.expanduser("~/.local/bin/claude")
              if os.path.exists(os.path.expanduser("~/.local/bin/claude"))
              else (shutil.which("claude") or "claude"))
CHILD_PATH = (os.path.expanduser("~/.local/bin") + ":/opt/homebrew/bin:"
              "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin")

# Where browser-started chats run by default (can be overridden per chat in the UI).
DEFAULT_CWD = os.path.expanduser("~")
PROJECTS_PARENT = os.path.expanduser("~/Projects")   # offered in the dir picker
UPLOADS = os.path.join(BASE, "uploads")              # pasted/attached files land here
os.makedirs(UPLOADS, exist_ok=True)
# Nothing ever removed uploads, so every screenshot ever pasted was still on disk
# (187MB by 2026-07). sweep_uploads() prunes them once per startup. The trade-off is
# scroll-back fidelity: an image still linked from an old transcript 404s once it's
# gone. Lower to reclaim more aggressively; 0 disables the sweep entirely.
UPLOAD_RETENTION_DAYS = 90
UPLOAD_NAME_RE = re.compile(r"^[0-9a-f]{8}_")        # the prefix do_POST assigns — only ours

# Permission levels for browser-run Claude, chosen per-session (stored in owned.json).
# Headless `claude -p` can't prompt, so each level is a fixed set of pre-auth flags
# (forms per the official Claude Code docs: headless / permission-modes / permissions).
#   read = SAFE default: read/search/web only (allowedTools whitelist, comma-separated)
#   edit = auto-accept file edits + common fs commands (acceptEdits) — no arbitrary Bash
#   full = skip all prompts incl. Bash (bypassPermissions — the documented official flag);
#          also the only level that gets --chrome (headless browser control), since write
#          browser actions need bypassPermissions to clear the extension's consent gate.
# Gotcha: in -p mode a built-in tool that isn't pre-authed ABORTS the turn (no prompt).
#   MCP-server tools (e.g. Claude in Chrome) differ — a denied call returns an error
#   result the model recovers from, and read-only MCP tools bypass the allowedTools
#   whitelist — which is why --chrome is gated to "full" only (see run_claude).
PERM_MODES = {
    # "ro" (6.12.2026): REALLY read-only. dontAsk refuses anything not on the allow list, and
    # the tools that change things are removed outright (Agent too: a helper could run them).
    "ro": ["--permission-mode", "dontAsk",
           "--allowedTools", "Read,Grep,Glob,WebFetch,WebSearch,TodoWrite",
           "--disallowedTools", "Bash,Edit,Write,NotebookEdit,Agent,Task"],
    # "read" is the historic name of the DEFAULT level. It was never read-only: under the
    # user's global permission mode (auto) Claude runs commands here too. The page now calls
    # it "רגיל"; the key stays "read" so existing chats keep exactly what they had.
    "read": ["--allowedTools", "Read,Grep,Glob,WebFetch,WebSearch,TodoWrite"],
    "edit": ["--permission-mode", "acceptEdits"],
    "full": ["--permission-mode", "bypassPermissions"],
}
DEFAULT_PERM = "read"
# When adopting a terminal-started session, map its recorded permissionMode back
# onto our 3 levels (default/plan and anything unknown → the safe "read").
PERM_FROM_MODE = {"acceptEdits": "edit", "bypassPermissions": "full"}

# Model per browser-run chat (stored per-session in owned.json), mirroring perm.
# Aliases track the latest of each tier (`claude --help`: --model accepts an alias);
# "default" = no flag, i.e. let Claude Code use its own configured default. Only
# browser-owned chats are switchable — a mirrored terminal session runs under whatever
# model that terminal chose; we only read its transcript, so we can't set it.
MODELS = {"opus": ["--model", "opus"], "sonnet": ["--model", "sonnet"],
          "haiku": ["--model", "haiku"], "fable": ["--model", "fable"]}
DEFAULT_MODEL = "opus"   # also the fallback for any legacy chat whose stored model is gone

os.chdir(BASE)
sys.path.insert(0, BASE)
import extract  # noqa: E402

_owned_lock = threading.Lock()
_locks = {}            # id -> Lock (serialize sends per session)
_locks_guard = threading.Lock()

_status = {}           # id -> {state, started, detail, tokens} live "working" indicator
_status_lock = threading.Lock()

_procs = {}            # id -> running claude Popen (for /stop)
_procs_lock = threading.Lock()


def heal_transcript(sid):
    """Strip trailing invalid-JSON line(s) a prior kill may have left, so --resume
    doesn't choke. (Documented corruption risk of killing claude -p mid-write.)"""
    path = next(iter(glob.glob(os.path.join(PROJECTS, "*", f"{sid}.jsonl"))), None)
    if not path:
        return
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
    except Exception:
        return
    changed = False
    while lines:
        last = lines[-1].strip()
        if not last:
            lines.pop(); changed = True; continue
        try:
            json.loads(last); break
        except Exception:
            lines.pop(); changed = True
    if changed:
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.writelines(lines)
            print(f"[heal {sid[:8]}] trimmed trailing invalid line(s)", flush=True)
        except Exception:
            pass


def set_status(sid, **kw):
    with _status_lock:
        s = _status.setdefault(sid, {})
        for k, v in kw.items():
            if v is not None:
                s[k] = v


def tool_target(name, inp):
    """What a tool call is working ON, for the live line: "קורא קובץ: index.html" instead of
    a bare "קורא קובץ". Short and human, or "" when there's nothing worth showing.
    (Until 2026-11-21 the line showed only the tool, and between tools it rotated
    decorative verbs — "מהרהר… שוקל… מעבד…" — that looked like progress and weren't.)"""
    if not isinstance(inp, dict):
        return ""
    name = name or ""
    path = inp.get("file_path") or inp.get("notebook_path")
    if path:
        out = os.path.basename(str(path).rstrip("/"))
    elif name == "Bash":
        out = inp.get("description") or inp.get("command") or ""
    elif name in ("Grep", "Glob"):
        out = inp.get("pattern") or ""
    elif name == "WebFetch":
        from urllib.parse import urlparse
        url = str(inp.get("url") or "")
        out = urlparse(url).netloc or url
    elif name in ("WebSearch", "ToolSearch"):
        out = inp.get("query") or ""
    elif name in ("Agent", "Task"):
        out = inp.get("description") or ""
    elif name == "Skill":
        out = inp.get("skill") or ""
    elif name.startswith("mcp__"):
        out = inp.get("url") or inp.get("element") or inp.get("query") or ""
    else:
        out = ""
    out = " ".join(str(out).split())          # one line: no newlines from a multi-line command
    return out[:70] + "…" if len(out) > 70 else out


def clear_status(sid):
    with _status_lock:
        _status.pop(sid, None)


MAX_STEPS = 300   # the step list in the working card; older ones drop off the top


def add_step(sid, tool=None, target="", text="", t=None):
    """One line in the working card's step list: a tool call (what it works on) or a short
    line Claude wrote on the way. Before 6.12.2026 the page had one line that showed only
    the current tool, so you couldn't tell what had already happened."""
    step = {"t": t or time.time()}
    if tool:
        step["tool"], step["target"] = tool, target or ""
    else:
        line = " ".join((text or "").split())
        if not line:
            return
        step["text"] = line[:160] + ("…" if len(line) > 160 else "")
    with _status_lock:
        s = _status.get(sid)
        if s is None:
            return
        steps = s.setdefault("steps", [])
        steps.append(step)
        if len(steps) > MAX_STEPS:
            del steps[:len(steps) - MAX_STEPS]


def _iso_secs(ts):
    from datetime import datetime
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def steps_from_transcript(lines, since, seen=None):
    """From transcript lines (JSONL), the steps and output tokens of what happened after
    `since` (epoch secs). Used for a turn a previous server started — we have no stream for
    it, only the transcript Claude Code keeps writing. Pure, so it's testable."""
    steps, tokens = [], 0
    for line in lines:
        try:
            d = json.loads(line)
        except Exception:
            continue
        if d.get("type") != "assistant":
            continue
        t = _iso_secs(d.get("timestamp") or "")
        if t is None or t < since:
            continue
        m = d.get("message") or {}
        # one API message is written as several lines (one per block), each with the same
        # usage — count each message once
        mid = m.get("id")
        if seen is None or mid not in seen:
            tokens += ((m.get("usage") or {}).get("output_tokens") or 0)
            if seen is not None and mid:
                seen.add(mid)
        for b in m.get("content") or []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use":
                steps.append({"t": t, "tool": b.get("name"),
                              "target": tool_target(b.get("name"), b.get("input"))})
            elif b.get("type") == "text":
                line_ = " ".join((b.get("text") or "").split())
                if line_:
                    steps.append({"t": t, "text": line_[:160] + ("…" if len(line_) > 160 else "")})
    return steps, tokens


def interrupted_path(sid):
    return os.path.join(BASE, f"s-{sid}.interrupted")


def clear_interrupted(sid):
    try:
        os.remove(interrupted_path(sid))
    except OSError:
        pass


def _write_interrupted(sid, text):
    try:
        with open(interrupted_path(sid), "w", encoding="utf-8") as f:
            f.write(text)
    except Exception:
        pass


def save_interrupted(sid, text):
    """Safety net: when a turn dies mid-reply (API error / kill / crash), the streamed
    text was only ever live in /status and never reached the transcript. Persist it so
    the browser can still show it instead of silently losing the reply."""
    text = (text or "").strip()
    if text:
        _write_interrupted(sid, text)


# First line of the interrupted file when the turn failed outright. index.html keys on this
# exact marker to show "השליחה נכשלה" instead of "התשובה נקטעה" — change both or neither.
SEND_FAILED_MARK = "[send-failed]"


def stopped_by_user(rc):
    """Was this exit our own /stop rather than a failure? SIGTERM shows up as -15 from
    Popen, or as 143 when claude reports the signal itself. Pressing ⏹ must not raise a
    "השליחה נכשלה" block."""
    return rc in (-15, 143)


# What kind of failure a turn hit, from the text of the error. The page turns the kind
# into plain Hebrew (what happened, is the message safe, what to do) and only then shows
# the raw text, folded away. Until 2026-11-22 a lost connection read "ההודעה לא נשלחה" +
# "claude יצא בלי הודעת שגיאה" — both false: the message was saved in the transcript, and
# claude had said exactly what was wrong, on stdout rather than stderr.
_OFFLINE_HINTS = ("enotfound", "can't reach the api", "cannot reach the api", "econnrefused",
                  "etimedout", "econnreset", "eai_again", "getaddrinfo", "fetch failed",
                  "network", "socket hang up", "connection error")


def classify_failure(text):
    t = (text or "").lower()
    if any(h in t for h in _OFFLINE_HINTS):
        return "offline"
    if "overloaded" in t or " 529" in t:
        return "busy"
    if "rate limit" in t or "usage limit" in t or " 429" in t:
        return "limit"
    if t.startswith("api error"):
        return "api"
    return "other"


def api_error_text(event):
    """claude's own "API Error: …" line from a stream-json event, or "". It arrives as the
    text of an assistant message and again in the final result event."""
    t = event.get("type")
    if t == "result" and event.get("is_error"):
        r = event.get("result")
        return r.strip() if isinstance(r, str) and r.strip().startswith("API Error") else ""
    if t == "assistant":
        for blk in ((event.get("message") or {}).get("content") or []):
            if isinstance(blk, dict) and blk.get("type") == "text":
                txt = (blk.get("text") or "").strip()
                if txt.startswith("API Error"):
                    return txt
    return ""


def internet_ok(timeout=3.0):
    """Can we reach the Claude API at all? One TCP connect (DNS included), checked before a
    send so a message never goes out into a dead network: claude would retry for ~3 minutes
    and then fail anyway. Fails OPEN (True) whenever it can't judge — a proxy in the way,
    an odd base URL — so this can only ever save a wait, never block a working send."""
    if any(os.environ.get(k) for k in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")):
        return True
    from urllib.parse import urlparse
    base = os.environ.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com"
    u = urlparse(base)
    host = u.hostname
    if not host:
        return True
    port = u.port or (443 if u.scheme != "http" else 80)
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return True
    except (socket.gaierror, socket.timeout, ConnectionError, OSError):
        return False
    except Exception:
        return True


def save_failure(sid, partial, rc, stderr_text, api_error=""):
    """Show the user WHY a turn died. claude's stderr used to go to /dev/null, so a turn
    that failed before emitting a single token looked identical to a turn that finished
    with nothing to say: the browser flashed "התחיל… הסתיים" and left an unanswered message
    on screen. Only /tmp/rtl-chat.log knew, in the form of a bare `rc=1`.

    Real cases this covers: resuming a session a background agent still holds (claude
    refuses outright), DNS/API failures during an outage, and a bad flag. The reason
    reaches the page through the same channel the interrupted-reply block already uses."""
    lines = [ln.rstrip() for ln in (stderr_text or "").splitlines() if ln.strip()]
    tail = "\n".join(filter(None, [api_error, "\n".join(lines[-8:])]))[:1500] or \
        "(claude יצא בלי הודעת שגיאה — ראה את לוג השרת)"
    kind = classify_failure(api_error or tail)
    blocks = [f"{SEND_FAILED_MARK} rc={rc} kind={kind}", "", tail]
    partial = (partial or "").strip()
    if partial:
        blocks += ["", "— מה שכן הוזרם לפני הכישלון —", partial]
    _write_interrupted(sid, "\n".join(blocks))


def _lock_for(sid):
    with _locks_guard:
        if sid not in _locks:
            _locks[sid] = threading.Lock()
        return _locks[sid]


def read_owned():
    try:
        with open(OWNED, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def write_owned(d):
    tmp = OWNED + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(d, fh, ensure_ascii=False)
    os.replace(tmp, OWNED)


# A browser tab nobody ever wrote in closes itself after a day. Owned tabs count as "open"
# forever (no process has to hold them), so empty ones from months ago piled up into the
# "12 פעילים" that made it look like a dozen Claudes were still running (2026-11-21).
EMPTY_TAB_SECONDS = 24 * 3600


def close_empty_owned(now=None):
    """Close owned chats that were created over EMPTY_TAB_SECONDS ago and never got a
    message: no transcript anywhere under ~/.claude/projects. A chat with a transcript,
    however old, is never touched, and neither is one with a send in flight. Nothing is
    deleted: it only stops being browser-owned. Returns the ids it closed."""
    now = time.time() if now is None else now
    with _procs_lock:
        running = set(_procs)
    closed = []
    with _owned_lock:
        d = read_owned()
        for sid, meta in list(d.items()):
            created = (meta or {}).get("created")
            if not created or now - created < EMPTY_TAB_SECONDS or sid in running:
                continue
            if glob.glob(os.path.join(PROJECTS, "*", sid + ".jsonl")):
                continue
            del d[sid]
            closed.append(sid)
        if closed:
            write_owned(d)
    return closed


_hidden_lock = threading.Lock()


def read_hidden():
    try:
        with open(HIDDEN, encoding="utf-8") as fh:
            return list(json.load(fh) or [])
    except Exception:
        return []


def write_hidden(ids):
    tmp = HIDDEN + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(ids, fh, ensure_ascii=False)
    os.replace(tmp, HIDDEN)


def can_hide(sid):
    """Only a CLOSED chat may be hidden. An owned one has its own ✕ (close → it drops to
    history, where hiding it becomes available); hiding it there would make a chat we still
    hold — and can still send to — vanish from every strip."""
    with _owned_lock:
        return sid not in read_owned()


def transcript_exists(sid):
    return bool(glob.glob(os.path.join(PROJECTS, "*", f"{sid}.jsonl")))


def session_meta_from_transcript(sid):
    """Read (cwd, permissionMode) from a session's transcript — every Claude Code
    event records its cwd, so an adopted terminal session resumes in the right dir."""
    path = next(iter(glob.glob(os.path.join(PROJECTS, "*", f"{sid}.jsonl"))), None)
    cwd = perm = None
    if not path:
        return cwd, perm
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                cwd = cwd or e.get("cwd")
                perm = perm or e.get("permissionMode")
                if cwd and perm:
                    break
    except Exception:
        pass
    return cwd, perm


def run_claude(sid, text):
    """Stream claude -p; reply still lands in the transcript (rendered by the mirror),
    while stdout stream-json events drive the live 'working' indicator (_status)."""
    owned = read_owned().get(sid) or {}
    cwd = owned.get("cwd") or DEFAULT_CWD
    if not os.path.isdir(cwd):
        cwd = DEFAULT_CWD
    perm_flags = PERM_MODES.get(owned.get("perm"), PERM_MODES[DEFAULT_PERM])
    first = not transcript_exists(sid)
    if not first:
        heal_transcript(sid)   # safety net: a prior /stop may have left a half-written line
    sess = ["--session-id", sid] if first else ["--resume", sid]
    # --chrome (the "Claude in Chrome" bridge) only for "full" sessions: it's the only
    # level whose bypassPermissions can actually drive the browser headlessly. In
    # read/edit, write browser actions hit the extension's own "requires permission"
    # gate anyway, so we skip loading the 22 browser tools into their context (and the
    # bridge-connect cost) — verified: --chrome works fine in headless `claude -p`.
    chrome_flag = ["--chrome"] if owned.get("perm") == "full" else []
    model_flags = MODELS.get(owned.get("model"), MODELS[DEFAULT_MODEL])   # per-chat model; built each turn → live switch
    # Marker so the model can reliably tell "this turn came via the web UI" (any cwd)
    # vs. a terminal/other invocation of the same session, which won't carry this flag.
    runtime_marker = ("[runtime] הבקשה הזו הגיעה דרך claude-rtl-chat — "
                      "ממשק הווב המקומי של אלחנן (serve.py, פורט 7778). "
                      "בקשות מהטרמינל או מכל מקור אחר לא נושאות את השורה הזו.")
    cmd = [CLAUDE_BIN, "-p", text, *sess, "--add-dir", UPLOADS,
           "--append-system-prompt", runtime_marker,
           "--output-format", "stream-json", "--include-partial-messages", "--verbose",
           *model_flags, *chrome_flag, *perm_flags]
    env = os.environ.copy()
    env["PATH"] = CHILD_PATH
    set_status(sid, state="thinking", started=time.time(), detail=None, tokens=0, target="",
               model=owned.get("model") or DEFAULT_MODEL, steps=[])
    clear_interrupted(sid)   # this retry supersedes any earlier crashed attempt
    partial = [""]   # live assistant text for this turn, streamed to the browser via /status
    # output tokens for the WHOLE turn. message_delta counts only its own API message, so the
    # line used to show the last step's count and sat frozen on it through the next one.
    tok = {"done": 0, "cur": 0}
    api_err = [""]   # claude's own "API Error: …" line, if the API failed under it
    ok = False       # did the turn finish cleanly? if not, we keep the streamed text
    rc = None        # claude's exit code, for the failure block
    # stderr to a temp FILE, not a pipe: we're busy draining stdout for the whole run, and
    # an unread stderr pipe that fills its buffer would deadlock the child mid-turn.
    err_fh = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
    try:
        # start_new_session: run claude in its OWN process group/session so a restart
        # of THIS server (launchd kickstart of com.elchanan.rtl-chat) only kills serve.py
        # and leaves the in-flight turn running to finish writing the transcript — instead
        # of killing the reply mid-write. (Classic self-restart footgun: asking the chat to
        # restart its own server used to nuke the very turn that issued the command.) /stop
        # still works: we SIGTERM the proc directly, not via serve.py's group.
        proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE,
                                stderr=err_fh, text=True, env=env,
                                start_new_session=True)
        with _procs_lock:
            _procs[sid] = proc
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except Exception:
                continue
            api_err[0] = api_error_text(e) or api_err[0]
            if e.get("type") == "assistant":
                # the finished message, tool inputs complete: say what each tool works on
                for blk in ((e.get("message") or {}).get("content") or []):
                    if isinstance(blk, dict) and blk.get("type") == "tool_use":
                        tgt = tool_target(blk.get("name"), blk.get("input"))
                        set_status(sid, state="tool", detail=blk.get("name"), target=tgt)
                        add_step(sid, tool=blk.get("name"), target=tgt)
                    elif isinstance(blk, dict) and blk.get("type") == "text":
                        add_step(sid, text=blk.get("text"))
                continue
            if e.get("type") != "stream_event":
                continue
            ev = e.get("event") or {}
            et = ev.get("type")
            if et == "message_start":
                partial[0] = ""
                tok["done"] += tok["cur"]
                tok["cur"] = 0
                set_status(sid, partial="")
            elif et == "content_block_start":
                cb = ev.get("content_block") or {}
                bt = cb.get("type")
                if bt == "thinking":
                    set_status(sid, state="thinking", detail=None, target="")
                elif bt == "text":
                    set_status(sid, state="responding", detail=None, target="")
                elif bt == "tool_use":
                    set_status(sid, state="tool", detail=cb.get("name"), target="")
            elif et == "content_block_delta":
                delta = ev.get("delta") or {}
                if delta.get("type") == "text_delta" and delta.get("text"):
                    partial[0] += delta["text"]
                    set_status(sid, partial=partial[0])
            elif et == "message_delta":
                u = ev.get("usage") or {}
                if u.get("output_tokens"):
                    tok["cur"] = u["output_tokens"]
                    set_status(sid, tokens=tok["done"] + tok["cur"])
        proc.wait(timeout=600)
        rc = proc.returncode
        ok = rc in (0, None) and not api_err[0]   # an API error is a failure even on rc=0
        if not ok:
            print(f"[send {sid[:8]}] rc={rc}", flush=True)
    except Exception as e:
        print(f"[send {sid[:8]}] error: {e}", flush=True)
    finally:
        with _procs_lock:
            _procs.pop(sid, None)
        err_text = ""
        try:
            err_fh.seek(0)
            err_text = err_fh.read()
        except Exception:
            pass
        try:
            err_fh.close()
        except Exception:
            pass
        if not ok:
            # /stop is a user action, not a failure: it keeps the old behaviour — save the
            # streamed partial, say nothing about errors.
            if stopped_by_user(rc):
                save_interrupted(sid, partial[0])
            else:
                save_failure(sid, partial[0], rc, err_text, api_err[0])
        clear_status(sid)


_SESS_ARG = re.compile(r"--(?:session-id|resume)\s+([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")
_orphans = {}   # sid -> pid of a turn a PREVIOUS server started, still running (see below)


def _etime_secs(t):
    """ps etime "[[dd-]hh:]mm:ss" -> seconds."""
    days, _, rest = t.strip().rpartition("-")
    parts = [int(x) for x in rest.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    h, m, sec = parts
    return (int(days) if days else 0) * 86400 + h * 3600 + m * 60 + sec


def find_running_turns(ps_text, owned_ids):
    """From `ps -Ao pid=,etime=,command=` output: {sid: (pid, secs)} for every `claude -p`
    turn of one of OUR chats. Pure, so it's testable."""
    out = {}
    for line in ps_text.splitlines():
        bits = line.split(None, 2)
        if len(bits) < 3 or not bits[0].isdigit():
            continue
        pid, et, cmd = bits
        argv0 = cmd.split(None, 1)[0]
        if os.path.basename(argv0) != "claude" or " -p " not in cmd:
            continue
        m = _SESS_ARG.findall(cmd)
        sid = next((x for x in reversed(m) if x in owned_ids), None)
        if sid:
            try:
                out[sid] = (int(pid), _etime_secs(et))
            except ValueError:
                pass
    return out


def adopt_running_turns(ps=None):
    """A restart of this server (restart.sh, a code change) does NOT kill a running turn —
    claude runs in its own session (start_new_session) — but the live "עובד…" line lived
    only in the old server's memory, so the chat looked finished with no answer (6.12.2026).
    On start: find those turns, show them as working again, hold the chat's send lock so a
    new message queues behind them as usual, and clear the line when the process ends."""
    if ps is None:                       # (tests hand in their own ps text)
        try:
            ps = subprocess.run(["ps", "-Ao", "pid=,etime=,command="],
                                capture_output=True, text=True, timeout=4).stdout
        except Exception:
            return
    with _owned_lock:
        owned = set(read_owned())
    for sid, (pid, secs) in find_running_turns(ps, owned).items():
        threading.Thread(target=_watch_orphan, args=(sid, pid, secs), daemon=True).start()


def _watch_orphan(sid, pid, secs):
    with _lock_for(sid):
        _orphans[sid] = pid
        started = time.time() - secs
        with _owned_lock:
            model = (read_owned().get(sid) or {}).get("model") or DEFAULT_MODEL
        set_status(sid, state="working", started=started, detail=None, tokens=0, target="",
                   model=model, steps=[])
        path = next(iter(glob.glob(os.path.join(PROJECTS, "*", sid + ".jsonl"))), None)
        pos, tokens, seen = 0, 0, set()
        try:
            while True:
                if path:   # what it did so far, then whatever it adds, from the transcript
                    try:
                        with open(path, "rb") as fh:
                            fh.seek(pos)
                            chunk = fh.read()
                        cut = chunk.rfind(b"\n") + 1          # whole lines only
                        if cut:
                            pos += cut
                            steps, tk = steps_from_transcript(
                                chunk[:cut].decode("utf-8", "replace").splitlines(), started, seen)
                            tokens += tk
                            with _status_lock:
                                st = _status.get(sid)
                                if st is not None:
                                    st.setdefault("steps", []).extend(steps)
                                    del st["steps"][:-MAX_STEPS]
                                    st["tokens"] = tokens
                                    last = next((x for x in reversed(st["steps"]) if x.get("tool")), None)
                                    if last:
                                        st["state"], st["detail"], st["target"] = "tool", last["tool"], last["target"]
                    except OSError:
                        pass
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                except PermissionError:
                    pass
                time.sleep(2)
        finally:
            _orphans.pop(sid, None)
            clear_status(sid)
            try:
                extract.main()   # show the answer at once
            except Exception:
                pass


def handle_send(sid, text):
    with _lock_for(sid):   # one run per session at a time
        run_claude(sid, text)


def list_dirs():
    """Folders offered in the new-chat picker: home + ~/Projects/* subdirs."""
    out = [{"path": os.path.expanduser("~"), "label": "🏠 בית (~)"}]
    try:
        for name in sorted(os.listdir(PROJECTS_PARENT)):
            p = os.path.join(PROJECTS_PARENT, name)
            if os.path.isdir(p) and not name.startswith("."):
                out.append({"path": p, "label": "📁 " + name})
    except Exception:
        pass
    return out


class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _cors(self):
        # No cross-origin access any more (was "*"; see ALLOWED_ORIGINS). Kept as a no-op
        # so the call sites stay put.
        pass

    def _refuse(self):
        body = b'{"error": "forbidden"}'
        self.send_response(403)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        # A CORS preflight only comes from another origin, and none is allowed.
        return self._refuse()

    def do_GET(self):
        if not request_allowed("GET", self.headers.get("Host"), None, None):
            return self._refuse()
        p = self.path.split("?")[0]
        if p in ("/", "/index.html"):
            # the page gets the key baked in; it adds it to every POST it makes
            with open(os.path.join(BASE, "index.html"), encoding="utf-8") as fh:
                html = fh.read().replace("__CHAT_KEY__", KEY or "")
            data = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return self.wfile.write(data)
        if p == "/dirs":
            return self._json(200, {"dirs": list_dirs()})
        if p == "/status":
            with _status_lock:
                return self._json(200, dict(_status))
        if p == "/interrupted":
            # crashed-reply text for a chat, polled every tick. Serve it via an endpoint
            # that ALWAYS returns 200 (empty when there's no file) instead of letting the
            # browser fetch a usually-absent static file and spam the console with 404s.
            from urllib.parse import parse_qs, urlparse
            sid = (parse_qs(urlparse(self.path).query).get("id") or [""])[0]
            text = ""
            if sid:
                try:
                    with open(interrupted_path(sid), encoding="utf-8") as fh:
                        text = fh.read()
                except OSError:
                    text = ""
            body = text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._cors()
            self.end_headers()
            return self.wfile.write(body)
        return super().do_GET()

    def do_POST(self):
        if not request_allowed("POST", self.headers.get("Host"), self.headers.get("Origin"),
                               self.headers.get("X-Chat-Key")):
            return self._refuse()
        n = int(self.headers.get("Content-Length", 0) or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._json(400, {"error": "bad json"})

        if self.path == "/new":
            sid = str(uuid.uuid4())
            cwd = body.get("cwd") or DEFAULT_CWD
            if not os.path.isdir(cwd):
                cwd = DEFAULT_CWD
            perm = body.get("perm")
            if perm not in PERM_MODES:
                perm = DEFAULT_PERM
            model = body.get("model")
            if model not in MODELS:
                model = DEFAULT_MODEL
            with _owned_lock:
                d = read_owned()
                d[sid] = {"created": int(time.time()), "title": "שיחה חדשה",
                          "cwd": cwd, "perm": perm, "model": model}
                write_owned(d)
            try:
                extract.main()   # surface the placeholder immediately (no 1s wait)
            except Exception:
                pass
            return self._json(200, {"id": sid, "cwd": cwd, "perm": perm})

        if self.path == "/perm":                  # switch a chat's permission level mid-conversation
            sid = body.get("id")
            perm = body.get("perm")
            if perm not in PERM_MODES:
                return self._json(400, {"error": "bad perm"})
            with _owned_lock:
                d = read_owned()
                if sid not in d:                  # only browser-owned chats are switchable
                    return self._json(403, {"error": "not an owned session"})
                d[sid]["perm"] = perm
                write_owned(d)
            return self._json(200, {"status": "ok", "perm": perm})

        if self.path == "/model":                  # switch a chat's model mid-conversation
            sid = body.get("id")
            model = body.get("model")
            if model not in MODELS:
                return self._json(400, {"error": "bad model"})
            with _owned_lock:
                d = read_owned()
                if sid not in d:                  # only browser-owned chats are switchable
                    return self._json(403, {"error": "not an owned session"})
                d[sid]["model"] = model
                write_owned(d)
            return self._json(200, {"status": "ok", "model": model})

        if self.path == "/adopt":                  # take over a terminal-started session
            sid = body.get("id")
            if not sid or not transcript_exists(sid):
                return self._json(404, {"error": "no such session"})
            with _owned_lock:
                if sid in read_owned():
                    return self._json(200, {"status": "already-owned"})
            cwd, mode = session_meta_from_transcript(sid)
            if not cwd or not os.path.isdir(cwd):
                cwd = DEFAULT_CWD
            # HARD stop (not forceable): a background agent is holding this exact session,
            # and `claude -p --resume` refuses those — "currently running as a background
            # agent (bg)". Adopting would hand over a chat box whose every send is
            # guaranteed to fail, which is exactly what happened on 2026-07-30: six silent
            # rc=1 sends before anyone knew why. Read-only mirroring keeps working.
            try:
                if sid in extract.live_bg_ids():
                    return self._json(409, {"warning": "bg-running", "cwd": cwd})
            except Exception:
                pass                      # can't tell → fall through; a failed send now says why
            # safety: a live `claude` terminal in this project + a browser send would
            # have two processes resume the same transcript. Warn unless forced.
            if not body.get("force"):
                try:
                    if extract.live_counts().get(cwd.replace("/", "-"), 0) > 0:
                        return self._json(409, {"warning": "live-terminal", "cwd": cwd})
                except Exception:
                    pass
            perm = PERM_FROM_MODE.get(mode, DEFAULT_PERM)
            with _owned_lock:
                d = read_owned()
                d[sid] = {"created": int(time.time()), "title": "שיחה מאומצת",
                          "cwd": cwd, "perm": perm, "adopted": True}
                write_owned(d)
            try:
                extract.main()   # surface it as owned (writable + closable) at once
            except Exception:
                pass
            return self._json(200, {"status": "adopted", "cwd": cwd, "perm": perm})

        if self.path == "/upload":
            name = os.path.basename(body.get("name") or "file")
            data = body.get("data") or ""
            if "," in data:                       # strip data: URL prefix if present
                data = data.split(",", 1)[1]
            safe = re.sub(r"[^A-Za-z0-9._-]", "_", name) or "file"
            dest = os.path.join(UPLOADS, f"{uuid.uuid4().hex[:8]}_{safe}")
            try:
                with open(dest, "wb") as fh:
                    fh.write(base64.b64decode(data))
            except Exception as e:
                return self._json(400, {"error": f"bad upload: {e}"})
            return self._json(200, {"path": dest, "name": name})

        if self.path == "/close":
            sid = body.get("id")
            clear_interrupted(sid)        # drop any saved crashed-reply text
            with _owned_lock:
                d = read_owned()
                if sid in d:
                    del d[sid]            # no longer browser-owned → drops to history
                    write_owned(d)
            try:
                extract.main()
            except Exception:
                pass
            return self._json(200, {"status": "closed"})

        if self.path in ("/hide", "/unhide", "/unhide-all"):
            # Hide/restore in the history strip. Nothing is deleted — see HIDDEN above.
            sid = body.get("id")
            with _hidden_lock:
                ids = read_hidden()
                if self.path == "/unhide-all":
                    ids = []
                elif not sid:
                    return self._json(400, {"error": "missing id"})
                elif self.path == "/hide":
                    if not can_hide(sid):
                        return self._json(400, {"error": "close it first (it's owned)"})
                    if sid not in ids:
                        ids.append(sid)
                else:
                    ids = [i for i in ids if i != sid]
                write_hidden(ids)
            try:
                extract.main()   # apply to sessions.json at once, no 1s wait
            except Exception:
                pass
            return self._json(200, {"status": "ok", "hidden": len(ids)})

        if self.path == "/dismiss-interrupted":   # user acknowledged the crashed-reply block
            clear_interrupted(body.get("id"))
            return self._json(200, {"status": "ok"})

        if self.path == "/stop":
            sid = body.get("id")
            with _procs_lock:
                proc = _procs.get(sid)
            if proc and proc.poll() is None:
                proc.terminate()              # SIGTERM (graceful); run loop will clean up
                return self._json(200, {"status": "stopping"})
            opid = _orphans.get(sid)          # a turn a previous server started
            if opid:
                try:
                    os.kill(opid, signal.SIGTERM)
                    return self._json(200, {"status": "stopping"})
                except OSError:
                    pass
            return self._json(200, {"status": "not-running"})

        if self.path == "/send":
            sid, text = body.get("id"), (body.get("text") or "").strip()
            files = body.get("files") or []
            if not sid or (not text and not files):
                return self._json(400, {"error": "missing id/text"})
            with _owned_lock:                      # only browser-owned chats are writable
                if sid not in read_owned():
                    return self._json(403, {"error": "not an owned session"})
            if not internet_ok():
                # refuse NOW, before claude writes the message into the transcript: the page
                # keeps it in the box (with its files) and says why
                return self._json(503, {"error": "offline"})
            if files:
                refs = ", ".join(files)
                text = (text + f"\n\n[קבצים מצורפים — קרא אותם עם הכלי Read: {refs}]").strip()
            threading.Thread(target=handle_send, args=(sid, text), daemon=True).start()
            return self._json(200, {"status": "started"})

        self._json(404, {"error": "not found"})


class Server(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def extract_loop():
    n = 0
    while True:
        if n % 60 == 0:                   # once a minute is plenty for a one-day rule
            try:
                closed = close_empty_owned()
                if closed:
                    print("closed empty tabs:", ", ".join(c[:8] for c in closed), flush=True)
            except Exception as e:
                print("close_empty_owned error:", e, flush=True)
        n += 1
        try:
            extract.main()
        except Exception as e:
            print("extract error:", e, flush=True)
        time.sleep(1)


def usage_loop():
    try:
        import usage
    except Exception:
        return
    while True:
        try:
            usage.main()
        except Exception as e:
            print("usage error:", e, flush=True)
        time.sleep(300)


def sweep_uploads():
    """Delete uploads past the retention window. Only touches files this server named."""
    if UPLOAD_RETENTION_DAYS <= 0:
        return
    cutoff = time.time() - UPLOAD_RETENTION_DAYS * 86400
    gone = freed = 0
    for name in os.listdir(UPLOADS):
        if not UPLOAD_NAME_RE.match(name):
            continue                                 # not ours (hand-placed file) — never touch it
        p = os.path.join(UPLOADS, name)
        try:
            if not os.path.isfile(p):
                continue
            size = os.path.getsize(p)
            if os.path.getmtime(p) >= cutoff:
                continue
            os.remove(p)
        except OSError:
            continue                                 # racing with a live upload — leave it
        gone, freed = gone + 1, freed + size
    if gone:
        print(f"uploads sweep: removed {gone} file(s) older than "
              f"{UPLOAD_RETENTION_DAYS}d ({freed / 1e6:.0f} MB)", flush=True)


def main():
    sweep_uploads()
    threading.Thread(target=extract_loop, daemon=True).start()
    adopt_running_turns()
    threading.Thread(target=usage_loop, daemon=True).start()
    global KEY
    KEY = load_key()
    print(f"RTL chat (V2) serving on http://127.0.0.1:{PORT}", flush=True)
    Server(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
