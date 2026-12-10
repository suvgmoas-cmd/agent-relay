# agent-relay

跨 AI **纵向换班交接** Skill —— 让 Claude Code、Codex、Antigravity、Gemini CLI 等不同 AI 助手像接力赛一样无缝交接工作。

你不用在窗口之间来回复制粘贴“上次我让你做了什么”，也不怕某家额度突然用完断档：一句**「收口」**自动核实产物并生成交接单，换个 AI 说一句**「接棒」**自动核对磁盘文件、Git 状态和下一步指令后直接开干。

## 工作流一览

```mermaid
flowchart TD
    A["正在当前 AI 干活（进度过半 / 额度见底 / 准备换工具）"] -->|"说「收口 / 交棒」"| B["核对磁盘文件 + 扫描防泄漏密钥 + 写 7 段式交接单"]
    B --> C["自动同步看板 ACTIVE_TASKS.md"]
    C --> D["换任意 AI / 新开窗口，说「接棒」"]
    D --> E["claim 认领任务：自动检查成果文件 [OK/MISSING] + Git 状态"]
    E --> F{"对方上次没来得及收口？"}
    F -->|"有交接单"| G["以磁盘文件为最终真相，立刻接着下一步干"]
    F -->|"额度断了没收口（说「接棒 claude/codex」）"| H["rescue 扫描原生会话末尾 → 核实文件补写交接单 → 开干"]
    G --> I["用户验收或取消后，说「结案」→ finish 归档至 completed/"]
```

## 它和 `agent-cast`（横向协同）有什么区别？

- **`agent-cast` 是横向摇外援**：你不换主窗口，在干活中途顺嘴叫别的模型来独立出方案、当顾问挑刺、写一块模块或 2 轮封顶审改动。
- **`agent-relay` 是纵向换班交接**：当你额度快没了、对话太长变慢、今天干不完明天继续，或者想彻底把主控权从一家换到另一家时，把当前状态安全落盘，由下一班彻底接手。

| 维度 | `agent-cast`（横向摇外援） | `agent-relay`（纵向换班交接） |
| :--- | :--- | :--- |
| **生活比喻** | 项目经理不变，临时叫同事搭把手 | 交接班：写好交接单，下一班接手 |
| **要不要切窗口** | 不切窗口，留在当前对话 | 会切窗口、换工具或跨天续传 |
| **状态存哪** | 临时协同，结果回流当前对话 | 正式落盘到交接单 + 任务看板 |

## 日常怎么用（只说人话）

装好后无需记命令，直接像平时聊天一样开口：

- **「收口」 / 「交棒」 / 「额度快没了」** —— 自动核实刚产出的文件、写好 7 段式交接单并更新看板（同时拦截意外混入的密钥/Token）。
- **「接棒」 / 「继续上次的活」** —— 读取看板和交接单，逐个校验文件真伪与 Git 状态后直接开干，不等你反复交代背景。
- **「接棒 codex」 / 「接棒 claude」** —— 对方突然断线没来得及收口时的**紧急抢救**：自动扫描对应客户端本机最新会话日志的末尾，核实磁盘真实文件后补建交接单并继续。
- **「看板」** —— 只读查看当前所有未完成任务的状态、负责人与下一步。
- **「这个任务结案了」** —— 用户确认完成后，把交接单移入 `completed/` 归档并清理看板。

## 安装方法

只需 Python 3.9+，**零第三方依赖**，跨平台支持 Windows / macOS / Linux。直接对你正在用的 AI 助手说这句话即可：

```text
帮我安装这个 skill：https://github.com/suvgmoas-cmd/agent-relay
```

也可以手动安装到 `~/.agents/skills/agent-relay`，再软链给其他客户端共用：

### macOS / Linux
```bash
mkdir -p ~/.agents/skills
git clone --depth 1 https://github.com/suvgmoas-cmd/agent-relay.git ~/.agents/skills/agent-relay

# 挂载到 Claude Code / Codex
mkdir -p ~/.claude/skills && ln -sfn ~/.agents/skills/agent-relay ~/.claude/skills/agent-relay
mkdir -p ~/.codex/skills && ln -sfn ~/.agents/skills/agent-relay ~/.codex/skills/agent-relay
```

### Windows（PowerShell）
```powershell
New-Item -ItemType Directory -Force -Path "$HOME\.agents\skills" | Out-Null
git clone --depth 1 https://github.com/suvgmoas-cmd/agent-relay.git "$HOME\.agents\skills\agent-relay"

# 挂载到 Claude Code / Codex
New-Item -ItemType Junction -Path "$HOME\.claude\skills\agent-relay" -Target "$HOME\.agents\skills\agent-relay"
New-Item -ItemType Junction -Path "$HOME\.codex\skills\agent-relay" -Target "$HOME\.agents\skills\agent-relay"
```
> Antigravity 会自动读取 `~\.agents\skills\`，无需额外再建重复软链。默认数据目录位于 `~/.config/agent-relay/`，可通过环境变量 `AGENT_RELAY_HOME` 自定义。

## `relay.py` 命令速查（供脚本/二次开发）

```bash
python relay.py init                                  # 初始化交接目录与看板
python relay.py board [--status active] [--json]      # 查看在办任务
python relay.py new --title foo --owner codex ...     # 新建交接单（含密钥扫描与防重名）
python relay.py update <task-id> [--status ...]       # 更新交接单并刷新看板
python relay.py show <task-id>                        # 查看交接单 + 校验磁盘产物与 git 状态
python relay.py claim <task-id> --owner claude        # 接棒认领 + 自动验真
python relay.py finish <task-id> [--reason done]      # 结案归档到 completed/
python relay.py rescue --from codex                   # 扫描未收口的原生会话日志
python relay.py rescue --tail <path> --lines 40       # 解析会话末尾状态
```

## 开源协议

采用 [MIT License](LICENSE) 开源。
