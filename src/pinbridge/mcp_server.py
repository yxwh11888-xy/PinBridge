"""PinBridge Standard MCP Server (JSON-RPC 2.0 over stdio).

Exposes PinBridge's full Neuro-Symbolic hardware-software co-design capabilities (14 tools)
to any MCP-compatible AI client (Antigravity / Gemini, Cursor, Claude Code, Codex, Trae, WorkBuddy, JLCEDA Agent):
  - pinbridge_doctor
  - pinbridge_list_projects
  - pinbridge_inspect_eprj3
  - pinbridge_check_conflicts
  - pinbridge_deep_audit
  - pinbridge_apply_eco
  - pinbridge_nl_eco
  - pinbridge_generate_firmware
  - pinbridge_synthesize_drivers
  - pinbridge_sync_diff
  - pinbridge_migrate_mcu
  - pinbridge_audit_firmware
  - pinbridge_flash_bringup
  - pinbridge_run_agent

Run via:
  pinbridge mcp
"""
from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path
from typing import Any

from pinbridge import __version__
from pinbridge.agents.firmware_gen import generate_firmware_project
from pinbridge.agents.llm_client import get_project_root
from pinbridge.core.diff_engine import diff_projects, plan_cross_mcu_migration
from pinbridge.core.firmware_audit import audit_firmware_against_schematic
from pinbridge.core.solver import check_hardware_conflicts
from pinbridge.eda.cli_eco import apply_eco_to_project_copy
from pinbridge.eda.detector import detect_environment
from pinbridge.eda.eprj3_parser import parse_eprj3_project
from pinbridge.eda.project_discovery import discover_local_projects

PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "pinbridge_doctor",
        "description": "检测本机嘉立创EDA专业版 (lceda-pro / easyeda-pro) CLI、版本门控、在线会话及 PlatformIO 交叉编译环境。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "pinbridge_list_projects",
        "description": "发现内置示例工程、本机嘉立创EDA专业版用户工程目录 (.eprj3) 以及当前正在编辑器中打开的会话工程。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "pinbridge_inspect_eprj3",
        "description": "解析任意嘉立创EDA专业版 .eprj3 工程目录，返回确定性语义网表 IR（主控、外设总线、网络拓扑、PCB尺寸与测试点坐标）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": ".eprj3 工程目录绝对路径，或内置示例名（如 esp32s3_ai_badge、esp32s3_fault_strapping_i2c）",
                }
            },
            "required": ["project_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pinbridge_check_conflicts",
        "description": "基于芯片官方数据手册硬约束库对 .eprj3 工程做防炸板冲突体检（Strapping 启动脚、I2C 上拉、只读引脚误驱等），输出冲突清单与受控 ECO 方案。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": ".eprj3 工程目录绝对路径或内置示例名"}
            },
            "required": ["project_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pinbridge_deep_audit",
        "description": "超越 20 项确定性规则库的 AI 深度电路拓扑与模拟/供电耐压审查：注入多跳网表真值事实并经 4 道反幻觉护栏（Gate 1 位号存在性 + Gate 2 控制脚状态一致性 + Gate 3 被动元件连通性图 + Gate 4 幻影子系统；Gate 1–3 有消融实测证据）核验，输出高可信规则外风险与整改建议。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": ".eprj3 / .epro2 工程路径或内置示例名"},
                "provider_id": {"type": "string", "description": "可选：指定模型厂商 ID"},
            },
            "required": ["project_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pinbridge_apply_eco",
        "description": "在隔离副本上执行受控原理图 ECO 修复（可选 prefer_live_cli=true 直连真机嘉立创EDA专业版 SCH_Source* 改线+自动放置立创库上拉电阻+落盘校验），并返回修复后二次体检结果。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "源 .eprj3 工程目录路径或示例名"},
                "output_dir": {"type": "string", "description": "可选：修复后副本输出目录"},
                "prefer_live_cli": {
                    "type": "boolean",
                    "description": "是否优先调用本机运行中的嘉立创EDA专业版真机 CLI 执行 SCH_Source* 写回（默认 false）",
                    "default": False,
                },
            },
            "required": ["project_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pinbridge_generate_firmware",
        "description": "为已通过防炸板体检的 .eprj3 工程生成可编译的 PlatformIO BSP、上电冒烟自检固件及带 PCB 测试点坐标的防炸板检查表。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": ".eprj3 工程目录路径或示例名"},
                "output_dir": {"type": "string", "description": "可选：固件输出目录"},
                "run_compile": {"type": "boolean", "description": "是否调用本机 PlatformIO 真实编译（默认 false）", "default": False},
            },
            "required": ["project_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pinbridge_sync_diff",
        "description": "对比两个 .eprj3 硬件改版（如挪脚、新增 SPI 外设）的语义网表 Diff，并可选增量更新固件同时 100% 保留用户自定义业务代码区。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "base_project": {"type": "string", "description": "旧版 .eprj3 路径或示例名"},
                "new_project": {"type": "string", "description": "新版 .eprj3 路径或示例名"},
                "firmware_dir": {"type": "string", "description": "可选：若提供则同步刷新该固件目录的 board_pins.h 并保留 user_app.cpp"},
            },
            "required": ["base_project", "new_project"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pinbridge_migrate_mcu",
        "description": "跨主控架构自动引脚重映射与固件迁移（例如 STM32F103C8T6 → ESP32-C3 / ESP32-S3），自动避开目标芯片 Strapping/保留脚。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "源 .eprj3 路径或示例名"},
                "target_chip": {"type": "string", "description": "目标芯片型号（ESP32-C3 / ESP32-S3 / STM32F103C8T6）", "default": "ESP32-C3"},
                "output_dir": {"type": "string", "description": "可选：迁移后固件输出目录"},
            },
            "required": ["project_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pinbridge_audit_firmware",
        "description": "反向审计现有 C/C++/Arduino/ESP-IDF/STM32 固件代码（如 board_pins.h / main.c / sdkconfig）与最新原理图的一致性，拦截引脚漂移、保留脚硬编码与悬空引脚误用。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": ".eprj3 / .epro2 工程路径或内置示例名"},
                "code_text": {"type": "string", "description": "待核对的固件源码文本"},
                "filename": {"type": "string", "description": "可选：源文件名（默认 board_pins.h）", "default": "board_pins.h"},
            },
            "required": ["project_path", "code_text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pinbridge_flash_bringup",
        "description": "通电与烧录全闭环工具：体检 USB Type-C CC 5.1kΩ 下拉、复位电路、串口桥 TX/RX 交叉与烧录口就绪状态，自动扫描本机 COM 串口与烧录工具链，并可对照原理图验收 115200bps 串口冒烟日志。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": ".eprj3 / .epro2 工程路径或内置示例名"},
                "port": {"type": "string", "description": "可选：指定串口号（如 COM3）"},
                "serial_log": {"type": "string", "description": "可选：粘贴实体板串口冒烟输出日志，自动与原理图外设交叉核验"},
            },
            "required": ["project_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pinbridge_nl_eco",
        "description": "开放式自然语言改板 ECO 工具：将用户的自然语言原理图修改需求（如“把 LED1 改到空闲 GPIO14 并补 2.2kΩ 上拉”）经大模型规划并过确定性安全引脚/阻值校验器后落盘执行。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": ".eprj3 / .epro2 工程路径或内置示例名"},
                "instruction": {"type": "string", "description": "自然语言改板指令"},
                "apply_changes": {"type": "boolean", "description": "是否写入隔离副本（默认 true）", "default": True},
                "provider_id": {"type": "string", "description": "可选：指定模型厂商 ID"},
            },
            "required": ["project_path", "instruction"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pinbridge_synthesize_drivers",
        "description": "AI 驱动业务代码合成与反审自愈闭环：基于真实原理图外设与 board_pins.h 自动编写可编译的 src/user_app.cpp 驱动逻辑，并经反向审计防幻觉校验与多轮自愈重写。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": ".eprj3 / .epro2 工程路径或内置示例名"},
                "requirement": {"type": "string", "description": "业务驱动需求（例如：OLED 显示温湿度并驱动 WS2812 呼吸灯）"},
                "output_dir": {"type": "string", "description": "可选：固件输出目录"},
                "provider_id": {"type": "string", "description": "可选：指定模型厂商 ID"},
            },
            "required": ["project_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pinbridge_run_agent",
        "description": "启动 PinBridge 内置多步 ReAct 软硬协同自主 Agent：自主规划并调用解析、20 项防炸板体检、受控 ECO、BSP 与外设驱动合成、A4 签核单导出，全程自带确定性门禁护栏与思考轨迹。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": ".eprj3 / .epro2 工程路径或内置示例名"},
                "goal": {"type": "string", "description": "自然语言工程目标"},
                "provider_id": {"type": "string", "description": "可选：指定模型厂商 ID"},
                "max_steps": {"type": "integer", "description": "最大 ReAct 步数（默认 7）", "default": 7},
            },
            "required": ["project_path"],
            "additionalProperties": False,
        },
    },
]


def _resolve_project_path(path_str: str) -> Path:
    p = Path(path_str)
    if p.exists():
        return p.resolve()
    root = get_project_root()
    cand = root / "examples" / path_str
    if cand.exists():
        return cand.resolve()
    cand2 = root / path_str
    if cand2.exists():
        return cand2.resolve()
    raise FileNotFoundError(f"未找到工程路径: {path_str}")


def call_tool(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Execute a PinBridge MCP tool and return structured JSON result."""
    args = arguments or {}
    root = get_project_root()

    if name == "pinbridge_doctor":
        return detect_environment(check_doctor=True).to_dict()

    if name == "pinbridge_list_projects":
        examples_dir = root / "examples"
        examples = [
            {"name": d.name, "path": str(d).replace("\\", "/"), "source": "builtin_example"}
            for d in sorted(examples_dir.iterdir())
            if d.is_dir() and any(d.glob("*.eprj3"))
        ] if examples_dir.is_dir() else []
        local = discover_local_projects(root)
        return {"examples": examples, **local}

    if name == "pinbridge_inspect_eprj3":
        proj = _resolve_project_path(str(args["project_path"]))
        return parse_eprj3_project(proj).model_dump()

    if name == "pinbridge_check_conflicts":
        proj = _resolve_project_path(str(args["project_path"]))
        ir = parse_eprj3_project(proj)
        chk = check_hardware_conflicts(ir)
        return {"project_name": ir.project_name, "mcu_chip": ir.mcu_chip, "check": chk.model_dump()}

    if name == "pinbridge_deep_audit":
        from pinbridge.agents.codesign_agent import run_ai_deep_circuit_audit

        proj = _resolve_project_path(str(args["project_path"]))
        return run_ai_deep_circuit_audit(proj, provider_id=args.get("provider_id"))

    if name == "pinbridge_apply_eco":
        import re as _re
        from datetime import datetime as _dt

        from pinbridge.eda.cli_eco import generate_cli_eco_js

        proj = _resolve_project_path(str(args["project_path"]))
        ir = parse_eprj3_project(proj)
        chk = check_hardware_conflicts(ir)
        if chk.passed:
            return {"status": "already_clean", "already_clean": True, "check": chk.model_dump()}
        # Gracefully handle read-only single-file .epro2 archives (same safety contract as Studio API!)
        if proj.is_file() or not list(proj.glob("*.eprj3")):
            return {
                "status": "eco_script_only",
                "already_clean": False,
                "eco": {
                    "ok": True,
                    "mode": "eco_script_only",
                    "output_project_dir": str(proj).replace("\\", "/"),
                    "message": "单文件 .epro2 为只读归档，已生成可直接执行的嘉立创专业版 SCH_Source* ECO 脚本；另存为 .eprj3 目录后可自动写回。",
                },
                "cli_js": generate_cli_eco_js(chk.eco_plan),
                "recheck": chk.model_dump(),
            }
        env = detect_environment(check_doctor=True)
        slug = _re.sub(r"[^A-Za-z0-9._-]+", "_", proj.name).strip("._") or "project"
        ts = _dt.now().strftime("%Y%m%d_%H%M%S_%f")[:19]
        out_dir = Path(args["output_dir"]) if args.get("output_dir") else root / ".pinbridge_tmp" / f"{slug}_mcp_eco_{ts}"
        prefer_live = bool(args.get("prefer_live_cli", False) and env.ok and env.editor_connected)
        eco_res = apply_eco_to_project_copy(proj, chk.eco_plan, output_dir=out_dir, eda_env=env, prefer_live_cli=prefer_live)
        if prefer_live and not eco_res.get("ok"):
            eco_res = apply_eco_to_project_copy(proj, chk.eco_plan, output_dir=out_dir, eda_env=env, prefer_live_cli=False)
        fixed_ir = parse_eprj3_project(eco_res["output_project_dir"])
        recheck = check_hardware_conflicts(fixed_ir)
        return {
            "status": "fixed" if recheck.passed else "partial",
            "already_clean": False,
            "eco": eco_res,
            "recheck": recheck.model_dump(),
        }

    if name == "pinbridge_generate_firmware":
        import re as _re

        proj = _resolve_project_path(str(args["project_path"]))
        ir = parse_eprj3_project(proj)
        chk = check_hardware_conflicts(ir)
        if not chk.passed:
            return {
                "status": "blocked",
                "blocked": True,
                "artifacts_written": False,
                "next_action": "请先调用 pinbridge_apply_eco 修复致命硬件冲突，再重新生成固件。",
                "reason": f"检测到 {chk.critical_count} 个致命硬件冲突，已阻断固件生成，请先调用 pinbridge_apply_eco 修复。",
                "check": chk.model_dump(),
            }
        slug = _re.sub(r"[^A-Za-z0-9._-]+", "_", ir.project_name).strip("._") or "board"
        out_dir = Path(args["output_dir"]) if args.get("output_dir") else root / ".pinbridge_tmp" / f"fw_{slug}"
        fw = generate_firmware_project(ir, out_dir, run_compile=bool(args.get("run_compile", False)))
        res_d = fw.model_dump()
        res_d["status"] = "ok" if (not args.get("run_compile") or fw.compile_exit_code == 0) else "compile_failed"
        res_d["blocked"] = False
        res_d["artifacts_written"] = True
        return res_d

    if name == "pinbridge_sync_diff":
        ir1 = parse_eprj3_project(_resolve_project_path(str(args["base_project"])))
        ir2 = parse_eprj3_project(_resolve_project_path(str(args["new_project"])))
        diff_rep = diff_projects(ir1, ir2)
        result: dict[str, Any] = {"status": "diff_only", "blocked": False, "diff": diff_rep.model_dump()}
        if args.get("firmware_dir"):
            chk2 = check_hardware_conflicts(ir2)
            if not chk2.passed:
                return {
                    "status": "blocked",
                    "blocked": True,
                    "artifacts_written": False,
                    "next_action": "新版原理图存在致命电气冲突，请先对新版工程调用 pinbridge_apply_eco 修复后再同步固件。",
                    "reason": f"新版工程存在 {chk2.critical_count} 项致命电气冲突，已阻断固件同步写入！",
                    "diff": diff_rep.model_dump(),
                    "check": chk2.model_dump(),
                }
            fw = generate_firmware_project(ir2, Path(str(args["firmware_dir"])), run_compile=False)
            result["status"] = "synced"
            result["artifacts_written"] = True
            result["firmware"] = fw.model_dump()
        return result

    if name == "pinbridge_migrate_mcu":
        import re as _re

        src_ir = parse_eprj3_project(_resolve_project_path(str(args["project_path"])))
        target = str(args.get("target_chip") or "ESP32-C3")
        try:
            mig_ir, diff_rep = plan_cross_mcu_migration(src_ir, target)
        except ValueError as exc:
            return {
                "status": "error",
                "blocked": True,
                "artifacts_written": False,
                "error": str(exc),
            }
        chk = check_hardware_conflicts(mig_ir)
        if not chk.passed:
            return {
                "status": "blocked",
                "blocked": True,
                "artifacts_written": False,
                "migrated_mcu": mig_ir.mcu_chip,
                "check_passed": False,
                "reason": f"迁移至 {target} 后仍存在 {chk.critical_count} 项致命电气冲突，已阻断固件导出。",
                "diff": diff_rep.model_dump(),
                "check": chk.model_dump(),
            }
        slug = _re.sub(r"[^A-Za-z0-9._-]+", "_", mig_ir.project_name).strip("._") or "migrated"
        out_dir = Path(args["output_dir"]) if args.get("output_dir") else root / ".pinbridge_tmp" / f"fw_{slug}"
        fw = generate_firmware_project(mig_ir, out_dir, run_compile=False)
        return {
            "status": "migrated",
            "blocked": False,
            "artifacts_written": True,
            "migrated_mcu": mig_ir.mcu_chip,
            "check_passed": True,
            "diff": diff_rep.model_dump(),
            "firmware": fw.model_dump(),
        }

    if name == "pinbridge_audit_firmware":
        proj = _resolve_project_path(str(args["project_path"]))
        ir = parse_eprj3_project(proj)
        rep = audit_firmware_against_schematic(
            ir,
            str(args["code_text"]),
            filename=str(args.get("filename") or "board_pins.h"),
        )
        return rep.model_dump()

    if name == "pinbridge_flash_bringup":
        from pinbridge.core.flash_bringup import (
            build_flash_plan,
            parse_bringup_serial_log,
        )

        proj = _resolve_project_path(str(args["project_path"]))
        ir = parse_eprj3_project(proj)
        chk = check_hardware_conflicts(ir)
        plan = build_flash_plan(ir, check_report=chk, port=args.get("port"))
        out_res: dict[str, Any] = {"plan": plan, "flash_health": chk.flash_health}
        if args.get("serial_log"):
            out_res["log_verification"] = parse_bringup_serial_log(ir, str(args["serial_log"]))
        return out_res

    if name == "pinbridge_nl_eco":
        from pinbridge.agents.codesign_agent import plan_and_apply_nl_eco

        proj = _resolve_project_path(str(args["project_path"]))
        return plan_and_apply_nl_eco(
            proj,
            instruction=str(args["instruction"]),
            provider_id=args.get("provider_id"),
            apply_changes=bool(args.get("apply_changes", True)),
        )

    if name == "pinbridge_synthesize_drivers":
        import re as _re

        from pinbridge.agents.codesign_agent import synthesize_drivers_with_self_heal

        proj = _resolve_project_path(str(args["project_path"]))
        ir = parse_eprj3_project(proj)
        chk = check_hardware_conflicts(ir)
        if not chk.passed:
            return {
                "status": "blocked",
                "blocked": True,
                "reason": f"存在 {chk.critical_count} 项致命电气冲突，已阻断 AI 业务驱动合成，请先执行 pinbridge_apply_eco 修复。",
                "check": chk.model_dump(),
            }
        slug = _re.sub(r"[^A-Za-z0-9._-]+", "_", ir.project_name).strip("._") or "board"
        out_dir = Path(args["output_dir"]) if args.get("output_dir") else root / ".pinbridge_tmp" / f"fw_{slug}"
        req_txt = str(args.get("requirement") or "为板载全部外设生成可编译业务初始化与状态监测代码")
        return synthesize_drivers_with_self_heal(ir, out_dir, user_requirement=req_txt, provider_id=args.get("provider_id"))

    if name == "pinbridge_run_agent":
        from pinbridge.agents.codesign_agent import run_codesign_agent

        proj = _resolve_project_path(str(args["project_path"]))
        goal = str(
            args.get("goal")
            or "全面体检该原理图，若有致命电气或烧录缺陷则自动执行 ECO 修复，随后生成固件并为板载外设合成业务驱动代码，最后输出打样前签核报告。"
        )
        return run_codesign_agent(
            proj,
            user_goal=goal,
            provider_id=args.get("provider_id"),
            max_steps=int(args.get("max_steps") or 7),
        )

    raise ValueError(f"Unknown tool: {name}")


def handle_jsonrpc_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 MCP message; returns response dict or None for notifications."""
    msg_id = msg.get("id")
    method = msg.get("method", "")
    params = msg.get("params") or {}

    # Notifications have no id -> no response
    if msg_id is None and method.startswith("notifications/"):
        return None

    try:
        if method == "initialize":
            req_proto = params.get("protocolVersion") if isinstance(params, dict) else None
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": str(req_proto) if req_proto else PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "pinbridge-mcp", "version": __version__},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}

        if method == "tools/call":
            tname = params.get("name", "")
            targs = params.get("arguments") or {}
            payload = call_tool(tname, targs)
            is_biz_blocked = bool(isinstance(payload, dict) and payload.get("blocked") is True)
            content_blocks = [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}]
            if is_biz_blocked:
                content_blocks.insert(
                    0,
                    {
                        "type": "text",
                        "text": f"[PINBRIDGE_GATE_BLOCKED] {payload.get('reason', '硬件安全门禁已阻断，未生成产物。')}",
                    },
                )
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": content_blocks,
                    "structuredContent": payload if isinstance(payload, dict) else {"value": payload},
                    "isError": is_biz_blocked,
                },
            }

        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }
    except Exception as exc:  # noqa: BLE001 - JSON-RPC boundary must convert all errors cleanly
        if method == "tools/call":
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": f"Tool execution error: {exc}"}],
                    "isError": True,
                },
            }
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32603, "message": str(exc), "data": traceback.format_exc()[-500:]},
        }


def run_stdio_server() -> None:
    """Run MCP server over stdin/stdout (newline-delimited JSON per MCP stdio spec)."""
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        resp = handle_jsonrpc_message(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
