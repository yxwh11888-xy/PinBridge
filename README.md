# PinBridge — 面向嘉立创EDA的软硬双向闭环嵌入式开发 AI 助手

[![PinBridge CI & Real PlatformIO Compile](https://github.com/yxwh11888-xy/PinBridge/actions/workflows/ci.yml/badge.svg)](https://github.com/yxwh11888-xy/PinBridge/actions/workflows/ci.yml)

> **统一参赛话题**：`#嘉立创EDA AI生态热身赛` `#嘉立创EDA CLI API AI硬件开发工具生态热身赛`

**PinBridge** 是一款深度接入 **嘉立创EDA专业版 v4.1.126+ CLI API** 与 **`.eprj3` 工程文件** 的开源软硬协同 AI 助手，提供 **命令行 CLI + 本地中文可视化硬件 IDE（PinBridge Studio）**，打通“读懂原理图 → 拦截炸板冲突 → 真机 `SCH_Source*` 改线并自动放置立创库上拉电阻 → 一键生成并通过 PlatformIO 真编译的固件”全闭环。

## 目标验收表（实时真机实测进度）

| 目标 ID | 验收项 | 权重 | 复现命令 | 机器判定标准 | 证据路径 | 当前状态 |
|---|---|---|---|---|---|---|
| G1 | `.eprj3` 权威语义网表解析 | 20% | `pinbridge inspect examples/esp32s3_ai_badge` | 4 套工程 8/8 文件原生 `lceda-pro format validate` 0 Error / 0 Warning | [`acceptance_evidence/format_validate_v4_1_126.json`](./acceptance_evidence/format_validate_v4_1_126.json) | ✅ 真机已通过 |
| G2 | 冲突拦截与真机 `SCH_Source*` 写回 | 25% | `pinbridge check examples/esp32s3_fault_strapping_i2c --fix` | 真机 v4.1.126 自动改线 + 放置立创 `C23162` 上拉电阻，4 冲突 → 0 冲突 | [`acceptance_evidence/live_cli_eco_v4_1_126.json`](./acceptance_evidence/live_cli_eco_v4_1_126.json) | ✅ 真机已通过 |
| G3 | BSP + 防炸板自检固件真编译 | 25% | `pinbridge build examples/esp32s3_ai_badge --compile` | ESP32-S3 / ESP32-C3 / STM32F103 三板卡 PlatformIO 退出码 `0` | [`acceptance_evidence/platformio_ci_compile_verified.json`](./acceptance_evidence/platformio_ci_compile_verified.json) / [CI Run #47535782567](https://github.com/yxwh11888-xy/PinBridge/actions/runs/47535782567) | ✅ 三板卡全绿通过 |
| G4 | 挪脚增量 Sync 与跨主控迁移 | 15% | `pinbridge sync` / `pinbridge migrate` | 用户区零误改 & 跨主控迁移编译退出码 `0` | `tests/test_pinbridge_e2e.py` | ✅ 自动化已通过 |
| G5 | ≥ 10 家全球+国内主流模型厂商评测 | 15% | `pinbridge eval --vendors zhipu,siliconflow,volcengine,hunyuan` | ≥ 10 家独立厂商同代码同测试集评测 | [`eval_reports/summary.md`](./eval_reports/summary.md) | 🔄 已实测 4 家国内厂商 16/16 PASS，扩充中 |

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
