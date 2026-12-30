<div align="center">

[简体中文](README.md) · [English](README.en.md)

> 默认首页是 [README.md](README.md)。本文件与首页中文内容保持同步，旧链接可继续打开。

# Shine · Audience Lab

### AI 视频时代的「观众验证与仿真基础设施」

**生成工具大幅压低了视频供给成本，人类前几秒的注意力成了真正的稀缺瓶颈。**<br>
**在按下发布键之前，用物理截断的真实观众视角看出哪一秒容易划走、只改那一处，再用 24 小时实盘留存持续校准你的专属观众先验。**

<p>
  <a href="https://github.com/shine9527-hash/Shine-audience-lab/releases/latest"><img src="https://img.shields.io/badge/release-v2.2.1-6366f1?style=flat-square" alt="v2.2.1" /></a>
  <a href="#快速开始"><img src="https://img.shields.io/badge/Python%203.11%2B-Zero%20pip%20install-2ea44f?style=flat-square" alt="Zero pip install" /></a>
  <a href="https://github.com/shine9527-hash/Shine-audience-lab/actions/workflows/tests.yml"><img src="https://github.com/shine9527-hash/Shine-audience-lab/actions/workflows/tests.yml/badge.svg" alt="CI: local checks" /></a>
  <a href="https://shinefun.xyz/#theater-sandbox"><img src="https://img.shields.io/badge/%E7%99%BE%E5%B8%AD%E7%9C%9F%E5%80%BC%E6%94%BE%E6%98%A0%E5%8E%85-shinefun.xyz%20(%E4%B8%AD%2FEN)-0A66C2?style=flat-square" alt="100-Seat Truth Replay" /></a>
  <a href="skills/shine-mcp/SKILL.md"><img src="https://img.shields.io/badge/MCP%20Server-Claude%20%7C%20Cursor%20%7C%20Codex-f0c475?style=flat-square" alt="Local MCP Server" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-eab308?style=flat-square" alt="License: MIT" /></a>
  <a href="https://www.tensorblock.co/mcp/servers/github-shine9527-hash-shine-audience-lab-2fc19ade"><img src="https://mcp-index.tensorblock.co/v1/servers/github-shine9527-hash-shine-audience-lab-2fc19ade/badge.svg" alt="Indexed on TensorBlock MCP Index" /></a>
  <a href="https://glama.ai/mcp/servers/shine9527-hash/Shine-audience-lab"><img src="https://glama.ai/mcp/servers/shine9527-hash/Shine-audience-lab/badges/score.svg" alt="Shine Audience Lab MCP server on Glama" /></a>
</p>

<p>
  <a href="https://shinefun.xyz/#theater-sandbox"><strong>▶ 10 秒免密钥体验百席放映厅（shinefun.xyz）</strong></a> ·
  <a href="#local-mcp"><strong>🔌 一行注册 Claude / Cursor / Codex（MCP）</strong></a> ·
  <a href="#快速开始"><strong>⚡ 60 秒本地部署</strong></a>
</p>

<a href="https://shinefun.xyz/#theater-sandbox">
  <img src="./examples/v22-theater-blind-zh.png" alt="Shine Audience Lab v2.2.0 百席放映厅无剧透盲看态：0 安装、0 API Key，揭晓前统一遮罩 96 席与留存总数" width="900" />
</a>
<p><em>实机截图 · <a href="https://shinefun.xyz/#theater-sandbox">shinefun.xyz 百席放映厅无剧透盲看态</a>：0 安装 · 0 API Key · 揭晓前统一遮罩 96 席与留存总数（仅开放 4 席独立零记忆盲看实录），以 0.1s 精度拖动时间轴做出你自己的判断，再点揭晓核对真实抖音后台留存曲线。</em></p>

</div>

---

## 为什么是现在：AI 视频被忽略的另一半

过去两年，AI 视频产业几乎把主要算力投入在了**供给侧**（Sora / 可灵 / 即梦 / Veo），生成门槛与供给成本持续下降。供给越拥挤，**观众前几秒的注意力门槛反而越苛刻**——真正缺的早已不是“把视频做出来”，而是发前知道真实观众为什么留下、为什么划走。

| 范式 | 实际看了什么 | 为什么在真实流量池里失效 / 为何成立 |
| :--- | :--- | :--- |
| **纯文本“爆款打分表”** | 只读口播文字，**一帧画面不看、一秒原声不听** | 无法看见第 `0.2s` 的白底 PPT、暗杂画面或音画脱节，容易把“高分作文、低留存视频”判成高分。 |
| **裸多模态大模型直接看全片** | 一次性看完全片直到结局再给总分 | 模型容易**偷看后半段反转，反过来替平淡的前 2 秒找借口**。在同团队 13 条核心作品按实测差距筛选出的 44 组历史对决中，默认 `gemini-4-hydrogen` 裸估仅 `21/44`（接近随机猜测）。 |
| **Shine Audience Lab（验证层 + 数据飞轮）** | **物理截断 `<2.0s / <5.0s` 零记忆盲看 + 本机点曲线回看 X 光 + 24–25h 实盘留存回流** | 先按 6 寸手机真实注意力窗口硬切防剧透，再输出 `MUST KEEP / ONLY CHANGE` 单点改镜指令，并在本机 SQLite 沉淀跨期实盘校准先验。同一 44 组历史筛选基准 `21/44 → 31/44`，校准路线 `35/44 → 39/44`（公开汇总指标与离线样例可通过 `verify_offline.py` 校验，不代表跨账号泛化保证）。 |

---

## 三层架构：从 10 秒体验到 Agent 与平台基础设施

Shine 围绕**创作者工作流 + AI Agent 协议 + 私有数据闭环**设计为三层本地优先架构（Layer 1–3 核心能力均已在本仓开源交付，平台级直连属后续合作愿景）：

| 架构层级 | 核心形态 | 解决什么问题 & 数据边界 |
| :--- | :--- | :--- |
| **Layer 1 · 公域零门槛体验层（已上线）** | **[shinefun.xyz](https://shinefun.xyz/#theater-sandbox)**（百席真值回放沙盘 + 10 秒双语脚本沙盒） | 0 安装、0 API Key、0 上传，10 秒亲测无剧透盲看，并直接检验自己的一段 `0–5s` 开头脚本。 |
| **Layer 2 · 本地优先创作者工作台（已交付）** | `room.py` + `room.html` + 本机 `shine-local.sqlite`（免 `pip install`） | 四步闭环：`脚本试映 → 开头 PK → 逐秒 X 光点曲线回看与 AI 局部改镜单 → 我的观众 24–25h 因果回测与 Top-3 留人雷达`。**默认全本机处理**（完整原片与后台账本留在本机 SQLite）；仅在你逐次弹窗确认开启可选云端 AI 试映时，向你所选模型商发送裁剪后的前 2–5s 切片或关键帧拼图。 |
| **Layer 3 · Agent 原生协议层（已交付） & 平台内嵌（合作愿景）** | **`mcp_server.py`**（标准 JSON-RPC 2.0 stdio）+ [`skills/shine-mcp/SKILL.md`](skills/shine-mcp/SKILL.md) + `agent_bridge.py` | 支持一行注册进 **Claude Code / Codex / Cursor / Antigravity**，暴露 5 个受控工具与只读 `channel-audience-context.md`，让 AI 视频 Agent 在消耗生成额度前先过观众审片闸（面向第三方视频平台的深度内嵌见[平台级集成愿景](#从个人工作室到平台级集成)）。 |

<a id="local-mcp"></a>

### 🔌 一行接入 Claude Code / Codex / Cursor（零依赖本地 MCP Server）

```bash
# Claude Code 直接注册（macOS/Linux 用 python3；Windows 替换为 python）：
claude mcp add shine-audience-lab -- python3 -B -X utf8 /abs/path/to/Shine-audience-lab/mcp_server.py --allowed-root /abs/path/to/your/videos

# Codex 直接注册：
codex mcp add shine-audience-lab -- python3 -B -X utf8 /abs/path/to/Shine-audience-lab/mcp_server.py --allowed-root /abs/path/to/your/videos

# Cursor / Antigravity 生成可粘贴 JSON 配置：
python3 -B -X utf8 mcp_server.py --print-config --allowed-root /abs/path/to/your/videos
```

Cursor / Claude Desktop / MCP 客户端可粘贴以下 `mcpServers` 配置（亦便于魔搭 MCP 自动解析）；Windows 用户请将 `python3` 替换为 `python`。

```json
{
  "mcpServers": {
    "shine-audience-lab": {
      "command": "python3",
      "args": [
        "/ABSOLUTE/PATH/TO/Shine-audience-lab/mcp_server.py",
        "--allowed-root",
        "/ABSOLUTE/PATH/TO/YOUR/VIDEOS"
      ]
    }
  }
}
```

或通过 skills.sh 一行安装 Agent Skill：

```bash
npx skills add shine9527-hash/Shine-audience-lab
```

- **五大受控工具 + 只读上下文**：`eval_opening_2s`（前 2 秒体检）· `xray_full_video`（逐秒 X 光与原始浮点切点预检）· `compare_ab`（正反换序 PK）· `query_account_ledger`（跨源去重只读查账）· `export_channel_context`（导出脱敏 `shine://channel-audience-context.md`）。
- **工程级安全边界**：`--allowed-root` 路径白名单（含真实操作系统联接点/符号链接越界拦截）；默认 `$0` 外部调用（实调须同时传 `allow_external_api=true` + `confirm_outbound=true`）；只读查账不写入 `24–25h` 正式账本。详见 [skills/shine-mcp/SKILL.md](skills/shine-mcp/SKILL.md)。

---

### 真实验证成绩单与透明边界（公开可校验）

> **不卖爆款玄学，也不藏翻车案例：** 我们把自己在实盘中**发前误判放行**的样本（`EP04`）连同真实留存曲线与事后校准对照，原封不动放进 [百席放映厅沙盘](https://shinefun.xyz/#theater-sandbox) 接受检验。

| 验证维度 | 公开实测结果（非承诺绝对准确率） | 样本边界与校验入口 |
| :--- | :--- | :--- |
| **同团队 44 组历史前 2 秒对决** | 默认 `gemini-4-hydrogen`：裸估 `21/44` → 框架 `31/44`；校准 `gemini-decision-1`：裸估 `35/44` → 框架 `39/44` | 源自同团队 13 条核心作品按实测差距事后筛选（历史基准，不代表跨账号泛化；汇总表与离线样例可运行 `verify_offline.py` 校验） |
| **本号双组实发真片公开回放** | 知识口播 `EP01 (成熟窗 26.8万播 · 2s 留存 66.48%)` vs `EP04 (T+5h11m 快照 1,306播 · 2s 留存 43.55%)`；情绪微剧场 `126万+播 (2s 留存 75.72%)` vs `2.0万播 (2s 留存 60.10%)` | [百席真值回放沙盘](https://shinefun.xyz/#theater-sandbox) 默认无剧透盲看，揭晓页明示各自采集窗、EP01 插值点与原发前误判（历史复盘，不保证未见账号） |
| **零依赖工程与离线回归套件** | 纯 Python 3.11+ 标准库（0 第三方包）、MCP 路径白名单 + `$0` 默认闸 + 35 项协议/安全/沙盘专项测试 | 本机运行 `verify_offline.py`（核验公开汇总表与离线样例，不重跑私有原片）+ `unittest discover -s tests` 离线复跑全部回归 |

<details>
<summary>展开查看：百席放映厅「一键揭晓后」真实抖音后台曲线对账截图（含剧透，建议先去上方沙盘盲看）</summary>

<p align="center">
  <a href="https://shinefun.xyz/#theater-sandbox">
    <img src="./examples/v22-theater-sandbox-zh.png" alt="Shine Audience Lab v2.2.0 百席放映厅揭晓态：真实抖音后台留存曲线、采集窗口与原发前误判对账" width="880" />
  </a>
</p>

</details>

[实机界面](#四模块实机界面) · [改镜单示例](#revision-card-1-3s) · [8.0 秒 X 光掉崖](#xray-drop-8-0s) · [四步闭环](#四步闭环怎么用) · [快速开始](#快速开始) · [四个入口](#四个入口分别帮你做什么) · [平台级集成](#从个人工作室到平台级集成) · [费用与隐私](#费用与隐私透明账) · [路线图](ROADMAP.md) · [更新日志](CHANGELOG.md)

---

## 四模块实机界面

<p align="center">
  <a href="https://shinefun.xyz/#theater-sandbox">
    <img src="./examples/v20-demo-loop.gif" alt="Shine Audience Lab v2.2.0 实机演示：10秒开头脚本沙盒 → 逐秒留存 X 光 8.0s 掉崖曲线 → 开头 PK → 1键复制改镜指令单" width="880" />
  </a>
</p>
<p align="center"><em>17 秒无声实机演示：10 秒浏览器沙盒只测开头脚本 → 本机逐秒 X 光点到 8.0s 掉崖红谷 → 开头 PK → 1 键复制 4 段式 AI 改镜指令。</em></p>

> **手头没片子也能 10 秒先试：** 还没装本机版？先去 **[shinefun.xyz](https://shinefun.xyz/#live-sandbox)** 免费粘一段 `0–5s` 开头脚本（沙盒只做开头文本体检，支持中英双语切换）。**完整视频逐秒 X 光要在本机跑：** 装好本机版后，顶部四大入口已严格按创作顺序统一为 **`脚本试映 → 开头 PK → 单条试映 → 我的观众`**，打开首页直接点「**免费看逐秒 X 光示例 →**」或「**免费看 5 种模拟反应 →**」，全程无需 API 密钥即可体验交互式掉崖秒点曲线与内置样片《山那边》。

<a id="revision-card-1-3s"></a>

### 改镜单示例：只改第 1.3 秒这一处

下面这张是仓库实机截图 [`examples/v15-single-revision.png`](./examples/v15-single-revision.png) 里的 **1.3 秒改镜单 / 改镜卡**。它来自「单条试映」对样片 **雨幕红衣情绪微剧场** 的前 2 秒检查（`00:00 – 00:02.0`），产出的是「只改这一处」的局部改镜指令。

<p align="center">
  <a href="./examples/v15-single-revision.png">
    <img src="./examples/v15-single-revision.png" alt="1.3 秒改镜单示例：雨幕红衣情绪微剧场前 2 秒，只改第 1.3 秒抬头近景反应" width="880" />
  </a>
</p>

截图里的「只改一处」原文是：

> 把第 1.3 秒从静态中景切到她微微抬头、眼神望向镜头外的近景反应，避免后半秒发呆。

同一张改镜卡的四段指令是：

- **MUST KEEP · 保住别改丢：** 保住灰蓝暗雨幕与微对比红衣人物的极简电影构图，不要换成色或加杂乱前景；保住细雨环境音与克制留白的自然听感，严禁叠加煽情旁白。
- **ONLY CHANGE · 只改这一处：** `[0–2s 单点改动]` 第 1.3 秒切到她微微抬头望向画外的近景微表情，制造明确动作推进；`[2–5s 续看改动]` 第 2.5 秒截到她画外脚步声与来人半个人入画剪影，兑现开头等待感。
- **DO NOT BREAK · 防返工红线：** 严格单变量局部修改；保持主角外貌、红衣质感与冷暖光线一致，不重绘已满意区域；`0–2` 秒禁止弹出说教文字金句或超过 1.5 秒的静态停顿。
- **VERIFY · 生成后验收：** 用视频 AI 重生成后，把「原版 vs 改版」放进 Shine「开头 PK（0–5s）」做正反换序对照，确认新版两轮胜出再发。

这张截图还展示了该样片的历史建模参考读数（预计 2 秒跳出率 `16.8%`，28 条旧片均值 `31.1%`，80% 参考区间 `7.3% – 26.2%`）。这些数字只属于这张示例截图里的历史内容建模画面，**独立于 24h 正式票**，不能当成当前网页准确率。

<a id="xray-drop-8-0s"></a>

### 留存 X 光掉崖示例：8.0 秒

这两条例子分开看。**1.3 秒改镜单**处理雨幕红衣样片开头里「后半秒发呆」的近景反应。**8.0 秒 X 光掉崖**来自另一条免费交互示例：前 5 秒钩子可以过关，中段切到静态战绩页后，续看意愿在第 8.0 秒跌破警戒线。

<p align="center">
  <a href="./examples/v20-jev-xray-studio.png">
    <img src="./examples/v20-jev-xray-studio.png" alt="8.0 秒留存 X 光掉崖示例：中段切静态战绩页导致 8.0s 断崖掉人" width="880" />
  </a>
</p>

这张 [`examples/v20-jev-xray-studio.png`](./examples/v20-jev-xray-studio.png) 来自本机「单条试映」的免费交互示例。10 秒浏览器沙盒只检查开头脚本；完整视频逐秒 X 光在本机运行。截图标题为「示例 · 中段切静态战绩页导致 8.0s 断崖掉人」：`2.0s` 入口意愿 `70.4 / 100`，全段均值 `64.4 / 100`，最弱秒点 `8.0s (39.3)`，掉崖红谷 `8.0s`。双脑联合把关写明「前段过关，但 8.0s 跌破 45 掉崖警戒线（建议精修 1 处）」；优先修改是压缩或替换该秒点前后的静态/拖沓画面，同时保住已经过关的前 5 秒钩子。意愿分（`0–100`）只作相对走势参考，不代表平台真实留存百分比。完整视频的逐秒 X 光在本机 `http://127.0.0.1:8800/` 运行。

| 1. 脚本试映（目标受众 vs 泛路人 + 防自嗨五问） | 2. 开头 PK（前 2 秒 / 前 5 秒正反换序 A/B） |
| :---: | :---: |
| [![脚本试映双视角裁判与防自嗨五问](./examples/v15-script-dual-lens.png)](./examples/v15-script-dual-lens.png) | [![开头 PK 前 2 秒与前 5 秒换序双窗 A/B](./examples/v15-opening-pk.png)](./examples/v15-opening-pk.png) |
| 开拍前同时用 **目标受众（痛点直击）** 与 **泛公域路人（去广告/防卖课）** 两套尺子审稿，逐项核验「Hook 5 秒防自嗨五问」。 | 免费并排回看 **前 2 秒 / 前 5 秒**，可选正反换序 PK；**v2.1 新增发前个人初选锁定**（`选 A / 选 B / 都不发 / 拿不准 / 跳过`，与模型载荷和 24h 账本严格隔离），并排展示「你的初选 vs AI 判断」分歧复看点与单版本实发诚实核对。 |

| 3. 单条试映：点曲线回看原片 + 逐秒 X 光 + AI 改镜单（`v2.1`） | 4. 我的观众：留人特征雷达 + 流量异动预警 |
| :---: | :---: |
| [![单条试映交互式逐秒 X 光曲线与双脑联合把关](./examples/v20-jev-xray-studio.png)](./examples/v20-jev-xray-studio.png) | [![我的观众因果回测、漂移警报与留人因子雷达](./examples/v15-causal-backtest.png)](./examples/v15-causal-backtest.png) |
| **v2.1 升级「点击逐秒 X 光曲线直跳本地原片」**（提前 `0.5s` 起播复看，**0 额外付费调用**，不破坏 2s/5s 切片上限），让你亲眼核实 AI 标出的风险秒点；同时免费档不足 5 条参考不再突出固定 `35%`，继续联动 **双脑联合把关** 与 0 额外费用 **AI 局部改镜指令卡**（[查看改镜卡截图](./examples/v15-single-revision.png)），直连 **LibTV、可灵、即梦、Veo、Sora**。 | 0 费用复盘旧片：第一屏直接用大白话标出本号 **最留人的 3 个画面特征 & 最容易划走的 3 个雷区** 与 **最近 5 条流量异动预警**；底层 4 种方法的客观对比表安静收进折叠抽屉 **`🔬 Lab Proof`**，不打扰日常改片。 |

---

## 四步闭环怎么用

<p align="center">
  <img src="./examples/v20-four-step-loop.png" alt="四步观众理解闭环：1. 脚本双视角筛稿与五问 → 2. 0-5s 开头 PK 与单条试映 → 3. 逐秒 X 光定位与 AI 改镜单（改镜后回第 2 步复验）→ 4. 24-25h 实测回流与复盘（规律反哺第 1 步）" width="880" />
</p>
<p align="center"><em>英文四步闭环图见 <a href="./examples/v20-four-step-loop-en.png">examples/v20-four-step-loop-en.png</a>，完整英文说明见 <a href="README.en.md">README.en.md</a>。</em></p>

1. **开拍前先筛稿** — 用「脚本试映」挡掉自嗨和广告味，省下白拍、白抽卡的时间和点数。
2. **剪完前 5 秒先试映** — 用「开头 PK」并排换序挑开头，或用「单条试映」看前 2 秒与 2–5 秒哪里容易划走；导了 5–100 条旧片还可打开 **历史旧片直接打分开关**，直接按新片内容区分打分并附带 **80% 参考波动区间**（小样本绝不装成“唯一准确数字”），且不混进 24h 正式考场。
3. **拍逐秒 X 光钉出掉崖秒点，只改坏镜头** — 在「单条试映」一键跑 **逐秒 X 光扫描** 与 **双脑联合把关**，再把诊断一键转成 **AI 局部改镜指令卡**（必须保留 / 只改这一处 / 禁止破坏 / 验收标准），交给 LibTV、可灵、即梦、Veo、Sora 定向修镜，改完回到第 2 步复验。
4. **发后 24–25 小时回填复盘** — 填入后台真实 2 秒跳出率（选填 5 秒完播率），一键 0 费用复盘本号最留人的 3 个画面特征与 3 个劝退雷区，反哺下一条创作。

---

## 快速开始

| 启动方式 | 适合谁 | 操作步骤 |
| :--- | :--- | :--- |
| **方式零：免 Key 百席真值沙盘 & 10 秒脚本沙盒** | 想先 10 秒看真实案例、不想装任何软件 | 打开 **[shinefun.xyz 百席真值沙盘](https://shinefun.xyz/#theater-sandbox)** 默认无剧透盲看（揭晓前统一遮罩 96 席与留存总数，仅展 4 席独立盲看实录），拖动 0–5 秒时间轴后再揭晓实发留存曲线并按曲线亮灭 100 席；或直达 **[10 秒脚本沙盒](https://shinefun.xyz/#live-sandbox)** 粘贴 `0–5s` 开头脚本做免费初筛（均 0 安装/0 API Key/0 上传）。完整视频逐秒 X 光在本机运行。 |
| **方式一：Windows 一键启动** | 想跑完整视频试映、不想碰命令行的创作者 | 装好 Python 3.11+ / FFmpeg 后，下载 [最新 Release ZIP](https://github.com/shine9527-hash/Shine-audience-lab/releases/latest) 解压 → 双击根目录 **`启动新版.cmd`**（保持黑框不关，如已在后台运行会自动直接开网页），浏览器自动打开 [http://127.0.0.1:8800/](http://127.0.0.1:8800/)；后台模式可双击 **`停止服务.cmd`** 停服。 |
| **方式二：3 行命令启动** | macOS / Linux / 习惯终端的用户 | `git clone https://github.com/shine9527-hash/Shine-audience-lab.git`<br>`cd Shine-audience-lab`<br>`python3 -B -X utf8 room.py --port 8800 --db shine-local.sqlite` |
| **方式三：本地 MCP Server（`v2.2.0` 新增 · 一行接入 Agent）** | 使用 Claude Code / Cursor / Codex / Antigravity 的创作者与开发者 | 纯标准库零依赖 stdio 服务：`python3 -B -X utf8 mcp_server.py --print-config --allowed-root /path/to/videos`（指南见 [skills/shine-mcp/SKILL.md](skills/shine-mcp/SKILL.md)）。暴露 `eval_opening_2s` / `xray_full_video` / `compare_ab` / `query_account_ledger` / `export_channel_context` 与只读 `channel-audience-context.md`，强制路径白名单与 `$0` 默认安全闸。 |
| **方式四：Agent 原生有声闭环 + 命令行逐秒 X 光（`v1.8–v2.0`）** | 已在使用多模态 Coding Agent（Antigravity Gemini / Claude Code / Codex）的创作者 | 用 `agent_bridge.py`（[skills/agent-native-loop/SKILL.md](skills/agent-native-loop/SKILL.md)）完成 **慢脑**（0 额外 REST API 费的原生有声 `<2s / <5s` 试映、换序 PK、改镜单与 `agent_native_sealed` 独立 24h 回流）+ 可选 **快脑**（纯标准库 `xray-jev` 逐秒留存 X 光扫描与 `dual-brain` 双脑把关）。 |

> **本机完整版前置要求：** Python 3.11+、FFmpeg 和 FFprobe（纯 Python 标准库，免 `pip install`）。**费用与 Key 透明账：** 浏览器脚本沙盒、本机回看、防自嗨初筛、旧片复盘雷达和 AI 改镜指令卡**完全免费**；按需直连豆包 / Gemini 做 AI 试映单条约几分钱，每次外发前**必先弹窗预览发送内容并由你点确认，绝不暗中扣费**。密钥与启动细节见 [AI_SETUP.md](AI_SETUP.md)。

<details>
<summary>方式五：交给本机 AI 助手自动安装并带你上手（点击展开复制一段话）</summary>

> ⚠️ **注意：** 需要能操作本机文件的桌面助手（如 **豆包办公 / WorkBuddy / 千问办公 / Claude Code / Cursor**）；普通网页版聊天机器人无法操作你的本地电脑。

```text
请帮我下载/安装并启动 Shine-audience-lab（https://github.com/shine9527-hash/Shine-audience-lab），在本机建立属于我的「观众实验室」（如果我当前文件夹已解压好，直接在这里启动即可）。
1. 先读仓库里的 AI_SETUP.md，检查 Python 3.11+、ffmpeg 和 ffprobe；缺依赖先告诉我怎么装，不要上传我的视频，也不要读取或索要我的 API 密钥。
2. **必须使用脱离父进程的常驻模式**在本机 127.0.0.1 的空闲端口 8800 启动 room.py：`python -B -X utf8 room.py --port 8800 --db shine-local.sqlite --detach`（严禁挂在会随对话结束被回收的临时子终端里，否则用户网页会提示“本机连接中断”！）。确认页面能打开后把可点击的本机网址发给我，并提醒我以后重开直接双击 `启动新版.cmd`（保持黑框不关）、停止后台双击 `停止服务.cmd`；不要替我选作品，也不要私自调用付费模型。
3. 启动完成后，结合界面里的四个入口，用大白话教我怎么长期用好它：
   - 【脚本试映】开机前如何做 0–2s + 2–5s 体检、「Hook 5 秒防自嗨五问」和目标受众 vs 泛路人双视角 PK；
   - 【开头 PK】如何免费并排回看前 2 秒 / 前 5 秒，并按需跑正反换序 PK 挑出更留人的版本；
   - 【单条试映】如何先点「免费看逐秒 X 光示例」体验掉崖秒点曲线、按需对本地视频拍「逐秒 X 光扫描」并联动双脑把关、看前 2 秒体检与 2–5 秒续看诊断、打开「历史旧片直接打分开关」，以及一键复制 AI 局部改镜指令给 LibTV / 可灵 / 即梦 / Veo / Sora；
   - 【我的观众】如何导入 5 条有好有差的旧片，跑 0 费用的旧片复盘、查看最近 5 条流量异动预警和本号最留人/最劝退的 3 个特征，并在发片满 24–25 小时后回来填真实数据。
```

</details>

---

## 四个入口分别帮你做什么

| 入口 | 完全免费（0 API 请求） | 可选直连 AI（每次弹窗确认后才发） | 诚实边界 |
| :--- | :--- | :--- | :--- |
| **1. 脚本试映** | **[shinefun.xyz 中英双语 10 秒零安装浏览器沙盒](https://shinefun.xyz/#live-sandbox)**（免安装/免 Key/不上传；只检查 `0–5s` 开头脚本）+ 本机 4 格基础体检（前 2 秒 / 2–5 秒节奏 + 红黄蓝合规护栏 + 一键复制双视角提示词）。完整视频逐秒 X 光在本机「单条试映」运行。 | 单稿 1 次或双稿换序 PK 最多 2 次：4 维 10 分停看参考分、防自嗨五问、目标受众 vs 泛路人分歧选稿建议与可拍改写。 | 开机前顾问，不预测爆款概率，不写入成片 24h 账本。 |
| **2. 开头 PK** | 并排回看 **前 2 秒 / 前 5 秒**，标出停看区与续看区。 | 正反换序最多 2 次：2 秒官方声画 PK（Gemini）或 0–5 秒双窗 PK（豆包 / Gemini 均可用），查防卖课警报与 2–5 秒兑现。 | 两轮冲突或差距过小自动弃权；5 秒报告不混入 2 秒官方账本。 |
| **3. 单条试映 · 逐秒 X 光与改镜** | 本机参考水位 + **逐秒 X 光免费交互示例** + 一键生成 **AI 局部改镜指令卡**（必须保留 / 只改这一处 / 禁止破坏 / 验收标准）。 | 网页端一键 **逐秒 X 光扫描**（前 5 秒约 `$0.0008` 不到 1 分钱 / 全片约 `$0.0019` 约 1 分钱，联动 **快慢双脑联合把关**）+ 最多 1 次前 2 秒体检（豆包 6 帧 / Gemini 原生声画）+ 可选 2–5 秒续看诊断；支持 **历史旧片直接打分开关**（附 **80% 参考波动区间**）。 | 逐秒 X 光为按秒切段盲看的相对续看意愿参考（非平台真实留存率保证），与导入旧片均严守隔离边界，绝不污染 24–25h 正式考场账本。 |
| **4. 我的观众** | 导入 5+ 条有好有差的旧片、好坏首帧并排对照、2→5 秒续看跟踪、**0 费用复盘旧片（大白话 Top-3 最留人特征 & 3 雷区前置 + 最近 5 条流量异动预警 + 折叠 `🔬 Lab Proof` 客观对比抽屉）**、免 Key 复制给豆包办公分析。 | 导入旧片每条最多 1 次（单批上限 12 条），或单次确认 AI 拆解脱敏文字摘录。 | 留人特征仅作历史相关性改片假设、非因果证明；纯视觉队列严禁编造听觉；超过 25 小时仅作迟录档案。 |

详细边界说明见 [CAPABILITY_MATRIX.md](CAPABILITY_MATRIX.md) · 方法论见 [docs/method.md](docs/method.md)

---

## 从个人工作室到平台级集成

本仓库的核心评分、正反换序 PK、局部改镜指令组装与按时间回测校准全部基于纯 Python 标准库且与本地网页解耦，可直接嵌入上游 AI 视频创作平台（如 **LibTV、可灵、即梦** 等）：

- **消除本地门槛**：原生接入平台后，创作者无需配置本机 Python / FFmpeg，也不必手动抄录 24 小时后台数据。
- **终结盲目抽卡耗点数**：在生成时间轴内直接运行 0–5 秒换序 PK 与「必须保留 / 只改这一处 / 禁止破坏 / 验收标准」局部改镜指令，修掉劝退瑕疵而不洗掉好镜头。
- **打通真实留存飞轮**：将平台侧发布数据直接回流至客观回测校准，让零散的 AI 生成升级为基于本号真实数据持续校准的闭环。
- **沉淀平台级留存与续费护城河**：帮创作者用更少点数拿到高留存开头，把 AI 视频工具从“一次性抽卡玩具”变成日常高频生产基础设施。

---

## 费用与隐私透明账

- **默认本机离线免费**：参考回看、旧片复盘雷达、流量异动预警与 AI 局部改镜指令卡均在本机 SQLite（`shine-local.sqlite`）运行，**0 额外云端请求**。
- **逐次预览确认、绝不传完整原片**：可选 AI 试映仅在你确认后，将严格裁剪的前 2 秒 / 前 5 秒片段或 6 帧 / 10 帧拼图发给你选定的模型商（豆包或 Gemini）；完整视频永远不会上传到任何作者服务器。
- **密钥安全**：Gemini（`GEMINI_API_KEY`）与豆包（`ARK_API_KEY`）各自独立配置，也支持网页临时密钥；切勿在聊天、截图或 Issue 中粘贴密钥，勿在公用电脑导入私密素材。
- **纯视觉不编造声音**：豆包档仅看关键帧拼图，严禁编造听觉评价；纯视觉/无声队列在旧片复盘时自动屏蔽全部音频维度。

---

<details>
<summary>开发者与 API / 算法参数参考（含 history_trained 与本地因果回放接口）</summary>

- **纯标准库架构**：Python 3.11+ 标准库 + FFmpeg / FFprobe，服务默认绑定 `127.0.0.1:8800`，状态落盘本机 `shine-local.sqlite`（切勿暴露公网）。
- **显式双语义模式（`POST /personal/flagship/preview`）**：
  - 接口顶层显式返回 `prediction_profile`（`official_strict` | `history_trained`）、`counts_toward_official_prepublish`、`prediction_mode`（`cold_start_content_only` | `base_only` | `content_adjusted` | `history_trained_content`）与 `prediction_mode_note`。
  - **`official_strict`（默认）**：严格守住 `[24.0, 25.0]` 小时正式发布前票防作弊语义；当仅有导入旧片而无成熟 24h 结算票时，正式主线守住 `Fixed-Share` 基线（`prediction_mode="base_only"`，`content_adjustment_status="disabled_no_matured_errors"`），界面自动展开 0 额外费用的 `shadow_challenger.predicted_pct`。
  - **`history_trained`（独立选开）**：专为已导入 `5–100+` 条同配置旧片、希望直接按新片 18 维内容特征区分预测的创作者设计（`counts_toward_official_prepublish=false`，绝不污染正式 24h 账本）。可在页面勾选或在 `base_only` 结果页一键 0 费用切换，亦可通过 URL 编码 `X-Fields` 请求头显式传入：
    `X-Fields: ext=mp4&tier=tier2_multimodal&track=talk&prediction_profile=history_trained`
    内置近 5 条 `Fixed-Share` 漂移护栏（`account_mean_drift_guarded`）、**严格因果前向 80% 保形不确定性区间（`history_trained_interval_80`）**（在小样本场景下与点估计并排展示参考带宽，避免单点过度自信）、已缓存 18 维特征 0 额外云端请求复用，以及 `tier1_local` 守卫（非多模态档位绝不伪造内容建模修正）。
- **本地严格因果回测、创作者优先雷达与 `🔬 Lab Proof` 抽屉（`POST /personal/loop/backtest`、`run_causal_backtest_stdlib`）**：
  - 主视图优先呈现带大白话影响说明的标准化 18 维 Ridge Top-3 助推/风险因子与 Fixed-Share 近 5 条漂移警报，并将 4 种方法（`account_mean`、`fixed_share`、`joint_ridge`、`joint_ridge_on_mean`）的严格按发布时间滚动前向消融表（`MAE / ±5pp / Pairwise`）收纳进折叠抽屉 **`🔬 Lab Proof`**，纯视觉/无声队列严格剔除音频维度，全程 0 云端请求。
- **四入口信息架构统一**：`room.html` 顶栏、四步闭环、[shinefun.xyz 官网展厅](https://shinefun.xyz/) 与 README 严格统一为创作时序 `脚本试映 → 开头 PK → 单条试映 → 我的观众`。
- **确定性局部改镜指令（`build_shot_revision_brief_stdlib`）**：
  - 本机将 `0–2s`、`2–5s` 与脚本试映结构化输出拼装为四段式 Prompt（`MUST KEEP / ONLY CHANGE / DO NOT BREAK / VERIFY`），0 额外云端请求。
- **Agent 技能与离线校验**：
  - 技能文件：[`skills/shine-mcp/SKILL.md`](skills/shine-mcp/SKILL.md) · [`skills/script-precheck/SKILL.md`](skills/script-precheck/SKILL.md) · [`skills/opening-2s/SKILL.md`](skills/opening-2s/SKILL.md)
  - 校验命令：
    ```bash
    python -B -S -X utf8 skills/opening-2s/scripts/verify_offline.py
    python -B -X utf8 -m unittest discover -s tests -v
    ```

</details>

---

<a id="join"></a>

## 开源共创计划

招募 10 位创作者免费共建专属「赛道观众 Lab」。欢迎投稿至 **[ts2011nirvana@gmail.com](mailto:ts2011nirvana@gmail.com)**。来信请先介绍你的内容类型、大约有多少条连续作品、以及后台是否有 2 秒跳出率数据。请先不要直接发送原片、API 密钥或未脱敏后台截图。

---

<details>
<summary>历史研究记录（请连同限制一起看）</summary>

以下数字来自原 README 的研究说明，属于历史回放，不保证适合你的账号。

**开头 PK 历史。** 在 7 组历史作品的 27 对开头中，必须二选一时选对 **21 对**。其中正反顺序判断一致的有 14 对，选对 **12 对**。两次判断不一致的 13 对没有计入这个子集。研究混用了 11 对原生视频和 16 对画面加独立音频。若将同一批旧票交给 v1.0 当前的拒选规则，系统会给 12 对推荐，其中 10 对正确，另 15 对交给创作者判断。这里只重算了旧票，未用新版重新调用模型。

**为什么要用本号的历史？** 同一个探店账号的 15 对旧作，通用方案选对 7 对，加入本号专属留人规律的方案选对 12 对，另一套结合规律与 4 条旧片的方案也选对 12 对。另一个题材变化的账号从 4/4 降到 1/4。这些方案配置有差别，均要求每对必选。换题材建议新开分组，v1.0 的开头 PK 不会自动重发旧片。

**`v1.1` 已上线（全部 0 额外 API 费用）。** 冷启动联合回归旁路复用同一次多模态返回。在单个探店账号的 97 条筛选作品按时间历史回放上（假设每条发布满 25 小时后可用、模拟入账，该样本已用于研究选法）：使用全部可见旧片，末 30 条账号参考误差为 `9.00` 个百分点，研究对照为 `7.39` 个百分点（可见均值 `9.25` 点）；合计 49 条由 `7.80` 降至 `6.40` 点（可见均值 `7.63` 点）。默认作为折叠研究对照，新账号效果仍待验证。

**本地探店赛道专项研究（暂未默认上线）。** 同一 97 条筛选样本（同期原表 150 条中未含 27 条低播放、3 条缺片及另一批 23 条；末 30 条横跨原表 53 条；按时间历史回放，不等于独立连续新片盲测）。原声裸估末 30 条 `9.39` 点，可见均值 `9.25` 点。
- **完整研究对照（R117）**：末 30 条 2 秒误差 **`4.93` 点**、5 秒 **`3.49` 点**（49 条 2 秒 **`4.47`** / 5 秒 **`3.16`**）。
- **探索版本（R118）**：末 30 条 2 秒误差 **`4.67` 点**、5 秒 **`3.38` 点**（49 条 2 秒 **`4.48`** / 5 秒 **`3.20`**）；两个版本 2 秒同刻排序均为 **`13/15`**（5 秒 `12/15`）。
- **双动机模拟分歧（R154）**：69 条具象对象开头中，**`42/69` 条**呈现实用消费 vs 路人围观的期待分化（模拟视角分歧，非真人动机标签；反馈结构已进入 `v1.1`，数值偏置未接入默认打分）。

上述专项涉及多轮分窗读法与更高调用预算，需在更多探店账号的全新连续作品上完成跨号验证，因此暂不替代默认单次请求流程。本地探店博主如需内测，可联系 [ts2011nirvana@gmail.com](mailto:ts2011nirvana@gmail.com)，来信注明探店品类、作品量及后台是否有 2 秒跳出率。请勿直接发送原片、密钥或未脱敏后台截图。

<details>
<summary>展开看单条试映的历史研究数据与限制</summary>

在 7 组共 55 条历史作品上，先算每组的 2 秒跳出率平均绝对误差，再对七组等权平均。单位为百分点，越低越好。

| 历史回放方案 | 平均误差 |
|---|---:|
| 模型直接估计 | 13.77 |
| 同账号历史均值 | 7.12 |
| 研究用分组本地方法 | 6.33 |
| 有声多模态研究方案 | 5.82 |
| 多模态融合研究方案 | 5.63 |

最后一行有 25/55 条误差在 3 个百分点内。部分组缺精确发布时间，按历史顺序回放，样本用于多轮研究。各行均为研究记录，不能按此表比较网页上三个按钮的效果。当前本机模式只用匹配的历史水平，不足 5 条显示固定起点。豆包模式看 6 帧画面，不接收原声。多视频同场仍在研究。

在项目根目录执行 `python -B -S -X utf8 skills/opening-2s/scripts/verify_offline.py` 可校验包内历史表和离线样例。此命令不会重跑私有作品和上述多模态实验。

</details>

</details>

<details>
<summary>经典离线版与早期实验档案入口（仅老用户或开发者对照使用）</summary>

新版默认首页请按上面的 `启动新版.cmd` 或 `room.py --port 8800` 使用。旧片库回测与新版导入参考分别保存，历史分数不代表新版线上准确率。

- 仅想体验静态离线页：在 Chrome / Edge 直接打开 `room.html`（内置示例脚本，本地粗估上限 96 MiB）。演示反应为预写脚本，浏览器对自己片子的估计是近似值。
- 早期个人放映厅说明与回放脚本：见 [personal/README.md](personal/README.md)。
- 技术与安全规范文档：[AI_SETUP.md](AI_SETUP.md) · [CAPABILITY_MATRIX.md](CAPABILITY_MATRIX.md) · [docs/method.md](docs/method.md)。
- 英文完整说明：[README.en.md](README.en.md)。旧链接仍可打开 [README.zh-CN.md](README.zh-CN.md)，内容与本页同步。

![内置样片的两帧画面与五种预写反应](examples/screen.png)

</details>

<details>
<summary>开发者复核 · 早期版本的自动校验表</summary>

以下保留的是早期开发集数据，不能用来给当前网页效果背书。离线验证会逐块检查这些表格与仓内数据是否一致。

#### 18 条历史作品的单条回放

<!-- BEGIN_GEN:MAIN_ZH -->
| 模型（精确型号） | 推理档位 / 温度 | 实际模态（可听？） | 裸 MAE / ρ | 同收缩裸 MAE | 历史两位首测 / 重测 MAE | **一位正式票首测 / 重测 MAE** | 相对最强无历史基线 95% 区间（pp） | 核心 13 条 / 跨题材 5 条 | 后 8 条 vs 前 5 均值 (`4.805`)（1 位票 / 胜-负-平） | 成功 / 首测中位耗时 | 按提交门槛 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `doubao-seed-2-2-turbo-261215` | `high`（基准档；网页默认 `low`） / `0.1` | 6 帧+探针（否） | `5.735` / `+0.177` | `4.787` | `4.337` / `4.428` | **`4.3372`** / `4.4294` | `同收缩裸`: `[-0.635, +1.588]` | `3.801` / `5.732` | `3.671`（`5-3-0`） | `54/54` / `88.01s` | 10/10（通过） |
| `gemini-4-hydrogen` | 默认 `high` / `无` | 视频+原声+6 帧（**是**） | `7.048` / `-0.139` | `5.623` | `4.556` / `4.501` | **`4.5550`** / `4.4939` | `常数 35`: `[-0.909, +1.844]` | `4.217` / `5.438` | `3.836`（`4-4-0`） | `54/54` / `26.58s` | 10/10（通过） |
| `gemini-4-neon` | 默认 `high` / `无` | 视频+原声+6 帧（**是**） | `8.011` / `-0.177` | `5.933` | `4.746` / `4.713` | **`4.7606`** / `4.7161` | `常数 35`: `[-0.999, +1.584]` | `4.241` / `6.060` | `3.761`（`4-4-0`） | `54/54` / `61.59s` | 9/10（未过） |
| `deepseek-flash` | 默认 / `0.1` | 6 帧+探针（否） | `10.422` / `+0.126` | `5.471` | `4.997` / `4.568` | **`4.9972`** / `4.5661` | `常数 35`: `[-1.262, +1.345]` | `4.594` / `6.044` | `4.186`（`3-5-0`） | `52/54` / `25.83s` | 6/10（未过） |
| `gemini-decision-1` | `v1beta`（0 输出 token，13 题） / `无` | 视频+原声+6 帧（**是**） | `11.639` / `+0.418` | `5.748` | `4.029` / `4.030` | **`4.0283`** / `4.0339` | `常数 35`: `[-0.137, +2.071]` | `3.527` / `5.336` | `3.601`（`6-2-0`） | `36/36 (fw); 18/18 (bare*)` / `2.01s` | 10/10（通过） |
<!-- END_GEN:MAIN_ZH -->

#### 历史数据的来源和配置

<!-- BEGIN_GEN:PROVENANCE_ZH -->
- **无历史确定性基线（同 `18` 条 = `13` 核心 + `5` 跨题材，其中 `6` 条真值落在 `30%–40%` 之外）**：固定常数 `35.0%` MAE `5.034`（核心 13 条 `4.645`，Spearman 秩相关为 `null`，因常数无秩方差）；本机声画 `local-v1` 未收缩 `5.402`（同收缩 `5.153`）；核心 13 条给定顺序后 8 条的最近 5 条均值（先留两位）`4.805`。
- 基准日志代码树摘要前缀（仅顶层 `scripts/*.py`）：`f2a8820a81e61166ae14`；本发布包 `scripts/*.py` 摘要前缀：`a2131f707b0400ef0fed`（不等于发布 ZIP 哈希；4 条生成式路线 142/142 条成功框架记录的静态提示词摘要与包内重建完全一致）。
- `v0.8.5` `gemini-decision-1` 13 题成品摘要（同对象两种 JSON 序列化）：紧凑分隔符（`_canonical_sha256`，票据主字段）`9bb7989571529314`；默认分隔符（`json.dumps(sort_keys=True, ensure_ascii=False)`，基准日志字段）`52b11f2240a00abc`。
<!-- END_GEN:PROVENANCE_ZH -->

#### 历史选片实验

<!-- BEGIN_GEN:V085_EXPERIMENTS_ZH -->
| 研究模块 | 验证方式与样本 | 结果（含盲对照 / 直接排序对照） | 边界与状态 |
| :--- | :--- | :--- | :--- |
| **双标尺两两相对定位**（归档研究 · `v0.8.6` 已暂停联网混分） | 两组互斥 `(低, 高)` 标尺，各留 2 条在余下 11 条核心片测试（旧调用新公式回放，成品两步舍入 1 位票；两组重叠 9 条） | 组 A：`2.955` vs 无标尺 `3.195` vs 盲中点 `3.242`（纯映射 `2.865`）；组 B：`3.144` vs 无标尺 `3.165` vs 盲中点 `3.176`（纯映射 `3.331`） | 排序相关均下降（A `0.682→0.591`、B `0.655→0.473`）；前视标尺 A `4/11`、B `10/11`；换序 `6` 条未舍入纯映射 MAD `0.801` 点（高先减低先均值 `+0.74` 点；成品 1 位融合票 MAD `0.433` 点）。**`v0.8.6` 仅保留本地人眼对照** |
| **AB/BA 双向换位赛马**（`compare-ab`，影子诊断） | 核心 13 条差值至少 5 点按间距分层抽 `15` 对 × 2 序 = `30/30` 成功（涉 `12` 条作品） | 直接按 D3 1 位主票排序：**`13/15`**（同 8 对亦 **`8/8`**）；双序强制选：`12/15`；同向且平均优势至少 `0.10`：`8/8`（覆盖 `53.3%`，涉 `8` 条；弃权 `7` 对：反向 `5`、优势不足 `2`） | 位置项均值 `-0.079`、MAD `0.097`；交换播放顺序做复核，两次指向相反或平均优势不足就弃权；仅作影子诊断，绝不改写正式票 |
<!-- END_GEN:V085_EXPERIMENTS_ZH -->

#### 早期研究对照

<!-- BEGIN_GEN:RESEARCH_ZH -->
| 研究实验（非成品主榜） | 题目与摘要（研究 vs 成品） | 裸 MAE / ρ | 同收缩裸 MAE | 历史两位首测 / 重测 MAE | 一位票回放首测 / 重测 MAE | vs 同收缩裸 95% 区间（两位） | vs 常数 35 95% 区间 | 核心 13 条（原分 / 收缩） | 成功 / 中位耗时 | 按提交门槛（研究 13 题） |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `gemini-decision-1`（`v1beta`，0 输出 token，v0.8.3 归档） | 研究 `13` 题（`f01a4250a747f0fa`）；旧成品 `10` 题（`f53db31785749c4c`，v0.8.5 已由主榜 13 题取代） | `11.639` / `+0.418` | `5.748` | `4.244` / `4.216` | `4.2394` / `4.2128` | `[+0.347, +2.717]` | `[-0.260, +1.772]` | `3.692` / `3.865` | `70/72` / `8.53s` | 10/10（仅 13 题归档研究） |
<!-- END_GEN:RESEARCH_ZH -->

#### 按实测差距筛选的历史排序

<!-- BEGIN_GEN:PAIRWISE_ZH -->
| 线路 | 归属 | 同一批可比对数 / 44 | 缺失对数 | 框架 对 / 错 / 平 | 同日裸估 对 / 错 / 平 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `doubao-2.2-turbo (high)` | 成品主榜（基准档） | `44` / `44` | `0` | `31` / `10` / `3` | `20` / `21` / `3` |
| `gemini-4-hydrogen` | 成品主榜（默认） | `44` / `44` | `0` | `31` / `12` / `1` | `21` / `20` / `3` |
| `gemini-4-neon` | 成品兼容 | `44` / `44` | `0` | `32` / `10` / `2` | `24` / `17` / `3` |
| `deepseek-flash` | 成品兼容 | `37` / `44` | `7` | `22` / `12` / `3` | `20` / `15` / `2` |
| `gemini-decision-1 (v0.8.5 13q)` | 成品主榜（校准打分） | `44` / `44` | `0` | `39` / `5` / `0` | `35` / `9` / `0` |
| `gemini-decision-1 (13q 研究)` | 历史研究（非成品榜） | `44` / `44` | `0` | `38` / `6` / `0` | `35` / `9` / `0` |
<!-- END_GEN:PAIRWISE_ZH -->

#### 按发布顺序回放

<!-- BEGIN_GEN:LOOP_CHRONO_ZH -->
| 线路 | 归属 | 评估条数（核心 13 条自第 4 条起） | 门控实际开启次数 | 关校准 MAE（1 位票） | 开校准 MAE（1 位票） | 差值 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `doubao-2.2-turbo (high)` | 成品主榜（基准档） | `10` | `0` | `3.623` | `3.623` | `+0.000` |
| `gemini-4-hydrogen` | 成品主榜（默认） | `10` | `0` | `4.195` | `4.195` | `+0.000` |
| `gemini-4-neon` | 成品兼容 | `10` | `0` | `4.015` | `4.015` | `+0.000` |
| `deepseek-flash` | 成品兼容 | `10` | `0` | `4.575` | `4.575` | `+0.000` |
| `gemini-decision-1 (v0.8.5 13q)` | 成品主榜（校准打分） | `10` | `0` | `3.327` | `3.327` | `+0.000` |
| `gemini-decision-1 (13q 研究)` | 历史研究（非成品榜） | `10` | `0` | `3.717` | `3.717` | `+0.000` |
| **合计** | 6 路 | **`60`** | **`0`** | — | — | — |
<!-- END_GEN:LOOP_CHRONO_ZH -->

#### 人为改变标签的压力测试

<!-- BEGIN_GEN:LOOP_SHIFT_ZH -->
| 人为平移标签量（非真实新/老号） | `doubao_high`（关 → 门控） | `gemini-4-hydrogen`（关 → 门控） | `gemini-4-neon`（关 → 门控） | `deepseek-flash`（关 → 门控） | `decision-13q` 研究（关 → 门控） |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **`+0 pp`（零平移）** | `3.839` → `3.906`（`+0.067`） | `4.249` → `4.395`（`+0.146`） | `4.196` → `4.289`（`+0.093`） | `4.564` → `4.666`（`+0.102`） | `3.857` → `4.063`（`+0.206`） |
| `+6 pp`（人为上移） | `5.948` → `4.622`（`-1.326`） | `6.680` → `4.772`（`-1.908`） | `6.407` → `4.849`（`-1.558`） | `6.502` → `5.280`（`-1.222`） | `4.913` → `4.158`（`-0.755`） |
| `+15 pp`（人为大幅上移） | `14.286` → `5.343`（`-8.943`） | `15.350` → `5.496`（`-9.854`） | `14.902` → `5.363`（`-9.539`） | `14.973` → `5.815`（`-9.158`） | `12.790` → `4.942`（`-7.848`） |
| `-12 pp`（人为大幅下移） | `12.645` → `4.658`（`-7.987`） | `11.770` → `5.171`（`-6.599`） | `11.935` → `5.128`（`-6.807`） | `11.747` → `5.097`（`-6.650`） | `14.430` → `4.831`（`-9.599`） |
<!-- END_GEN:LOOP_SHIFT_ZH -->

#### English generated tables (offline verification)

These English tables are the same early development-set records as above. They do not certify current web-app accuracy.

<!-- BEGIN_GEN:MAIN_EN -->
| Model | Effort / Temp | Modality (audio?) | Bare MAE / ρ | Shrunk Bare | 2dp Log 1st / Retest | **1dp Ticket 1st / Retest** | 95% CI vs Strongest Base (pp) | Core 13 / Cross 5 | Last-8 vs `4.805` (1dp / W-L-T) | OK / 1st Med Lat | Submitted Gate |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `doubao-seed-2-2-turbo-261215` | `high` (bench; UI default `low`) / `0.1` | 6f+probe (no) | `5.735` / `+0.177` | `4.787` | `4.337` / `4.428` | **`4.3372`** / `4.4294` | `shrunk bare`: `[-0.635, +1.588]` | `3.801` / `5.732` | `3.671` (`5-3-0`) | `54/54` / `88.01s` | 10/10 (pass) |
| `gemini-4-hydrogen` | default `high` / `none` | video+audio+6f (**yes**) | `7.048` / `-0.139` | `5.623` | `4.556` / `4.501` | **`4.5550`** / `4.4939` | `const 35`: `[-0.909, +1.844]` | `4.217` / `5.438` | `3.836` (`4-4-0`) | `54/54` / `26.58s` | 10/10 (pass) |
| `gemini-4-neon` | default `high` / `none` | video+audio+6f (**yes**) | `8.011` / `-0.177` | `5.933` | `4.746` / `4.713` | **`4.7606`** / `4.7161` | `const 35`: `[-0.999, +1.584]` | `4.241` / `6.060` | `3.761` (`4-4-0`) | `54/54` / `61.59s` | 9/10 (fail) |
| `deepseek-flash` | default / `0.1` | 6f+probe (no) | `10.422` / `+0.126` | `5.471` | `4.997` / `4.568` | **`4.9972`** / `4.5661` | `const 35`: `[-1.262, +1.345]` | `4.594` / `6.044` | `4.186` (`3-5-0`) | `52/54` / `25.83s` | 6/10 (fail) |
| `gemini-decision-1` | `v1beta` (0 out tok, 13q) / `none` | video+audio+6f (**yes**) | `11.639` / `+0.418` | `5.748` | `4.029` / `4.030` | **`4.0283`** / `4.0339` | `const 35`: `[-0.137, +2.071]` | `3.527` / `5.336` | `3.601` (`6-2-0`) | `36/36 (fw); 18/18 (bare*)` / `2.01s` | 10/10 (pass) |
<!-- END_GEN:MAIN_EN -->

All 5 shipped lanes had lower 2dp first-run MAE than their bare, shrunk-bare, `local-v1`, and constant-35 baselines, yet all 95% paired bootstrap CIs (20,000 draws, seed `34018`) vs each lane's strongest no-history baseline cross zero (`n = 18`). For `gemini-decision-1` (`v0.8.5` 13q), the 95% CI vs shrunk bare is `[+0.436, +3.077]` and vs core last-8 recent-5 (`4.805`) is `[+0.411, +1.996]`. Doubao in the table uses benchmark tier `high` (UI defaults to `low`). DeepSeek had 2 parse rejections.

<!-- BEGIN_GEN:RESEARCH_EN -->
| Research Run (Not Shipped Rank) | Questions Digest (Research vs Shipped) | Bare / Shrunk Bare | 2dp Log 1st / Retest | 1dp Ticket 1st / Retest | 95% CI vs Shrunk Bare (2dp) | 95% CI vs Const 35 | Core 13 (raw / shrunk) | OK / Med Lat | Submitted Gate |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `gemini-decision-1` (`v1beta`, 0 out tok) | Research `13q` (`f01a4250a747f0fa`); prior v0.8.3–0.8.4 shipped `10q` (`f53db31785749c4c`, superseded by `13q` in v0.8.5) | `11.639` / `5.748` | `4.244` / `4.216` | `4.2394` / `4.2128` | `[+0.347, +2.717]` | `[-0.260, +1.772]` | `3.692` / `3.865` | `70/72` / `8.53s` | 10/10 (13q research only) |
<!-- END_GEN:RESEARCH_EN -->

<!-- BEGIN_GEN:PAIRWISE_EN -->
| Lane | Group | Comparable / 44 | Missing | Framework W / L / T | Same-Day Bare W / L / T |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `doubao-2.2-turbo (high)` | Shipped (bench tier) | `44` / `44` | `0` | `31` / `10` / `3` | `20` / `21` / `3` |
| `gemini-4-hydrogen` | Shipped (default) | `44` / `44` | `0` | `31` / `12` / `1` | `21` / `20` / `3` |
| `gemini-4-neon` | Shipped (compat) | `44` / `44` | `0` | `32` / `10` / `2` | `24` / `17` / `3` |
| `deepseek-flash` | Shipped (compat) | `37` / `44` | `7` | `22` / `12` / `3` | `20` / `15` / `2` |
| `gemini-decision-1 (v0.8.5 13q)` | Shipped (calibrated scorer) | `44` / `44` | `0` | `39` / `5` / `0` | `35` / `9` / `0` |
| `gemini-decision-1 (13q 研究)` | Research (not shipped) | `44` / `44` | `0` | `38` / `6` / `0` | `35` / `9` / `0` |
<!-- END_GEN:PAIRWISE_EN -->

Ties and missing pairs stay in the denominator. Pairs share 13 clips and were selected post-hoc by ground-truth gap.

<!-- BEGIN_GEN:LOOP_CHRONO_EN -->
| Lane | Group | Trials (core 13, t ≥ 4) | Gates Opened | Cal OFF MAE (1dp) | Cal ON MAE (1dp) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `doubao-2.2-turbo (high)` | Shipped (bench tier) | `10` | `0` | `3.623` | `3.623` |
| `gemini-4-hydrogen` | Shipped (default) | `10` | `0` | `4.195` | `4.195` |
| `gemini-4-neon` | Shipped (compat) | `10` | `0` | `4.015` | `4.015` |
| `deepseek-flash` | Shipped (compat) | `10` | `0` | `4.575` | `4.575` |
| `gemini-decision-1 (v0.8.5 13q)` | Shipped (calibrated scorer) | `10` | `0` | `3.327` | `3.327` |
| `gemini-decision-1 (13q 研究)` | Research (not shipped) | `10` | `0` | `3.717` | `3.717` |
| **Total** | 6 lanes | **`60`** | **`0`** | — | — |
<!-- END_GEN:LOOP_CHRONO_EN -->

</details>

---

## 许可证

[MIT](LICENSE)
