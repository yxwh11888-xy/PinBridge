from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from pinbridge.agents.firmware_gen import generate_firmware_project
from pinbridge.core.diff_engine import diff_projects, plan_cross_mcu_migration
from pinbridge.core.solver import check_hardware_conflicts
from pinbridge.eda.cli_eco import apply_eco_to_project_copy
from pinbridge.eda.detector import detect_environment
from pinbridge.eda.eprj3_parser import parse_eprj3_project
from pinbridge.eval.benchmark import run_vendor_benchmark

app = typer.Typer(help="PinBridge — 面向嘉立创EDA专业版的软硬双向闭环嵌入式开发 AI 助手")
console = Console()


@app.command()
def doctor() -> None:
    """检测嘉立创EDA专业版 CLI、版本门控及 PlatformIO 交叉编译环境。"""
    res = detect_environment(check_doctor=True)
    console.print_json(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))


@app.command()
def inspect(project: str = typer.Argument(..., help=".eprj3 工程目录路径")) -> None:
    """解析 .eprj3 原理图与 PCB，输出确定性语义网表 IR。"""
    ir = parse_eprj3_project(project)
    console.print_json(ir.model_dump_json(indent=2))


@app.command()
def check(
    project: str = typer.Argument(..., help=".eprj3 工程目录路径"),
    fix: bool = typer.Option(False, "--fix", help="若发现冲突，在工程安全副本上执行受控 ECO 修复"),
) -> None:
    """执行软硬引脚约束与防炸板冲突检测；可选在安全副本上执行受控 ECO。"""
    ir = parse_eprj3_project(project)
    rep = check_hardware_conflicts(ir)
    table = Table(title=f"PinBridge 硬件冲突体检 — {ir.project_name} ({ir.mcu_chip})")
    table.add_column("规则码")
    table.add_column("级别")
    table.add_column("器件/引脚")
    table.add_column("问题说明")
    for c in rep.conflicts:
        table.add_row(c.code, c.severity, f"{c.designator} / {c.mcu_pin or '-'}", c.title)
    console.print(table)
    console.print(rep.summary)

    if fix and rep.eco_plan:
        env = detect_environment(check_doctor=True)
        eco_res = apply_eco_to_project_copy(project, rep.eco_plan, eda_env=env)
        console.print("[bold green]受控 ECO 已执行：[/bold green]")
        console.print_json(json.dumps(eco_res, ensure_ascii=False, indent=2))
        fixed_ir = parse_eprj3_project(eco_res["output_project_dir"])
        recheck = check_hardware_conflicts(fixed_ir)
        console.print(f"[bold]二次复验结果：[/bold]{recheck.summary}")
        if not recheck.passed:
            raise typer.Exit(code=2)
    elif not rep.passed:
        raise typer.Exit(code=1)


@app.command()
def build(
    project: str = typer.Argument(..., help=".eprj3 工程目录路径"),
    out: str = typer.Option("out_firmware", "--out", "-o", help="固件输出目录"),
    compile_fw: bool = typer.Option(False, "--compile", help="调用本地 PlatformIO 真实交叉编译"),
) -> None:
    """生成可编译 BSP、防炸板冒烟自检固件与 PCB 测试点排障导引。"""
    ir = parse_eprj3_project(project)
    chk = check_hardware_conflicts(ir)
    if not chk.passed:
        console.print(f"[bold red]已阻断固件生成：{chk.summary}[/bold red]")
        raise typer.Exit(code=1)
    res = generate_firmware_project(ir, out, run_compile=compile_fw)
    console.print_json(res.model_dump_json(indent=2))


@app.command()
def sync(
    base_project: str = typer.Argument(..., help="旧版 .eprj3 目录"),
    new_project: str = typer.Argument(..., help="改版后 .eprj3 目录"),
    firmware_dir: str = typer.Option("out_firmware", "--firmware-dir", help="现有固件目录（将保留 user_app.cpp 业务区）"),
) -> None:
    """硬件挪脚/新增外设后，增量同步 BSP 并保护用户业务代码区。"""
    ir_old = parse_eprj3_project(base_project)
    ir_new = parse_eprj3_project(new_project)
    diff_rep = diff_projects(ir_old, ir_new)
    generate_firmware_project(ir_new, firmware_dir, run_compile=False)
    console.print_json(diff_rep.model_dump_json(indent=2))


@app.command()
def migrate(
    project: str = typer.Argument(..., help="源 .eprj3 目录"),
    target: str = typer.Option("ESP32-C3", "--target", help="目标主控芯片型号，如 ESP32-C3 / ESP32-S3 / STM32F103C8T6"),
    out: str = typer.Option("out_migrated_fw", "--out", "-o", help="迁移后固件输出目录"),
) -> None:
    """跨主控架构自动引脚重映射与固件迁移。"""
    src_ir = parse_eprj3_project(project)
    mig_ir, diff_rep = plan_cross_mcu_migration(src_ir, target)
    fw_res = generate_firmware_project(mig_ir, out, run_compile=False)
    console.print_json(json.dumps({"diff": diff_rep.model_dump(), "firmware": fw_res.model_dump()}, ensure_ascii=False, indent=2))


@app.command("eval")
def eval_models(
    vendors: str = typer.Option("", "--vendors", help="逗号分隔厂商ID；留空则评测所有已配置 Key 的厂商"),
    compile_fw: bool = typer.Option(False, "--compile", help="同时执行 PlatformIO 真编译验证"),
) -> None:
    """运行多模型厂商同版本同集自动化兼容性评测。"""
    vlist = [v.strip() for v in vendors.split(",") if v.strip()] or None
    res = run_vendor_benchmark(provider_ids=vlist, run_compile=compile_fw)
    console.print_json(json.dumps(res, ensure_ascii=False, indent=2))


@app.command()
def studio(
    host: str = typer.Option("127.0.0.1", "--host"),
    port: int = typer.Option(8765, "--port"),
) -> None:
    """启动中文可视化本地工作台 PinBridge Studio。"""
    import uvicorn
    console.print(f"[bold cyan]PinBridge Studio 启动中 → http://{host}:{port}[/bold cyan]")
    uvicorn.run("pinbridge.studio.app:app", host=host, port=port, reload=False)


@app.command("audit-fw")
def audit_fw(
    project: str = typer.Argument(..., help=".eprj3 / .epro2 工程路径"),
    code_file: str = typer.Argument(..., help="待反向核对的固件文件（如 board_pins.h / main.c / sdkconfig）"),
) -> None:
    """反向审计现有固件代码与最新原理图的引脚一致性（拦截软硬漂移与保留脚硬编码）。"""
    from pinbridge.core.firmware_audit import audit_firmware_against_schematic

    ir = parse_eprj3_project(project)
    fp = Path(code_file)
    rep = audit_firmware_against_schematic(ir, fp.read_text(encoding="utf-8"), filename=fp.name)
    console.print_json(rep.model_dump_json(indent=2))
    if not rep.passed:
        raise typer.Exit(code=1)


@app.command()
def report(
    project: str = typer.Argument(..., help=".eprj3 / .epro2 工程路径"),
    out: str = typer.Option("pinbridge_review_report.html", "--out", "-o", help="导出可打印 A4 HTML/PDF 评审报告路径"),
) -> None:
    """一键导出打样前软硬协同单页评审报告（离线独立 HTML，可直接打印另存为 PDF）。"""
    from pinbridge.agents.review_report import generate_pre_tapeout_html_report

    ir = parse_eprj3_project(project)
    chk = check_hardware_conflicts(ir)
    html_str = generate_pre_tapeout_html_report(ir, chk)
    out_path = Path(out)
    out_path.write_text(html_str, encoding="utf-8")
    console.print(f"[bold green]已导出打样前软硬评审报告 → {out_path.resolve()}[/bold green]")


@app.command()
def ports() -> None:
    """扫描本机可用串口（COM/TTY）并自动识别 CH340/CP2102/ESP32-S3/ST-Link/WCH-Link 等硬件下载器。"""
    from pinbridge.core.flash_bringup import detect_flash_tools, list_serial_ports

    payload = {
        "serial_ports": list_serial_ports(),
        "flash_tools": detect_flash_tools(),
    }
    console.print_json(json.dumps(payload, ensure_ascii=False, indent=2))


@app.command()
def flash(
    project: str = typer.Argument(..., help=".eprj3 / .epro2 工程路径"),
    port: str = typer.Option("", "--port", "-p", help="串口号（如 COM3）；留空自动探测"),
    out: str = typer.Option(".pinbridge_tmp/flash_fw", "--out", "-o", help="固件生成目录"),
    dry_run: bool = typer.Option(False, "--dry-run", help="仅检查通电/烧录安全门禁并输出烧录命令，不触碰实体板"),
) -> None:
    """通电与烧录门禁体检 → 防幻觉固件生成 → 一键编译烧录（或输出精确烧录命令）。"""
    from pinbridge.core.flash_bringup import build_flash_plan, run_flash_upload

    ir = parse_eprj3_project(project)
    chk = check_hardware_conflicts(ir)
    plan = build_flash_plan(ir, check_report=chk, port=port or None, firmware_dir=out)
    if not chk.passed:
        console.print_json(json.dumps({"blocked": True, "check": chk.model_dump(), "plan": plan}, ensure_ascii=False, indent=2))
        raise typer.Exit(code=1)
    fw = generate_firmware_project(ir, out, run_compile=False)
    res = run_flash_upload(fw.output_dir, port=port or None, dry_run=dry_run)
    console.print_json(json.dumps({"blocked": False, "plan": plan, "upload": res}, ensure_ascii=False, indent=2))


@app.command("verify-log")
def verify_log(
    project: str = typer.Argument(..., help=".eprj3 / .epro2 工程路径"),
    log_file: str = typer.Argument(..., help="串口冒烟日志文本文件（115200bps）"),
) -> None:
    """对照原理图预期外设自动验收首板上电与串口冒烟自检日志（识别欠压/下载卡死/I2C NACK）。"""
    from pinbridge.core.flash_bringup import parse_bringup_serial_log

    ir = parse_eprj3_project(project)
    raw = Path(log_file).read_text(encoding="utf-8", errors="replace")
    rep = parse_bringup_serial_log(ir, raw)
    console.print_json(json.dumps(rep, ensure_ascii=False, indent=2))
    if not rep["passed"]:
        raise typer.Exit(code=1)


@app.command()
def mcp() -> None:
    """启动标准 MCP Server (JSON-RPC 2.0 over stdio)，供 Antigravity (Gemini) / 嘉立创 Agent 等客户端接入。"""
    from pinbridge.mcp_server import run_stdio_server

    run_stdio_server()


if __name__ == "__main__":
    app()
