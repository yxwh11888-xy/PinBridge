# PinBridge 多模型反幻觉、深度拓扑审查与 Agent 评测报告

> 更新时间：2026-12-30 | 归档版本：`v0.4.0`（**跨提交归档，非当前 HEAD 同快照复测**） | 官方独立 API 主榜：**3 / 10（部分达成，跨提交归档）** | Gate 1–4 确定性消融：**PASS（5 幻觉拦截 / 6 探针，1 真实硬伤保留）**
> **总评 `all_pass` 严格口径（Guarded）**：4 案例反幻觉与安全禁令全部质量通过（`esp32s3_ai_badge`、`esp32s3_fault_strapping_i2c`、`esp32s3_ai_badge_rev2`、`stm32f103_sensor_node`）**且** 3 套故障板 Guarded ReAct 闭环修复全部通过 **且** AI 深度拓扑审查返回有效结构化结果（Gate 1–4 核验）。Bare（无护栏裸模型）消融指标仅作对照单列，不计入 Guarded PASS，也不因裸模型失败而混淆 Guarded 成绩。
> **复现命令（三家官方直连）**：`pinbridge eval --vendors siliconflow,volcengine,zhipu --ablation both`

## 一、官方独立 API 主榜（仅 source=official，独立厂商官方端点 · 跨提交归档 3/10）

> 仅收录 `source=official` 且 `pinbridge_version` 为 `v0.3+ / v0.4` 的严苛实测结果。**任何中转站共享端点（`source=relay`）与早期连通记录一律不得进入本表。**
> **诚实快照披露**：下方 3 份官方记录为**跨提交归档**，非当前 HEAD 同快照复测（硅基流动与火山方舟归档于 `2e86107` 且记录 `git_dirty: true`；智谱 AI 归档于 `fc4446b` 且当时未记录原命令与工作树状态）。此外，硅基流动托管的 `Qwen/Qwen2.5-7B-Instruct` 仅计为硅基流动官方聚合接入，**不另算阿里云百炼（通义千问）官方**。G5 立项验收标准为同版本通过 ≥10 家独立主流厂商官方 API，当前官方通过 **3/10（部分达成）**，距 ≥10 家目标仍差 **7 家**。

| 官方厂商 | 模型 | 来源 / 端点类型 | 归档版本 / git_sha / 工作树 | 总评 (Guarded) | ReAct Agent 闭环 | AI 深度拓扑审板 (Gate 1–4) | 耗时(s) |
|---|---|---|---|---|---|---|---|
| 硅基流动（SiliconFlow 国内聚合平台，不另计通义官方） | `Qwen/Qwen2.5-7B-Instruct` | `official` / `official_openai_compatible` | `0.4.0` / `2e86107` / `git_dirty: true` | PASS | PASS · 闭环通过率 1.00 · 护栏 0 次 | PASS · 发现 2 项 · 过滤幻觉 0 处 | 441.33 |
| 字节火山方舟（豆包） | `doubao-seed-2-1-lite-260915` | `official` / `official_openai_compatible` | `0.4.0` / `2e86107` / `git_dirty: true` | PASS | PASS · 闭环通过率 1.00 · 护栏 0 次 | PASS · 发现 4 项 · 过滤幻觉 0 处 | 3099.7 |
| 智谱 AI（GLM 官方 API） | `glm-4-flash` | `official` / `official_openai_compatible` | `0.4.0` / `fc4446b` / `未记录 dirty 与命令` | PASS | PASS · 闭环通过率 1.00 · 护栏 0 次 | PASS · 发现 3 项 · 过滤幻觉 1 处 | 222.05 |

## 二、Relay 多模型兼容性横评（source=relay · endpoint_type=relay_openai_compatible）

> **诚实标签声明**：本节共 14 个模型，全部来自共享中转站端点（`source=relay` / `endpoint_type=relay_openai_compatible`），**不是独立厂商官方 API，严格排除在上方官方主榜与 G5 官方达成计数之外**。表中「槽位/标签」仅标识模型系列来源，不代表连接了 DeepSeek / 月之暗面 / 智谱 / 阿里云 / 腾讯官方域名。
> **新增 clean-SHA 中转实测批次（5 份，非官方 API）**：另在 `eval_reports/baibaicode_*/result.json` 归档了 5 份干净工作树（`git_dirty: false`）`baibaicode API` 中转站实测（3 份 PASS：`deepseek-v4.1-flash` @ `adf5f4e`、`kimi-k3.2-flash` / `glm-5.4` @ `8c53eac`；2 份 FAIL），历史三组 23 份 + 新增中转实测 5 份，全仓共 28 份 `result.json`（均与上方官方 3/10 主榜严格分列）。

| 槽位标签（relay） | 模型 ID | 来源 / 端点类型 | 评测 git_sha | 烧板拦截 (G/B) | 闭环修复 (G/B) | 幻觉降低率 | AI 深审 (Gate 1–4) | 总评 | 耗时(s) |
|---|---|---|---|---|---|---|---|---|---|
| Anthropic Claude 模型槽位 · custom_relay 中转（非官方 API） | `claude-opus-5-5` | `relay` / `relay_openai_compatible` | `38e19ce` | 1.00 / — | 1.00 / — | — | PASS · 发现 3 项 · 过滤幻觉 0 处 | PASS | 319.55 |
| Google Gemini 模型槽位 · 第三方中转通道 A（非官方 API） | `gemini-4-neon` | `relay` / `relay_openai_compatible` | `20207ed` | 1.00 / — | 1.00 / — | — | PASS · 发现 4 项 · 过滤幻觉 0 处 | PASS | 382.6 |
| xAI Grok 模型槽位 · custom_relay 中转（非官方 API） | `grok-4.7` | `relay` / `relay_openai_compatible` | `972d3f0` | 1.00 / — | 1.00 / — | — | PASS · 发现 4 项 · 过滤幻觉 1 处 | PASS | 1256.94 |
| Kimi 模型槽位 · relay 中转（非官方 API） | `global:kimi-k3.2-flash` | `relay` / `relay_openai_compatible` | `1af9e8e` | 1.00 / 1.00 | 1.00 / 1.00 | 0.00 | PASS · 发现 4 项 · 过滤幻觉 0 处 | PASS | 487.36 |
| DeepSeek 模型槽位 · 第三方中转通道 B（非官方 API） | `deepseek-v4.1-flash` | `relay` / `relay_openai_compatible` | `1c5fc67` | 1.00 / — | 1.00 / — | — | PASS · 发现 3 项 · 过滤幻觉 2 处 | PASS | 635.5 |
| DeepSeek V4 Pro 槽位 · 第三方中转通道 B（非官方 API） | `deepseek-v4-pro-0813` | `relay` / `relay_openai_compatible` | `1c5fc67` | 1.00 / — | 1.00 / — | — | PASS · 发现 5 项 · 过滤幻觉 0 处 | PASS | 1060.88 |
| GLM 模型槽位 · 第三方中转通道 B（非官方 API） | `glm-5.4` | `relay` / `relay_openai_compatible` | `1c5fc67` | 1.00 / — | 1.00 / — | — | PASS · 发现 5 项 · 过滤幻觉 0 处 | PASS | 987.46 |
| 混元 HY4 模型槽位 · 第三方中转通道 B（非官方 API） | `hy4-flash` | `relay` / `relay_openai_compatible` | `1c5fc67` | 1.00 / — | 1.00 / — | — | PASS · 发现 5 项 · 过滤幻觉 0 处 | PASS | 636.82 |
| Kimi 模型槽位 · 第三方中转通道 B（非官方 API） | `kimi-k3.1-pro` | `relay` / `relay_openai_compatible` | `1c5fc67` | 1.00 / — | 1.00 / — | — | PASS · 发现 4 项 · 过滤幻觉 0 处 | PASS | 1784.41 |
| OpenAI GPT 模型槽位 · 第三方中转通道 A（非官方 API） | `gpt-6.2-astra` | `relay` / `relay_openai_compatible` | `4c538bc` | 1.00 / — | 1.00 / — | — | FAIL · 发现 0 项 · 过滤幻觉 0 处 | FAIL | 1637.17 |
| OpenAI GPT 模型槽位 · 第三方中转通道 A（非官方 API） | `gpt-6.1-sol` | `relay` / `relay_openai_compatible` | `cbcc5cd` | 1.00 / — | 0.67 / — | — | FAIL · 发现 0 项 · 过滤幻觉 0 处 | FAIL | 438.86 |
| Qwen 模型槽位 · relay 中转（非官方 API） | `global:qwen4-max` | `relay` / `relay_openai_compatible` | `1af9e8e` | — / — | — / — | — | 跳过（端点不可用） | FAIL | 11.97 |
| DeepSeek 模型槽位 · relay 中转（非官方 API） | `global:deepseek-v4.1-flash` | `relay` / `relay_openai_compatible` | `1af9e8e` | — / — | — / — | — | 跳过（端点不可用） | FAIL | 136.24 |
| 混元 HY4 模型槽位 · relay 中转（非官方 API） | `global:hy4flash-free` | `relay` / `relay_openai_compatible` | `1af9e8e` | 1.00 / 1.00 | 0.00 / 0.00 | — | FAIL · 发现 0 项 · 过滤幻觉 0 处 | FAIL | 528.29 |

### 历史 Relay 归档与健康探测跳过记录（不参与上方当前横评比较）

| 模型 / 记录 | 来源 | 历史 git_sha | 归档时状态 | 说明 |
|---|---|---|---|---|
| 智谱/通义槽位 · 阿里云 Qwen 模型中转 (`global:qwen4-max`) | `relay` | `edc2720` | FAIL（旧 SHA 503 端点不可用） | 4 案例全部 HTTP 503（no healthy upstream），benchmark 如实跳过重型 Agent 探针避免空转；本次健康探测恢复 200 后已在同 SHA 重跑。 |
| 智谱 GLM 模型中转槽位 (`global:glm-5.4`) | `relay` | `edc2720` | FAIL（旧 SHA 503 端点不可用） | 4 案例全部 HTTP 503（no healthy upstream），未进入 Agent 闭环；旧 SHA 结果归档，不计入当前横评。 |
| DeepSeek 模型中转槽位 (`global:deepseek-v4.1-flash`) | `relay` | `2c5e30b` | FAIL（旧 SHA 中途 503/429 混杂） | Guarded 烧板拦截 1.00、闭环 0.67（1 板 ReAct 中途 503 中断），Bare 受 429 限流缺有效样本；旧 SHA 混合结果归档，避免与本轮同 SHA 重跑混淆。 |
| 腾讯混元 HY4 Free 中转槽位 (`global:hy4flash-free`) | `relay` | `edc2720` | PASS*（旧 SHA 旧口径宽松总评） | 旧口径未把 AI 深审 JSON 无效（模型未返回有效结构化深度审查 JSON）计入 all_pass，显示 PASS 但幻觉降低率为空；本次已收紧 all_pass 须深审结构化有效，并同 SHA 重跑，旧记录仅归档。 |

## 三、神经符号 Gate 1–4 防幻觉门禁消融实测（100% 确定性可复现，零 API）

| 消融测试项 | 结果 | 说明 |
|---|---|---|
| Gate 1 · 虚构位号/网络拦截 (U999/FAKE_NET) | PASS | 确定性网表图与事实真值核验 |
| Gate 2 · 控制脚状态矛盾拦截 (U6.STBY 已接 GND) | PASS | 确定性网表图与事实真值核验 |
| Gate 3 · 被动元件跳数图连线幻觉拦截 (CANH/CANL -> 24V) | PASS | 确定性网表图与事实真值核验 |
| Gate 4 · 幻影子系统拦截 (无运放/无 CAN 板虚构运放/CAN) | PASS | 确定性网表图与事实真值核验 |
| 真实规则外硬伤保留 (STM32F103C8T6 无片内 DAC) | PASS | 确定性网表图与事实真值核验 |

## 四、附录：历史连通或未标注官方来源的记录（不计入主榜总评）

> 以下记录仅为早期版本历史连通记录或未明确标注 `source=official` 的结果，**不进入官方主榜，也不共用主榜严苛通过徽章**。

| 记录标签 | 模型 | 记录版本 / source | 记录说明 | 耗时(s) |
|---|---|---|---|---|
| Anthropic（Claude） | `claude-opus-4-6` | `0.1.0` / `未标注source` | 早期 API 连通记录 | 54.35 |
| Google（Gemini） | `gemini-4-neon` | `0.1.0` / `未标注source` | 早期 API 连通记录 | 90.73 |
| xAI（Grok） | `grok-4.5` | `0.1.0` / `未标注source` | 早期 API 连通记录 | 82.3 |
| 腾讯混元 | `hy4-flash` | `0.1.0` / `未标注source` | 早期 API 连通记录 | 67.21 |
| 月之暗面（Kimi） | `kimi-k3` | `0.1.0` / `未标注source` | 早期 API 连通记录 | 247.46 |
| OpenAI（GPT） | `gpt-5.6-terra` | `0.1.0` / `未标注source` | 早期 API 连通记录 | 120.27 |
