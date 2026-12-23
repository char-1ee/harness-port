#!/usr/bin/env python3
"""Run a Claude Code hook command inside another agent.

    hook.py <target> <Claude event> <command>

Reads the target's event from stdin, gives the command the JSON Claude Code would
have sent, and turns its answer back into what the target understands.
"""
import json
import os
import subprocess
import sys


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
        out["tool_name"] = p.get("tool_name") or p.get("toolName") or call.get("name") or ""
    return out


def from_claude(target, event, p, code, stdout, stderr):
    """(exit code, stdout, stderr) for the target."""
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

    if target == "antigravity":
        reply = {}
        if event == "Stop":
            reply = {"decision": "continue", "reason": reason} if denied else {"decision": "stop"}
        elif event == "PreToolUse" and denied:
            reply = {"decision": "deny", "reason": reason}
        elif event == "PostToolUse" and (context or denied):
            # There is no context field here, so append to what the model sees of the result.
            reply = {"overwriteResult": f"{p.get('result') or p.get('error') or ''}\n\n{context or reason}"}
        elif context:
            reply = {"injectSteps": [{"systemMessage": {"systemMessage": context}}]}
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


def main():
    target, event, command = sys.argv[1:4]
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        payload = {}
    if target == "hermes" and event == "SessionStart" and not (payload.get("extra") or {}).get("is_first_turn"):
        return 0  # runs on every model call there; Claude's event is once per session
    sent = to_claude(event, payload)
    r = subprocess.run(command, shell=True, input=json.dumps(sent, ensure_ascii=False), capture_output=True, text=True,
                       cwd=sent["cwd"] if os.path.isdir(sent["cwd"]) else None)
    code, out, err = from_claude(target, event, payload, r.returncode, r.stdout, r.stderr)
    sys.stdout.write(out)
    sys.stderr.write(err)
    return code


if __name__ == "__main__":
    sys.exit(main())
