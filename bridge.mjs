// Claude Code hooks inside OpenCode and Pi, which have no command hooks of their own.
// port.py writes a two-line plugin for each that imports this file.
import { spawn } from "node:child_process";

const CLAUDE_NAME = { shell: "Bash", bash: "Bash", read: "Read", edit: "Edit", write: "Write", grep: "Grep", glob: "Glob", webfetch: "WebFetch" };

function exec(command, input, seconds, cwd) {
  return new Promise((resolve) => {
    let out = "", err = "";
    const p = spawn("/bin/sh", ["-c", command], { cwd });
    const timer = setTimeout(() => p.kill(), seconds * 1000);
    const done = (code) => (clearTimeout(timer), resolve({ code, out, err }));
    p.stdout.setEncoding("utf8").on("data", (d) => (out += d));
    p.stderr.setEncoding("utf8").on("data", (d) => (err += d));
    p.stdin.on("error", () => {}); // the command may exit without reading
    p.on("error", () => done(1)).on("close", done);
    p.stdin.end(JSON.stringify(input));
  });
}

async function run(hooks, event, payload, cwd) {
  const context = [];
  let denied;
  for (const group of hooks[event] ?? []) {
    if (payload.tool_name && group.matcher && group.matcher !== "*" && !new RegExp(`^(?:${group.matcher})$`).test(payload.tool_name)) continue;
    for (const h of group.hooks) {
      const r = await exec(h.command, { hook_event_name: event, cwd, ...payload }, h.timeout ?? 60, cwd);
      let answer = {};
      try { answer = JSON.parse(r.out) ?? {}; } catch {}
      const special = answer.hookSpecificOutput ?? {};
      if (special.additionalContext) context.push(special.additionalContext);
      if (r.code === 2 || answer.decision === "block" || special.permissionDecision === "deny")
        denied ??= answer.reason ?? special.permissionDecisionReason ?? (r.err.trim() || "blocked by hook");
    }
  }
  return { context: context.join("\n\n"), denied };
}

const tool = (name, input, session_id) => ({ session_id, tool_name: CLAUDE_NAME[name] ?? name, tool_input: input });

export const opencode = (hooks) => ({
  id: "harness-port",
  setup: async (ctx) => {
    const cwd = ctx.location?.directory ?? process.cwd();
    const started = new Map();
    const off = new AbortController();
    const on = [
      // Not the session.created event: `opencode run` creates the session before plugins load.
      await ctx.session.hook("context", async (e) => {
        if (!started.has(e.sessionID)) started.set(e.sessionID, run(hooks, "SessionStart", { session_id: e.sessionID, source: "startup" }, cwd));
        const { context } = await started.get(e.sessionID);
        if (context && Array.isArray(e.system)) e.system.push({ type: "text", text: context });
      }),
      await ctx.tool.hook("execute.before", async (e) => {
        const { denied } = await run(hooks, "PreToolUse", tool(e.tool, e.input, e.sessionID), cwd);
        if (denied) throw new Error(denied);
      }),
      await ctx.tool.hook("execute.after", async (e) => {
        if (e.status !== "completed") return;
        const { context, denied } = await run(hooks, "PostToolUse", { ...tool(e.tool, e.input, e.sessionID), tool_response: e.result }, cwd);
        const text = [context, denied].filter(Boolean).join("\n\n");
        if (!text) return;
        const r = e.result ?? {};
        const old = Array.isArray(r.content) && r.content.length ? r.content
          : [{ type: "text", text: typeof r.content === "string" ? r.content : typeof r.output === "string" ? r.output : JSON.stringify(r.output ?? "") }];
        e.result = { ...r, content: [...old, { type: "text", text }], ...(typeof r.output === "string" && { output: `${r.output}\n\n${text}` }) };
      }),
    ];
    if (hooks.Stop) (async () => {
      for await (const e of ctx.event.subscribe({ types: ["session.execution.succeeded"], signal: off.signal }))
        await run(hooks, "Stop", { session_id: e.data?.sessionID }, cwd);
    })().catch(() => {});
    return async () => {
      off.abort();
      await Promise.all(on.map((o) => o.dispose()));
    };
  },
});

export const pi = (hooks) => (api) => {
  let started = false;
  api.on("before_agent_start", async (e, ctx) => {
    const text = [];
    if (!started) text.push((await run(hooks, "SessionStart", { source: "startup" }, ctx.cwd)).context);
    started = true;
    text.push((await run(hooks, "UserPromptSubmit", { prompt: e.prompt ?? "" }, ctx.cwd)).context);
    const content = text.filter(Boolean).join("\n\n");
    if (content) return { message: { customType: "claude-hooks", content, display: false } };
  });
  api.on("tool_call", async (e, ctx) => {
    const { denied } = await run(hooks, "PreToolUse", tool(e.toolName, e.input), ctx.cwd);
    if (denied) return { block: true, reason: denied };
  });
  api.on("tool_result", async (e, ctx) => {
    const { context, denied } = await run(hooks, "PostToolUse", { ...tool(e.toolName, e.input), tool_response: e.content }, ctx.cwd);
    const text = [context, denied].filter(Boolean).join("\n\n");
    if (text) return { content: [...(e.content ?? []), { type: "text", text }] };
  });
  api.on("agent_settled", async (_e, ctx) => void (await run(hooks, "Stop", {}, ctx?.cwd ?? process.cwd())));
};
