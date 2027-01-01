#!/usr/bin/env python3
"""python3 test_chats.py: find, show and export over made-up conversations in a temp folder.

Checks what would hurt most if it broke: showing the wrong branch, losing part of
a conversation without saying so, writing outside the folder, and using up the
machine's memory (every run of the tool gets a memory and a time limit).
"""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import chats

REPO = Path(__file__).resolve().parent
try:
    import resource
    limit = {"preexec_fn": lambda: resource.setrlimit(resource.RLIMIT_AS, (1_000_000_000,) * 2)} if sys.platform == "linux" else {}
except ImportError:  # Windows
    limit = {}


def run(home, *args, ok=True):
    """Runs the tool on home/data only, never on this machine's own conversations."""
    r = subprocess.run([sys.executable, str(REPO / "chats.py"), args[0], "--from", str(home / "data"), *map(str, args[1:])],
                       capture_output=True, encoding="utf-8", timeout=60, **limit)
    assert (r.returncode == 0) == ok and "Traceback" not in r.stderr, r.stdout + r.stderr
    return r.stdout if ok else r.stderr


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def text(t):
    return {"type": "text", "text": t}


def tool(name, result="done", error=False, **given):
    id = f"t{id_of.__next__()}"
    return [{"type": "tool_use", "id": id, "name": name, "input": given}] + (
        [{"type": "tool_result", "tool_use_id": id, "name": name, "content": [text(result)], "is_error": error}] if result is not None else [])


id_of = iter(range(10**6))


def msg(id, parent, sender, *content, **more):
    day = int(re.sub(r"\D", "", id) or 0)
    return {"uuid": id, "parent_message_uuid": parent, "sender": sender, "created_at": f"2026-03-01T10:{day:02}:00.000000Z",
            "text": "", "content": [text(c) if isinstance(c, str) else c for c in content], "attachments": [], "files": [], **more}


def conv(id, name, *messages, updated="2026-03-01T12:00:00.000000Z"):
    return {"uuid": id, "name": name, "created_at": "2026-03-01T10:00:00.000000Z", "updated_at": updated, "chat_messages": list(messages)}


def rec(id, parent, kind, content, minute=0, **more):
    return {"parentUuid": parent, "isSidechain": False, "type": kind, "message": {"role": kind, "content": content}, "uuid": id,
            "timestamp": f"2026-04-01T09:{minute:02}:00.000Z", "cwd": "/home/me/code/kite-app", **more}


def jsonl(*records):
    return "".join((r if isinstance(r, str) else json.dumps(r, separators=(",", ":"))) + "\n" for r in records)


def test_branches():
    """The newest leaf decides; broken or circular links neither hang nor hide messages."""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        put(home / "data/conversations.json", [
            conv("aaaa0001", "Kites", msg("m1", chats.ROOT, "human", "how do kites fly"), msg("m2", "m1", "assistant", "OLD ANSWER"),
                 msg("m3", "m1", "assistant"), msg("m4", "m3", "human", "and box kites"), msg("m5", "m4", "assistant", "NEW ANSWER")),
            conv("aaaa0002", "Edited start", msg("m1", chats.ROOT, "human", "FIRST TRY"), msg("m2", chats.ROOT, "human", "SECOND TRY")),
            conv("bbbb0001", "Broken links", msg("m1", "gone", "human", "one"), msg("m2", "m3", "assistant", "two"), msg("m3", "m2", "human", "three")),
            conv("bbbb0002", "Itself", msg("m1", "m1", "human", "alone")),
        ])
        kites = run(home, "show", "aaaa0001")
        assert "NEW ANSWER" in kites and "OLD ANSWER" not in kites
        assert "FIRST TRY" not in run(home, "show", "aaaa0002")
        full = run(home, "show", "aaaa0001", "--full")
        assert re.search(r"## 1\. User.*Branch 2, further down.*## 2\. Claude.*Empty in the export.*NEW ANSWER.*# Branch 2, .*from turn 1\n.*OLD ANSWER", full, re.S), full
        assert "in another branch" in run(home, "find", "old", "answer") and "in another branch" not in run(home, "find", "new", "answer")
        broken = run(home, "show", "bbbb0001")
        assert broken.index("one") < broken.index("two") < broken.index("three")
        assert "alone" in run(home, "show", "bbbb0002")
        assert "fits 2 conversations" in run(home, "show", "aaaa", ok=False) and "no such" in run(home, "show", "ffff", ok=False)
        main = chats.turns(next(c for c in chats.conversations([home / "data"]) if c["id"] == "aaaa0001"), full=True)
        assert [t["text"] for t in main] == ["how do kites fly", "and box kites", "NEW ANSWER"]


def test_code():
    """Claude Code: compaction, retried requests, rewinds, wrappers, subagents, two copies of one session."""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        noise = "<system-reminder>\nNOISE\n</system-reminder>"
        before = [
            rec("u1", None, "user", "<command-name>/model</command-name>\n  <command-message>NOISE</command-message>\n  <command-args>big</command-args>"),
            rec("u2", "u1", "user", f"{noise}build a kite planner", 1, origin={"kind": "human"}),
            rec("a1", "u2", "assistant", [{"type": "thinking", "thinking": "SECRET THOUGHT"}, text("starting")], 2),
            rec("a2", "a1", "assistant", [{"type": "tool_use", "id": "x1", "name": "Bash", "input": {"command": "make", "description": "Run the build"}}], 3),
            rec("r1", "a2", "user", [{"type": "tool_result", "tool_use_id": "x1", "content": "BUILD OUTPUT"}], 4),
            rec("a3", "r1", "assistant", [text("WORK BEFORE THE RETRY")], 5),
            {"parentUuid": "u2", "isSidechain": False, "type": "system", "subtype": "api_error", "uuid": "s1", "timestamp": "2026-04-01T09:06:00.000Z"},
            rec("a4", "s1", "assistant", [text("work after the retry")], 6),
            rec("u3", "a4", "user", "REWOUND PROMPT", 7), rec("a5", "u3", "assistant", [text("REWOUND ANSWER")], 8),
        ]
        after = [
            rec("u4", "a4", "user", "add wind data", 9),
            {"parentUuid": None, "logicalParentUuid": "u4", "isSidechain": False, "type": "system", "subtype": "compact_boundary", "uuid": "s2"},
            rec("u5", "s2", "user", "SUMMARY TEXT", 10, isCompactSummary=True),
            rec("z1", "u5", "user", "SIDECHAIN", 10, isSidechain=True),
            rec("u6", "u5", "user", "<task-notification>NOISE</task-notification>", 10, origin={"kind": "task-notification"}),
            rec("a6", "u6", "assistant", [text("wind data is in")], 11),
            {"parentUuid": "a6", "isSidechain": False, "type": "attachment", "uuid": "q1", "timestamp": "2026-04-01T09:12:00.000Z",
             "attachment": {"type": "queued_command", "commandMode": "prompt", "prompt": "typed meanwhile", "origin": {"kind": "human"}}},
            {"type": "custom-title", "customTitle": "Kite planner", "sessionId": "cccc0001"},
        ]
        put(home / "data/linux/projects/p/cccc0001.jsonl", jsonl(*before))
        put(home / "data/windows/projects/p/cccc0001.jsonl", jsonl(*before, *after))
        put(home / "data/windows/projects/p/agent-9.jsonl", jsonl(rec("g1", None, "user", "SUBAGENT")))
        put(home / "data/windows/projects/p/cccc0001/subagents/x.jsonl", jsonl(rec("g1", None, "user", "SUBAGENT")))
        put(home / "data/linux/projects/p/cccc0002.jsonl", jsonl(*after[1:]))
        listed = run(home, "find", "--source", "code")
        assert listed.count("cccc0001") == 1 and "Kite planner  [kite-app]" in listed and "SUBAGENT" not in listed, listed
        shown = run(home, "show", "cccc0001")
        for wanted in ("/model big", "build a kite planner", "starting", "[tool Bash: Run the build]", "WORK BEFORE THE RETRY",
                       "work after the retry", "add wind data", "wind data is in", "typed meanwhile"):
            assert wanted in shown, wanted
        for unwanted in ("NOISE", "REWOUND", "SUMMARY TEXT", "SIDECHAIN", "SECRET", "BUILD OUTPUT"):
            assert unwanted not in shown, unwanted
        assert "SUMMARY TEXT" in run(home, "show", "cccc0002"), "the summary is all that is left of what came before"
        full = run(home, "show", "cccc0001", "--full")
        assert "SECRET THOUGHT" in full and "BUILD OUTPUT" in full
        c = next(c for c in chats.conversations([home / "data"], "code") if c["id"] == "cccc0001")
        assert c["cwd"] == "/home/me/code/kite-app" and [t["role"] for t in chats.turns(c)] == ["user", "assistant", "user", "assistant", "user"]
        assert chats.turns(c)[1]["tools"] == [{"name": "Bash", "input": {"command": "make", "description": "Run the build"}, "result": ""}]
        assert chats.turns(c, full=True)[1]["tools"][0]["result"] == "BUILD OUTPUT" and "SECRET" in chats.turns(c, full=True)[1]["thinking"]


def test_find_and_limits():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        old = conv("dddd0001", "Soup", msg("m1", chats.ROOT, "human", "Leek SOUP for 风筝 day"))
        new = conv("dddd0001", "Soup", *old["chat_messages"], *(msg(f"m{n}", f"m{n - 1}", "assistant" if n % 2 == 0 else "human", f"turn {n} " + "x" * 300)
                                                                 for n in range(2, 12)), updated="2026-03-02T12:00:00.000000Z")
        other = conv("dddd0002", "Bread", msg("m1", chats.ROOT, "human", "leek bread", attachments=[{"file_name": "r.txt", "extracted_content": "RYE FLOUR"}],
                                             files=[{"file_uuid": "f", "file_name": "photo.png"}]))
        (home / "data").mkdir()
        for name, items in (("one.zip", [old]), ("two.zip", [new])):
            with zipfile.ZipFile(home / "data" / name, "w") as z:
                z.writestr("conversations.json", json.dumps(items))
        put(home / "data/conversations/dddd0002.json", other)
        listed = run(home, "find")
        assert listed.index("dddd0001") < listed.index("dddd0002") and listed.count("dddd0001") == 1 and "11 messages" in listed, listed
        assert "dddd0002" not in run(home, "find", "leek", "soup") and "风筝" in run(home, "find", "风筝")
        assert "dddd0002" in run(home, "find", "rye flour") and run(home, "find", "nowhere") == ""
        assert len(run(home, "find", "--limit", "1").splitlines()) == 1
        bread = run(home, "show", "dddd0002")
        assert "RYE FLOUR" in bread and "[file photo.png, content not included]" in bread
        short = run(home, "show", "dddd0001", "--max-chars", "1500")
        kept = [int(n) for n in re.findall(r"^turn (\d+) ", short, re.M)]
        assert len(short) <= 1500 and kept and kept == list(range(12 - len(kept), 12)) and f"({11 - len(kept)} older turns left out" in short, short
        both = run(home, "show", "dddd0001", "dddd0002", "--max-chars", "3000")
        assert len(both) <= 3000 and "RYE FLOUR" in both and both.count("given to you as background") == 1
        run(home, "show", "dddd0001", "-o", home / "out.md")
        assert "风筝" in (home / "out.md").read_text(encoding="utf-8")


def test_export():
    with tempfile.TemporaryDirectory() as tmp:
        home, out = Path(tmp) / "h", Path(tmp) / "h/out"
        widget = {"title": "wind map", "widget_code": "<svg>1</svg>"}
        chat = conv("eeee0001", "Plan: a/b? <kite>|*", msg("m1", chats.ROOT, "human", "make files", {"type": "injected_prompt_block", "prompt": "INJECTED", "injection_source": "date_note"}),
                    msg("m2", "m1", "assistant",
                        {"type": "thinking", "thinking": "WHOLE THOUGHT", "summaries": []}, {"type": "thinking", "thinking": "", "summaries": [{"summary": "ONLY SUMMARY"}]},
                        {"type": "thinking", "thinking": "", "summaries": []},
                        {**text("sourced"), "citations": [{"details": {"type": "web", "url": "https://example.com/wind"}}]},
                        *tool("create_file", path="/home/claude/plan.md", file_text="one two two"), *tool("str_replace", path="/home/claude/plan.md", old_str="two", new_str="2"),
                        *tool("Edit", file_path="/home/claude/plan.md", old_string="", new_string="BOOM" * 1000), *tool("str_replace", path="/home/claude/plan.md", old_str="absent", new_str="x"),
                        *tool("Edit", file_path="/tmp/script-made.py", old_string="a", new_string="b"), *tool("Write", "no", True, file_path="/home/claude/failed.md", content="x"),
                        *tool("Write", file_path="/mnt/user-data/outputs/PLAN.md", content="other"), *tool("create_file", path="../../../escape.txt", file_text="contained"),
                        *tool("Write", file_path="C:\\Users\\me\\con.txt", content="device"), *tool("Write", file_path="branch-2", content="like a folder of ours"),
                        *tool("visualize:show_widget", **widget), *tool("mcp__visualize__show_widget", **widget), *tool("visualize:show_widget", **{**widget, "widget_code": "<p>2</p>"}),
                        *tool("artifacts", command="create", id="k", title="Notes", type="text/markdown", content="draft"),
                        *tool("artifacts", command="update", id="k", old_str="draft", new_str="final"),
                        *tool("present_files", filepaths=["/mnt/user-data/outputs/plan.md", "/mnt/user-data/outputs/plan.pdf"]),
                        *tool("bash_tool", "LONG" * 5000, command="make\nall"), *tool("web_search", None, query="kites")),
                    msg("m3", "m1", "assistant", {"type": "tool_result", "name": "web_search", "content": [{"type": "knowledge", "title": "Wind", "url": "https://example.com/w",
                                                       "text": "gusts", "links": ["https://example.com/deep"], "prompt_context_metadata": {"age": "3 days"}}, {"type": "image", "file_uuid": "f"}]},
                        *tool("create_file", path="/home/claude/plan.md", file_text="newest branch"), text="ONLY IN PLAIN TEXT"))
        design = {"uuid": "eeee0002", "title": "Logo", "project": {"name": "Kite"}, "created_at": "2026-03-01T10:00:00Z", "updated_at": "2026-03-01T10:00:00Z", "messages": [
            {"uuid": "d1", "role": "user", "created_at": "2026-03-01T10:00:00Z", "content": {"content": "draw it", "attachments": [{"name": "s.txt", "content": "SKETCH"}]}},
            {"uuid": "d2", "role": "assistant", "created_at": "2026-03-01T10:01:00Z", "content": {"content": "ok", "contentBlocks": [
                text("drawing"), {"type": "tool_call", "toolCall": {"id": "c", "type": "x", "name": "write_file", "input": {"path": "logo.md", "content": "LOGO"}, "output": "WROTE"}},
                {"type": "user_interjection", "message": {"content": "make it red"}}]}}]}
        put(home / "data/conversations.json", [chat, conv("eeee0003", "")])
        put(home / "data/design_chats/eeee0002.json", design)
        put(home / "data/cccc0001.jsonl", jsonl(rec("u1", None, "user", "code session")))
        run(home, "export", out)
        names = sorted(f.name for f in out.glob("*.md"))
        assert len(names) == 4 and not [n for n in names if re.search(r'[<>:"/\\|?*\s]', n)], names
        md = next(out.glob("*eeee0001.md"))
        text_ = md.read_text(encoding="utf-8")
        for wanted in ("WHOLE THOUGHT", "ONLY SUMMARY", "(Empty in the export.)", "INJECTED", "<https://example.com/wind>", "LONG" * 5000, "BOOM" * 1000, "**No result** in the export",
                       "not in the export: /mnt/user-data/outputs/plan.pdf", "their old text was not found, so the file may differ: /home/claude/plan.md",
                       "the file itself is not in the export: /tmp/script-made.py", "# Branch 2, ", "[Wind](https://example.com/w), 3 days\ngusts\nLinks on the page:\nhttps://example.com/deep", "[image, not included]", "ONLY IN PLAIN TEXT"):
            assert wanted in text_, wanted[:80]
        made = {f.relative_to(md.with_suffix("") / "files").as_posix(): f.read_text(encoding="utf-8") for f in md.with_suffix("").rglob("*") if f.is_file()}
        assert made == {"plan.md": "newest branch", "branch-2/plan.md": "one 2 two", "branch-2/PLAN-2.md": "other", "branch-2/escape.txt": "contained",
                        "branch-2/C-/Users/me/_con.txt": "device", "branch-2/branch-2": "like a folder of ours", "branch-2/wind-map.svg": "<svg>1</svg>",
                        "branch-2/wind-map-2.svg": "<svg>1</svg>", "branch-2/wind-map.html": "<p>2</p>", "branch-2/Notes.md": "final"}, made
        logo = next(out.glob("*eeee0002.md")).read_text(encoding="utf-8")
        assert all(w in logo for w in ("SKETCH", "WROTE", "make it red", "Claude Design, Kite")) and "No messages in the export" in next(out.glob("*eeee0003.md")).read_text(encoding="utf-8")
        every = lambda: {f.relative_to(out): f.read_bytes() for f in out.rglob("*") if f.is_file()}
        first = every()
        run(home, "export", out)
        assert every() == first, "second export changed something"
        assert not [f for f in Path(tmp).rglob("escape*") if out not in f.parents], "wrote outside the folder"
        chat["name"], chat["updated_at"] = "Renamed", "2026-03-05T10:00:00Z"
        put(home / "data/conversations.json", [chat])  # one conversation is gone from the source
        run(home, "export", out, "--source", "all")
        index = (out / "INDEX.md").read_text(encoding="utf-8")
        assert sorted(f.name for f in out.glob("*.md") if "cccc0001" not in f.name) == names and "[Renamed]" in index and index.count("](") == 4, index
        assert "code session" in next(out.glob("*cccc0001.md")).read_text(encoding="utf-8")
        (home / "none/data").mkdir(parents=True)
        assert "no conversations found" in run(home / "none", "export", home / "none/out", ok=False)
        (home / "repo/.git").mkdir(parents=True)
        assert "git work tree" in run(home, "export", home / "repo/sub", ok=False) and not (home / "repo/sub").exists()
        run(home, "export", home / "repo/sub", "--force")
        assert (home / "repo/sub/INDEX.md").exists()


def test_same_names_end():
    """Many files with one title, and a main branch file called like the folder of another branch. Once an endless loop."""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        widgets = [b for n in range(50) for b in tool("show_widget", title="same", widget_code=f"<p>{n}</p>")]
        put(home / "data/conversations.json", [conv("ffff0001", "Loop", msg("m1", chats.ROOT, "human", "go"), msg("m2", "m1", "assistant", *tool("Write", file_path="branch-2/a.md", content="old")),
                                                    msg("m3", "m1", "assistant", *widgets, *tool("Write", file_path="branch-2", content="new")))])
        run(home, "export", home / "out")
        saved = {f.name: f.read_text(encoding="utf-8") for f in (home / "out").rglob("files/**/*") if f.is_file()}
        assert len(saved) == 52 and saved["same-50.html"] == "<p>49</p>" and saved["branch-2-2"] == "new" and saved["a.md"] == "old", sorted(saved)


def test_several_exports():
    """Exports side by side, in any layout: each chat once, in its newest version, and those deleted since still from the old one."""
    grown = [msg(f"m{n}", f"m{n - 1}" if n > 1 else chats.ROOT, "assistant" if n % 2 == 0 else "human", f"turn {n}") for n in range(1, 7)]
    later = "2026-03-09T12:00:00.000000Z"
    old = [conv("aaaa0001", "Grown", *grown[:2]), conv("aaaa0002", "Deleted", *grown[:3]), conv("aaaa0003", "Emptied", *grown[:4])]
    new = [conv("aaaa0001", "Grown", *grown, updated=later), conv("aaaa0003", "Emptied", updated=later), conv("aaaa0004", "New", *grown[:1], updated=later)]
    for first, second in (("2026-03-02/data.zip", "2026-03-09/data.zip"), ("b/data.zip", "a/data.zip"), ("data.zip", "data (1).zip")):
        with tempfile.TemporaryDirectory() as tmp:
            for name, items in ((first, old), (second, new)):
                (Path(tmp) / name).parent.mkdir(exist_ok=True)
                with zipfile.ZipFile(Path(tmp) / name, "w") as z:
                    z.writestr("conversations.json", json.dumps(items))
            found = [(c["title"], len(chats.turns(c))) for c in chats.conversations([tmp])]
            assert sorted(found) == [("Deleted", 3), ("Emptied", 4), ("Grown", 6), ("New", 1)], found


def test_damage():
    """Damaged input is skipped and counted, the rest still comes through."""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        put(home / "data/conversations.json", [conv("abcd0001", "Good", msg("m1", chats.ROOT, "human", "fine \ud83d"), {"uuid": "m2", "content": [7]}), {"uuid": "abcd0002", "chat_messages": 5}])
        put(home / "data/conversations/cut.json", '[{"uuid": "abcd0003", "chat_mess')
        put(home / "data/settings.json", "{not for us")
        put(home / "data/bad.zip", "not a zip")
        put(home / "data/p/abcd0004.jsonl", jsonl(rec("u1", None, "user", "still here"), '{"half": ', '{"type":"user","message":{"content":[{"type":"tool_result","content":"cut', "[1]", "\0\0\0"))
        r = subprocess.run([sys.executable, str(REPO / "chats.py"), "find", "--from", str(home / "data")], capture_output=True, encoding="utf-8", timeout=60, **limit)
        assert r.returncode == 0 and "abcd0001" in r.stdout and "abcd0004" in r.stdout, r.stdout + r.stderr
        assert "skipped 8 damaged" in r.stderr and "4 in " in r.stderr and "settings" not in r.stderr, r.stderr
        assert "fine ?" in run(home, "show", "abcd0001") and "not found" in run(home, "find", "--from", home / "nothing", ok=False)
        with contextlib.redirect_stderr(io.StringIO()) as said:
            assert len(list(chats.conversations([home / "data"]))) == 2 and "skipped 8" in said.getvalue()


if __name__ == "__main__":
    test_branches()
    test_code()
    test_find_and_limits()
    test_export()
    test_same_names_end()
    test_several_exports()
    test_damage()
    print("ok")
