from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Any

from pinbridge.agents.firmware_gen import generate_firmware_project
from pinbridge.agents.llm_client import (
    call_llm_hardware_advisor,
    get_project_root,
    list_provider_status,
)
from pinbridge.core.solver import check_hardware_conflicts
from pinbridge.eda.eprj3_parser import parse_eprj3_project


def run_vendor_benchmark(
    provider_ids: list[str] | None = None,
    run_compile: bool = False,
) -> dict[str, Any]:
    """Run the identical 4-case benchmark suite across configured model vendors and save evidence."""
    root = get_project_root()
    examples_dir = root / "examples"
    reports_dir = root / "eval_reports"
    reports_dir.mkdir(parents=True, exist_ok=True)

    statuses = list_provider_status()
    targets = [
        s for s in statuses
        if (provider_ids and s["id"] in provider_ids) or (not provider_ids and s["configured"])
    ]

    cases = [
        ("esp32s3_ai_badge", True),
        ("esp32s3_fault_strapping_i2c", False),
        ("esp32s3_ai_badge_rev2", True),
        ("stm32f103_sensor_node", True),
    ]

    rows: list[dict[str, Any]] = []
    for target in targets:
        pid = target["id"]
        t0 = time.perf_counter()
        case_results = []
        all_pass = True
        for cname, expect_clean in cases:
            cpath = examples_dir / cname
            if not cpath.is_dir():
                continue
            ir = parse_eprj3_project(cpath)
            chk = check_hardware_conflicts(ir)
            det_ok = chk.passed == expect_clean
            c_t0 = time.perf_counter()
            llm_res = call_llm_hardware_advisor(
                ir_summary={"project": ir.project_name, "mcu": ir.mcu_chip, "peripherals": [p.model_dump() for p in ir.peripherals]},
                check_summary=chk.model_dump(),
                provider_id=pid,
            )
            c_dt = round(time.perf_counter() - c_t0, 2)
            fw_ok = True
            if expect_clean:
                fw = generate_firmware_project(ir, root / ".pinbridge_tmp" / f"eval_{pid}_{cname}", run_compile=run_compile)
                fw_ok = (fw.compile_exit_code == 0) if run_compile else bool(fw.generated_files)
            passed = bool(det_ok and llm_res.get("ok") and fw_ok)
            if not passed:
                all_pass = False
            case_results.append(
                {
                    "case": cname,
                    "det_ok": det_ok,
                    "llm_ok": bool(llm_res.get("ok")),
                    "fw_ok": fw_ok,
                    "passed": passed,
                    "llm_latency_sec": c_dt,
                    "advice_preview": (llm_res.get("advice") or llm_res.get("error") or "")[:320],
                }
            )

        elapsed = round(time.perf_counter() - t0, 2)
        vdir = reports_dir / pid
        vdir.mkdir(parents=True, exist_ok=True)
        record = {
            "provider_id": pid,
            "vendor": target["vendor"],
            "model": target["model"],
            "compliance": target["compliance"],
            "tested_at": datetime.now().isoformat(timespec="seconds"),
            "elapsed_sec": elapsed,
            "all_pass": all_pass,
            "cases": case_results,
        }
        (vdir / "result.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        rows.append(record)

    # Merge with previously verified vendor results on disk (exclude dev_only relay from formal leaderboard)
    merged_by_pid: dict[str, dict[str, Any]] = {}
    for res_file in sorted(reports_dir.glob("*/result.json")):
        try:
            prev = json.loads(res_file.read_text(encoding="utf-8"))
            if prev.get("provider_id") and prev.get("compliance") != "dev_only":
                merged_by_pid[prev["provider_id"]] = prev
        except (OSError, json.JSONDecodeError):
            continue
    for r in rows:
        if r.get("compliance") != "dev_only":
            merged_by_pid[r["provider_id"]] = r
    all_rows = sorted(merged_by_pid.values(), key=lambda x: (not x.get("all_pass", False), x.get("provider_id", "")))

    # Write rich summary markdown
    passed_total = sum(1 for r in all_rows if r.get("all_pass"))
    md = [
        "# PinBridge 多模型厂商同版本同集评测报告",
        "",
        f"> 更新时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | 评测版本：v0.1.0 | 已验证通过厂商：**{passed_total} / {len(all_rows)}**",
        "",
        "| 厂商 | 模型 | 合规分类 | 案例1 (徽章) | 案例2 (故障板) | 案例3 (改版) | 案例4 (STM32) | 4 案例总评 | 耗时(s) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in all_rows:
        cmap = {c["case"]: c.get("passed", False) for c in r.get("cases", [])}
        c1 = "✅" if cmap.get("esp32s3_ai_badge") else "❌"
        c2 = "✅" if cmap.get("esp32s3_fault_strapping_i2c") else "❌"
        c3 = "✅" if cmap.get("esp32s3_ai_badge_rev2") else "❌"
        c4 = "✅" if cmap.get("stm32f103_sensor_node") else "❌"
        md.append(
            f"| {r['vendor']} | `{r['model']}` | `{r['compliance']}` | {c1} | {c2} | {c3} | {c4} | {'✅ PASS' if r['all_pass'] else '❌ FAIL'} | {r['elapsed_sec']} |"
        )
    if not all_rows:
        md.append("| （暂未配置可用 API Key） | — | — | — | — | — | — | 请先在 `.env` 或 Studio 填入 Key | — |")
    (reports_dir / "summary.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return {
        "tested_vendors": len(rows),
        "passed_vendors": sum(1 for r in rows if r["all_pass"]),
        "leaderboard_total": len(all_rows),
        "leaderboard_passed": passed_total,
        "rows": rows,
    }
