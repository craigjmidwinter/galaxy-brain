#!/usr/bin/env python3
"""_stem_chat: a session's conversation as TEXT, one page at a time, for the eye door's GET /api/chat/<session>.

Claude Code draws full-screen, so tmux keeps no history of it; the conversation is in the session's transcript
file. That file holds far more than the chat: command output, file contents, the agent's thinking, system text,
raw API records. So this is an ALLOW LIST (the security ruling of 2026-12-25 on scrolling back in the eye): what
is not named here is not served, a record type nobody knows included.

SERVED: what was typed or sent into the session, what the agent wrote, one short line per tool call (its name,
and a file's name or the call's own description), and a note where the conversation was shortened. The text is
cut to size, stripped of control characters, and passed through mask().

NEVER SERVED: tool results; tool inputs beyond that line (a command, a file body, an edit, a prompt); thinking;
system text and reminders, whatever record they are in; attachments and images; subagents' conversations; ids,
paths, models, usage. The page names its conversation only by a short hash, so a cursor of another one is told.

This module reads one file it is given and decides nothing about WHO may read (_stem_eyewrite) or WHICH file is
the session's (find(), over _stem.transcript_path's exact answers only)."""
import hashlib
import json
import os
import re
import stat
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import _stem as C  # noqa: E402

TURNS_MAX = 40
PART_MAX = 8000                 # characters of one text
LINE_MAX = 160                  # characters of a tool's line
READ_MAX = 2 * 1024 * 1024      # bytes of the file read for one page
SEND_MAX = 120 * 1024           # bytes of JSON turns in one page; the ruling's 128 KB with the envelope
CURSOR_RE = re.compile(r"([0-9a-f]{8})\.([0-9]{1,15})\Z")
SHORTENED = "The conversation was shortened here."

#: The one input of a tool that is shown, and how: "name" is the last part of a path, "text" its words.
TOOL_LINE = {"Read": ("file_path", "name"), "Edit": ("file_path", "name"), "Write": ("file_path", "name"),
             "NotebookEdit": ("notebook_path", "name"), "Bash": ("description", "text"),
             "Agent": ("description", "text"), "Task": ("description", "text")}
TOOL_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")

#: Text the harness puts into a user record, by tag, with or without attributes. A block of these can sit inside typed
#: words and is cut out of them wherever it is; a text that STARTS with any tag of two or more words (`a-b`, `a_b`) is
#: the harness's whole.
REMINDER = r"system-reminder"
HARNESS = (r"(?:system-reminder|ide[_-][a-z_-]+|task-notification|tools-used-before-summary|persisted-output|agent-message"
           r"|cross-session-message|new-diagnostics|command-(?:name|message|args|contents)"
           r"|local-command-(?:stdout|stderr|caveat)|bash-(?:input|stdout|stderr)|[a-z]+(?:-[a-z]+){0,4}-hook)")
_TAG = r"<(/?)%s(?=[\s/>]|\Z)[^>]*(?:>|\Z)"
REMINDER_RE, HARNESS_RE = re.compile(_TAG % REMINDER, re.I), re.compile(_TAG % HARNESS, re.I)
#: A paste keeps its tag and stays: the operator put it there.
MACHINE_RE = re.compile(r"\s*</?(?!pasted_content[\s/>])[a-z]+(?:[_-][a-z]+)+(?:[\s/>]|\Z)", re.I)

MASKED = "[masked]"
_MASKS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----|\Z)", re.S),
    re.compile(r"\bAGE-SECRET-KEY-1[0-9A-Za-z]{20,}"),
    re.compile(r"\b(?:sk|pk|rk)[-_][A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:gh[pousr]_|github_pat_|glpat-|xox[abeprs]-|hf_|npm_|AIza|AKIA|ASIA)[A-Za-z0-9_-]{12,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]*)?"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}"),
)
_NAMED = re.compile(r"(?i)\b((?:[a-z0-9]{1,24}[_-]){0,4}(?:password|passwd|passphrase|secret|token|api[_-]?key)[\"']?\s{0,3}[:=]\s{0,3})"
                    r"(\"[^\"\n]{4,}\"|'[^'\n]{4,}'|[^\s\"',;]{6,})")


def mask(text):
    """`text` with what looks like a key, a token or a password replaced. A help, not a promise."""
    for rx in _MASKS:
        text = rx.sub(MASKED, text)
    return _NAMED.sub(lambda m: m.group(1) + MASKED, text)


def plain(text):
    """No control, format or lone-surrogate character but newline and tab (and the joiners emoji are made of)."""
    return "".join(ch for ch in text.replace("\r\n", "\n") if ch in "\n\t\u200d\u200c"
                   or unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co"))


def _cut(text, tag):
    """`text` without the blocks `tag` opens and closes, nested ones included. What is not certain is cut: a block that
    never closes takes the rest, and a close with no open takes what came before it."""
    out, depth, at = [], 0, 0
    for m in tag.finditer(text):
        if not depth:
            out.append(text[at:m.start()])
        if not m.group(1):
            depth += not m.group(0).endswith("/>")
        elif depth:
            depth -= 1
        else:
            out = []
        at = m.end()
    if not depth:
        out.append(text[at:])
    return "".join(out)


def typed(text):
    """What is left of a user text without the harness's: nothing at all of one that starts with a harness tag
    (a reminder before typed words aside), and otherwise the words around its blocks."""
    text = _cut(text, REMINDER_RE)
    return "" if MACHINE_RE.match(text) else _cut(text, HARNESS_RE)


def _text_part(text):
    text = mask(plain(text)).strip()         # masked BEFORE it is cut: half a key matches nothing
    if not text:
        return None
    return {"kind": "text", "text": text[:PART_MAX], "cut": len(text) > PART_MAX}


def _tool_part(block):
    name = block.get("name")
    if not isinstance(name, str) or not TOOL_NAME_RE.match(name):
        name = "tool"
    key, how = TOOL_LINE.get(name, ("", ""))
    got = block.get("input")
    line = got.get(key) if key and isinstance(got, dict) else ""
    if not isinstance(line, str):
        line = ""
    if how == "name":
        line = re.split(r"[/\\]", line.rstrip("/\\"))[-1]
    return {"kind": "tool", "name": name, "line": " ".join(mask(plain(line)).split())[:LINE_MAX]}


def turn(d):
    """{who, ts, parts} for one record of the file, or None: nothing of it is served."""
    if not isinstance(d, dict) or d.get("isSidechain") or d.get("isMeta"):
        return None
    kind, ts = d.get("type"), d.get("timestamp")
    ts = ts if isinstance(ts, str) and re.match(r"[0-9T:.Z+-]{10,40}\Z", ts) else ""
    if (kind == "system" and d.get("subtype") == "compact_boundary") or (kind == "user" and d.get("isCompactSummary")):
        return {"who": "note", "ts": ts, "parts": [{"kind": "text", "text": SHORTENED, "cut": False}]}
    msg = d.get("message")
    if kind not in ("user", "assistant") or not isinstance(msg, dict) or msg.get("role") != kind:
        return None
    if d.get("isVisibleInTranscriptOnly") or "toolUseResult" in d:
        return None
    content = msg.get("content")
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    parts = []
    for b in content if isinstance(content, list) else []:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text" and isinstance(b.get("text"), str):
            parts.append(_text_part(typed(b["text"]) if kind == "user" else b["text"]))
        elif b.get("type") == "tool_use" and kind == "assistant":
            parts.append(_tool_part(b))
    parts = [p for p in parts if p]
    return {"who": "you" if kind == "user" else "agent", "ts": ts, "parts": parts} if parts else None


def chat_id(path):
    """The conversation's short name: a hash of its id, which is itself never served."""
    return hashlib.sha256(os.path.basename(path).encode("utf-8", "replace")).hexdigest()[:8]


def _size(t):
    return len(json.dumps(t).encode("ascii")) + 2


def _fit(t):
    """`t` with only as many of its parts as fit one page."""
    out, room = dict(t, parts=[]), SEND_MAX - 400
    for p in t["parts"]:
        room -= _size(p)
        if room < 0:
            break
        out["parts"].append(p)
    return out


def page(path, before=None):
    """{chat, turns, before, start} of the file at `path`: at most TURNS_MAX turns, oldest first, that end before the
    cursor `before` (None: the newest). `before` in the answer is the next older page's cursor, None at the start.
    {"changed": True} when the cursor is another conversation's. OSError when the file cannot be read.

    Read backwards, READ_MAX bytes at most: the files reach hundreds of MB and one line can be longer than that. A
    page may then hold few turns or none and still have an older one."""
    chat = chat_id(path)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or (hasattr(os, "getuid") and st.st_uid != os.getuid()):
            raise OSError("not this user's file")
        end = st.st_size
        if before is not None:
            m = CURSOR_RE.match(before)
            if not m or m.group(1) != chat or int(m.group(2)) > end:
                return {"changed": True}
            end = int(m.group(2))
        pos = max(0, end - READ_MAX)
        f.seek(pos)
        data = f.read(end - pos)
    if pos:                                 # the first line began before what was read: the next page has it
        cut = data.find(b"\n") + 1
        if 0 < cut < len(data):
            pos, data = pos + cut, data[cut:]
        else:
            data = b""                      # one line longer than READ_MAX, or all of it but its end: passed over
    turns, room, at = [], SEND_MAX, end
    lines = data.split(b"\n")
    for i in range(len(lines) - 1, -1, -1):
        start = at - len(lines[i]) if i == len(lines) - 1 else at - len(lines[i]) - 1
        t = None
        if lines[i].strip():
            try:
                t = turn(json.loads(lines[i].decode("utf-8", "replace")))
            except (ValueError, RecursionError):
                pass                        # a line still being written, or a piece of one
        if t:
            t = _fit(dict(t, id=start))
            room -= _size(t)
            if turns and room < 0:
                break
            turns.append(t)
        at = start
        if len(turns) >= TURNS_MAX:
            break
    if not data:
        at = pos
    turns.reverse()
    return {"chat": chat, "turns": turns, "before": "%s.%d" % (chat, at) if at > 0 else None, "start": at <= 0}


def _own(pids):
    """Does every one of these processes that is still there run as this user? None there, or one that cannot be
    read, is a no: a pane under `sudo` shows another user's session (or, for a moment, a root command of ours)."""
    seen = 0
    for p in pids:
        try:
            if os.stat("/proc/%d" % int(p)).st_uid != os.getuid():
                return False
            seen += 1
        except FileNotFoundError:
            continue                        # a command that ended since the list was made
        except (OSError, ValueError, AttributeError):
            return False
    return seen > 0


def find(session, wins=None, panes=None):
    """The path of `session`'s current conversation on THIS machine, or "" when it is not known EXACTLY. Never a
    guess from its folder: that can be another session's."""
    if not session or "@" in session:
        return ""
    wins = wins if wins is not None else C.list_windows()
    if session not in {w.get("session") for w in wins or []}:
        return ""
    panes = panes if panes is not None else C.list_panes()
    path, how = C.transcript_path(session, wins, panes)
    if not path or how not in C.EXACT_HOWS or not _own(C._agent_pids(session, wins, panes)):
        return ""
    if how == "parked":
        return path     # no stamp is in it: the agent's own process names its live job, and that job's record names the chat
    # The stamp is a tmux option joined onto a folder, so the file must be IN the folder of the agent's own directory.
    if os.path.realpath(os.path.dirname(path)) != os.path.realpath(C.transcript_dir(C.session_cwd(session, wins, panes))):
        return ""
    # The window's stamp alone is not enough: two agents shown in one window overwrite each other's. The agent's
    # own process must say the same id; another user's process says nothing here, so its session has no chat.
    if C._session_uuid_by_pid(session, wins, panes) + ".jsonl" != os.path.basename(path):
        return ""
    return path


# --- selftest ----------------------------------------------------------------------------------

def selftest():
    import shutil
    import tempfile
    n = [0]

    def check(cond, what=""):
        n[0] += 1
        assert cond, what
    NO = "zq-never-"                        # every text that must stay out carries it
    tmp = tempfile.mkdtemp(prefix="stem-chat-")

    def user(content, **kw):
        return dict({"type": "user", "timestamp": "2026-01-02T03:04:05.000Z", "message": {"role": "user", "content": content}}, **kw)

    def agent(*blocks, **kw):
        return dict({"type": "assistant", "timestamp": "2026-01-02T03:04:06.000Z", "requestId": NO + "req",
                     "message": {"role": "assistant", "model": NO + "model", "id": NO + "id", "usage": {"x": NO + "usage"},
                                 "content": list(blocks)}}, **kw)

    def text(t):
        return {"type": "text", "text": t}

    def tool(name, **inp):
        return {"type": "tool_use", "id": NO + "toolid", "name": name, "input": inp}

    def put(name, recs):
        p = os.path.join(tmp, name + ".jsonl")
        with open(p, "wb") as f:
            for r in recs:
                f.write((r if isinstance(r, bytes) else json.dumps(r).encode("utf-8")) + b"\n")
        return p
    try:
        # 1. the allow list, over one file holding one of everything
        p = put("aaaa", [
            user("hello there"),
            user([text("two <system-reminder>" + NO + "reminder</system-reminder>parts")]),
            user("an open <system-reminder>" + NO + "open"),
            user('fix this <system-reminder id="a1">' + NO + 'attr</system-reminder>please'),
            user("again\n<system-reminder\n  id='b' kind=\"x > y\">" + NO + "attr2</system-reminder >ok"),
            user('late <system-reminder id="c">' + NO + "attr, unclosed"),
            user("nested <system-reminder a=1>x<system-reminder>y</system-reminder>" + NO + "outer</system-reminder>done"),
            user(NO + "before a close</system-reminder>after"),
            user('one <task-notification id="d">' + NO + 'task</task-notification>two<local-command-stdout x="1">' + NO + "out</local-command-stdout>"),
            user('<command-name id="e">' + NO + "cmd</command-name>" + NO + "with it"),
            user("<system-reminder-like>is no tag of ours, " + NO + "but it starts with one"),
            user("an end <system-reminder"),
            user("look <ide_selection>" + NO + 'sel</ide_selection>here<ide_opened_file path="p">' + NO + "file</ide_opened_file>"),
            user("<ide_selection>" + NO + "sel, first</ide_selection>"),
            user('<some_new_tag id="f">' + NO + "a name nobody listed</some_new_tag>"),
            user('<pasted_content id="1">a paste</pasted_content>'),
            user("<command-name>" + NO + "command</command-name>"),
            user("<task-notification>" + NO + "note</task-notification>"),
            user(NO + "meta", isMeta=True),
            user(NO + "side", isSidechain=True),
            user(NO + "only", isVisibleInTranscriptOnly=True),
            user([{"type": "tool_result", "tool_use_id": "t", "content": NO + "result"}]),
            user([{"type": "tool_result", "content": [text(NO + "result2")]}, text(NO + "beside a result")], toolUseResult={"stdout": NO + "out"}),
            user([{"type": "image", "source": {"data": NO + "image"}}, text("see this")]),
            agent({"type": "thinking", "thinking": NO + "thought", "signature": NO + "sig"}, text("my answer")),
            agent({"type": "redacted_thinking", "data": NO + "red"}, {"type": "some_new_block", "text": NO + "block"}),
            agent(tool("Read", file_path="/home/" + NO + "dir/notes.md", offset=1)),
            agent(tool("Edit", file_path="C:\\" + NO + "dir\\a.py", old_string=NO + "old", new_string=NO + "new")),
            agent(tool("Bash", command=NO + "command", description="Run the checks")),
            agent(tool("Agent", prompt=NO + "prompt", description="Look around")),
            agent(tool("Grep", pattern=NO + "pattern"), tool("mcp__x__y", query=NO + "query")),
            agent(text(NO + "side agent"), isSidechain=True),
            {"type": "system", "subtype": "informational", "content": NO + "system"},
            {"type": "attachment", "attachment": {"content": NO + "attachment"}},
            {"type": "a-type-nobody-knows", "message": {"role": "assistant", "content": NO + "unknown"}},
            {"type": "api-request", "body": NO + "api"},
            {"type": "assistant", "message": {"role": "system", "content": NO + "role"}},
            user(NO + "a summary of everything", isCompactSummary=True),
            {"type": "system", "subtype": "compact_boundary", "content": NO + "compact"},
            b"{not json " + NO.encode(), b"[1]", b"null",
            user("the end"),
        ])
        got = page(p)
        check(NO not in json.dumps(got), ("something never served was served", got))
        check(set(got) == {"chat", "turns", "before", "start"} and got["start"] is True and got["before"] is None, got)
        check(all(set(t) == {"who", "ts", "parts", "id"} for t in got["turns"]), got)
        flat = [(t["who"], q.get("name"), q["text"] if q["kind"] == "text" else q["line"]) for t in got["turns"] for q in t["parts"]]
        check(flat == [("you", None, "hello there"), ("you", None, "two parts"), ("you", None, "an open"), ("you", None, "fix this please"),
                       ("you", None, "again\nok"), ("you", None, "late"), ("you", None, "nested done"), ("you", None, "after"),
                       ("you", None, "one two"), ("you", None, "an end"), ("you", None, "look here"),
                       ("you", None, '<pasted_content id="1">a paste</pasted_content>'), ("you", None, "see this"),
                       ("agent", None, "my answer"), ("agent", "Read", "notes.md"), ("agent", "Edit", "a.py"),
                       ("agent", "Bash", "Run the checks"), ("agent", "Agent", "Look around"), ("agent", "Grep", ""),
                       ("agent", "mcp__x__y", ""), ("note", None, SHORTENED), ("note", None, SHORTENED), ("you", None, "the end")], flat)
        # 2. masks, control characters, sizes
        for s in ("sk-ant-" + "a1B2" * 8, "ghp_" + "Z9" * 18, "github_pat_" + "a_9" * 9, "AKIA" + "Q" * 16, "AGE-SECRET-KEY-1" + "Q" * 40,
                  "eyJ" + "a" * 20 + "." + "b" * 20 + "." + "c" * 20, "-----BEGIN PRIVATE KEY-----\n" + "M" * 90 + "\n-----END PRIVATE KEY-----",
                  "-----BEGIN RSA PRIVATE KEY-----\n" + "M" * 90):
            check(s[-12:] not in mask("before " + s + "\nafter") and "before" in mask("before " + s), s[:20])
        for s in ("password: hunter2hunter2", "API_KEY=abcdef123456", 'DB_PASSWORD = "two words here"', "Authorization: Bearer abcdefghijklmnop"):
            check(MASKED in mask(s) and s[-8:] not in mask(s), s)
        check(mask("the token count is fine; a secret: no") == "the token count is fine; a secret: no", "plain words stay")
        check(plain("a\x1b[2Jb\u202ec\x07\u2066d\te\nf\ud800") == "a[2Jbc" + "d\te\nf", repr(plain("a\x1b[2Jb\u202ec\x07\u2066d\te\nf\ud800")))
        big = page(put("bbbb", [agent(text("x" * (PART_MAX + 5)), text("y" * PART_MAX), tool("Bash", description="d" * 500))]))["turns"][0]["parts"]
        check([len(big[0]["text"]), big[0]["cut"], big[1]["cut"], len(big[2]["line"])] == [PART_MAX, True, False, LINE_MAX], "cuts")
        key = "sk-" + "k" * 40
        check(key[:9] not in page(put("bbbc", [agent(text("x" * (PART_MAX - 10) + " " + key))]))["turns"][0]["parts"][0]["text"], "masked before it is cut")
        # 3. pages: every turn once, in order, whatever the page size limits
        def walk(path):
            out, cur, pages = [], None, 0
            while True:
                g = page(path, cur)
                check(len(g["turns"]) <= TURNS_MAX and len(json.dumps(g["turns"])) <= SEND_MAX, "the page limits")
                out = [t["parts"][0]["text"] for t in g["turns"] if t["parts"][0]["kind"] == "text"] + out
                pages += 1
                if g["start"]:
                    return out, pages
                check(cur is None or int(g["before"].split(".")[1]) < int(cur.split(".")[1]), "a page always goes back")
                cur = g["before"]
        want = ["turn %d" % i for i in range(TURNS_MAX * 2 + 7)]
        p2 = put("cccc", [user(t) for t in want])
        check(walk(p2) == (want, 3), "three pages")
        wide = ["%03d" % i + "\u00e9" * (PART_MAX - 10) for i in range(9)]     # each is 6 bytes a character on the wire
        check(walk(put("dddd", [user(t) for t in wide]))[0] == wide, "the send limit")
        g = globals()
        saved, g["READ_MAX"] = READ_MAX, 4096
        try:
            mix = put("eeee", [user("first"), user([{"type": "tool_result", "content": "r" * 20000}]), user("middle"),
                               user([{"type": "tool_result", "content": "r" * 4096}]), user("last")])
            check(walk(mix)[0] == ["first", "middle", "last"], ("a line longer than one read is passed over", walk(mix)))
            for size in range(4096 - 120, 4096 + 8):
                edge = put("ffff", [user("first"), b'{"p":"' + b"x" * size + b'"}', user("last")])
                check(walk(edge)[0] == ["first", "last"], ("the edge of a read", size))
        finally:
            g["READ_MAX"] = saved
        with open(p2, "ab") as f:                       # a line still being written is not served, and breaks nothing
            f.write(b'{"type":"user","message":{"role":"user","content":"' + NO.encode())
        check([t["parts"][0]["text"] for t in page(p2)["turns"]][-1] == want[-1], "an unfinished line")
        # 4. the cursor names its conversation
        cur = page(p2)["before"]
        check(cur.split(".")[0] == chat_id(p2) != chat_id(p), cur)
        for bad in (chat_id(p) + ".10", chat_id(p2) + ".999999999", "10", "", cur + "x", chat_id(p2) + ".-1"):
            check(page(p2, bad) == {"changed": True}, bad)
        if hasattr(os, "O_NOFOLLOW"):
            link = os.path.join(tmp, "link.jsonl")
            os.symlink(p2, link)
            try:
                page(link)
                check(False, "a link is not followed")
            except OSError:
                check(True)
        # 5. which file: only an exact answer, for a session that is on this machine
        real = (C.transcript_path, C._session_uuid_by_pid, C._agent_pids, C.session_cwd, C.transcript_dir)
        wins = [{"session": "lane-a", "id": "@1"}]
        try:
            mine = hasattr(os, "getuid") and os.path.isdir("/proc/self") and os.stat("/proc/self").st_uid == os.getuid()
            C._agent_pids = lambda s, w=None, q=None: [os.getpid()]
            C.session_cwd, C.transcript_dir = (lambda s, w=None, q=None: "/srv/x"), (lambda cwd: tmp if cwd == "/srv/x" else "")
            for how, path, name, by_pid, ok in (
                    ("stamp", p, "lane-a", "aaaa", True), ("pid", p, "lane-a", "aaaa", True), ("parked", p2, "lane-a", "", True),
                    ("newest", p, "lane-a", "aaaa", False), ("", "", "lane-a", "aaaa", False),
                    ("stamp", p, "lane-a", "cccc", False),      # the stamp and the process disagree: ambiguous
                    ("stamp", p, "lane-a", "", False),          # another user's process, which says nothing
                    ("stamp", p, "lane-b", "aaaa", False), ("stamp", p, "lane-a@node-2", "aaaa", False), ("stamp", p, "", "aaaa", False)):
                C.transcript_path = lambda s, w=None, q=None, a=path, b=how: (a, b)
                C._session_uuid_by_pid = lambda s, w=None, q=None, u=by_pid: u
                check(find(name, wins, []) == (path if ok and mine else ""), (how, name, by_pid))
            C.transcript_path, C._session_uuid_by_pid = (lambda s, w=None, q=None: (p, "stamp")), (lambda s, w=None, q=None: "aaaa")
            check(find("lane-a", wins, []) == (p if mine else ""), "own process")
            C.transcript_dir = lambda cwd: os.path.join(tmp, "elsewhere")
            check(find("lane-a", wins, []) == "", "a stamp that leads out of the agent's own folder")
            C.transcript_dir = lambda cwd: tmp
            real_stat = os.stat
            other = lambda path_: type("St", (), {"st_uid": -1})() if str(path_).startswith("/proc/") else real_stat(path_)  # noqa: E731
            os.stat = other
            try:
                check(find("lane-a", wins, []) == "", "another user's process")
            finally:
                os.stat = real_stat
            C._agent_pids = lambda s, w=None, q=None: []
            check(find("lane-a", wins, []) == "", "no process")
            C._agent_pids = lambda s, w=None, q=None: ["999999999"]
            check(find("lane-a", wins, []) == "", "a process that is gone")
        finally:
            C.transcript_path, C._session_uuid_by_pid, C._agent_pids, C.session_cwd, C.transcript_dir = real
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return n[0]


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        print("selftest ok — %d checks" % selftest())
        sys.exit(0)
    sys.exit(2)
