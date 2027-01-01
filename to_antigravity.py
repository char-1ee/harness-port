#!/usr/bin/env python3
"""Put past Claude conversations into the Google Antigravity app, to read and continue there.

    to_antigravity.py ID [ID ...]   these conversations; ID is the start of an id that chats.py find prints
    to_antigravity.py --match WORD [WORD ...]   chats with any of the words, in the title or the text
    to_antigravity.py --all         every chat (Claude Code sessions go in by ID only)
    to_antigravity.py update        those that are in already and have grown since, from the newest export
    to_antigravity.py undo          list what was put in; undo ID ... or undo --all takes it out again
    to_antigravity.py install       a skill, so that you can ask Antigravity itself to do all this

    --dry-run     only list what would be written
    --windows     inside WSL: for the app installed on Windows
    --home PATH   another home folder than yours
    --from PATH   read conversations from here, as in chats.py; repeatable

Antigravity may be open to put conversations in. When its agent runs this, they are
in the list at once, otherwise when it next starts. Each one becomes a file of its
own in ~/.gemini/antigravity/conversations, and no other file there is changed.
To bring one up to date or take it out, Antigravity must be closed: it does not
notice the change and would go on writing into the old file. What you continued in
Antigravity is never replaced or removed.
Messages, thinking, tool calls and their results go in with their times; images and
other branches do not. The model you continue with is sent all of it except the
thinking, of a very long conversation only the newest part.

The file format is not documented by Google. It was worked out from, and tested
with, version 2.43.1; with other storage than that this stops without writing.
"""
import argparse
import calendar
import contextlib
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from chats import conversations, find, turns
from port import windows_home

WIN = os.name == "nt"
REPO = Path(__file__).resolve().parent
RECORD = ".local/state/harness-port/antigravity.json"  # in the home folder, what was written: file -> id, time and digest (at first only the number of steps)
APP = {"antigravity", "antigravity-app", "antigravity.exe", "language_server", "language_server.exe"}
STORAGE = 3  # the version in conversation_summaries.db of Antigravity 2.43.1
BIG = 1_400_000  # bytes; of a longer conversation Antigravity sent only the newest part to the model, measured with 2.43
USER, MODEL, TOOL = 14, 15, 38  # kinds of step
SCHEMA = """
CREATE TABLE trajectory_meta (trajectory_id text, cascade_id text, trajectory_type integer, source integer, PRIMARY KEY (trajectory_id));
CREATE TABLE steps (idx integer, step_type integer NOT NULL DEFAULT 0, status integer NOT NULL DEFAULT 0, has_subtrajectory numeric NOT NULL DEFAULT false,
    metadata blob, error_details blob, permissions blob, task_details blob, render_info blob, step_payload blob, step_format integer NOT NULL DEFAULT 0, PRIMARY KEY (idx));
CREATE INDEX idx_steps_status ON steps(status);
CREATE INDEX idx_steps_step_type ON steps(step_type);
CREATE TABLE gen_metadata (idx integer, data blob, size integer NOT NULL DEFAULT 0, PRIMARY KEY (idx));
CREATE TABLE executor_metadata (idx integer, data blob, PRIMARY KEY (idx));
CREATE TABLE parent_references (idx integer, data blob, PRIMARY KEY (idx));
CREATE TABLE trajectory_metadata_blob (id text DEFAULT "main", data blob, PRIMARY KEY (id));
CREATE TABLE battle_mode_infos (idx integer, data blob, PRIMARY KEY (idx));
PRAGMA user_version = 1;
"""


def varint(n):
    out = b""
    while n > 127:
        out, n = out + bytes([n & 127 | 128]), n >> 7
    return out + bytes([n])


def field(number, value):
    """One protobuf field: a number, or text, or bytes (which is also how a message goes inside another)."""
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    value = value.encode("utf-8", "replace") if isinstance(value, str) else value
    return varint(number << 3 | 2) + varint(len(value)) + value


def seconds(iso, default=0):
    try:
        return max(calendar.timegm(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S")), 0)
    except ValueError:
        return default


def steps(c):
    """The conversation as Antigravity's steps: (kind, time, source, payload field, payload, tool call)."""
    now, calls = seconds(c["created"]), 0
    for t in turns(c, full=True):
        now = seconds(t["time"], now)
        if t["role"] == "user":
            yield USER, now, 4, 19, field(2, t["text"]) + field(3, field(1, t["text"])), b""
            continue
        tools = []
        for tool in t["tools"]:
            calls += 1
            name = re.sub(r"[^\w-]", "_", tool["name"], flags=re.A)[:64] or "tool"
            tools.append((field(1, f"call_{calls}") + field(2, name) + field(3, json.dumps(tool["input"], ensure_ascii=False)), tool["result"]))
        think = field(3, t["thinking"]) if t["thinking"] else b""
        called = b"".join(field(7, call) for call, _ in tools)
        said = field(1, t["text"]) if t["text"] else b""
        after = said if tools else b""  # a message is a whole turn, which ends with the answer
        yield MODEL, now, 2, 20, (b"" if after else said) + think + called + field(12, 2), b""
        for call, result in tools:
            yield TOOL, now, 2, 47, field(1, "claude") + field(2, call) + field(3, result), field(4, call)
        if after:
            yield MODEL, now, 2, 20, after + field(12, 2), b""


def matching(found, words):
    """The conversations with any of the words, by the search of chats.py: a line it prints for a hit starts with the id."""
    ids = set()
    for word in words:
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            find(found, [word], 0)
        ids |= {line.split()[0] for line in out.getvalue().splitlines() if line[:1].strip()}
    return [c for c in found if c["id"].startswith(tuple(ids))]


def rows(c, id):
    """The steps as rows for the file: [(kind, metadata, payload)]."""
    out, trajectory = [], str(uuid.uuid5(uuid.UUID(id), "trajectory"))
    for kind, when, source, number, payload, call in steps(c):
        origin = field(1, trajectory) + (field(2, len(out)) if out else b"") + field(4, id)
        meta = field(1, field(1, when)) + field(3, source) + call + field(20, origin)
        out.append((kind, meta, field(1, kind) + field(4, 3) + field(5, meta) + field(number, payload)))
    return out


def digest(rows):
    return hashlib.sha256(repr([(kind, payload) for kind, *_, payload in rows]).encode()).hexdigest()


def write(app, c, id, rows):
    """Builds the file elsewhere and moves it in complete. The title of one that is there already stays, you may have changed it."""
    file = app / f"conversations/{id}.db"
    with tempfile.TemporaryDirectory() as tmp:
        with contextlib.closing(sqlite3.connect(Path(tmp) / "db")) as db, db:
            db.executescript(SCHEMA)
            db.execute("INSERT INTO trajectory_meta VALUES (?, ?, 4, 1)", (str(uuid.uuid5(uuid.UUID(id), "trajectory")), id))
            db.execute("INSERT INTO trajectory_metadata_blob VALUES ('main', ?)", (field(2, field(1, seconds(c["created"]))) + field(6, id),))
            db.executemany("INSERT INTO steps (idx, step_type, status, metadata, step_payload) VALUES (?, ?, 3, ?, ?)",
                           ((n, *row) for n, row in enumerate(rows)))
        if not file.exists():
            title = c["title"].replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
            (app / "annotations").mkdir(exist_ok=True)
            (app / f"annotations/{id}.pbtxt").write_text(f'title:"{title}"', encoding="utf-8", errors="replace")
        part = app / f"conversations/{id}.part"
        shutil.copyfile(Path(tmp) / "db", part)
        for end in ("-wal", "-shm"):  # SQLite would apply what is left of the old file to the new one
            Path(f"{file}{end}").unlink(missing_ok=True)
        part.replace(file)


def show(id, title, windows):
    """Puts a new conversation into the list of the running app: sets its title through the local service that
    Antigravity offers to the commands of its agent (its built-in skill "conversations"). Without that: False."""
    address, token = os.environ.get("ANTIGRAVITY_LS_ADDRESS", ""), os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
    if not re.fullmatch(r"(localhost|127\.0\.0\.1|\[::1\]):\d+", address):
        return False
    config = {"url": f"http://{address}/product.v1.ConversationService/UpdateConversation", "noproxy": "*", "max-time": "30",
              "data": json.dumps({"conversationId": id, "annotations": {"title": title}})}
    lines = [f"{k} = {json.dumps(v)}" for k, v in config.items()] + [f"header = {json.dumps(h)}" for h in (
        "Content-Type: application/json", "Connect-Protocol-Version: 1", f"x-antigravity-csrf-token: {token}")]
    try:  # curl, because only a Windows program reaches the Windows app from WSL; by stdin, to keep the token out of the process list
        return subprocess.run(["/mnt/c/Windows/System32/curl.exe" if windows else "curl", "-q", "-fsS", "-K", "-"],
                              input="\n".join(lines).encode(), capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def install(home, windows):
    """Copies the skill, with the commands for this machine in it."""
    def command(script, *more):
        parts = [sys.executable, str(REPO / script), *more]
        if not (WIN or windows):
            return shlex.join(parts)
        if windows:
            parts = ["wsl.exe", "-d", os.environ["WSL_DISTRO_NAME"], "--exec", *parts]
        # PowerShell: read our output as UTF-8, and let the two variables through to WSL
        return ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; " + "$env:WSLENV = 'ANTIGRAVITY_LS_ADDRESS:ANTIGRAVITY_CSRF_TOKEN'; " * windows
                + "& " + " ".join("'" + p.replace("'", "''") + "'" for p in parts))

    text = (REPO / "skills/claude-chats/SKILL.md").read_text(encoding="utf-8")
    text = text.replace("{CHATS}", command("chats.py")).replace("{IMPORT}", command("to_antigravity.py", *["--windows"] * windows))
    file = home / ".gemini/config/skills/claude-chats/SKILL.md"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    print(f"written {file}\nIn a new conversation in Antigravity, ask for example: import my Claude chats about kites")


def untouched(file, old):
    """Is the file as it was written? Reads a copy, because looking into a database can change the files next to it."""
    with tempfile.TemporaryDirectory() as tmp:
        for end in ("", "-wal"):
            if Path(f"{file}{end}").exists():
                shutil.copyfile(f"{file}{end}", f"{tmp}/db{end}")
        try:
            with contextlib.closing(sqlite3.connect(f"{tmp}/db")) as db:
                now = db.execute("SELECT step_type, step_payload FROM steps ORDER BY idx").fetchall()
        except sqlite3.DatabaseError:  # copied while the app was writing, or a format we do not know: not ours to touch
            return False
    return len(now) == old if isinstance(old, int) else digest(now) == old["digest"]


def running(windows):
    """Is the app open? Its language server has the same life as the window."""
    if WIN or windows:
        out = subprocess.run(["tasklist" if WIN else "/mnt/c/Windows/System32/tasklist.exe", "/fo", "csv", "/nh"], capture_output=True, check=True, timeout=60).stdout
        names = [line.split(b'"')[1].decode("ascii", "replace") for line in out.splitlines() if line.count(b'"') > 1]
    else:
        names = [os.path.basename(line.strip()) for line in subprocess.run(["ps", "-axo", "comm="], capture_output=True, text=True, check=True).stdout.splitlines()]
    return any(name.lower() in APP for name in names)


def undo(app, done, ids, every, dry, windows):
    for f in [f for f in done if app / "conversations" == Path(f).parent and not Path(f).exists()]:
        del done[f]  # deleted in Antigravity
    mine = {f: [*([old["id"]] if isinstance(old, dict) else []), Path(f).stem] for f, old in done.items() if app / "conversations" == Path(f).parent}
    chosen = [] if ids else list(mine)
    for i in ids:
        match = [f for f, names in mine.items() if any(n.startswith(i) for n in names)]
        if len(match) != 1:
            sys.exit(f"{i}: " + (f"fits {len(match)} conversations, give more of the id" if match else "was not put in by this tool, or is gone already"))
        chosen += match
    really = (ids or every) and not dry
    if really and chosen and running(windows):
        sys.exit("Antigravity is running: close it (also its icon next to the clock), then run this again")
    for f in dict.fromkeys(chosen):
        id, note = Path(f).stem, app / f"annotations/{Path(f).stem}.pbtxt"
        title = re.search(r'title:"((?:[^"\\]|\\.)*)"', note.read_text(encoding="utf-8", errors="replace")) if note.exists() else None
        title = re.sub(r"\\(.)", r"\1", title[1]) if title else ""
        what = "kept, continued" if not untouched(f, done[f]) else "removed" if really else "would remove"
        print(f"{what:15}  {mine[f][0][:8]}  {title}")
        if what == "removed":
            for gone in (Path(f), Path(f"{f}-wal"), Path(f"{f}-shm"), note):
                gone.unlink(missing_ok=True)
            for empty in (app / f"brain/{id}/.user_uploaded", app / f"brain/{id}"):  # the app makes these when it shows a conversation
                with contextlib.suppress(OSError):
                    empty.rmdir()
            del done[f]
    if not chosen or not (ids or every):
        print("nothing was removed: add the ids, or --all" if chosen else "nothing to undo")


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ids", nargs="*", metavar="ID")
    ap.add_argument("--match", metavar="WORD", nargs="+", default=[])
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--windows", action="store_true")
    ap.add_argument("--home", type=Path)
    ap.add_argument("--from", dest="paths", metavar="PATH", action="append")
    a = ap.parse_args()
    action = a.ids.pop(0) if a.ids and a.ids[0] in ("update", "undo", "install") else ""
    a.ids = [i.lower() for i in a.ids]
    if bool(a.ids) + bool(a.match) + a.all not in {"": (1,), "undo": (0, 1)}.get(action, (0,)) or action and a.match:
        ap.error("one of: ids, --match, --all, update, undo [ids or --all], install")
    home = (a.home or (Path(windows_home()) if a.windows else Path.home())).resolve()
    if action == "install":
        return install(home, a.windows)
    app = home / ".gemini/antigravity"
    if not (app / "conversations").is_dir():
        sys.exit(f"{app} has no conversations folder: start Antigravity once")
    with open(app / "conversation_summaries.db", "rb") as f:
        version = int.from_bytes(f.read(64)[60:], "big")  # the user_version in the head of an SQLite file
    if version not in (0, STORAGE):  # 0: not yet moved from the log into the file
        sys.exit(f"Antigravity now has storage version {version}, this was written for {STORAGE}: nothing was changed")
    windows = bool(a.windows or re.match("/mnt/[a-z]/Users/", str(home)))
    record = (a.home or Path.home()) / RECORD
    done = json.loads(record.read_text(encoding="utf-8")) if record.exists() else {}
    before, shown, stale = dict(done), [], 0
    try:
        if action == "undo":
            return undo(app, done, a.ids, a.all, a.dry_run, windows)
        found = list(conversations(a.paths, "chat" if a.match or a.all else None, a.ids))
        for i in a.ids:
            if (n := sum(c["id"].startswith(i) for c in found)) != 1:
                sys.exit(f"{i}: " + (f"fits {n} conversations, give more of the id" if n else "no such conversation"))
        found = matching(found, a.match) if a.match else found
        # the id is the same every time, so nothing goes in twice
        found = [(c, str(uuid.uuid5(uuid.NAMESPACE_URL, f"harness-port:{c['id']}"))) for c in found]
        if action == "update":
            found = [(c, id) for c, id in found if str(app / f"conversations/{id}.db") in done and (app / f"conversations/{id}.db").exists()]
        is_open = bool(done) and running(windows)
        for c, id in found:
            file = app / f"conversations/{id}.db"
            new, old = rows(c, id), done.get(str(file))
            now = {"id": c["id"], "updated": c["updated"], "digest": digest(new)}
            if isinstance(old, int) and file.exists():  # from the first version: a shorter source is an older one
                old = {**now, "updated": "", "digest": digest(new[:old])} if len(new) >= old else None
                if old and not a.dry_run:
                    done[str(file)] = old
            if not file.exists():
                what = "written" if new else "empty, left out"
            elif not old or not new or c["updated"] <= old["updated"] or now["digest"] == old["digest"]:
                what = "already there"
            elif not untouched(file, old):
                what = "kept, continued"  # the chat went on at both ends
            elif is_open:
                what, stale = "has grown", stale + 1
            else:
                what = "updated"
            if what in ("written", "updated") and not a.dry_run:
                write(app, c, id, new)
                done[str(file)] = now
                shown += [show(id, c["title"], windows)] if what == "written" else []
            size = sum(len(payload) for *_, payload in new) if what in ("written", "updated") else 0
            what = {"written": "would write", "updated": "would update"}.get(what, what) if a.dry_run else what
            print(f"{what:15}  {c['id'][:8]}  {c['updated'][:10]}  {c['title']}" + f"  ({size / 1e6:.1f} MB: the model will only get the newest part)" * (size > BIG))
        if not found:
            print("no chat has any of these words" if a.match else "nothing was put in yet" if action else "no conversations found")
        if shown:
            print("Antigravity has them in its list now" if all(shown) else "Antigravity has them in its list when it next starts")
        if stale:
            print(f"{stale} can only be brought up to date while Antigravity is closed. Close it, then run in a terminal{' in WSL' if a.windows else ''}:\n"
                  f'{"python" if WIN else "python3"} "{REPO / "to_antigravity.py"}"{" --windows" if a.windows else ""} update')
    finally:
        if done != before:
            record.parent.mkdir(parents=True, exist_ok=True)
            record.write_text(json.dumps(done, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
