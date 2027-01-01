#!/usr/bin/env python3
"""Run a Claude Code hook command inside another agent.

    hook.py <target> <Claude event> <command, or b64:...> [shell]
    hook.py antigravity <its event> --project     see project.py

Reads the target's event from stdin, gives the command the JSON Claude Code would
have sent, and turns its answer back into what the target understands.
"""
import base64
import json
import os
import re
import shutil
import subprocess
import sys

import project

ANTIGRAVITY = {"run_command": "Bash", "read_file": "Read", "write_file": "Write", "edit_file": "Edit"}
ARGS = {"Path": "file_path", "Content": "content", "Target": "old_string", "Replacement": "new_string"}


def to_wsl(value, key=""):
    """Paths from an app on Windows, when this runs in WSL for it."""
    if isinstance(value, dict):
        return {k: to_wsl(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [to_wsl(v, key) for v in value]
    if not isinstance(value, str) or not re.search("path|cwd|dir", key, re.I):
        return value
    path = value.replace("\\", "/")
    if m := re.match(r"//wsl(?:\.localhost|\$)/[^/]+(/.*|$)", path, re.I):
        return m[1] or "/"
    return f"/mnt/{path[0].lower()}{path[2:]}" if re.match("[A-Za-z]:/", path) else value


def to_claude(event, p):
    call = p.get("toolCall") or {}
    args = p.get("tool_input") or p.get("toolArgs") or call.get("args") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = {"command": args}
    command = args.get("command") or args.get("cmd") or args.get("CommandLine")
    if isinstance(command, list):
        command = " ".join(command)
    out = dict(p, hook_event_name=event, tool_input=args)
    out["session_id"] = p.get("session_id") or p.get("sessionId") or p.get("conversationId") or ""
    out["cwd"] = p.get("cwd") or next(iter(p.get("workspacePaths") or []), "") or os.getcwd()
    result = next((p[k] for k in ("tool_response", "tool_output", "toolResult", "result") if p.get(k) is not None), None)
    if result is not None:
        out["tool_response"] = result
    if command:
        out["tool_name"], out["tool_input"] = "Bash", dict(args, command=command)
    else:
        name = p.get("tool_name") or p.get("toolName") or call.get("name") or ""
        out["tool_name"] = ANTIGRAVITY.get(name, name)
        out["tool_input"] = {ARGS.get(k, k): v for k, v in args.items()} if call else args
    if event == "UserPromptSubmit" and "prompt" not in out:
        out["prompt"] = p.get("lastUserInput") or ""
    if "continuationActive" in p:  # hooks check this to avoid an endless loop
        out["stop_hook_active"] = p["continuationActive"]
    return out


def git_bash():
    git = shutil.which("git")
    places = [os.environ.get("CLAUDE_CODE_GIT_BASH_PATH"), git and os.path.join(os.path.dirname(git), r"..\bin\bash.exe"), r"C:\Program Files\Git\bin\bash.exe"]
    return next((p for p in places if p and os.path.isfile(p)), None)


def run(command, sent, timeout=None, shell=None):
    if os.name == "nt":  # the same choice as Claude Code: Git Bash, PowerShell without it or when asked
        bash = None if shell == "powershell" else git_bash()
        command = [bash, "-c", command] if bash else ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command]
    return subprocess.run(command, shell=isinstance(command, str), input=json.dumps(sent, ensure_ascii=False), capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          cwd=sent["cwd"] if os.path.isdir(sent["cwd"]) else None, timeout=timeout)


def read_answer(event, code, stdout, stderr):
    """(Claude's JSON, context for the model, blocked?, reason)"""
    try:
        answer = json.loads(stdout) if stdout.strip() else {}
        assert isinstance(answer, dict)
    except (ValueError, AssertionError):
        # Claude Code shows plain text to the model only for these two events.
        answer = {"hookSpecificOutput": {"hookEventName": event, "additionalContext": stdout.strip()}} if event in ("SessionStart", "UserPromptSubmit") else {}
    special = answer.get("hookSpecificOutput") or {}
    context = special.get("additionalContext") or ""
    denied = code == 2 or answer.get("decision") == "block" or special.get("permissionDecision") == "deny"
    reason = answer.get("reason") or special.get("permissionDecisionReason") or stderr.strip() or "blocked by hook"
    return answer, context, denied, reason


def from_claude(target, event, p, code, stdout, stderr):
    """(exit code, stdout, stderr) for the target."""
    answer, context, denied, reason = read_answer(event, code, stdout, stderr)
    if target == "antigravity":
        reply = {}
        if event == "Stop":
            reply = {"decision": "continue", "reason": reason} if denied else {"decision": "stop"}
        elif event == "PreToolUse" and denied:
            reply = {"decision": "deny", "reason": reason}
        elif event == "PostToolUse" and (context or denied):
            project.defer(p.get("conversationId"), context or reason)
        elif context:
            reply = inject(context)
        return 0, json.dumps(reply, ensure_ascii=False), stderr
    if target == "hermes":
        reply = {"decision": "block", "reason": reason} if denied else {"context": context} if context else {}
        return 0, json.dumps(reply, ensure_ascii=False), stderr
    if target == "cursor":
        reply = {"permission": "deny", "agent_message": reason} if denied else {"additional_context": context} if context else {}
        return 0, json.dumps(reply, ensure_ascii=False), stderr
    if target == "kimi" and event == "PostToolUse" and context:
        # Kimi takes extra context only at session start and on prompts; here it can replace the result.
        # But it hands hooks just the first 2000 characters, so replacing a longer one would lose the rest.
        old = p.get("tool_output") or ""
        if len(str(old)) > 1900:
            return code, "", stderr
        new = [*old, {"type": "text", "text": context}] if isinstance(old, list) else f"{old}\n\n{context}"
        return code, json.dumps({"hookSpecificOutput": {"hookEventName": event, "updatedToolOutput": new}}, ensure_ascii=False), stderr
    if context:
        answer["additionalContext"] = context  # Copilot reads it here, the others from hookSpecificOutput
    if target != "copilot":
        answer.pop("additionalContext", None)
    return code, json.dumps(answer, ensure_ascii=False) if answer else "", stderr


def inject(text):
    return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]} if text else {}


def project_event(event, p):
    """Antigravity's answer for one of its events, from the Claude setup of the current folder."""
    texts = []
    if event == "PreInvocation":  # before every model call
        texts.append(project.deferred(p.get("conversationId")))
        if p.get("invocationNum"):
            return inject(texts[0])
        event = "UserPromptSubmit"
    sent = to_claude(event, p)
    folders = list(dict.fromkeys([sent["cwd"], *(p.get("workspacePaths") or [])]))
    if event == "SessionStart":
        texts.append(project.context(folders))
    todo = {}  # the same command in two folders runs once
    for cwd in folders:
        for h in project.hooks(cwd, event, sent["tool_name"] if event == "PostToolUse" else None):
            todo.setdefault(h["command"], (cwd, h))
    for cwd, h in todo.values():
        try:
            r = run(h["command"], dict(sent, cwd=cwd), h.get("timeout", 60), h.get("shell"))
        except subprocess.TimeoutExpired:
            continue
        _, context, denied, reason = read_answer(event, r.returncode, r.stdout, r.stderr)
        if denied and event == "Stop":
            return {"decision": "continue", "reason": reason}
        if denied and event == "UserPromptSubmit":
            return {"injectSteps": [{"errorMessage": {"userMessage": reason}}], "terminationBehavior": "terminate"}
        texts.append(context or (reason if denied else ""))
    text = "\n\n".join(t for t in texts if t)
    if event == "PostToolUse":
        if text:
            project.defer(p.get("conversationId"), text)
        return {}
    return {"decision": "stop"} if event == "Stop" else inject(text)


def main():
    target, event, command, *shell = sys.argv[1:]
    if command.startswith("b64:"):
        command = base64.urlsafe_b64decode(command[4:]).decode()
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        received = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        received = {}
    distro = os.environ.get("WSL_DISTRO_NAME")
    payload = to_wsl(received) if distro else received
    if command == "--project":
        if payload != received:
            project.NOTE = f" The paths are inside WSL: in Windows, /home/me/app is \\\\wsl.localhost\\{distro}\\home\\me\\app."
        print(json.dumps(project_event(event, payload), ensure_ascii=False))
        return 0
    if target == "hermes" and event == "SessionStart" and not (payload.get("extra") or {}).get("is_first_turn"):
        return 0  # runs on every model call there; Claude's event is once per session
    sent = to_claude(event, payload)
    r = run(command, sent, shell=shell[0] if shell else None)
    code, out, err = from_claude(target, event, payload, r.returncode, r.stdout, r.stderr)
    sys.stdout.write(out)
    sys.stderr.write(err)
    return code


if __name__ == "__main__":
    sys.exit(main())
