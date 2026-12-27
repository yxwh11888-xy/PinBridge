from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from pinbridge import __version__
from pinbridge.core.models import CheckReport, SemanticNetlistIR


def _load_logo_svg() -> str:
    logo_path = Path(__file__).resolve().parents[1] / "studio" / "favicon.svg"
    if logo_path.is_file():
        return logo_path.read_text(encoding="utf-8")
    return ""


def _fault_impact(code: str) -> str:
    """Concise, direct failure consequence for each deterministic rule code."""
    mapping = {
        "PB-MCU-000": "未识别到主控芯片，需确认是纯扩展板/接口板还是原理图漏标主控型号。",
        "PB-RSV-001": "复用内部 Flash/PSRAM 专用引脚，上电崩溃或无法启动。",
        "PB-STRAP-001": "启动 Strapping 脚被强下拉，上电锁死在下载模式无法正常启动。",
        "PB-STRAP-002": "启动 Strapping 脚被误上拉，Flash 电压/模式异常导致无法启动或损坏。",
        "PB-STRAP-WARN": "Strapping 引脚被复用为外设输出，需确认上电复位瞬间不会误触发启动模式。",
        "PB-DIR-003": "将仅输入引脚作为输出驱动，对应外设无响应。",
        "PB-DUP-004": "多个非共享信号复用同一引脚，存在驱动打架风险。",
        "PB-VOLT-005": "高电压轨（5V/12V）倒灌至 3.3V IO，上电可能直接击穿主控引脚。",
        "PB-I2C-002": "I²C 上拉缺失或阻值不合规，通信超时或总线锁死。",
        "PB-I2C-ADDR-006": "同总线从机 7-bit 地址冲突，通信互相干扰。",
        "PB-PWR-SHORT-007": "电源轨与地直连短路，通电过流保护或烧毁供电芯片。",
        "PB-PWR-DECAP-008": "主控电源轨去耦电容不足，瞬态电流易引发复位或供电纹波超标。",
        "PB-USBC-CC-009": "Type-C CC 引脚缺独立 5.1kΩ 下拉，C-to-C 线供电端输出 0V。",
        "PB-USBC-CC-SHARED": "Type-C CC1/CC2 共用同一 5.1kΩ 下拉，C-to-C 线或正反插场景存在识别异常风险。",
        "PB-RST-010": "复位脚直连 GND 或缺少 RC 上拉，芯片永久复位或无法可靠冷启动。",
        "PB-UART-SWAP-011": "串口桥 TX/RX 与主控直连未交叉，无法建立下载通信。",
        "PB-STM32-ISP-011": "STM32F103 串口桥未接 USART1（PA9/PA10），无法用于片内 Bootloader 串口 ISP 烧录。",
        "PB-FLASH-PORT-012": "未检测到 USB/SWD/UART 烧录调试通道，回板后可能无法下载固件。",
        "PB-LDO-VIN-013": "LDO 输入电压超过芯片最大耐压，上电可能直接烧毁 LDO。",
        "PB-LED-CUR-014": "LED 未串接合适限流电阻或驱动电流超限，可能烧毁 LED 或主控 IO。",
        "PB-AUTODL-FEAS-015": "串口桥缺少 DTR#/RTS# 自动下载控制，需人工按 BOOT 键才能进入下载模式。",
        "PB-CAP-DERATE-016": "电容额定耐压不足，存在直流击穿短路风险。",
        "PB-LDO-CUR-017": "Wi-Fi/RF 主控搭配低电流 LDO，射频发射瞬态易触发 Brownout 重启。",
        "PB-CH340-V3-018": "CH340/CH343 的 V3 引脚供电配置错误，可能烧毁芯片或无法枚举 USB。",
        "PB-USB-DPDM-019": "USB D+/D- 差分极性接反，主机无法识别设备。",
        "PB-BOOT0-FLOAT-020": "BOOT0 悬空未下拉，上电启动模式不确定。",
        "PB-AF-021": "I2C/SPI 引脚未匹配同一外设实例的复用角色（或混用原子重映射组合），总线无法按预期工作。",
    }
    return mapping.get(code, "存在电气或烧录约束冲突，直接制板存在功能失效风险。")


def _fix_summary(c: Any) -> str:
    if c.suggested_eco and c.suggested_eco.rationale:
        return c.suggested_eco.rationale
    return "需在原理图中调整对应连线或器件选型后复验。"


def _safe_script_json(value: Any) -> str:
    """Serialize value as JSON safe for embedding directly inside a <script> block."""
    raw = json.dumps(value, ensure_ascii=False)
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def generate_pre_tapeout_html_report(
    ir: SemanticNetlistIR,
    check: CheckReport,
    smoke_checklist: list[dict[str, Any]] | None = None,
    ai_summary_md: str | None = None,
    ai_meta: dict[str, Any] | None = None,
    project_path: str | None = None,
    csrf_token: str = "",
) -> str:
    """Generate a clean, restrained, print-ready A4 engineering sign-off report (zero CDN, zero emoji clutter)."""
    esc = html.escape
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    logo_svg = _load_logo_svg()
    sz_str = f"{ir.pcb_board_size_mm[0]} × {ir.pcb_board_size_mm[1]} mm" if ir.pcb_board_size_mm else "未检出 PCB 尺寸"
    proj_ref = project_path or ir.project_path or ir.project_name
    proj_ref_js = _safe_script_json(proj_ref)
    csrf_meta = f'<meta name="pinbridge-token" content="{esc(csrf_token)}">' if csrf_token else ""

    crit_conflicts = [c for c in check.conflicts if c.severity == "CRITICAL"]
    auto_fixable_cnt = sum(1 for c in crit_conflicts if c.suggested_eco is not None)
    can_auto_fix = bool(crit_conflicts and check.eco_plan)

    if check.passed:
        verdict_cls = "verdict-pass"
        verdict_tag = "PASS"
        verdict_title = "允许打样 · 0 项致命冲突"
        verdict_desc = f"工程 {ir.project_name}（{ir.mcu_chip or '独立扩展板'}）已通过 20 项电气、通电与烧录约束校验，可执行固件生成与制板。"
    else:
        verdict_cls = "verdict-fail"
        verdict_tag = "BLOCKED"
        verdict_title = f"拦截打样 · 检出 {check.critical_count} 项致命缺陷"
        verdict_desc = (
            f"检出 {check.critical_count} 项高危电气或烧录缺陷，其中 {auto_fixable_cnt} 项已生成确定性原理图 ECO 修正方案。"
            if can_auto_fix
            else f"检出 {check.critical_count} 项高危电气或烧录缺陷，请在原理图中修正后重新核验。"
        )

    # AI analysis block (only shows real model analysis or a clean trigger button — zero fluff)
    ai_meta_txt = ""
    if ai_meta:
        v = ai_meta.get("vendor") or ai_meta.get("provider") or ""
        m = ai_meta.get("model") or ""
        ai_meta_txt = " / ".join(x for x in (v, m) if x)
    if ai_summary_md:
        ai_body_html = f"""
        <div class="ai-content" id="aiReportBody">{esc(ai_summary_md).replace(chr(10), '<br>')}</div>
        <div class="ai-foot">模型来源：{esc(ai_meta_txt or 'PinBridge AI')} · 基于当前原理图网表真值生成</div>
        """
    else:
        ai_body_html = """
        <div class="ai-empty" id="aiReportBody">
          尚未生成模型评审记录。点击上方「生成 AI 工程评审」可调用已配置模型结合当前网表输出逐项修改建议与驱动说明。
        </div>
        """

    if not check.conflicts:
        faults_html = """
        <div class="banner-ok">
          <strong>当前工程无待修复电气冲突。</strong>
          <span>已校验项目：保留脚与只读脚、Strapping 启动脚、I²C 上拉与地址唯一性、5V 电平耐压、电源轨短路、Type-C CC 5.1kΩ、复位电路、串口收发极性、USB 差分极性与电容耐压。</span>
        </div>"""
    else:
        rows = []
        for idx, c in enumerate(check.conflicts, 1):
            sev_badge = "CRITICAL" if c.severity == "CRITICAL" else "WARNING"
            sev_cls = "sev-crit" if c.severity == "CRITICAL" else "sev-warn"
            rows.append(
                f"<tr>"
                f"<td style='width:92px;'><span class='badge {sev_cls}'>{sev_badge}</span><div class='mono sub'>{esc(c.code)}</div></td>"
                f"<td><strong>{idx}. {esc(c.title)}</strong><div class='sub'>位号/引脚：{esc(c.designator)}{(' / ' + esc(c.mcu_pin)) if c.mcu_pin else ''}</div></td>"
                f"<td><div class='impact-txt'>{esc(_fault_impact(c.code))}</div></td>"
                f"<td><div class='fix-txt'>{esc(_fix_summary(c))}</div></td>"
                f"</tr>"
            )
        faults_html = f"""
        <table>
          <thead><tr><th>级别</th><th>缺陷项</th><th>失效后果</th><th>ECO 修正方案</th></tr></thead>
          <tbody>{''.join(rows)}</tbody>
        </table>"""

    periph_rows = []
    for p in ir.peripherals:
        pin_map = ", ".join(f"{s}={m}" for s, m in p.signal_to_mcu_pin.items())
        periph_rows.append(
            f"<tr>"
            f"<td class='mono'><strong>{esc(p.designator)}</strong></td>"
            f"<td>{esc(p.device_name)}</td>"
            f"<td><span class='bus-pill'>{esc(p.bus_type)}</span>{(' ' + esc(p.i2c_address)) if p.i2c_address else ''}</td>"
            f"<td class='mono'>{esc(pin_map)}</td>"
            f"</tr>"
        )
    periph_html = (
        f"<table><thead><tr><th>位号</th><th>器件型号</th><th>总线 / 地址</th><th>主控引脚映射</th></tr></thead>"
        f"<tbody>{''.join(periph_rows)}</tbody></table>"
        if periph_rows
        else "<p class='muted'>独立板级工程（无主控外设总线）。</p>"
    )

    default_steps = smoke_checklist or [
        {"step": 1, "stage": "断电测阻", "check": "测量 3V3 与 GND 对地阻值，确认无短路", "location": "3V3 / GND"},
        {"step": 2, "stage": "限流上电", "check": "5V / 200mA 限流上电，确认 3V3 轨稳定在 3.25V–3.35V", "location": f"{ir.mcu_designator or 'U1'} 供电脚"},
        {"step": 3, "stage": "串口自检", "check": "烧录 smoke_test.cpp 核验总线应答日志", "location": "调试串口"},
    ]
    chk_rows = "".join(
        f"<tr><td style='width:38px;text-align:center;'>☐</td><td class='mono' style='width:42px;'>#{item.get('step')}</td>"
        f"<td style='white-space:nowrap;'>{esc(str(item.get('stage', '')))}</td><td>{esc(str(item.get('check', '')).replace('`', ''))}</td>"
        f"<td class='mono'>{esc(str(item.get('location', '')).replace('`', ''))}</td></tr>"
        for item in default_steps
    )
    tp_rows = []
    for tp in ir.test_points:
        tp_rows.append(
            f"<tr><td class='mono'><strong>{esc(tp.get('designator', ''))}</strong></td>"
            f"<td class='mono'>{esc(tp.get('net', '—'))}</td>"
            f"<td class='mono'>({tp.get('x_mm', 0)}, {tp.get('y_mm', 0)}) mm</td>"
            f"<td>{esc(tp.get('layer', 'Top'))}</td></tr>"
        )
    if not tp_rows:
        for comp in [c for c in ir.components if c.role in ("mcu", "peripheral") and c.pcb_x_mm is not None][:10]:
            tp_rows.append(
                f"<tr><td class='mono'><strong>{esc(comp.designator)}</strong></td>"
                f"<td>{esc(comp.device_name)}</td>"
                f"<td class='mono'>({comp.pcb_x_mm}, {comp.pcb_y_mm}) mm</td>"
                f"<td>{esc(comp.pcb_layer or 'Top')}</td></tr>"
            )
    pcb_html = (
        f"<table style='margin-top:10px;'><thead><tr><th>测试点/位号</th><th>网络 / 器件</th><th>PCB 坐标</th><th>层</th></tr></thead>"
        f"<tbody>{''.join(tp_rows)}</tbody></table>"
        if tp_rows
        else ""
    )

    fh = check.flash_health or {}
    cc_map = {"ok": "正常（5.1kΩ 下拉）", "missing_5k1": "异常：缺 5.1kΩ 下拉", "shared_cc_warn": "警告：CC 共用电阻", "na": "无 Type-C 接口"}
    flash_appendix_html = (
        f"<div class='muted' style='margin-top:8px;'>"
        f"<strong>Type-C CC：</strong>{esc(cc_map.get(fh.get('usbc_cc_status', 'na'), '—'))} &nbsp;|&nbsp; "
        f"<strong>烧录命令：</strong><span class='mono'>{esc(fh.get('recommended_cmd') or 'pio run -t upload')}</span>"
        f"</div>"
    )

    if can_auto_fix:
        action_bar_html = """
        <button class="act-btn act-primary" id="btnAutoFix" data-report-action="auto-fix">执行 ECO 原理图修复</button>
        <button class="act-btn act-soft" id="btnAiExplain" data-report-action="ai-explain">生成 AI 工程评审</button>
        """
    else:
        action_bar_html = """
        <button class="act-btn act-primary" data-report-action="dl-fw">导出可编译固件 ZIP</button>
        <button class="act-btn act-soft" data-report-action="dl-sch">导出原理图工程 (.eprj3)</button>
        <button class="act-btn act-soft" id="btnAiExplain" data-report-action="ai-explain">生成 AI 工程评审</button>
        """

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta http-equiv="Content-Security-Policy" content="default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'" />
  {csrf_meta}
  <title>PinBridge 软硬协同签核报告 — {esc(ir.project_name)}</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: "PingFang SC", "Inter", "Microsoft YaHei", -apple-system, sans-serif;
      color: #1f3332;
      background: #f2f5f4;
      font-size: 12.5px;
      line-height: 1.6;
      padding: 22px;
    }}
    .mono {{ font-family: "JetBrains Mono", Consolas, ui-monospace, monospace; }}
    .toolbar {{
      max-width: 980px;
      margin: 0 auto 14px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }}
    .sheet {{
      max-width: 980px;
      margin: 0 auto;
      background: #ffffff;
      border-radius: 16px;
      padding: 30px 34px;
      box-shadow: 0 10px 32px rgba(24, 48, 47, 0.07);
    }}
    .head {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding-bottom: 16px;
      border-bottom: 2px solid #2c4645;
      margin-bottom: 18px;
      gap: 14px;
      flex-wrap: wrap;
    }}
    .brand {{ display: flex; align-items: center; gap: 12px; }}
    .brand svg {{ width: 40px; height: 40px; flex-shrink: 0; }}
    .brand h1 {{ font-size: 18.5px; font-weight: 800; color: #1f3332; }}
    .brand p {{ font-size: 11.5px; color: #5d7270; margin-top: 2px; }}
    .verdict {{
      border-radius: 14px;
      padding: 16px 20px;
      margin-bottom: 18px;
      border: 1px solid;
    }}
    .verdict-pass {{ background: #eef7f3; border-color: rgba(31, 127, 92, 0.28); color: #175c43; }}
    .verdict-fail {{ background: #fdf1f0; border-color: rgba(201, 59, 50, 0.28); color: #9c241d; }}
    .verdict-head {{ display: flex; align-items: center; gap: 10px; margin-bottom: 6px; }}
    .verdict-pill {{
      font-family: "JetBrains Mono", monospace;
      font-size: 10.5px;
      font-weight: 700;
      padding: 2px 8px;
      border-radius: 6px;
      border: 1px solid currentColor;
    }}
    .verdict h2 {{
      font-size: 15.5px;
      font-weight: 800;
      margin: 0;
      padding: 0;
      border: none;
      color: inherit;
    }}
    .verdict p {{ font-size: 12.5px; color: #2b3f3e; }}
    .verdict-actions {{
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      margin-top: 12px;
    }}
    .act-btn {{
      border: 1px solid rgba(44, 70, 69, 0.16);
      border-radius: 10px;
      padding: 8px 14px;
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
      transition: background 0.15s ease;
    }}
    .act-btn:disabled {{ opacity: 0.55; cursor: wait; }}
    .act-primary {{ background: #2c4645; color: #ffffff; border-color: #2c4645; }}
    .act-primary:hover {{ background: #213736; }}
    .act-soft {{ background: #f4f7f6; color: #223837; }}
    .act-soft:hover {{ background: #e8efed; }}
    .meta-grid {{
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 10px;
      margin-bottom: 18px;
    }}
    .meta-box {{
      background: #f6f8f7;
      border: 1px solid rgba(44, 70, 69, 0.1);
      border-radius: 10px;
      padding: 9px 12px;
    }}
    .meta-lbl {{ font-size: 10.5px; color: #5d7270; font-weight: 600; }}
    .meta-val {{ font-size: 13px; font-weight: 700; margin-top: 2px; color: #1f3332; }}
    .sec-h {{
      font-size: 13.5px;
      font-weight: 800;
      color: #2c4645;
      margin: 20px 0 10px;
      padding-left: 10px;
      border-left: 3px solid #c9972e;
    }}
    .ai-box {{
      background: #f8faf9;
      border: 1px solid rgba(44, 70, 69, 0.12);
      border-radius: 12px;
      padding: 14px 16px;
    }}
    .ai-content {{ font-size: 12.5px; line-height: 1.7; color: #1f3332; }}
    .ai-empty {{ font-size: 12px; color: #5d7270; }}
    .ai-foot {{ margin-top: 10px; padding-top: 8px; border-top: 1px dashed rgba(44, 70, 69, 0.14); font-size: 11px; color: #5d7270; }}
    table {{ width: 100%; border-collapse: collapse; margin-bottom: 10px; font-size: 12px; }}
    th {{
      text-align: left;
      background: #f4f7f6;
      color: #4b615f;
      font-weight: 700;
      padding: 8px 10px;
      border-bottom: 1.5px solid rgba(44, 70, 69, 0.15);
      white-space: nowrap;
    }}
    td {{ padding: 8px 10px; border-bottom: 1px solid rgba(44, 70, 69, 0.08); vertical-align: top; }}
    .sub {{ font-size: 11px; color: #5d7270; margin-top: 2px; }}
    .impact-txt {{ color: #9c241d; }}
    .fix-txt {{ color: #1a6b4d; font-weight: 500; }}
    .badge {{
      display: inline-block;
      padding: 2px 7px;
      border-radius: 6px;
      font-family: "JetBrains Mono", monospace;
      font-size: 10px;
      font-weight: 700;
    }}
    .sev-crit {{ background: #fdeceb; color: #c93b32; }}
    .sev-warn {{ background: #fef6e4; color: #b7791f; }}
    .bus-pill {{
      display: inline-block;
      padding: 2px 7px;
      border-radius: 6px;
      background: #eef4f3;
      color: #2c4645;
      font-weight: 700;
      font-size: 10.5px;
    }}
    .banner-ok {{
      background: #eef7f3;
      border: 1px solid rgba(31, 127, 92, 0.22);
      border-radius: 10px;
      padding: 12px 14px;
      color: #186448;
    }}
    .banner-ok strong {{ display: block; margin-bottom: 3px; font-size: 13px; }}
    details.appendix {{
      margin-top: 18px;
      border: 1px solid rgba(44, 70, 69, 0.12);
      border-radius: 10px;
      padding: 10px 14px;
      background: #fafcfb;
    }}
    details.appendix summary {{
      cursor: pointer;
      font-weight: 600;
      color: #4b615f;
      font-size: 12px;
    }}
    .muted {{ color: #647b79; font-size: 12px; }}
    .foot {{
      margin-top: 20px;
      padding-top: 12px;
      border-top: 1px solid rgba(44, 70, 69, 0.12);
      display: flex;
      justify-content: space-between;
      font-size: 11px;
      color: #6b807e;
    }}
    #fixStatusMsg {{ margin-top: 10px; font-size: 12px; font-weight: 600; }}
    @media print {{
      body {{ background: #ffffff; padding: 0; }}
      .toolbar, .verdict-actions {{ display: none !important; }}
      .sheet {{ box-shadow: none; padding: 12px; max-width: 100%; }}
    }}
  </style>
</head>
<body>
  <div class="toolbar">
    <span style="color:#4f6664;font-size:12px;">PinBridge 软硬协同签核报告 · {esc(ir.project_name)}</span>
    <div style="display:flex;gap:8px;">
      <button class="act-btn act-soft" data-report-action="back-home">返回工作台</button>
      <button class="act-btn act-primary" data-report-action="print">打印 / 导出 PDF</button>
    </div>
  </div>

  <div class="sheet">
    <div class="head">
      <div class="brand">
        {logo_svg}
        <div>
          <h1>PinBridge 软硬协同签核报告</h1>
          <p>嘉立创 EDA 原理图电气门禁、ECO 修正与固件引脚一致性核验</p>
        </div>
      </div>
      <div class="mono" style="font-size:11px;color:#5d7270;">生成时间：{now_str}</div>
    </div>

    <div class="verdict {verdict_cls}">
      <div class="verdict-head">
        <span class="verdict-pill">{verdict_tag}</span>
        <h2>{verdict_title}</h2>
      </div>
      <p>{esc(verdict_desc)}</p>
      <div class="verdict-actions">
        {action_bar_html}
      </div>
      <div id="fixStatusMsg"></div>
    </div>

    <div class="meta-grid">
      <div class="meta-box"><div class="meta-lbl">工程名称</div><div class="meta-val">{esc(ir.project_name)}</div></div>
      <div class="meta-box"><div class="meta-lbl">主控芯片</div><div class="meta-val mono">{esc(ir.mcu_chip or '独立扩展板')}</div></div>
      <div class="meta-box"><div class="meta-lbl">可自动 ECO 项</div><div class="meta-val">{auto_fixable_cnt} / {len(crit_conflicts)} 项致命缺陷</div></div>
      <div class="meta-box"><div class="meta-lbl">器件与尺寸</div><div class="meta-val">{len(ir.components)} 器件 · {esc(sz_str)}</div></div>
    </div>

    <div class="sec-h">1. 电气与烧录约束核验及 ECO 修正方案</div>
    {faults_html}

    <div class="sec-h">2. AI 工程评审记录</div>
    <div class="ai-box">
      {ai_body_html}
    </div>

    <div class="sec-h">3. 外设总线与固件引脚映射表</div>
    {periph_html}

    <details class="appendix">
      <summary>附录：首板实测检查项与 PCB 坐标参考（点击展开）</summary>
      {flash_appendix_html}
      <table style="margin-top:10px;">
        <thead><tr><th>核对</th><th>步骤</th><th>阶段</th><th>实板验证项</th><th>参考位置</th></tr></thead>
        <tbody>{chk_rows}</tbody>
      </table>
      {pcb_html}
    </details>

    <div class="foot">
      <span>PinBridge v{__version__} · Neuro-Symbolic Hardware-Software Co-Design</span>
      <span>支持嘉立创 EDA 专业版 .eprj3 / .epro2 与 PlatformIO 实编验证</span>
    </div>
  </div>

  <script>
    let CURRENT_PROJECT = {proj_ref_js};
    const PINBRIDGE_TOKEN = (document.querySelector('meta[name="pinbridge-token"]')?.content || "");
    function pbHeaders() {{
      const h = {{ "Content-Type": "application/json" }};
      if (PINBRIDGE_TOKEN) h["X-PinBridge-Token"] = PINBRIDGE_TOKEN;
      return h;
    }}
    document.addEventListener("click", (ev) => {{
      const btn = ev.target.closest("[data-report-action]");
      if (!btn) return;
      const act = btn.getAttribute("data-report-action");
      if (act === "back-home") window.location.href = "/";
      else if (act === "print") window.print();
      else if (act === "auto-fix") runReportAutoFix();
      else if (act === "ai-explain") runReportAiExplain();
      else if (act === "dl-fw") downloadReportFw();
      else if (act === "dl-sch") downloadReportSch();
    }});

    function escapeHtml(s) {{
      return String(s || "").replace(/[&<>"']/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[c]));
    }}

    function renderMd(md) {{
      return escapeHtml(md || "")
        .replace(/^###\\s+(.+)$/gm, '<h4 style="margin:10px 0 4px;font-size:13px;color:#1f6f52;">$1</h4>')
        .replace(/^##\\s+(.+)$/gm, '<h3 style="margin:12px 0 5px;font-size:14px;color:#2c4645;">$1</h3>')
        .replace(/\\*\\*(.+?)\\*\\*/g, "<strong>$1</strong>")
        .replace(/`([^`]+)`/g, '<code class="mono" style="background:#ffffff;padding:1px 5px;border-radius:4px;font-size:11.5px;">$1</code>')
        .replace(/^[-*]\\s+(.+)$/gm, '<div style="margin:3px 0 3px 10px;">- $1</div>')
        .replace(/\\n\\n/g, '<div style="height:8px;"></div>')
        .replace(/\\n/g, "<br>");
    }}

    async function runReportAiExplain() {{
      const btn = document.getElementById("btnAiExplain");
      const box = document.getElementById("aiReportBody");
      if (btn) btn.disabled = true;
      box.innerHTML = "正在调用大模型结合当前网表生成工程评审...";
      try {{
        const res = await fetch("/api/ai-advise", {{
          method: "POST",
          headers: pbHeaders(),
          body: JSON.stringify({{ project_path: CURRENT_PROJECT }}),
        }});
        const d = await res.json();
        const txt = d.advice || d.message || d.error || "暂未返回评审内容";
        box.className = "ai-content";
        box.innerHTML = renderMd(txt) +
          `<div class="ai-foot">模型来源：${{escapeHtml(d.vendor || "AI")}} / ${{escapeHtml(d.model || "")}} · 基于当前原理图网表真值生成</div>`;
      }} catch (e) {{
        box.innerHTML = "调用模型失败：" + escapeHtml(String(e));
      }} finally {{
        if (btn) btn.disabled = false;
      }}
    }}

    async function runReportAutoFix() {{
      const btn = document.getElementById("btnAutoFix");
      const msg = document.getElementById("fixStatusMsg");
      if (btn) btn.disabled = true;
      msg.style.color = "#2c4645";
      msg.textContent = "正在执行 ECO 原理图修改并重新校验...";
      try {{
        const res = await fetch("/api/fix", {{
          method: "POST",
          headers: pbHeaders(),
          body: JSON.stringify({{ project_path: CURRENT_PROJECT, prefer_live_cli: true }}),
        }});
        const d = await res.json();
        if (!res.ok) {{
          msg.style.color = "#c93b32";
          msg.textContent = "修复失败：" + (d.detail || "未知错误");
          if (btn) btn.disabled = false;
          return;
        }}
        const fixedDir = d.eco?.output_project_dir || CURRENT_PROJECT;
        if (d.recheck && d.recheck.passed) {{
          msg.style.color = "#1f7f5c";
          msg.textContent = "原理图 ECO 修复完成（0 致命冲突），正在刷新签核报告...";
          setTimeout(() => {{
            window.location.href = "/api/report/html?project_path=" + encodeURIComponent(fixedDir);
          }}, 550);
        }} else {{
          msg.style.color = "#b7791f";
          msg.textContent = "已完成部分 ECO 修复，剩余项请返回工作台查看。";
          if (btn) btn.disabled = false;
        }}
      }} catch (e) {{
        msg.style.color = "#c93b32";
        msg.textContent = "请求异常：" + String(e);
        if (btn) btn.disabled = false;
      }}
    }}

    async function downloadReportFw() {{
      const res = await fetch("/api/build/download-zip", {{
        method: "POST",
        headers: pbHeaders(),
        body: JSON.stringify({{ project_path: CURRENT_PROJECT }}),
      }});
      if (!res.ok) {{ alert("请先修复原理图冲突后再导出固件"); return; }}
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "pinbridge_firmware.zip";
      document.body.appendChild(a); a.click(); a.remove();
      URL.revokeObjectURL(url);
    }}

    async function downloadReportSch() {{
      const res = await fetch("/api/projects/download-eprj3-zip", {{
        method: "POST",
        headers: pbHeaders(),
        body: JSON.stringify({{ project_path: CURRENT_PROJECT }}),
      }});
      if (!res.ok) {{ alert("当前工程不是可导出的 .eprj3 目录"); return; }}
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "pinbridge_fixed_eprj3.zip";
      document.body.appendChild(a); a.click(); a.remove();
      URL.revokeObjectURL(url);
    }}
  </script>
</body>
</html>"""
