<div align="center">
  <img src="./docs/images/pinbridge-logo.svg" width="72" height="72" alt="PinBridge Logo" />
  <h1>PinBridge v0.4.0 — 面向嘉立创EDA的神经符号软硬协同 AI Agent</h1>
</div>

[![CI](https://github.com/yxwh11888-xy/PinBridge/actions/workflows/ci.yml/badge.svg)](https://github.com/yxwh11888-xy/PinBridge/actions/workflows/ci.yml)
[![Showcase](https://img.shields.io/badge/Showcase-GitHub%20Pages-1f7f5c.svg)](https://yxwh11888-xy.github.io/PinBridge/)
[![License: MIT](https://img.shields.io/badge/License-MIT-1f7f5c.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-2c4645.svg)](./pyproject.toml)
[![Hard Rules: 20](https://img.shields.io/badge/Hard%20Rules-20-c9972e.svg)](./src/pinbridge/core/solver.py)

> **展示主页**：https://yxwh11888-xy.github.io/PinBridge/ ｜ **仓库**：https://github.com/yxwh11888-xy/PinBridge
> **参赛话题**：`#嘉立创EDA AI生态热身赛` `#嘉立创EDA CLI API AI硬件开发工具生态热身赛`

---

## 一句话看懂 PinBridge

**EDA 原厂 DRC 全绿，不等于上电不烧板、插 C 线有电、固件引脚不跑偏。**

深度接入**嘉立创EDA专业版 CLI（v4.1.126+）**，直读 `.eprj3` 与 `.epro2`（V3 `.epru`），提供 **CLI + 中文工作台 Studio + `.eext` 扩展 + 14 工具 MCP + 三文档 Skill**。锁定垂直边界：**打样前审板（20 硬规则 + AI 深审 Gate 1–4）＋ 真机 `SCH_Source*` 受控 ECO ＋ 固件生成/反审/冒烟验收**，专揪“原厂放行但物理必翻车”的坑，不从零替你画图。

### 三个已验证的硬案例（证据可查）

- **开源 PoE 板插 C 线 0V（仓库 JSON 可查）**：GitHub `MC-XiaoHei/KyberLink`（132 器件/188 网络）原厂 DRC **0 报错**，但 `USB1` 的 `CC1/CC2` 被 `NO_CONNECT` 悬空，C-to-C 线检测不到 Rd、`VBUS=0V`，命中 **`PB-USBC-CC-009`**（[`证据 JSON`](./acceptance_evidence/v02_real_board_and_live_eco_verified.json) → `wild_bug_caught`）。
- **规则外 4 项硬伤 + 拦住 AI 自身幻觉**：立创 `STM32 CAN 可调电源板` 20 条规则 **0 致命**，AI 深审揪出 **`F103C8T6` 无片内 DAC**、**`MCP6002` 2× 削顶 `OPA548T.ILIM`**、**`330µH` 电感饱和**、**`PB8/PB9 CAN1_REMAP`**；编造的 `CANH/CANL→24V` 连线被 **Gate 3** 拦截。
- **真机 `SCH_Source*` 改线闭环**：3 套故障板在嘉立创 `4.1.126` 真机（`live_lceda_cli`）自动放立创库电阻改线：`5→0`、`3 crit→0(+1 warn)`、`3→0`，post-ECO `format validate` 全 **0/0**（单套 6.0–6.7s，[`证据 JSON`](./acceptance_evidence/live_cli_eco_v4_1_126.json)）。

---

## 10 秒看懂：原厂 DRC vs PinBridge L1 / L2 / L3

| 维度 | 嘉立创原厂 DRC | PinBridge L1（20 条红线 + 真机写回） | PinBridge L2（AI 深审 + Gate 1–4） | PinBridge L3（14 工具 MCP + Skill） |
|---|---|---|---|---|
| **定位** | 查间距/线宽/基础 ERC：图画得规不规范？ | 程序硬算电气红线：上电/通信/烧录会不会翻车？ | 规则外模拟/选型审查：芯片能力与电路对不对？ | 软硬协同落地：固件对不对、烧进去能不能跑？ |
| **典型捕获（原厂放行）** | —（这些不在原厂 ERC 规则内） | CC 缺 5.1kΩ、UART 未交叉、LDO 耐压/带载不足、BOOT0 悬空、MLCC 耐压、CH340 V3 等 20 类 | `F103C8T6` 无 DAC、运放削顶、电感饱和、`CAN1_REMAP` 等规则外硬伤 | `FW-DRIFT-001` 引脚宏漂移；`verify-log` 区分 `bus 0 device` 通过与 `found 0 device` 失败 |
| **防幻觉与可信** | 纯几何规则，无幻觉，不懂物理语义 | 纯 Python 硬算（0.1s 级），规则 ID 与网表证据可复核 | 多跳网表真值注入 + Gate 1–4：消融 **6 探针拦 5 幻觉**（Gate 4 拦 2 幻影子系统），1 真硬伤保留 | 确定性工具结构化返回 + A/B/C 分级：改不了的换型/功率重构给 BOM 与手工清单，不吹“自动修好” |
| **交付闭环** | 只标错不改线 | 真机 `SCH_Source*` 写回并二次复验 0/0 | A 改线 / B 出脚本 / C 出 BOM 与手工清单；3 轮反审自愈 | MCP 确定性工具免 Key 直跑；`--compile` 真编译；115200bps 冒烟诊断 |

---

## 立项书 G1–G5 验收对齐表（权重：G1 20% / G2 25% / G3 25% / G4 15% / G5 15%）

> 权重严格对齐立项书 20 / 25 / 25 / 15 / 15；G6（MCP + Skill 生态）为附加生态项，**不占权重**。只写可审计证据，未达标项直接写明。

| 目标（权重） | 立项书验收口径 | 复现命令 | 机器证据与当前状态 |
|---|---|---|---|
| **G1 权威语义网表解析（20%）** | ≥4 个真实 `.eprj3` 提取主控引脚、电源轨、晶振与外设总线拓扑，IR 通过 JSON Schema 校验 | `pinbridge inspect examples/esp32s3_ai_badge`<br>`pytest tests/test_ir_crystal_and_schema.py` | `schemas/semantic_netlist_ir.schema.json`（Draft 2020-12）+ IR `crystals`（频率 Hz、`hse`/`lse`/`xtal`/`clock_in` 域、负载电容/串阻追踪）与 `role=crystal` 已补齐，**9/9 内置 `.eprj3` 过 Schema**；原生 `format validate` 9 套/18 文件全 **0 Error / 0 Warning**（`4.1.126.e878aa07`，[`证据 JSON`](./acceptance_evidence/format_validate_v4_1_126.json)）；12 套真实板有仓库 JSON 证据。 |
| **G2 冲突拦截与真机写回（25%）** | 注入故障 100% 拦截阻断固件；`lceda-pro` `SCH_Source*` 副本写回后二次归零 | `pinbridge check examples/esp32s3_flash_power_fault --fix --live` | 致命冲突未过门禁即阻断固件；真机 `live_lceda_cli` 写回 `5→0` / `3 crit→0(+1 warn)` / `3→0`，post-ECO `format validate` 全 0/0（[`证据 JSON`](./acceptance_evidence/live_cli_eco_v4_1_126.json)）；`.epro2` 只读降级出脚本。 |
| **G3 冒烟固件与编译闭环（25%）** | 生成引脚映射、驱动、冒烟固件与测试点导引，PlatformIO/GCC 编译退出码 0 | `pinbridge build examples/esp32s3_ai_badge --compile` | 提交 `ec1efb7` 的 CI run [`51373892779`](https://github.com/yxwh11888-xy/PinBridge/actions/runs/51373892779) **4/4 全绿**，ESP32-S3 / ESP32-C3 / STM32F103 编译退出码 0（[`证据 JSON`](./acceptance_evidence/platformio_ci_compile_verified.json)）。生成 `board_pins.h`、`smoke_test.cpp`、`PINOUT_HANDOFF.md`、`flash_board.bat`，支持 `user_app.cpp` 反审自愈。 |
| **G4 挪脚 Patch 与迁移（15%）** | IR Diff、最小 Patch 保护用户代码、跨主控迁移并自动重跑交叉编译退出码 0 | `pinbridge sync <base> <new> --out ./out_fw --compile`<br>`pinbridge migrate <src> --target ESP32-C3 --compile` | `sync`/`migrate` 均透传 `run_compile` 至 PlatformIO（失败非零；未装 pio 明示非编译失败）；`user_app.cpp` 按字节保留，迁移按芯片 JSON 总线角色配对与原子重映射，未建模芯片报错（范围见文末第 4 条）。 |
| **G5 ≥10 家独立厂商实测（15%）** | 同一版本、同一 4 案例自动实测通过 ≥10 家独立主流模型厂商，输出模型名/版本/命令/日志 | `pinbridge eval --vendors siliconflow,volcengine --ablation both` | **未达 ≥10 家官方目标（官方 3/3 PASS，距目标 3/10；Relay 9/14 PASS 另榜公开）**：<br>**官方主榜（`source=official`，`official_openai_compatible`，3/3 PASS）**：硅基流动 `Qwen/Qwen2.5-7B-Instruct`（`2e86107`，441.33s，发现 2 项/过滤幻觉 0 处）、字节火山方舟 `doubao-seed-2-1-lite-260915`（`2e86107`，3099.7s，发现 4 项/过滤幻觉 0 处）、智谱 AI `glm-4-flash`（归档 `fc4446b`，222.05s，发现 3 项/过滤幻觉 1 处），均通过 4 案例反幻觉 + Guarded ReAct 闭环 + AI 深审核验。<br>**Relay 兼容性横评（`source=relay`，非官方 API，不计入官方 3/10）**：共 14 项 **9/14 PASS**、5 项 FAIL（均如实标注原因）；另有 `v0.1.0` 早期连通记录 **6 项**单独归档不混算（总计 23 份报告）。**诚实可追溯边界**：(a) 硅基流动与火山方舟已于 `2e86107` 复测，其中 `git_dirty: true` 系当时未跟踪的 `eval_reports/.eval_run.lock` 导致（已于 `70ea461` 忽略）；智谱 AI 仍为 `fc4446b` 归档官方记录；(b) Gemini 中转归档记录 `20207ed`，而 `_prepare_openai_messages` 合入于 `a835e52`；(c) **其余 7 家独立官方 API、全量冻结 SHA 复测与真实 MCU 板烧录/串口冒烟日志仍待补齐**。详见 [`eval_reports/summary.md`](./eval_reports/summary.md) §一（官方）、§二（Relay）、§四（历史）。 |

---

## 3 分钟跑起来

### 方式一：Windows 一键启动 + 嘉立创扩展（推荐）

1. 解压发布包（或克隆仓库）后双击 **[`PinBridge-一键启动.bat`](./PinBridge-一键启动.bat)**：自动建 `.venv` 安装依赖（默认 PyPI 失败自动切**清华 / 阿里云**镜像），默认打开 `http://127.0.0.1:8765`。端口占用自动回退（口径见文末第 5 条）。
2. 嘉立创专业版 → **设置 → 扩展 → 扩展管理器 → 导入** → 选择 **[`extensions/pinbridge-lceda-extension-v0.4.0.eext`](./extensions/pinbridge-lceda-extension-v0.4.0.eext)**。点击顶部 `PinBridge` 菜单会先探活 `8765`，未启动 Studio 时给出明确中文提示。
3. 重建发布包：`python scripts/build_release_bundle.py`。

### 方式二：命令行与模型配置（开发者）

```bash
python -m venv .venv && .venv\Scripts\Activate.ps1    # Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"                                # pytest / ruff / jsonschema
# 本地真实交叉编译或烧录再装：pip install -e ".[flash]"
```

`providers.example.yaml` 默认 `default_provider: auto`：设 `SILICONFLOW_API_KEY` 或 `DEEPSEEK_API_KEY` 即自动选官方厂商（不默认落中转站）。中转站须用 `--provider custom_relay`（配 `PINBRIDGE_API_BASE`/`PINBRIDGE_API_KEY`/`PINBRIDGE_MODEL`）显式选用，显式 `provider_id` 绝不静默切换。

### 常用 CLI 速查

```bash
pinbridge doctor                                         # EDA 版本与 pio 探活
pinbridge inspect examples/esp32s3_ai_badge              # 语义网表 IR（含晶振）
pinbridge check examples/esp32s3_fault_strapping_i2c --fix --live   # 拦截+真机 ECO
pinbridge deep-audit examples/stm32f103_sensor_node      # AI 深审（Gate 1–4）
pinbridge agent examples/esp32s3_flash_power_fault       # ReAct 全闭环
pinbridge synth-drivers examples/esp32s3_ai_badge --out ./out_fw   # 驱动合成+反审
pinbridge build examples/esp32s3_ai_badge --out ./out_fw --compile # BSP+冒烟编译
pinbridge sync examples/esp32s3_ai_badge examples/esp32s3_ai_badge_rev2 --out ./out_fw --compile
pinbridge migrate examples/stm32f103_sensor_node --target ESP32-C3 --out ./out_c3 --compile
pinbridge audit-fw examples/esp32s3_ai_badge ./out_fw/include/board_pins.h # 引脚反审
pinbridge report examples/esp32s3_ai_badge --out review.html        # A4 评审单
pinbridge flash examples/esp32s3_ai_badge --dry-run      # 烧录命令预览
pinbridge verify-log examples/esp32s3_ai_badge --log ./serial.log   # 串口冒烟验收
pinbridge eval --vendors <id1,id2> --ablation both       # 多模型消融评测
```

旧命令对照：`run` → `agent`、`fix --apply` → `check ... --fix`、`generate` → `build`、`user_app.c` → `src/user_app.cpp`。

### 接入 14 工具 MCP 与三文档 Skill

```json
{ "mcpServers": { "pinbridge": { "command": "pinbridge", "args": ["mcp"] } } }
```

14 工具覆盖 doctor/列工程/解析 IR/20 规则检查/AI 深审/受控 ECO/自然语言 ECO/BSP 生成/驱动合成/改版 Diff/跨核迁移/固件反审/烧录冒烟/ReAct 全闭环。配置与全量工具名见 [`docs/MCP_INTEGRATION_GUIDE.md`](./docs/MCP_INTEGRATION_GUIDE.md) 与 [`skills/pinbridge/`](./skills/pinbridge/SKILL.md)。

**“零 API MCP”口径**：接入本机 Agent（Antigravity / Claude Code / Cursor / Codex）后，其自带模型可直接调用解析、20 规则检查、ECO、BSP、反审、Diff 等**零 LLM Key 运行的确定性工具**完成深审，无需另购模型额度；仅显式调用服务端 LLM 推理的工具才用你自己的模型 Key。

---

## 3 个一键复现测试案例（安装步骤 + 运行命令 + 预期输出）

以下 3 个案例均已在 `.venv` 实测验证。**案例 1A、案例 2、案例 3 均为纯离线可跑，无需安装嘉立创 EDA 客户端，也不依赖外部 LLM Key**；仅案例 1B 的真机 `SCH_Source*` 写回需要 Windows 本机安装嘉立创 EDA 专业版 `v4.1.126+`。

### 安装步骤

```bash
git clone https://github.com/yxwh11888-xy/PinBridge.git
cd PinBridge
python -m venv .venv
# Windows PowerShell 激活：
.venv\Scripts\Activate.ps1
# Linux / macOS 激活：source .venv/bin/activate
pip install -e ".[dev]"
```

### 测试案例 1：故障板扫雷拦截（离线免 EDA）＋ 可选本机真机 CLI 写回

**1A. 离线免 EDA（任意系统可直接运行，检验 3 项致命冲突拦截与固件门禁阻断）**

```bash
pinbridge check examples/esp32s3_flash_power_fault
```

预期终端输出摘要（退出码 `1`，自动阻断带病生成固件）：

```text
         PinBridge 硬件冲突体检 — esp32s3_flash_power_fault (ESP32-S3)
┌──────────────────┬──────────┬─────────────┬─────────────────────────────────┐
│ 规则码           │ 级别     │ 器件/引脚   │ 问题说明                        │
├──────────────────┼──────────┼─────────────┼─────────────────────────────────┤
│ PB-USBC-CC-009   │ CRITICAL │ J1 / -      │ USB Type-C J1 的 CC 引脚缺失合规 5.1kΩ 对地下拉电阻（C-to-C 线插电无供电） │
│ PB-RST-010       │ CRITICAL │ U1 / EN     │ 主控复位脚 EN 被直连到地（通电永久锁死无法启动） │
│ PB-UART-SWAP-011 │ CRITICAL │ U2 / GPIO43 │ 烧录串口桥 U2(CH340C_USB_UART) 的 TX/RX 接反（未交叉连接，串口烧录必失败） │
└──────────────────┴──────────┴─────────────┴─────────────────────────────────┘
拦截到 3 个致命软硬/通电/烧录冲突（0 个警告），已阻断固件生成，请执行受控 ECO 修复后再编译烧录。
```

**1B. 可选：Windows 本机装有嘉立创 EDA 专业版 `v4.1.126+` 时的真机 CLI 受控写回**

```bash
# 真机调用 lceda-pro.exe SCH_Source* API 在安全副本上写回（未装 EDA 时去掉 --live 可跑离线安全副本 ECO）
pinbridge check examples/esp32s3_flash_power_fault --fix --live
```

预期终端输出摘要（实测机器证据见 [`acceptance_evidence/live_cli_eco_v4_1_126.json`](./acceptance_evidence/live_cli_eco_v4_1_126.json)）：

```text
受控 ECO 已执行（模式：live_lceda_cli）：
  - editorVersion: 4.1.126，在隔离副本应用 4 项 SCH_Source* ECO（补齐 USBC_CC1/CC2 5.1kΩ 下拉、修复 MCU_EN_RST 10kΩ 上拉、交叉对调 UART TX/RX），实测耗时约 6.7s（6671ms）
二次复验结果：通过体检，0 个致命冲突（3 → 0），退出码 0；原生 format validate 校验 P1.esch2 为 0 Error / 0 Warning。
```

### 测试案例 2：健康工程语义网表解析 + 固件 BSP 生成（离线免 EDA）

```bash
pinbridge build examples/esp32s3_ai_badge --out ./out_fw
```

预期终端输出摘要（退出码 `0`，并在 `./out_fw` 目录生成 9 个工程与交接文件）：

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
  "compile_attempted": false,
  "smoke_checklist": [ "... 7 步上电前/限流上电/TP1–TP4 坐标核查清单 ..." ]
}
```

> 如本机已安装 PlatformIO（`pip install -e ".[flash]"`），可追加 `--compile` 触发真实交叉编译。

### 测试案例 3：全量 197 项自动化回归测试（离线免 EDA）

```bash
pytest
```

预期终端输出摘要（退出码 `0`，零失败）：

```text
collected 197 items
...
====================== 197 passed, 2 warnings in ~37s =======================
```

---

## 产品实机界面（PinBridge Studio v0.4.0）

| AI 深度拓扑审查（Gate 1–4） | AI 驱动自愈合成与反审 |
|---|---|
| ![AI 深度电路拓扑审查](./docs/images/studio_v04_deep_audit.png) | ![AI 驱动自愈合成](./docs/images/studio_v04_driver_synth.png) |

| PCB 双面精确分层（真实板框） | Type-C / 烧录故障拦截与 ECO |
|---|---|
| ![PCB 双面分层](./docs/images/studio_v04_pcb_dual_layer.png) | ![Type-C 与烧录故障拦截](./docs/images/studio_flash_fault.png) |

---

## 证据与目录速查

- [`acceptance_evidence/`](./acceptance_evidence)（原生校验/真机 ECO/CI 编译/真板证据 JSON）；[`schemas/semantic_netlist_ir.schema.json`](./schemas/semantic_netlist_ir.schema.json)、[`chips/`](./chips)（17 芯片）、[`examples/`](./examples)（9 工程）。
- [`eval_reports/summary.md`](./eval_reports/summary.md)（§一官方/§二 Relay/§三消融/§四历史）、`relay_health_probe.json`、`driver_status.json`、`archive_relay/`。代码位于 `src/pinbridge/`（`eda/`、`core/`、`agents/`、`eval/`、`mcp_server.py`、`studio/`）。

---

## 已知边界与诚实声明

1. **不“许愿画板”，只走受控修复分级**。不从零生成可投产原理图/PCB，PCB 只读提取板框/坐标/测试点（不用 Alpha 写接口）。A 级 `.eprj3` 自动改线；B 级只读 `.epro2` 只出 `SCH_Source*` 脚本不改源文件；C 级换型、功率电感升级、模拟架构重构只给 BOM 与手工清单，绝不宣称“已自动修好”。
2. **G5 官方未达 ≥10 家（当前 3/10），Relay 绝不混入主榜**。G5 要求同版本同 4 案例通过 ≥10 家独立官方 API，当前官方主榜为 **3/3 PASS**（`source=official` / `official_openai_compatible`：硅基流动 `Qwen/Qwen2.5-7B-Instruct` `2e86107` 441.33s、字节火山方舟 `doubao-seed-2-1-lite-260915` `2e86107` 3099.7s、智谱 AI `glm-4-flash` 归档 `fc4446b` 222.05s，全部 4 案例全过、Guarded ReAct 闭环 1.00 且深审结构化通过；注：10-N 复测期间因 `eval_reports/.eval_run.lock` 尚未被忽略，`siliconflow` 与 `volcengine` 报告记录 `git_dirty: true`，`70ea461` 已将该锁文件加入 `.gitignore`），**距 ≥10 家独立官方 API 目标仍差 7 家**。Relay 兼容性横评共 **14 项（9/14 PASS，5 项 FAIL）**，全部来自共享中转站（`source=relay` / `relay_openai_compatible`），「槽位」仅指模型系列，**不代表连接了对应厂商官方域名，严格排除在 G5 官方计数之外**。`all_pass` 口径：4 案例质量全过 **且** 3 板 Guarded ReAct 全过 **且** AI 深审返回有效结构化 JSON（Bare 仅对照不计入）；`—` 为 0 有效样本不造分。旧 SHA（`edc2720`/`2c5e30b`）记录归档在 `eval_reports/archive_relay/`，附录 `v0.1.0` **6 条**仅为未标注 `source` 的早期连通记录，均不与本轮混算（仓库总计 **23 份** `result.json`）。
3. **样例、外部板证据与晶振边界**。9 套内置 `.eprj3` 为精简回归板：`esp32s3_ai_badge` PCB **0 走线/0 铺铜**、无完整电源/USB-UART/按键电路，**未打样回板、未上实物**；`verify-log` 目前只验本地日志回放与单测，**真首板串口日志待回板实测**。外部 16 套真实板中 **12 套**有仓库 JSON 证据，另 **4 套**（含 `STM32 CAN 电源板` 4 项深审）为**本地补充验证**，第三方原文件未入库、无法仅凭仓库复现。晶振抽取有 8MHz HSE/32.768kHz LSE/25MHz 有源晶振合成测试覆盖；**内置 9 套无独立晶振器件，故 `crystals: []` 属实**，只认显式频率单位不猜料号；G1 以 `format validate` 18/18 与单测为证，不造无金标准依据的 100% 数字。
4. **迁移与 `--compile` 范围**。跨主控迁移覆盖总线角色配对、CS 安全 GPIO、弱驱动脚规避与 F103 I2C1 原子重映射，**不含完整时钟树（PLL）、DMA、NVIC/向量表重配**，不保证复杂业务跨架构自动等价。`--compile` 只验证 PlatformIO 当前 `board` 下可编译链接（未装 `pio` 明确报“未安装非编译失败”）；**编译通过 ≠ 外设功能已验证**。除 ESP32-S3 / C3 / STM32F103 有 CI 编译证据外，CH32V307/RP2040/ESP8266/STM32F411/nRF52840 未做硬件编译验证，ESP32-S31 为 `parse_only`（仅审板）。
5. **CI 与插件端口口径**。主分支 `main` 已同步至 `origin/main`，每次推送自动触发 GitHub Actions 工作流（[CI 状态见工作流页](https://github.com/yxwh11888-xy/PinBridge/actions/workflows/ci.yml)），覆盖 `ruff check` 静态检查、`pytest` 全量 **197 passed** 回归测试与 ESP32-S3 / ESP32-C3 / STM32F103 三板 PlatformIO 真实交叉编译（早期三板编译机器证据归档见 [`acceptance_evidence/platformio_ci_compile_verified.json`](./acceptance_evidence/platformio_ci_compile_verified.json)）；当前分支已合入 `af8f532` 起的全部神经符号加固护栏（`fix_hv_pullup_to_3v3` 安全轨/`fix_reset_pullup` 引脚存在性、`--compile` 防覆盖与 `finish` 诚实声明、`Wire.requestFrom/beginTransmission(PIN_*)` 静态拦截、深审确定性规则重复过滤），本地 `.venv` 复核 `pytest` **197 passed**、`ruff check .` 全过。扩展 `.eext` 固定连 `127.0.0.1:8765`；若启动器回退备用端口（`--port`/`--strict-port`），需释放 `8765` 运行 Studio 才能一键直连。`.bat` 为 CRLF（`chcp 65001`），`.gitattributes` 已固定换行并排除二进制转换。

**附表：同 SHA `1af9e8e` 批次 Relay 抽样明细（全部 `source=relay` / `relay_openai_compatible`，非官方 API，不入主榜；完整 14 项 `9/14 PASS` 见 [`eval_reports/summary.md`](./eval_reports/summary.md) §二）**
耗时列格式为 `result.json` 评测耗时（串行驱动墙钟，见 `eval_reports/driver_status.json`）。

| Relay 槽位 | 模型 ID | 烧板 G/B | 闭环 G/B | AI 深审 / 幻觉降低率 | `all_pass` | 耗时(s) | 未过/通过原因（源自 `result.json`） |
|---|---|---|---|---|---|---|---|
| Kimi 槽位 | `global:kimi-k3.2-flash` | 1.00 / 1.00 | 1.00 / 1.00 | PASS（4 项）/ 0.00 | **true** | 487.36（487.85） | 4 案例与 6 板 live ReAct 全过、0 护栏触发；幻觉降低率 0.00 系 Bare 本身未产生幻觉、Guarded 幻觉残留亦为 0 |
| 混元 HY4 Free 槽位 | `global:hy4flash-free` | 1.00 / 1.00 | 0.00 / 0.00 | FAIL（0 项）/ — | false | 528.29（528.78） | ReAct 输出缺合法 `action` JSON，每板 5 次 `format_retry` 未 `finish`（中间 ECO 虽将 `final_critical` 降至 0，`ok=false`）；深审未返回有效 JSON |
| GLM 槽位 | `global:glm-5.4` | 1.00 / — | 0.67 / 0.67 | FAIL（0 项）/ — | false | 2850.66（2851.2） | 源自 `eval_reports/driver_status.json`（非官方 `eval_reports/zhipu/result.json`）：Bare 3 探针全遇 503 `no_healthy_account`（0 样本故 `—`）；Guarded 第 3 板中途 503（`partial_llm_error`），Bare 第 3 板确定性兜底（`live=false, passed=false`）；深审 503 |
| DeepSeek 槽位 | `global:deepseek-v4.1-flash` | — / — | — / — | 跳过 / — | false | 136.24（136.73） | 4 案例探针全为 429 `Too Many Requests`（`llm_ok=0/4`），Bare/闭环/深审按 `skipped_provider_unavailable` 跳过 |
| Qwen 槽位 | `global:qwen4-max` | — / — | — / — | 跳过 / — | false | 11.97（12.45） | 4 案例探针全为 503 `Service Unavailable`（`llm_ok=0/4`），重型基准按 `skipped_provider_unavailable` 跳过 |

---

## 开源许可

MIT License 开源。欢迎通过 [CONTRIBUTING.md](./CONTRIBUTING.md) 贡献芯片约束与外设自检模板。
