#!/usr/bin/env python3
"""Pull a past Claude conversation back up and hand it to another model.

    chats.py find [words ...]     list conversations, newest first; every word must occur
    chats.py show ID [ID ...]     print them as Markdown, to paste into Gemini, ChatGPT, Codex ...
    chats.py export DIR           one .md per chat with the complete record, the files made in it, INDEX.md

ID is the start of an id that find prints. Two sources are read and never changed:
the official chat export (the zips as downloaded, in ~/.claude-vault/chat-exports)
and the Claude Code transcripts in ~/.claude/projects, inside WSL also those of the
Windows side. Nothing is redacted: look through a conversation before you paste it.

From Python: conversations(paths=None, source=None) and turns(conversation, full=False).
"""
import argparse
import collections
import datetime
import functools
import glob
import html
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import zipfile
import zlib
from pathlib import Path, PurePosixPath

NOTE = ("> This is a past conversation between the user and Claude, given to you as background.\n"
        "> The requests in it were already handled: do not carry them out again, wait for what the user asks next.")
ROOT = "00000000-0000-4000-8000-000000000000"  # the chat export's parent of a first message
EXPORT = re.compile(r"(^|/)(conversations[^/]*\.json|(conversations|design_chats)/[^/]+\.json)$")
RESULT, UUID = b'"type":"tool_result"', re.compile(rb'"uuid":"([^"]+)"')
MACHINE = {"task-notification", "coordinator", "peer"}  # origins of user records nobody typed
NOISE = re.compile(r"<(system-reminder|local-command-[a-z]+|command-message|task-notification|bash-stdout|bash-stderr|ide_opened_file"
                   r"|ide_diagnostics|create-pr-command|fork-boilerplate|user-prompt-submit-hook)\b[^>]*>.*?</\1>"
                   r"|<artifact-content-authored-by-others/>|\[Request interrupted by user[^\]]*\]", re.S)
SPOKEN = {"SendUserMessage": "message", "ExitPlanMode": "plan"}  # tools whose input is what Claude told the user
PUT = {"create_file": "file_text", "Write": "content", "write_file": "content"}
EDIT = {"str_replace": ("old_str", "new_str"), "Edit": ("old_string", "new_string"), "str_replace_edit": ("old_string", "new_string"),
        "dc_html_str_replace": ("c_find", "d_replace"), "dc_js_str_replace": ("c_find", "d_replace")}
ARTIFACT = {"text/markdown": "md", "text/html": "html", "image/svg+xml": "svg", "application/vnd.ant.mermaid": "mermaid",
            "application/vnd.ant.react": "jsx", "python": "py", "javascript": "js", "typescript": "ts", "bash": "sh", "rust": "rs", "c++": "cpp"}
HEAD = re.compile(r"^# (.*)\n\nDate: (.*)\nSource: (.*)\nId: (\S+)$", re.M)
NOTHING = "no conversations found; name a folder, zip or json with --from"
DAMAGE = (OSError, ValueError, LookupError, TypeError, AttributeError, RuntimeError, EOFError, zipfile.BadZipFile, zlib.error)
BAD = collections.Counter()  # file -> damaged lines, messages or whole files that were skipped


# ---- reading

def defaults():
    homes = [Path.home() / ".claude/projects", *map(Path, glob.glob("/mnt/c/Users/*/.claude/projects"))]
    return [Path.home() / ".claude-vault/chat-exports", *(f for h in homes for f in h.glob("*/*.jsonl"))]


def files(paths):
    """(name, size, read, named by the user) of every file below the paths, zips opened."""
    for path in paths:
        for f in sorted(Path(d) / n for d, _, names in os.walk(path) for n in names) if path.is_dir() else [path]:
            try:
                if f.suffix.lower() == ".zip":
                    z = zipfile.ZipFile(f)
                    for m in z.infolist():
                        yield f"{f.as_posix()}/{m.filename}", m.file_size, functools.partial(z.read, m), False
                elif f.suffix in (".json", ".jsonl"):
                    yield f.as_posix(), f.stat().st_size, f.read_bytes, f == path
            except DAMAGE:
                BAD[f.as_posix()] += 1


def conversations(paths=None, source=None, ids=()):
    """Every conversation, newest first: dicts with id, title, created, updated, source ("chat" or "code") and cwd.
    source and ids (starts of ids) narrow it down. Keys with an underscore are for turns() and this file only."""
    BAD.clear()
    found, sessions = {}, collections.defaultdict(dict)

    def keep(c):  # the same conversation can be in several exports, and on both sides of WSL
        size = lambda c: sum(len(m["blocks"]) for m in c["_messages"])
        rank = lambda c: (size(c) > 0, c["updated"], size(c))  # the newest version, unless it lost its content
        if c and (c["id"] not in found or rank(c) > rank(found[c["id"]])):
            found[c["id"]] = c

    for name, size, read, named in files(map(Path, paths) if paths else defaults()):
        stem = PurePosixPath(name).stem
        if name.endswith(".jsonl") and source != "chat":
            if not stem.startswith("agent-") and "/subagents/" not in name and (not ids or stem.startswith(tuple(ids))):
                sessions[stem].setdefault(size, (name, read))  # same id and size: the same copy
        elif name.endswith(".json") and source != "code":
            try:
                data = read()
                if not named and not EXPORT.search(name) and b'"chat_messages"' not in data:
                    continue
                data = json.loads(data)
            except DAMAGE:
                BAD[name] += 1
                continue
            for c in data if isinstance(data, list) else [data]:
                try:
                    keep(chat(name, c))
                except DAMAGE:
                    BAD[name] += 1
    for stem, copies in sessions.items():
        for name, read in copies.values():
            try:
                keep(transcript(name, stem, read))
            except DAMAGE:
                BAD[name] += 1
    if BAD:
        print(f"skipped {sum(BAD.values())} damaged lines, messages or files: " + ", ".join(f"{n} in {f}" for f, n in BAD.most_common(5))
              + ", ..." * (len(BAD) > 5), file=sys.stderr)
    yield from sorted((c for c in found.values() if not ids or c["id"].startswith(tuple(ids))), key=lambda c: c["updated"], reverse=True)


def turns(conversation, full=False):
    """The main branch as [{"role", "time", "text", "thinking", "tools": [{"name", "input", "result"}]}].
    Without full, thinking and the results are left empty."""
    out = []
    for m in main_branch(conversation, full):
        tools = [{"name": b["name"], "input": b["input"], "result": (b["result"] or "") if full else ""} for b in m["blocks"] if b["type"] == "tool"]
        thinking = "\n\n".join(b["text"] for b in m["blocks"] if b["type"] == "thinking") if full else ""
        text = "\n\n".join(filter(None, (said(b, full) for b in m["blocks"])))
        if text or thinking or tools:
            out.append({"role": m["role"], "time": m["time"], "text": text, "thinking": thinking, "tools": tools})
    return out


def main_branch(c, full=False):
    messages = c["_load"](True)["_messages"] if full and "_load" in c else c["_messages"]
    return [messages[i] for i in branches(messages)[0][0]] if messages else []


def conversation(id, source, title, messages, created="", updated="", cwd="", project=""):
    typed = [b["text"].strip() for m in messages if m["role"] == "user" for b in m["blocks"] if b["type"] == "text"]
    title = title or next((t for t in typed if t[0] != "/"), typed[0] if typed else "untitled")
    times = [m["time"] for m in messages if m["time"]] or [created or ""]
    return {"id": str(id), "title": line(title, 100), "created": created or times[0], "updated": updated or times[-1], "source": source,
            "cwd": cwd, "project": project, "_messages": messages}


def message(role, time, blocks, id="", parent=""):
    return {"role": role, "time": time or "", "blocks": blocks, "id": id, "parent": parent}


def trail(messages, last):
    """Positions from the first message to this one, through the parents. A parent that is not there: the message before."""
    at = {**{m["id"]: i for i, m in enumerate(messages)}, "": None, None: -1, ROOT: -1}
    path = []
    while last >= 0:
        path.append(last)
        parent = at.get(messages[last]["parent"])
        last = last - 1 if parent is None else min(parent, last - 1)
    return path[::-1]


def branches(messages):
    """[(positions, where its own messages begin)]: the branch of the newest message, then the others, newest first."""
    seen, out = set(), []
    for leaf in reversed(range(len(messages))):
        if leaf not in seen:
            path = trail(messages, leaf)
            out.append((path, sum(i in seen for i in path)))
            seen.update(path)
    return out


def blocks(content, calls, clean=str):
    """The content of a message in one shape for all sources. calls: tool id -> block, to put results with their call."""
    out = []
    for b in [{"type": "text", "text": content}] if isinstance(content, str) else content or []:
        kind = b.get("type")
        if kind == "text":
            text = clean(b.get("text") or "")
            links = [(s.get("details") or {}).get("url") or s.get("url") for s in b.get("citations") or []]
            if text.strip():
                out.append({"type": "text", "text": text, "sources": list(dict.fromkeys(filter(None, links)))})
        elif kind == "thinking":
            text = b.get("thinking") or ""
            if not text.strip() and "summaries" in b:  # only the chat export has this key
                short = "\n".join(s.get("summary") or "" for s in b["summaries"] or [])
                text = f"(Only a summary is in the export.)\n{short}" if short.strip() else "(Empty in the export.)"
            if text.strip():
                out.append({"type": "thinking", "text": text + "\n(Cut off in the export.)" * bool(b.get("cut_off") or b.get("truncated"))})
        elif kind == "tool_use":
            given = b.get("input") or {}
            calls[b.get("id")] = {"type": "tool", "name": b.get("name") or "", "input": given if isinstance(given, dict) else {"input": given},
                                  "label": b.get("message") or "", "result": None, "error": False}
            out.append(calls[b.get("id")])
        elif kind == "tool_result":
            if b.get("tool_use_id") not in calls:
                calls[b.get("tool_use_id")] = {"type": "tool", "name": b.get("name") or "unknown", "input": {}, "label": ""}
                out.append(calls[b.get("tool_use_id")])
            extra = [json.dumps(b["structured_content"], ensure_ascii=False, indent=1)] if b.get("structured_content") else []
            calls[b.get("tool_use_id")].update(result="\n\n".join([plain(b.get("content")), *extra]), error=bool(b.get("is_error")))
        elif kind in ("image", "document"):
            out.append({"type": "file", "name": b.get("title") or kind, "text": None, "uuid": b.get("file_uuid")})
        elif kind == "injected_prompt_block":
            out.append({"type": "note", "label": f"Added by the app: {b.get('injection_source')}", "text": b.get("prompt") or ""})
        else:
            out.append({"type": "note", "label": f"{kind}", "text": json.dumps(b, ensure_ascii=False, indent=1)})
    return out


def plain(content):
    """A tool result as text. What the source only has an id for is named, not dropped."""
    out = []
    for b in [{"type": "text", "text": content}] if isinstance(content, str) else content or []:
        kind = b.get("type")
        if kind == "text":
            out.append(b.get("text") or "")
        elif kind == "knowledge":
            age = (b.get("prompt_context_metadata") or {}).get("age")
            out.append("\n".join([f"[{b.get('title')}]({b.get('url')})" + (f", {age}" if age else ""), b.get("text") or "(Text not in the export.)",
                                  *(["Links on the page:", *map(str, b["links"])] if b.get("links") else [])]))
        elif kind == "image":
            out.append("[image, not included]")
        elif kind == "local_resource":
            out.append(f"[file {b.get('file_path') or b.get('name')}]")
        else:
            out.append(json.dumps(b, ensure_ascii=False, indent=1))
    return "\n\n".join(out)


def chat(name, c):
    messages, calls = [], {}
    for m in sorted(c["chat_messages"] if "chat_messages" in c else map(design, c["messages"]), key=lambda m: m.get("created_at") or ""):
        try:
            body = blocks(m.get("content") or m.get("text"), calls)
            body += leftover(m.get("text") or "", body)
            uploads = [{"type": "file", "name": a.get("file_name") or "without a name", "text": a.get("extracted_content") or None} for a in m.get("attachments") or []]
            names, ids = {a["name"] for a in uploads}, {f.get("file_uuid") for f in m.get("files") or []}
            uploads += [{"type": "file", "name": f.get("file_name") or "without a name", "text": None} for f in m.get("files") or [] if f.get("file_name") not in names]
            messages.append(message("user" if m.get("sender") in ("human", "user") else "assistant", m.get("created_at"),
                                    [b for b in body if not b.get("uuid") or b["uuid"] not in ids] + uploads, m.get("uuid") or "", m.get("parent_message_uuid", "")))
        except DAMAGE:
            BAD[name] += 1
    return conversation(c["uuid"], "chat", c.get("name") or c.get("title"), messages, c.get("created_at"), c.get("updated_at"),
                        project=(c.get("project") or {}).get("name") or "")


def leftover(text, body):
    """The export has each message a second time as plain text. Returns what is only in there, as a note."""
    bare = lambda s: re.sub(r"[\s`]+", "", s)
    have = bare("".join(b["text"] for b in body if b["type"] in ("text", "thinking")))
    lines = [s for s in text.replace("This block is not supported on your current device yet.", "").split("\n") if bare(s) not in have]
    return [{"type": "note", "label": "Only in the plain text of this message", "text": "\n".join(lines)}] if lines else []


def design(m):
    """A message of a Claude Design chat in the shape of an ordinary one."""
    body, content = m["content"], []
    extra = [{"type": k, "value": body[k]} for k in ("turnChanges", "turnEnd") if body.get(k)]
    files = list(body.get("attachments") or [])
    for b in body.get("contentBlocks") or [{"type": "text", "text": body.get("content")}]:
        if b.get("type") == "tool_call":
            t = b["toolCall"]
            content += [{**t, "type": "tool_use"}, {"type": "tool_result", "tool_use_id": t.get("id"), "content": t.get("output")}]
        elif b.get("type") == "user_interjection":
            content.append({"type": "text", "text": f"[The user, meanwhile:] {b['message'].get('content')}"})
            files += b["message"].get("attachments") or []
        else:
            content.append(b)
    return {"uuid": m.get("uuid"), "sender": m.get("role"), "created_at": m.get("created_at"), "content": content + extra,
            "attachments": [{"file_name": a.get("name"), "extracted_content": a.get("content")} for a in files]}


def typed(text):
    """What the person typed, without what Claude Code wraps around it."""
    text = re.sub(r"\s*<command-args>(.*?)</command-args>", r" \1", NOISE.sub("", text), flags=re.S)
    return re.sub(r"<command-name>(.*?)</command-name>", r"\1", re.sub(r"<bash-input>(.*?)</bash-input>", r"! \1", text, flags=re.S), flags=re.S).strip()


def transcript(name, id, read, full=False):
    """A Claude Code session. Its parent links cannot simply be followed: the records of a retried request point
    back to before work that was done and shown, and a compaction starts a new root. The file itself is in order,
    so that is the thread, and only a prompt the person typed can jump back (after a rewind)."""
    rows, index, calls, titles, cwd = [], {None: 0}, {}, {}, ""
    for raw in read().split(b"\n"):
        if not raw.strip():
            continue
        if not full and RESULT in raw and b'"answers":' not in raw and raw.rstrip().endswith(b"}"):  # most of the bytes, not shown
            if uuid := UUID.search(raw):
                index.setdefault(uuid[1].decode(), len(rows))
            continue
        try:
            r = json.loads(raw)
            kind, uuid = r.get("type"), r.get("uuid")
            if kind in ("custom-title", "ai-title", "summary"):
                titles[kind] = r.get("customTitle") or r.get("aiTitle") or r.get("summary")
            cwd = cwd or r.get("cwd") or ""
            if r.get("isSidechain") or uuid and uuid in index:  # a moved session repeats its records
                continue
            row = None
            if kind in ("user", "assistant"):
                row = record(r, kind, r["message"].get("content"), calls, full)
            elif kind == "attachment":
                a = r["attachment"]
                if a.get("type") == "queued_command" and a.get("commandMode") == "prompt" and not a.get("isMeta"):  # typed while Claude worked
                    row = record({"timestamp": r.get("timestamp"), "origin": a.get("origin")}, "user", a["prompt"], calls, full)
                elif a.get("type") == "file":
                    row = message("user", r.get("timestamp"), [{"type": "file", "name": a.get("filename"), "text": ((a.get("content") or {}).get("file") or {}).get("content")}])
            if row and row["blocks"] and not (r.get("isCompactSummary") and rows):
                rows.append(row)
            if uuid:
                index[uuid] = len(rows)
        except DAMAGE:
            BAD[name] += 1
    messages, n = [], len(rows)
    while n:  # backwards from the newest
        row = rows[n - 1]
        n = min(index.get(row["parent"], n - 1), n - 1)
        if messages and messages[-1]["role"] == row["role"]:
            messages[-1].update(blocks=row["blocks"] + messages[-1]["blocks"], time=row["time"])
        else:
            messages.append({**row, "parent": ""})
    if messages:
        c = conversation(id, "code", titles.get("custom-title") or titles.get("ai-title") or titles.get("summary"), messages[::-1],
                         updated=rows[-1]["time"], cwd=cwd, project=re.split(r"[\\/]", cwd.rstrip("\\/"))[-1])
        return {**c, "_load": functools.partial(transcript, name, id, read)}


def record(r, role, content, calls, full):
    """One user or assistant record as a message, None if nobody said it."""
    if role == "assistant":
        if r.get("isApiErrorMessage") or r["message"].get("model") == "<synthetic>":
            return None
    elif r.get("isMeta") or (r.get("origin") or {}).get("kind") in MACHINE:
        return None
    body = [b for b in blocks(content, calls, typed if role == "user" else str) if b["type"] != "note"]
    if not full:
        body = [b for b in body if b["type"] != "thinking"]
    if r.get("isCompactSummary"):  # shown only if what it sums up is not in this file
        body = [{"type": "text", "text": f"[Summary of the earlier part of this conversation]\n\n{b['text']}", "sources": []} for b in body]
    jumps = role == "user" and not r.get("isCompactSummary")
    return message(role, r.get("timestamp"), body, parent=r.get("parentUuid", "") if jumps else "")


# ---- writing

def line(text, width=0):
    text = re.sub(r"[\x00-\x20\x7f\u2028\u2029]+", " ", text).strip()
    return text[:width - 1].rstrip() + "…" if width and len(text) > width else text


def local(time):
    try:
        return datetime.datetime.fromisoformat(time.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return time[:16].replace("T", " ") or "no date"


def origin(c):
    return ("Claude Code" if c["source"] == "code" else "Claude Design" if c["project"] else "Claude chat") + (f", {line(c['project'])}" if c["project"] else "")


def fence(text):
    mark = "`" * max([2, *map(len, re.findall("`+", text))]) + "`"
    return f"{mark}\n{text}\n{mark}"


def folded(title, text):
    """Long text goes into a block that Markdown viewers show closed."""
    if len(text) < 1500:
        return f"**{title}**\n\n{fence(text)}"
    return f"<details><summary>{html.escape(title)} ({len(text):,} characters)</summary>\n\n{fence(text)}\n\n</details>"


def said(b, full=False):
    """The part of a block that is conversation, "" for the rest."""
    if b["type"] == "text":
        return b["text"] + ("\n\nSources: " + " ".join(f"<{u}>" for u in b["sources"]) if full and b["sources"] else "")
    if b["type"] == "file":
        return f"[file {line(b['name'])}]\n\n{fence(b['text'])}" if b["text"] else f"[file {line(b['name'])}, content not included]"
    if b["type"] == "tool" and b["name"] in SPOKEN:
        return str(b["input"].get(SPOKEN[b["name"]]) or "")
    if b["type"] == "tool" and b["name"] == "AskUserQuestion" and b["result"]:
        return f"[Claude asked, the user chose] {b['result']}"
    return ""


def brief(b):
    """A block in the short form: conversation, and one line per tool call."""
    if b["type"] != "tool" or said(b):
        return said(b)
    hint = b["input"].get("description") or next((v for v in b["input"].values() if v and isinstance(v, str)), "")
    return f"[tool {b['name']}: {line(hint, 120)}]" if hint else f"[tool {b['name']}]"


def whole(b):
    """A block with everything the source has."""
    if b["type"] == "thinking":
        return folded("Thinking", b["text"])
    if b["type"] == "note":
        return folded(line(b["label"]), b["text"])
    if b["type"] != "tool":
        return said(b, True)
    out = [f"**Tool {b['name']}**" + (f": {line(b['label'])}" if b["label"] else "")]
    for k, v in b["input"].items():
        v = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        out.append(folded(line(k), v) if "\n" in v or len(v) > 200 else f"- {k}: {v}")
    out.append("**No result** in the export." if b["result"] is None else
               folded("Result: error" if b["error"] else "Result", b["result"]) if b["result"] else "**Result** is empty.")
    return "\n\n".join(out)


def render(c, full=False, limit=0, extra=""):
    """A conversation as Markdown. full: every block and branch. limit: characters, keeps the newest whole turns."""
    head = f"# {c['title']}\n\nDate: {local(c['created'])} to {local(c['updated'])}\nSource: {origin(c)}\nId: {c['id']}\n{extra}"
    who = {"user": "User", "assistant": "Claude"}
    if not full or c["source"] == "code" or limit:
        show, out = whole if full else brief, []
        for m in main_branch(c, full):
            if body := "\n\n".join(filter(None, map(show, m["blocks"]))):
                body = re.sub(r"(?m)^(\[tool .*\])\n\n(?=\[tool )", r"\1\n", body) if not full else body
                out.append(f"\n## {who[m['role']]}, {local(m['time'])}\n\n{body}\n")
        total, cut = len(out), ""
        if limit:
            others = len(branches(c["_messages"])) - 1 if full and c["source"] == "chat" else 0
            note = lambda n: f"\n({n} older turns left out" + (f", and {others} other branches" if others else "") + f", to stay within {limit} characters.)\n"
            room = limit - len(head) - len(note(total))
            kept = list(itertools.takewhile(lambda size: size <= room, itertools.accumulate(len(t) for t in reversed(out))))
            if out and not kept:
                print(f"{c['id'][:8]}: the newest turn alone has {len(out[-1])} characters, more than fits", file=sys.stderr)
            out = out[-max(len(kept), 1):]
            cut = note(total - len(out)) if len(out) < total or others else ""
        return head + cut + "".join(out)
    messages, all_branches = c["_messages"], branches(c["_messages"])
    number = {}
    for path, start in all_branches:
        number.update({i: k for k, i in enumerate(path[start:], len(number) + 1)})
    forks = collections.defaultdict(list)
    for n, (path, start) in enumerate(all_branches[1:], 2):
        forks[path[start - 1] if start else None].append(f"\n*Branch {n}, further down, starts here.*\n")
    out = [head, *forks[None]]
    for n, (path, start) in enumerate(all_branches, 1):
        if n > 1:
            out.append(f"\n# Branch {n}, an earlier version that goes on " + (f"from turn {number[path[start - 1]]}\n" if start else "from the start\n"))
        for i in path[start:]:
            m = messages[i]
            out += [f"\n## {number[i]}. {who[m['role']]}, {local(m['time'])}\n\n", "\n\n".join(map(whole, m["blocks"])) or "(Empty in the export.)", "\n", *forks[i]]
    return "".join(out) + "\n(No messages in the export.)\n" * (not messages)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", errors="replace", newline="") as f:
        f.write(text)


def work_tree(path):
    path = path.resolve()
    return next((p for p in (path, *path.parents) if (p / ".git").exists()), None)


def made(messages):
    """The files a branch ends up with, {path in the chat: text}, and a line for each thing that could not be rebuilt."""
    out, lost, artifacts = {}, [], {}

    def add(title, kind, text):
        name, n = f"{title}.{kind}", 1
        while name in out:
            n += 1
            name = f"{title}-{n}.{kind}"
        out[name] = text
        return name

    def edit(path, old, new, everywhere=False):
        if path not in out:
            lost.append(f"edits not applied, because the file itself is not in the export: {path or 'no path given'}")
        elif not old or old not in out[path]:
            lost.append(f"edits not applied, because their old text was not found, so the file may differ: {path}")
        else:
            out[path] = out[path].replace(old, new or "", -1 if everywhere else 1)

    for b in (b for m in messages for b in m["blocks"] if b["type"] == "tool"):
        name, given = b["name"], b["input"]
        path = str(given.get("path") or given.get("file_path") or given.get("a_filename") or "")
        if b["error"]:
            continue  # it failed in the chat too
        if name in PUT:
            out[path or add("unnamed", "txt", "")] = str(given.get(PUT[name]) or "")
        elif name == "dc_write":  # Claude Design keeps the page and its script apart
            out[path], out[path + ".js"] = str(given.get("b_dc_html") or ""), str(given.get("c_dc_js") or "")
        elif name in EDIT:
            old, new = EDIT[name]
            for e in given.get("edits") or [given]:
                edit(path + ".js" * (name == "dc_js_str_replace"), e.get(old), e.get(new), e.get("replace_all"))
        elif name.endswith("show_widget"):
            code = str(given.get("widget_code") or "")
            add(given.get("title") or "widget", "svg" if code.lstrip().startswith("<svg") else "html", code)
        elif name == "artifacts":
            key, text = given.get("id"), str(given.get("content") or "")
            if given.get("command") == "update":
                edit(artifacts.get(key, key), given.get("old_str"), given.get("new_str"))
            elif key in artifacts:
                out[artifacts[key]] = text
            else:
                kind = given.get("language") or given.get("type") or ""
                artifacts[key] = add(given.get("title") or key or "artifact", ARTIFACT.get(kind, kind if kind.isalnum() else "txt"), text)
        elif name in ("present_files", "SendUserFile", "present_fs_item_for_download"):
            for p in map(str, given.get("filepaths") or given.get("files") or [path]):
                if p not in out and PurePosixPath(p).name not in {PurePosixPath(k).name for k in out}:
                    lost.append(f"shown in the chat, but its content is not in the export: {p}")
    return out, list(dict.fromkeys(lost))


def safe(name, width=60):
    """A single file or folder name that is valid on every system, "" if nothing is left."""
    name = re.sub(r'[\s<>:"/\\|?*#%`\x00-\x1f\x7f]+', "-", name)
    stem, dot, kind = name.rpartition(".") if re.search(r"[^.]\.\w{1,8}$", name) else (name, "", "")
    name = (stem.encode("utf-8", "ignore")[:width * 2].decode("utf-8", "ignore")[:width] + dot + kind).rstrip(". ")
    return "_" + name if re.match(r"(con|prn|aux|nul|com\d|lpt\d)(\.|$)", name, re.I) else name


def rebuild(c, folder):
    """Save the files made in a chat below folder. Returns the list of them as Markdown."""
    root, listed = (folder / "files").resolve(), []
    if not root.is_relative_to(folder.parent.resolve()):
        sys.exit(f"{folder / 'files'} leads out of the export folder")
    messages, written = c["_messages"], {}
    all_branches = branches(messages)
    for n, (path, _) in enumerate(all_branches, 1):
        out, lost = made([messages[i] for i in path])
        # Names used in this folder. The main branch's also holds the folders of the other branches.
        taken = {f"branch-{k}" for k in range(2, len(all_branches) + 1)} if n == 1 else set()
        for source, text in out.items():
            if written.get(source) == text:
                continue  # as in a branch before
            written.setdefault(source, text)
            parts = [p for p in map(safe, re.split(r"[\\/]+", re.sub(r"^(/home/claude|/mnt/user-data/outputs)/", "", source))) if p] or ["unnamed"]
            for i in itertools.count(1):  # two paths may end up as one name; Windows and macOS ignore case
                first = Path(parts[0])
                rel = "/".join([parts[0] if i == 1 else f"{first.stem}-{i}{first.suffix}", *parts[1:]])
                low = rel.lower()
                if not any(low == t or low.startswith(t + "/") or t.startswith(low + "/") for t in taken):
                    break
            taken.add(low)
            rel = f"branch-{n}/{rel}" if n > 1 else rel
            if not (root / rel).resolve().is_relative_to(root):
                lost.append(f"not written, its name leads out of the folder: {source}")
                continue
            write(root / rel, text)
            listed.append(f"- [{line(rel)}]({urllib.parse.quote(f'{folder.name}/files/{rel}')}), in the chat: {line(source)}")
        listed += [f"- {line(x)}" + f" (branch {n})" * (n > 1) for x in lost if f"- {line(x)}" not in listed]
    return "\n## Files made in this chat\n\n" + "\n".join(listed) + "\n" if listed else ""


def export(found, folder, force):
    if not force and (tree := work_tree(folder)):
        sys.exit(f"{folder} is inside the git work tree {tree}. The export is your conversations in plain text, and one\n"
                 "'git add' and push would publish them. Choose a folder outside it, or pass --force.")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)

    def heads():
        for f in folder.glob("*.md"):
            with open(f, encoding="utf-8", errors="replace") as text:
                if f.name != "INDEX.md" and (head := HEAD.search(text.read(4000))):
                    yield f, head

    known, count = {head[4]: f for f, head in heads()}, 0  # a file keeps its name when its conversation is renamed
    for count, c in enumerate(found, 1):
        path = known.get(c["id"]) or folder / f"{local(c['created'])[:10]}-{safe(c['title'], 50).strip('-.') or 'untitled'}-{safe(c['id'])[:8]}.md"
        made_files = rebuild(c, path.with_suffix("")) if c["source"] == "chat" else ""
        write(path, f"{NOTE}\n\n{render(c, full=c['source'] == 'chat', extra=made_files)}")
    if not count:
        sys.exit(NOTHING)
    # From the folder, not from this run: conversations whose source is gone by now stay listed.
    rows = sorted(((h[2].split(" to ")[-1], h[1], f.name, h[3]) for f, h in heads()), reverse=True)
    cell = lambda s: re.sub(r"([\\|\[\]])", r"\\\1", s)
    write(folder / "INDEX.md", "| Date | Title | Source |\n|---|---|---|\n" + "".join(
        f"| {date} | [{cell(title)}]({urllib.parse.quote(name)}) | {cell(source)} |\n" for date, title, name, source in rows))
    print(f"{count} conversations written, {len(rows)} in {folder / 'INDEX.md'}")


def copy(text):
    # Not clip.exe: it reads the old code page. PowerShell is told which encoding it gets.
    script = "Set-Clipboard -Value (New-Object IO.StreamReader([Console]::OpenStandardInput(), [Text.Encoding]::UTF8)).ReadToEnd()"
    for cmd in (["pbcopy"], ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], ["wl-copy"], ["xclip", "-selection", "clipboard"]):
        if shutil.which(cmd[0]) and not subprocess.run(cmd, input=text.encode("utf-8", "replace"), env={**os.environ, "LC_CTYPE": "UTF-8"},
                                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
            return
    sys.exit("no clipboard program worked (pbcopy, powershell.exe, wl-copy, xclip); use -o FILE")


def find(found, words, limit):
    words, hits = [w.lower() for w in words], []
    for c in found:
        main = set(branches(c["_messages"])[0][0]) if c["_messages"] else set()
        texts = [("" if i in main else "(in another branch, see --full) ", said(b)) for i, m in enumerate(c["_messages"]) for b in m["blocks"]]
        low = "\n".join([c["title"], *(t for _, t in texts)]).lower()
        if all(w in low for w in words):
            hits.append((c, texts, sum(any(map(brief, c["_messages"][i]["blocks"])) for i in main)))
    size = next(n for n in itertools.count(8) if n > 36 or len({c["id"][:n] for c, *_ in hits}) == len(hits))
    for c, texts, count in hits[:limit or None]:
        print(f"{c['id'][:size]}  {local(c['updated'])[:10]}  {c['source']}  {line(c['title'], 70)}" + (f"  [{line(c['project'], 30)}]" if c["project"] else "") + f"  {count} messages")
        where, best = max(texts, key=lambda t: sum(w in t[1].lower() for w in words), default=("", ""))
        if at := [p for p in (best.lower().find(w) for w in words) if p >= 0]:
            print(f"          {where}…{line(best[max(0, min(at) - 40):min(at) + 80])}…")
    print(f"{min(limit or len(hits), len(hits))} of {len(hits)} shown" + ", --limit 0 shows all" * (0 < limit < len(hits)), file=sys.stderr)


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--from", dest="paths", metavar="PATH", action="append",
                        help="read this instead of the usual places: a zip, a json, or a folder with exports or transcripts at any depth; repeatable")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("find", parents=[common], help="list conversations")
    p.add_argument("words", nargs="*")
    p.add_argument("--limit", type=int, default=20, help="how many to show, 0 for all (default 20)")
    p.add_argument("--source", choices=["chat", "code"])
    p = sub.add_parser("show", parents=[common], help="print conversations as Markdown")
    p.add_argument("ids", nargs="+", metavar="ID")
    p.add_argument("--full", action="store_true", help="also thinking, tool input and results, sources and the other branches")
    p.add_argument("-o", dest="file", type=Path, metavar="FILE", help="write to a file")
    p.add_argument("--copy", action="store_true", help="put it on the clipboard")
    p.add_argument("--max-chars", type=int, default=0, metavar="N", help="keep the newest whole turns; with several IDs each gets an equal share")
    p = sub.add_parser("export", parents=[common], help="write everything into a folder")
    p.add_argument("dir", type=Path, metavar="DIR")
    p.add_argument("--source", choices=["chat", "code", "all"], default="chat", help="default chat; Claude Code sessions are written in the short form")
    p.add_argument("--force", action="store_true", help="write even inside a git work tree")
    a = ap.parse_args()
    if gone := [p for p in a.paths or [] if not Path(p).exists()]:
        sys.exit(f"not found: {', '.join(gone)}")
    if a.command == "export":
        return export(conversations(a.paths, None if a.source == "all" else a.source), a.dir, a.force)
    if a.command == "find":
        found = list(conversations(a.paths, a.source))
        return find(found, a.words, a.limit) if found else sys.exit(NOTHING)
    ids = [i.lower() for i in a.ids]
    found, chosen = list(conversations(a.paths, ids=ids)), []
    for i in ids:
        match = [c for c in found if c["id"].startswith(i)]
        if len(match) != 1:
            sys.exit(f"{i}: no such conversation" if not match else f"{i} fits {len(match)} conversations: " + ", ".join(c["id"] for c in match[:5]))
        chosen += match
    room = max((a.max_chars - len(NOTE) - 9 * len(chosen)) // len(chosen), 1) if a.max_chars > 0 else 0
    text = f"{NOTE}\n\n" + "\n---\n\n".join(render(c, a.full, room) for c in chosen)
    if a.file:
        if tree := work_tree(a.file):
            print(f"note: {a.file} is inside the git work tree {tree}; do not commit it by accident", file=sys.stderr)
        write(a.file, text)
    if a.copy:
        copy(text)
    if a.file or a.copy:
        print(f"{len(text):,} characters" + f" written to {a.file}" * bool(a.file) + " on the clipboard" * a.copy, file=sys.stderr)
    else:
        print(text, end="")


if __name__ == "__main__":
    try:
        main()
        sys.stdout.flush()
    except BrokenPipeError:  # find | head
        os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
    except OSError as e:
        sys.exit(str(e))
