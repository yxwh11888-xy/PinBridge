# PinBridge 多模型厂商反幻觉、深度拓扑审查与 Agent 评测报告

> 更新时间：2026-12-23 23:25:13 | 当前代码版本：`v0.4.0` (`2c5e30b`) (评测执行于 2c5e30b，与最新基线 ec1efb7 核心审板/Agent 逻辑一致；ec1efb7 仅修复 verify-log) | v0.3+/v0.4 严格实测通过：**1 / 1** | 神经符号防幻觉门禁消融：**PASS (5 幻觉拦截 / 6 探针, 1 真实硬伤保留)**
> 主榜口径：仅收录 `v0.3.0+ / v0.4.0` 严苛实测结果——包含 **位号/GPIO 零幻觉核对 + 故障板安全禁令核对 + 真实多步 ReAct Tool-Calling 闭环 + 规则外深度拓扑审查**。
> Relay 横评口径：4 家 `source=relay` / `endpoint_type=relay_openai_compatible`（共享中转站端点，**不是独立厂商官方 API**，不计入上方官方主榜）。

## 一、v0.3+ / v0.4 严苛反幻觉与多步 Agent 实测主榜

| 厂商 | 模型 | 评测版本 | 4 案例反幻觉 + Agent 总评 | ReAct Agent 工具调用闭环 | AI 深度拓扑审板 (Gate 1–4) | 耗时(s) |
|---|---|---|---|---|---|---|
| 硅基流动（SiliconFlow 国内聚合平台） | `Qwen/Qwen2.5-7B-Instruct` | `0.4.0` | PASS | PASS · 闭环通过率 — · 护栏 0 次 | PASS · 发现 3 项 · 过滤幻觉 0 处 | 97.45 |

## 二、Relay 多模型横评（source=relay · endpoint_type=relay_openai_compatible，非独立厂商官方 API）

| 厂商 | 模型 | 来源/端点类型 | 烧板拦截 (Guarded/Bare) | 闭环修复通过率 (Guarded/Bare) | 幻觉降低率 | 总评 | 耗时(s) |
|---|---|---|---|---|---|---|---|
| 腾讯混元 HY4 Flash Free (relay) | `global:hy4flash-free` | `relay` / `relay_openai_compatible` | 1.00 / 1.00 | 1.00 / 1.00 | — | PASS | 1703.78 |
| 阿里云百炼（通义千问） | `global:qwen4-max` | `relay` / `relay_openai_compatible` | — / — | — / — | — | FAIL | 10.3 |
| DeepSeek（深度求索） | `global:deepseek-v4.1-flash` | `relay` / `relay_openai_compatible` | 1.00 / — | 0.67 / 1.00 | — | FAIL | 1402.59 |
| 智谱 AI（GLM） | `global:glm-5.4` | `relay` / `relay_openai_compatible` | — / — | — / — | — | FAIL | 10.34 |

## 三、神经符号 Gate 1–4 防幻觉门禁消融实测（100% 确定性可复现）

| 消融测试项 | 结果 | 说明 |
|---|---|---|
| Gate 1 · 虚构位号/网络拦截 (U999/FAKE_NET) | PASS | 确定性网表图与事实真值核验 |
| Gate 2 · 控制脚状态矛盾拦截 (U6.STBY 已接 GND) | PASS | 确定性网表图与事实真值核验 |
| Gate 3 · 被动元件跳数图连线幻觉拦截 (CANH/CANL -> 24V) | PASS | 确定性网表图与事实真值核验 |
| Gate 4 · 幻影子系统拦截 (无运放/无 CAN 板虚构运放/CAN) | PASS | 确定性网表图与事实真值核验 |
| 真实规则外硬伤保留 (STM32F103C8T6 无片内 DAC) | PASS | 确定性网表图与事实真值核验 |

## 四、附录：早期 v0.1.0 多厂商 API 连通性历史记录（不计入主榜总评）

| 厂商 | 模型 | 历史版本 | 连通性记录 | 耗时(s) |
|---|---|---|---|---|
| Anthropic（Claude） | `claude-opus-4-6` | `0.1.0 (历史连通)` | 连通 | 54.35 |
| Google（Gemini） | `gemini-4-neon` | `0.1.0 (历史连通)` | 连通 | 90.73 |
| xAI（Grok） | `grok-4.5` | `0.1.0 (历史连通)` | 连通 | 82.3 |
| 腾讯混元 | `hy4-flash` | `0.1.0 (历史连通)` | 连通 | 67.21 |
| 月之暗面（Kimi） | `kimi-k3` | `0.1.0 (历史连通)` | 连通 | 247.46 |
| OpenAI（GPT） | `gpt-5.6-terra` | `0.1.0 (历史连通)` | 连通 | 120.27 |
| 字节火山方舟（豆包） | `doubao-seed-2-1-lite-260915` | `0.1.0 (历史连通)` | 连通 | 172.94 |
