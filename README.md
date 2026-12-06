# Claude RTL Chat 🪞💬

A local web app that **mirrors AND drives** your **Claude Code** sessions from the
browser, rendered **right-to-left** for comfortable Hebrew / Arabic / Farsi.

It started as a read-only RTL mirror and grew into a full **bidirectional chat**:
read any session, and start new ones you type into — all from the browser.

Everything runs locally. Your conversations never leave your machine.

---

## Features

- **RTL rendering** — right-aligned Hebrew/Arabic; code blocks & tables stay LTR.
- **Chat list on the right** — a scrollable column (drag its edge to resize) with one
  dropdown on top: which list (open / history / both) × from where (all / browser /
  terminal), each option with its count, remembered across restarts. Every chat carries a
  small "דפדפן" / "טרמינל" label. Closed-by-accident sessions are recoverable from
  history. ⌨️ marks a chat a live `claude` process holds, ⏳ one answering now; a tab
  that never got a message is dimmed and closes itself after a day.
- **Honest status line** — "answering now · terminal open · browser tabs", counted
  separately, so an idle browser tab never reads as something running.
- **Real open-terminal detection** — "active" means an actually-running `claude`
  process (via live processes + cwd), not a time guess.
- **Bidirectional chat** — `➕ new chat` + a compose box that drives a headless
  `claude -p` session (`--session-id` / `--resume`), reply rendered RTL.
  - **Per-chat folder picker** (which project the chat runs in; default `~`).
  - **Files & images** — attach (📎), paste, or drag-and-drop, with image previews.
  - **Live working indicator** — 🤔 thinking / ✍️ writing / 🔧 the tool and what it works
    on (`קורא קובץ: serve.py`), elapsed + the whole reply's tokens.
  - **⏹ Stop** — SIGTERM the run (heal-transcript safety net), then continue.
  - **Honest failures** — no internet → the send is refused in ~2s and the message stays in
    the box with its files. A turn that fails mid-way says what happened in plain Hebrew
    (no internet / server busy / usage limit), whether the message is safe, and offers
    "🔄 נסה שוב"; the raw error is folded underneath.
  - **Close (✕)** a chat → moves it to history.
- **Readable tool blocks** — each tool call is ONE collapsible row with its output inside
  (like the terminal's `Bash(…) ⎿ output`), ❌ when it failed, ⏳ while it runs. All the
  calls of a reply fold under a single row — "🧰 12 פעולות · 📖 4 · 💻 6" — with the short
  progress lines between them; the answer, plans and questions stay in view. An open fold
  stays open while the reply keeps writing.
- **Pictures and pastes** — screenshots pasted in a terminal chat show as the pictures
  themselves (written out of the transcript to `img/`), files attached here as thumbnails,
  and the terminal's pasted text as a "📋 הודבק" quote box instead of raw tags.
- **Attachments stay with their chat** — saved per chat like the text draft, so switching
  chats or reloading the page never moves or drops them.
- **Each browser tab is its own place** — a tab keeps its chat and, per chat, where you
  scrolled to, through a refresh and the page's self-reload (sessionStorage); a new tab
  opens on the chat you picked last. Switching chats renders at once. The tab's title and
  icon say the name and state of the chat it shows. Two tabs on one chat keep the draft and
  files in step, so a text sent from one doesn't linger in the other.
- **Long messages fold** — a message of yours over 30 lines shows its first and last 10
  lines with "⋯ עוד כ-N שורות" between; opened, "▲ קפל" sits at its top and bottom.
- **📋 Copy the answer** — a reply's copy button takes the answer only (what Claude wrote
  after its last tool call), like Claude.ai / ChatGPT; Shift+click copies everything, tool rows
  included. Tables paste as tables.
- **🌐 My sites** — a button beside 📝 משימות opens your own sites, grouped, each opening in a
  new tab; a site on this Mac shows green when it answers, gray when it's off. The list is
  `sites.json` (read on every open, so an edit shows without a reload; kept out of git).
- **Footer** — per-session token counter + real Claude Max usage % (via Chrome cookie).
- **Runs forever** — a `launchd` agent keeps it alive across logout/restart.

## How it works

```
~/.claude/projects/**/*.jsonl   ← Claude Code writes sessions here
        │
  extract.py (1s loop)          → sessions.json (index) + s-<id>.md (per session)
  usage.py   (5 min)            → usage.json  (real Max %, via Chrome cookie)
  serve.py   (one process)      → http://127.0.0.1:7778  +  POST /new /send /stop /upload
  index.html                    → the RTL page you read & type in
```

## Requirements
- **macOS**, **Python 3**, **Claude Code** logged in.
- For the Max-% only: **Chrome** logged into claude.ai + `pycryptodome` (auto-installed).

## Install
```bash
git clone https://github.com/<you>/claude-rtl-chat.git
cd claude-rtl-chat
./install.sh        # launchd agent on http://127.0.0.1:7778
```

## Tests
```bash
python3 tests/run.py     # no dependencies; node needed for the browser-side tests
```
See [tests/README.md](tests/README.md) — each file documents the production bug it
guards against.

## Privacy & safety
- 100% local (`127.0.0.1`). Nothing is uploaded.
- Conversations, uploads, usage and personal notes are git-ignored — never committed.
- Browser-driven chats run Claude with a **safe default permission set** (read/plan
  only). Widen it (Edit/Bash) in `serve.py`'s `PERM` at your own discretion.

## License
MIT — see [LICENSE](LICENSE).
