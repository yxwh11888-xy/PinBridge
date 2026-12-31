from __future__ import annotations

import json
import sys
import time
from contextlib import suppress
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from pinbridge import __version__
from pinbridge.agents.firmware_gen import generate_firmware_project
from pinbridge.core.diff_engine import diff_projects, plan_cross_mcu_migration
from pinbridge.core.junit_report import export_check_report_junit
from pinbridge.core.models import FirmwareBuildResult
from pinbridge.core.solver import check_hardware_conflicts
from pinbridge.eda.cli_eco import apply_eco_to_project_copy, generate_cli_eco_js
from pinbridge.eda.detector import detect_environment
from pinbridge.eda.eprj3_parser import parse_eprj3_project
from pinbridge.eval.benchmark import run_vendor_benchmark

# Ensure UTF-8 console I/O on non-UTF-8 Windows terminals (e.g. cp1252 GitHub runners)
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")

app = typer.Typer(help="PinBridge — 面向嘉立创EDA专业版的软硬双向闭环嵌入式开发 AI 助手")
console = Console()


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"pinbridge {__version__}")
        raise typer.Exit()


@app.callback()
def _main_callback(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        callback=_version_callback,
        is_eager=True,
        help="显示 PinBridge 版本号并退出",
    ),
) -> None:
    """PinBridge CLI root callback."""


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
    project: str = typer.Argument(..., help=".eprj3 / .epro2 工程路径"),
    fix: bool = typer.Option(False, "--fix", help="若发现冲突，在工程安全副本上执行受控 ECO 修复"),
    live: bool = typer.Option(False, "--live", help="优先调用真机嘉立创EDA专业版 CLI SCH_Source* 写回（默认离线安全副本）"),
    junit: str | None = typer.Option(None, "--junit", help="导出标准 JUnit XML 硬件 CI 门禁报告路径"),
) -> None:
    """执行软硬引脚约束与防炸板冲突检测；可选在安全副本上执行受控 ECO 或导出 JUnit CI 报告。"""
    t0 = time.perf_counter()
    ir = parse_eprj3_project(project)
    rep = check_hardware_conflicts(ir)
    elapsed = time.perf_counter() - t0
    table = Table(title=f"PinBridge 硬件冲突体检 — {ir.project_name} ({ir.mcu_chip or 'BOARD_MODE'})")
    table.add_column("规则码")
    table.add_column("级别")
    table.add_column("器件/引脚")
    table.add_column("问题说明")
    for c in rep.conflicts:
        table.add_row(c.code, c.severity, f"{c.designator} / {c.mcu_pin or '-'}", c.title)
    console.print(table)
    console.print(rep.summary)

    if junit and not (fix and rep.eco_plan):
        out_xml = export_check_report_junit(rep, junit, ir=ir, elapsed_seconds=elapsed)
        console.print(f"[cyan]已导出 JUnit XML 硬件 CI 报告 → {out_xml}[/cyan]")

    if fix and rep.eco_plan:
        proj_path = Path(project).resolve()
        if proj_path.is_file() or not list(proj_path.glob("*.eprj3")):
            cli_js = generate_cli_eco_js(rep.eco_plan)
            payload = {
                "mode": "eco_script_only",
                "read_only": True,
                "source_project": str(proj_path).replace("\\", "/"),
                "message": "单文件 .epro2（或非 .eprj3 目录）为只读归档，已生成可直接执行的嘉立创专业版 SCH_Source* ECO 修复脚本；在嘉立创专业版另存为 .eprj3 目录后即可一键自动写回。",
                "planned_actions": [e.model_dump() for e in rep.eco_plan],
                "cli_js": cli_js,
                "recheck": "skipped_read_only",
            }
            console.print("[bold yellow]受控 ECO 只读降级（eco_script_only）：未修改源工程，已输出 SCH_Source* 脚本。[/bold yellow]")
            console.print_json(json.dumps(payload, ensure_ascii=False, indent=2))
            if junit:
                out_xml = export_check_report_junit(rep, junit, ir=ir, elapsed_seconds=time.perf_counter() - t0)
                console.print(f"[cyan]已导出 JUnit XML 硬件 CI 报告 → {out_xml}[/cyan]")
            return
        env = detect_environment(check_doctor=True)
        eco_res = apply_eco_to_project_copy(project, rep.eco_plan, eda_env=env, prefer_live_cli=live)
        mode_tag = eco_res.get("mode", "offline")
        fixed_ir = parse_eprj3_project(eco_res["output_project_dir"])
        recheck = check_hardware_conflicts(fixed_ir)
        if junit:
            out_xml = export_check_report_junit(recheck, junit, ir=fixed_ir, elapsed_seconds=time.perf_counter() - t0)
            console.print(f"[cyan]已导出 JUnit XML 硬件 CI 报告（ECO 复验结果） → {out_xml}[/cyan]")
        lv = eco_res.get("live_verification") or {}
        native_ok = bool(eco_res.get("native_validate_passed"))
        is_live_mode = mode_tag == "live_lceda_cli"
        verification_report = {
            "requested_live": bool(live),
            "executed_mode": mode_tag,
            "fallback_from_live": bool(eco_res.get("fallback_from_live")),
            "invoke_ok": bool(eco_res.get("invoke_ok", eco_res.get("ok"))) if is_live_mode else None,
            "expected_actions": len(rep.eco_plan),
            "applied_count": lv.get("applied_count", len(eco_res.get("applied_actions") or [])),
            "disk_reread_passed": bool(recheck.passed),
            "disk_reread_critical": recheck.critical_count,
            "disk_reread_warning": recheck.warning_count,
            "native_validate_files": lv.get("native_validate_files", len(eco_res.get("post_eco_format_validate") or [])),
            "native_validate_passed": native_ok,
            "failure_reason": eco_res.get("failure_reason") or eco_res.get("fallback_reason"),
        }
        eco_res_out = {**eco_res, "verification": verification_report}
        color = "green" if (recheck.passed and (not live or (is_live_mode and eco_res.get("ok") and native_ok))) else "yellow"
        console.print(f"[bold {color}]受控 ECO 执行结果（模式：{mode_tag}）：[/bold {color}]")
        console.print_json(json.dumps(eco_res_out, ensure_ascii=False, indent=2))
        console.print(
            f"[bold]落盘重读复验：[/bold]{recheck.summary} "
            f"| 原生 format validate：{'通过 (0E/0W)' if native_ok else '未通过或未执行'}"
        )
        if live:
            live_failures: list[str] = []
            if not is_live_mode or eco_res.get("fallback_from_live"):
                live_failures.append(eco_res.get("fallback_reason") or f"已降级至 {mode_tag}，未完成真机 CLI 写回")
            if is_live_mode and not eco_res.get("ok"):
                live_failures.append(eco_res.get("failure_reason") or "真机 CLI 调用或动作数量未达预期")
            if is_live_mode and not native_ok:
                live_failures.append("原生 format validate 缺失或未达到 0 Error / 0 Warning")
            if not recheck.passed:
                live_failures.append(f"落盘重读后仍有 {recheck.critical_count} 项致命冲突")
            if live_failures:
                console.print(f"[bold red]真机 --live 验收未通过：{'；'.join(live_failures)}[/bold red]")
                raise typer.Exit(code=2)
        elif not recheck.passed:
            raise typer.Exit(code=2)
    elif not rep.passed:
        raise typer.Exit(code=1)


def _enforce_compile_gate(compile_fw: bool, res: FirmwareBuildResult) -> None:
    """Enforce honest PlatformIO outcome semantics: missing pio is never reported as a compile error."""
    if compile_fw and not res.compile_attempted:
        console.print(
            "[bold yellow]PlatformIO 未安装或未找到 pio，未执行编译（这不是编译失败）："
            "请运行 pip install -e \".[flash]\" 或 pip install platformio 后重试。[/bold yellow]"
        )
        raise typer.Exit(code=1)
    if compile_fw and res.compile_exit_code != 0:
        console.print(
            f"[bold red]PlatformIO 编译失败（exit_code={res.compile_exit_code}），请检查上方编译日志或工具链环境。[/bold red]"
        )
        raise typer.Exit(code=1)


MIGRATE_SCOPE_NOTE = (
    "跨主控迁移基于芯片 JSON bus_roles / bus_remap_variants / shared_peripheral_blocks 完成引脚角色配对与 BSP 适配；"
    "不包含完整 STM32/ESP32 时钟树、DMA 通道与 NVIC 中断向量重配，也不声明复杂外设业务代码自动移植。"
)


@app.command()
def build(
    project: str = typer.Argument(..., help=".eprj3 / .epro2 工程路径"),
    out: str = typer.Option("out_firmware", "--out", "-o", help="固件输出目录"),
    compile_fw: bool = typer.Option(False, "--compile", help="调用本地 PlatformIO 真实交叉编译"),
) -> None:
    """生成可编译 BSP、防炸板冒烟自检固件与 PCB 测试点排障导引。"""
    ir = parse_eprj3_project(project)
    chk = check_hardware_conflicts(ir)
    if not chk.passed:
        console.print(f"[bold red]已阻断固件生成：{chk.summary}[/bold red]")
        raise typer.Exit(code=1)
    try:
        res = generate_firmware_project(ir, out, run_compile=compile_fw)
    except ValueError as exc:
        console.print(f"[bold red]固件生成被拒绝：{exc}[/bold red]")
        raise typer.Exit(code=1) from exc
    console.print_json(res.model_dump_json(indent=2))
    _enforce_compile_gate(compile_fw, res)


@app.command()
def sync(
    base_project: str = typer.Argument(..., help="旧版 .eprj3 / .epro2 工程路径"),
    new_project: str = typer.Argument(..., help="改版后 .eprj3 / .epro2 工程路径"),
    firmware_dir: str = typer.Option(
        "out_firmware",
        "--firmware-dir",
        "--out",
        "-o",
        help="现有固件目录（整文件保留 user_app.cpp，含标记区内外用户代码；同时兼容 --firmware-dir 与 --out）",
    ),
    compile_fw: bool = typer.Option(False, "--compile", help="增量同步后调用本地 PlatformIO 真实交叉编译验证"),
) -> None:
    """硬件挪脚/新增外设后，先过电气安全门禁，再增量同步 BSP、保护用户业务代码区，可选 PlatformIO 编译。"""
    ir_old = parse_eprj3_project(base_project)
    ir_new = parse_eprj3_project(new_project)
    diff_rep = diff_projects(ir_old, ir_new)
    chk_new = check_hardware_conflicts(ir_new)
    if not chk_new.passed:
        console.print_json(
            json.dumps(
                {
                    "blocked": True,
                    "reason": f"改版后工程存在 {chk_new.critical_count} 项致命电气冲突，已阻断同步固件写盘，请先执行 ECO 修复！",
                    "diff": diff_rep.model_dump(),
                    "check": chk_new.model_dump(),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        raise typer.Exit(code=1)
    fw_res = generate_firmware_project(ir_new, firmware_dir, run_compile=compile_fw)
    payload = diff_rep.model_dump()
    payload["firmware"] = fw_res.model_dump()
    payload["scope_note"] = (
        "增量同步整文件保留 src/user_app.cpp 用户业务区；--compile 验证同步后 PlatformIO 目标编译退出码，"
        "不包含未建模外设的完整时钟树/DMA/NVIC 自动验证。"
    )
    console.print_json(json.dumps(payload, ensure_ascii=False, indent=2))
    _enforce_compile_gate(compile_fw, fw_res)


@app.command()
def migrate(
    project: str = typer.Argument(..., help="源 .eprj3 / .epro2 工程路径"),
    target: str = typer.Option("ESP32-C3", "--target", help="目标主控芯片型号，如 ESP32-C3 / ESP32-S3 / STM32F103C8T6"),
    out: str = typer.Option("out_migrated_fw", "--out", "-o", help="迁移后固件输出目录"),
    compile_fw: bool = typer.Option(False, "--compile", help="跨主控迁移生成后调用本地 PlatformIO 真实交叉编译验证"),
) -> None:
    """跨主控架构自动引脚重映射、电气门禁校验与固件迁移（可选 PlatformIO 真编译；不含完整时钟树/DMA/NVIC 重配）。"""
    src_ir = parse_eprj3_project(project)
    try:
        mig_ir, diff_rep = plan_cross_mcu_migration(src_ir, target)
    except ValueError as exc:
        console.print(f"[bold red]跨主控迁移失败：{exc}[/bold red]")
        raise typer.Exit(code=1) from exc
    chk_mig = check_hardware_conflicts(mig_ir)
    if not chk_mig.passed:
        console.print_json(
            json.dumps(
                {
                    "blocked": True,
                    "reason": f"迁移至 {target} 后存在 {chk_mig.critical_count} 项致命冲突，已阻断固件生成。",
                    "diff": diff_rep.model_dump(),
                    "check": chk_mig.model_dump(),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        raise typer.Exit(code=1)
    fw_res = generate_firmware_project(mig_ir, out, run_compile=compile_fw)
    console.print_json(
        json.dumps(
            {
                "diff": diff_rep.model_dump(),
                "firmware": fw_res.model_dump(),
                "scope_note": MIGRATE_SCOPE_NOTE,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    _enforce_compile_gate(compile_fw, fw_res)


@app.command("eval")
def eval_models(
    vendors: str = typer.Option("", "--vendors", help="逗号分隔厂商ID；留空则评测所有已配置 Key 的厂商"),
    compile_fw: bool = typer.Option(False, "--compile", help="同时执行 PlatformIO 真编译验证"),
    ablation: str = typer.Option("guarded", "--ablation", help="bare|guarded|both（默认 guarded 保持向后兼容；both 同时跑裸模型与护栏对照）"),
) -> None:
    """运行多模型厂商同版本同集自动化兼容性评测。"""
    if ablation not in ("guarded", "bare", "both"):
        console.print("[bold red]--ablation 仅支持 guarded | bare | both[/bold red]")
        raise typer.Exit(code=2)
    vlist = [v.strip() for v in vendors.split(",") if v.strip()] or None
    res = run_vendor_benchmark(provider_ids=vlist, run_compile=compile_fw, ablation_mode=ablation)
    console.print_json(json.dumps(res, ensure_ascii=False, indent=2))
    if compile_fw:
        bad_compile_rows = [
            r for r in (res.get("rows") or [])
            if not r.get("compile_checked") or r.get("compile_exit_code") != 0
        ]
        if bad_compile_rows:
            reasons = sorted({str(r.get("compile_reason") or r.get("compile_status") or "compile_failed") for r in bad_compile_rows})
            console.print(
                f"[bold red]--compile 编译门禁未通过（{len(bad_compile_rows)} 家厂商未完成 0 退出码实编，原因：{', '.join(reasons)}）。[/bold red]"
            )
            raise typer.Exit(code=1)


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
    if not chk.passed or plan.get("blocked") or plan.get("parse_only"):
        console.print_json(json.dumps({"blocked": True, "check": chk.model_dump(), "plan": plan}, ensure_ascii=False, indent=2))
        raise typer.Exit(code=1)
    try:
        fw = generate_firmware_project(ir, out, run_compile=False)
    except ValueError as exc:
        console.print_json(json.dumps({"blocked": True, "reason": str(exc), "plan": plan}, ensure_ascii=False, indent=2))
        raise typer.Exit(code=1) from exc
    res = run_flash_upload(fw.output_dir, port=port or None, dry_run=dry_run)
    console.print_json(json.dumps({"blocked": False, "plan": plan, "upload": res}, ensure_ascii=False, indent=2))


@app.command("verify-log")
def verify_log(
    project: str = typer.Argument(..., help=".eprj3 / .epro2 工程路径"),
    log_file: str | None = typer.Argument(None, help="串口冒烟日志文本文件（115200bps）"),
    log_opt: str | None = typer.Option(None, "--log", "-l", help="串口冒烟日志文件路径（与位置参数二选一）"),
) -> None:
    """对照原理图预期外设自动验收首板上电与串口冒烟自检日志（识别欠压/下载卡死/I2C NACK）。"""
    from pinbridge.core.flash_bringup import parse_bringup_serial_log

    chosen = log_opt or log_file
    if not chosen:
        console.print("[bold red]请提供串口日志路径（位置参数或 --log <file>）[/bold red]")
        raise typer.Exit(code=2)
    ir = parse_eprj3_project(project)
    raw = Path(chosen).read_text(encoding="utf-8", errors="replace")
    rep = parse_bringup_serial_log(ir, raw)
    console.print_json(json.dumps(rep, ensure_ascii=False, indent=2))
    if not rep["passed"]:
        raise typer.Exit(code=1)


@app.command()
def agent(
    project: str = typer.Argument(..., help=".eprj3 / .epro2 工程路径"),
    goal: str = typer.Option(
        "全面体检该原理图，若有致命电气或烧录缺陷则自动执行 ECO 修复，随后生成固件并为板载外设合成业务驱动代码，最后输出打样前签核报告。",
        "--goal",
        "-g",
        help="自然语言工程任务目标",
    ),
    provider: str = typer.Option("", "--provider", help="可选：指定模型厂商 ID（如 zhipu / volcengine / anthropic / openai）"),
    max_steps: int = typer.Option(7, "--max-steps", help="最大 ReAct 规划步数"),
    live: bool = typer.Option(False, "--live", help="优先使用真机嘉立创EDA CLI 写回"),
    compile_fw: bool = typer.Option(False, "--compile", help="生成后调用 PlatformIO 真编译"),
) -> None:
    """启动 PinBridge 神经符号软硬协同自主 AI Agent（多步 ReAct 规划 + 20 项防雷护栏 + 驱动自愈合成）。"""
    from pinbridge.agents.codesign_agent import run_codesign_agent

    res = run_codesign_agent(
        project,
        user_goal=goal,
        provider_id=provider or None,
        max_steps=max_steps,
        prefer_live_cli=live,
        run_compile=compile_fw,
    )
    console.print_json(json.dumps(res, ensure_ascii=False, indent=2))
    if not res.get("ok"):
        raise typer.Exit(code=1)


@app.command("nl-eco")
def nl_eco(
    project: str = typer.Argument(..., help=".eprj3 / .epro2 工程路径"),
    instruction_pos: str | None = typer.Argument(None, help="自然语言改板指令（位置参数，与 --instruction / -i 二选一）"),
    instruction_opt: str | None = typer.Option(None, "--instruction", "-i", help="自然语言改板指令（命名参数）"),
    provider: str = typer.Option("", "--provider", help="可选：指定模型厂商 ID"),
    apply_changes: bool = typer.Option(True, "--apply/--plan-only", help="是否在隔离副本落盘执行"),
) -> None:
    """开放式自然语言改板：LLM 规划结构化 ECO → 确定性引脚/阻值安全校验 → 隔离副本写回。"""
    from pinbridge.agents.codesign_agent import plan_and_apply_nl_eco

    instruction = (instruction_opt or instruction_pos or "").strip()
    if not instruction:
        console.print("[bold red]请提供自然语言改板指令（位置参数或 --instruction / -i）[/bold red]")
        raise typer.Exit(code=2)
    res = plan_and_apply_nl_eco(project, instruction=instruction, provider_id=provider or None, apply_changes=apply_changes)
    console.print_json(json.dumps(res, ensure_ascii=False, indent=2))
    if not res.get("ok"):
        raise typer.Exit(code=1)


@app.command("synth-drivers")
def synth_drivers(
    project: str = typer.Argument(..., help=".eprj3 / .epro2 工程路径"),
    out: str = typer.Option("out_firmware", "--out", "-o", help="固件输出目录"),
    requirement: str = typer.Option("为当前板载全部外设编写可编译业务初始化与监测逻辑", "--requirement", "-r", help="外设业务驱动需求"),
    provider: str = typer.Option("", "--provider", help="可选：指定模型厂商 ID"),
) -> None:
    """AI 合成真实外设业务驱动代码（src/user_app.cpp）并执行确定性反审自愈闭环。"""
    from pinbridge.agents.codesign_agent import synthesize_drivers_with_self_heal

    ir = parse_eprj3_project(project)
    chk = check_hardware_conflicts(ir)
    if not chk.passed:
        console.print(f"[bold red]已阻断业务驱动合成：{chk.summary}[/bold red]")
        raise typer.Exit(code=1)
    res = synthesize_drivers_with_self_heal(ir, out, user_requirement=requirement, provider_id=provider or None)
    console.print_json(json.dumps(res, ensure_ascii=False, indent=2))


@app.command("deep-audit")
def deep_audit(
    project: str = typer.Argument(..., help=".eprj3 / .epro2 工程路径"),
    provider: str = typer.Option("", "--provider", help="可选：指定模型厂商 ID（如 siliconflow / zhipu / deepseek）"),
) -> None:
    """执行超越 20 项确定性规则库的 AI 深度电路拓扑审查（带 4 道网表连通性反幻觉核验 Gate 1–4）。"""
    from pinbridge.agents.codesign_agent import run_ai_deep_circuit_audit

    res = run_ai_deep_circuit_audit(project, provider_id=provider or None)
    console.print_json(json.dumps(res, ensure_ascii=False, indent=2))
    if not res.get("ok"):
        raise typer.Exit(code=1)


@app.command()
def mcp() -> None:
    """启动标准 MCP Server (JSON-RPC 2.0 over stdio)，供 Antigravity (Gemini) / 嘉立创 Agent 等客户端接入。"""
    from pinbridge.mcp_server import run_stdio_server

    run_stdio_server()


if __name__ == "__main__":
    app()
