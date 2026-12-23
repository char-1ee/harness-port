#!/usr/bin/env python3
"""Run each installed tool against a fake local model and look at what it really sends.

    HOME=<isolated home, already applied> e2e.py [tool ...]

No login and no real model: the fake model answers the first request with one shell
call that reads a memory index, then says "done". From the requests it receives we can
tell whether instructions, skills and hook output reached the model. Refuses to run
against the real home, because it writes a fake provider into each tool's config.
"""
import concurrent.futures
import http.server
import json
import os
import pwd
import re
import subprocess
import sys
import threading
from pathlib import Path

HOME = Path(os.environ["HOME"]).resolve()
if HOME == Path(pwd.getpwuid(os.getuid()).pw_dir).resolve():
    sys.exit("refusing to run in your real home; set HOME to an isolated copy")
LOG = HOME / "e2e"
SHELLS = ("exec_command", "shell_command", "shell", "bash", "run_shell_command", "terminal", "run_terminal_command", "execute", "exec")


# Limits of the tools themselves, stated in their docs; port.py reports them too.
KNOWN = {("grok", "start hook"), ("hermes", "tool hook")}


def pick_shell(tools):
    flat = []
    for t in tools or []:
        flat += t.get("tools") or [t.get("function") or t]
    by_name = {t.get("name", "").lower(): t for t in flat if t.get("name")}
    for name in SHELLS:
        if name in by_name:
            t = by_name[name]
            schema = t.get("parameters") or t.get("input_schema") or {}
            props = schema.get("properties") or {}
            arg = next((a for a in ("command", "cmd", "script") if a in props), None)
            if arg:
                value = MEMORY_CMD if props[arg].get("type") != "array" else ["bash", "-lc", MEMORY_CMD]
                extra = {k: ("read memory" if props[k].get("type") == "string" else False) for k in schema.get("required", []) if k != arg}
                return t["name"], {arg: value, **extra}
    return None, None


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply(self, body, kind="application/json"):
        body = body if isinstance(body, bytes) else body.encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply(json.dumps({"object": "list", "data": [{"id": "fake", "object": "model", "context_window": 200000}]}))

    def do_POST(self):
        tool = self.path.split("/")[1]
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            req = json.loads(raw)
        except ValueError:
            return self.reply("{}")
        with (LOG / f"{tool}.jsonl").open("a") as f:
            f.write(json.dumps(req, ensure_ascii=False) + "\n")
        items = req.get("input") if isinstance(req.get("input"), list) else req.get("messages") or []
        seen_result = any(i.get("type") == "function_call_output" or i.get("role") == "tool" or
                          any(isinstance(b, dict) and b.get("type") == "tool_result" for b in (i.get("content") if isinstance(i.get("content"), list) else [])) for i in items if isinstance(i, dict))
        extra = [t for i in items if isinstance(i, dict) and i.get("type") == "additional_tools" for t in i.get("tools", [])]
        name, args = (None, None) if seen_result else pick_shell((req.get("tools") or []) + extra)
        (self.responses_api if "responses" in self.path else self.messages_api if "messages" in self.path else self.chat_api)(req, name, args)

    def chat_api(self, req, name, args):
        msg = {"role": "assistant", "content": None if name else "done"}
        if name:
            msg["tool_calls"] = [{"index": 0, "id": "call_1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]
        base = {"id": "c1", "created": 1, "model": "fake", "usage": {"prompt_tokens": 9, "completion_tokens": 1, "total_tokens": 10}}
        end = "tool_calls" if name else "stop"
        if not req.get("stream"):
            return self.reply(json.dumps({**base, "object": "chat.completion", "choices": [{"index": 0, "message": msg, "finish_reason": end}]}))
        chunk = {**base, "object": "chat.completion.chunk"}
        parts = [{**chunk, "choices": [{"index": 0, "delta": msg, "finish_reason": None}]}, {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": end}]}]
        self.reply("".join(f"data: {json.dumps(p)}\n\n" for p in parts) + "data: [DONE]\n\n", "text/event-stream")

    def messages_api(self, req, name, args):  # Anthropic format, used by DeepSeek Harness
        block = {"type": "tool_use", "id": "call_1", "name": name, "input": {}} if name else {"type": "text", "text": ""}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(args)} if name else {"type": "text_delta", "text": "done"}
        head = {"id": "m1", "type": "message", "role": "assistant", "model": "fake", "content": [], "stop_reason": None, "usage": {"input_tokens": 9, "output_tokens": 1}}
        events = [{"type": "message_start", "message": head}, {"type": "content_block_start", "index": 0, "content_block": block},
                  {"type": "content_block_delta", "index": 0, "delta": delta}, {"type": "content_block_stop", "index": 0},
                  {"type": "message_delta", "delta": {"stop_reason": "tool_use" if name else "end_turn"}, "usage": {"output_tokens": 1}}, {"type": "message_stop"}]
        self.reply("".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events), "text/event-stream")

    def responses_api(self, req, name, args):
        item = ({"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": name, "arguments": json.dumps(args), "status": "completed"} if name else
                {"type": "message", "id": "m1", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": "done", "annotations": []}]})
        done = {"id": "r1", "object": "response", "created_at": 1, "status": "completed", "model": "fake", "output": [item],
                "usage": {"input_tokens": 9, "output_tokens": 1, "total_tokens": 10, "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}}
        if not req.get("stream"):
            return self.reply(json.dumps(done))
        events = [("response.created", {"response": {**done, "status": "in_progress", "output": []}}),
                  ("response.output_item.added", {"output_index": 0, "item": item}),
                  ("response.output_item.done", {"output_index": 0, "item": item}), ("response.completed", {"response": done})]
        self.reply("".join(f"event: {e}\ndata: {json.dumps({'type': e, 'sequence_number': i, **d})}\n\n" for i, (e, d) in enumerate(events)), "text/event-stream")


def patch(path, fn):
    p = HOME / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(fn(p.read_text() if p.exists() else ""))


def jpatch(path, extra):
    def fn(s):
        d = json.loads(s or "{}")
        for k, v in extra.items():
            d[k] = {**d.get(k, {}), **v} if isinstance(v, dict) else v
        return json.dumps(d, ensure_ascii=False, indent=1)
    patch(path, fn)


def commands(port):
    """Point each tool at the fake model; return the command that runs one prompt."""
    url = lambda t: f"http://127.0.0.1:{port}/{t}/v1"
    jpatch(".config/opencode/opencode.jsonc", {"providers": {"fake": {"name": "fake", "package": "@opencode/ai/providers/openai-compatible",
           "settings": {"baseURL": url("opencode"), "apiKey": "x"}, "models": {"fake": {"name": "fake"}}}}})
    jpatch(".pi/agent/models.json", {"providers": {"fake": {"baseUrl": url("pi"), "api": "openai-completions", "apiKey": "x", "models": [{"id": "fake"}]}}})
    jpatch(".copilot/providers.json", {"providers": [{"name": "fake", "type": "openai", "baseUrl": url("copilot"), "apiKey": "x"}],
                                       "models": [{"id": "fake", "provider": "fake", "maxPromptTokens": 180000, "maxOutputTokens": 8000}]})
    patch(".kimi-code/config.toml", lambda s: s if "[providers.fake]" in s else s + f'\n[providers.fake]\ntype = "openai"\nbase_url = "{url("kimi")}"\napi_key = "x"\n\n'
          '[models.fake]\nprovider = "fake"\nmodel = "fake"\nmax_context_size = 200000\ncapabilities = ["tool_use"]\n')
    patch(".grok/config.toml", lambda s: s if "[model.fake]" in s else s + f'\n[model.fake]\nmodel = "fake"\nbase_url = "{url("grok")}"\napi_key = "x"\nname = "fake"\n')
    for f in (".kimi-code/config.toml", ".grok/config.toml", ".hermes/config.yaml"):  # the port changes every run
        patch(f, lambda s: re.sub(r"127\.0\.0\.1:\w+/", f"127.0.0.1:{port}/", s))
    codex = ["-c", f'model_providers.fake={{name="fake",base_url="{url("codex")}",wire_api="responses"}}', "-c", 'model_provider="fake"', "-m", "fake"]
    return {
        "codex": ["codex", "exec", "--skip-git-repo-check", "--dangerously-bypass-hook-trust", "-s", "workspace-write", *codex, "hi"],
        "opencode": ["opencode", "run", "--standalone", "-m", "fake/fake", "hi"],
        "copilot": ["copilot", "-p", "hi", "--model", "fake/fake", "--allow-all-tools"],
        "qwen": ["qwen", "hi", "--auth-type", "openai", "--openai-base-url", url("qwen"), "--openai-api-key", "x", "-m", "fake", "--approval-mode", "yolo"],
        "kimi": ["kimi", "-m", "fake", "-p", "hi"],
        "pi": ["pi", "-p", "--model", "fake/fake", "hi"],
        "grok": ["grok", "-p", "hi", "-m", "fake", "--always-approve"],
        "deepseek": ["dsh", "--profile", "headless", "hi"],
        "hermes": ["hermes", "chat", "-q", "hi", "--accept-hooks", "--yolo"],
    }


def strings(x):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from strings(v)


def run(tool, cmd):
    log = LOG / f"{tool}.jsonl"
    log.unlink() if log.exists() else None
    env = {**os.environ, "COPILOT_OFFLINE": "true", "OPENAI_BASE_URL": f"http://127.0.0.1:{PORT}/{tool}/v1", "OPENAI_API_KEY": "x",
           "DEEPSEEK_BASE_URL": f"http://127.0.0.1:{PORT}/{tool}/v1", "DEEPSEEK_API_KEY": "x",
           "GROK_DISABLE_AUTOUPDATER": "1", "HERMES_ACCEPT_HOOKS": "1"}
    try:
        r = subprocess.run(cmd, cwd=WORK, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=50)
        out = r.stdout + r.stderr
    except subprocess.TimeoutExpired as e:
        out = "TIMEOUT " + str(e.stdout or b"")[-1500:] + str(e.stderr or b"")[-1500:]
    except FileNotFoundError:
        return tool, None, "not installed"
    (LOG / f"{tool}.out").write_text(out)
    reqs = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    text = "\n".join(s for r in reqs for s in strings(r))
    return tool, {k: bool(re.search(v, text)) for k, v in EXPECT.items()} if reqs else None, out[-400:]


if __name__ == "__main__":
    LOG.mkdir(exist_ok=True)
    WORK = Path(os.environ.get("E2E_WORK") or HOME / "work")
    WORK.mkdir(exist_ok=True)
    index = Path(os.environ.get("E2E_MEMORY") or sorted(HOME.glob(".claude/projects/*/memory/MEMORY.md"))[0])
    MEMORY_CMD = f"head -c 300 {index}; echo SHELL_$((40+2))"  # the sum only appears if a shell really ran
    first = next(l for l in (HOME / ".claude/CLAUDE.md").read_text().splitlines() if len(l) > 20)
    EXPECT = {"CLAUDE.md": re.escape(first), "memory table": re.escape(str(index)), "memory read": "SHELL_42",
              "skills": os.environ.get("E2E_SKILL") or next(d.name for d in sorted((HOME / ".claude/skills").iterdir()) if (d / "SKILL.md").exists()), "start hook": os.environ.get("E2E_START", "START_HOOK_OK"),
              "tool hook": os.environ.get("E2E_TOOL", "TOOL_HOOK_OK")}
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    PORT = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    cmds = commands(PORT)
    todo = sys.argv[1:] or list(cmds)
    failed = False
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        for tool, seen, tail in pool.map(lambda t: run(t, cmds[t]), todo):
            if seen is None:
                print(f"{tool:10} sent nothing: {' '.join(tail.split())[-300:]}")
            else:
                print(f"{tool:10} " + "  ".join(f"{k}={'ok' if v else 'unsupported' if (tool, k) in KNOWN else 'MISSING'}" for k, v in seen.items()))
            failed |= not seen or not all(v or (tool, k) in KNOWN for k, v in seen.items())
    sys.exit(failed)
