#!/usr/bin/env python3
"""python3 test_to_codex.py: made-up chats, a Codex home in a temp folder, a fake local model.

Checks what would hurt most if it broke: turns missing or out of order, a next message
that goes out without the history, duplicates, and undo deleting what the user wrote.
The live part needs a codex program: on PATH, or CODEX=/path/to/codex.
"""
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import to_codex

REPO = Path(__file__).resolve().parent


def chat(n, title, *texts, **extra):
    """An exported chat: texts alternate between the user and Claude; a dict or list is taken as content blocks."""
    messages = [{"uuid": f"{n}-{i}", "sender": "assistant" if i % 2 else "human", "created_at": f"2025-03-0{n}T10:{i:02d}:00Z", "text": "",
                 "content": t if isinstance(t, list) else [{"type": "text", "text": t}]} for i, t in enumerate(texts)]
    messages[0].update(extra)
    return {"uuid": f"{n}" * 8 + "-0000-4000-8000-000000000000", "name": title, "created_at": f"2025-03-0{n}T10:00:00Z",
            "updated_at": f"2025-03-0{n}T11:00:00Z", "chat_messages": messages}


MADE = [{"type": "thinking", "thinking": "QUIET"}, {"type": "tool_use", "id": "t", "name": "create_file", "input": {"path": "plan.md", "file_text": "# Plan\n```\nbake\n```"}},
        {"type": "tool_result", "tool_use_id": "t", "content": [{"type": "text", "text": "RESULT"}]}, {"type": "text", "text": "Wrote plan.md."}]
BREAD = ["How long? 面团\u2028 \ud800", "Four hours.", "continue", MADE]


def run(home, *args, ok=True):
    """Never touches this machine's own conversations or Codex home."""
    r = subprocess.run([sys.executable, str(REPO / "to_codex.py"), *args, "--from", str(home / "data"), "--codex-home", str(home / ".codex")],
                       capture_output=True, encoding="utf-8", timeout=100)
    assert (r.returncode == 0) == ok and "Traceback" not in r.stderr, r.stdout + r.stderr
    return r.stdout if ok else r.stderr


def export(home, *chats):
    (home / "data/conversations.json").write_text(json.dumps(chats), encoding="utf-8")


class Model(http.server.BaseHTTPRequestHandler):
    """Answers every request of the Responses API with "fake answer" and keeps what was asked."""
    asked = []

    def log_message(self, *_):
        pass

    def do_POST(self):
        self.asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        item = {"type": "message", "id": "m", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": "fake answer", "annotations": []}]}
        done = {"id": "r", "object": "response", "created_at": 1, "status": "completed", "model": "fake", "output": [item],
                "usage": {"input_tokens": 9, "output_tokens": 1, "total_tokens": 10}}
        events = [("response.created", {"response": {**done, "status": "in_progress", "output": []}}), ("response.output_item.added", {"output_index": 0, "item": item}),
                  ("response.output_item.done", {"output_index": 0, "item": item}), ("response.completed", {"response": done})]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write("".join(f"event: {e}\ndata: {json.dumps({'type': e, 'sequence_number': i, **d})}\n\n" for i, (e, d) in enumerate(events)).encode())


def texts(codex, thread):
    items = [i for t in codex("thread/read", threadId=thread, includeTurns=True)["thread"]["turns"] for i in t["items"]]
    return [i["text"] if i["type"] == "agentMessage" else i["content"][0]["text"] for i in items if "EXTERNAL SESSION" not in i.get("text", "")]


def offline(home):
    export(home, chat(1, "Bread", *BREAD), chat(2, "Long", *["x" * 250_000] * 6))
    before = sorted(home.rglob("*"))
    assert "4 to import" in run(home, "--all", "--dry-run") and sorted(home.rglob("*")) == before, "a dry run must not write"
    assert "no conversation" in run(home, "77", "--dry-run", ok=False)
    found = {c["title"]: c for c in to_codex.conversations([home / "data"], "chat")}
    long = to_codex.parts(found["Long"], False)
    assert [len(p) for p in long] == [2, 2, 2] and all(p[0][0] == "user" for p in long), "each part starts with a question"
    short, full = (to_codex.parts(found["Bread"], f)[0][-1][2] for f in (False, True))
    assert "file_text:\n````\n# Plan\n```\nbake\n```\n````" in short and "QUIET" not in short and "RESULT" not in short
    assert "QUIET" in full and "RESULT" in full
    lines = to_codex.session("T", [("user", "2025-03-01T10:00:00Z", "a\ud800\nb")], "/x").decode("utf-8").splitlines()
    assert len(lines) == 2 and json.loads(lines[1])["message"]["content"][0]["text"] == "a?\nb"


def live(home, program):
    model = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    (home / ".codex/config.toml").write_text(f'model = "fake"\nmodel_provider = "fake"\n[model_providers.fake]\nname = "fake"\n'
                                             f'base_url = "http://127.0.0.1:{model.server_port}/v1"\nwire_api = "responses"\n', encoding="utf-8")
    start = lambda: to_codex.Codex(program, home / ".codex", str)
    listed = lambda codex: {t["name"]: t for t in codex("thread/list", useStateDbOnly=True)["data"]}
    names = {"Bread", "Long", "Long (part 2)", "Long (part 3)"}
    assert "4 imported" in run(home, "--all", "--codex", program)
    assert "0 to import, 4 already there" in run(home, "--all", "--codex", program)
    with start() as codex:
        threads = listed(codex)
        assert set(threads) == names and len(codex("thread/list")["data"]) == 4, threads.keys()
        assert threads["Bread"]["recencyAt"] == 1740823380, "sorted by the date of the last message"
        bread = threads["Bread"]["id"]
        old = texts(codex, bread)
        assert old[:3] == ["How long? 面团\u2028 ?", "Four hours.", "continue"] and "# Plan" in old[3] and len(old) == 4, old
        codex("thread/resume", threadId=bread)
        codex("turn/start", threadId=bread, input=[{"type": "text", "text": "continue"}])
        codex.until(lambda m: m.get("method") == "turn/completed")
        sent = [c["text"] for i in Model.asked[-1]["input"] if i.get("type") == "message" for c in i["content"] if "text" in c]
        assert [t for t in sent if t in old] == [*old, "continue"], "the model must get the whole history, then the new message"
        assert texts(codex, bread) == [*old, "continue", "fake answer"] and listed(codex)["Bread"]["id"] == bread, "the title must survive"
    # both chats went on in Claude: the untouched thread grows, the one continued in Codex is left alone
    export(home, chat(1, "Bread", *BREAD, "And then?", "Eat."), chat(2, "Long", *["x" * 250_000] * 6, "More?", "No."))
    out = run(home, "--all", "--codex", program)
    assert "1 imported" in out and "changed since" in out, out
    with start() as codex:
        assert set(listed(codex)) == names and texts(codex, listed(codex)["Long (part 3)"]["id"])[-2:] == ["More?", "No."]
        assert texts(codex, bread)[-1] == "fake answer"
    out = run(home, "undo", "--codex", program)
    assert out.count("\n- ") + out.startswith("- ") == 3 and "Bread  (kept: you continued it in Codex)" in out, out
    with start() as codex:
        assert set(listed(codex)) == {"Bread"} and texts(codex, bread)[-1] == "fake answer"
        codex("thread/delete", threadId=bread)
    assert "- 11111111" in run(home, "undo", "--codex", program), "a thread deleted in Codex is forgotten"
    assert not (home / ".codex/harness-port").exists() and not list(home.glob("Documents/Codex/*"))
    assert "4 imported" in run(home, "--all", "--codex", program), "after undo it can be imported again"


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    program = os.environ.get("CODEX") or shutil.which("codex") or ""
    program = "" if os.name != "nt" and program.startswith("/mnt/") else program
    with tempfile.TemporaryDirectory(prefix="to-codex-", ignore_cleanup_errors=True) if sys.version_info >= (3, 10) else tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        for d in ("data", ".codex"):
            (home / d).mkdir()
        offline(home)
        if program:
            live(home, program)
    print("ok" if program else "ok, but the live part was SKIPPED: no codex program on PATH and CODEX is not set")


if __name__ == "__main__":
    main()
