---
name: pinbridge
description: 面向嘉立创EDA专业版（.eprj3 / .epro2）的神经符号软硬协同硬件 AI Agent Skill。定义 Python 确定性底座、内置轻量模型与本机强 Agent 的三层能力分工、用户 6 类高频痛点问答 SOP、网表图连通性防幻觉拦截与诚实分级交付规范。
---

# PinBridge — 嘉立创EDA 软硬协同 AI Agent 标准作业 Skill (`v0.4.0`)

> **三文档按需加载结构（保持 Agent 上下文轻量）**：
> - **主操作规程（本文件）**：三层分工、6 类用户意图路由、A/B/C 能力边界、4 道防幻觉协议与 14 个 MCP 工具。
> - **工程师 6 阶段审板清单**：执行规则外深审或打样前复核时，按需读取 `references/engineer_checklists.md`。
> - **真实开源板踩坑案例库**：需要参照真实板故障分级或幻觉拦截范例时，按需读取 `references/real_board_casebook.md`。

---

## 1. 三层能力分工（绝不拿死规则冒充 AI，也绝不放任大模型猜引脚）

| 层级 | 执行引擎 | 必须承担的工作 | 明确的能力边界 |
|---|---|---|---|
| **L1 确定性底座** | PinBridge Python 内核 | `.eprj3/.epro2` 网表解析、20 条电气/通电/烧录/降额硬红线、受控 ECO 写回、固件引脚反审门禁（0.1s，0 幻觉） | 只覆盖已编码规则，无法理解模拟运放增益、芯片有无片内 DAC、电感饱和电流等语义设计问题 |
| **L2 内置轻量模型** | Studio 配置的云/本地模型（Qwen-7B / GLM-Flash / DeepSeek 等） | 在 L1 注入“已核验多跳拓扑事实”前提下，通过 `pinbridge_deep_audit` 做规则外初筛、按自然语言写驱动并走反审自愈 | 小参数模型仍可能出现跨网络连线幻觉，**所有结论强制过 L1 网表连通性图门禁**，未核验项静默拦截 |
| **L3 本机强 Agent** | 挂载本 Skill + MCP 的前沿编程智能体（Antigravity / Claude Code / Cursor / OpenClaw，免额外 API） | 读取完整网表 + `references/engineer_checklists.md`，完成首席硬件工程师级拓扑深审与工程级固件编写 | 仍不得脱离 L1 工具链凭记忆猜引脚，每次代码产出必须过 `pinbridge_audit_firmware` 归零 |

---

## 2. 真实用户的 6 类高频提问与标准应答 Playbook

### 意图 1：「通电会不会烧？能不能直接打样/烧录？」
- **执行链路**：`pinbridge_inspect_eprj3` → `pinbridge_check_conflicts`（L1 20 项红线）。
- **门禁规则**：存在 `CRITICAL` 时立刻判定 **禁止直接打样/上电**；若 `mcu_chip == null`（纯扩展板/接口小板），明确切入板级电源/Type-C/USB 体检模式并跳过固件步骤。
- **回复结构**：明确结论（可打样 / 拦截 N 项）→ L1 确定性隐患（位号 + 实测值 + 失效后果）→ 下一步可执行动作。

### 意图 2：「除了基础规则，还有没有模拟/耐压/选型/重映射等隐蔽坑？」
- **执行链路**：先跑 `pinbridge_check_conflicts` 排除已报项 → 调 `pinbridge_deep_audit`（L2）或由 L3 结合 `references/engineer_checklists.md` 对完整网表做规则外深审 → 强制过 4 道防幻觉门禁。
- **回复结构**：`[确定性铁证]` + `[AI 深度发现 · 网表真值已核验]`（按 `HIGH / MEDIUM / INFO` 列真实位号、真实网络、原理与量化整改值）+ `[防幻觉核验状态]`。

### 意图 3：「查出问题了，你能直接帮我修好 / 改掉原图吗？」
- **核心原则（诚实分级，严禁吹牛糊弄）**：
  - **A 级（`.eprj3` 可自动写回的规则层冲突）**：挪开 Strapping/保留脚、补 I²C 4.7kΩ 上拉或 Type-C 5.1kΩ 下拉、对调 TX/RX → 调 `pinbridge_apply_eco` 在安全隔离副本落盘 + 二次复验归零 + 输出修复版 `.eprj3`。
  - **B 级（只读 `.epro2` 单文件中的可自动 ECO 项）**：明确说明 `.epro2` 为只读归档，生成嘉立创专业版 `SCH_Source*` JS 写回脚本，并提示在立创另存为 `.eprj3` 后即可一键写回。
  - **C 级（芯片换型 / 功率器件升级 / 模拟架构重构）**：如主控选成无片内 DAC 的 `STM32F103C8T6`、功率电感饱和电流不足、运放增益超限 → **严禁宣称自动修好**，必须诚实交付 **BOM 替代型号 + 关键参数 + 原理图手工改动步骤 + 固件适配说明**（范例见 `references/real_board_casebook.md`）。

### 意图 4：「帮我把 XX 引脚改到空闲脚 / 补一颗指定阻值电阻」
- **执行链路**：`pinbridge_nl_eco` → 校验原引脚与目标脚安全 → 落盘副本 → 强制二次复验；若新增任何 `CRITICAL` 自动回滚并说明拦截原因。

### 意图 5：「按我的需求直接写业务固件/驱动，能直接编译烧录吗？」
- **执行链路**：确认 `check.passed == true` 且存在主控 → `pinbridge_generate_firmware` 生成权威 `board_pins.h` → `pinbridge_synthesize_drivers`（或 L3 编写 `src/user_app.cpp`，**严禁裸数字引脚**）→ `pinbridge_audit_firmware` 反审自愈直至 `passed == true`。

### 意图 6：「板子焊好了串口没反应 / I²C 扫不到 / 改版后程序挂了」
- **执行链路**：有旧代码走 `pinbridge_audit_firmware` / `pinbridge_sync_diff`（100% 保留 `PINBRIDGE:USER_CODE_BEGIN..END`）；有上电串口日志走 `pinbridge_flash_bringup` 严格按 `0xXX ACK/ONLINE` 验收并输出根因定位。

---

## 3. 防幻觉核验与纠偏协议（4 道确定性拦截 Gate 1–4）

1. **Gate 1 · 位号与网络存在性拦截**：AI 引用不存在的位号（如 `U999`）或虚构网络，自动剔除；无真实锚点的整条发现丢弃。
2. **Gate 2 · 引脚状态矛盾拦截**：把网表中已明确接 `GND/3V3` 的控制脚（如 `STBY`）说成“未连接”，或把已接分压网络的主控脚（如 `PB0`）说成“悬空”，直接拦截。
3. **Gate 3 · 网表连通性图拦截**：AI 声称“网络 A 连接到网络 B”（如 `CANH/CANL` 连到 `24V`）时，内核在被动元件跳数图上核验真实通路；不连通则判为连线幻觉并静默过滤。
4. **Gate 4 · 幻影子系统护栏**：当板上不存在运放或 CAN 收发器硬件时，拦截模型关于运放/CAN 子系统的编造发现（已完成确定性消融：单独拦下 2 处无运放/无 CAN 板虚构的运放/CAN 子系统发现）。

> 消融证据口径：Gate 1–4 已完成确定性消融 PASS（6 探针拦 5 幻觉，Gate 4 拦 2 处幻影子系统，1 真实硬伤保留，见仓库 `eval_reports/summary.md` §三）。固件代码反向审计（裸引脚/漂移拦截）在 `pinbridge_audit_firmware` 中独立执行，不占 Gate 编号。

> **触发幻觉拦截时的沟通规范**：不向用户展示被拦截的错误信息；透明注明已过滤 N 条与网表矛盾的模型推测；若剩余高可信深度发现为 0，诚实建议切换更强模型或本机 Agent（MCP 模式）复审。

---

## 4. 强制 6 步标准执行顺序（MCP / CLI）

1. **锁定工程**：`pinbridge_doctor` → `pinbridge_inspect_eprj3`
2. **红线体检**：`pinbridge_check_conflicts`（20 项确定性规则）
3. **规则外深审 + 分级修复**：`pinbridge_deep_audit` → A/B 类走 `pinbridge_apply_eco` / `pinbridge_nl_eco`，C 类输出 BOM 换型与手工改图清单（无主控扩展板在此交付）
4. **BSP 与自愈驱动**：`pinbridge_generate_firmware` → `pinbridge_synthesize_drivers` → `pinbridge_audit_firmware`（0 违规）
5. **改版同步 / 跨主控迁移**：`pinbridge_sync_diff` / `pinbridge_migrate_mcu`
6. **烧录与冒烟验收**：`pinbridge_flash_bringup`（0 `CRITICAL` 且全部预期外设明确 `ACK` 才判通过）

---

## 5. MCP 快速接入配置与 14 个标准工具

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

| # | 工具名 | 职责 |
|---|---|---|
| 1 | `pinbridge_doctor` | 探测嘉立创EDA CLI v4.1+ 与 PlatformIO 工具链 |
| 2 | `pinbridge_list_projects` | 列出内置验证套件与本机发现的嘉立创工程 |
| 3 | `pinbridge_inspect_eprj3` | 解析 `.eprj3`/`.epro2` 输出权威语义网表 IR |
| 4 | `pinbridge_check_conflicts` | 执行 20 项确定性电气/通电/降额规则体检 |
| 5 | `pinbridge_deep_audit` | 超越规则库的 AI 深度电路拓扑审查 + 4 道反幻觉网表核验（Gate 1–4 均已完成确定性消融） |
| 6 | `pinbridge_apply_eco` | 在安全隔离副本执行 ECO 写回（含只读 `.epro2` 降级） |
| 7 | `pinbridge_nl_eco` | 自然语言开放式改板 → 安全校验 → ECO 执行与异常回滚 |
| 8 | `pinbridge_generate_firmware` | 过门禁后生成可编译 PlatformIO BSP 与交接清单 |
| 9 | `pinbridge_synthesize_drivers` | AI 合成真实外设业务驱动 + 反向审计自愈闭环 |
| 10 | `pinbridge_sync_diff` | 硬件改版 Diff 与过门禁增量同步（保护业务代码区） |
| 11 | `pinbridge_migrate_mcu` | 跨 17 款 MCU 自动重映射、过门禁与固件迁移 |
| 12 | `pinbridge_audit_firmware` | 反向审计已有 C/C++ 代码与最新原理图引脚一致性 |
| 13 | `pinbridge_flash_bringup` | 本机串口探测、烧录计划与严格 I²C ACK 冒烟验收 |
| 14 | `pinbridge_run_agent` | 一键启动多步 ReAct 软硬协同自主 Agent 闭环 |
