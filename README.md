<div align="center">
  <img src="./docs/images/pinbridge-logo.svg" width="76" height="76" alt="PinBridge Logo" />
  <h1>PinBridge — 面向嘉立创EDA的软硬双向闭环嵌入式开发 AI 助手</h1>
</div>

[![PinBridge CI & Real PlatformIO Compile](https://github.com/yxwh11888-xy/PinBridge/actions/workflows/ci.yml/badge.svg)](https://github.com/yxwh11888-xy/PinBridge/actions/workflows/ci.yml)
[![Product Showcase](https://img.shields.io/badge/Product%20Showcase-GitHub%20Pages-1f7f5c.svg)](https://yxwh11888-xy.github.io/PinBridge/)
[![License: MIT](https://img.shields.io/badge/License-MIT-1f7f5c.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-2c4645.svg)](./pyproject.toml)
[![MCU Rules: 17 Chips](https://img.shields.io/badge/MCU%20Rules-17%20Chips-c9972e.svg)](./chips)
[![Hard Rules: 20 Deterministic](https://img.shields.io/badge/Hard%20Rules-20%20Deterministic-187a58.svg)](./src/pinbridge/core/solver.py)
[![LLM Matrix: 10/10 PASS](https://img.shields.io/badge/LLM%20Matrix-10%2F10%20PASS-1f7f5c.svg)](./eval_reports/summary.md)
[![MCP Server: 10 Tools](https://img.shields.io/badge/MCP%20Server-10%20Tools-1c7d8c.svg)](./src/pinbridge/mcp_server.py)

> 🌐 **官方产品展示主页（GitHub Pages）**：**https://yxwh11888-xy.github.io/PinBridge/**
> 🏆 **参赛话题**：`#嘉立创EDA AI生态热身赛` `#嘉立创EDA CLI API AI硬件开发工具生态热身赛`

**PinBridge** 是一款深度接入 **嘉立创EDA专业版 v4.1.126+ CLI API**、原生支持 **`.eprj3` 与立创开源平台 `.epro2`（V3 `.epru`）工程** 的开源软硬协同工具，提供 **命令行 CLI + 本地中文可视化工作台（PinBridge Studio）+ 标准 MCP Server（JSON-RPC 2.0）**。

它解决嵌入式研发中最真实、最高频的「软硬割裂与 AI 幻觉」痛点：**确定性解析原理图语义网表 → 数据手册级硬约束门禁拦截 → 真机 `SCH_Source*` 改线写回并放置立创库上拉电阻 → 一键生成防幻觉软硬交接表（`PINOUT_HANDOFF.md`）、上电核对清单（`SMOKE_CHECKLIST.md`）与通过 PlatformIO 真编译的固件工程**。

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
| **10 工具标准 MCP Server** | 原生 `pinbridge mcp`（stdio JSON-RPC 2.0），直接接入 **Antigravity (Gemini)** 及主流 Agent 客户端，读原理图、查冲突、改线、通电烧录验收、反向审代码全闭环 | [`mcp_server.py`](./src/pinbridge/mcp_server.py) |
| **交互与响应性能** | 异步环境探活 + 30s TTL 缓存 + mtime 增量 IR 缓存：工作台首屏总览 **25 ms**（较初版提速 150×），10.5 MB 真实 `.epro2` 二次构建 **34 ms**；PCB 2D 支持滚轮缩放与拖拽平移 | [`studio/app.py`](./src/pinbridge/studio/app.py) |

---

## 目标验收表（实时真机进度）

| 目标 ID | 验收项 | 权重 | 复现命令 | 机器判定标准 | 证据路径 | 当前状态 |
|---|---|---|---|---|---|---|
| G1 | 权威语义网表解析（`.eprj3` + `.epro2`） | 20% | `pinbridge inspect examples/esp32s3_ai_badge` | 9 套工程 18/18 文件原生 `format validate` 0 Error + 6 套真实复杂 `.epro2` 全通过 | [`format_validate_v4_1_126.json`](./acceptance_evidence/format_validate_v4_1_126.json) · [`v02_real_board_and_live_eco_verified.json`](./acceptance_evidence/v02_real_board_and_live_eco_verified.json) | ✅ 已通过 |
| G2 | 16 项硬规则拦截与真机 `SCH_Source*` 写回 | 25% | `pinbridge check examples/esp32s3_flash_power_fault --fix` | 真机 v4.1.126 自动放立创库电阻（`C23162`/`C23186`/`C25804`）并改线，4→0 / 3→0 冲突 + 7/7 破坏必抓 | [`live_cli_eco_v4_1_126.json`](./acceptance_evidence/live_cli_eco_v4_1_126.json) · [`v02_real_board_and_live_eco_verified.json`](./acceptance_evidence/v02_real_board_and_live_eco_verified.json) | ✅ 真机已通过 |
| G3 | BSP + 自检固件 PlatformIO 真编译 | 25% | `pinbridge build examples/esp32s3_ai_badge --compile` | ESP32-S3 / ESP32-C3 / STM32F103 三板卡 Ubuntu CI 实编退出码 `0` | [`platformio_ci_compile_verified.json`](./acceptance_evidence/platformio_ci_compile_verified.json) | ✅ 三板卡全绿 |
| G4 | 挪脚增量 Sync、跨主控迁移与 20 项规则回归 | 15% | `pytest -v` | 业务代码零覆盖 + 跨主控保留 + 20 项规则与破坏性用例全覆盖 | [`tests/test_pinbridge_e2e.py`](./tests/test_pinbridge_e2e.py) · [`tests/test_flash_power_v02.py`](./tests/test_flash_power_v02.py) | ✅ 29/29 全通过 |
| G5 | ≥ 10 家全球+国内大模型厂商评测 | 15% | `pinbridge eval --vendors openai,anthropic,google,grok,deepseek,moonshot,zhipu,siliconflow,volcengine,hunyuan` | ≥ 10 家独立厂商同版本同测试集自动化评测（含 SSE 流式与推理模型兼容） | [`eval_reports/summary.md`](./eval_reports/summary.md) | ✅ **10 / 10 全绿通过（40/40 用例 PASS）** |

---

## 真实官方与立创开源 `.epro2` 工程实测摘要

以下 6 套真实复杂工程（含嘉立创官方 292 器件最新量产参考板与立创开源平台高赞 `.epro2` 原文件）已在本地完成端到端解析、16 项规则校验与 7 项人为破坏实测（尊重原作者开源协议，第三方原文件仅在本地验证、未提交至本仓库）：

| 真实工程 | 识别主控 / 模式 | 器件 / 网络 / 总线 | PCB 尺寸 (mm) | 16 项规则检查结果 | 破坏性验证 |
|---|---|---|---|---|---|
| **嘉立创官方 `ESP32-S31` 复杂参考板** | `ESP32-S31` (`U1`) | **292 器件 / 238 网络 / 13 外设**（双 Type-C + `FUSB303` + `CH343P` + PMIC） | 真实量产板 | ✅ 通过（0 致命 · 0 误报 · Type-C CC/复位/串口全绿） | 跨 499Ω 串阻调换 `CH343P` TX/RX → 秒抓 `PB-UART-SWAP-011` |
| **`ESP-Ditto 滴豆` 扩展板**（立创开源） | 独立扩展板模式 | 14 器件 / 15 网络（Type-C 5.1kΩ + LED1 2kΩ 限流） | 迷你扩展板 | ✅ 通过（0 致命 · 0 误报 · `cc=ok`） | 拆 `R1` 5.1kΩ / 短接 `LED1` / `R5=10Ω` → 3/3 精准拦截 |
| **ESP-VoCat 喵伴 AI 萌宠**（乐鑫官方） | `ESP32-S3` (`U1`) | 87 器件 / 110 网络 / 5 总线 | `44.1 × 30.32` | ✅ 通过（0 致命 · 1 条 `GPIO46` Strapping 提醒） | 8 文件完整导出 |
| **ESP32-S3 86 盒开发板（带触摸）** | `ESP32-S3` (`U2`) | 82 器件 / 96 网络 / 3 总线 | `84.74 × 57.81` | ✅ 通过（0 冲突） | 8 文件完整导出 |
| **立创·地阔星 STM32F103C8T6 开发板** | `STM32F103C8T6` (`U1`) | 35 器件 / 52 网络 / 1 总线 | `53.34 × 22.86` | ✅ 通过（0 冲突） | 8 文件完整导出 |
| **高速无线 DAP 调试器** | `CH32V307VCT6` (`U2`) | 47 器件 / 84 网络 / 3 总线 | `38.23 × 27.39` | ✅ 通过（0 冲突） | 8 文件完整导出 |

---

## 快速开始

### 方式一：Windows 零门槛一键启动（推荐硬件工程师）
1. 下载或克隆本仓库后，直接双击根目录的 **[`PinBridge-一键启动.bat`](./PinBridge-一键启动.bat)**（首次运行自动建虚拟环境并安装依赖，之后秒开 `http://127.0.0.1:8765`）；
2. 如需在 **嘉立创EDA专业版** 顶部菜单一键唤起 PinBridge：打开嘉立创EDA专业版 → **设置 → 扩展 → 扩展管理器 → 导入** → 选择 **[`extensions/pinbridge-lceda-extension-v0.2.0.eext`](./extensions/pinbridge-lceda-extension-v0.2.0.eext)**；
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

# 执行电气约束检查并生成/执行真机 ECO 修复
pinbridge check examples/esp32s3_fault_strapping_i2c --fix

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

### 4. 作为 MCP Server 接入全主流 AI 客户端（10 大确定性硬件工具）
完整覆盖 **Google Antigravity (Gemini)、Cursor、Claude Code、OpenAI Codex、字节 Trae/豆包、腾讯 WorkBuddy/CodeBuddy、DeepSeek 通用 Harness（Cherry Studio / Cline）与嘉立创官方 Agent** 的复制即用配置与实战提问范例，详见：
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
暴露的 10 个工具：`pinbridge_doctor`、`pinbridge_list_projects`、`pinbridge_inspect_eprj3`、`pinbridge_check_conflicts`、`pinbridge_apply_eco`、`pinbridge_generate_firmware`、`pinbridge_sync_diff`、`pinbridge_migrate_mcu`、`pinbridge_audit_firmware`、`pinbridge_flash_bringup`。

---

## 项目分层目录结构

```text
PinBridge/
├── src/pinbridge/
│   ├── eda/             # 嘉立创EDA CLI探测、.eprj3/.epro2/.epru 解析、SCH_Source* 真机写回
│   ├── core/            # 语义网表 IR、20 项硬规则求解器、通电/烧录串口诊断、增量 Diff 与迁移
│   ├── agents/          # 冲突 ECO、PlatformIO BSP/自检固件、A4 评审单与防幻觉交接文档生成器
│   ├── eval/            # 多模型厂商同版本同测试集自动化评测 Harness
│   ├── mcp_server.py    # 标准 JSON-RPC 2.0 stdio MCP Server（10 工具）
│   └── studio/          # FastAPI 后端 + 松青沉金/柔白双主题单页硬件工作台
├── chips/               # 17 款主流 MCU 插件化约束 JSON 库（欢迎社区 PR 扩展）
├── examples/            # 9 套通过 v4.1.126 原生 format validate 零错误校验的 .eprj3 工程
├── docs/                # GitHub Pages 官方产品展示主页 (index.html)、MCP 指南与 Studio 实机截图
├── acceptance_evidence/ # 供评委与自动化脚本复核的机器验收证据 JSON
├── eval_reports/        # 多模型厂商实测日志与对比榜单
└── tests/               # 29 项端到端回归、通电烧录、器件降额、MCP 协议与 Studio API 测试
```

---

## 开源许可与共创

本项目采用 [MIT](./LICENSE) 协议开源。欢迎通过 [CONTRIBUTING.md](./CONTRIBUTING.md) 贡献更多国产与主流 MCU 芯片约束 JSON 与外设自检模板！
