"""What Claude Code takes from the folder a session starts in, for Antigravity.

Antigravity stops looking for rules at the repository root and knows nothing about
CLAUDE.local.md, Claude's memory, .claude/skills or a project's own hooks. hook.py calls this
on every session, so new projects and worktrees need no setup and edits apply at once.
"""
import json
import os
import re
from pathlib import Path

HOME = Path.home()
BIG = 24_000  # bytes; anything larger is only pointed at
PENDING = HOME / ".local/state/harness-port/pending"
NOTE = ""  # added to the first line of the context


def read(path):
    return Path(path).read_text(encoding="utf-8", errors="replace")


def load(path):
    try:
        return json.loads(read(path))
    except (OSError, ValueError):
        return {}


def chain(cwd):
    """The folder and its parents, outermost first, without HOME itself."""
    cwd = Path(cwd).resolve()
    return [d for d in reversed([cwd, *cwd.parents]) if HOME.resolve() in d.parents]


def repository(cwd):
    """(root of this checkout, main checkout); the two differ in a worktree."""
    for d in reversed(chain(cwd)):
        git = d / ".git"
        if git.is_dir():
            return d, d
        if git.is_file():
            m = re.match(r"gitdir: (.+)/\.git/worktrees/", read(git))
            return d, Path(m.group(1)) if m else d
    return None, None


def documents(cwd):
    """CLAUDE.md, CLAUDE.local.md and rules along the way down, with their @imports."""
    root, _ = repository(cwd)
    out = []

    def add(f):
        native = f.name == "AGENTS.md" and root and (f.parent == root or root in f.parents)
        if f.is_file() and f.resolve() not in [x.resolve() for x in out] and not native:
            out.append(f)
            for name in re.findall(r"^\s*@(\S+)\s*$", read(f), re.M):
                add(Path(name).expanduser() if name.startswith("~") else f.parent / name)

    for d in chain(cwd):
        for rel in ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md"):
            if not ((d / rel).is_symlink() and (d / rel).resolve().name == "AGENTS.md"):
                add(d / rel)
            elif not root or root not in (d, *d.parents):
                add(d / "AGENTS.md")
        for f in sorted((d / ".claude/rules").glob("**/*.md")):
            add(f)
    return out


def memory(cwd):
    """The index Claude Code would load: one per repository, shared by its worktrees."""
    _, main = repository(cwd)
    for d in dict.fromkeys([*([main] if main and main not in chain(cwd) else []), *reversed(chain(cwd))]):
        key = re.sub(r"[^A-Za-z0-9]", "-", str(d))
        curated = HOME / ".agents/memory"  # see port.py
        f = curated / key / "MEMORY.md" if curated.is_dir() else HOME / ".claude/projects" / key / "memory/MEMORY.md"
        if f.is_file():
            return f


def skills(cwd):
    from port import frontmatter
    return [(f.parent.name, frontmatter(f)[0][:400], f) for d in chain(cwd) if not (d / ".claude/skills").is_symlink()
            for f in sorted(d.glob(".claude/skills/*/SKILL.md"))]


def context(cwds):
    """For every folder of the workspace: the Antigravity app allows several in one project."""
    out = []
    each = lambda find: list(dict.fromkeys(x for cwd in cwds for x in find(cwd)))
    indexes = each(lambda cwd: filter(None, [memory(cwd)]))
    for f in [*each(documents), *indexes]:
        text = read(f)
        size = len(text.encode())
        if size > BIG and f not in indexes:
            out.append(f"{f} applies here but is {size // 1024} KB: list its headings, then read the parts you need.")
        elif text.strip():
            if f in indexes:  # Claude Code also stops at 200 lines
                text = "\n".join(text.splitlines()[:200]).encode()[:BIG].decode(errors="ignore")
                out.append(f"Memory index {f}. Topic files are in the same folder; open the ones that matter for the task.\n\n{text}")
            else:
                out.append(f"Contents of {f}:\n\n{text.strip()}")
    for f in each(lambda cwd: [d / "AGENTS.md" for d in chain(cwd) if (root := repository(cwd)[0]) and (d == root or root in d.parents)]):
        if f.is_file() and f.stat().st_size > BIG:  # loaded natively, but only this much of it
            out.append(f"{f} is {f.stat().st_size // 1024} KB and only its first 24 KB were loaded. List its headings and read the rest you need.")
    found = each(skills)
    if found:
        out.append("Project skills. When a task matches, or the user types the name, read the file and follow it:\n"
                   + "\n".join(f"- {name}: {when or 'no description'} ({f})" for name, when, f in found))
    return "\n\n---\n\n".join(["Loaded from this folder, as Claude Code does at startup." + NOTE, *out]) if out else ""


def trusted(cwd):
    """Project hooks are code from the repository: run them only where Claude Code may, too."""
    # normcase: on Windows Claude Code writes C:/Users/me where Path says C:\Users\me
    projects = {os.path.normcase(k): v for k, v in load(HOME / ".claude.json").get("projects", {}).items()}
    return any(projects.get(os.path.normcase(d), {}).get("hasTrustDialogAccepted") for d in [HOME, *chain(cwd)])


def hooks(cwd, event, tool=None):
    """Hooks from .claude/settings*.json between the folder and its repository root."""
    root, _ = repository(cwd)
    dirs = [d for d in chain(cwd) if root and (d == root or root in d.parents)] or [Path(cwd).resolve()]
    out = []
    for d in dirs:
        for name in ("settings.json", "settings.local.json"):
            for group in (load(d / ".claude" / name).get("hooks") or {}).get(event, []):
                matcher = group.get("matcher")
                if tool and matcher not in (None, "", "*") and not re.fullmatch(matcher, tool):
                    continue
                out += [h for h in group.get("hooks", []) if h.get("type", "command") == "command"]
    return out if out and trusted(cwd) else []


def pending_file(conversation):
    return PENDING / (re.sub(r"[^\w-]", "", str(conversation)) or "none")


def defer(conversation, text):
    """Keep a PostToolUse message for the next model call. Antigravity lets such a hook only
    replace the tool's result, and its docs do not promise that the hook gets to see it (1.6.4
    does send it), so adding to the result could lose it."""
    PENDING.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(pending_file(conversation), "a", encoding="utf-8") as f:
        f.write(text + "\n\n")


def deferred(conversation):
    f = pending_file(conversation)
    if not f.exists():
        return ""
    text = read(f)
    f.unlink()
    return text.strip()
