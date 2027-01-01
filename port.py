#!/usr/bin/env python3
"""Carry this machine's Claude Code setup into other coding agents.

    port.py             preview: what would change, and what cannot move and why
    port.py apply       back up, write, install plugins
    port.py undo        put back the files the last apply changed
    port.py --windows   inside WSL: for the apps installed on Windows, not in WSL
    port.py --only memory,docs,mcp --skip NAME,NAME   just these kinds, without these servers, commands, skills or plugins

Kinds: memory, docs (CLAUDE.md files and project skills, as pointers), mcp, commands, skills,
plugins, hooks, permissions. apply remembers the choice for the next run; --only all forgets it.
If ~/.agents/memory exists, its folders are used instead of Claude's own memory.

Runs on macOS, Linux, WSL2 and Windows.
Every target is generated inside a throwaway HOME first and then compared with
the real one, so preview and apply share one code path and rulesync (which does
the format conversion) never touches real config.
"""
import argparse
import base64
import concurrent.futures
import datetime
import difflib
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

WIN = os.name == "nt"
HOME = Path.home()
DEST, DISTRO = HOME, ""  # the home that is written to; --windows makes it the Windows one and names this WSL distribution
REPO = Path(__file__).resolve().parent
STATE = HOME / ".local/state/harness-port"
CLAUDE = HOME / ".claude"
CURATED = HOME / ".agents/memory"  # memory you have picked and edited for the other tools, one folder per project, named as in ~/.claude/projects
RULESYNC_URL = "https://github.com/dyoshikawa/rulesync/releases/download/v53.1.0/rulesync-"
RULESYNC_SHA = {
    "darwin-arm64": "99190a3be725eaa82764bb37566ebc5cb5921dc9dc2cdb2626f04e4c5ea59e50",
    "darwin-x64": "94dd7144cd9eff06cbbf08794f3c507bc868e0b867342098ffb8cde2eeede791",
    "linux-arm64": "74ed465e0d1f0caca4abade1be712d2bb3fbcdfccb7d60509d9d5af7274afb20",
    "linux-x64": "45cd4e7218195da1b9827b6c595fbbb21b52d77a3eb878b69ebddf50086f3e5d",
    "windows-x64.exe": "c0b2b50007757cb3eadc6626d54fb2fe3e8663586d0a24ad5ba44a7b9ec10655",
}
MARK = ".harness-port"  # in every folder that was copied because it could not be linked
MIRROR = ".harness-port/memory"
KINDS = ("memory", "docs", "mcp", "commands", "skills", "plugins", "hooks", "permissions")
BEGIN, END = "<!-- harness-port:begin (generated, edits here are lost) -->", "<!-- harness-port:end -->"
SECRET = re.compile(r"((?:key|token|secret|password|auth)\w*[\"']?\s*[:=]\s*).+", re.I)
BIG = 24_000  # bytes; the smallest per-file limit among the targets (Antigravity)


class T:
    """One target. `probe`: what shows it is installed (command, macOS app, folder in a
    Windows home). `doc`: its user-level instruction file. `cmd`: where a slash
    command becomes a skill (None = rulesync writes a real command). `link`: where
    skills must be linked because the tool does not read ~/.agents/skills.
    `keep`: shared config files the user may already have; ours is merged in."""

    def __init__(self, name, probe, rs, features, doc, cmd=None, link=None, keep=()):
        self.name, self.probe, self.rs, self.features = name, probe, rs, features
        self.doc, self.cmd, self.link, self.keep = doc, cmd, link, keep


TARGETS = {
    "codex": T("Codex", "codex|AppData/Local/Packages/OpenAI.Codex_*", "codexcli", "mcp hooks permissions", ".codex/AGENTS.md",
               cmd=".codex/skills", keep=(".codex/config.toml", ".codex/hooks.json")),
    "opencode": T("OpenCode", "opencode", "opencode", "mcp permissions commands", ".config/opencode/AGENTS.md",
                  keep=(".config/opencode/opencode.jsonc", ".config/opencode/opencode.json")),
    "antigravity": T("Antigravity", "agy|AppData/Local/Programs/antigravity", "antigravity-cli", "mcp hooks permissions", ".gemini/GEMINI.md",
                     cmd=".gemini/config/skills",
                     keep=(".gemini/config/mcp_config.json", ".gemini/config/hooks.json", ".gemini/antigravity-cli/settings.json")),
    "deepseek": T("DeepSeek Harness", "dsh", "dsh", "mcp", ".dsh/AGENTS.md", cmd=".dsh/skills", keep=(".dsh/cordis.patch.yml",)),
    "grok": T("Grok Build", "grok", None, "", ".grok/AGENTS.md"),
    "copilot": T("Copilot CLI", "copilot", "copilotcli", "mcp", ".copilot/copilot-instructions.md",
                 cmd=".copilot/skills", keep=(".copilot/mcp-config.json",)),
    "qwen": T("Qwen Code", "qwen", "qwencode", "mcp hooks permissions commands", ".qwen/QWEN.md", keep=(".qwen/settings.json",)),
    "kimi": T("Kimi Code", "kimi", "kimi-code", "mcp hooks permissions", ".kimi-code/AGENTS.md",
              cmd=".kimi-code/skills", keep=(".kimi-code/config.toml", ".kimi-code/mcp.json")),
    "pi": T("Pi", "pi", "pi", "mcp commands", ".pi/agent/AGENTS.md", keep=(".pi/agent/settings.json", ".pi/agent/mcp.json")),
    "hermes": T("Hermes", "hermes", "hermesagent", "mcp hooks commands", ".hermes/SOUL.md",
                link=".hermes/skills", keep=(".hermes/config.yaml",)),
    "cursor": T("Cursor", "cursor|/Applications/Cursor.app|AppData/Local/Programs/cursor", "cursor", "mcp commands", None, keep=(".cursor/mcp.json",)),
    "trae": T("Trae", "trae|/Applications/Trae.app|AppData/Local/Programs/Trae", "trae", "hooks permissions commands", ".trae/user_rules/harness-port.md",
              link=".trae/skills", keep=(".trae/hooks.json", ".trae/permission/global.json")),
    "trae-cn": T("Trae CN", "trae-cn|/Applications/Trae CN.app|AppData/Local/Programs/Trae CN", None, "", ".trae-cn/user_rules/harness-port.md", link=".trae-cn/skills"),
}

# These two read Claude Code's own hooks, skills and plugins (Grok also its CLAUDE.md, commands,
# MCP servers and allow rules). Copying those would make every hook fire twice.
NATIVE = {"grok", "cursor"}
DSH_HOOKS = "@deepseek-ai/dsh-hooks-claude-code"
DSH_PATCH = ".dsh/profiles/web/cordis.patch.yml"
# Hook events that have a counterpart in the target.
EVENTS = {
    "opencode": "SessionStart PreToolUse PostToolUse Stop",
    "pi": "SessionStart UserPromptSubmit PreToolUse PostToolUse Stop",
    "deepseek": "SessionStart UserPromptSubmit PreToolUse PostToolUse Stop SubagentStart SubagentStop",
    "antigravity": "SessionStart PreToolUse PostToolUse Stop",
    "codex": "SessionStart SessionEnd UserPromptSubmit PreToolUse PermissionRequest PostToolUse PreCompact PostCompact Stop",
    "hermes": "SessionStart SessionEnd PreToolUse PostToolUse SubagentStop",
}

# Everything Claude Code keeps in ~/.claude and settings.json, so that anything
# this tool has never heard of is reported instead of silently skipped.
RUNTIME = set("""backups cache daemon daemon-auth-cooldown daemon-auth-status.json debug downloads file-history history.jsonl ide jobs
paste-cache plans session-env sessions shell-snapshots spares state stats-cache.json telemetry todos statsig tasks .DS_Store .claude.json
.last-cleanup .last-update-result.json rm-guard .credentials.json remote mcp-needs-auth-cache.json gh-pr-status-cache.json""".split())
HANDLED = set("CLAUDE.md commands hooks plugins projects settings.json settings.local.json skills".split())
INTERNAL = "a Claude Code interface or behaviour switch"
NO_EQUIVALENT = {
    **dict.fromkeys("""agentPushNotifEnabled idleCompaction skipDangerousModePermissionPrompt skipWorkflowUsageWarning switchModelsOnFlag tui
    theme verbose autoUpdates cleanupPeriodDays language outputStyle spinnerTipsEnabled""".split(), INTERNAL),
    "model": "model choice belongs to each tool's own provider",
    "modelSettings": "tied to Claude models",
    "effortLevel": "tied to Claude models",
    "statusLine": "draws Claude Code's own status bar; it reads fields other tools do not send",
}
SETTINGS_HANDLED = {"permissions", "hooks", "enabledPlugins", "extraKnownMarketplaces", "$schema"}


def read(path):
    """The text as it is on disk. Windows would guess the encoding and change the line ends."""
    return Path(path).read_bytes().decode("utf-8-sig", "surrogateescape")


def save(path, text):
    path.write_bytes(text.encode("utf-8", "surrogateescape"))


def load(path, default=None):
    try:
        return json.loads(read(path))
    except (FileNotFoundError, NotADirectoryError):
        return {} if default is None else default


def shown(path):
    """A path the way the target's own programs write it."""
    if not DISTRO:
        return str(path)
    m = re.match(r"/mnt/([a-z])(/.*|$)", str(path))
    return (f"{m[1].upper()}:{m[2]}" if m else f"//wsl.localhost/{DISTRO}{path}").replace("/", "\\")


def tilde(p):
    return shown(p) if DISTRO and DEST in Path(p).parents else str(p).replace(str(HOME), "~", 1)


def unspaced(path):
    """A Windows path that cmd.exe, PowerShell and Git Bash all take without quotes."""
    if WIN and " " in str(path):
        import ctypes
        buf = ctypes.create_unicode_buffer(1000)
        ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, 1000)
        path = buf.value or path
    return str(path).replace("\\", "/") if WIN else str(path)


HOOK = unspaced(REPO / "hook.py")


def hook_command(tool, event, command, shell=""):
    """The command line that runs hook.py from inside the target."""
    if not (WIN or DISTRO):
        python = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else shlex.quote(sys.executable)
        return f"{python} {shlex.quote(HOOK)} {tool} {event} {shlex.quote(command)}"
    # Which shell reads this differs per target, and they quote differently: leave nothing to quote.
    if command != "--project":
        command = "b64:" + base64.urlsafe_b64encode(command.encode()).decode()
    python = unspaced(sys.executable)
    start = ["wsl.exe", "-d", DISTRO, "--exec", "/usr/bin/python3"] if DISTRO else ["python" if " " in python else python]
    return " ".join([*start, f'"{HOOK}"' if " " in HOOK else HOOK, tool, event, command, shell]).strip()


def server_from_windows(server):
    """An MCP server that was set up in WSL, started by an app on Windows."""
    if "command" not in server:
        return server
    env = dict(server.get("env") or {})
    exe = shutil.which(server["command"])
    path = env.pop("PATH", None) or ":".join(dict.fromkeys([*([str(Path(exe).parent)] if exe else []), "/usr/local/bin", "/usr/bin", "/bin"]))
    out = {**server, "command": "wsl.exe",
           "args": ["-d", DISTRO, "--exec", "/usr/bin/env", f"PATH={path}", server["command"], *server.get("args", [])]}
    if env:  # Windows variables reach WSL only when WSLENV names them
        out["env"] = {**env, "WSLENV": ":".join(f"{k}/u" for k in env)}
    return out


def is_same_as_agents(md):
    """CLAUDE.md that is only a pointer to the AGENTS.md next to it."""
    agents = md.parent / "AGENTS.md"
    return agents.exists() and (md.resolve() == agents.resolve() or read(md).strip() in ("@AGENTS.md", "@./AGENTS.md"))


def scan():
    """Everything Claude Code uses on this machine."""
    settings = load(CLAUDE / "settings.json")
    local = load(CLAUDE / "settings.local.json")
    claude_json = load(HOME / ".claude.json")
    projects = [Path(p) for p in claude_json.get("projects", {})]
    live = [p for p in projects if p.is_dir()]

    memory = []
    curated = CURATED.is_dir()
    for d in sorted(CURATED.glob("*") if curated else CLAUDE.glob("projects/*/memory")):
        n = len(list(d.glob("*.md")))
        if not n:
            continue
        key = d.name if curated else d.parent.name
        where = [p for p in projects if os.path.normcase(re.sub(r"[^A-Za-z0-9]", "-", str(p))) == os.path.normcase(key)]
        # A project folder that has since moved keeps its memory under the old name.
        moved = [q for p in where if not p.is_dir() for q in live if q.name == p.name]
        memory.append({"dir": d, "key": key, "count": n, "where": moved or where, "moved": bool(moved)})

    # Known projects, their parents, and their direct children (not ~ itself: listing
    # Desktop or Documents would trigger macOS privacy prompts).
    dirs = set()
    for p in live:
        if p == HOME or HOME not in p.parents:
            continue
        dirs |= {p} | {q for q in p.parents if HOME in q.parents}
        dirs |= {c for c in p.iterdir() if c.is_dir() and not c.is_symlink()}
    docs, skills_in_project, allow_in_project, hooks_in_project = [], [], [], []
    for d in sorted(dirs):
        if (d / ".git").is_file() and "/worktrees/" in read(d / ".git"):
            continue  # a worktree repeats its main checkout; instructions() says to look for these files anywhere
        for rel in ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md"):
            f = d / rel
            if f.is_file() and not is_same_as_agents(f):
                docs.append({"dir": d, "file": f, "size": f.stat().st_size})
        docs += [{"dir": d, "file": f, "size": f.stat().st_size} for f in sorted(d.glob(".claude/rules/**/*.md"))]
        f = d / "AGENTS.md"
        if f.is_file() and f.stat().st_size > BIG:
            docs.append({"dir": d, "file": f, "size": f.stat().st_size})
        if not (d / ".claude/skills").is_symlink():
            skills_in_project += [{"dir": d, "file": f} for f in sorted(d.glob(".claude/skills/*/SKILL.md"))]
        for f in (d / ".claude/settings.json", d / ".claude/settings.local.json"):
            if load(f).get("permissions", {}).get("allow"):
                allow_in_project.append(f)
            if load(f).get("hooks"):
                hooks_in_project.append({"file": f, "events": set(load(f)["hooks"])})

    mcp, mcp_note = dict(claude_json.get("mcpServers") or {}), {}
    for p, v in claude_json.get("projects", {}).items():
        for name, server in (v.get("mcpServers") or {}).items():
            if name in mcp and mcp[name] != server:
                mcp_note[name] = "two projects define this server differently; the first one was used"
            elif name not in mcp:
                mcp[name], mcp_note[name] = server, f"was limited to {tilde(p)}, now available everywhere"

    hooks = [{"event": ev, "matcher": g.get("matcher"), **h}
             for s in (settings, local) for ev, groups in (s.get("hooks") or {}).items() for g in groups for h in g.get("hooks", [])]

    perms, bad = {"allow": [], "ask": [], "deny": []}, []
    for s in (settings, local):
        for kind in perms:
            for rule in (s.get("permissions") or {}).get(kind, []):
                rule = re.sub(r":\*\)$", " *)", rule)  # old prefix spelling; converters copy it literally and it never matches
                if rule.count("'") % 2 or rule.count('"') % 2:
                    bad.append(rule)
                elif rule not in perms[kind]:
                    perms[kind].append(rule)

    plugins = []
    markets = load(CLAUDE / "plugins/known_marketplaces.json")
    for key, installs in load(CLAUDE / "plugins/installed_plugins.json").get("plugins", {}).items():
        if not settings.get("enabledPlugins", {}).get(key):
            continue
        name, _, market = key.partition("@")
        src = markets.get(market, {}).get("source", {})
        repo = src.get("repo") or src.get("url", "")
        root = Path(installs[0]["installPath"])
        index = load(CLAUDE / "plugins/marketplaces" / market / ".claude-plugin/marketplace.json").get("plugins", [])
        entry = next((p.get("source") for p in index if p["name"] == name), "./")
        origin = entry.get("url") or entry.get("repo") if isinstance(entry, dict) else repo
        url = origin if "://" in origin else f"https://github.com/{origin}"
        plugins.append({"name": name, "market": market, "market_repo": repo, "url": url, "root": root,
                        "skills": sorted(f.parent for f in root.glob("skills/*/SKILL.md"))})

    return {
        "curated": curated, "text": read(CLAUDE / "CLAUDE.md") if (CLAUDE / "CLAUDE.md").exists() else "",
        "memory": memory, "docs": docs, "project_skills": skills_in_project, "project_allow": allow_in_project, "project_hooks": hooks_in_project,
        "skills": sorted(d for d in CLAUDE.glob("skills/*") if (d / "SKILL.md").exists()),
        "shared": {d.name for d in HOME.glob(".agents/skills/*")},
        "commands": sorted(CLAUDE.glob("commands/**/*.md")), "hooks": hooks, "perms": perms, "bad_perms": bad,
        "mcp": mcp, "mcp_note": mcp_note, "plugins": plugins,
        "transcripts": len(list(CLAUDE.glob("projects/*/*.jsonl"))),
        "other": sorted(p.name for p in CLAUDE.iterdir() if p.name not in RUNTIME | HANDLED),
        "settings": sorted(set(settings) | set(local)),
    }


def frontmatter(path):
    text = read(path).replace("\r\n", "\n")
    m = re.match(r"---\n(.*?)\n---\n?(.*)", text, re.S)
    head, body = m.groups() if m else ("", text)
    d = re.search(r"^description:\s*(.+?)(?=\n\S|\Z)", head, re.M | re.S)
    text = " ".join(d.group(1).split()).lstrip(">|-+ ").strip("\"'") if d else ""
    return text, body


def instructions(inv, tool):
    """The block that stands in for what Claude Code loads by itself."""
    out = [BEGIN]
    if tool != "grok" or DISTRO:  # Grok reads ~/.claude/CLAUDE.md natively
        out += [inv["text"].rstrip(), ""]
    out += ["# Context shared with Claude Code", "",
            "Claude Code loads the files below automatically. You do not, so read them yourself when they apply."]
    if DISTRO:
        out += ["", f"These folders are inside WSL ({DISTRO}): `/home/me/app` there is `{shown('/home/me/app')}` in Windows. Use the form your shell takes."]
    if inv["memory"]:
        out += ["", "## Memory", "",
                "If the working directory is one of these or inside one, read the index before starting work unless it is already in "
                "your context, then open only the "
                "topic files it links to that matter for the task. Notes were true when written: check that a file, flag or "
                "function still exists before relying on it. When asked to remember something, add a topic file in the same folder "
                "in the same format and one line in the index." + " Claude Code reads the same files." * (not inv["curated"]), ""]
        if DISTRO:
            out += ["A Windows sandbox usually may not read files in WSL. The last column is a copy it can read, as old as the last "
                    "`port.py apply`. Never write to the copy.", ""]
        out += ["| Working directory | Memory index |" + " Copy to read from Windows |" * bool(DISTRO), "|---|---|" + "---|" * bool(DISTRO)]
        out += [f"| {', '.join(map(str, m['where'])) or m['key']} | {m['dir'] / 'MEMORY.md'} |"
                + f" {shown(DEST / MIRROR / m['key'] / 'MEMORY.md')} |" * bool(DISTRO) for m in inv["memory"]]
        if inv["curated"]:  # picked by hand, so short enough to be there without a first read
            out += ["", "What the indexes say today:"]
            for m in inv["memory"]:
                out += ["", f"{', '.join(map(str, m['where'])) or m['key']}:", "", read(m["dir"] / "MEMORY.md").strip()]
    if inv["docs"]:
        out += ["", "## Project instructions", "",
                "Before working in a directory, read every file listed for it and for its parents unless it is already in your "
                "context. In any other directory, subfolders of a listed one included, check it and its parents for AGENTS.md, "
                "CLAUDE.md and CLAUDE.local.md.", "",
                "| Directory | File | Note |", "|---|---|---|"]
        for d in inv["docs"]:
            note = f"{d['size'] // 1024} KB: list the headings first, then read the parts you need" if d["size"] > BIG else ""
            out.append(f"| {d['dir']} | {d['file']} | {note} |")
    if inv["project_skills"]:
        out += ["", "## Project skills", "", "Read the file and follow it when the task matches.", "",
                "| Directory | Skill | When |", "|---|---|---|"]
        for s in inv["project_skills"]:
            out.append(f"| {s['dir']} | {s['file']} | {frontmatter(s['file'])[0][:300].replace('|', '/')} |")
    return "\n".join(out + [END, ""])


def without_block(old):
    if BEGIN not in old or END not in old:
        return old
    head, rest = old.split(BEGIN, 1)
    # The markers may sit inside a comment: drop the comment sign as well.
    return head[:-2] + rest.split(END, 1)[1].lstrip("\n") if head.endswith("# ") else head + rest.split(END, 1)[1].lstrip("\n")


def with_block(old, block):
    """The user's file with our block replaced or added at the end; the rest stays byte for byte."""
    old = without_block(old)
    return (old.rstrip("\n") + "\n\n" if old.strip() else "") + block


def with_config(old, new, rel):
    """Add generated TOML or YAML to an existing file as a marked block. rulesync would
    merge it properly but rewrites the whole file and drops the user's comments."""
    old = without_block(old)
    if rel.endswith(".toml"):
        names = lambda s: set(re.findall(r"^\[[^\[].*?\]", s, re.M))
        loose = bool(re.match(r"\s*[A-Za-z_]", new))  # a bare key at the end would land in the last table
    else:
        names = lambda s: set(re.findall(r"^[A-Za-z_]\w*:", s, re.M))
        loose = False
        old = re.sub(r"^\[\][ \t]*\r?\n", "", old, flags=re.M)  # an empty top-level list
        for key in names(new):
            old = re.sub(rf"^{key} *(\{{\}}|\[\]|null|~)? *\r?\n(?! |-)", "", old, flags=re.M)
    new = re.sub(r"^\w+ = \[\]\n?", "", new, flags=re.M) if loose else new  # an empty list says nothing
    loose = loose and bool(re.match(r"\s*[A-Za-z_]", new)) and bool(names(old) or "[[" in old)
    clash = names(old) & names(new)
    if clash or loose:
        raise RuntimeError(f"~/{rel} already defines {', '.join(sorted(clash)) or 'loose keys'}; merge by hand, or remove it and run again")
    return with_block(old, f"# {BEGIN}\n{new.rstrip()}\n# {END}\n") if new.strip() else old


def hook_groups(inv, tool):
    """Claude-format hooks with every command wrapped by hook.py, which translates
    the input and output between Claude's protocol and the target's."""
    out = {}
    for h in inv["hooks"]:
        if h.get("type", "command") != "command":
            continue
        command = h["command"].replace("Claude Code", TARGETS[tool].name)
        wrapped = hook_command(tool, h["event"], command, h.get("shell", ""))
        matcher = h["matcher"]
        if matcher and tool == "deepseek":
            matcher = matcher.lower()  # its tools are named bash, edit, write ...
        if matcher == "Bash" and tool == "hermes":
            matcher = "terminal"
        group = {"hooks": [{k: v for k, v in {**h, "command": wrapped}.items() if k not in ("event", "matcher", "shell")}]}
        if matcher:
            group["matcher"] = matcher
        out.setdefault(h["event"], []).append(group)
    return out


def merge(old, new):
    """Generated JSON on top of the user's: their entries stay, ours from earlier runs are replaced."""
    if isinstance(old, dict) and isinstance(new, (dict, type(None))):
        new = new or {}
        return {k: merge(old.get(k), new.get(k)) for k in {**old, **new}}
    if isinstance(old, list) and isinstance(new, (list, type(None))):
        return [x for x in old if HOOK not in json.dumps(x, ensure_ascii=False) and x not in (new or [])] + (new or [])
    return old if new is None else new


def rulesync():
    exe = STATE / ("rulesync-53.1.0" + ".exe" * WIN)
    if not exe.exists():
        arm = platform.machine().lower() in ("arm64", "aarch64")
        build = "windows-x64.exe" if WIN else f"{sys.platform}-{'arm64' if arm else 'x64'}"
        if build not in RULESYNC_SHA:
            sys.exit(f"rulesync has no build for {build}")
        print("downloading rulesync 53.1.0 (80-100 MB, once)", file=sys.stderr)
        STATE.mkdir(parents=True, exist_ok=True)
        data = urllib.request.urlopen(RULESYNC_URL + build, timeout=600).read()
        if hashlib.sha256(data).hexdigest() != RULESYNC_SHA[build]:
            sys.exit("rulesync download does not match its pinned checksum; nothing was written")
        exe.write_bytes(data)
        exe.chmod(0o755)
    return exe


def convert(stage, tool, inv, features):
    """Run rulesync with HOME pointing at the staging folder."""
    src = stage / ".claude"
    src.mkdir(parents=True)
    settings = {"permissions": {k: v for k, v in inv["perms"].items() if v}, "hooks": hook_groups(inv, tool)}
    save(src / "settings.json", json.dumps(settings, ensure_ascii=False))
    servers = {k: server_from_windows(v) for k, v in inv["mcp"].items()} if DISTRO else inv["mcp"]
    save(stage / ".claude.json", json.dumps({"mcpServers": servers}))
    for c in inv["commands"]:
        dest = src / c.relative_to(CLAUDE)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(c, dest)
    env = {k: v for k, v in os.environ.items() if not re.search(r"^(CLAUDE_|HERMES_HOME|KIMI_CODE_HOME|PI_|GROK_|COPILOT_)", k)}
    r = subprocess.run([str(rulesync()), "convert", "--from", "claudecode", "--to", TARGETS[tool].rs, "--global", "--features", ",".join(features)],
                       cwd=stage, env={**env, "HOME": str(stage), "USERPROFILE": str(stage)}, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    shutil.rmtree(src)
    (stage / ".claude.json").unlink()
    if r.returncode:
        raise RuntimeError(f"rulesync failed for {tool}: {(r.stderr or r.stdout)[-800:]}")


def copy_in(stage, rel, src):
    """Stand-in for a link: those need administrator rights on Windows, and Windows sandboxes cannot read WSL."""
    if (DEST / rel / "SKILL.md").exists() and not (DEST / rel / MARK).exists():
        return  # the user's own skill of that name
    # ponytail: a file deleted in the source stays in the copy; nothing refers to it any more
    shutil.copytree(src, stage / rel, dirs_exist_ok=True, ignore_dangling_symlinks=True,
                    ignore=shutil.ignore_patterns(".git", "node_modules", "__pycache__"))
    save(stage / rel / MARK, f"Copied by harness-port from {src}. Change it there, then run `port.py apply` again.\n")


def build(tool, inv, stage):
    """Fill `stage` with the finished files for one target; return the links it needs."""
    t = TARGETS[tool]
    stage.mkdir(mode=0o700)
    # rulesync never sees existing files: it overwrites other MCP servers and drops comments.
    old = {rel: read(DEST / rel) for rel in t.keep if (DEST / rel).exists()}
    kinds = inv["kinds"]
    features = [f for f in t.features.split() if f in kinds]
    if tool == "codex" and "permissions" in features:
        # rulesync's Codex permission profile also changes who approves commands
        # (approvals_reviewer = "auto_review"). Take only the allow rules from it.
        convert(stage, tool, inv, ["permissions"])
        (stage / ".codex/config.toml").unlink()
        features.remove("permissions")
    if features:
        convert(stage, tool, inv, features)

    def edit(rel, fn):
        f = stage / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        save(f, fn(read(f) if f.exists() else ""))

    if tool == "hermes":
        # Hermes only takes context from pre_llm_call; hook.py limits it to the first turn.
        edit(".hermes/config.yaml", lambda s: re.sub(r"^  on_session_start:", "  pre_llm_call:", s, flags=re.M))
    dumps = lambda d: json.dumps(d, ensure_ascii=False, indent=2) + "\n"
    if tool == "antigravity":
        # Reading outside the workspace asks every time unless the path is allowed.
        reads = [f"read_file({shown(m['dir'])})" for m in inv["memory"]] + [f"read_file({shown(d['file'])})" for d in inv["docs"]]
        def allow(s):
            d = json.loads(s or "{}")
            rules = d.setdefault("permissions", {}).setdefault("allow", [])
            rules += [r for r in reads if r not in rules]
            return dumps(d)
        if "permissions" in kinds:
            edit(".gemini/antigravity-cli/settings.json", allow)
        # The rest is read live from the folder a session starts in, see project.py. No PreToolUse:
        # its docs disagree on whether an empty answer there also skips the permission prompt.
        call = lambda ev: {"type": "command", "command": hook_command("antigravity", ev, "--project"), "timeout": 60}
        if "hooks" in kinds:
            edit(".gemini/config/hooks.json", lambda s: dumps({**json.loads(s or "{}"), "harness-port": {
                **{ev: [call(ev)] for ev in ("SessionStart", "PreInvocation", "Stop")},
                "PostToolUse": [{"matcher": "*", "hooks": [call("PostToolUse")]}]}}))
    for rel in t.keep:
        if not (stage / rel).exists() and (rel not in old or kinds != set(KINDS)):
            continue
        if rel.endswith((".toml", ".yaml", ".yml")):
            edit(rel, lambda s: with_config(old.get(rel, ""), s, rel))
        else:
            try:
                edit(rel, lambda s: dumps(merge(json.loads(old.get(rel) or "{}"), json.loads(s or "{}"))))
            except ValueError:
                raise RuntimeError(f"~/{rel} is not plain JSON (comments?); merge by hand, or remove it and run again")
    if tool == "codex" and "docs" in kinds:
        def limits(s):
            add = {"project_doc_max_bytes": "131072", "project_doc_fallback_filenames": '["CLAUDE.md"]'}
            return "".join(f"{k} = {v}\n" for k, v in add.items() if not re.search(rf"^{k}\s*=", s, re.M)) + s
        edit(".codex/config.toml", limits)
    if tool in ("opencode", "pi") and "hooks" in kinds:
        rel = {"opencode": ".config/opencode/plugins/harness-port.js", "pi": ".pi/agent/extensions/harness-port.ts"}[tool]
        hooks = {k: v for k, v in hook_groups(inv, tool).items() if k in EVENTS[tool].split()}
        bridge = REPO / "bridge.mjs"
        bridge = bridge.as_uri() if WIN else "file:" + shown(bridge).replace("\\", "/") if DISTRO else str(bridge)
        edit(rel, lambda _: f"import {{ {tool} }} from {json.dumps(bridge)};\n"
                            f"export default {tool}({json.dumps(hooks, ensure_ascii=False, indent=2)});\n")
    if tool == "deepseek" and inv["hooks"] and (DEST / ".dsh/profiles/web/node_modules" / DSH_HOOKS).exists():
        # Only written once the package is there: until then the entry could not load.
        edit(".dsh/harness-port-hooks.json", lambda _: dumps({"hooks": hook_groups(inv, tool)}))
        current = read(DEST / DSH_PATCH) if (DEST / DSH_PATCH).exists() else ""
        edit(DSH_PATCH, lambda _: with_config(current, f"- insert:\n    - id: harness-port-hooks\n      name: '{DSH_HOOKS}'\n"
                                              f"      config:\n        configPath: {shown(DEST / '.dsh/harness-port-hooks.json')}\n", DSH_PATCH))
    if tool == "copilot" and "hooks" in kinds:
        # PascalCase event names switch Copilot to Claude's payload and matcher rules.
        edit(".copilot/hooks/harness-port.json", lambda _: dumps({"version": 1, "hooks": hook_groups(inv, tool)}))
    if t.doc and kinds & {"memory", "docs"}:
        current = read(DEST / t.doc) if (DEST / t.doc).exists() else ""
        if tool.startswith("trae") and not current:
            current = "---\nalwaysApply: true\n---\n"
        edit(t.doc, lambda _: with_block(current, instructions(inv, tool)))
    if t.cmd:
        for c in inv["commands"]:
            description, body = frontmatter(c)
            body = body.replace("$ARGUMENTS", "(the text the user typed after the command name)")
            body = re.sub(r"!`([^`]+)`", r"run `\1`", body)  # Claude Code runs these itself and pastes the output
            body = body.replace("[Claude Code](https://claude.com/claude-code)", t.name)
            edit(f"{t.cmd}/{c.stem}/SKILL.md", lambda _: (
                f"---\nname: {c.stem}\ndescription: {json.dumps(description, ensure_ascii=False)}\n"
                "disable-model-invocation: true\n---\n"
                f"Run this only when the user explicitly asked for `{c.stem}`; never start it on your own.\n\n{body}"))
            if tool == "codex":
                edit(f"{t.cmd}/{c.stem}/agents/openai.yaml", lambda _: "policy:\n  allow_implicit_invocation: false\n")
    here, there = str(stage), shown(DEST).replace("\\", "/") if DISTRO else str(DEST)
    for f in stage.rglob("*"):  # rulesync bakes its HOME into some files
        if f.is_file():
            s = new = read(f)
            for form in (str, lambda p: p.replace("\\", "\\\\"), lambda p: p.replace("\\", "/")):  # plain, in JSON, as a URL
                new = new.replace(form(here), form(there))
            if new != s:
                save(f, new)

    links = {}
    if DISTRO:
        for m in inv["memory"]:
            copy_in(stage, f"{MIRROR}/{m['key']}", m["dir"])
    if tool in NATIVE and not DISTRO:  # from Windows they cannot see the Claude Code inside WSL
        return links
    shared = DEST / (t.link or ".agents/skills")
    for s in inv["skills"]:
        if t.link or DISTRO or not s.resolve().is_relative_to((HOME / ".agents/skills").resolve()):
            links[shared / s.name] = s
    if t.link or DISTRO:
        links = {**{shared / n: HOME / ".agents/skills" / n for n in inv["shared"]}, **links}
    for p in inv["plugins"]:
        if p["skills"] and not plugin_commands(tool, p):
            base = DEST / {"kimi": ".kimi-code/skills", "deepseek": ".dsh/skills", "opencode": ".config/opencode/skills",
                           }.get(tool, t.link or ".agents/skills")
            links.update({base / s.name: s for s in p["skills"]})
    if WIN or DISTRO:
        for link, src in links.items():
            copy_in(stage, link.relative_to(DEST), src)
        return {}
    return links


def plugin_commands(tool, p):
    """The target's own installer for a Claude-format plugin, if it has one."""
    if not p["skills"] or DISTRO:  # those installers run on Windows, this does not
        return []
    slug = re.sub(r"^https://github\.com/|\.git$", "", p["url"])
    return {
        "codex": [["codex", "plugin", "marketplace", "add", p["market_repo"]], ["codex", "plugin", "add", f"{p['name']}@{p['market']}"]],
        "copilot": [["copilot", "plugin", "install", slug]],
        "qwen": [["qwen", "extensions", "install", f"https://github.com/{p['market_repo']}:{p['name']}", "--consent"]],
        "antigravity": [["agy", "plugin", "install", p["url"]]],
        "pi": [["pi", "install", p["url"]]],
        "opencode": [["opencode", "plugin", "add", f"{p['name']}@git+{p['url']}"]] if (p["root"] / ".opencode").exists() else [],
    }.get(tool, [])


def same(a, b):
    if a.read_bytes() == b.read_bytes():
        return True
    try:  # the tools rewrite their own JSON with other spacing
        return a.suffix in (".json", ".jsonc") and json.loads(read(a)) == json.loads(read(b))
    except ValueError:
        return False


def changes(stage, links):
    """[(real path, staged file or link target)] for everything that differs."""
    out = []
    for f in sorted(stage.rglob("*")):
        dest = DEST / f.relative_to(stage)
        if f.is_file() and not (dest.is_file() and same(dest, f)):
            out.append((dest, f))
    for link, target in sorted(links.items()):
        ours = link.is_symlink() and str(CLAUDE) in os.readlink(link)
        if (not link.exists() and not link.is_symlink()) or (ours and os.readlink(link) != str(target)):
            out.append((link, target))
    return out


def digest(path):
    if path.is_symlink():
        return "link:" + os.readlink(path)
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def write(todo):
    """Back everything up, then write. The manifest is what `undo` replays."""
    backup = STATE / "backups" / datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup.mkdir(parents=True, mode=0o700)
    manifest = []
    for i, (dest, src) in enumerate(todo):
        entry = {"path": str(dest), "before": digest(dest), "saved": None}
        if dest.is_symlink():
            entry["link"] = os.readlink(dest)
        elif dest.exists():
            entry["saved"] = str(backup / str(i))
            shutil.copy2(dest, entry["saved"])
        entry["folders"] = [str(d) for d in dest.parents if not d.exists()]
        manifest.append(entry)
        save(backup / "manifest.json", json.dumps(manifest, indent=1))
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.harness-port")
        if src.is_dir():
            os.symlink(src, tmp)
        else:
            shutil.copyfile(src, tmp)
            os.chmod(tmp, dest.stat().st_mode & 0o777 if dest.exists() else 0o600)
        os.replace(tmp, dest)
        entry["after"] = digest(dest)
    save(backup / "manifest.json", json.dumps(manifest, indent=1))
    return backup


def undo():
    done = sorted(STATE.glob("backups/*/manifest.json"))
    if not done:
        sys.exit("nothing to undo")
    kept = 0
    for e in reversed(json.loads(read(done[-1]))):
        p = Path(e["path"])
        if digest(p) != e.get("after"):
            kept += 1
            print(f"left alone, changed since: {tilde(p)}  (original: {tilde(e['saved']) if e['saved'] else 'did not exist'})")
            continue
        if p.is_symlink() or p.exists():
            p.unlink()
        if e.get("link"):
            os.symlink(e["link"], p)
        elif e["saved"]:
            shutil.copy2(e["saved"], p)
        for folder in e.get("folders", []):
            if os.path.isdir(folder) and not os.listdir(folder):
                os.rmdir(folder)
    done[-1].rename(done[-1].with_name("undone.json"))
    print(f"restored from {tilde(done[-1].parent)}" + (f", {kept} left alone" if kept else ""))
    print("plugins installed through each tool's own installer stay; remove them there")


def install_dsh_hooks():
    version = subprocess.run(["dsh", "--version"], capture_output=True, text=True, timeout=60).stdout.strip()
    r = subprocess.run(["dsh", "plugin", "--profile", "web", "add", f"{DSH_HOOKS}@{version}", f"@deepseek-ai/dsh-hook-protocol@{version}"],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=240, cwd=HOME)
    if r.returncode:
        print(f"DeepSeek Harness: hook plugin FAILED, hooks left out: {(r.stdout + r.stderr).strip()[-300:]}")


def install_plugins(tool, inv):
    lines = []
    for p in inv["plugins"]:
        for c in plugin_commands(tool, p):
            try:
                # which(): Windows starts a .cmd file only by its full name
                r = subprocess.run([shutil.which(c[0]) or c[0], *c[1:]], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=240, cwd=HOME)
                text = (r.stdout + r.stderr).strip()
                ok = r.returncode == 0 or "already" in text.lower()
            except (subprocess.TimeoutExpired, FileNotFoundError) as e:
                ok, text = False, str(e)
            if not ok:
                lines.append(f"{TARGETS[tool].name}: {p['name']} FAILED: `{' '.join(c)}`: {text[-200:]}")
                break
        else:
            if plugin_commands(tool, p):
                lines.append(f"{TARGETS[tool].name}: {p['name']} installed")
    return lines


def report(inv, tools):
    """One line per asset kind and target, then everything that did not move."""
    names = [TARGETS[t].name for t in tools]
    has = lambda t, f: f in TARGETS[t].features.split()
    native = set() if DISTRO else NATIVE  # from Windows they do not see the Claude Code inside WSL
    if_native = lambda fn: lambda t: "native" if t in native else fn(t)
    events = {h["event"] for h in inv["hooks"]}
    partial = lambda t: "part" if t == "hermes" or events - set(EVENTS.get(t, " ".join(events)).split()) else "yes"
    row = {
        f"CLAUDE.md ({len(inv['text'].encode())} B)": lambda t: "paste" if t == "cursor" else "native" if t == "grok" and not DISTRO else "yes",
        f"Memory ({sum(m['count'] for m in inv['memory'])} files, {len(inv['memory'])} projects)": lambda t: "paste" if t == "cursor" else "shared",
        f"Project instructions ({len(inv['docs'])} files)": lambda t: "paste" if t == "cursor" else "pointer",
        f"Skills ({len(inv['skills'])})": if_native(lambda t: "yes"),
        f"Commands ({len(inv['commands'])})": lambda t: if_native(lambda t: "no")(t) if t == "grok" else "no" if t == "trae-cn" else "as skill" if TARGETS[t].cmd else "yes",
        f"MCP servers ({len(inv['mcp'])})": lambda t: "native" if t == "grok" and not DISTRO else "yes" if has(t, "mcp") else "no",
        f"Hooks ({len(inv['hooks'])})": if_native(lambda t: "no" if t in ("trae-cn", *NATIVE) else partial(t)),
        f"Allow rules ({sum(map(len, inv['perms'].values()))})": lambda t: "native" if t == "grok" and not DISTRO else "yes" if has(t, "permissions") else "no",
        f"Plugins ({sum(bool(p['skills']) for p in inv['plugins'])} portable)": if_native(lambda t: "yes" if any(plugin_commands(t, p) for p in inv["plugins"]) else "skills only"),
    }
    out = ["| Asset | " + " | ".join(names) + " |", "|---" * (len(tools) + 1) + "|"]
    out += [f"| {k} | " + " | ".join(fn(t) for t in tools) + " |" for k, fn in row.items()]
    out += ["", "Did not move, or moved with a change:", ""]
    note = lambda what, why: out.append(f"- {what}: {why}")
    for name, why in inv["mcp_note"].items():
        note(f"MCP server {name}", why)
    for m in inv["memory"]:
        if m["moved"]:
            note(f"Memory of {m['key']}", f"its folder has moved; now attached to {', '.join(tilde(w) for w in m['where'])}")
    for r in inv["bad_perms"]:
        note(f"Allow rule {r}", "unbalanced quote, matches nothing useful; dropped")
    if inv["project_allow"]:
        note(f"Allow rules of {len(inv['project_allow'])} single projects",
             "not copied. Moving them to user level would allow those commands everywhere: " + ", ".join(tilde(f) for f in inv["project_allow"]))
    live = {"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop"}
    for h in inv["project_hooks"]:
        if "antigravity" in tools:
            lost = h["events"] - live
            note(f"Hooks in {tilde(h['file'])}", "Antigravity runs them from that file" + (f", except {', '.join(sorted(lost))}" if lost else ""))
        if set(tools) - {"antigravity"}:
            note(f"Hooks in {tilde(h['file'])}", "not copied to the other tools: they belong to one project")
    for p in inv["plugins"]:
        if not p["skills"]:
            note(f"Plugin {p['name']}", "contains no skills, only Claude Code internals (hooks, language server)")
    for k in inv["settings"]:
        if k not in SETTINGS_HANDLED:
            note(f"Setting {k}", NO_EQUIVALENT.get(k, "UNKNOWN to this tool, check by hand"))
    for f in inv["other"]:
        note(f"~/.claude/{f}", "UNKNOWN to this tool, check by hand" if not f.startswith((".i-have-adhd", ".ponytail", "statusline", "settings.json.bak"))
             else "belongs to a plugin or to the status line")
    note(f"Past conversations ({inv['transcripts']})", "stay in ~/.claude/projects; `chats.py` finds them and turns them into Markdown for any tool")
    note("claude.ai connectors and synced skills", "tied to the claude.ai account, not stored on this machine")
    if "grok" in tools and "SessionStart" in events:
        note("Grok Build", "runs SessionStart hooks but never shows their text to the model")
    if "kimi" in tools and "PostToolUse" in events:
        note("Kimi Code", "text returned by PostToolUse hooks reaches the model only when the tool's output is under 1900 characters")
    if "hermes" in tools:
        note("Hermes", "ignores text returned by PostToolUse hooks, so those run without reaching the model; allow rules are not needed "
             "(it only asks about dangerous commands)")
    no_rules = [TARGETS[t].name for t in tools if t not in NATIVE | {"hermes"} and not has(t, "permissions")]
    if no_rules:
        note(f"Allow rules in {', '.join(no_rules)}", "no user-level file for them that can be generated safely; these tools use their own approval settings")
    no_mcp = [TARGETS[t].name for t in tools if t not in NATIVE and not has(t, "mcp")]
    if no_mcp and inv["mcp"]:
        note(f"MCP servers in {', '.join(no_mcp)}", "add them in the app's own settings screen")
    codex = DEST / ".codex/config.toml"
    if "codex" in tools and codex.exists() and re.search(r'^\s*wire_api\s*=\s*"chat"', read(codex), re.M):
        note("Codex", 'will not start: ~/.codex/config.toml has wire_api = "chat", which current versions reject. Not caused or changed by this tool; '
             'it has to be "responses", and the provider has to support that API')
    for t in tools:
        lost = events - set(EVENTS.get(t, " ".join(events)).split())
        if lost and t not in NATIVE:
            note(f"{TARGETS[t].name} hooks", f"no counterpart for {', '.join(sorted(lost))}")
    if "cursor" in tools:
        note("Cursor", f"keeps user rules in its settings screen; paste {tilde(STATE / 'cursor-user-rules.md')} there")
    if WIN or DISTRO:
        note("Skills", "are copies, because Windows links need administrator rights; run `port.py apply` again after changing one")
    if DISTRO:
        note("Memory", "the apps get a copy they can read and the path in WSL for writing; run `port.py apply` again to refresh the copy")
        note("Plugins", "only their skills were copied; the apps' own plugin installers have to be run on Windows")
    out += ["", "One-time steps only you can do:", ""]
    if "codex" in tools and DISTRO:
        out.append("- Codex: for projects inside WSL set Settings > agent to WSL and restart it; its Windows sandbox is refused access to WSL files")
    if "codex" in tools:
        out.append("- Codex: run `/hooks` once and trust the hooks; it skips untrusted ones")
    if "hermes" in tools:
        out.append("- Hermes: approve the hooks when it asks on first start")
    out.append("- Log in to each tool")
    return "\n".join(out)


def pick(inv, only, skip):
    """Leave out every kind that was not asked for, and everything with one of these names."""
    empty = {"memory": {"memory": []}, "docs": {"text": "", "docs": [], "project_skills": []}, "mcp": {"mcp": {}}, "commands": {"commands": []},
             "skills": {"skills": [], "shared": set()}, "plugins": {"plugins": []}, "hooks": {"hooks": [], "project_hooks": []},
             "permissions": {"perms": {"allow": [], "ask": [], "deny": []}}}
    inv["kinds"] = set(only or KINDS)
    for kind in set(KINDS) - inv["kinds"]:
        inv.update(empty[kind])
    inv["mcp"] = {k: v for k, v in inv["mcp"].items() if k not in skip}
    inv["commands"] = [c for c in inv["commands"] if c.stem not in skip]
    inv["skills"] = [s for s in inv["skills"] if s.name not in skip]
    inv["shared"] -= skip
    inv["plugins"] = [{**p, "skills": [s for s in p["skills"] if s.name not in skip]} for p in inv["plugins"] if p["name"] not in skip]
    return inv


def installed(probe):
    for p in probe.split("|"):
        if p.startswith("AppData"):
            found = (WIN or DISTRO) and any(DEST.glob(p))
        elif p.startswith("/"):
            found = os.path.exists(p)
        elif DISTRO:
            found = any((DEST / rel).exists() for rel in (f"AppData/Roaming/npm/{p}.cmd", f".local/bin/{p}.exe"))
        else:  # WSL also finds the commands of Windows, which use the other home
            found = (shutil.which(p) or "/mnt/").startswith("/mnt/") is False
        if found:
            return True
    return False


def windows_home():
    shell = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
    ask = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; $env:USERPROFILE"
    path = subprocess.run([shell, "-NoProfile", "-Command", ask], capture_output=True, cwd="/mnt/c", timeout=60).stdout.decode().strip()
    return subprocess.run(["wslpath", "-u", path], capture_output=True, text=True, check=True).stdout.strip()


def main():
    global DEST, DISTRO
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", nargs="?", default="plan", choices=["plan", "apply", "undo"])
    ap.add_argument("--to", help="comma-separated targets; default: every one installed. " + ", ".join(TARGETS))
    ap.add_argument("--diff", action="store_true", help="show the full diff of files that already exist")
    ap.add_argument("--only", help="comma-separated kinds: " + ", ".join(KINDS) + "; or all")
    ap.add_argument("--skip", help="comma-separated names of servers, commands, skills or plugins to leave out")
    ap.add_argument("--no-plugins", action="store_true", help="do not run the targets' plugin installers")
    ap.add_argument("--windows", nargs="?", const="auto", metavar="HOME", help="inside WSL: write to the Windows user folder (found by itself)")
    a = ap.parse_args()
    if a.action == "undo":
        return undo()
    if a.windows:
        DISTRO = os.environ.get("WSL_DISTRO_NAME", "")
        if not DISTRO:
            sys.exit("--windows is for use inside WSL; on Windows itself leave it out")
        DEST = Path(windows_home() if a.windows == "auto" else a.windows).resolve()
    tools = a.to.split(",") if a.to else [k for k, t in TARGETS.items() if installed(t.probe)]
    if not tools:
        sys.exit("no supported tool found here; name one with --to" + ", or add --windows for the apps installed on Windows" * bool(
            os.environ.get("WSL_DISTRO_NAME") and not DISTRO))
    if unknown := set(tools) - set(TARGETS):
        sys.exit(f"unknown target: {', '.join(unknown)}")
    choices = load(STATE / "choices.json")
    split = lambda s: [x.strip() for x in (s or "").split(",") if x.strip()]
    only, skip = ([] if a.only == "all" else split(a.only)), split(a.skip)
    if not a.only and not a.skip and str(DEST) in choices:
        only, skip = choices[str(DEST)]
        print(f"as chosen last time: --only {','.join(only) or 'all'}" + f" --skip {','.join(skip)}" * bool(skip))
    if unknown := set(only) - set(KINDS):
        sys.exit(f"unknown kind: {', '.join(unknown)}; there are {', '.join(KINDS)}")
    inv = pick(scan(), only, set(skip))
    if inv["kinds"] & {"mcp", "commands", "hooks", "permissions"}:
        rulesync()
    if a.action == "apply" and "deepseek" in tools and inv["hooks"] and not a.no_plugins and not DISTRO:
        install_dsh_hooks()
    with tempfile.TemporaryDirectory(prefix="harness-port-") as tmp, concurrent.futures.ThreadPoolExecutor(4) as pool:
        tmp = Path(tmp).resolve()
        def attempt(t):  # one config that cannot be merged must not hold up the other tools
            try:
                return build(t, inv, tmp / t)
            except RuntimeError as e:
                return e
        built = dict(zip(tools, pool.map(attempt, tools)))
        for t in [t for t in tools if isinstance(built[t], RuntimeError)]:
            print(f"{TARGETS[t].name}: SKIPPED, {built[t]}")
            tools.remove(t)
        todo = {}
        for t in tools:
            found = changes(tmp / t, built[t])
            print(f"{TARGETS[t].name}: {len(found) or 'no'} change{'' if len(found) == 1 else 's'}")
            copied = []
            for dest, src in found:
                if src.is_dir():
                    continue
                if root := next((p for p in src.parents if (p / MARK).is_file()), None):
                    copied.append(DEST / root.relative_to(tmp / t))
                    continue
                before = read(dest).splitlines() if dest.exists() else []
                diff = list(difflib.unified_diff(before, read(src).splitlines(), lineterm=""))[2:]
                lost = sum(d.startswith("-") for d in diff)
                print(f"  {'edit' if before else 'new '} {tilde(dest)}" + (f"  (+{sum(d.startswith('+') for d in diff)} -{lost} lines)" if before else ""))
                if a.diff and before:
                    print("\n".join("      " + SECRET.sub(r"\1<hidden>", d) for d in diff))
            linked = [d.parent for d, s in found if s.is_dir()]
            for parent in sorted(set(linked)):
                print(f"  link {linked.count(parent)} skills into {tilde(parent)}")
            roots = [d.parent for d in set(copied)]
            for parent in sorted(set(roots)):
                print(f"  copy {roots.count(parent)} folders into {tilde(parent)}")
            todo.update(found)
        text = report(inv, tools) if not only else "\n".join(f"- {kind}: {what}" for kind, what in {
            "memory": f"{sum(m['count'] for m in inv['memory'])} files of {len(inv['memory'])} projects from {tilde(CURATED if inv['curated'] else CLAUDE)}",
            "docs": f"{len(inv['docs'])} instruction files and {len(inv['project_skills'])} project skills, as pointers",
            "mcp": ", ".join(inv["mcp"]), "commands": ", ".join(c.stem for c in inv["commands"]), "skills": ", ".join(s.name for s in inv["skills"]),
            "plugins": ", ".join(p["name"] for p in inv["plugins"]), "hooks": str(len(inv["hooks"])),
            "permissions": str(sum(map(len, inv["perms"].values())))}.items() if kind in only)
        print("\n" + text)
        if a.action == "plan":
            return print("\nPreview only, nothing was written. Run `port.py apply` to write it.")
        STATE.mkdir(parents=True, exist_ok=True)
        save(STATE / "cursor-user-rules.md", instructions(inv, "cursor"))
        save(STATE / "report.md", text + "\n")
        if todo:
            print(f"\nwrote {len(todo)} files and links; backup in {tilde(write(list(todo.items())))}")
        if only or skip or str(DEST) in choices:
            save(STATE / "choices.json", json.dumps({**{k: v for k, v in choices.items() if k != str(DEST)}, **({str(DEST): [only, skip]} if only or skip else {})}))
        if not a.no_plugins:
            for lines in pool.map(lambda t: install_plugins(t, inv), tools):
                print("\n".join(lines)) if lines else None


if __name__ == "__main__":
    main()
