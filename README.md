# PinBridge — 面向嘉立创EDA的软硬双向闭环嵌入式开发 AI 助手

> **统一参赛话题**：`#嘉立创EDA AI生态热身赛` `#嘉立创EDA CLI API AI硬件开发工具生态热身赛`

**PinBridge** 是一款深度接入 **嘉立创EDA专业版 CLI API** 与 **`.eprj3` 工程文件** 的开源软硬协同 AI 助手，提供 **命令行 CLI + 本地中文可视化工作台（PinBridge Studio）+ MCP Server** 三种形态。

它致力于彻底消除“画完电路板写不出底层固件、连线懵圈、首板上电炸板、挪脚改版忘改代码”的软硬断层：
1. **读懂原理图**：解析 `.eprj3` 权威网表与外设拓扑，结合芯片手册结构化约束库检测致命硬件冲突（如 Strapping 启动脚被拉低、I2C 缺上拉、只读引脚误接输出）；
2. **受控改图写回**：经用户确认后，调用 `lceda-pro CLI`（`SCH_Source*` + `SCH_SourcePin.getGeometry` + 异步持久化/一致性屏障）在工程副本中自动完成安全换脚与冲突标注；
3. **一键出固件并真编译**：自动生成可编译的 BSP、外设驱动与**上电冒烟自检固件**，接入本地 PlatformIO 交叉编译器实现 `0 Error` 闭环验证，并基于稳定 `PCB_Primitive*` 导出带焊盘坐标的上电排障导引图；
4. **改版与跨主控同步**：原理图挪脚或更换主控（如 ESP32-C3 ↔ ESP32-S3 / STM32F103）后，自动计算语义网表 Diff，输出不破坏业务代码的最小化 Patch；
5. **国内合规多模型兼容**：原生适配 **10+ 国内已备案合规主流大模型厂商**（DeepSeek、阿里云百炼通义、智谱 AI、Kimi、火山方舟豆包、腾讯混元、百度千帆、MiniMax、讯飞星火、阶跃星辰等）及本地离线 Ollama 模型。

## 目标验收表（持续更新中）

| 目标 ID | 验收项 | 权重 | 复现命令 | 机器判定标准 | 证据路径 | 当前状态 |
|---|---|---|---|---|---|---|
| G1 | `.eprj3` 权威语义网表解析 | 20% | `pinbridge inspect examples/esp32s3_ai_badge` | Schema 校验通过 & 关键网络 100% 匹配 | `acceptance_evidence/G1/` | 🚧 开发中 |
| G2 | 冲突拦截与 CLI 受控写回 | 25% | `pinbridge check examples/esp32s3_fault_strapping_i2c --fix` | 拦截 3/3 故障；写回重检 0 Error | `acceptance_evidence/G2/` | 🚧 开发中 |
| G3 | BSP + 防炸板自检固件真编译 | 25% | `pinbridge build examples/esp32s3_ai_badge` | PlatformIO/GCC 退出码 `0` | `acceptance_evidence/G3/` | 🚧 开发中 |
| G4 | 挪脚增量 Sync 与跨主控迁移 | 15% | `pinbridge sync` / `pinbridge migrate` | 用户区零误改 & 双平台编译退出码 `0` | `acceptance_evidence/G4/` | 🚧 开发中 |
| G5 | ≥ 10 家国内合规模型厂商评测 | 15% | `pinbridge eval --suite v1 --all-vendors` | ≥ 10 家独立厂商全部 4 案例 PASS | `eval_reports/summary.md` | 🚧 开发中 |

## 项目分层目录结构

```text
pinbridge/
├── src/pinbridge/
│   ├── eda/        # 嘉立创EDA CLI探测、异步一致性屏障、.eprj3解析、PCB只读层
│   ├── core/       # 确定性语义网表IR、芯片硬约束求解器、改版Diff引擎
│   ├── agents/     # 冲突ECO、BSP/驱动生成、冒烟自检固件、跨主控迁移Agent
│   ├── eval/       # 10+主流模型厂商同版本同测试集自动化评测Harness
│   └── studio/     # 本地中文可视化Web工作台（PinBridge Studio）
├── chips/          # 插件化芯片约束规则库（支持社区AI共创提PR）
├── examples/       # 4套开箱即用可运行 .eprj3 测试案例
├── acceptance_evidence/  # 供AI评审与专家复核的机器验收证据
└── eval_reports/   # 多模型厂商实测原始日志与汇总榜单
```

## 开源许可
本项目采用 MIT 协议开源。欢迎通过 [CONTRIBUTING.md](./CONTRIBUTING.md) 参与芯片约束库与外设自检模板共创！
