# PinBridge MCP 全主流客户端接入指南（14 大神经符号硬件工具 + 三文档 Agent Skill）

**PinBridge MCP Server** 遵循标准 **MCP 协议（JSON-RPC 2.0 over `stdio`，Protocol `2024-11-05`）**，通过一条命令 `pinbridge mcp` 即可把「读懂嘉立创 `.eprj3`/`.epro2` 原理图、20 项确定性防炸板/通电/烧录硬门禁、AI 深度电路拓扑审查（4 道反幻觉门禁 Gate 1–4）、真机 `SCH_Source*` 改线写回、自然语言受控 ECO、AI 外设驱动自愈合成、多步 ReAct Agent 闭环、串口冒烟日志验收与固件代码反向审计」14 项硬件协同能力直接注入你正在使用的任意 AI 客户端。

> 同时仓库根目录自带标准三文档 Agent Skill：[`skills/pinbridge/SKILL.md`](../skills/pinbridge/SKILL.md)（主规程）+ [`engineer_checklists.md`](../skills/pinbridge/references/engineer_checklists.md)（6 阶段资深工程师审板清单）+ [`real_board_casebook.md`](../skills/pinbridge/references/real_board_casebook.md)（真实开源板踩坑案例库），可一键复制给 Antigravity / Claude Code / Codex / Cursor，实现零额外 API 的本机强 Agent 接管审板与写驱动。

> 无论你习惯用 **Google Antigravity (Gemini)**、**Cursor**、**Claude Code**、**OpenAI Codex**，还是国内生态的 **豆包 / Trae**、**腾讯 WorkBuddy / CodeBuddy**、**DeepSeek + Cherry Studio / Cline / 通用 MCP Harness**，均可 1 分钟无痛接入。

---

## 一、前置确认（10 秒获取可执行路径）

在已完成安装（或双击运行过 `PinBridge-一键启动.bat`）的仓库目录中，可执行文件路径通常为：
- **Windows（推荐使用虚拟环境绝对路径，零 PATH 踩坑）**：`<repo-path>/.venv/Scripts/pinbridge.exe`（替换为你的实际仓库路径，或直接使用已加入 PATH 的 `pinbridge`）
- **macOS / Linux**：`/path/to/PinBridge/.venv/bin/pinbridge`

> 提示：启动 `PinBridge Studio` 后，点底部面板 **`MCP (14)`** 可一键复制针对你本机绝对路径自动生成的标准 JSON 配置。

---

## 二、全主流 AI 客户端配置速查

### 1. Google Antigravity（Gemini）
在 Antigravity 的 MCP 配置文件（如 `~/.gemini/antigravity/mcp_config.json` 或设置 → MCP Servers → Edit Config）中加入：

```json
{
  "mcpServers": {
    "pinbridge": {
      "command": "E:/your-path/PinBridge/.venv/Scripts/pinbridge.exe",
      "args": ["mcp"]
    }
  }
}
```
保存重载 MCP 后，直接在对话里说：*“用 pinbridge 检查一下 `esp32s3_fault_strapping_i2c` 有哪些炸板冲突，并帮我反向审计一下 `board_pins.h`。”*

---

### 2. Cursor
在项目根目录新建 `.cursor/mcp.json`（或在 `Settings → Tools & Integrations → MCP Servers → Add new global MCP server`）填入：

```json
{
  "mcpServers": {
    "pinbridge": {
      "command": "E:/your-path/PinBridge/.venv/Scripts/pinbridge.exe",
      "args": ["mcp"]
    }
  }
}
```

---

### 3. Claude Code（Anthropic CLI & Claude Desktop）
- **Claude Code CLI 一行命令注册**：
```bash
claude mcp add pinbridge -- "E:/your-path/PinBridge/.venv/Scripts/pinbridge.exe" mcp
```
- **Claude Desktop**（`%APPDATA%\Claude\claude_desktop_config.json`）：
```json
{
  "mcpServers": {
    "pinbridge": {
      "command": "E:/your-path/PinBridge/.venv/Scripts/pinbridge.exe",
      "args": ["mcp"]
    }
  }
}
```

---

### 4. OpenAI Codex CLI
在 `~/.codex/config.toml` 中追加标准 `[mcp_servers]` 配置块：

```toml
[mcp_servers.pinbridge]
command = "E:/your-path/PinBridge/.venv/Scripts/pinbridge.exe"
args = ["mcp"]
```

---

### 5. 字节跳动 Trae / 豆包生态（MarsCode）
打开 **Trae → 设置（Settings）→ MCP → 手动添加（Add Manually）**，选择 `stdio` 模式并粘贴：

```json
{
  "mcpServers": {
    "pinbridge": {
      "command": "E:/your-path/PinBridge/.venv/Scripts/pinbridge.exe",
      "args": ["mcp"]
    }
  }
}
```

---

### 6. 腾讯 WorkBuddy / CodeBuddy
在 **WorkBuddy / CodeBuddy → MCP 工具管理 → 添加自定义 MCP（JSON 导入）** 中粘贴：

```json
{
  "mcpServers": {
    "pinbridge": {
      "type": "stdio",
      "command": "E:/your-path/PinBridge/.venv/Scripts/pinbridge.exe",
      "args": ["mcp"]
    }
  }
}
```

---

### 7. DeepSeek / 通用开源 MCP Harness（Cherry Studio / Cline / Roo Code / Continue）
- **Cherry Studio**（配合 DeepSeek / 智谱 / 混元 / 豆包等任意模型）：进入 `设置 → MCP 服务器 → 添加服务器`，类型选 **标准输入输出（stdio）**：
  - 命令（Command）：`E:/your-path/PinBridge/.venv/Scripts/pinbridge.exe`
  - 参数（Args）：`mcp`
- **VS Code Cline / Roo Code**（`cline_mcp_settings.json`）：
```json
{
  "mcpServers": {
    "pinbridge": {
      "command": "E:/your-path/PinBridge/.venv/Scripts/pinbridge.exe",
      "args": ["mcp"],
      "disabled": false
    }
  }
}
```
- **自定义 Python Agent / DeepSeek Function-Calling Harness**：直接通过标准 `subprocess.Popen(["pinbridge", "mcp"], stdin=PIPE, stdout=PIPE)` 发送 JSON-RPC 2.0 行协议即可接入。

---

### 8. 嘉立创EDA 官方 Agent & 专业版扩展联动
- 嘉立创EDA专业版内可直接安装 **`extensions/pinbridge-lceda-extension-v0.4.0.eext`**，顶部菜单栏一键唤起 PinBridge Studio；
- 任何接入嘉立创官方 `easyeda-cli-skill` 的 Agent，可将 PinBridge MCP 与 `skills/pinbridge/SKILL.md` 作为「神经符号硬件体检 + 深度拓扑审查 + AI 驱动自愈闭环」执行节点串联使用。

---

## 三、暴露的 14 个神经符号硬件工具一览

| # | 工具名 | 核心能力 |
|---|---|---|
| 1 | `pinbridge_doctor` | 探测本机嘉立创EDA专业版 CLI 版本、在线会话与 PlatformIO 交叉编译环境 |
| 2 | `pinbridge_list_projects` | 发现 9 套内置验证工程、本机 JLCEDA 打开会话与本地 `.eprj3`/`.epro2` 工程 |
| 3 | `pinbridge_inspect_eprj3` | 解析原理图权威语义网表 IR（17 款 MCU、外设总线、供电轨、PCB 双面布局与测试点） |
| 4 | `pinbridge_check_conflicts` | 20 项数据手册级硬约束体检（引脚防炸板/电源去耦/通电烧录/器件降额/社区高频陷阱） |
| 5 | `pinbridge_deep_audit` | **AI 深度电路拓扑审查（超越规则库）**：注入多跳网表真值事实并过 4 道确定性反幻觉门禁（Gate 1 位号 + Gate 2 控制脚状态 + Gate 3 被动元件连通性图 + Gate 4 幻影子系统护栏；Gate 1–4 已完成确定性消融 PASS：6 探针拦 5 幻觉，Gate 4 拦 2 处幻影子系统，1 真实硬伤保留） |
| 6 | `pinbridge_apply_eco` | 在安全隔离副本执行受控 ECO 修复（支持真机 `SCH_Source*` 写回与只读 `.epro2` 脚本降级） |
| 7 | `pinbridge_nl_eco` | **自然语言受控 ECO 改线**：AI 规划改线方案，经芯片约束与冲突护栏强校验后才落盘 |
| 8 | `pinbridge_generate_firmware` | 生成可编译 PlatformIO BSP、自检固件、`PINOUT_HANDOFF.md` 与上电核对清单 |
| 9 | `pinbridge_synthesize_drivers` | **AI 真实外设驱动合成 + 3 轮反向审计自愈**，生成可直接运行的 `src/user_app.cpp` |
| 10 | `pinbridge_sync_diff` | 硬件改版 Diff 分析、电气门禁校验与固件增量同步（100% 保护 `src/user_app.cpp`） |
| 11 | `pinbridge_migrate_mcu` | 跨主控自动迁移与门禁复验（如 STM32F103 → ESP32-C3 / CH32V307 / RP2040）：引脚/总线角色重映射与 BSP 生成，不含完整时钟树/DMA/NVIC 重配 |
| 12 | `pinbridge_audit_firmware` | **反向审计现有固件代码**（支持 CubeMX / ESP-IDF / Arduino），拦截引脚漂移与保留脚误用 |
| 13 | `pinbridge_flash_bringup` | 扫描本机 COM 口、生成一键烧录计划并自动诊断 115200bps 串口冒烟日志 |
| 14 | `pinbridge_run_agent` | **多步 ReAct Tool-Calling 协同 Agent**：全自动执行「体检→改线→BSP→驱动自愈→报告」闭环 |

---

## 四、开箱即用实战提问范例

1. **打样前全自动扫雷**：
   > “帮我用 `pinbridge_check_conflicts` 检查 `D:/MyBoards/esp32_controller.epro2`，如果有致命冲突，说明原因并给出安全的替代引脚。”
2. **改版后反向代码对账（防烧板/外设失灵）**：
   > “我刚改完原理图，帮我调用 `pinbridge_audit_firmware` 核对当前 `include/board_pins.h` 里有哪些宏定义已经和最新原理图漂移了，并直接帮我改对。”
3. **跨主控国产替代迁移**：
   > “把 `stm32f103_sensor_node` 通过 `pinbridge_migrate_mcu` 迁移到国产 `CH32V307VCT6`，生成新的引脚交接表和可编译固件。”

---

## 五、真实 stdio 联调实测证据

本仓库已通过独立子进程启动真实 `pinbridge mcp`（JSON-RPC 2.0 over `stdin`/`stdout`）完成完整握手、14 工具发现、原理图解析、冲突拦截、深度电路拓扑审查与反向代码审计实测，原始报文归档见：[`acceptance_evidence/mcp_stdio_live_verified.json`](../acceptance_evidence/mcp_stdio_live_verified.json)。
