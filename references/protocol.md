# agent-relay 协议与细节说明

## 1. 存储位置与目录结构

默认数据目录（Hub）解析优先级：
1. 命令行参数 `--home <path>`
2. 环境变量 `AGENT_RELAY_HOME`
3. 默认路径 `~/.config/agent-relay/`

目录结构：
```text
<AGENT_RELAY_HOME>/
├── ACTIVE_TASKS.md          # 在办任务看板（由 relay.py 自动维护，勿手动大段追加）
└── handoffs/
    ├── active/              # 进行中 / 待验收 / 阻塞中的交接单（<task-id>.md）
    └── completed/           # 已结案或已取消的归档交接单
```

## 2. 证据优先与冲突裁决

1. **实际文件高于交接单，交接单高于聊天记录**：
   - `show` 和 `claim` 会自动解析 `# 已产生的成果` 中的文件路径并核验磁盘存在性与修改时间（标出 `[OK]` 或 `[MISSING]`），同时读取 `project_root` 的只读 `git status`。
   - 如果交接单声称某个文件已完成，但磁盘缺失或代码尚未修改，**以实际磁盘文件和 `git status` 为准**，并在交接单里纠正状态后继续工作。
2. **未实测严禁写成已验证**：
   - 每个交付物后必须写清验证依据（例如命令输出结果、测试通过数或修改时间）；尚未运行验证的必须标注 `未验证`。

## 3. 密钥与敏感信息红线

- 交接单和看板**严禁**写入任何 API Key、Token、私钥、Cookie 或 `.env` 原文。
- `relay.py` 在执行 `new` 与 `update` 写入前会自动运行密钥扫描器；一旦命中高置信度凭据模式（如 `sk-...`、`ghp_...`、`AIza...`、私钥头或显式 `api_key/password/token = ...`），会以退出码 `2` 拒绝落盘并报错行号，防止凭据意外进驻共享交接目录。

## 4. 对方断档时的紧急抢救（`rescue`）

当上一个 AI 因额度耗尽、网络中断或崩溃没来得及执行「收口」时：
1. 用 `rescue --from <claude|codex|antigravity|gemini|auto>` 扫描对应客户端在本机的原生会话日志：
   - Claude Code：`~/.claude/projects/**/*.jsonl`
   - Codex：`~/.codex/sessions/**/*.jsonl` 与 `~/.codex/archived_sessions/**/*.jsonl`
   - Antigravity：`~/.gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl`
   - Gemini CLI：`~/.gemini/tmp/**/chats/*.json`
2. 用 `rescue --tail <文件> --lines 40` 只读取末尾对话状态，不浪费上下文去通读整段历史。
3. 将提取到的路径到真实项目目录核实后，用 `new` 补建交接单，再无缝接着干。

## 5. 与 `agent-cast` 如何配合

| 维度 | `agent-cast`（横向摇外援） | `agent-relay`（纵向换班交接） |
| :--- | :--- | :--- |
| 场景 | 留在当前窗口，让其他模型出方案/审改动/写模块 | 换窗口、换客户端、额度耗尽或跨天继续干 |
| 主控 | 不换主控，结果回流当前对话 | 彻底交接主控权，状态落盘 |
| 协同方式 | 正在做任务时用 `agent-cast` 协同提质；告一段落或要换工具时用 `agent-relay` 收口留档，下一班接棒接着做。 |
