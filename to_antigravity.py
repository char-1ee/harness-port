#!/usr/bin/env python3
"""Put past Claude conversations into the Google Antigravity app, to read and continue there.

    to_antigravity.py ID [ID ...]   these conversations; ID is the start of an id that chats.py find prints
    to_antigravity.py --match WORD [WORD ...]   chats with any of the words, in the title or the text
    to_antigravity.py --all         every chat (Claude Code sessions go in by ID only)
    to_antigravity.py undo          take them out again, except those you continued in Antigravity
    to_antigravity.py install       a skill, so that you can ask Antigravity itself to do all this

    --dry-run     only list what would be written
    --windows     inside WSL: for the app installed on Windows
    --home PATH   another home folder than yours
    --from PATH   read conversations from here, as in chats.py; repeatable

Antigravity may be open, except for undo. When its agent runs this, the conversations
are in the list at once, otherwise when it next starts. Each one becomes a file of
its own in ~/.gemini/antigravity/conversations. No file that is already there is
changed, and a conversation that is already in is left alone.
Messages, thinking, tool calls and their results go in with their times; images and
other branches do not. The model you continue with is sent all of it except the
thinking, of a very long conversation only the newest part.

The file format is not documented by Google. It was worked out from, and tested
with, version 2.43.1; with other storage than that this stops without writing.
"""
import argparse
import calendar
import contextlib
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
DONE = Path.home() / ".local/state/harness-port/antigravity.json"  # what was written: file -> number of steps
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
        # A chat message is a whole turn that ends with the answer, a Claude Code message talks before it calls.
        after = said if tools and c["source"] == "chat" else b""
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


def write(app, c, id):
    """Builds the file elsewhere and moves it in complete. Returns the number of steps."""
    trajectory = str(uuid.uuid5(uuid.UUID(id), "trajectory"))
    with tempfile.TemporaryDirectory() as tmp:
        with contextlib.closing(sqlite3.connect(Path(tmp) / "db")) as db, db:
            db.executescript(SCHEMA)
            db.execute("INSERT INTO trajectory_meta VALUES (?, ?, 4, 1)", (trajectory, id))
            db.execute("INSERT INTO trajectory_metadata_blob VALUES ('main', ?)", (field(2, field(1, seconds(c["created"]))) + field(6, id),))
            n = 0
            for kind, when, source, number, payload, call in steps(c):
                origin = field(1, trajectory) + (field(2, n) if n else b"") + field(4, id)
                meta = field(1, field(1, when)) + field(3, source) + call + field(20, origin)
                db.execute("INSERT INTO steps (idx, step_type, status, metadata, step_payload) VALUES (?, ?, 3, ?, ?)",
                           (n, kind, meta, field(1, kind) + field(4, 3) + field(5, meta) + field(number, payload)))
                n += 1
        if n:
            title = c["title"].replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
            (app / "annotations").mkdir(exist_ok=True)
            (app / f"annotations/{id}.pbtxt").write_text(f'title:"{title}"', encoding="utf-8", errors="replace")
            part = app / f"conversations/{id}.part"
            shutil.copyfile(Path(tmp) / "db", part)
            part.replace(app / f"conversations/{id}.db")
    return n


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


def count(file):
    """Steps in a conversation now. Reads a copy, because looking into a database can change the files next to it."""
    with tempfile.TemporaryDirectory() as tmp:
        for end in ("", "-wal"):
            if Path(f"{file}{end}").exists():
                shutil.copyfile(f"{file}{end}", f"{tmp}/db{end}")
        with contextlib.closing(sqlite3.connect(f"{tmp}/db")) as db:
            return db.execute("SELECT count(*) FROM steps").fetchone()[0]


def running(windows):
    """Is the app open? Its language server has the same life as the window."""
    if WIN or windows:
        out = subprocess.run(["tasklist" if WIN else "/mnt/c/Windows/System32/tasklist.exe", "/fo", "csv", "/nh"], capture_output=True, check=True, timeout=60).stdout
        names = [line.split(b'"')[1].decode("ascii", "replace") for line in out.splitlines() if line.count(b'"') > 1]
    else:
        names = [os.path.basename(line.strip()) for line in subprocess.run(["ps", "-axo", "comm="], capture_output=True, text=True, check=True).stdout.splitlines()]
    return any(name.lower() in APP for name in names)


def undo(app, done, dry):
    mine = [f for f in done if app / "conversations" == Path(f).parent]
    for f in mine:
        id = Path(f).stem
        if Path(f).exists() and count(f) != done[f]:
            print(f"kept, you continued it: {id}")
            continue
        print(f"{'would remove' if dry else 'removed'} {id}")
        if not dry:
            for gone in (Path(f), Path(f"{f}-wal"), Path(f"{f}-shm"), app / f"annotations/{id}.pbtxt"):
                gone.unlink(missing_ok=True)
            for empty in (app / f"brain/{id}/.user_uploaded", app / f"brain/{id}"):  # the app makes these when it shows a conversation
                with contextlib.suppress(OSError):
                    empty.rmdir()
            del done[f]
    return print("nothing to undo") if not mine else None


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
    if bool(a.ids) + bool(a.match) + a.all != 1:
        ap.error("one of: ids, --match, --all, undo, install")
    home = (a.home or (Path(windows_home()) if a.windows else Path.home())).resolve()
    if a.ids == ["install"]:
        return install(home, a.windows)
    app = home / ".gemini/antigravity"
    if not (app / "conversations").is_dir():
        sys.exit(f"{app} has no conversations folder: start Antigravity once")
    with open(app / "conversation_summaries.db", "rb") as f:
        version = int.from_bytes(f.read(64)[60:], "big")  # the user_version in the head of an SQLite file
    if version not in (0, STORAGE):  # 0: not yet moved from the log into the file
        sys.exit(f"Antigravity now has storage version {version}, this was written for {STORAGE}: nothing was changed")
    windows = bool(a.windows or re.match("/mnt/[a-z]/Users/", str(home)))
    if a.ids == ["undo"] and not a.dry_run and running(windows):
        sys.exit("Antigravity is running: close it (also its icon next to the clock), then run this again")
    done = json.loads(DONE.read_text(encoding="utf-8")) if DONE.exists() else {}
    before, shown = dict(done), []
    try:
        if a.ids == ["undo"]:
            return undo(app, done, a.dry_run)
        ids = [i.lower() for i in a.ids]
        found = list(conversations(a.paths, None if ids else "chat", ids))
        for i in ids:
            if (n := sum(c["id"].startswith(i) for c in found)) != 1:
                sys.exit(f"{i}: " + (f"fits {n} conversations, give more of the id" if n else "no such conversation"))
        found = matching(found, a.match) if a.match else found
        for c in found:
            id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"harness-port:{c['id']}"))  # the same every time, so nothing goes in twice
            file = app / f"conversations/{id}.db"
            size = sum(len(p) for *_, p, _ in steps(c)) if a.dry_run or not file.exists() else 0
            note = f"  ({size / 1e6:.1f} MB: the model will only get the newest part)" if size > BIG else ""
            what = "already there" if file.exists() else "empty, left out" if not size else "would write" if a.dry_run else "written"
            if what == "written":
                done[str(file)] = write(app, c, id)
                shown.append(show(id, c["title"], windows))
            print(f"{what:15}  {c['id'][:8]}  {c['updated'][:10]}  {c['title']}{note}")
        if not found:
            print("no chat has any of these words" if a.match else "no conversations found")
        if shown:
            print("Antigravity has them in its list now" if all(shown) else "Antigravity has them in its list when it next starts")
    finally:
        if done != before:
            DONE.parent.mkdir(parents=True, exist_ok=True)
            DONE.write_text(json.dumps(done, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
