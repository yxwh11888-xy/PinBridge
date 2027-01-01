<div align="center">
  <img src="./docs/images/pinbridge-logo.svg" width="72" height="72" alt="PinBridge Logo" />
  <h1>PinBridge v0.5.0 — 面向嘉立创EDA的后 AI 画图防炸板守门员与软硬协同引擎</h1>
</div>

[![CI](https://github.com/yxwh11888-xy/PinBridge/actions/workflows/ci.yml/badge.svg)](https://github.com/yxwh11888-xy/PinBridge/actions/workflows/ci.yml)
[![Showcase](https://img.shields.io/badge/Showcase-GitHub%20Pages-1f7f5c.svg)](https://yxwh11888-xy.github.io/PinBridge/)
[![License: MIT](https://img.shields.io/badge/License-MIT-1f7f5c.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-2c4645.svg)](./pyproject.toml)
[![Hard Rules: 20](https://img.shields.io/badge/Hard%20Rules-20-c9972e.svg)](./src/pinbridge/core/solver.py)

> **展示主页**：https://yxwh11888-xy.github.io/PinBridge/ ｜ **仓库**：https://github.com/yxwh11888-xy/PinBridge
> **申报赛道**：`AI Agent 赛道` ｜ **参赛话题**：`#嘉立创EDA AI生态热身赛` `#嘉立创EDA CLI API AI硬件开发工具生态热身赛`

## 🎬 94 秒真实录屏演示视频（评委必看）

[![PinBridge 94 秒真实录屏演示](docs/assets/demo_video_poster.jpg)](https://yxwh11888-xy.github.io/PinBridge/#demo-video)

**[▶ 在线一键播放（GitHub Pages）](https://yxwh11888-xy.github.io/PinBridge/#demo-video)** ｜ **[⬇ 下载 1080p 原画母片（GitHub Release v0.5.0）](https://github.com/yxwh11888-xy/PinBridge/releases/download/v0.5.0/PinBridge_v050_JudgeDemo_Final.mp4)** ｜ **[📱 小红书图文视频实拍（星野Baox）](https://xhslink.com/o/AMaHDRbIU9M)**

---

## 一句话看懂 PinBridge

**EDA 原厂 DRC 全绿，不等于上电不烧板、插 C 线有电、固件引脚不跑偏。**

深度接入**嘉立创EDA专业版 CLI（v4.1.126+）**，直读 `.eprj3` 与 `.epro2`（V3 `.epru`），提供 **CLI + 中文工作台 Studio + `.eext` 扩展 + 14 工具 MCP + 三文档 Skill**。当前专注**原理图 AI 审板（20 硬规则 + AI 深审 Gate 1–4）＋ 真机 `SCH_Source*` 受控 ECO ＋ 固件生成/反审/冒烟日志校验**；PCB 保持只读体检、`.epro2` 格式输出脚本、不含自动实板烧录，不从零替你画图。

### 三个可查证案例与技术边界

- **开源 PoE 板网表检出 CC 悬空（仓库 JSON 可查）**：对 GitHub `MC-XiaoHei/KyberLink`（`.epro2`，132 器件 / 188 网络）解析网表时检出 `USB1` 的 `CC1/CC2` 携带 `NO_CONNECT` 属性，**存在双头 C-to-C 线不供电风险**，命中 **`PB-USBC-CC-009`**（[`证据 JSON`](./acceptance_evidence/v02_real_board_and_live_eco_verified.json) → `wild_bug_caught`；说明：仓库未附该板原厂 DRC 原始导出文件或实物 C-to-C 测压读数，以上为网表静态检出结论）。
- **Gate 1–4 防幻觉消融（100% 确定性可复现）**：仓库内置 Gate 1–4 确定性消融探针（**6 探针拦截 5 处幻觉、保留 1 处真实无 DAC 硬伤**，见 [`eval_reports/summary.md`](./eval_reports/summary.md) §三与 `pytest` 回归）；另在本地未入库的第三方 `STM32 CAN 电源板` 上做过补充观察（第三方原文件未入库，不作仓库内可复现证据）。
- **ESP32-S3 等三套故障示例真机 `SCH_Source*` 改线闭环**：另在 3 套内置 `.eprj3` 故障示例上通过嘉立创 `4.1.126` 真机（`live_lceda_cli`）执行 `SCH_Source*` 隔离副本改线：`5→0`、`3 crit→0(+1 warn)`、`3→0`，落盘后原生 `format validate` 均为 **0 Error / 0 Warning**（其中 `esp32s3_flash_power_fault` 该示例本次 CLI 调用约 **6.7 秒** / `6671ms`，不含打开工程与校验；另一次记录立创料号/位号的归档运行耗时 `11.8s`，分见 [`live_cli_eco_v4_1_126.json`](./acceptance_evidence/live_cli_eco_v4_1_126.json) 与 [`v02_real_board_and_live_eco_verified.json`](./acceptance_evidence/v02_real_board_and_live_eco_verified.json)）。

---

## 原厂 DRC vs PinBridge L1 / L2 / L3 定位对比

| 维度 | 嘉立创原厂 DRC | PinBridge L1（20 条红线 + 真机写回） | PinBridge L2（AI 深审 + Gate 1–4） | PinBridge L3（14 工具 MCP + Skill） |
|---|---|---|---|---|
| **定位** | 查间距/线宽/基础 ERC：图画得规不规范？ | 程序硬算电气红线：上电/通信/烧录会不会翻车？ | 规则外模拟/选型审查：芯片能力与电路对不对？ | 软硬协同落地：固件对不对、日志验不验得过？ |
| **典型捕获（原厂规则外）** | —（不在原厂几何/基础 ERC 范围内） | CC 缺 5.1kΩ、UART 未交叉、LDO 耐压/带载不足、BOOT0 悬空、MLCC 耐压、CH340 V3 等 20 类 | 规则外主控能力/模拟拓扑审查（配合网表真值核验） | `FW-DRIFT-001` 引脚宏漂移；`verify-log` 区分 `bus 0 device` 通过与 `found 0 device` 失败 |
| **防幻觉与可信** | 纯几何规则，不懂物理语义 | 纯 Python 确定性硬算，规则 ID 与网表证据可复核 | 多跳网表真值注入 + Gate 1–4：消融 **6 探针拦 5 幻觉**（Gate 4 拦 2 幻影子系统），1 真硬伤保留 | 确定性工具结构化返回 + A/B/C 分级：改不了的换型/功率重构给 BOM 与手工清单，不吹“自动修好” |
| **交付闭环** | 只标错不改线 | 真机 `SCH_Source*` 写回并校验落盘重读 + 原生 0/0 | A 改线 / B 出脚本 / C 出 BOM 与手工清单；反审自愈 | MCP 确定性工具免 Key 直跑；`--compile` 真编译；串口冒烟日志诊断 |

---

## 立项书 G1–G5 验收对齐表（权重：G1 20% / G2 25% / G3 25% / G4 15% / G5 15%）

> 权重严格对齐立项书 20 / 25 / 25 / 15 / 15；G6（MCP + Skill 生态）为附加生态项，**不占权重**。每项均标注真实达成状态与可审计边界，未完全达成项直接写明「部分达成」。

| 目标（权重） | 状态 | 立项书验收口径 | 复现命令 | 机器证据与诚实边界 |
|---|---|---|---|---|
| **G1 权威语义网表解析（20%）** | **已达成（100%）** | ≥4 个真实 `.eprj3` 提取主控引脚、电源轨、晶振与外设总线拓扑，IR 通过 JSON Schema 校验 | `pinbridge inspect examples/stm32f103_industrial_node`<br>`pytest tests/test_ir_crystal_and_schema.py` | **100% 闭环**：仓库内置 **4 套含独立晶振与多外设的复杂 `.eprj3` 工程**（`stm32f103_industrial_node` 含 8MHz HSE + 32.768kHz LSE、`esp32s3_ai_voice_devkit` 含 32.768kHz RTC 晶振、`rp2040_usb_bridge` 含 12MHz 晶振 + 1 跳阻尼电阻 `R9`、`ai_drawn_broken_complex_board` 含 32.768kHz 晶振与 3 项 AI 画板隐性陷阱），连同原有 9 套共 **13/13 套 `.eprj3` 全过 IR Draft 2020-12 Schema**，且嘉立创 `v4.1.126` 原生 `format validate` **26/26 文件全 0 Error / 0 Warning**（[`format_validate_v4_1_126.json`](./acceptance_evidence/format_validate_v4_1_126.json) + [`g1_complex_eprj3_verified.json`](./acceptance_evidence/g1_complex_eprj3_verified.json)）。3 套洁净复杂板 0 致命 / 0 警告（零误报），`ai_drawn_broken_complex_board` 真机 `live_lceda_cli` 写回 `3 → 0` + 0E/0W。另保留 4 套外部 OSHWHub `.epro2` 真板验证归档（[`real_oshwhub_boards_verified.json`](./acceptance_evidence/real_oshwhub_boards_verified.json)）。 |
| **G2 冲突拦截与真机写回（25%）** | **已达成（含严格校验门禁）** | 注入故障 100% 拦截阻断固件；`lceda-pro` `SCH_Source*` 副本写回后二次归零 | `pinbridge check examples/esp32s3_flash_power_fault --fix --live` | `check` 检出致命冲突退出 `1`，`build` 阻断固件生成；真机 `live_lceda_cli` 归档写回 `5→0` / `3 crit→0(+1 warn)` / `3→0`，post-ECO `format validate` 全 0/0（[`live_cli_eco_v4_1_126.json`](./acceptance_evidence/live_cli_eco_v4_1_126.json)）；CLI `--live` 严格校核模式、调用成功、动作数、落盘重读与非空原生 0/0（降级或校验缺失明确报错并退出非零）；`.epro2` 只读降级出脚本。 |
| **G3 冒烟固件与编译闭环（25%）** | **已达成（CI 真编译 + 实板串口冒烟）** | 生成引脚映射、驱动、冒烟固件与测试点导引，PlatformIO/GCC 编译退出码 0 | `pinbridge build examples/esp32s3_ai_badge --out ./out_fw --compile`<br>`pinbridge verify-log examples/esp32s3_ai_badge acceptance_evidence/real_hardware_smoke_log.txt` | GitHub Actions CI（[ci.yml](./.github/workflows/ci.yml)）每次推送真实运行 ESP32-S3 / ESP32-C3 / STM32F103 PlatformIO 交叉编译且退出码 0（早期归档见 [`platformio_ci_compile_verified.json`](./acceptance_evidence/platformio_ci_compile_verified.json)）。**新增真实 ESP32-S3 实物串口冒烟**：未改动生成的 `esp32s3_ai_badge` 固件在真板 `ESP32-S3-DevKitC-1`（N16R8, `COM5`, 115200bps）编译/烧录均退出 `0`（13.12s / 8.65s），捕获完整 ROM 启动与自检日志（[`real_hardware_smoke_log.txt`](./acceptance_evidence/real_hardware_smoke_log.txt)）；`verify-log` 诚实返回退出 `1`（`critical_count: 0`，因裸开发板未焊 OLED `U2@0x3C` 严格标 `MISSING`，见 [`real_hardware_smoke_verified.json`](./acceptance_evidence/real_hardware_smoke_verified.json)）。 |
| **G4 挪脚 Patch 与迁移（15%）** | **已达成（CI 覆盖 sync + migrate）** | IR Diff、最小 Patch 保护用户代码、跨主控迁移并自动重跑交叉编译退出码 0 | `pinbridge sync examples/esp32s3_ai_badge examples/esp32s3_ai_badge_rev2 --out ./out_fw --compile`<br>`pinbridge migrate examples/stm32f103_sensor_node --target ESP32-C3 --compile` | GitHub Actions CI（[ci.yml](./.github/workflows/ci.yml)）同时覆盖 **真实 `pinbridge sync --compile`（含 `src/user_app.cpp` 前后 SHA-256 逐字节一致校验 + 退出码 0）** 与 **跨主控迁移（STM32F103 → ESP32-C3）真实 PlatformIO 编译退出码 0**。迁移范围限芯片 JSON 总线角色配对与原子重映射，不含完整时钟树/DMA/NVIC 重配（见文末第 4 条）。 |
| **G5 ≥10 家独立厂商实测（15%）** | **部分达成（3/10 跨提交归档）** | 同一版本、同一 4 案例自动实测通过 ≥10 家独立主流模型厂商，输出模型名/版本/命令/日志 | `pinbridge eval --vendors siliconflow,volcengine,zhipu --ablation both` | **3/10 官方直连跨提交归档（部分达成，非当前提交同快照复测）**：<br>4 项固定评测样例为 `esp32s3_ai_badge`（洁净）、`esp32s3_fault_strapping_i2c`（故障拦截）、`esp32s3_ai_badge_rev2`（改版洁净）、`stm32f103_sensor_node`（跨核洁净）。<br>1. **硅基流动（SiliconFlow）**：`Qwen/Qwen2.5-7B-Instruct`，`eval_reports/siliconflow/result.json`（归档于 `2e86107`，`git_dirty: true`，441.33s；**注意：硅基流动为聚合平台官方 API，不另算阿里云百炼/通义官方**）；<br>2. **字节火山方舟（豆包）**：`doubao-seed-2-1-lite-260915`，`eval_reports/volcengine/result.json`（归档于 `2e86107`，`git_dirty: true`，3099.7s）；<br>3. **智谱 AI（GLM）**：`glm-4-flash`，`eval_reports/zhipu/result.json`（归档于早期提交 `fc4446b`，当时未记录命令行与 `git_dirty`，222.05s）。<br>**严格去重与边界**：Relay 横评 14 项（9/14 PASS）、新增 `baibaicode` 中转实测 5 项（3/5 clean-SHA PASS）与 `v0.1.0` 早期连通记录 6 项均**不计入官方厂商数**；距 10 家独立官方目标仍差 7 家，干净同 SHA 官方直连 10/10 复测待后续补齐；94 秒评委演示视频已发布至 [v0.5.0 Release](https://github.com/yxwh11888-xy/PinBridge/releases/tag/v0.5.0) 与 [GitHub Pages 在线播放器](https://yxwh11888-xy.github.io/PinBridge/#demo-video)。详见 [`eval_reports/summary.md`](./eval_reports/summary.md)。 |

---

## 60 秒零门槛试用（Windows / macOS 便携包 + EasyEDA Pro 插件）

> **免费提交你的原理图体验反馈 / 免费审板**：试用后遇到任何真虫拦截、误报建议或新芯片需求，欢迎 20 秒提交至 👉 **[GitHub 免费审板与试用反馈表](https://github.com/yxwh11888-xy/PinBridge/issues/new/choose)**（仅需脱敏截图或规则码，切勿上传商业机密原工程）。

### 方式一：下载 v0.5.0 发布资产（[GitHub Releases v0.5.0](https://github.com/yxwh11888-xy/PinBridge/releases/tag/v0.5.0)）

1. **Windows 零安装便携包（内置 Python 3.12）**：下载 **[`PinBridge-v0.5.0-Windows-Portable.zip`](https://github.com/yxwh11888-xy/PinBridge/releases/download/v0.5.0/PinBridge-v0.5.0-Windows-Portable.zip)**（内置 Python 3.12 便携运行时 + 全部运行依赖，无需本机安装 Python），解压后直接双击 **`Launch_PinBridge_Studio.bat`**，自动选择空闲端口（`8765–8772`）并打开浏览器工作台；也可直接执行 `.\pinbridge.bat --version` 或 `.\pinbridge.bat check examples\stm32f103_industrial_node`。
   - 源码目录用户也可双击 **[`PinBridge-一键启动.bat`](./PinBridge-一键启动.bat)**（需 Python 3.11+，自动建 `.venv` 并支持国内镜像回退）。
2. **macOS 便携启动包（检查本机 Python 3.11+）**：下载 **[`PinBridge-v0.5.0-macOS-Portable.zip`](https://github.com/yxwh11888-xy/PinBridge/releases/download/v0.5.0/PinBridge-v0.5.0-macOS-Portable.zip)**，解压后首次运行在 Finder 右键 **`Launch_PinBridge_Studio.command` → 打开**（跳过未签名 Gatekeeper 提示，仅首次需要）；脚本会检查本机 **Python 3.11+** 并在首次运行时自动创建 `.venv`、联网安装依赖、探测空闲端口后打开工作台（非内置 Python）。
3. **安装嘉立创EDA专业版扩展插件（v0.5.0，支持 `8765–8772` 自动多端口探测）**：从 Release 下载 **[`pinbridge-lceda-extension-v0.5.0.eext`](https://github.com/yxwh11888-xy/PinBridge/releases/download/v0.5.0/pinbridge-lceda-extension-v0.5.0.eext)**（仓库内同步保留 [`extensions/pinbridge-lceda-extension-v0.5.0.eext`](./extensions/pinbridge-lceda-extension-v0.5.0.eext)），嘉立创专业版 → **设置 → 扩展 → 扩展管理器 → 导入**。即使 `8765` 被占用，插件也会自动探测 `8765–8772` 的 `/api/health` 并无感直连本地 Studio，菜单内提供实时连接状态面板。
4. 本地一键重建全部便携包与 `.eext`：`python scripts/build_release_bundle.py`。

### 硬件 CI 门禁（`pinbridge check --junit`）

将原理图防炸板体检接入 GitHub Actions，拦截致命电气冲突并输出标准 JUnit XML 报告：

```yaml
- name: PinBridge Hardware Safety Gate
  run: |
    pinbridge check examples/stm32f103_industrial_node --junit hardware-gate-junit.xml
```

### 方式二：命令行安装（按操作系统分开复制，需 Python 3.11+）

**Windows PowerShell 5.1（不使用 `&&`）：**

```powershell
git clone https://github.com/yxwh11888-xy/PinBridge.git
cd PinBridge
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
# 如需本地真实交叉编译或烧录，另行安装：pip install -e ".[flash]"
```

**macOS / Linux（Bash / Zsh）：**

```bash
git clone https://github.com/yxwh11888-xy/PinBridge.git
cd PinBridge
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
# 如需本地真实交叉编译或烧录，另行安装：pip install -e ".[flash]"
```

`providers.example.yaml` 默认 `default_provider: auto`：设 `SILICONFLOW_API_KEY` 或 `DEEPSEEK_API_KEY` 等官方 Key 即自动选对应官方厂商（不默认落中转站）。中转站须用 `--provider custom_relay` 显式选用，显式 `provider_id` 绝不静默切换。

### 常用 CLI 速查

```bash
pinbridge --version                                      # 查看当前版本号
pinbridge doctor                                         # EDA 版本与 pio 探活
pinbridge inspect examples/stm32f103_industrial_node     # 语义网表 IR（含 8MHz/32.768kHz 晶振）
pinbridge check examples/ai_drawn_broken_complex_board --fix --live # 拦截+真机 ECO
pinbridge check examples/stm32f103_industrial_node --junit report.xml # 导出 JUnit 硬件 CI 报告
pinbridge deep-audit examples/stm32f103_sensor_node      # AI 深审（Gate 1–4）
pinbridge agent examples/esp32s3_flash_power_fault       # ReAct 全闭环
pinbridge synth-drivers examples/esp32s3_ai_badge --out ./out_fw   # 驱动合成+反审
pinbridge build examples/esp32s3_ai_badge --out ./out_fw --compile # BSP+冒烟编译
pinbridge sync examples/esp32s3_ai_badge examples/esp32s3_ai_badge_rev2 --out ./out_fw --compile
pinbridge migrate examples/stm32f103_sensor_node --target ESP32-C3 --out ./out_c3 --compile
pinbridge audit-fw examples/esp32s3_ai_badge ./out_fw/include/board_pins.h # 引脚反审
pinbridge report examples/esp32s3_ai_badge --out review.html        # A4 评审单
pinbridge flash examples/esp32s3_ai_badge --dry-run      # 烧录命令预览
pinbridge verify-log examples/esp32s3_ai_badge --log ./serial.log   # 串口冒烟日志验收
pinbridge eval --vendors siliconflow,volcengine,zhipu --ablation both # 多模型消融评测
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

以下 3 个案例均已完成实测验证。**前提：先按上方「方式二」安装好 `pip install -e ".[dev]"` 开发依赖**；装好依赖后，**案例 1A、案例 2、案例 3 均可离线运行（无需安装嘉立创 EDA，也无需外部 LLM Key）**；仅案例 1B 的真机 `SCH_Source*` 写回需要 Windows 本机安装嘉立创 EDA 专业版 `v4.1.126+`。

### 测试案例 1：故障板扫雷拦截（离线免 EDA）＋ 可选本机真机 CLI 写回

**1A. 离线免 EDA（任意系统可跑，检验 3 项致命冲突检出）**

```bash
pinbridge check examples/esp32s3_flash_power_fault
```

预期结果摘要（退出码 **`1`**；说明：`pinbridge check` 负责体检并报出冲突退出 `1`，若直接对该故障板运行 `pinbridge build` 则由构建门禁拒绝生成固件）：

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

> 关键验收断言：命中规则码 `PB-USBC-CC-009`、`PB-RST-010`、`PB-UART-SWAP-011`；致命数 `3`、警告数 `0`；退出码 `1`。

**1B. 可选：Windows 本机装有嘉立创 EDA 专业版 `v4.1.126+` 时的真机 CLI 受控写回**

```bash
# 真机调用 lceda-pro.exe SCH_Source* API 在安全副本上写回
# 若未安装嘉立创 EDA 或原生 format validate 未通过，--live 会明确报告降级/失败原因并返回非零退出码（不伪装成功）
# 如需在无 EDA 环境运行离线安全副本修补，请去掉 --live：pinbridge check examples/esp32s3_flash_power_fault --fix
pinbridge check examples/esp32s3_flash_power_fault --fix --live
```

预期输出摘要（已归档真机证据见 [`acceptance_evidence/live_cli_eco_v4_1_126.json`](./acceptance_evidence/live_cli_eco_v4_1_126.json)）：

```text
受控 ECO 执行结果（模式：live_lceda_cli）：
  - editorVersion: 4.1.126，在隔离副本应用 4 项 SCH_Source* ECO（补齐 USBC_CC1/CC2 5.1kΩ 下拉、修复 MCU_EN_RST 10kΩ 上拉、交叉对调 UART TX/RX）
  - 该示例本次 CLI 调用约 6.7 秒（6671ms，不含打开工程与校验；另一次含立创料号/位号归档运行耗时 11.8s）
落盘重读复验：0 个致命冲突（3 → 0） | 原生 format validate：通过 (0E/0W)（退出码 0）
```

### 测试案例 2：健康工程语义网表解析 + 固件 BSP 生成（离线免 EDA）

```bash
pinbridge build examples/esp32s3_ai_badge --out ./out_fw
```

预期输出摘要（退出码 **`0`**，在 `./out_fw` 生成 9 个工程与交接文件）：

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

### 测试案例 3：全量自动化回归测试（安装开发依赖后可离线运行）

```bash
pytest -q
```

预期结果与环境前提：
- 退出码 **`0`**，全部执行用例通过、**`0 failed`**（含 IR Schema 校验、20 条防炸板规则、ECO 真机/降级校验、固件生成与反审、串口冒烟日志校验、Studio API、扩展插件与反幻觉消融回归）。
- **环境说明**：
  - 需先安装 `pip install -e ".[dev]"`；
  - 本机安装了 `node` 时会自动执行嘉立创 `.eext` 扩展 JS 回归测试，无 `node` 时该用例带明确原因自动 `skipped`；
  - 离线环境下外部文档链接检查用例自动 `skipped`；不同 Python/依赖版本下的告警条数与运行耗时可能略有差异，以 `0 failed` 与退出码 `0` 为准。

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

- [`acceptance_evidence/`](./acceptance_evidence)（原生校验/真机 ECO/CI 编译/真板与 G1 复杂 `.eprj3` 证据 JSON + **真实 ESP32-S3 串口冒烟 `real_hardware_smoke_log.txt` / `real_hardware_smoke_verified.json`**）；[`schemas/semantic_netlist_ir.schema.json`](./schemas/semantic_netlist_ir.schema.json)、[`chips/`](./chips)（17 芯片）、[`examples/`](./examples)（13 套 `.eprj3` 工程，含 4 套独立晶振复杂板）。
- [`eval_reports/summary.md`](./eval_reports/summary.md)（§一官方/§二 Relay/§三消融/§四历史）、`relay_health_probe.json`、`driver_status.json`、`archive_relay/`。代码位于 `src/pinbridge/`（`eda/`、`core/`、`agents/`、`eval/`、`mcp_server.py`、`studio/`）。

---

## 已知边界与诚实声明

1. **当前聚焦与受控修复分级**。当前专注原理图 AI 审板与真机 ECO 闭环，不从零生成原理图/PCB；PCB 保持只读体检（提取板框/坐标/测试点，不调用 Alpha 写接口）；`.epro2` 格式只读降级输出 `SCH_Source*` 脚本不改源文件；不含自动实板烧录；C 级换型、功率电感升级、模拟架构重构只给 BOM 与手工清单，绝不宣称“已自动修好”。
2. **G5 官方未达 ≥10 家（当前 3/10 跨提交归档，部分达成）**。G5 要求同版本同 4 案例通过 ≥10 家独立官方 API。当前官方主榜为 **3 家跨提交归档 PASS**（`source=official`：硅基流动 `Qwen/Qwen2.5-7B-Instruct` 归档于 `2e86107` / `git_dirty: true` / 441.33s，**不另算阿里云百炼通义官方**；字节火山方舟 `doubao-seed-2-1-lite-260915` 归档于 `2e86107` / `git_dirty: true` / 3099.7s；智谱 AI `glm-4-flash` 归档于 `fc4446b` / 缺原命令与工作树状态 / 222.05s），**非当前提交同快照复测，距 ≥10 家独立官方目标仍差 7 家**。Relay 兼容性横评共 **14 项（9/14 PASS，5 项 FAIL）**，全部来自共享中转站（`source=relay`），「槽位」仅指模型系列，**不代表连接了对应厂商官方域名，严格排除在 G5 官方计数之外**。`v0.1.0` 早期连通记录 **6 条**及下方附表 A 的 `baibaicode` 中转实测 **5 份**亦均不计入官方主榜（历史三组 23 份 + 新增中转实测 5 份，仓库共 **28 份** `result.json`）。`pinbridge eval --compile` 仅在所有应编译洁净样例真实执行 `pio` 且退出码为 `0` 时汇总通过；缺少 `pio` 时明确标 `pio_not_found` 且不判通过。
3. **样例、外部板证据与晶振边界**。仓库现含 **13 套内置 `.eprj3` 工程**（其中新增 4 套含独立晶振与多外设的复杂 `.eprj3` 板：`stm32f103_industrial_node`、`esp32s3_ai_voice_devkit`、`rp2040_usb_bridge`、`ai_drawn_broken_complex_board`，全量 26 文件通过原生 `format validate` 0E/0W，3 套洁净复杂板 0 致命 / 0 警告）。早期 `esp32s3_ai_badge` PCB 仍为 0 走线/0 铺铜，尚未打样专用 PCB；**但已完成真实 `ESP32-S3-DevKitC-1`（N16R8, `COM5`, 115200bps）实物烧录与 `verify-log` 验收**（[`real_hardware_smoke_log.txt`](./acceptance_evidence/real_hardware_smoke_log.txt) / [`real_hardware_smoke_verified.json`](./acceptance_evidence/real_hardware_smoke_verified.json)：`critical_count: 0`，因裸开发板未接 `U2@0x3C` OLED 诚实返回 `MISSING` / exit `1`）。归档参考板中，立创 Candis（ESP32-S31，v0.2.0 历史归档）、立创·地阔星 STM32F103C8T6、高速无线 DAP（CH32V307）**三套 `.epro2` 参考设计在归档运行中均为 0 致命、0 警告**（见 `acceptance_evidence/`，不代表对所有未来板卡普遍零误报率）。晶振解析只认显式频率单位，不从未知厂商料号数字瞎猜。
4. **迁移与 `--compile` 范围**。跨主控迁移覆盖总线角色配对、CS 安全 GPIO、弱驱动脚规避与 F103 I2C1 原子重映射，**不含完整时钟树（PLL）、DMA、NVIC/向量表重配**，不保证复杂业务跨架构自动等价。`--compile` 只验证 PlatformIO 当前 `board` 下可编译链接（未装 `pio` 明确报未安装而非编译失败）；**编译通过 ≠ 外设功能已实物验证**。除 ESP32-S3 / C3 / STM32F103 有 CI 编译证据外，CH32V307/RP2040/ESP8266/STM32F411/nRF52840 未做硬件编译验证，ESP32-S31 为 `parse_only`（仅审板）。
5. **CI 与插件端口口径**。主分支 `main` 同步至 `origin/main`，每次推送自动触发 GitHub Actions 工作流（[CI 状态见工作流页](https://github.com/yxwh11888-xy/PinBridge/actions/workflows/ci.yml)），覆盖 `ruff check`、`pytest` 全量回归、ESP32-S3 / ESP32-C3 / STM32F103 三板 PlatformIO 真实交叉编译，以及 G4 `pinbridge sync --compile`（含 `src/user_app.cpp` 逐字节保留检验）；另有 [`release-bundles.yml`](./.github/workflows/release-bundles.yml) 跨 Windows/macOS 自动构建并冒烟验证便携包与 `.eext`。扩展 `.eext` v0.5.0 已升级支持 `127.0.0.1:8765..8772` 自动多端口探测（优先 `/api/health`），端口回退时也可自动无感直连。`.bat` 为 CRLF（`chcp 65001`），`.gitattributes` 已固定换行并排除二进制转换。

**附表 A：干净快照 `adf5f4e` / `8c53eac`（`git_dirty: false`）`baibaicode API` 中转站实测（`OpenAI-Compatible Relay` / `source_type=relay_openai_compatible`，非官方直连，严格排除在上方官方 3/10 主榜之外）**
- 端点：`https://api.baibaicode.kdns.fr/v1`；复现命令（使用环境变量占位符）：`PINBRIDGE_PROVIDER=custom_relay PINBRIDGE_API_BASE=https://api.baibaicode.kdns.fr/v1 PINBRIDGE_API_KEY=$BAIBAICODE_API_KEY PINBRIDGE_MODEL=<model> pinbridge eval --vendors custom_relay --ablation guarded`
- 说明：7 个 Free/Std 模型预探测 `7/7` HTTP 200。在业主授权的 `$2.00`（`1,000,000` units）临时令牌（`tmp_10al_eval`，实耗 `530,891` units ≈ `$1.06`，测毕已立即删除并校验 `TOKENS_LEFT: []`）下，跨 **3 家不同厂商模型**（DeepSeek / Moonshot Kimi / Zhipu GLM）在干净快照（`git_dirty: false`）上取得 **`all_pass: true`（3/3 闭环 `1.00` + 深审 5 项 / 滤 0）**；其余模型在 `600s` 单模型超时预算下未在时限内完成（`qwen4-max` / `minimax-m3.1-flash` 保留 `adf5f4e` 下 4/4 探测通过但中途 401 的归档），完整如实归档于 `eval_reports/baibaicode_*/result.json`。

| 模型系列（baibaicode API relay） | 模型 ID | `git_sha` / `git_dirty` | 4 案例 / 烧板拦截 | ReAct 闭环 | AI 深审 (Gate 1–4) | `all_pass` | 耗时(s) |
|---|---|---|---|---|---|---|---|
| DeepSeek（`baibaicode API` 中转） | `deepseek-v4.1-flash` | `adf5f4e` / `false` | 4/4 / `1.00` | PASS (`1.00`) | PASS（5 项 / 滤 0） | **true** | 604.3 |
| Moonshot Kimi（`baibaicode API` 中转） | `kimi-k3.2-flash` | `8c53eac` / `false` | 4/4 / `1.00` | PASS (`1.00`) | PASS（5 项 / 滤 0） | **true** | 343.81 |
| Zhipu GLM（`baibaicode API` 中转） | `glm-5.4` | `8c53eac` / `false` | 4/4 / `1.00` | PASS (`1.00`) | PASS（5 项 / 滤 0） | **true** | 548.55 |
| Alibaba Qwen（`baibaicode API` 中转） | `qwen4-max` | `adf5f4e` / `false` | 4/4 / `1.00` | `0.33`（旧 $0.50 中断） | FAIL（`401` / 复测 600s 超时） | false | 683.64 |
| MiniMax（`baibaicode API` 中转） | `minimax-m3.1-flash` | `adf5f4e` / `false` | 4/4 / `1.00` | `—`（旧 $0.50 中断） | FAIL（`401` / 复测 600s 超时） | false | 329.16 |

**附表 B：同 SHA `1af9e8e` 批次 Relay 抽样明细（全部 `source=relay` / `relay_openai_compatible`，非官方 API，不入主榜；完整 14 项 `9/14 PASS` 见 [`eval_reports/summary.md`](./eval_reports/summary.md) §二）**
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
