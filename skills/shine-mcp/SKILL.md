---
name: shine-mcp
description: Connect Claude Code, Cursor, Codex, or Antigravity to Shine Audience Lab's pure-stdlib local-first MCP Server (`mcp_server.py`) for 0-cost opening preflight, causal X-Ray dry-run, swapped A/B comparison, read-only account ledger queries, and `channel-audience-context.md` export.
---

# Shine Audience Lab · Local-First MCP Server (`mcp_server.py`)

Connect **Claude Code**, **Cursor**, **Codex**, or **Antigravity** directly to your local **Shine Audience Lab** engine over standard MCP JSON-RPC 2.0 (`stdio`) — **zero `pip install`**, **zero silent billing**, and **strict path & read-only ledger sandboxing**.

> **运行前置与依赖说明**：
> - **离线协议、本地预检与只读账本查询**：需 **Python 3.11+**（纯标准库，免 `pip install`）。
> - **视频解码与切片工具（`eval_opening_2s` / `xray_full_video` / `compare_ab`）**：需本机安装 **FFmpeg / FFprobe**（仅查账本与导出上下文可纯 Python 运行）。
> - **可选云端实调 SDK**：部分 Gemini 外部实调路径（`skills/opening-2s/scripts/semantic.py`）在主动开启外部实调时需可选 `google-genai` SDK；默认离线模式完全不需要安装任何第三方依赖。
> - macOS / Linux 请使用 `python3`，Windows 请将下方命令中的 `python3` 替换为 `python`。默认自动发现白名单内的 `shine-local.sqlite` / `local.sqlite` 与 `personal-data`。

---

## 1. 一行生成接入配置 & 冒烟自检

```bash
# macOS / Linux 用 python3（Windows 请改用 python）

# 1) 生成可直接粘贴的 mcpServers JSON 配置（显式锁定视频/账本白名单目录）
python3 -B -X utf8 mcp_server.py --print-config --allowed-root /path/to/your/videos

# 2) 运行 0 网络本地协议与安全沙盒自检
python3 -B -X utf8 mcp_server.py --self-test --allowed-root /path/to/your/videos
```

---

## 2. 主流 Coding Agent 一行接入配置

### Claude Code（CLI 一行注册）
```bash
# macOS / Linux 用 python3；Windows 将 python3 改为 python
claude mcp add shine-audience-lab -- python3 -B -X utf8 /abs/path/to/Shine-audience-lab/mcp_server.py --allowed-root /abs/path/to/your/videos
```

### Cursor（`.cursor/mcp.json`）/ Antigravity（`mcp_config.json`）/ Claude Code（`.mcp.json`）
```json
{
  "mcpServers": {
    "shine-audience-lab": {
      "command": "python3",
      "args": [
        "-B",
        "-X",
        "utf8",
        "/abs/path/to/Shine-audience-lab/mcp_server.py",
        "--allowed-root",
        "/abs/path/to/your/videos"
      ]
    }
  }
}
```
> Windows 请将 `"command"` 改为 `"python"`。白名单目录支持通过重复 `--allowed-root` 传入，**或**改用环境变量 `SHINE_MCP_ALLOWED_ROOTS`（Windows 用 `;` 分隔，macOS/Linux 用 `:` 分隔），无需同时重复写两份；如需绑定默认账本，可追加 `--db /allowed/local.sqlite` 或 `--data-dir /allowed/personal-data`。

### Codex（CLI 一行注册）
```bash
# macOS / Linux 用 python3；Windows 将 python3 改为 python
codex mcp add shine-audience-lab -- python3 -B -X utf8 /abs/path/to/Shine-audience-lab/mcp_server.py --allowed-root /abs/path/to/your/videos
```

---

## 3. 暴露的 5 个受控 MCP Tools + 1 个只读 Resource

| 类型 | 名称 / URI | 默认费用 | 账本影响 | 能力说明 |
|---|---|---:|---|---|
| Tool | `eval_opening_2s` | **$0（纯本机）** | 只读（0 账本写入；传 `slice_out_dir` 可写出切片） | 对白名单视频执行严格 `[0, 2.000s)` 物理/时间线预检，输出 `agent_native_prompt_2s` 与可选去元数据切片；**无 `dry_run` 参数**，默认纯本机 0 外发，仅在同时显式传入 `allow_external_api=true` + `confirm_outbound=true` 时才外调影子语义模型 |
| Tool | `xray_full_video` | **$0（默认 `dry_run=true`）** | 只读（0 写入） | **唯一提供 `dry_run` 参数的工具**：返回视频时长、音轨状态、经校验的 `effective_checkpoints` 与预估费用；自定义 `checkpoints` 先按原始有限秒值硬校验 `>= 0.8s`、`scan_scope="5s"` 硬拒绝任何原始值 `> 5.0s`（如 `5.001`/`5.004`/`0.7999` 均拒收，不先舍入放行）以及超出 `duration_s - 0.15s` 的切点（含舍入后复检，预检/演示/实调均 0 切片、0 外发）；`dry_run=true`（含省略默认）即使同时传外部标志也严格保持预检模式；支持 `use_demo_sample=true` 零费用回放示例曲线；实调需同时传入 `dry_run=false` + `allow_external_api=true` + `confirm_outbound=true` |
| Tool | `compare_ab` | **$0（纯本机）** | 只读（0 写入） | **物理探针始终仅检查前 2.000 秒（`curve.py` 含防纯调音量刷分拦截）**；`window="0-5s"` 仅用于生成纯本机 0–5s A→B / B→A 换序盲测提示词（`swapped_pk_prompts`）；**无 `dry_run` 参数**，外部实调仅支持 `window="0-2s"` 且需双确认 `allow_external_api=true` + `confirm_outbound=true`（对 `0-5s` 发起外部实调会诚实拒绝、0 外发） |
| Tool | `query_account_ledger` | **永远 $0** | **严格只读** | 以 SQLite `?mode=ro` 与无锁只读方式读取本地 `local.sqlite` / `loop_experience_ledger.json`，按统一解码内容指纹 `opening_content_id_v1` 跨源去重（官方 SQLite 优先；缺少统一指纹的旧版个人记录自动分库列示，绝不跨库合并虚跨 5 条门槛）；空库或有效参考 `< 5` 条时诚实标注「同类参考不足，暂不估数」（绝不填 `0%`）；传 `export_context_md=true` 可附带 Markdown 摘要 |
| Tool | `export_channel_context` | **永远 $0** | **账本只读**（传 `output_path` 可落盘 `.md`） | 生成脱敏、零泄漏的 `channel-audience-context.md`（默认纯返回不落盘；指定白名单内 `.md` 路径落盘前先脱敏，存在同名文件时需 `allow_overwrite=true`） |
| Resource | `shine://channel-audience-context.md` | **永远 $0** | **严格只读** | MCP 原生只读上下文资源，供 Coding Agent 在写稿与改镜前直接挂载本账号历史基线与留人/风险观察 |

---

## 4. 真实返回 JSON 样例（`query_account_ledger` · 样本不足诚实退化）

```json
{
  "ok": true,
  "tool": "query_account_ledger",
  "status": "insufficient_references",
  "baseline_ready": false,
  "read_only": true,
  "ledger_mutated": false,
  "outbound_api_calls": 0,
  "estimated_cost_usd": 0.0,
  "reference_count": 3,
  "deduplicated_overlap_count": 0,
  "min_required_references": 5,
  "recent5_mean_2s_jump_pct": null,
  "honest_notice": "同类参考不足（当前仅 3/5 条有效历史记录），暂不估数。以下仅客观列出已登记记录，不渲染缺失基线也不以 0% 替代。"
}
```

---

## 5. 安全与费用红线（代码级硬强制）

1. **路径白名单与防穿越铁壁（`PATH_NOT_ALLOWED`）**：
   - 硬拒绝 `..` 路径穿越、设备前缀（`\\?\` / `\\.\` / `//?/` / `//./`）、单/双斜杠协议头（如 `file:/`、`concat:/`、`http://`）以及盘符外的任何冒号（彻底封死 Windows NTFS ADS 如 `.env:fake.md`）。
   - 所有主路径与二级拼接子路径（`clip_2s.mp4`、`clip_5s.mp4`、`manifest.json`、`loop_experience_ledger.json` 及自动发现默认账本）读写前均按 `realpath` 复检白名单，阻断符号链接越界。
   - 系统敏感目录（`/etc`、`C:\Windows`、`.ssh` 等）与密钥/凭据文件（`.env`、`*.pem`、`*.key`、`id_rsa` 等）一律硬拒绝，即使落在白名单目录下也不放行。
2. **防静默计费多确认闸（`OUTBOUND_CONFIRMATION_REQUIRED`）**：
   - 任何可能触发外部云端模型的工具默认 0 外发请求；JSON-RPC `tools/call` 仅在省略 `arguments` 字段时默认 `{}`，对显式 `"arguments": null` 或非对象在分派前一律返回 `-32602`；所有工具在任何分支（含 `use_demo_sample=true` 演示分支）执行前，统一按 `inputSchema` 严格校验参数类型，硬拒绝未知参数、参数内传递密钥以及字段级显式 `null` / 错型布尔值。
   - **仅 `xray_full_video` 提供 `dry_run` 参数**（省略默认 `true`，此时即使同时传入 `allow_external_api=true` 与 `confirm_outbound=true` 也严格停留在 0 费用预检；自定义 `checkpoints` 在舍入前按原始有限秒值硬校验 `>= 0.8s`、`scan_scope="5s"` 拒绝任何原始值 `> 5.0s`、并拒绝超出 `duration_s - 0.15s` 的切点且复检有效值，非法输入 0 切片、0 外发）；`eval_opening_2s` 与 `compare_ab` 默认纯本机 0 费用，外部实调均按双确认（`allow_external_api=true` + `confirm_outbound=true`）放行；若外发后中途异常，如实标明 `"outbound_api_calls": "unknown_possible_billed"`。
3. **账本零污染与跨源内容标识去重**：
   - 账本查询使用只读模式，不修改数据库哈希与 `mtime`，不创建写锁文件，不读取 `private_notes` / `first_guesses`。
   - 跨 SQLite 与个人 JSON 账本统一按带版本的解码内容指纹 `opening_content_id_v1` 精确去重（官方 SQLite 24–25h 结账优先于历史导入参考）；若旧版个人记录缺失 `opening_content_id_v1` 且无法与 SQLite 可靠关联，则自动分库列示、**绝不合并跨过 5 条基线门槛**；不足 5 条时诚实返回 `empty_ledger` 或 `insufficient_references`，绝不编造数字或把缺失值渲染成 `0%`。
4. **零密钥与零隐私泄漏**：
   - API Key 仅从本机环境变量按需读取，拒绝在工具参数中传入任何含 `KEY`/`TOKEN`/`SECRET`/`PASSWORD`/`CREDENTIAL`/`AUTH` 的参数；所有 JSON-RPC 响应与落盘 `channel-audience-context.md` 均执行密钥脱敏。
