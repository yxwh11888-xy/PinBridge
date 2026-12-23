<div align="center">
  <img src="./docs/images/pinbridge-logo.svg" width="76" height="76" alt="PinBridge Logo" />
  <h1>PinBridge v0.4.0 — 面向嘉立创EDA的神经符号软硬协同 AI Agent</h1>
</div>

[![PinBridge CI & Real PlatformIO Compile](https://github.com/yxwh11888-xy/PinBridge/actions/workflows/ci.yml/badge.svg)](https://github.com/yxwh11888-xy/PinBridge/actions/workflows/ci.yml)
[![Product Showcase](https://img.shields.io/badge/Product%20Showcase-GitHub%20Pages-1f7f5c.svg)](https://yxwh11888-xy.github.io/PinBridge/)
[![License: MIT](https://img.shields.io/badge/License-MIT-1f7f5c.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-2c4645.svg)](./pyproject.toml)
[![MCU Rules: 17 Chips](https://img.shields.io/badge/MCU%20Rules-17%20Chips-c9972e.svg)](./chips)
[![Hard Rules: 20 Deterministic](https://img.shields.io/badge/Hard%20Rules-20%20Deterministic-187a58.svg)](./src/pinbridge/core/solver.py)
[![AI Deep Audit: 4-Gate Grounded](https://img.shields.io/badge/AI%20Deep%20Audit-4--Gate%20Grounded-c87a19.svg)](./src/pinbridge/agents/codesign_agent.py)
[![MCP Server: 14 Tools + 3-Doc SKILL](https://img.shields.io/badge/MCP%20Server-14%20Tools%20%2B%203--Doc%20SKILL-1c7d8c.svg)](./src/pinbridge/mcp_server.py)

> **官方产品展示主页（GitHub Pages）**：https://yxwh11888-xy.github.io/PinBridge/  
> **参赛话题**：`#嘉立创EDA AI生态热身赛` `#嘉立创EDA CLI API AI硬件开发工具生态热身赛`

**PinBridge** 是一款基于 **神经符号协同架构（Neuro-Symbolic AI Agent）**、深度接入 **嘉立创EDA专业版 v4.1.126+ CLI API**、原生支持 **`.eprj3` 与立创开源平台 `.epro2`（V3 `.epru`）工程** 的开源硬件开发 AI Agent，提供 **多步 ReAct Agent CLI + 本地中文可视化工作台（PinBridge Studio）+ 标准 14 工具 MCP Server + 三文档按需加载 Agent Skill（`skills/pinbridge/`）**。

### 核心定位与三层能力分工（绝不拿死规则冒充 AI，也绝不放任大模型猜引脚）

PinBridge 专注 **打样前审板、软硬引脚对齐、可编译固件与回板排障** 赛道，与“从零画图”的生成类 Agent 形成上下游互补，并将任务严格划分为三层：

1. **L1 确定性底座（Python 内核，0.1s、规则可复现）**：`.eprj3` / `.epro2` 权威语义网表解析、20 项防炸板/通电/烧录/降额硬红线、受控 `SCH_Source*` ECO 写回脚本、固件代码反向审计门禁与双面 PCB 分层解析。
2. **L2 内置 AI 深度审板与自愈闭环（`pinbridge deep-audit` / `pinbridge agent` / `pinbridge synth-drivers`）**：
   - **超越规则库的 AI 深度电路拓扑审查**：向大模型注入 L1 预提取的多跳网表真值事实（主控能力约束、Buck vs LDO 拓扑、CAN 120Ω 终端、控制脚实连、分压网络），并通过 **4 道确定性防幻觉护栏（Gate 1 位号存在性 + Gate 2 控制脚状态一致性 + Gate 3 被动元件连通性图核验 + Gate 4 幻影子系统护栏）** 拦截编造连线（Gate 1–3 已有确定性消融实测证据；Gate 4 为已实现的附加护栏，尚无独立消融证据；实测成功拦截 `Qwen2.5-7B` 虚构 `CANH/CANL -> 24V`）；
   - **多轮会话上下文与 A/B/C 级诚实修复边界**：追问“能不能自动修好”时，明确区分 **A 级（`.eprj3` 自动改线落盘）**、**B 级（只读 `.epro2` 输出 `SCH_Source*` 脚本）** 与 **C 级（芯片换型/功率电感升级/模拟架构重构，严禁编造自动修好，直接输出 BOM 替换与原理图手工改动清单）**；
   - **AI 真实外设 C++ 驱动自愈合成**：大模型按真实网表编写 `src/user_app.cpp`，强制引用 `board_pins.h` 宏并经最多 3 轮反向审计自愈归零。
3. **L3 本机强 Agent 免 API 接管（14 工具 MCP + 三文档 Skill）**：将本仓库接入 Antigravity / Claude Code / Cursor / Codex 后，可直接由本机前沿模型结合 [`SKILL.md`](./skills/pinbridge/SKILL.md) 与 [`engineer_checklists.md`](./skills/pinbridge/references/engineer_checklists.md) 完成首席工程师级模拟/选型深审（在立创真实 `STM32 CAN 可调电源板` 上实测揪出 `STM32F103C8T6 无片内 DAC`、`MCP6002 2× 增益削顶 OPA548T.ILIM`、`5×5mm 330uH 电感饱和` 与 `PB8/PB9 CAN1_REMAP` 4 项规则外真实硬伤）。

---

## 产品实机界面预览（PinBridge Studio v0.4.0）

### 1. AI 深度电路拓扑审查（超越 Python 规则库 + 4 道防幻觉网表核验 Gate 1–4）
![PinBridge Studio AI 深度电路拓扑审查](./docs/images/studio_v04_deep_audit.png)

### 2. AI 业务驱动自愈合成（内嵌 C++ 源码预览 + 确定性引脚反审）
![PinBridge Studio AI 驱动自愈合成](./docs/images/studio_v04_driver_synth.png)

### 3. PCB 2D 顶/底层精确分层与真实板框渲染（无重叠标签 · 支持双面/顶层/底层/测试点切换）
![PinBridge Studio PCB 顶层与真实板框渲染](./docs/images/studio_v04_pcb_top_layer.png)
![PinBridge Studio PCB 双面分层视图](./docs/images/studio_v04_pcb_dual_layer.png)

### 4. 通电与烧录通道硬核拦截（Type-C CC 5.1kΩ 缺失 + CH340 TX/RX 接反 + EN 复位锁死）
![PinBridge Studio Type-C 与烧录故障拦截](./docs/images/studio_flash_fault.png)

### 5. 本机串口探测、一键烧录与 115200bps 冒烟日志根因诊断
![PinBridge Studio 烧录与串口验收闭环](./docs/images/studio_flash_bringup.png)

---

## 核心能力与工程实测亮点

| 能力维度 | 工程落地状态 | 可复现证据 |
|---|---|---|
| **原生工程与双面 PCB 解析** | 支持 `.eprj3` 目录与 `.epro2`（V3 `.epru`）压缩工程；精确处理顺时针旋转/镜像、双排核心板插座聚合、EasyEDA Pro `layerId=11` `POLY(NORMAL)` 真实板框与 Top/Bottom 双面分层、`Short-Symbol` 短接桥与串阻 1 跳穿透 | [`eprj3_parser.py`](./src/pinbridge/eda/eprj3_parser.py) |
| **9 套原生验证工程** | 覆盖 6 种主控架构；仓库内 `format_validate_v4_1_126.json` 记录 **8 套 / 16 个 `.esch2`/`.epcb2` 文件**通过本机 `lceda-pro v4.1.126 format validate` **0 Error / 0 Warning**；第 9 套 `esp32s3_flash_power_fault` 的 2 个文件尚待 owner 在桌面 `lceda-pro` 重新导出补录（当前 headless 环境未伪造 9/18 证据）；内置 3 套故障板支持 1 键 ECO `5→0 / 4→0 / 3→0` 归零（5→0 由回归测试覆盖，机器证据待补） | [`format_validate_v4_1_126.json`](./acceptance_evidence/format_validate_v4_1_126.json) |
| **16 套真实板卡案例（12 套仓库 JSON 可审计 + 4 套本地补充）** | 仓库内 JSON 可逐项复核 **12 套**（v02 证据 8 套 + real_oshwhub 4 套），涵盖 **嘉立创官方 292 器件 `ESP32-S31`**、**`MC-XiaoHei/KyberLink`（抓出原厂 DRC 放行的 `USB1.CC1/CC2` 悬空）**、**DSD Tech 商业 USB-CAN ×3**、**`ESP-Ditto`**、**`RhythKeyPro` ×2** 与 **立创开源热门板卡 ×4**；另 **4 套**（`STM32 CAN 可调电源板`、`电赛 STM32C8T6 拓展板`、`CH343P 微型双面下载器`、`ESP32-S3 TF 拓展板`）为本地补充验证，第三方原文件未提交至仓库；v02 JSON 逐项记录 **9/9 破坏测试必抓** | [`v02_real_board_and_live_eco_verified.json`](./acceptance_evidence/v02_real_board_and_live_eco_verified.json) · [`real_oshwhub_boards_verified.json`](./acceptance_evidence/real_oshwhub_boards_verified.json) · [`real_board_casebook.md`](./skills/pinbridge/references/real_board_casebook.md) |
| **17 款主流 MCU 约束库** | 插件化 JSON + 封装族最长前缀匹配：`ESP32-S31/S3/C3/C6/Classic`、`ESP8266`、`STM32F072/F103/F407/F411/G431`、`GD32F103`、`CH32V307/V208/V003`、`RP2040`、`nRF52840`；自动支持无主控独立扩展板模式。诚实标注：ESP32-S31 当前复用 S3 目标（parse-and-audit-only，未对 S31 硅片编译/上板）；nRF52840 仅生成/审计、未做硬件编译验证 | [`chips/`](./chips) |
| **真机 `SCH_Source*` 写回（2 套实测）** | 在 Strapping/I2C（4→0）与 `Type-C 与烧录故障板`（3→0，11.8s）上真机跑通：自动放置立创库 `C23186 (5.1kΩ)` / `C25804 (10kΩ)` 并改线，原生 `format validate` 0 Error | [`live_cli_eco_v4_1_126.json`](./acceptance_evidence/live_cli_eco_v4_1_126.json) |
| **20 项确定性规则底座** | 引脚防炸板（1–6）、电源去耦（7–8）、通电烧录通道（9–12，含 `PB-STM32-ISP-011`）、器件降额（13–16：`LDO 过压/压差`、`LED 限流`、`CH340E 缺 DTR#`、`MLCC 耐压`）与社区高频陷阱（17–20：`ESP32 弱 LDO`、`CH340 V3`、`USB D+/D- 反接`、`BOOT0 悬空`） | [`solver.py`](./src/pinbridge/core/solver.py) |
| **AI 深度电路审查 + 4 道防幻觉门禁（`v0.4.0`）** | 超越 20 项死规则深审模拟/运放/耐压/选型/重映射；内置多跳真值注入 + **Gate 1 位号 + Gate 2 控制脚状态 + Gate 3 被动元件连通性图 + Gate 4 幻影子系统护栏** 拦截模型幻觉（Gate 1–3 有消融实测证据，Gate 4 为附加护栏）；支持多轮上下文 A/B/C 级诚实整改引导 | [`codesign_agent.py`](./src/pinbridge/agents/codesign_agent.py) |
| **防幻觉固件生成与反向代码审计** | 自动生成 `board_pins.h`、`smoke_test.cpp`、`PINOUT_HANDOFF.md`、`SMOKE_CHECKLIST.md`、`flash_board.bat`；支持导入既有 C/C++ 代码反向审计漂移（`FW-DRIFT-001`）与保留脚误用；CI 配置 ESP32-S3 / ESP32-C3 / STM32F103 三板卡 PlatformIO 真编译（仓库证据对应旧提交 `dcfd1d8`，待当前 HEAD 重跑刷新） | [`firmware_audit.py`](./src/pinbridge/core/firmware_audit.py) · [CI Workflow](./.github/workflows/ci.yml) |
| **14 工具标准 MCP Server + 三文档 Skill** | 原生 `pinbridge mcp`（stdio JSON-RPC 2.0，新增 `pinbridge_deep_audit`），配套三文档按需加载 Skill（`SKILL.md` + `engineer_checklists.md` + `real_board_casebook.md`），一行接入 Antigravity / Cursor / Claude Code / Codex / Trae | [`mcp_server.py`](./src/pinbridge/mcp_server.py) · [`skills/pinbridge/`](./skills/pinbridge/SKILL.md) |

---

## 目标验收表（对齐立项书 G1–G5 权重 20/25/25/15/15；G6 为附加生态项不占权重）

> 权重严格对齐 `../docs/02_PinBridge_官方报名立项书_定稿.md` 的 G1–G5 = 20 / 25 / 25 / 15 / 15；G6（MCP/Skill 生态）是**附加生态项，不占立项权重**。下表“当前状态”只陈述仓库内可审计证据，未实测项不写成已通过。

| 目标 ID | 验收项 | 权重 | 复现命令 | 机器判定标准 | 证据路径 | 当前状态 |
|---|---|---|---|---|---|---|
| G1 | 权威语义网表解析（`.eprj3` + `.epro2` + 双面 PCB） | 20% | `pinbridge inspect examples/esp32s3_ai_badge` | 9 套内置工程可解析；仓库内原生 `format validate` 证据覆盖 8 套/16 文件 0 Error/0 Warning；12 套真实板卡有仓库 JSON 证据（另 4 套本地补充） | [`format_validate_v4_1_126.json`](./acceptance_evidence/format_validate_v4_1_126.json) · [`v02_real_board_and_live_eco_verified.json`](./acceptance_evidence/v02_real_board_and_live_eco_verified.json) · [`real_oshwhub_boards_verified.json`](./acceptance_evidence/real_oshwhub_boards_verified.json) | 部分通过：8/16 文件原生校验有证据，`esp32s3_flash_power_fault` 的 9/18 证据待 owner 桌面 `lceda-pro` 复跑补录；IR 晶振/JSON Schema 抽取仍待补齐 |
| G2 | 20 项硬规则拦截与真机 `SCH_Source*` 写回 | 25% | `pinbridge check examples/esp32s3_flash_power_fault --fix --live` | 故障板 100% 拦截并阻断固件；真机 v4.1.126 自动放立创库电阻并改线，二次核验故障归零；`.epro2` 只读降级输出 `SCH_Source*` 脚本 | [`live_cli_eco_v4_1_126.json`](./acceptance_evidence/live_cli_eco_v4_1_126.json) · [`v02_real_board_and_live_eco_verified.json`](./acceptance_evidence/v02_real_board_and_live_eco_verified.json) | 真机 2 套通过（4→0 / 3→0）；5→0（smart_relay）由回归测试覆盖，仓库缺对应机器证据 |
| G3 | BSP + AI 自愈驱动与 PlatformIO 真编译 | 25% | `pinbridge build examples/esp32s3_ai_badge --compile` | ESP32-S3 / ESP32-C3 / STM32F103 三板卡 CI 实编退出码 `0`；AI 驱动反向审计 0 漂移；其他芯片未编译者明确标注 | [`platformio_ci_compile_verified.json`](./acceptance_evidence/platformio_ci_compile_verified.json) · [`.github/workflows/ci.yml`](./.github/workflows/ci.yml) | CI 已配置三板卡；仓库证据对应旧提交 `dcfd1d8`，待当前 HEAD 重跑 CI 刷新；CH32V307/RP2040/ESP8266/STM32F411/nRF52840/ESP32-S31 未做硬件编译验证（ESP32-S31 当前仅按 S3 目标解析/审板） |
| G4 | 改版同步、跨主控迁移与全量回归 | 15% | `pytest -q` | 改版同步整文件保护 `src/user_app.cpp`（含标记区内外用户代码，按原始字节核验）；跨主控迁移基于芯片 JSON `bus_roles` + `bus_remap_variants` + `shared_peripheral_blocks` 做同实例角色配对（SCL/SDA、SCLK/MOSI/MISO、TX/RX 端点交叉；STM32F103 I2C1 PB6/PB7 或 PB8/PB9 原子重映射；nRF 共享外设块互斥），CS 作为普通安全 GPIO，PC13 等弱驱动脚禁用，保留供电/BOOT/NRST 证据与目标封装脚号；未建模芯片明确报错（不含完整时钟树/DMA/NVIC 重配）；本地 pytest 全绿 | [`tests/`](./tests) | 本地 pytest 全绿（提交前实测，数量见提交说明）；跨主控迁移范围按上述诚实口径收窄 |
| G5 | 10+ 家独立模型厂商同版本同测试集实测 | 15% | `pinbridge eval --vendors siliconflow,zhipu` | 同一代码版本 + 同一组 4 案例自动化实测通过 ≥10 家独立主流模型厂商（立项书 G5 口径），输出模型名/版本/命令/编译日志 | [`eval_reports/summary.md`](./eval_reports/summary.md) | **未达标**：仅 2 家 v0.4.0 严苛实测（硅基流动 `Qwen2.5-7B`、智谱 `glm-4-flash`）；另 8 家仅 v0.1.0 历史连通、不计入同版本主榜；现有 v0.4.0 结果基于旧提交 `71b07aa` |
| G6 | 14 工具 MCP + 三文档 Skill 生态交付（附加生态项） | 不占立项权重 | `pinbridge deep-audit examples/esp32s3_ai_badge` | `pinbridge mcp` 暴露 14 工具（含 `pinbridge_deep_audit`），三文档 Skill 与 Windows 一键启动包同步打包 | [`docs/MCP_INTEGRATION_GUIDE.md`](./docs/MCP_INTEGRATION_GUIDE.md) · [`skills/pinbridge/SKILL.md`](./skills/pinbridge/SKILL.md) | 已实现（附加生态项，不参与 G1–G5 权重） |

---

## 真实官方与立创开源 `.epro2` 工程实测摘要（16 套：12 套仓库 JSON 可审计 + 4 套本地补充）

以下 16 套真实复杂工程均在本地完成端到端解析、20 项规则校验、双面 PCB 渲染与规则外深度审查实测（尊重原作者开源协议，第三方原文件未提交至本仓库）。其中 **12 套**有仓库内 `acceptance_evidence/` JSON 可逐项复核（v02 证据 8 套 + `real_oshwhub_boards_verified.json` 4 套）；**4 套**（`STM32 CAN 可调电源板`、`电赛 STM32C8T6 拓展板`、`CH343P 微型双面下载器`、`ESP32-S3 TF 拓展板`）仅为本地补充验证，评委无法仅凭仓库复现原文件：

| 真实工程 | 识别主控 / 模式 | 器件 / 网络 / 总线 | 20 项规则检查结果 | 深度审查 / 野生缺陷 / 破坏验证 |
|---|---|---|---|---|
| **嘉立创官方 `ESP32-S31` 参考板** | `ESP32-S31` (`U4`) | 292 器件 / 238 网络 / 13 外设 | 通过（0 致命 · 0 误报） | 跨 499Ω 串阻调换 `CH343P` TX/RX → 秒抓 `PB-UART-SWAP-011` |
| **`MC-XiaoHei/KyberLink` 千兆 PoE 主板** | `CH32V208GBU6` (`U4`) | 132 器件 / 188 网络 / 5 外设 | 真实揪出野生缺陷 `PB-USBC-CC-009` | 原厂 DRC 0 报错，`USB1.CC1/CC2` 悬空（C-to-C 线 0V）被秒抓 |
| **立创 `STM32 CAN 可调电压电流采集板`** | `STM32F103C8T6`（核心板插座） | 52 器件 / 双运放 + Buck + CAN | 0 致命 · 1 警示（无独立烧录口） | **AI 深审揪出 4 项规则外硬伤**：无片内 DAC、运放 2× 削顶、小电感饱和、`CAN1_REMAP`；Gate 3 成功拦截 7B 模型 `CANH->24V` 幻觉 |
| **立创 `电赛 STM32C8T6 拓展板`** | `STM32F103C8T6`（核心板插座） | 双排插座聚合 + `CH340N` | 精准命中 `PB-STM32-ISP-011` 与电源隐患 | 验证 B 级只读 `.epro2` 诚实降级输出立创 `SCH_Source*` 改图脚本 |
| **立创 `CH343P USB-UART 微型下载器`** | 无主控独立扩展板模式 | 13 器件（顶 8 / 底 5）· `9.02×16.13mm` | 通过（板级电源/串口体检） | 验证 `layerId=11` 真实板框与 Top/Bottom 分层防重叠渲染 |
| **立创 `ESP32-S3 TF 拓展板`** | `ESP32-S3` | 真实开源板 | 通过（0 致命 · 0 误报） | 顺时针旋转/镜像坐标修正后全量连线准确对齐 |
| **DSD Tech 商业 USB-CAN ×3** | `STM32F072C8T6` | 33–38 器件 / 53–61 网络 | 3/3 零误报通过 | 验证 `STM32F072`、`ME6209` 与 `USB D+/D-` |
| **`ESP-Ditto 滴豆` 扩展板** | 独立扩展板模式 | 14 器件 / 19 网络 | 通过（0 致命 · `cc=ok`） | 拆 `R1` 5.1kΩ / 短接 `LED1` / `R5=10Ω` → 3/3 精准拦截 |
| **`RhythKeyPro` 音游控制器 ×2** | 外部模块板模式 | 39 器件 / 47 网络 | 2/2 零误报通过 | 自动识别第三方模块底板，不误杀 `PB-MCU-000` |
| **立创开源热门板卡 ×4**（喵伴 / 86 盒 / 地阔星 / 无线 DAP） | `ESP32-S3` / `STM32F103` / `CH32V307` | 35–87 器件 / 52–110 网络 | 4/4 零致命误报 | 完整生成 8 文件固件工程与交接清单 |

---

## 快速开始

### 方式一：Windows 零门槛一键启动（推荐硬件工程师）
1. 下载或克隆本仓库后，直接双击根目录的 **[`PinBridge-一键启动.bat`](./PinBridge-一键启动.bat)**（首次运行自动建虚拟环境并安装依赖，之后秒开 `http://127.0.0.1:8765`）；
2. 如需在 **嘉立创EDA专业版** 顶部菜单一键唤起 PinBridge：打开嘉立创EDA专业版 → **设置 → 扩展 → 扩展管理器 → 导入** → 选择 **[`extensions/pinbridge-lceda-extension-v0.4.0.eext`](./extensions/pinbridge-lceda-extension-v0.4.0.eext)**；
3. 重新构建分发安装包：`python scripts/build_release_bundle.py`。

### 方式二：命令行安装（开发者）
```bash
git clone https://github.com/yxwh11888-xy/PinBridge.git
cd PinBridge
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate
pip install -e ".[dev]"
# 可选：如需真实 PlatformIO 编译/烧录，再安装工具链依赖：
# pip install -e ".[flash]"
```

### 启动可视化工作台（PinBridge Studio）
```bash
pinbridge studio --host 127.0.0.1 --port 8765
```
浏览器打开 `http://127.0.0.1:8765`，可直接浏览 9 套内置验证套件，或点击左下角 **「导入 .epro2 / .eprj3」** 拖入任意嘉立创专业版工程。

### 常用 CLI 命令
```bash
# 环境与嘉立创EDA CLI 探活
pinbridge doctor

# 解析任意 .eprj3 或 .epro2 工程语义网表
pinbridge inspect examples/esp32s3_ai_badge

# 执行 20 项确定性电气检查并受控 ECO 修复（加 --live 启用本机嘉立创专业版真机写回）
pinbridge check examples/esp32s3_fault_strapping_i2c --fix --live

# 执行超越规则库的 AI 深度电路拓扑审查（带 4 道网表连通性反幻觉核验 Gate 1–4）
pinbridge deep-audit examples/stm32f103_sensor_node

# 启动神经符号 ReAct AI Agent 全闭环（自动体检 → ECO改线 → BSP → AI驱动自愈 → 报告）
pinbridge agent examples/esp32s3_flash_power_fault --goal "完成防炸板体检、自动修复并合成真实外设驱动"

# 自然语言受控 ECO 改线（经过芯片约束与冲突护栏验证才落盘）
pinbridge nl-eco examples/esp32s3_ai_badge "把 U2 的 SDA 改接到空余的 GPIO10"

# AI 合成真实外设 C++ 驱动（src/user_app.cpp）并执行反向审计自愈
pinbridge synth-drivers examples/esp32s3_ai_badge --out ./out_fw

# 生成可编译 PlatformIO 固件 + PINOUT_HANDOFF.md + SMOKE_CHECKLIST.md
pinbridge build examples/ch32v307_industrial_gateway --out ./out_fw

# 改版增量同步（整文件保护 src/user_app.cpp）与跨主控迁移
# 注：迁移基于芯片 JSON bus_roles/bus_remap_variants/shared_peripheral_blocks 做同实例角色配对
#     （SCL/SDA、SCLK/MOSI/MISO、TX/RX 端点交叉；F103 I2C1 重映射原子成对；nRF 共享外设块互斥），
#     CS 可落在任意安全 GPIO；不含完整时钟树/DMA/NVIC 重配，无兼容配对时会明确报错
pinbridge sync examples/esp32s3_ai_badge examples/esp32s3_ai_badge_rev2 --out ./out_fw
pinbridge migrate examples/stm32f103_sensor_node --target CH32V307VCT6 --out ./out_ch32

# 反向审计现有固件代码 / 一键导出 A4 评审报告 / 多厂商反幻觉与消融评测
pinbridge audit-fw examples/esp32s3_ai_badge ./out_fw/include/board_pins.h
pinbridge report examples/esp32s3_ai_badge --out review_report.html
pinbridge eval --vendors siliconflow,zhipu

# 扫描本机串口与下载器 / 生成烧录计划 / 验收 115200bps 回板冒烟日志
pinbridge ports
pinbridge flash examples/esp32s3_ai_badge --dry-run
pinbridge verify-log examples/esp32s3_ai_badge --log ./bringup_serial.log
```

### 立项书/旧任务卡命令 ↔ 实际 CLI 对照

仓库外立项书仍使用少量旧写法；本仓库实际命令与生成路径以下表为准（无需修改代码即可直接执行）：

| 立项书/旧任务卡写法 | 本仓库实际命令 / 路径 | 说明 |
|---|---|---|
| `pinbridge run` | `pinbridge agent <project>`（或 `pinbridge build <project>`） | `agent` 启动 ReAct 全闭环；`build` 仅生成固件 |
| `pinbridge fix --apply` | `pinbridge check <project> --fix [--live]` | 默认离线安全副本修补；`--live` 走真机 `lceda-pro`；`.epro2` 只读降级输出 `SCH_Source*` 脚本 |
| `pinbridge generate` | `pinbridge build <project>` | 生成可编译 PlatformIO 固件、交接表与测试点排障表 |
| `user_app.c` | `src/user_app.cpp` | 业务代码标记区在改版同步时保留 |
| `pinbridge sync` | `pinbridge sync <base> <new> --out <dir>` | 支持 `--out` / `--firmware-dir` |
| `pinbridge migrate --target esp32c3` | `pinbridge migrate <project> --target ESP32-C3 --out <dir>` | 芯片别名大小写不敏感 |

> 可选依赖：`PlatformIO` 不在默认依赖中，真实编译/烧录前请执行 `pip install -e ".[flash]"`（或 `pip install platformio esptool pyserial`）。若未安装 `pio`，`pinbridge build --compile` 会明确区分“PlatformIO 未安装”与“编译失败”。

### 作为 MCP Server（14 工具）与三文档 Skill 接入全主流 AI 客户端
完整覆盖 **Google Antigravity (Gemini)、Cursor、Claude Code、OpenAI Codex、字节 Trae/豆包、腾讯 WorkBuddy/CodeBuddy、DeepSeek 通用 Harness（Cherry Studio / Cline）与嘉立创官方 Agent** 的配置与实战范例，详见 **[`docs/MCP_INTEGRATION_GUIDE.md`](./docs/MCP_INTEGRATION_GUIDE.md)** · [本机 stdio 联调实测证据](./acceptance_evidence/mcp_stdio_live_verified.json)。

```json
{
  "mcpServers": {
    "pinbridge": {
      "command": "pinbridge",
      "args": ["mcp"]
    }
  }
}
```
暴露的 **14 个工具**：`pinbridge_doctor`、`pinbridge_list_projects`、`pinbridge_inspect_eprj3`、`pinbridge_check_conflicts`、`pinbridge_deep_audit`、`pinbridge_apply_eco`、`pinbridge_nl_eco`、`pinbridge_generate_firmware`、`pinbridge_synthesize_drivers`、`pinbridge_sync_diff`、`pinbridge_migrate_mcu`、`pinbridge_audit_firmware`、`pinbridge_flash_bringup`、`pinbridge_run_agent`。

---

## 项目分层目录结构

```text
PinBridge/
├── src/pinbridge/
│   ├── eda/             # 嘉立创EDA CLI探测、.eprj3/.epro2/.epru 解析、双面 PCB 板框、SCH_Source* 真机写回
│   ├── core/            # 语义网表 IR、20 项硬规则求解器、固件反审、通电/烧录串口诊断、增量 Diff 与迁移
│   ├── agents/          # AI 深度拓扑审查（4 道防幻觉 Gate 1–4）、ReAct Agent、NL ECO、AI 驱动自愈、BSP 与 A4 评审单
│   ├── eval/            # 多模型厂商反幻觉 + Gate 1–3 门禁消融 + ReAct Tool-Calling 自动化评测 Harness
│   ├── mcp_server.py    # 标准 JSON-RPC 2.0 stdio MCP Server（14 工具）
│   └── studio/          # FastAPI 后端（含多轮会话上下文与 A/B/C 分级追问）+ 双主题中文硬件工作台
├── skills/pinbridge/    # 三文档按需加载 Agent Skill（SKILL.md + references/ 工程师审板清单与真实案例库）
├── chips/               # 17 款主流 MCU 插件化约束 JSON 库
├── examples/            # 9 套内置 .eprj3 验证工程（仓库证据覆盖其中 8 套/16 文件原生 format validate）
├── docs/                # GitHub Pages 产品主页 (index.html)、MCP 指南与 v0.4.0 实机截图
├── acceptance_evidence/ # 供评委与自动化脚本复核的机器验收证据 JSON
├── eval_reports/        # 多模型厂商反幻觉、深度拓扑审查与门禁消融实测报告
└── tests/               # 端到端回归、通电烧录、安全防覆盖、防幻觉门禁、芯片 Schema 与 Studio API 测试
```

---

## 开源许可与共创

本项目采用 [MIT](./LICENSE) 协议开源。欢迎通过 [CONTRIBUTING.md](./CONTRIBUTING.md) 贡献更多国产与主流 MCU 芯片约束 JSON 与外设自检模板。
