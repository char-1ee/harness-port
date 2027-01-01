#!/usr/bin/env python3
"""Put past Claude conversations into the Codex app as threads you can read and continue.

    to_codex.py ID [ID ...]     these conversations; ID is the start of an id that chats.py find prints
    to_codex.py --all           every Claude Chat conversation
    to_codex.py undo [ID ...]   take them out again, except threads you have continued in Codex

--dry-run only lists. Running it again adds what is new and makes no duplicates.
Inside WSL, --windows writes to the Codex app on the Windows side.

Codex itself does the writing: each conversation becomes a session file in
CODEX_HOME/harness-port, and `codex app-server` imports it like a Claude Code session.
Text, attached text and the files Claude made come along, thinking and tool results with
--full; images and the other branches of an edited chat do not.
"""
import argparse
import collections
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from chats import conversations, turns

WIN = os.name == "nt"
STAGE = "harness-port/.claude/projects/chats"  # below CODEX_HOME; Codex takes sessions only from HOME/.claude/projects
# ponytail: about 150k tokens at 4 bytes each, safely inside a 272k window. Codex summarises a longer thread before
# its first answer, and that fails when the model refuses the size. Raise it when the models' windows grow.
PART = 600_000


class Refused(Exception):
    pass


class Codex:
    """`codex app-server`: one JSON message per line over stdin and stdout."""

    def __init__(self, exe, home, native):
        # HOME is where its importer looks for sessions, so the real ~/.claude stays out of it
        env = {**os.environ, "HOME": native(home / "harness-port"), "CODEX_HOME": native(home), "WSLENV": "HOME:CODEX_HOME"}
        self.p = subprocess.Popen([str(exe), "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  env=env, cwd=home)
        self.seen, self.n = [], 0
        self("initialize", clientInfo={"name": "harness-port", "title": "harness-port", "version": "1"}, capabilities={"experimentalApi": True})
        self.send(method="initialized")

    def send(self, **message):
        self.p.stdin.write(json.dumps(message).encode() + b"\n")
        self.p.stdin.flush()

    def until(self, match):
        for m in self.seen:
            if match(m):
                return m
        for line in self.p.stdout:
            self.seen.append(json.loads(line))
            if match(self.seen[-1]):
                return self.seen.pop()
        sys.exit("codex app-server stopped early; start Codex once by hand and see what it says")

    def __call__(self, method, **params):
        self.n += 1
        self.send(id=self.n, method=method, params=params)
        answer = self.until(lambda m: m.get("id") == self.n and "method" not in m)
        if "error" in answer:
            raise Refused(answer["error"].get("message") or method)
        return answer["result"]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.p.stdin.close()
        try:
            self.p.wait(20)
        except subprocess.TimeoutExpired:
            self.p.kill()


# ---- a conversation as Claude Code session files

def fence(text):
    ticks = "`" * max([3, *(len(t) + 1 for t in re.findall("`{3,}", text))])
    return f"{ticks}\n{text}\n{ticks}"


def body(turn):
    """A turn as plain text: Codex cuts structured tool calls short and drops thinking, but leaves text alone."""
    out = [f"[thinking]\n{fence(turn['thinking'])}"] if turn["thinking"] else []
    out.append(turn["text"])
    for t in turn["tools"]:
        out.append(f"[tool {t['name']}]")
        for k, v in t["input"].items():
            v = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            out.append(f"{k}:\n{fence(v)}" if "\n" in v or len(v) > 200 else f"{k}: {v}")
        out += [f"result:\n{fence(t['result'])}"] * bool(t["result"])
    return "\n\n".join(filter(None, out))


def parts(c, full):
    """[[(role, time, text)]]: the conversation, cut before a question where it gets too long for one thread."""
    out, size = [[]], 0
    for t in turns(c, full):
        text = body(t)
        if t["role"] == "user" and size + len(text.encode("utf-8", "replace")) > PART and out[-1]:
            out.append([])
            size = 0
        size += len(text.encode("utf-8", "replace"))
        if text:
            out[-1].append((t["role"], t["time"] or c["created"], text))
    return out


def session(title, messages, cwd):
    """The lines only ever grow at the end when the chat does: Codex then adds the new turns to the thread it has."""
    records = [{"type": "custom-title", "customTitle": title}]
    records += [{"type": role, "cwd": cwd, "timestamp": time, "message": {"role": role, "content": [{"type": "text", "text": text}]}}
                for role, time, text in messages]
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records).encode("utf-8", "replace")


# ---- what is there already: Codex's own list of imports

def ledger(home):
    try:
        return json.loads((home / "external_agent_session_imports.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"records": []}


def ours(home):
    """{name of the session file: its last record in Codex's list}"""
    paths = ((r["source_path"].replace("\\", "/"), r) for r in ledger(home)["records"])
    return {p.rsplit("/", 1)[1][:-6]: r for p, r in paths if f"/{STAGE}/" in p}


def bring(found, a, home, native, start):
    root = home.parent / "Documents/Codex"  # the app shows a thread as a chat, not a project, when its folder is DATE/NAME in here
    cwd = next(root.glob("*/imported-chats"), root / str(datetime.date.today()) / "imported-chats")
    have, files = ours(home), {}
    for c in found:
        for i, messages in enumerate(parts(c, a.full)):
            name = re.sub(r"[^\w-]", "_", c["id"]) + f"-{i + 1}" * bool(i)
            files[name] = c["title"] + f" (part {i + 1})" * bool(i), session(c["title"] + f" (part {i + 1})" * bool(i), messages, native(cwd)), c
    todo = {n: f for n, f in files.items() if n not in have or have[n]["content_sha256"] != hashlib.sha256(f[1]).hexdigest()}
    for name, (title, data, c) in todo.items():
        print(f"{'~' if name in have else '+'} {name[:8]}  {c['updated'][:10]}  ~{len(data) // 4000 + 1}k tokens  {title}")
    print(f"{len(todo)} to import, {len(files) - len(todo)} already there")
    if a.dry_run or not todo:
        return
    stage = home / STAGE
    before = {n: (stage / f"{n}.jsonl").read_bytes() for n in todo if (stage / f"{n}.jsonl").exists()}
    for folder in (stage, cwd):
        folder.mkdir(parents=True, exist_ok=True)
    for name, (_, data, _) in todo.items():
        (stage / f"{name}.jsonl").write_bytes(data)
    with start() as codex:
        sessions = [{"path": native(stage / f"{n}.jsonl"), "cwd": native(cwd), "title": f[0]} for n, f in todo.items()]
        details = {"sessions": sessions, **{k: [] for k in ("plugins", "skills", "mcpServers", "hooks", "subagents", "commands")}}
        job = codex("externalAgentConfig/import", migrationItems=[
            {"itemType": "SESSIONS", "description": "Claude conversations", "cwd": None, "details": details}])["importId"]
        done = codex.until(lambda m: m.get("method") == "externalAgentConfig/import/completed" and m["params"]["importId"] == job)
        got = {re.split(r"[\\/]", s["source"])[-1][:-6]: s["target"] for r in done["params"]["itemTypeResults"] for s in r["successes"]}
        for name, thread in got.items():  # without this the title is gone as soon as the thread is opened
            codex("thread/name/set", threadId=thread, name=todo[name][0])
    left = [n for n in todo if n not in got]
    for n in left:
        if n in before:  # undo compares the thread with this file
            (stage / f"{n}.jsonl").write_bytes(before[n])
        print(f"! {n[:8]}  " + ("changed since, but Codex keeps its version: undo it first to replace it" if n in have else
                                "Codex did not take it") + f"  {todo[n][0]}")
    print(f"{len(got)} imported" + ". Restart the Codex app to see them, sorted by the date of their last message." * bool(got))
    if set(left) - set(have):
        sys.exit(1)


def undo(a, home, start):
    mine = {n: r for n, r in ours(home).items() if not a.ids or n.startswith(tuple(a.ids))}
    if a.dry_run or not mine:
        print("\n".join(f"- {n[:8]}  {r.get('title') or ''}" for n, r in mine.items()) or "nothing to undo")
        return
    gone = set()
    with start() as codex:
        for name, r in mine.items():
            file, why = home / STAGE / f"{name}.jsonl", ""
            try:
                read = codex("thread/read", threadId=r["imported_thread_id"], includeTurns=True)["thread"]["turns"]
                said = (p.get("text", "").strip() for t in read for i in t["items"] if i["type"] == "userMessage" for p in i["content"])
                sent = map(json.loads, file.read_bytes().splitlines())
                if collections.Counter(said) - collections.Counter(x["message"]["content"][0]["text"].strip() for x in sent if x["type"] == "user"):
                    why = "you continued it in Codex"
                else:
                    codex("thread/delete", threadId=r["imported_thread_id"])
            except (Refused, OSError) as e:
                why = "" if "not loaded" in str(e) or "no rollout" in str(e) else str(e)  # those two: deleted in Codex already
            print(f"{'!' if why else '-'} {name[:8]}  {r.get('title') or ''}" + f"  (kept: {why})" * bool(why))
            if not why:
                gone.add(r["imported_thread_id"])
                file.unlink()
    # Codex skips whatever is in its list, so a later import needs the records gone too.
    # ponytail: no lock, Codex has none either; an import running in the app at this very moment could be forgotten
    book = ledger(home)
    book["records"] = [r for r in book["records"] if r["imported_thread_id"] not in gone]
    new = home / "external_agent_session_imports.json.new"
    new.write_text(json.dumps(book, indent=2), encoding="utf-8")
    os.replace(new, home / "external_agent_session_imports.json")
    if ours(home):
        return
    cwds = [p for f in home.parent.glob("Documents/Codex/*/imported-chats") for p in (f, f.parent)]
    for folder in (home / STAGE, *list((home / STAGE).parents)[:3], *cwds):
        try:
            folder.rmdir()
        except OSError:  # not empty: something else is in there
            pass


# ---- finding Codex

def windows_side():
    """The app's folder, LOCALAPPDATA and the user folder, from Windows or from inside WSL."""
    ask = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
           "\"$((Get-AppxPackage OpenAI.Codex).InstallLocation)|$env:LOCALAPPDATA|$env:USERPROFILE\"")
    shell = "powershell" if WIN else "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
    out = subprocess.run([shell, "-NoProfile", "-Command", ask], capture_output=True, cwd=None if WIN else "/mnt/c", timeout=60).stdout.decode("utf-8", "replace")
    drive = (lambda p: p) if WIN else lambda p: re.sub(r"^(\w):", lambda m: f"/mnt/{m[1].lower()}", p).replace("\\", "/")
    return [Path(drive(p)) if p else None for p in out.strip().split("|")]


def program(app, local):
    """The app's own codex first: another version could change the app's database under it."""
    places = [app / "app/resources/codex.exe"] if app else []
    places += sorted((local / "OpenAI/Codex/bin").glob("*/codex.exe"), key=os.path.getmtime, reverse=True) if local else []
    places += [Path(f"/Applications/{n}.app/Contents/Resources/codex") for n in ("Codex", "ChatGPT")]
    found = next((p for p in places if p.exists()), None) or shutil.which("codex")
    return found if local or not str(found).startswith("/mnt/") else None  # inside WSL PATH also holds the Windows programs


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ids", nargs="*", metavar="ID", help='or "undo"')
    ap.add_argument("--all", action="store_true", help="every Claude Chat conversation")
    ap.add_argument("--full", action="store_true", help="also thinking and tool results")
    ap.add_argument("--dry-run", action="store_true", help="only list what would happen")
    ap.add_argument("--from", dest="paths", metavar="PATH", action="append", help="read this instead of the usual places, as in chats.py")
    ap.add_argument("--windows", action="store_true", help="inside WSL: the Codex app on the Windows side")
    ap.add_argument("--codex-home", type=Path, metavar="PATH", help="default: $CODEX_HOME or ~/.codex")
    ap.add_argument("--codex", metavar="PATH", help="the codex program, if it is not found by itself")
    a = ap.parse_args()
    taking_out = a.ids[:1] == ["undo"]
    a.ids = a.ids[taking_out:]
    if not (taking_out or a.ids or a.all):
        ap.error("name conversations by ID, or --all")
    if a.windows and not os.environ.get("WSL_DISTRO_NAME"):
        sys.exit("--windows is for use inside WSL; on Windows itself leave it out")
    app, local, user = windows_side() if WIN or a.windows else (None, None, None)
    home = (a.codex_home or (user / ".codex" if a.windows else Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"))).resolve()
    native = (lambda p: re.sub(r"^/mnt/(\w)", lambda m: m[1].upper() + ":", str(p)).replace("/", "\\")) if a.windows else str
    if a.windows and not str(home).startswith("/mnt/"):
        sys.exit("--codex-home must be on a Windows drive, under /mnt/")
    hint = ", or add --windows for the app on Windows" * bool(os.environ.get("WSL_DISTRO_NAME") and not a.windows)
    if not home.is_dir():
        sys.exit(f"no {home}: start Codex once first{hint}")
    exe = a.codex or program(app, local)
    if not exe and not a.dry_run:
        sys.exit(f"no codex program found: install Codex, name it with --codex PATH{hint}")
    start = lambda: Codex(exe, home, native)
    if taking_out:
        return undo(a, home, start)
    found = list(conversations(a.paths, None if a.ids else "chat", tuple(a.ids)))
    if missing := [i for i in a.ids if not any(c["id"].startswith(i) for c in found)]:
        sys.exit(f"no conversation starts with {', '.join(missing)}; chats.py find lists them")
    bring(found, a, home, native, start)


if __name__ == "__main__":
    main()
