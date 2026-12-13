---
name: pinbridge
description: 面向嘉立创EDA专业版（.eprj3 / .epro2）的神经符号软硬协同硬件 AI Agent Skill。为任何大模型与 AI 编程助手（Claude Code / Codex / Cursor / Antigravity / Trae / WorkBuddy / DeepSeek）装上 20 项确定性防炸板护栏、嘉立创 SCH_Source* 真机改线写回、防幻觉外设驱动合成与串口冒烟验收闭环。
---

# PinBridge — 嘉立创EDA 软硬协同确定性护栏 Skill (`v0.3.0`)

## 1. 适用场景与核心定位

当用户要求你审查、修复、改版、迁移或为**嘉立创EDA专业版工程（`.eprj3` 文件夹或立创开源平台 `.epro2` 压缩工程）**编写嵌入式固件与外设驱动时，**必须激活本 Skill**。

> **核心工程哲学（Neuro-Symbolic Co-Design）**：
> - **大模型负责**：理解需求、规划多步任务、合成真实外设业务驱动代码（`src/user_app.cpp`）、解读疑难电路与开放式改板规划；
> - **PinBridge 确定性内核负责**：语义网表解析、**20 项电气/通电/烧录/降额硬约束门禁**、立创库 `SCH_Source*` 真机写回、**反幻觉代码审计**与 115200bps 串口冒烟验收。
> - **绝对禁令**：严禁凭记忆编造原理图引脚号、器件位号或绕过致命电气冲突直接生成固件！

---

## 2. 强制标准作业程序（Hardware-Software Co-Design SOP）

请严格按以下 6 步顺序调用 PinBridge MCP 工具（或 CLI `pinbridge` 命令）：

### Step 1：探测环境与锁定真实工程
- 调用 `pinbridge_doctor`（确认嘉立创EDA专业版 CLI 与 PlatformIO 状态）与 `pinbridge_list_projects`（或直接使用用户提供的 `.eprj3`/`.epro2` 路径）。
- 调用 `pinbridge_inspect_eprj3` 获取权威语义网表 IR（主控、外设、总线、测试点、I²C 实际硬件地址）。

### Step 2：执行 20 项确定性防炸板体检（必经门禁！）
- 调用 `pinbridge_check_conflicts`。
- 重点核对：
  - **主控防炸板（规则 1–8）**：Flash/SWD 保留脚、Strapping 启动脚强拉（`<100kΩ`）、I²C 上拉合规区间（`1kΩ–20kΩ`）、5V/12V 烧 3.3V IO、I²C 地址冲突、电源轨短路与去耦；
  - **通电与烧录通道（规则 9–12）**：Type-C CC1/CC2 独立 `5.1kΩ`（严查 `0Ω` 短地与 `1MΩ` 错值）、EN/NRST 复位电路、CH340/CH343 TX/RX 跨串阻接反；
  - **工程可行性与高频翻车陷阱（规则 13–20）**：LDO 过压/压差、LED 限流电阻、CH340E/N 缺 `DTR#`、电容对地/跨双轨耐压降额、ESP32 弱电流 LDO 欠压、CH340 `V3` 误接 5V/悬空、USB `D+/D-` 差分接反、STM32/CH32 `BOOT0` 悬空。

### Step 3：致命冲突必须先 ECO 归零（严禁跳过！）
- 若 `check.passed == false`（任何 `CRITICAL` 冲突）：
  - 调用 `pinbridge_apply_eco`（对 `.eprj3` 自动在隔离副本上执行离线或嘉立创真机 `SCH_Source*` 写回并立即复验；对只读 `.epro2` 自动生成可执行 `SCH_Source*` JS 脚本）；
  - 若用户提出开放式改板需求（如“把 LED1 改到空闲 GPIO14 并补 2.2kΩ 上拉”），调用 `pinbridge_nl_eco`（经过安全引脚/阻值校验器后落盘）。
  - **严禁在 `recheck.passed == false` 时继续生成固件！**
- **无主控扩展板/电源板/USB-串口小板分支**：若 Step 1 检出 `mcu_chip == null`（独立板级工程，如纯 CAN 模块、CH340 小板、电源扩展板），完成 Step 2 体检与 Step 3 ECO 修复后，**直接跳过 Step 4–6（固件/驱动/串口烧录）**，直接向用户交付修复后的原理图/脚本与打样前评审结论即可！

### Step 4：生成防幻觉 BSP 并合成真实外设业务驱动（反审自愈闭环）
- 调用 `pinbridge_generate_firmware` 生成 `include/board_pins.h`、`src/bsp_init.cpp`、`src/smoke_test.cpp`、`docs/PINOUT_HANDOFF.md`、`docs/SMOKE_CHECKLIST.md` 与 `flash_board.bat`。
- 若用户需要真实业务驱动（如点亮 OLED、读 SHT30 温湿度、控制 WS2812/继电器）：
  - 调用 `pinbridge_synthesize_drivers`（或编写 `src/user_app.cpp` 的 `PINBRIDGE:USER_CODE_BEGIN..END` 区域）；
  - **写完后必须调用 `pinbridge_audit_firmware` 反向审计**：若发现任何 `FW-DRIFT-001`（引脚漂移）或 `FW-DANGER-002`（硬编码保留脚），必须立刻修正直至 `audit.passed == true`！

### Step 5：改版同步 / 跨主控迁移
- 原理图改版后调用 `pinbridge_sync_diff`（自动过门禁，增量更新 `board_pins.h` 并 100% 保护 `src/user_app.cpp` 业务区）；
- 换芯片（如 STM32 → ESP32-C3 / CH32V307 / RP2040）调用 `pinbridge_migrate_mcu`。

### Step 6：串口烧录与 115200bps 回板冒烟验收
- 调用 `pinbridge_flash_bringup` 获取精确烧录命令、探测本机串口并解析回板串口日志：
  - 只有当 0 项 `CRITICAL` 故障 **且** 全部原理图预期 I²C 外设均收到明确 `ACK/FOUND` 时，才允许向用户宣布验收通过！

---

## 3. MCP 快速接入配置（适配全部主流 AI 客户端）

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

### 暴露的 13 个标准 MCP 工具
| 工具名 | 职责 |
|---|---|
| `pinbridge_doctor` | 探测嘉立创EDA CLI v4.1+ 与 PlatformIO 工具链 |
| `pinbridge_list_projects` | 列出内置验证套件与本机发现的嘉立创工程 |
| `pinbridge_inspect_eprj3` | 解析 `.eprj3`/`.epro2` 输出权威语义网表 IR |
| `pinbridge_check_conflicts` | 执行 20 项确定性电气/通电/降额规则体检 |
| `pinbridge_apply_eco` | 在安全隔离副本执行 ECO 写回（含只读 `.epro2` 降级） |
| `pinbridge_nl_eco` | **自然语言开放式改板 → 安全校验 → ECO 执行** |
| `pinbridge_generate_firmware` | 过门禁后生成可编译 PlatformIO BSP 与交接清单 |
| `pinbridge_synthesize_drivers` | **AI 合成真实外设业务驱动 + 反向审计自愈闭环** |
| `pinbridge_sync_diff` | 硬件改版 Diff 与过门禁增量同步（零破坏业务区） |
| `pinbridge_migrate_mcu` | 跨 17 款 MCU 自动重映射、过门禁与固件迁移 |
| `pinbridge_audit_firmware` | 反向审计已有 C/C++ 代码与最新原理图引脚一致性 |
| `pinbridge_flash_bringup` | 本机串口探测、烧录计划与严格 I²C ACK 冒烟验收 |
| `pinbridge_run_agent` | **一键启动内置多步 ReAct 软硬协同自主 Agent 闭环** |
