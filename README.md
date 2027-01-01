# harness-port

把这台电脑上的 Claude Code 配置一条命令接到其他编程智能体(coding agent)上,给自己用。支持 macOS、Linux、WSL2 和 Windows。

适合的情况:Claude Code 继续用,同时想在 Codex、OpenCode 等工具里用上同一套规则、记忆、技能和 hooks;或者想在别的工具里接着聊以前的 Claude 对话。

| 脚本 | 用途 |
|---|---|
| `port.py` | 把规则、记忆、技能、MCP、hooks 接到其他工具 |
| `chats.py` | 查找以前的 Claude 对话,导出成 Markdown,或复制给 Gemini、ChatGPT |
| `to_antigravity.py` | 把对话放进 Antigravity,变成可以直接续聊的本地对话 |
| `to_codex.py` | 把对话放进 Codex,变成可以直接续聊的会话 |

## 迁移配置

```bash
python3 port.py
```

只预览:列出每个工具会改哪些文件,以及哪些东西搬不过去、为什么。不写任何文件。

```bash
python3 port.py apply
```

先备份再写入,然后调用各工具自己的安装命令装插件。重复执行是安全的,Claude Code 里改了配置之后再跑一次就能同步。

```bash
python3 port.py undo
```

恢复最近一次 `apply` 之前的文件。之后被你改过的文件不动,只告诉你原件在哪。插件不会被卸载。

常用参数:`--to codex,opencode` 只处理指定工具(默认处理所有已安装的);`--diff` 显示已有文件的完整改动(密钥会遮盖);`--no-plugins` 不装插件;`--only memory,docs,mcp` 只搬这几类;`--skip 名字,名字` 排除某些 MCP 服务器、命令、技能或插件。

可选的类别:`memory` 记忆、`docs` 各项目 `CLAUDE.md` 的指路表、`mcp`、`commands` 斜杠命令、`skills` 技能、`plugins` 插件、`hooks`、`permissions` 允许规则。`apply` 会记住这次的选择,之后直接运行 `port.py apply` 就是按同样的选择刷新;`--only all` 恢复成全部。

只依赖 Python 3.9 或更新版本。第一次运行会下载 [rulesync](https://github.com/dyoshikawa/rulesync) 53.1.0(开源的配置格式转换工具,80–100 MB,校验固定的 SHA-256)。

## 选哪条命令

看 Claude Code 装在哪、目标工具装在哪:

| Claude Code | 目标工具 | 命令 |
|---|---|---|
| macOS | macOS | `python3 port.py` |
| Linux 或 WSL2 | 同一个 Linux 里 | `python3 port.py` |
| WSL2 | Windows 应用(Codex、Antigravity 等) | 在 WSL 里运行 `python3 port.py --windows` |
| Windows | Windows | 在 PowerShell 里运行 `python port.py` |

后面都可以接 `apply`,例如 `python3 port.py apply --windows`。写入前先退出目标应用,否则它可能用内存里的旧配置覆盖新配置。

### WSL2 里的 Claude Code → Windows 应用

- **记忆**:Codex 在 Windows 上的沙箱是另一个系统账户,读 WSL 里的文件会被拒绝。所以除了 WSL 里的原路径,还会在 `C:\Users\<你>\.harness-port\memory` 放一份只读用的副本。改了记忆后重新 `apply` 来刷新。
- **技能**:复制到 Windows 的 `.agents\skills`,不用软链接。你自己已有的同名技能不会被覆盖。
- **hooks 和 MCP 服务器**:由 `wsl.exe` 启动,仍在 WSL 里运行,Windows 上不用装 Node 或 Python。
- **插件**:只复制其中的技能。
- **Codex 处理 WSL 里的项目**时,要在 Settings 里把 agent 切到 WSL 并重启,原因同第一条。
- Windows 用户目录会自动找到;找错时用 `--windows /mnt/c/Users/<名字>` 指定。

### 原生 Windows

技能是复制的,因为 Windows 创建软链接需要管理员权限。hook 命令和 Claude Code 一样用 Git Bash 运行,没有安装时用 PowerShell。

## 接着聊以前的对话

对话来自两处:Claude 官方导出的 zip(放在 `~/.claude-vault/chat-exports/`,不用解压),以及本机的 Claude Code 会话。放在别处时用 `--from 路径` 指定。这些脚本只读取来源,不会改动它。

先找到对话,记下最前面的 ID:

```bash
python3 chats.py find 关键词1 关键词2
```

### 在 Antigravity 里续聊

**一句话导入。** 先装一次技能(Claude Code 在 WSL2、Antigravity 在 Windows 时加 `--windows`):

```bash
python3 to_antigravity.py install --windows
```

之后在 Antigravity 里新建对话,运行位置选 **This computer**(选 Remote 会跑在云端,碰不到本机文件),然后直接说:

> 把我和 Claude 关于赛博朋克 2077 的聊天都导入进来

它会列出标题和日期,等你确认后导入,对话立刻出现在侧边栏,不用重启。它要在沙箱外运行两三条命令,按你的权限设置可能会请你批准。只想查内容、不想导入时,说「我和 Claude 聊过的 X 是怎么说的」,它会把对话读进当前会话。移动了这个仓库的位置后要重新 `install`。

**自己运行命令。** 从终端导入时,对话在 Antigravity 下次启动后出现:

```bash
python3 to_antigravity.py --windows --dry-run --match 2077 赛博朋克
```

`--match` 按标题和内容查找,含任意一个词就算;也可以直接给 ID,或用 `--all` 放入全部 Chat 对话。去掉 `--dry-run` 才会写入。重复运行不会产生重复。

**以后的新内容。** 有了更新的导出,或者 Claude Code 会话又变长了,先退出 Antigravity,再运行:

```bash
python3 to_antigravity.py --windows update
```

它把导入过、之后又变长的对话更新到最新。你在 Antigravity 里续聊过的不会被覆盖,输出里标为 `kept, continued`。新开的对话用上面的方法导入,或者用 `--all` 一次补齐。

`undo` 只列出导入过的对话;`undo ID` 取出某一个,`undo --all` 取出全部,都会保留你续聊过的,也都要先退出 Antigravity。

2027-01-01 在 Windows 版 Antigravity 2.43.1 上用真实账号实测过:一句话导入 8 个对话,立刻出现在侧边栏;模型能答出只在历史工具结果里出现过的内容。它写的是 Antigravity 未公开的存储格式,遇到不认识的版本会停下,不写任何东西。

### 在 Codex 里续聊

```bash
python3 to_codex.py ID
```

然后重启 Codex。`--windows`、`--all`、`--dry-run`、`undo` 的含义同上;`--full` 把思考和工具结果也带上。写入由 Codex 自己的导入功能完成。在隔离目录里用真实的 Codex 程序和假模型测过,还没有在桌面应用的窗口里确认。

### 给 Gemini、ChatGPT 或其他工具

```bash
python3 chats.py show ID --copy
```

复制到剪贴板,粘贴到对话框里即可。对话很长时改成文件上传(Gemini 网页版实测可以直接上传 `.md`):

```bash
python3 chats.py show ID --full -o 对话.md
```

导出全部 Chat 对话,每个一份,包含思考、工具调用、所有分支和当时生成的文件:

```bash
python3 chats.py export ~/claude-chats
```

导出的是**明文**,没有遮盖密钥或隐私,所以它拒绝写进 git 仓库。

### 会丢什么

| | Antigravity | Codex |
|---|---|---|
| 图片、上传的文件本身 | 只剩文件名 | 只剩文件名 |
| 编辑过的消息产生的其他分支 | 不带 | 不带 |
| 思考 | 能看到,但不发给模型 | `--full` 才带 |
| 工具结果 | 带 | `--full` 才带 |
| 很长的对话 | 模型只收到最新的约 1.4 MB 文字 | 每约 600 KB 拆成一段,各段分别续聊 |

官方导出里本来就没有的:上传的文件和图片、脚本生成的文件(如 PDF);较新的对话只有思考摘要,没有原文。

## 名词

- **记忆(memory)**:Claude Code 自动写在 `~/.claude/projects/<项目>/memory/` 里的笔记。`MEMORY.md` 是索引,每条笔记一个文件。
- **挑选过的记忆**:如果有 `~/.agents/memory/<项目>/`(结构同上,目录名也同上),就只用它,不用 Claude 自己的那份。适合先删掉过期的和只对 Claude Code 有意义的笔记。它的索引会直接写进各工具的指令文件。
- **hook**:在会话开始、工具执行后等时刻自动运行的命令,它的输出可以传给模型。
- **MCP 服务器**:给模型提供额外工具的外部程序。
- **技能(skill)**:一个带 `SKILL.md` 的目录,模型在需要时读取。

## 每样东西怎么搬

| 资产 | 做法 |
|---|---|
| `~/.claude/CLAUDE.md` | 复制到各工具的用户级指令文件,放在带标记的区块里。区块之外的内容不动 |
| 记忆 | 不复制。指令文件里放一张「工作目录 → 索引路径」的表,让模型先读索引再按需读笔记。所有工具读写同一份 |
| 项目里的 `CLAUDE.md`、`CLAUDE.local.md`、过大的 `AGENTS.md` | 同样用表格指路。超过 24 KB 的注明「先看标题再读需要的部分」 |
| 技能 | 软链接到 `~/.agents/skills`,大多数工具都读这个目录;Hermes、Trae 链接到它们自己的目录。写到 Windows 时改为复制 |
| 斜杠命令(slash command) | 有对应功能的转成命令;没有的转成技能,并禁止模型自己触发 |
| MCP 服务器、允许规则 | rulesync 转换,再由 `port.py` 合并进已有配置 |
| hooks | 命令原样保留,外面包一层 `hook.py`,负责翻译输入输出格式。OpenCode 和 Pi 没有命令式 hook,由 `bridge.mjs` 补上 |
| 插件 | 用各工具自己的安装命令。没有命令行安装方式的,只链接插件里的技能 |

### Antigravity 的项目配置

Antigravity 往上找规则时到 git 仓库根目录就停,也不认识 `CLAUDE.local.md`、Claude 的记忆、`.claude/skills` 和项目自己的 hooks。所以 `apply` 会在它的全局 hooks 里登记 `hook.py … --project`,由 `project.py` 在运行时读取当前目录:

- 会话开始时:把项目里每个目录(桌面应用的一个项目可以有多个)和它们各级上级目录的 `CLAUDE.md`、`CLAUDE.local.md`、`.claude/rules`、记忆索引、项目技能清单放进上下文。git worktree 用主仓库的记忆。
- 每次你发消息、每次工具执行后、每轮结束时:运行项目 `.claude/settings.json` 和 `settings.local.json` 里对应的 hooks。只在你已经在 Claude Code 里信任过的目录运行。

不往任何项目仓库里写文件。新仓库、新 worktree 和改过的文件不用重新 `apply`。

Grok Build 和 Cursor 会直接读取 Claude Code 的 hooks、技能和插件,所以不再写一份,否则每个 hook 会触发两次。

`port.py` 搬不过去的:模型和界面设置、状态栏、claude.ai 上的连接器。单个项目的允许规则也不搬,因为搬到用户级会让那些命令在所有项目里都免确认。完整清单以 `port.py` 的输出为准;遇到它不认识的配置项会标 `UNKNOWN`,不会悄悄跳过。

## 已知限制

- **Codex** 要求你在 `/hooks` 里手动信任一次 hooks,之前它们不会运行。改了 hook 命令后要重新信任。
- **Grok Build** 会运行会话开始的 hook,但不把输出给模型。
- **Hermes** 会运行工具执行后的 hook,但不把输出给模型。
- **Kimi Code** 只在工具输出短于 1900 字符时,才能把工具执行后的 hook 输出带给模型。它只给 hook 前 2000 个字符,替换更长的输出会丢内容。
- **Antigravity** 桌面应用和命令行分开存免确认规则,`apply` 只写命令行那份。应用里要在 Settings > Permissions 手动添加。
- **Antigravity** 不运行项目里的 `PreToolUse` hook(工具执行前的检查)。工具执行后的 hook 输出要到下一次调用模型时才送到,因为它的接口只允许整个替换工具结果。
- **Cursor** 的用户规则存在设置界面里,需要手动粘贴 `~/.local/state/harness-port/cursor-user-rules.md`。
- `~/.claude/CLAUDE.md` 是复制的,改了之后要重新 `apply`。记忆和技能是同一份,不用;写到 Windows 的副本除外。

## 测试

```bash
python3 test_port.py && python3 test_chats.py && python3 test_to_antigravity.py && python3 test_to_codex.py
```

`test_port.py` 在临时目录里造一套假配置,检查:已有配置不丢、重复执行不产生改动、撤销后逐字节恢复,以及 Antigravity 在普通目录、子目录和 worktree 里各加载哪些项目配置。在 Linux 上还会检查 WSL2 → Windows。每次推送都会在 macOS、Linux 和 Windows 上各跑一遍。

实测过的范围:Codex 0.167 的 Windows 版连本地假模型,确认指令文件、记忆副本、技能、hook 输出和 MCP 服务器都能用。其余工具在 Linux 和 Windows 上只检查了生成的文件,没有逐个启动。

```bash
HOME=/path/to/isolated/home python3 e2e.py
```

让已安装的工具连接一个本地假模型,从它们实际发出的请求里检查 `CLAUDE.md`、记忆表、技能和 hook 输出有没有到达模型。不需要登录。它会往各工具的配置里写假的模型地址,所以拒绝在真实的用户目录里运行。Antigravity、Cursor、Trae 接不了假模型,不在其中。
