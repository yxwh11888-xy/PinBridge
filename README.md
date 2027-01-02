<div align="center">
  <img src="./docs/images/pinbridge-logo.svg" width="68" height="68" alt="PinBridge Logo" />
  <h1>PinBridge</h1>
  <p><strong>面向嘉立创 EDA 专业版的原理图审板、自动改线与软硬协同工具</strong></p>
  <p>
    <a href="https://github.com/yxwh11888-xy/PinBridge/actions/workflows/ci.yml"><img src="https://github.com/yxwh11888-xy/PinBridge/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
    <a href="https://yxwh11888-xy.github.io/PinBridge/"><img src="https://img.shields.io/badge/在线展示页-GitHub%20Pages-1f7f5c.svg" alt="Showcase" /></a>
    <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-1f7f5c.svg" alt="MIT License" /></a>
    <a href="./pyproject.toml"><img src="https://img.shields.io/badge/Python-3.11%2B-2c4645.svg" alt="Python 3.11+" /></a>
  </p>
</div>

用 AI 辅助画原理图、或者赶进度改板时，嘉立创原厂 DRC 全绿并不代表板子回板能直接点亮——Type-C 的 CC 脚漏接 5.1kΩ 电阻（双头 C 线插上没电）、CH340 串口 TX/RX 没交叉、ESP32 启动脚被外设拉死、原理图挪了脚但固件里的宏没跟着改，这些隐蔽坑非常消耗时间。

**PinBridge** 直接读取嘉立创 EDA 专业版工程（`.eprj3` / `.epro2`），把**电气与引脚规则核验、大模型深度电路审查、嘉立创专业版 CLI 自动改线**以及**嵌入式固件引脚核对**串成一套本地工作流。它不替你从零画原理图，而是专心帮你在打样前把板子查干净、把能自动修的线改好、把固件引脚对上。

---

## 94 秒实机演示

[![PinBridge 94 秒实机演示](docs/assets/demo_video_poster.jpg)](https://yxwh11888-xy.github.io/PinBridge/#demo-video)

[在线观看 720p 演示（GitHub Pages）](https://yxwh11888-xy.github.io/PinBridge/#demo-video) ｜ [下载 1080p 原画视频（v0.5.0 Release）](https://github.com/yxwh11888-xy/PinBridge/releases/download/v0.5.0/PinBridge_v050_JudgeDemo_Final.mp4) ｜ [小红书实拍分享（星野Baox）](https://xhslink.com/o/AMaHDRbIU9M)

---

## 为什么做它，能帮你解决什么问题

- **拦住原厂 DRC 管不到的通电与烧录坑**：内置 20 条基于芯片手册和常见翻车经验写死的电气检查规则，覆盖 17 款常用主控（ESP32 系列、STM32、CH32V、RP2040、GD32、nRF52840 等）。专门查 Type-C 缺 5.1kΩ 下拉、复位脚短地、UART 没交叉、LDO 超耐压或带载不足、MLCC 耐压不够、CH340 V3 错接、STM32 `BOOT0` 悬空、启动脚/Flash 保留脚冲突等问题。在开源社区 132 器件的 `KyberLink` 千兆 PoE 主板网表上，直接抓出了 `USB1` 的 `CC1/CC2` 标记为 `NO_CONNECT` 导致的 C-to-C 线不供电隐患。
- **大模型深度审板只认工程实测网表，不猜引脚**：规则库管不到的模拟电路、运放增益削顶、电感饱和电流、芯片外设能力（比如 `STM32F103C8T6` 实际没有片内 DAC）交给大模型分析；同时程序会把模型给出的每条建议拿回真实网表核对（位号是否存在、引脚真实电平、器件间连通路径、板上到底有没有运放/CAN 等电路），凭空编出来的连线直接过滤，不误导人。
- **调用嘉立创 CLI 自动改线，每一步都有日志可回溯**：对能安全自动修的问题（补 5.1kΩ/4.7kΩ 电阻、交叉对调串口、挪开冲突引脚），通过嘉立创 EDA 专业版 CLI（`v4.1.126+`）的 `SCH_Source*` 接口在隔离副本里自动改图，并在落盘后执行原生 `format validate` 校验和二次复检，不覆盖原始工程。对于需要换芯片或重做电源拓扑的问题，只老老实实给出替代料号 BOM 和手工修改步骤，绝不假装能一键修好。
- **原理图改了，固件引脚不会偷偷跑偏**：核验通过后自动生成可编译的 PlatformIO BSP、上电冒烟自检固件、测试点排查清单与离线 A4 评审单；原理图挪脚改版后增量同步头文件，原样保留你自己写的 `src/user_app.cpp`；还能拿已有的 Arduino / ESP-IDF / CubeMX 固件代码反向比对最新原理图，精确定位漂移的引脚宏。

---

## 界面一览（PinBridge Studio）

| 通电与烧录故障拦截 + 一键改线 | 大模型深度电路审查与网表核对 |
|---|---|
| ![通电与烧录故障拦截](./docs/images/showcase_01_fault_eco.png) | ![大模型深度电路审查](./docs/images/studio_v04_deep_audit.png) |

| 已有固件引脚反向核对 | PCB 双面真实板框与测试点视图 |
|---|---|
| ![已有固件引脚反向核对](./docs/images/showcase_04_code_audit.png) | ![PCB 双面真实板框视图](./docs/images/studio_v04_pcb_dual_layer.png) |

---

## 核心功能

- **原理图语义解析与 20 条电气核验**：直读 `.eprj3` 文件夹工程和社区 `.epro2`（V3 `.epru`）单文件，提取主控引脚、电源轨、晶振拓扑、外设总线和 PCB 双面测试点坐标；没有主控的纯接口/扩展小板会自动切到板级电源与接口检查模式。
- **嘉立创专业版自动改图与防呆分级**：`.eprj3` 工程支持本机调用嘉立创 CLI 在安全副本里自动放置立创库常用电阻并改线；只读 `.epro2` 工程输出对应的改线脚本；换型或模拟拓扑重构类问题明确列出替代料号与手工修改清单。
- **软硬协同与串口冒烟排查**：一键生成 `board_pins.h`、`bsp_init.cpp`、`smoke_test.cpp` 与 `docs/PINOUT_HANDOFF.md`；支持原理图改版 Diff 同步、跨主控引脚重映射、已有固件代码反审，以及 115200bps 上电串口日志诊断。
- **多种使用入口**：本地中文 Web 工作台（`PinBridge Studio`）、嘉立创 EDA 专业版扩展插件（`.eext`）、命令行 CLI（支持输出 JUnit XML 接入 GitHub Actions），以及标准 14 工具 MCP Server 与 Agent Skill。

---

## 快速上手

### 方式一：直接下载便携包（推荐，60 秒打开工作台）

从 [GitHub Releases v0.5.0](https://github.com/yxwh11888-xy/PinBridge/releases/tag/v0.5.0) 下载对应系统压缩包：

1. **Windows 零安装便携包**：下载 [`PinBridge-v0.5.0-Windows-Portable.zip`](https://github.com/yxwh11888-xy/PinBridge/releases/download/v0.5.0/PinBridge-v0.5.0-Windows-Portable.zip)（内置 Python 3.12 运行时和全部依赖，无需本机安装 Python）。解压后双击 `Launch_PinBridge_Studio.bat`，程序会自动找一个空闲端口（`8765–8772`）并打开浏览器工作台；命令行可直接运行 `.\pinbridge.bat check examples\stm32f103_industrial_node`。
   - 如果直接克隆了本仓库源码，在 Windows 下也可以双击根目录的 [`PinBridge-一键启动.bat`](./PinBridge-一键启动.bat)（需本机 Python 3.11+，首次运行自动建 `.venv` 并支持国内镜像回退）。
2. **macOS 启动包**：下载 [`PinBridge-v0.5.0-macOS-Portable.zip`](https://github.com/yxwh11888-xy/PinBridge/releases/download/v0.5.0/PinBridge-v0.5.0-macOS-Portable.zip)（需本机已安装 Python 3.11+）。解压后首次运行在 Finder 右键 `Launch_PinBridge_Studio.command` → **打开**，脚本会自动创建虚拟环境并打开工作台。
3. **嘉立创 EDA 专业版插件（可选）**：下载 [`pinbridge-lceda-extension-v0.5.0.eext`](https://github.com/yxwh11888-xy/PinBridge/releases/download/v0.5.0/pinbridge-lceda-extension-v0.5.0.eext)（仓库内同步保留在 [`extensions/`](./extensions/pinbridge-lceda-extension-v0.5.0.eext)），在嘉立创专业版进入 **设置 → 扩展 → 扩展管理器 → 导入**。启用后顶部菜单栏会出现「PinBridge」入口，自动探测 `8765–8772` 端口直连本地 Studio。

### 方式二：从源码安装（CLI / 开发 / CI）

需要 Python 3.11+：

```powershell
# Windows PowerShell
git clone https://github.com/yxwh11888-xy/PinBridge.git
cd PinBridge
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
# 如需本地调用 PlatformIO 交叉编译或烧录：pip install -e ".[flash]"
```

```bash
# macOS / Linux
git clone https://github.com/yxwh11888-xy/PinBridge.git
cd PinBridge
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
# 如需本地调用 PlatformIO 交叉编译或烧录：pip install -e ".[flash]"
```

启动本地可视化工作台：

```bash
pinbridge studio
```

### 常用 CLI 命令

```bash
pinbridge doctor                                                    # 检查嘉立创 CLI 与 PlatformIO 环境
pinbridge inspect examples/stm32f103_industrial_node                # 解析原理图网表、供电轨与晶振拓扑
pinbridge check examples/esp32s3_flash_power_fault                  # 运行 20 条电气与通电/烧录核验
pinbridge check examples/esp32s3_flash_power_fault --fix --live     # 本机调用嘉立创 CLI 在副本中自动改线
pinbridge check examples/stm32f103_industrial_node --junit out.xml  # 输出 JUnit XML，可接入 GitHub Actions
pinbridge deep-audit examples/stm32f103_sensor_node                 # 大模型深度电路审查 + 网表交叉核对
pinbridge build examples/esp32s3_ai_badge --out ./out_fw --compile  # 生成 BSP + 上电冒烟固件并编译
pinbridge sync examples/esp32s3_ai_badge examples/esp32s3_ai_badge_rev2 --out ./out_fw --compile
pinbridge migrate examples/stm32f103_sensor_node --target ESP32-C3 --out ./out_c3 --compile
pinbridge audit-fw examples/esp32s3_ai_badge ./out_fw/include/board_pins.h
pinbridge verify-log examples/esp32s3_ai_badge --log ./serial.log   # 校验 115200bps 上电串口日志
pinbridge report examples/esp32s3_ai_badge --out review.html        # 导出离线 A4 打样前评审单
```

### 接入 AI 编程助手（MCP + Skill）

在 Cursor、Claude Code、Codex、Antigravity、Trae 等客户端的 MCP 配置里加上：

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

网表解析、20 条规则核验、副本改线、固件生成、改版同步、代码反审等确定性工具全部在本地执行，**不需要额外配置 API Key**；只有显式调用服务端大模型深度审查或驱动合成时才使用你自己的模型 Key。完整配置步骤见 [`docs/MCP_INTEGRATION_GUIDE.md`](./docs/MCP_INTEGRATION_GUIDE.md) 和 [`skills/pinbridge/SKILL.md`](./skills/pinbridge/SKILL.md)。

---

## 3 个开箱即跑的实战例子

装好 `pip install -e ".[dev]"` 后，下面 3 个例子**默认均可离线运行**（不要求安装嘉立创 EDA，也不要求配置外部大模型 Key）；仅「真机 CLI 改线」这一步需要 Windows 本机安装嘉立创 EDA 专业版 `v4.1.126+`。

### 例子 1：故障板排雷拦截（离线）＋ 可选嘉立创真机自动改线

```bash
pinbridge check examples/esp32s3_flash_power_fault
```

预期结果（退出码 `1`，同时在执行 `pinbridge build` 时会自动阻止生成固件）：

```text
         PinBridge 硬件冲突体检 — esp32s3_flash_power_fault (ESP32-S3)
┌──────────────────┬──────────┬─────────────┬────────────────────────────────────────────┐
│ 规则码           │ 级别     │ 器件/引脚   │ 问题说明（摘要）                           │
├──────────────────┼──────────┼─────────────┼────────────────────────────────────────────┤
│ PB-USBC-CC-009   │ CRITICAL │ J1 / -      │ USB Type-C J1 的 CC 引脚缺失合规 5.1kΩ 对地下拉电阻 │
│ PB-RST-010       │ CRITICAL │ U1 / EN     │ 主控复位脚 EN 被直连到地（通电永久锁死无法启动/烧录） │
│ PB-UART-SWAP-011 │ CRITICAL │ U2 / GPIO43 │ 烧录串口桥 U2(CH340C_USB_UART) 的 TX/RX 接反（烧录必失联） │
└──────────────────┴──────────┴─────────────┴────────────────────────────────────────────┘
拦截到 3 个致命软硬/通电/烧录冲突（0 个警告），已阻断固件生成，请执行受控 ECO 修复后再编译烧录。
```

如果你本机装有 Windows 版嘉立创 EDA 专业版 `v4.1.126+`，可以直接加 `--fix --live` 体验真机在隔离副本里自动补电阻和改线（没有装 EDA 时去掉 `--live` 可跑离线副本修补）：

```bash
pinbridge check examples/esp32s3_flash_power_fault --fix --live
```

预期结果：调用 `lceda-pro` 在副本里自动补齐 CC1/CC2 的 `5.1kΩ` 下拉、修复 `EN` 复位上拉并交叉对调 UART TX/RX，重读复验致命问题 `3 → 0`，原生 `format validate` 通过（`0 Error / 0 Warning`，退出码 `0`）。归档日志见 [`acceptance_evidence/live_cli_eco_v4_1_126.json`](./acceptance_evidence/live_cli_eco_v4_1_126.json)。

### 例子 2：健康工程网表解析与固件 BSP 生成

```bash
pinbridge build examples/esp32s3_ai_badge --out ./out_fw
```

预期结果（退出码 `0`，在 `./out_fw` 目录生成 9 个工程与交接文件）：

```json
{
  "output_dir": ".../out_fw",
  "mcu_chip": "ESP32-S3",
  "board": "esp32-s3-devkitc-1",
  "generated_files": [
    "platformio.ini",
    "include/board_pins.h",
    "src/bsp_init.h",
    "src/bsp_init.cpp",
    "src/smoke_test.cpp",
    "src/user_app.cpp",
    "docs/SMOKE_CHECKLIST.md",
    "docs/PINOUT_HANDOFF.md",
    "flash_board.bat"
  ],
  "compile_attempted": false
}
```

如果安装了 PlatformIO（`pip install -e ".[flash]"`），追加 `--compile` 会直接跑真实交叉编译。

### 例子 3：原理图改版增量同步与离线回归测试

先用例子 2 生成 `./out_fw`，再模拟原理图挪脚并新增 SPI Flash 后同步固件：

```bash
pinbridge sync examples/esp32s3_ai_badge examples/esp32s3_ai_badge_rev2 --out ./out_fw
```

预期结果（退出码 `0`）：自动识别改版前后的引脚差异并刷新 `include/board_pins.h` 与初始化代码，同时逐字节保留用户自定义业务文件 `src/user_app.cpp`。

也可以直接运行完整离线测试集验证本机环境：

```bash
pytest -q
```

预期结果：退出码 `0`、`0 failed`（若本机装了 `node`，会一并运行嘉立创 `.eext` 扩展的 JS 回归测试）。

---

## 已验证可用的模型

PinBridge 默认配置（[`config/providers.example.yaml`](./config/providers.example.yaml)）采用 `default_provider: auto`：你配置了哪家官方 API Key（例如 `SILICONFLOW_API_KEY`、`DEEPSEEK_API_KEY`、`ZHIPU_API_KEY`、`VOLCENGINE_API_KEY`），就会直连对应的官方端点，不会默认切到第三方中转；同时也支持本地离线 **Ollama** 和任意标准 **OpenAI 兼容端点**（通过 `--provider custom_relay` 显式指定）。

目前已完成 **3 家官方直连 API** 的全流程自动实测（覆盖 4 套固定样例板核验、3 套故障板自动修复闭环和深度电路审查），更多厂商的官方直连复测正在陆续补齐：

| 服务商（官方直连 API） | 实测模型 | 全流程结果 | 原始评测日志 |
|---|---|---|---|
| 硅基流动（SiliconFlow） | `Qwen/Qwen2.5-7B-Instruct` | 通过（441s） | `eval_reports/siliconflow/result.json` |
| 字节火山方舟（豆包） | `doubao-seed-2-1-lite-260915` | 通过（3100s） | `eval_reports/volcengine/result.json` |
| 智谱 AI（GLM） | `glm-4-flash` | 通过（222s） | `eval_reports/zhipu/result.json` |

除了上述官方直连记录，我们也在 OpenAI 兼容通道上做过 DeepSeek、Kimi、GLM、混元、Claude、Gemini、Grok 等多模型兼容性横评，并把通过项和失败原因都如实留档（不计入官方直连统计）。完整的模型配置说明、实测细节与复现命令见 [`docs/model-compatibility.md`](./docs/model-compatibility.md) 和原始报告 [`eval_reports/summary.md`](./eval_reports/summary.md)。

---

## 当前验证进展与已知限制

| 工程能力 | 当前状态 | 复现命令 | 实测说明与数据 |
|---|---|---|---|
| **复杂原理图语义网表解析** | 已完成 | `pinbridge inspect examples/stm32f103_industrial_node`<br>`pytest tests/test_ir_crystal_and_schema.py` | 内置 13 套 `.eprj3` 工程（含 4 套带独立晶振与多外设的复杂板），全部通过 JSON Schema 校验及嘉立创 `v4.1.126` 原生 `format validate` 0 Error / 0 Warning（[`format_validate_v4_1_126.json`](./acceptance_evidence/format_validate_v4_1_126.json)、[`complex_eprj3_verified.json`](./acceptance_evidence/complex_eprj3_verified.json)）；另归档 12 套开源 `.epro2` 真板实测记录（[`real_oshwhub_boards_verified.json`](./acceptance_evidence/real_oshwhub_boards_verified.json)、[`v02_real_board_and_live_eco_verified.json`](./acceptance_evidence/v02_real_board_and_live_eco_verified.json)）。 |
| **电气冲突拦截与嘉立创真机改线** | 已完成 | `pinbridge check examples/esp32s3_flash_power_fault --fix --live` | 致命冲突退出码 `1` 并阻断固件生成；本机嘉立创 `v4.1.126` 真机 `SCH_Source*` 改线归档覆盖 4 套故障板，改后复验致命数均归零且通过原生格式校验（[`live_cli_eco_v4_1_126.json`](./acceptance_evidence/live_cli_eco_v4_1_126.json)）。 |
| **可编译冒烟固件与实板串口验证** | 已完成 | `pinbridge build examples/esp32s3_ai_badge --out ./out_fw --compile`<br>`pinbridge verify-log examples/esp32s3_ai_badge acceptance_evidence/real_hardware_smoke_log.txt` | [GitHub Actions CI](./.github/workflows/ci.yml) 每次提交都会实跑 ESP32-S3 / ESP32-C3 / STM32F103 三平台 PlatformIO 编译；另在真实 `ESP32-S3-DevKitC-1` 开发板（`COM5`）完成烧录并抓取完整串口日志（[`real_hardware_smoke_log.txt`](./acceptance_evidence/real_hardware_smoke_log.txt) / [`real_hardware_smoke_verified.json`](./acceptance_evidence/real_hardware_smoke_verified.json)，因裸板未接外置 OLED，工具如实标出 `MISSING`）。 |
| **改版增量同步与跨主控迁移** | 已完成 | `pinbridge sync examples/esp32s3_ai_badge examples/esp32s3_ai_badge_rev2 --out ./out_fw --compile`<br>`pinbridge migrate examples/stm32f103_sensor_node --target ESP32-C3 --compile` | CI 持续验证 `sync --compile`（含 `src/user_app.cpp` 前后 SHA-256 逐字节一致校验）与 `STM32F103 → ESP32-C3` 跨主控迁移编译。 |
| **多模型官方直连兼容性** | 持续推进（3 家官方已测） | `pinbridge eval --vendors siliconflow,volcengine,zhipu --ablation both` | 已归档 3 家官方直连 API 与多组 OpenAI 兼容端点横评；待后续在统一版本下继续补齐更多独立官方厂商接口（详见 [`docs/model-compatibility.md`](./docs/model-compatibility.md)）。 |

**使用前请了解这些边界**：

1. **不做零起点画图，PCB 目前只读**：PinBridge 专注审板排雷、副本改线与软硬协同，不会从一句话直接生成原理图或 PCB 布线；PCB 侧只读取板框、器件位置和测试点，不修改 PCB 文件。
2. **`.epro2` 单文件只读**：导入社区 `.epro2` 工程时可以完整做规则体检、深度审查和固件生成，但改线只输出嘉立创 `SCH_Source*` 脚本，不直接覆写 `.epro2` 原包（在嘉立创里另存为 `.eprj3` 即可自动改线）。
3. **跨主控迁移范围有限**：`migrate` 目前处理总线角色配对、安全 GPIO 重选与基础 BSP 生成，不包含完整时钟树（PLL）、DMA 和 NVIC 中断重配；不同架构的复杂外设驱动仍需人工复核。
4. **编译覆盖范围**：CI 目前自动验证 ESP32-S3 / ESP32-C3 / STM32F103 三个平台的 PlatformIO 编译，其他内置芯片（如 RP2040 / CH32V307 / nRF52840 / STM32F411）已完成规则库与网表解析，尚未在 CI 上跑实机交叉编译；ESP32-S31 目前仅支持解析与审板。

---

## 项目目录结构

```text
PinBridge/
├── src/pinbridge/           # 核心代码：网表解析 (eda/)、规则与同步引擎 (core/)、AI 审板与固件生成 (agents/)、Studio 与 MCP
├── chips/                   # 17 款 MCU 引脚与电气约束定义（JSON Schema 校验）
├── examples/                # 13 套内置嘉立创 .eprj3 示例工程（涵盖正常板、故障板、晶振复杂板与改版对照）
├── extensions/              # 嘉立创 EDA 专业版扩展插件源码与打包好的 .eext
├── skills/pinbridge/        # 适配 AI 编程助手的三文档 Agent Skill 与审板检查清单
├── docs/                    # GitHub Pages 展示页、MCP 接入指南、模型兼容说明与实机截图
├── acceptance_evidence/     # 真机 CLI 校验、实板串口冒烟与开源板测试留档
├── eval_reports/            # 多模型实测原始 JSON 与汇总报告
├── scripts/                 # 一键启动器与 Windows/macOS 便携包构建脚本
└── tests/                   # 200+ 项自动化单元测试与回归测试
```

---

## 反馈、参与贡献与开源协议

- **反馈与免费审板**：试用过程中遇到真问题拦截、误报建议，或希望支持新的国产/主流 MCU，欢迎在 [GitHub Issues](https://github.com/yxwh11888-xy/PinBridge/issues/new/choose) 留言（提反馈只需脱敏截图或规则码，请勿上传含商业机密的原工程）。
- **参与共建**：芯片约束与外设模板均已解耦为结构化 JSON，欢迎参考 [`CONTRIBUTING.md`](./CONTRIBUTING.md) 提交 PR。
- **开源协议**：本项目基于 [MIT License](./LICENSE) 开源。

---

<sub>PinBridge 为第三方开源社区工具，基于嘉立创 EDA 专业版 CLI API 与开放工程格式构建，非嘉立创官方产品。本项目参与 `#嘉立创EDA AI生态热身赛` `#嘉立创EDA CLI API AI硬件开发工具生态热身赛`。</sub>
