#!/usr/bin/env python3
"""python3 test_to_antigravity.py: made-up chats into a made-up Antigravity folder.

Checks what would hurt most if it broke: writing while the app runs or into storage
it does not know, touching files that were there before, losing or reordering
messages, and an undo that throws away a conversation continued in Antigravity.
"""
import contextlib
import io
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

import to_antigravity as t


def parse(data):
    """A protobuf message as [(field, number or bytes)]."""
    def varint():
        nonlocal at
        n = shift = 0
        while True:
            byte, at = data[at], at + 1
            n |= (byte & 127) << shift
            if byte < 128:
                return n
            shift += 7
    at, out = 0, []
    while at < len(data):
        key = varint()
        value = varint()
        if key & 7 == 2:
            value, at = data[at:at + value], at + value
        out.append((key >> 3, value))
    return out


def run(home, *args, ok=True):
    sys.argv = ["to_antigravity.py", "--home", str(home), "--from", str(home / "data"), *args]
    with contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")) as out:
        try:
            t.main()
            failed = ""
        except SystemExit as e:
            failed = str(e.code)
        out.flush()
        said = out.buffer.getvalue().decode()
    assert bool(failed) != ok, failed or said
    return failed or said


def message(n, sender, *content):
    return {"uuid": f"m{n}", "parent_message_uuid": f"m{n - 1}" if n > 1 else "00000000-0000-4000-8000-000000000000", "sender": sender,
            "created_at": f"2026-03-01T10:0{n}:00.000000Z", "text": "", "content": list(content), "attachments": [], "files": []}


def text(s):
    return {"type": "text", "text": s}


def chat(id, name, *messages):
    return {"uuid": id, "name": name, "created_at": "2026-03-01T10:00:00.000000Z", "updated_at": "2026-03-01T12:00:00.000000Z", "chat_messages": list(messages)}


def tree(folder):
    return {f.relative_to(folder).as_posix(): f.read_bytes() for f in folder.rglob("*") if f.is_file()}


def test_all():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        app = home / ".gemini/antigravity"
        t.DONE, t.running, really = home / "state/antigravity.json", lambda windows: False, t.running
        assert really(False) in (True, False)  # the list of programs can be read here
        (home / "data").mkdir()
        (home / "data/conversations.json").write_text(json.dumps([
            chat("aaaa0001", 'A "kite" \\ 风筝', message(1, "human", text("How do kites fly? \ud83d")), message(
                2, "assistant", {"type": "thinking", "thinking": "LIFT"}, {"type": "tool_use", "id": "x", "name": "web search", "input": {"query": "风"}},
                {"type": "tool_result", "tool_use_id": "x", "content": "WIND"}, text("With " + "wind " * 100)), message(3, "human", text("Thanks"))),
            chat("aaaa0002", "Soup", message(1, "human", text("Leek?")), message(2, "assistant", text("Yes."))),
            chat("bbbb0003", "Nothing")]), encoding="utf-8")

        assert "start Antigravity once" in run(home, "--all", ok=False)
        (app / "conversations").mkdir(parents=True)
        (app / "conversations/other.db").write_text("not ours")
        for version in (t.STORAGE + 1, t.STORAGE):
            with contextlib.closing(sqlite3.connect(app / "conversation_summaries.db")) as db:
                db.execute("CREATE TABLE IF NOT EXISTS x (y)")
                db.execute(f"PRAGMA user_version = {version}")
            if version != t.STORAGE:
                assert "nothing was changed" in run(home, "--all", ok=False)
        before = tree(app)
        assert run(home, "--all", "--dry-run").count("would write") == 2
        t.running = lambda windows: True
        assert "is running" in run(home, "--all", ok=False) and "is running" in run(home, "undo", ok=False)
        t.running = lambda windows: False
        assert "fits 2" in run(home, "aaaa", ok=False) and "no such" in run(home, "cccc", ok=False)
        assert tree(app) == before and not t.DONE.exists()

        assert run(home, "--all").count("written") == 2 and run(home, "AAAA0001").startswith("already there")
        assert {k: v for k, v in tree(app).items() if k in before} == before and len(tree(app)) == len(before) + 4
        file = next(Path(f) for f, n in json.loads(t.DONE.read_text()).items() if n == 5)
        assert (app / f"annotations/{file.stem}.pbtxt").read_text(encoding="utf-8") == 'title:"A \\"kite\\" \\\\ 风筝"'
        with contextlib.closing(sqlite3.connect(file)) as db:
            rows = db.execute("SELECT idx, step_type, metadata, step_payload FROM steps ORDER BY idx").fetchall()
            assert db.execute("SELECT cascade_id FROM trajectory_meta").fetchall() == [(file.stem,)]
        assert [r[:2] for r in rows] == [(0, t.USER), (1, t.MODEL), (2, t.TOOL), (3, t.MODEL), (4, t.USER)]
        body = [dict(parse(parse(r[3])[-1][1])) for r in rows]
        call = {1: b"call_1", 2: b"web_search", 3: '{"query": "风"}'.encode()}
        assert body[0][2] == b"How do kites fly? ?" and body[1][3] == b"LIFT" and dict(parse(body[1][7])) == call
        assert dict(parse(body[2][2])) == call and body[2][3] == b"WIND" and body[3][1].startswith(b"With wind") and body[4][2] == b"Thanks"
        assert [dict(parse(dict(parse(r[2]))[1]))[1] for r in rows] == [1772359260, 1772359320, 1772359320, 1772359320, 1772359380]

        with contextlib.closing(sqlite3.connect(file)) as db, db:  # as if the user had written the next message
            db.execute("INSERT INTO steps (idx, step_type) VALUES (5, 14)")
        said = run(home, "undo")
        assert said.count("removed") == 1 and f"kept, you continued it: {file.stem}" in said
        assert set(tree(app)) == {*before, f"conversations/{file.name}", f"annotations/{file.stem}.pbtxt"}
        assert list(json.loads(t.DONE.read_text())) == [str(file)] and run(home, "aaaa0002").startswith("written")


if __name__ == "__main__":
    test_all()
    print("ok")
