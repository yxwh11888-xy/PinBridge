# 参与 PinBridge 开源共创指南（支持 AI 编程助手 5 分钟提 PR！）

欢迎任何硬件工程师、嵌入式开发者与 AI 编程爱好者参与 PinBridge 生态共创！

PinBridge 将**芯片引脚约束规则（`chips/*.json`）**与**外设冒烟自检模板**完全解耦为结构化 JSON/YAML 文件。你甚至可以直接把常用芯片（如 `CH32V003`、`GD32F103`、`RP2040`、`SHT30`、`MPU6050`）的官方数据手册交给你的 AI 编程助手，按以下步骤在 5 分钟内贡献一条可自动验证的真实 PR：

1. Fork 本仓库并在本地克隆；
2. 复制 `chips/_schema.json` 作为规范参考，新增 `chips/<chip_name>.json`（标明 Strapping 引脚、纯输入引脚、I2C/SPI/UART 复用表、电源域与手册页码溯源）；
3. 运行本地校验：`pytest tests/test_chip_schemas.py` 确认全部通过；
4. 提交 Pull Request，PR 描述中附带芯片型号及手册出处。

所有通过自动校验并合入的贡献者都会被记录在项目致谢名单中！
