# PinBridge 模型配置与多模型兼容性说明

PinBridge 的规则核验（20 条电气与通电/烧录检查）、网表解析、副本改线、固件生成、代码反审和串口日志解析全部在本地由 Python 确定性执行，**不依赖任何外部大模型 API**。

只有在以下场景才会调用大模型：
- `pinbridge deep-audit`：规则库之外的深度电路拓扑审查（模拟电路、器件降额、芯片外设能力核验等）
- `pinbridge synth-drivers`：按原理图外设自动生成 `src/user_app.cpp` 业务驱动代码
- `pinbridge agent` / `pinbridge nl-eco`：多步自主编排或自然语言改线规划

---

## 一、如何配置模型接口

参考仓库根目录的 [`config/providers.example.yaml`](../config/providers.example.yaml) 与 [`.env.example`](../.env.example)。

默认配置为 `default_provider: auto`：
1. **官方直连优先**：只要在环境变量或 `.env` 中填入对应厂商的官方 Key（如 `SILICONFLOW_API_KEY`、`DEEPSEEK_API_KEY`、`ZHIPU_API_KEY`、`VOLCENGINE_API_KEY`、`DASHSCOPE_API_KEY`、`MOONSHOT_API_KEY` 等），程序会自动选择对应的官方 HTTPS 端点，不会默认切到第三方中转。
2. **显式指定渠道不静默切换**：使用 `--provider <id>` 指定某个模型渠道时，如果该渠道未配置 Key 或调用失败，会直接报错，不会静默跳到其他服务商。
3. **兼容 OpenAI 协议的自定义端点**：如需使用自建网关或第三方兼容服务，通过 `--provider custom_relay` 并设置 `PINBRIDGE_API_BASE`、`PINBRIDGE_API_KEY`、`PINBRIDGE_MODEL` 显式开启。
4. **本地离线模型**：安装 [Ollama](https://ollama.com/) 后可直接选择 `ollama_local` 槽位，全程离线运行。

---

## 二、官方直连 API 实测记录

统一评测命令：

```bash
pinbridge eval --vendors siliconflow,volcengine,zhipu --ablation both
```

评测内容涵盖 4 套固定样例板核验（`esp32s3_ai_badge`、`esp32s3_fault_strapping_i2c`、`esp32s3_ai_badge_rev2`、`stm32f103_sensor_node`）、3 套故障板的自动排查修复闭环，以及规则外深度电路审查。

| 厂商（官方直连） | 模型名称 | 归档快照 | 评测结果 | 耗时 | 原始记录 |
|---|---|---|---|---|---|
| 硅基流动（SiliconFlow） | `Qwen/Qwen2.5-7B-Instruct` | `v0.4.0` (`2e86107`) | 通过（闭环 3/3，深审有效） | 441.3s | [`eval_reports/siliconflow/result.json`](../eval_reports/siliconflow/result.json) |
| 字节火山方舟（豆包） | `doubao-seed-2-1-lite-260915` | `v0.4.0` (`2e86107`) | 通过（闭环 3/3，深审有效） | 3099.7s | [`eval_reports/volcengine/result.json`](../eval_reports/volcengine/result.json) |
| 智谱 AI（GLM） | `glm-4-flash` | `v0.4.0` (`fc4446b`) | 通过（闭环 3/3，深审过滤 1 处误报） | 222.1s | [`eval_reports/zhipu/result.json`](../eval_reports/zhipu/result.json) |

说明：
- 以上 3 份记录为跨提交归档，其中硅基流动托管的 Qwen 模型仅计作硅基流动官方平台接入，不重复计为阿里云百炼官方。
- 目前官方直连实测覆盖 3 家厂商，后续会继续在统一版本上补测更多独立厂商官方接口。

---

## 三、深度审查的网表交叉核对机制

中小参数模型在看电路网表时偶尔会“看串线”或凭印象猜测电路结构。PinBridge 在展示深度审查建议前，会在本地用确定性代码把模型的每条结论与真实网表逐项交叉核对：

1. **位号与网络存在性检查**：模型引用了原理图里根本不存在的位号（例如 `U999`）或虚构网络名时，自动剔除。
2. **控制引脚状态核对**：例如收发器的 `STBY` 脚在网表中已明确接 `GND`，若模型误报为“引脚悬空”，直接过滤。
3. **无源元件连通路径核验**：模型声称某信号线连到了高压轨时，程序在真实网表连通图上检查是否存在电气路径，不连通则判为误报并过滤。
4. **板级子系统存在性核验**：原理图里并没有运放或 CAN 收发器时，过滤掉模型围绕这些不存在电路展开的猜测。

上述 4 项本地核对逻辑可通过 `pytest tests/test_phase123_ablation.py` 离线复现：6 组对照探针中准确拦截 5 处典型误报，同时完整保留 1 处真实硬件缺陷（`STM32F103C8T6` 无片内 DAC）。

---

## 四、多模型兼容横评与原始日志

除了官方直连测试外，仓库的 `eval_reports/` 目录还保留了通过 OpenAI 兼容通道进行的 DeepSeek、Kimi、GLM、混元、Claude、Gemini、Grok、GPT 等多模型兼容性测试日志（包含通过与失败/超时/上游限流的完整原始记录，不计入官方直连统计）。

如需查阅全部 28 份脱敏 JSON 原始数据与汇总明细，请直接查看：
- 机器生成汇总表：[`eval_reports/summary.md`](../eval_reports/summary.md)
- 各模型原始输出：`eval_reports/<provider>/result.json`
