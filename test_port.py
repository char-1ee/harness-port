#!/usr/bin/env python3
"""python3 test_port.py: apply to a made-up home, twice, then undo. Runs on macOS, Linux and Windows.

Checks what would hurt most if it broke: losing config that was already there,
writing twice, and an undo that does not restore the starting state.
"""
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent
WIN = os.name == "nt"
RULESYNC = Path.home() / ".local/state/harness-port" / ("rulesync-53.1.0" + ".exe" * WIN)
PYTHON = f"'{Path(sys.executable).as_posix()}'"
ALL = "codex,opencode,antigravity,deepseek,grok,copilot,qwen,kimi,pi,hermes,cursor,trae,trae-cn"
MINE = {"mcpServers": {"mine": {"command": "my-server", "args": []}}}
HOOK = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "my-own-hook"}]}]}}
EXISTING = {
    ".codex/config.toml": '# my comment\nmodel = "x"\n\n[mcp_servers.mine]\ncommand = "my-server"\n',
    ".codex/hooks.json": json.dumps(HOOK),
    ".codex/AGENTS.md": "my own codex rule\n",
    ".qwen/settings.json": json.dumps({**MINE, **HOOK, "theme": "mine"}),
    ".gemini/config/mcp_config.json": json.dumps(MINE),
    ".gemini/config/hooks.json": json.dumps({"mine": HOOK["hooks"]}),
    ".gemini/antigravity-cli/settings.json": json.dumps({"permissions": {"allow": ["command(mine)"]}}),
    ".config/opencode/opencode.jsonc": json.dumps({"mcp": {"servers": {"mine": {"type": "local", "command": ["my-server"]}}}, "theme": "mine"}),
    ".kimi-code/config.toml": '# my comment\ndefault_model = "mine"\n\n[[hooks]]\nevent = "Stop"\ncommand = "my-own-hook"\n',
    ".kimi-code/mcp.json": json.dumps(MINE), ".copilot/mcp-config.json": json.dumps(MINE),
    ".cursor/mcp.json": json.dumps(MINE), ".cursor/hooks.json": json.dumps({"version": 1, "hooks": {"stop": [{"command": "my-own-hook"}]}}),
    ".pi/agent/mcp.json": json.dumps(MINE), ".trae/hooks.json": json.dumps(HOOK),
    ".hermes/config.yaml": "# my comment\nmodel: mine\nhooks: {}\n", ".hermes/SOUL.md": "I am Hermes\n",
    ".agents/skills/taken/SKILL.md": "mine\n",
}


def put(home, rel, text):
    f = home / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text if isinstance(text, str) else json.dumps(text), encoding="utf-8")


def snapshot(home):
    return {str(f.relative_to(home)): os.readlink(f) if f.is_symlink() else f.read_bytes()
            for f in home.rglob("*") if (f.is_symlink() or f.is_file()) and ".local/state" not in f.as_posix()}


def folders(home):
    return {f for f in home.rglob("*") if f.is_dir() and ".local" not in f.as_posix()}


def cached_rulesync(home):
    """Reuse the pinned binary instead of downloading 80 MB."""
    if RULESYNC.exists():
        (home / ".local/state/harness-port").mkdir(parents=True)
        shutil.copy2(RULESYNC, home / ".local/state/harness-port")


def make(home):
    project = home / "code/app"
    key = re.sub(r"[^A-Za-z0-9]", "-", str(project))
    put(home, "code/app/CLAUDE.local.md", "local rule " + "x" * 30_000)
    put(home, ".claude/CLAUDE.md", "always answer in haiku form\n")
    put(home, f".claude/projects/{key}/memory/MEMORY.md", "- [Note](note.md)\n")
    put(home, ".claude/commands/ship.md", "---\ndescription: Ship it\n---\nShip $ARGUMENTS\n")
    put(home, ".claude/skills/demo-skill/SKILL.md", "---\nname: demo-skill\ndescription: read logs\n---\nbody\n")
    put(home, ".claude/skills/taken/SKILL.md", "---\nname: taken\ndescription: clash\n---\n")
    put(home, ".claude/surprise.txt", "?")
    put(home, "code/app-fix/.git", "gitdir: /x/.git/worktrees/app-fix\n")
    put(home, "code/app-fix/CLAUDE.md", "same rules")
    put(home, ".claude.json", {"projects": {str(project): {"mcpServers": {"docs": {"command": "docs-server", "args": ["--x"]}}}}})
    put(home, ".claude/settings.json", {
        "newSetting": 1, "permissions": {"allow": ["Bash(brew list:*)", "Bash(git *)", "Bash(git commit -m ':*)"]},
        "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo START_HOOK_OK"}]}],
                  "PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command":
                      "/usr/bin/python3 -c 'import json,sys; d=json.load(sys.stdin); assert \"command\" in d[\"tool_input\"]; "
                      "print(json.dumps({\"hookSpecificOutput\":{\"hookEventName\":\"PostToolUse\",\"additionalContext\":\"TOOL_HOOK_OK\"}}))'"}]}]}})


def port(home, *args, **env):
    r = subprocess.run([sys.executable, str(REPO / "port.py"), *args], env={**os.environ, "HOME": str(home), "USERPROFILE": str(home), **env},
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


def hook(target, event, command, payload):
    r = subprocess.run([sys.executable, str(REPO / "hook.py"), target, event, command], input=json.dumps(payload), capture_output=True,
                       text=True, encoding="utf-8")
    return r.returncode, json.loads(r.stdout or "{}")


def test_hooks():
    ask = {"toolCall": {"name": "run_command", "args": {"CommandLine": "git push"}}, "workspacePaths": ["/"]}
    see = PYTHON + " -c 'import json,sys; d=json.load(sys.stdin); print(json.dumps({\"hookSpecificOutput\":{\"additionalContext\":d[\"tool_name\"]+d[\"tool_input\"][\"command\"]+d[\"cwd\"]}}))'"
    once = PYTHON + " -c 'import json,sys; sys.exit(0 if json.load(sys.stdin)[\"stop_hook_active\"] else 2)'"
    assert hook("antigravity", "Stop", once, {"continuationActive": False})[1]["decision"] == "continue"
    assert hook("antigravity", "Stop", once, {"continuationActive": True})[1]["decision"] == "stop"
    assert hook("antigravity", "PreToolUse", "echo no >&2; exit 2", ask) == (0, {"decision": "deny", "reason": "no"})
    assert hook("antigravity", "SessionStart", "echo hey", {})[1]["injectSteps"][0]["systemMessage"]["systemMessage"] == "hey"
    assert hook("hermes", "PreToolUse", "echo no >&2; exit 2", {"tool_input": {"command": "x"}}) == (0, {"decision": "block", "reason": "no"})
    assert hook("hermes", "SessionStart", "echo hey", {"extra": {"is_first_turn": True}}) == (0, {"context": "hey"})
    assert hook("hermes", "SessionStart", "echo hey", {"extra": {"is_first_turn": False}}) == (0, {})
    assert hook("kimi", "PostToolUse", see, {"tool_input": {"command": "ls"}, "tool_output": "a", "cwd": "/"})[1]["hookSpecificOutput"]["updatedToolOutput"] == "a\n\nBashls/"
    assert hook("kimi", "PostToolUse", see, {"tool_input": {"command": "ls"}, "tool_output": "a" * 2000, "cwd": "/"}) == (0, {}), "would cut the result short"
    assert hook("copilot", "SessionStart", "echo hey", {})[1]["additionalContext"] == "hey"
    assert hook("codex", "PreToolUse", "exit 2", {"tool_input": {"command": "x"}})[0] == 2
    if WIN:
        r = subprocess.run([sys.executable, str(REPO / "hook.py"), "codex", "SessionStart", "Write-Output 'hey'; exit 0", "powershell"],
                           input="{}", capture_output=True, text=True, encoding="utf-8")
        assert json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"] == "hey", r


def test_antigravity_project():
    """Same files, memory and hooks as Claude Code would pick up in that folder."""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        key = lambda d: re.sub(r"[^A-Za-z0-9]", "-", str(d))
        say = lambda text: {"type": "command", "command": f"echo '{json.dumps({'hookSpecificOutput': {'additionalContext': text}})}'"}
        team, repo, tree = home / "code/team", home / "code/repo", home / "code/team/_wt/repo-fix"
        put(home, "code/team/CLAUDE.local.md", "TEAM RULE")
        put(home, "code/team/.claude/settings.local.json", {"hooks": {"UserPromptSubmit": [{"hooks": [say("TEAM REMINDER")]}]}})
        put(home, "code/repo/.git/HEAD", "x")
        put(home, "code/repo/CLAUDE.local.md", "ONLY IN MAIN CHECKOUT")
        put(home, "code/team/_wt/repo-fix/.git", f"gitdir: {repo.as_posix()}/.git/worktrees/repo-fix\n")
        put(home, "code/team/_wt/repo-fix/CLAUDE.md", "@AGENTS.md\n@extra.md\n")
        put(home, "code/team/_wt/repo-fix/AGENTS.md", "NATIVE")
        put(home, "code/team/_wt/repo-fix/extra.md", "IMPORTED")
        put(home, "code/team/_wt/repo-fix/app/CLAUDE.local.md", "HUGE" * 10_000)
        put(home, "code/team/_wt/repo-fix/.claude/skills/launch/SKILL.md", "---\nname: launch\ndescription: start it\n---\n")
        put(home, "code/team/_wt/repo-fix/.claude/settings.json", {"hooks": {"PostToolUse": [{"matcher": "Edit|Write", "hooks": [
            {"type": "command", "command": PYTHON + " -c 'import json,sys; print(json.load(sys.stdin)[\"tool_input\"][\"file_path\"])' > \"$HOME/edited\""}, say("FORMATTED")]}]}})
        put(home, f".claude/projects/{key(repo)}/memory/MEMORY.md", "REPO MEMORY")
        put(home, f".claude/projects/{key(team)}/memory/MEMORY.md", "TEAM MEMORY")

        def fire(event, cwd, **payload):
            payload = {"conversationId": "c/1", "cwd": str(cwd), "workspacePaths": [str(cwd)], **payload}
            r = subprocess.run([sys.executable, str(REPO / "hook.py"), "antigravity", event, "--project"], input=json.dumps(payload),
                               env={**os.environ, "HOME": str(home), "USERPROFILE": str(home)}, capture_output=True, text=True, encoding="utf-8")
            assert r.returncode == 0, r.stderr
            return json.loads(r.stdout)
        said = lambda reply: "".join(x["systemMessage"]["systemMessage"] for x in reply.get("injectSteps", []))

        text = said(fire("SessionStart", tree / "app"))
        for wanted in ("TEAM RULE", "IMPORTED", "REPO MEMORY", "launch: start it", "39 KB: list its headings"):
            assert wanted in text, wanted
        for unwanted in ("NATIVE", "TEAM MEMORY", "HUGE", "ONLY IN MAIN CHECKOUT"):
            assert unwanted not in text, unwanted
        assert "TEAM MEMORY" in said(fire("SessionStart", team))
        assert fire("SessionStart", home) == {}
        both = said(fire("SessionStart", team, workspacePaths=[str(team), str(repo)]))
        for wanted in ("TEAM RULE", "TEAM MEMORY", "ONLY IN MAIN CHECKOUT", "REPO MEMORY"):
            assert both.count(wanted) == 1, f"{wanted}: every folder of the workspace, once"
        put(home, "code/repo/AGENTS.md", "y" * 30_000)
        assert "only its first 24 KB" in said(fire("SessionStart", repo))

        edit = {"toolCall": {"name": "edit_file", "args": {"Path": "/x.go", "Target": "a", "Replacement": "b"}}}
        assert fire("PostToolUse", tree, **edit) == {} and not (home / "edited").exists(), "ran a hook of a folder that is not trusted"
        put(home, ".claude.json", {"projects": {str(team): {"hasTrustDialogAccepted": True}}})
        assert fire("PostToolUse", tree, **edit) == {}, "must not touch the tool's output"
        assert (home / "edited").read_text().strip() == "/x.go"
        assert said(fire("PreInvocation", tree, invocationNum=1)) == "FORMATTED"
        assert fire("PreInvocation", tree, invocationNum=2) == {}, "delivered twice"
        assert fire("PostToolUse", tree, toolCall={"name": "run_command", "args": {"CommandLine": "ls"}}) == {}
        assert fire("PreInvocation", tree) == {}
        assert said(fire("PreInvocation", team)) == "TEAM REMINDER" and fire("PreInvocation", team, invocationNum=3) == {}
        assert said(fire("PreInvocation", repo, workspacePaths=[str(repo), str(team)])) == "TEAM REMINDER"
        assert fire("Stop", tree) == {"decision": "stop"}


def test_apply_and_undo():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        make(home)
        for rel, text in EXISTING.items():
            put(home, rel, text)
        cached_rulesync(home)
        start = snapshot(home)
        plan = port(home, "plan", "--to", ALL)
        assert snapshot(home) == start, "preview wrote something"
        for expected in ("surprise.txt: UNKNOWN", "newSetting: UNKNOWN", "unbalanced quote"):
            assert expected in plan, expected
        port(home, "apply", "--no-plugins", "--to", ALL)
        after = snapshot(home)
        for rel, text in EXISTING.items():
            now = (home / rel).read_text(encoding="utf-8")
            for word in ("my comment", "my-server", "my-own-hook", "mine", "my own codex rule", "I am Hermes"):
                assert word not in text or word in now, f"{rel} lost '{word}'"
        for rel in (".codex/AGENTS.md", ".gemini/GEMINI.md", ".hermes/SOUL.md", ".trae/user_rules/harness-port.md"):
            text = (home / rel).read_text(encoding="utf-8").replace("\\", "/")
            assert "haiku" in text and "memory/MEMORY.md" in text and "29 KB: list the headings" in text, rel
        assert "app-fix" not in (home / ".codex/AGENTS.md").read_text(encoding="utf-8"), "lists a worktree"
        assert "auto_review" not in (home / ".codex/config.toml").read_text()
        assert "brew list *" in (home / ".config/opencode/opencode.jsonc").read_text()
        assert "docs-server" in (home / ".codex/config.toml").read_text()
        assert (home / ".agents/skills/taken/SKILL.md").read_text() == "mine\n"
        assert (home / ".agents/skills/demo-skill").is_symlink() != WIN and "read logs" in (home / ".agents/skills/demo-skill/SKILL.md").read_text()
        ported = json.loads((home / ".codex/hooks.json").read_text(encoding="utf-8"))["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        ran = subprocess.run(ported, shell=True, input="{}", capture_output=True, text=True, encoding="utf-8")
        assert "START_HOOK_OK" in ran.stdout, ported + ran.stdout + ran.stderr
        assert not [k for k, v in after.items() if isinstance(v, bytes) and b"harness-port-" in v], "staging path leaked"
        again = port(home, "apply", "--no-plugins", "--to", ALL)
        assert snapshot(home) == after, "second apply changed something:\n" + again
        port(home, "undo")
        assert snapshot(home) == start, "undo did not restore the starting state"


def test_windows_from_wsl():
    """Claude Code in WSL, the other tools on Windows: nothing written there may depend on links or on reading WSL."""
    with tempfile.TemporaryDirectory() as tmp:
        home, windows = Path(tmp).resolve() / "linux", Path(tmp).resolve() / "windows"
        make(home)
        put(home, ".claude.json", {**json.loads((home / ".claude.json").read_text()), "mcpServers": {
            "local": {"command": "sh", "args": ["-c", "a b"], "env": {"TOKEN": "t"}}, "web": {"type": "http", "url": "https://example.com/mcp"}}})
        put(home, "code/app/CLAUDE.md", "APP RULE")
        put(windows, ".codex/config.toml", '# my comment\r\nmodel = "x"\r\n\r\n[mcp_servers.mine]\r\ncommand = "my-server"\r\n')
        put(windows, ".agents/skills/taken/SKILL.md", "mine\n")
        cached_rulesync(home)
        start, start_folders, source = snapshot(windows), folders(windows), snapshot(home)
        go = lambda *args: port(home, *args, WSL_DISTRO_NAME="Ubuntu")
        both = ("--windows", str(windows), "--to", "codex,antigravity,opencode,cursor")
        go("plan", *both)
        assert snapshot(windows) == start, "preview wrote something"
        go("apply", *both)
        after = snapshot(windows)
        assert snapshot(home) == source, "wrote into the WSL home"
        assert not [f for f in windows.rglob("*") if f.is_symlink()], "Windows cannot follow links made in WSL"
        assert after[".agents/skills/taken/SKILL.md"] == b"mine\n" and b"read logs" in after[".agents/skills/demo-skill/SKILL.md"]
        config = after[".codex/config.toml"].decode()
        for wanted in ("# my comment\r\n", "my-server", 'command = "wsl.exe"', '"a b"', 'WSLENV = "TOKEN/u"', "https://example.com/mcp"):
            assert wanted in config, wanted
        text = after[".codex/AGENTS.md"].decode()
        key = re.sub(r"[^A-Za-z0-9]", "-", str(home / "code/app"))
        shown = re.escape("\\memory\\" + key + "\\MEMORY.md")
        assert re.search(shown, text) and f"{home}/.claude/projects/{key}/memory/MEMORY.md" in text and after[f".harness-port/memory/{key}/MEMORY.md"]
        assert "file://wsl.localhost/Ubuntu/" in after[".config/opencode/plugins/harness-port.js"].decode()
        assert str(tmp).encode() not in b"".join(v for k, v in after.items() if "antigravity" not in k and k.endswith("hooks.json")).replace(str(REPO).encode(), b"")

        command = json.loads(after[".codex/hooks.json"])["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        prefix = "wsl.exe -d Ubuntu --exec "
        assert command.startswith(prefix) and not set(command) & set("'$|&;<>"), command
        ran = subprocess.run(command[len(prefix):], shell=True, input="{}", capture_output=True, text=True)
        assert "START_HOOK_OK" in ran.stdout, ran.stderr
        # An app on Windows names the folder its own way.
        unc = "\\\\wsl.localhost\\Ubuntu" + str(home / "code/app").replace("/", "\\")
        ran = subprocess.run([sys.executable, str(REPO / "hook.py"), "antigravity", "SessionStart", "--project"], capture_output=True, text=True,
                             input=json.dumps({"workspacePaths": [unc]}), env={**os.environ, "HOME": str(home), "WSL_DISTRO_NAME": "Ubuntu"})
        assert "APP RULE" in ran.stdout and "inside WSL" in ran.stdout, ran.stdout + ran.stderr

        go("apply", *both)
        assert snapshot(windows) == after, "second apply changed something"
        port(home, "undo")
        assert snapshot(windows) == start and folders(windows) == start_folders, "undo did not restore the starting state"


def test_only_picked_memory():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        make(home)
        key = re.sub(r"[^A-Za-z0-9]", "-", str(home / "code/app"))
        put(home, f".agents/memory/{key}/MEMORY.md", "- [Picked](picked.md) - PICKED HOOK\n")
        put(home, f".agents/memory/{key}/picked.md", "body\n")
        put(home, ".codex/AGENTS.md", "my own codex rule\n")
        start = snapshot(home)
        cached_rulesync(home)
        port(home, "apply", "--only", "memory", "--to", "codex,antigravity")
        changed = {k for k, v in snapshot(home).items() if start.get(k) != v}
        assert {Path(k).as_posix() for k in changed} == {".codex/AGENTS.md", ".gemini/GEMINI.md"}, changed
        text = (home / ".codex/AGENTS.md").read_text(encoding="utf-8")
        assert "my own codex rule" in text and "PICKED HOOK" in text and "note.md" not in text and "haiku" not in text
        said = subprocess.run([sys.executable, str(REPO / "hook.py"), "antigravity", "SessionStart", "--project"], capture_output=True, text=True, encoding="utf-8",
                              input=json.dumps({"workspacePaths": [str(home / "code/app")]}), env={**os.environ, "HOME": str(home), "USERPROFILE": str(home)}).stdout
        assert "PICKED HOOK" in said, said
        assert "as chosen last time: --only memory" in port(home, "plan", "--to", "codex,antigravity") and "no changes" in port(home, "plan", "--to", "codex")
        port(home, "apply", "--only", "memory,docs,mcp,commands", "--skip", "taken", "--to", "codex,antigravity")
        now = {k: v for k, v in snapshot(home).items() if start.get(k) != v}
        names = {Path(k).as_posix() for k in now}
        assert ".gemini/config/mcp_config.json" in names and ".gemini/config/skills/ship/SKILL.md" in names, names
        assert not [n for n in names if "hooks" in n or "antigravity-cli" in n or n.startswith(".agents/skills")], names
        assert "29 KB: list the headings" in (home / ".gemini/GEMINI.md").read_text(encoding="utf-8")
        port(home, "apply", "--only", "mcp", "--skip", "docs", "--to", "antigravity")
        assert "my own" in (home / ".codex/AGENTS.md").read_text(encoding="utf-8") and "PICKED HOOK" in (home / ".gemini/GEMINI.md").read_text(encoding="utf-8")
        port(home, "undo"), port(home, "undo")
        assert snapshot(home) == start


if __name__ == "__main__":  # or name the ones to run
    for name in sys.argv[1:] or ["test_hooks", "test_antigravity_project", "test_apply_and_undo", "test_only_picked_memory", *["test_windows_from_wsl"] * (sys.platform == "linux")]:
        globals()[name]()
    print("ok on", platform.platform())
