#!/usr/bin/env python3
"""python3 test_to_antigravity.py: made-up chats into a made-up Antigravity folder.

Checks what would hurt most if it broke: writing into storage it does not know,
touching files that were there before, losing or reordering messages, importing
more than was asked for, giving the app's token to anyone else, and an update or
undo while the app runs or that throws away what was continued in Antigravity.
"""
import contextlib
import http.server
import io
import json
import os
import sqlite3
import sys
import tempfile
import threading
from pathlib import Path

import to_antigravity as t

os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)  # set if Antigravity's agent runs this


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
        record, t.running, really = home / t.RECORD, lambda windows: False, t.running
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
        assert "aaaa0002  2026-03-01  Soup" in run(home, "--dry-run", "--match", "LEEK", "nowhere") and "kite" not in run(home, "--dry-run", "--match", "leek")
        assert run(home, "--dry-run", "--match", "soup", "风筝").count("would write") == 2 and "no chat has" in run(home, "--match", "nowhere")
        assert "fits 2" in run(home, "aaaa", ok=False) and "no such" in run(home, "cccc", ok=False)
        assert tree(app) == before and not record.exists() and "nothing to undo" in run(home, "undo")

        said = run(home, "--all")
        assert said.count("written") == 2 and "when it next starts" in said and run(home, "AAAA0001").startswith("already there")
        assert {k: v for k, v in tree(app).items() if k in before} == before and len(tree(app)) == len(before) + 4
        file = next(Path(f) for f, old in json.loads(record.read_text()).items() if old["id"] == "aaaa0001")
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

        assert "aaaa0002  Soup" in run(home, "undo") and "add the ids, or --all" in run(home, "undo") and len(tree(app)) == len(before) + 4
        t.running = lambda windows: True
        assert "is running" in run(home, "undo", "--all", ok=False) and len(tree(app)) == len(before) + 4
        t.running = lambda windows: False
        assert "fits 2" in run(home, "undo", "aaaa", ok=False) and run(home, "undo", "aaaa0002").startswith("removed")
        assert set(tree(app)) == {*before, f"conversations/{file.name}", f"annotations/{file.stem}.pbtxt"}
        assert 'aaaa0001  A "kite" \\ 风筝' in run(home, "undo", "--all") and tree(app) == before and record.read_text() == "{}"


def grow(home):
    """A newer export next to the older one."""
    (home / "data/later").mkdir()
    talk = [message(n, "human" if n % 2 else "assistant", text(f"TURN {n}")) for n in range(1, 7)]
    (home / "data/later/conversations.json").write_text(json.dumps([
        {**chat(f"aaaa000{n}", "Renamed there", *talk), "updated_at": "2026-03-09T12:00:00.000000Z"} for n in (1, 2, 3)]), encoding="utf-8")


def test_later_export():
    """What grew is brought up to date, what was continued in Antigravity is not, whatever the record looks like."""
    for first_version in (False, True):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            app, record = home / ".gemini/antigravity", home / t.RECORD
            (app / "conversations").mkdir(parents=True)
            (app / "conversation_summaries.db").write_bytes(bytes(63) + bytes([t.STORAGE]))
            (home / "data").mkdir()
            talk = [message(n, "human" if n % 2 else "assistant", text(f"TURN {n}")) for n in range(1, 5)]
            (home / "data/conversations.json").write_text(json.dumps([chat(f"aaaa000{n}", f"Talk {n}", *talk) for n in (1, 2, 3, 4)]), encoding="utf-8")
            t.running = lambda windows: False
            run(home, "--all")
            files = {old["id"]: Path(f) for f, old in json.loads(record.read_text()).items()}
            if first_version:  # the record had only the number of steps
                record.write_text(json.dumps({str(f): 4 for f in files.values()}))
            for id, sql in (("aaaa0001", "INSERT INTO steps (idx, step_type) VALUES (4, 14)"),
                            ("aaaa0002", "UPDATE steps SET step_payload = x'0801' WHERE idx = 3")):  # went back and asked something else: as many steps
                with contextlib.closing(sqlite3.connect(files[id])) as db, db:
                    db.execute(sql)
            (app / f"annotations/{files['aaaa0003'].stem}.pbtxt").write_text('title:"My title"')
            files["aaaa0004"].unlink()  # deleted in Antigravity
            grow(home)
            before = tree(app)
            t.running = lambda windows: True
            said = run(home, "update")
            assert said.count("kept, continued") == 2 and "has grown        aaaa0003" in said and "Close it, then run" in said and tree(app) == before, said
            t.running = lambda windows: False
            assert "would update     aaaa0003" in run(home, "update", "--dry-run") and tree(app) == before
            Path(f"{files['aaaa0003']}-wal").write_bytes(b"old")
            said = run(home, "update")
            assert said.count("kept, continued") == 2 and "updated          aaaa0003" in said and "aaaa0004" not in said, said
            after = tree(app)
            assert {k for k in after if after[k] != before.get(k)} == {f"conversations/{files['aaaa0003'].name}"} and after.keys() == before.keys()
            with contextlib.closing(sqlite3.connect(files["aaaa0003"])) as db:
                assert [b"TURN %d" % (n + 1) in p for n, p in db.execute("SELECT idx, step_payload FROM steps ORDER BY idx")] == [True] * 6
            assert run(home, "aaaa0003").startswith("already there")
            (home / "data/later/conversations.json").unlink()  # only the older export is left
            assert "updated" not in run(home, "update") and tree(app) == after
            assert run(home, "undo", "--all").count("kept, continued") == 2 and not files["aaaa0003"].exists()


def test_open_app():
    """The title goes to the running app, the token only to this machine."""
    asked = []

    class App(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            asked.append((self.path, self.headers["x-antigravity-csrf-token"], json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(200 if self.headers["x-antigravity-csrf-token"] == 'a"b' else 403)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), App)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ.update(ANTIGRAVITY_LS_ADDRESS=f"127.0.0.1:{server.server_port}", ANTIGRAVITY_CSRF_TOKEN='a"b')
    assert t.show("x", 'A "kite" \\ 风筝', False)
    assert asked == [("/product.v1.ConversationService/UpdateConversation", 'a"b', {"conversationId": "x", "annotations": {"title": 'A "kite" \\ 风筝'}})]
    os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "old"
    assert not t.show("x", "", False) and len(asked) == 2
    for address in ("", "example.com:80", f"127.0.0.1:{server.server_port}@example.com", "127.0.0.1:1"):
        os.environ["ANTIGRAVITY_LS_ADDRESS"] = address
        assert not t.show("x", "", False)
    del os.environ["ANTIGRAVITY_LS_ADDRESS"]
    server.shutdown()


def test_install():
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp), "install")
        skill = (Path(tmp) / ".gemini/config/skills/claude-chats/SKILL.md").read_text(encoding="utf-8")
        assert skill.startswith("---\nname: claude-chats\n") and sys.executable in skill and "{" not in skill
        assert str(t.REPO / "to_antigravity.py") in skill and str(t.REPO / "chats.py") in skill and "wsl.exe" not in skill
        if not t.WIN:
            os.environ["WSL_DISTRO_NAME"] = "Some-Distro"
            run(Path(tmp), "install", "--windows")
            skill = (Path(tmp) / ".gemini/config/skills/claude-chats/SKILL.md").read_text(encoding="utf-8")
            assert f"& 'wsl.exe' '-d' 'Some-Distro' '--exec' '{sys.executable}' '{t.REPO / 'to_antigravity.py'}' '--windows' --dry-run --match" in skill


if __name__ == "__main__":
    test_all()
    test_later_export()
    test_open_app()
    test_install()
    print("ok")
