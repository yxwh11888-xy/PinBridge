<div align="center">
  <img src="./docs/images/pinbridge-logo.svg" width="76" height="76" alt="PinBridge Logo" />
  <h1>PinBridge v0.3.0 — 面向嘉立创EDA的神经符号软硬协同 AI Agent</h1>
</div>

[![PinBridge CI & Real PlatformIO Compile](https://github.com/yxwh11888-xy/PinBridge/actions/workflows/ci.yml/badge.svg)](https://github.com/yxwh11888-xy/PinBridge/actions/workflows/ci.yml)
[![Product Showcase](https://img.shields.io/badge/Product%20Showcase-GitHub%20Pages-1f7f5c.svg)](https://yxwh11888-xy.github.io/PinBridge/)
[![License: MIT](https://img.shields.io/badge/License-MIT-1f7f5c.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-2c4645.svg)](./pyproject.toml)
[![MCU Rules: 17 Chips](https://img.shields.io/badge/MCU%20Rules-17%20Chips-c9972e.svg)](./chips)
[![Hard Rules: 20 Deterministic](https://img.shields.io/badge/Hard%20Rules-20%20Deterministic-187a58.svg)](./src/pinbridge/core/solver.py)
[![AI Agent: ReAct + Self-Heal](https://img.shields.io/badge/AI%20Agent-ReAct%20%2B%20Self--Heal-c87a19.svg)](./src/pinbridge/agents/codesign_agent.py)
[![MCP Server: 13 Tools + SKILL](https://img.shields.io/badge/MCP%20Server-13%20Tools%20%2B%20SKILL-1c7d8c.svg)](./src/pinbridge/mcp_server.py)

> 🌐 **官方产品展示主页（GitHub Pages）**：**https://yxwh11888-xy.github.io/PinBridge/**
> 🏆 **参赛话题**：`#嘉立创EDA AI生态热身赛` `#嘉立创EDA CLI API AI硬件开发工具生态热身赛`

**PinBridge** 是一款基于 **神经符号协同架构（Neuro-Symbolic AI Agent）**、深度接入 **嘉立创EDA专业版 v4.1.126+ CLI API**、原生支持 **`.eprj3` 与立创开源平台 `.epro2`（V3 `.epru`）工程** 的开源硬件开发 AI Agent，提供 **多步 ReAct Agent CLI + 本地中文可视化工作台（PinBridge Studio）+ 标准 13 工具 MCP Server + 通用 Agent Skill（`skills/pinbridge/SKILL.md`）**。

它不是简单的“规则脚本 + 聊天框”，而是用 **大模型自主规划 + 确定性电气护栏** 真正打通嵌入式研发的「软硬割裂与 AI 幻觉」闭环：
1. **ReAct 多步自主闭环（`pinbridge agent`）**：大模型按观测动态编排「原理图语义网表解析 → 20 项防炸板/通电/烧录硬门禁 → 真机 `SCH_Source*` ECO 改线 → PlatformIO BSP 生成 → AI 驱动合成与自愈 → 评审报告归档」，任意违规动作（如未修复致命冲突就强行出码）会被确定性护栏当场拦截并迫使模型自我纠正；
2. **AI 业务驱动自愈合成（`pinbridge synth-drivers`）**：让大模型按原理图真实外设（SSD1306 / SHT30 / BME280 / MPU6050 / WS2812B / I2S / CAN 等）自动编写可运行 C++ 驱动到 `src/user_app.cpp`，并经 `audit_firmware_against_schematic()` 确定性反向审计（最多 3 轮自动自愈，杜绝编造 GPIO 号或触碰 Flash 保留脚）；
3. **自然语言受控 ECO 改线（`pinbridge nl-eco`）**：支持一句自然语言指令修改原理图引脚，所有 AI 提案必须先通过芯片约束、保留脚、Strapping 与冲突护栏校验后才允许落盘。

---

## 产品界面预览（PinBridge Studio）

### 1. 松青沉金双视图工作台（芯片封装 × PCB 2D 布局 × 外设总线）
![PinBridge Studio 松青沉金工作台](./docs/images/studio_pine_healthy.png)

### 2. 电气冲突门禁拦截与一键 `SCH_Source*` ECO 写回
![PinBridge Studio 电气冲突拦截](./docs/images/studio_pine_fault.png)

### 3. 柔白呼吸双主题切换（支持国产 RISC-V `CH32V307` 与滚轮缩放拖拽）
![PinBridge Studio 柔白风格与国产 CH32V307](./docs/images/studio_airy_ch32.png)

### 4. 通电与烧录通道硬核拦截（`v0.2.0` 新增：Type-C CC 5.1kΩ 缺失 + CH340 TX/RX 接反 + EN 复位锁死）
![PinBridge Studio Type-C 与烧录故障拦截](./docs/images/studio_flash_fault.png)

### 5. 本机串口探测、一键烧录与 115200bps 冒烟日志根因诊断（`v0.2.0` 新增）
![PinBridge Studio 烧录与串口验收闭环](./docs/images/studio_flash_bringup.png)

---

## 核心能力与工程实测亮点

| 能力维度 | 工程落地状态 | 可复现证据 |
|---|---|---|
| **原生工程解析** | 支持 **`.eprj3` 目录工程** 与 **立创开源平台 `.epro2`（`.epru`）压缩工程**；支持 `Short-Symbol` 短接桥合并、`≤100Ω` 串阻 1 跳穿透、QSPI（`LCD_SDA0..3`）自动识别与多 MCU 主从感知 | [`eprj3_parser.py`](./src/pinbridge/eda/eprj3_parser.py) |
| **9 套原生验证工程** | 覆盖 6 种主控架构共 **18/18 个 `.esch2`/`.epcb2` 文件**（含新增 `Type-C 与烧录故障板`），全部通过本机 `lceda-pro v4.1.126 format validate` **0 Error / 0 Warning** | [`format_validate_v4_1_126.json`](./acceptance_evidence/format_validate_v4_1_126.json) |
| **12 套真实板卡实测 + 真实野生缺陷捕获** | 拉取 **嘉立创官方 292 器件 `ESP32-S31`**、**`MC-XiaoHei/KyberLink`（132 器件千兆 PoE 主板，真实揪出原厂 DRC 放行的 `USB1.CC1/CC2` 悬空 `PB-USBC-CC-009` 缺陷！）**、**DSD Tech 商业 USB-CAN ×3**、**`ESP-Ditto 滴豆`**、**`RhythKeyPro ×2`** 与 4 套立创开源 `.epro2`：**11 套健康真板 0 致命误报 + 1 套真实缺陷精准拦截 + 11/11 破坏测试必抓** | [`v02_real_board_and_live_eco_verified.json`](./acceptance_evidence/v02_real_board_and_live_eco_verified.json) · [`real_oshwhub_boards_verified.json`](./acceptance_evidence/real_oshwhub_boards_verified.json) |
| **17 款主流 MCU 约束库** | 插件化 JSON + 封装族最长前缀匹配，覆盖：`ESP32-S31/S3/C3/C6/Classic`、`ESP8266 (ESP-12F)`、`STM32F072/F103/F407/F411/G431`、`GD32F103`、`CH32V307/V208/V003`、`RP2040`、`nRF52840`；并支持无主控扩展板/第三方模块底板独立体检 | [`chips/`](./chips) |
| **真机 `SCH_Source*` 写回（2 套实测）** | 除 Strapping/I2C（4→0 冲突）外，v0.2.0 已在 `Type-C 与烧录故障板` 上 **11.8s 真机跑通**：自动放置 2 颗立创库 `C23186 (5.1kΩ)` CC 下拉 + 1 颗 `C25804 (10kΩ)` EN 上拉 + 交叉 `CH340C` TXD/RXD，3→0 冲突且原生 `format validate` 0 Error | [`v02_real_board_and_live_eco_verified.json`](./acceptance_evidence/v02_real_board_and_live_eco_verified.json) · [`live_cli_eco_v4_1_126.json`](./acceptance_evidence/live_cli_eco_v4_1_126.json) |
| **防幻觉固件与交接闭环** | 自动生成 `include/board_pins.h`、`src/smoke_test.cpp`、`docs/PINOUT_HANDOFF.md`、`docs/SMOKE_CHECKLIST.md`、`flash_board.bat`，增量改版 100% 保护 `src/user_app.cpp` 业务区；GitHub Actions 三板卡 PlatformIO 真实交叉编译全绿 | [CI Workflow](./.github/workflows/ci.yml) |
| **反向代码 → 原理图审计** | 支持导入/粘贴现有 `board_pins.h / main.c / sdkconfig` 反向核对最新原理图，精准拦截改版引脚漂移（`FW-DRIFT-001`）、硬编码保留脚（`FW-DANGER-002`）与悬空引脚误用 | [`firmware_audit.py`](./src/pinbridge/core/firmware_audit.py) |
| **20 项确定性规则（防炸板/通电/降额/高频陷阱）** | 覆盖引脚防炸板（1-6）、电源去耦（7-8）、通电烧录通道（9-12）、工程可行性与器件降额（13-16：`LDO 过压/压差`、`LED 限流`、`CH340E 缺 DTR#`、`MLCC 耐压降额`），及社区高频隐蔽陷阱（17-20：**ESP32 弱电流 LDO 欠压 `PB-LDO-CUR-017`**、**CH340 V3 误接 5V/悬空 `PB-CH340-V3-018`**、**USB D+/D- 跨串阻接反 `PB-USB-DPDM-019`**、**STM32/CH32 BOOT0 悬空 `PB-BOOT0-FLOAT-020`**） | [`solver.py`](./src/pinbridge/core/solver.py) |
| **串口探测、一键烧录与冒烟日志验收** | 自动识别本机 COM 串口与 CH340/CP2102/ESP32-S3/ST-Link/WCH-Link 下载器，导出包自带双击 `flash_board.bat`，支持对照原理图自动验收 115200bps 串口日志并诊断欠压（Brownout）/ 下载模式卡死 / I2C NACK | [`flash_bringup.py`](./src/pinbridge/core/flash_bringup.py) |
| **一键打样前评审报告** | 离线独立、零外链的 A4 可打印 PDF/HTML 软硬协同评审签核单（含品牌标识、放行印章、通电与烧录就绪体检、引脚真值表、PCB 坐标与上电核对表） | [`review_report.py`](./src/pinbridge/agents/review_report.py) |
| **神经符号 ReAct AI Agent + 驱动自愈（`v0.3.0` 核心）** | 内置多步 ReAct Tool-Calling 编排循环（8 项内核工具 + 电气门禁护栏）、**AI 真实外设 C++ 驱动合成与 3 轮反向审计自愈**（`src/user_app.cpp`）、**自然语言受控 ECO 改线**，并配套标准 [`skills/pinbridge/SKILL.md`](./skills/pinbridge/SKILL.md) | [`codesign_agent.py`](./src/pinbridge/agents/codesign_agent.py) · [`SKILL.md`](./skills/pinbridge/SKILL.md) |
| **13 工具标准 MCP Server** | 原生 `pinbridge mcp`（stdio JSON-RPC 2.0，支持 `structuredContent` 护栏状态码），直接接入 **Antigravity (Gemini)、Cursor、Claude Code、Codex、Trae**，读原理图、查冲突、自然语言改线、AI 驱动自愈、ReAct 全闭环全覆盖 | [`mcp_server.py`](./src/pinbridge/mcp_server.py) |
| **交互与响应性能** | 异步环境探活 + 30s TTL 缓存 + mtime 增量 IR 缓存：工作台首屏总览 **25 ms**（较初版提速 150×），10.5 MB 真实 `.epro2` 二次构建 **34 ms**；PCB 2D 支持滚轮缩放与拖拽平移 | [`studio/app.py`](./src/pinbridge/studio/app.py) |

---

## 目标验收表（实时真机进度）

| 目标 ID | 验收项 | 权重 | 复现命令 | 机器判定标准 | 证据路径 | 当前状态 |
|---|---|---|---|---|---|---|
| G1 | 权威语义网表解析（`.eprj3` + `.epro2`） | 20% | `pinbridge inspect examples/esp32s3_ai_badge` | 9 套工程 18/18 文件原生 `format validate` 0 Error + 12 套真实复杂 `.epro2` 全压测 | [`format_validate_v4_1_126.json`](./acceptance_evidence/format_validate_v4_1_126.json) · [`v02_real_board_and_live_eco_verified.json`](./acceptance_evidence/v02_real_board_and_live_eco_verified.json) | ✅ 已通过 |
| G2 | 20 项硬规则拦截与真机 `SCH_Source*` 写回 | 25% | `pinbridge check examples/esp32s3_flash_power_fault --fix --live` | 真机 v4.1.126 自动放立创库电阻（`C23162`/`C23186`/`C25804`）并改线，4→0 / 3→0 冲突 + 11/11 破坏必抓 | [`live_cli_eco_v4_1_126.json`](./acceptance_evidence/live_cli_eco_v4_1_126.json) · [`v02_real_board_and_live_eco_verified.json`](./acceptance_evidence/v02_real_board_and_live_eco_verified.json) | ✅ 真机已通过 |
| G3 | BSP + AI 自愈驱动与 PlatformIO 真编译 | 25% | `pinbridge build examples/esp32s3_ai_badge --compile` | ESP32-S3 / ESP32-C3 / STM32F103 三板卡 Ubuntu CI 实编退出码 `0` + AI 驱动反幻觉审计通过 | [`platformio_ci_compile_verified.json`](./acceptance_evidence/platformio_ci_compile_verified.json) | ✅ 三板卡全绿 |
| G4 | 改版同步、跨主控迁移与 v0.3.0 安全回归 | 15% | `pytest -v` | 业务代码零覆盖 + 电气门禁强制拦截 + ZipSlip/ECO防覆盖 + 20 项规则与 Agent 闭环全覆盖 | [`tests/test_pinbridge_e2e.py`](./tests/test_pinbridge_e2e.py) · [`tests/test_v03_agent_and_audit_fixes.py`](./tests/test_v03_agent_and_audit_fixes.py) | ✅ 全量回归通过 |
| G5 | 多厂商反幻觉 + ReAct Tool-Calling 实测 | 15% | `pinbridge eval --vendors zhipu,siliconflow` | 10 家主流厂商接入；`v0.3.0` 升级为位号零幻觉核对 + 6 步真实 ReAct Agent 闭环评测（真实区分模型表现，拒绝“非空即通过”） | [`eval_reports/summary.md`](./eval_reports/summary.md) | ✅ **Qwen2.5-7B 4/4+Agent 全绿；GLM 6 步 Agent PASS** |

---

## 真实官方与立创开源 `.epro2` 工程实测摘要

以下 12 套真实复杂工程（含嘉立创官方 292 器件量产参考板、`MC-XiaoHei/KyberLink` 千兆 PoE 主板、DSD Tech 商业 USB-CAN 适配器及立创开源高赞 `.epro2` 原文件）已在本地完成端到端解析、20 项规则校验与 11 项人为破坏实测（尊重原作者开源协议，第三方原文件仅在本地验证、未提交至本仓库）：

| 真实工程 | 识别主控 / 模式 | 器件 / 网络 / 总线 | PCB 尺寸 / 规模 | 20 项规则检查结果 | 破坏性验证 / 野生缺陷 |
|---|---|---|---|---|---|
| **嘉立创官方 `ESP32-S31` 复杂参考板** | `ESP32-S31` (`U4`) | **292 器件 / 238 网络 / 13 外设**（双 Type-C + `FUSB303` + `CH343P` + PMIC） | 真实量产板 | ✅ 通过（0 致命 · 0 误报 · Type-C CC/复位/串口全绿） | 跨 499Ω 串阻调换 `CH343P` TX/RX → 秒抓 `PB-UART-SWAP-011` |
| **`MC-XiaoHei/KyberLink` 千兆 PoE 主板** | `CH32V208GBU6` (`U4`) | **132 器件 / 188 网络 / 5 外设**（双 PHY 共享 MDC/RESET_N） | 开源真实主板 | 🚨 **真实揪出野生缺陷 `PB-USBC-CC-009`** | 原厂 DRC 0 报错，但 `USB1.CC1/CC2` 挂 `NO_CONNECT`（C-to-C 线 0V）被秒抓 |
| **DSD Tech 商业 USB-CAN ×3** | `STM32F072C8T6` | 33–38 器件 / 53–61 网络 | 商业量产工具板 | ✅ 3/3 零误报通过 | 验证 `STM32F072`、`ME6209` 与 `USB D+/D-` |
| **`ESP-Ditto 滴豆` 扩展板**（立创开源） | 独立扩展板模式 | 14 器件 / 19 网络（Type-C 5.1kΩ + LED1 2kΩ 限流） | 迷你扩展板 | ✅ 通过（0 致命 · 0 误报 · `cc=ok`） | 拆 `R1` 5.1kΩ / 短接 `LED1` / `R5=10Ω` → 3/3 精准拦截 |
| **`RhythKeyPro` 音游控制器 ×2** | 外部模块板模式 | 39 器件 / 47 网络 | 社区真实板卡 | ✅ 2/2 零误报通过 | 自动识别第三方模块底板，不误杀 `PB-MCU-000` |
| **立创开源热门板卡 ×4**（喵伴 / 86 盒 / 地阔星 / 无线 DAP） | `ESP32-S3` / `STM32F103` / `CH32V307` | 35–87 器件 / 52–110 网络 | `38–85mm` 实板 | ✅ 4/4 零致命误报 | 完整生成 8 文件固件工程与交接清单 |

---

## 快速开始

### 方式一：Windows 零门槛一键启动（推荐硬件工程师）
1. 下载或克隆本仓库后，直接双击根目录的 **[`PinBridge-一键启动.bat`](./PinBridge-一键启动.bat)**（首次运行自动建虚拟环境并安装依赖，之后秒开 `http://127.0.0.1:8765`）；
2. 如需在 **嘉立创EDA专业版** 顶部菜单一键唤起 PinBridge：打开嘉立创EDA专业版 → **设置 → 扩展 → 扩展管理器 → 导入** → 选择 **[`extensions/pinbridge-lceda-extension-v0.3.0.eext`](./extensions/pinbridge-lceda-extension-v0.3.0.eext)**；
3. 如需重新打包分发 ZIP 与 `.eext`：`python scripts/build_release_bundle.py`。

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
```

### 2. 启动可视化工作台（PinBridge Studio）
```bash
pinbridge studio --host 127.0.0.1 --port 8765
```
浏览器打开 `http://127.0.0.1:8765`，可直接浏览 9 套内置验证套件，或点击左下角 **「导入 .epro2 / .eprj3」** 拖入任意嘉立创专业版工程立即体检与生成代码。

### 3. 常用 CLI 命令
```bash
# 环境与嘉立创EDA CLI 探活
pinbridge doctor

# 解析任意 .eprj3 或 .epro2 工程语义网表
pinbridge inspect examples/esp32s3_ai_badge

# 启动神经符号 ReAct AI Agent 全闭环（自动体检 → ECO改线 → BSP → AI驱动自愈 → 报告）
pinbridge agent examples/esp32s3_flash_power_fault --goal "完成防炸板体检、自动修复并合成真实外设驱动"

# 自然语言受控 ECO 改线（经过芯片约束与冲突护栏验证才落盘）
pinbridge nl-eco examples/esp32s3_ai_badge "把 U2 的 SDA 改接到空余的 GPIO10"

# AI 合成真实外设 C++ 驱动（src/user_app.cpp）并执行反向审计自愈
pinbridge synth-drivers examples/esp32s3_ai_badge --out ./out_fw

# 执行电气约束检查并执行受控 ECO 修复（加 --live 启用本机嘉立创专业版真机写回）
pinbridge check examples/esp32s3_fault_strapping_i2c --fix --live

# 生成可编译 PlatformIO 固件 + PINOUT_HANDOFF.md + SMOKE_CHECKLIST.md
pinbridge build examples/ch32v307_industrial_gateway --out ./out_fw

# 改版增量同步（保护 src/user_app.cpp）与跨主控迁移
pinbridge sync examples/esp32s3_ai_badge examples/esp32s3_ai_badge_rev2 --out ./out_fw
pinbridge migrate examples/stm32f103_sensor_node --target CH32V307VCT6 --out ./out_ch32
# 反向审计现有固件代码与最新原理图一致性 / 一键导出打样前评审报告
pinbridge audit-fw examples/esp32s3_ai_badge ./out_fw/include/board_pins.h
pinbridge report examples/esp32s3_ai_badge --out review_report.html

# 扫描本机串口与下载器 / 生成烧录计划 / 验收 115200bps 回板冒烟日志
pinbridge ports
pinbridge flash examples/esp32s3_ai_badge --dry-run
pinbridge verify-log examples/esp32s3_ai_badge --log ./bringup_serial.log
```

### 4. 作为 MCP Server（13 工具）与 Agent Skill 接入全主流 AI 客户端
完整覆盖 **Google Antigravity (Gemini)、Cursor、Claude Code、OpenAI Codex、字节 Trae/豆包、腾讯 WorkBuddy/CodeBuddy、DeepSeek 通用 Harness（Cherry Studio / Cline）与嘉立创官方 Agent** 的复制即用配置、标准 Skill（[`skills/pinbridge/SKILL.md`](./skills/pinbridge/SKILL.md)）与实战提问范例，详见：
👉 **[全主流客户端 MCP 接入指南 (`docs/MCP_INTEGRATION_GUIDE.md`)](./docs/MCP_INTEGRATION_GUIDE.md)** · [本机真实 stdio 联调实测证据](./acceptance_evidence/mcp_stdio_live_verified.json)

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
暴露的 **13 个工具**：`pinbridge_doctor`、`pinbridge_list_projects`、`pinbridge_inspect_eprj3`、`pinbridge_check_conflicts`、`pinbridge_apply_eco`、`pinbridge_nl_eco`、`pinbridge_generate_firmware`、`pinbridge_synthesize_drivers`、`pinbridge_sync_diff`、`pinbridge_migrate_mcu`、`pinbridge_audit_firmware`、`pinbridge_flash_bringup`、`pinbridge_run_agent`。

---

## 项目分层目录结构

```text
PinBridge/
├── src/pinbridge/
│   ├── eda/             # 嘉立创EDA CLI探测、.eprj3/.epro2/.epru 解析、SCH_Source* 真机写回
│   ├── core/            # 语义网表 IR、20 项硬规则求解器、通电/烧录串口诊断、增量 Diff 与迁移
│   ├── agents/          # ReAct 神经符号 Agent、NL ECO、AI 驱动自愈合成、PlatformIO BSP 与 A4 评审单
│   ├── eval/            # 多模型厂商反幻觉 + ReAct Tool-Calling 自动化评测 Harness
│   ├── mcp_server.py    # 标准 JSON-RPC 2.0 stdio MCP Server（13 工具）
│   └── studio/          # FastAPI 后端 + 松青沉金/柔白双主题单页硬件工作台（含 AI Agent 轨迹面板）
├── skills/pinbridge/    # 标准 Agent Skill (SKILL.md)，可一键注入 Claude Code / Codex / Antigravity
├── chips/               # 17 款主流 MCU 插件化约束 JSON 库（欢迎社区 PR 扩展）
├── examples/            # 9 套通过 v4.1.126 原生 format validate 零错误校验的 .eprj3 工程
├── docs/                # GitHub Pages 官方产品展示主页 (index.html)、MCP 指南与 Studio 实机截图
├── acceptance_evidence/ # 供评委与自动化脚本复核的机器验收证据 JSON
├── eval_reports/        # 多模型厂商反幻觉与 ReAct 实测日志与对比榜单
└── tests/               # 自动化端到端回归、通电烧录、安全防覆盖、Agent 护栏与 Studio API 测试
```

---

## 开源许可与共创

本项目采用 [MIT](./LICENSE) 协议开源。欢迎通过 [CONTRIBUTING.md](./CONTRIBUTING.md) 贡献更多国产与主流 MCU 芯片约束 JSON 与外设自检模板！
