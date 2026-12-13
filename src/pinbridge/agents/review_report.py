from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from pinbridge.core.models import CheckReport, SemanticNetlistIR


def _load_logo_svg() -> str:
    logo_path = Path(__file__).resolve().parents[1] / "studio" / "favicon.svg"
    if logo_path.is_file():
        return logo_path.read_text(encoding="utf-8")
    return ""


def _plain_consequence(code: str) -> str:
    """Translate technical electrical rule codes into plain Chinese anyone can understand in 3 seconds."""
    mapping = {
        "PB-VOLT-005": "高电压（5V/12V）直接倒灌进 3.3V 主控芯片，一插电就可能把芯片烧冒烟。",
        "PB-RSV-001": "误占了芯片内部连接 Flash/PSRAM 存储器的专用引脚，通电后直接死机崩溃、无法运行。",
        "PB-DIR-003": "把“只能读输入”的引脚当成了控制输出口，接在上面的彩灯/继电器完全不会工作。",
        "PB-STRAP-001": "开机启动配置引脚被强下拉，板子一通电就会卡在下载模式，永远无法正常开机。",
        "PB-STRAP-002": "开机启动电压/模式引脚被误上拉，可能导致内部 Flash 供电电压异常，无法启动甚至损毁。",
        "PB-I2C-002": "通信总线缺少合规上拉电阻（或阻值异常），回板后屏幕/传感器完全连不上、读不到数据。",
        "PB-I2C-ADDR-006": "两颗外设共用同一个 I²C 地址（相当于同一个门牌号），同时通信会互相打架导致黑屏或乱码。",
        "PB-DUP-004": "两个互不兼容的外设同时挤在同一个主控引脚上，通电后电平互相拉扯甚至烧毁 IO。",
        "PB-PWR-SHORT-007": "正电源和地线直接短路，通电瞬间电源芯片发烫冒烟甚至触发电源保护。",
        "PB-USBC-CC-009": "Type-C 接口缺少 5.1kΩ 握手下拉电阻，用常见双头 Type-C 线插电脑或充电器完全没电（0V）。",
        "PB-RST-010": "芯片复位脚被直接接到地线，相当于一直按着重启键不松手，永远开不了机也烧不进程序。",
        "PB-UART-SWAP-011": "下载串口的发送（TX）和接收（RX）接反了，插上电脑死活烧录不进去固件。",
        "PB-CAP-DERATE-016": "电容耐压值不够高，高于额定电压工作时极易击穿短路甚至冒烟炸裂。",
        "PB-CH340-V3-018": "USB 转串口芯片 V3 引脚供电接错，可能瞬间烧毁芯片或电脑完全无法识别串口。",
        "PB-USB-DPDM-019": "USB 数据线 D+ 和 D- 接反，插电脑完全无法识别设备与烧录程序。",
        "PB-BOOT0-020": "主控启动脚 BOOT0 悬空未接地，上电时状态飘忽不定，时而能开机时而死机。",
    }
    return mapping.get(code, "存在硬件电气隐患，直接打板回板后大概率无法正常通电、烧录或外设失灵。")


def _plain_fix_action(c: Any) -> str:
    if c.suggested_eco and c.suggested_eco.rationale:
        return f"AI 自动改图：{c.suggested_eco.rationale}"
    return "建议按上方说明调整原理图对应连线或器件选型后复验。"


def generate_pre_tapeout_html_report(
    ir: SemanticNetlistIR,
    check: CheckReport,
    smoke_checklist: list[dict[str, Any]] | None = None,
    ai_summary_md: str | None = None,
    ai_meta: dict[str, Any] | None = None,
    project_path: str | None = None,
) -> str:
    """Generate an interactive, plain-Chinese AI Hardware-Software Co-Design Report (print-ready A4 PDF)."""
    esc = html.escape
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    logo_svg = _load_logo_svg()
    sz_str = f"{ir.pcb_board_size_mm[0]} × {ir.pcb_board_size_mm[1]} mm" if ir.pcb_board_size_mm else "精简原理图模式"
    proj_ref = project_path or ir.project_path or ir.project_name
    proj_ref_js = json.dumps(proj_ref, ensure_ascii=False)

    crit_conflicts = [c for c in check.conflicts if c.severity == "CRITICAL"]
    auto_fixable_cnt = sum(1 for c in crit_conflicts if c.suggested_eco is not None)
    can_auto_fix = bool(crit_conflicts and check.eco_plan)

    if check.passed:
        verdict_cls = "verdict-pass"
        verdict_title = "✅ 可以放心打板！硬件与软件已全部核验通过"
        verdict_desc = (
            f"PinBridge 已对「{ir.project_name}」完成全部 20 项防炸板、通电、烧录与器件降额核查，"
            "确认无烧芯片、无不通电、无烧录锁死风险；对应底层固件与外设驱动代码已与原理图引脚 100% 对齐。"
        )
    else:
        verdict_cls = "verdict-fail"
        verdict_title = f"❌ 暂不可打板！拦截到 {check.critical_count} 项会导致烧板/不通电/无法烧录的致命问题"
        verdict_desc = (
            "如果现在直接拿这份原理图去嘉立创打板，回板后大概率会遇到芯片烧毁、插线不通电或烧不进程序。"
            + (
                f"好消息：PinBridge 已为你生成了 {len(check.eco_plan)} 条自动改图指令（可一键直接修好原理图并生成配套固件），无需手工翻查数据手册！"
                if can_auto_fix
                else "请先按下方白话诊断修改原理图后再打板。"
            )
        )

    # AI section initial content (populated if Studio cached an AI review/agent reply, otherwise interactive 1-click button)
    ai_meta_txt = ""
    if ai_meta:
        v = ai_meta.get("vendor") or ai_meta.get("provider") or "大模型"
        m = ai_meta.get("model") or ""
        ai_meta_txt = f"{v}{(' · ' + m) if m else ''}"
    if ai_summary_md:
        ai_body_html = f"""
        <div class="ai-content" id="aiReportBody">{esc(ai_summary_md).replace(chr(10), '<br>')}</div>
        <div class="ai-foot">由 AI 硬件助手（{esc(ai_meta_txt or '实时大模型')}）结合当前原理图真值网表生成 · 已通过位号与引脚防幻觉核验</div>
        """
    else:
        ai_body_html = """
        <div class="ai-empty" id="aiReportBody">
          <div>点击右上角 <strong>「🤖 让 AI 用大白话深度解读」</strong>，即可实时调用大模型结合这份原理图的真实器件与连线，用外行也能秒懂的语言为你讲解：<strong>为什么会出问题、改图前后的区别、以及下一步该怎么做</strong>。</div>
        </div>
        """

    # Plain-Chinese Fault & Auto-Fix comparison table
    if not check.conflicts:
        faults_html = """
        <div class="banner-ok">
          <strong>0 项致命隐患 · 全部 20 项软硬防雷规则一次通过</strong>
          <span>已自动核验：不烧主控（无 5V 倒灌/电源短路/保留脚误用）、能正常开机与烧录（Strapping/复位/Type-C 5.1kΩ/串口极性正常）、外设通信正常（I²C 上拉与地址无撞车）。</span>
        </div>"""
    else:
        rows = []
        for idx, c in enumerate(check.conflicts, 1):
            sev_badge = "致命 · 必改" if c.severity == "CRITICAL" else "建议优化"
            sev_cls = "sev-crit" if c.severity == "CRITICAL" else "sev-warn"
            plain_why = _plain_consequence(c.code)
            fix_txt = _plain_fix_action(c)
            rows.append(
                f"<tr>"
                f"<td style='width:86px;'><span class='badge {sev_cls}'>{sev_badge}</span><div class='mono sub'>{esc(c.code)}</div></td>"
                f"<td><strong>{idx}. {esc(c.title)}</strong><div class='sub'>涉及位置：{esc(c.designator)}{(' · ' + esc(c.mcu_pin)) if c.mcu_pin else ''}</div></td>"
                f"<td><div class='plain-conseq'>{esc(plain_why)}</div></td>"
                f"<td><div class='plain-fix'>{esc(fix_txt)}</div></td>"
                f"</tr>"
            )
        faults_html = f"""
        <table>
          <thead><tr><th>风险等级</th><th>查出的问题</th><th>不改会怎样？（大白话）</th><th>PinBridge 怎么帮你修？</th></tr></thead>
          <tbody>{''.join(rows)}</tbody>
        </table>"""

    # Peripherals table (clean & understandable)
    periph_rows = []
    for p in ir.peripherals:
        pin_map = "，".join(f"{s} 接 {m}" for s, m in p.signal_to_mcu_pin.items())
        periph_rows.append(
            f"<tr>"
            f"<td class='mono'><strong>{esc(p.designator)}</strong></td>"
            f"<td>{esc(p.device_name)}</td>"
            f"<td><span class='bus-pill'>{esc(p.bus_type)}</span>{(' · ' + esc(p.i2c_address)) if p.i2c_address else ''}</td>"
            f"<td class='mono'>{esc(pin_map)}</td>"
            f"</tr>"
        )
    periph_html = (
        f"<table><thead><tr><th>编号</th><th>板载外设模块</th><th>通信方式</th><th>自动同步到代码的主控引脚</th></tr></thead>"
        f"<tbody>{''.join(periph_rows)}</tbody></table>"
        if periph_rows
        else "<p class='muted'>当前为独立电源/接口扩展板（无主控外设总线）。</p>"
    )

    # Appendix: Hardware engineer bring-up checklist + PCB coords (collapsed by default so beginners aren't overwhelmed!)
    default_steps = smoke_checklist or [
        {"step": 1, "stage": "上电前核对", "check": "用万用表确认 3V3 与 GND 未短路", "location": "3V3 / GND 电源口"},
        {"step": 2, "stage": "首次通电", "check": "5V 限流上电，确认主控 3.3V 供电稳定", "location": f"主控 {ir.mcu_designator or 'U1'} 供电脚"},
        {"step": 3, "stage": "烧录自检", "check": "烧录自动生成的自检固件，查看串口外设应答日志", "location": "USB 调试口"},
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
        f"<table style='margin-top:10px;'><thead><tr><th>测试点/位号</th><th>对应网络或器件</th><th>PCB 坐标</th><th>所在层</th></tr></thead>"
        f"<tbody>{''.join(tp_rows)}</tbody></table>"
        if tp_rows
        else ""
    )

    fh = check.flash_health or {}
    cc_map = {"ok": "正常（已检出 5.1kΩ 下拉）", "missing_5k1": "异常：缺 5.1kΩ 下拉", "shared_cc_warn": "警告：CC 共用电阻", "na": "无 Type-C 接口"}
    flash_appendix_html = (
        f"<div class='muted' style='margin-top:8px;'>"
        f"<strong>Type-C CC 供电：</strong>{esc(cc_map.get(fh.get('usbc_cc_status', 'na'), '—'))} &nbsp;|&nbsp; "
        f"<strong>烧录命令：</strong><span class='mono'>{esc(fh.get('recommended_cmd') or 'pio run -t upload')}</span>"
        f"</div>"
    )

    if can_auto_fix:
        action_bar_html = """
        <button class="act-btn act-primary" id="btnAutoFix" onclick="runReportAutoFix()">⚡ 让 AI 一键直接修好原理图（全自动）</button>
        <button class="act-btn act-ai" id="btnAiExplain" onclick="runReportAiExplain()">🤖 让 AI 用大白话深度解读</button>
        """
    else:
        action_bar_html = """
        <button class="act-btn act-primary" onclick="downloadReportFw()">⬇ 下载可编译固件 ZIP</button>
        <button class="act-btn act-soft" onclick="downloadReportSch()">⬇ 下载原理图工程 (.eprj3)</button>
        <button class="act-btn act-ai" id="btnAiExplain" onclick="runReportAiExplain()">🤖 让 AI 生成白话总结</button>
        """

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>PinBridge AI 软硬协同诊断与修复报告 — {esc(ir.project_name)}</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: "PingFang SC", "Inter", "Microsoft YaHei", -apple-system, sans-serif;
      color: #1f3332;
      background: #f2f5f4;
      font-size: 13px;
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
      border-radius: 18px;
      padding: 30px 34px;
      box-shadow: 0 12px 36px rgba(24, 48, 47, 0.08);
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
    .brand svg {{ width: 42px; height: 42px; flex-shrink: 0; }}
    .brand h1 {{ font-size: 19px; font-weight: 800; color: #1f3332; }}
    .brand p {{ font-size: 11.5px; color: #5d7270; margin-top: 2px; }}
    .verdict {{
      border-radius: 16px;
      padding: 18px 20px;
      margin-bottom: 18px;
      border: 1.5px solid;
    }}
    .verdict-pass {{ background: #ebf8f2; border-color: rgba(31, 127, 92, 0.35); color: #175c43; }}
    .verdict-fail {{ background: #fef1f0; border-color: rgba(201, 59, 50, 0.35); color: #9c241d; }}
    .verdict h2 {{
      font-size: 16.5px;
      font-weight: 800;
      margin: 0 0 6px;
      padding: 0;
      border: none;
      color: inherit;
    }}
    .verdict p {{ font-size: 13px; color: #2b3f3e; }}
    .verdict-actions {{
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      margin-top: 12px;
    }}
    .act-btn {{
      border: none;
      border-radius: 99px;
      padding: 9px 16px;
      font-size: 12.5px;
      font-weight: 700;
      cursor: pointer;
      transition: opacity 0.15s ease;
    }}
    .act-btn:hover {{ opacity: 0.9; }}
    .act-btn:disabled {{ opacity: 0.55; cursor: wait; }}
    .act-primary {{ background: #2c4645; color: #ffffff; }}
    .act-ai {{ background: #c9972e; color: #ffffff; }}
    .act-soft {{ background: #eef3f2; color: #223837; }}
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
      font-size: 14.5px;
      font-weight: 800;
      color: #2c4645;
      margin: 22px 0 10px;
      padding-left: 10px;
      border-left: 3.5px solid #c9972e;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
    }}
    .ai-box {{
      background: linear-gradient(180deg, #fafcfb 0%, #f3f7f6 100%);
      border: 1px solid rgba(44, 70, 69, 0.14);
      border-radius: 14px;
      padding: 15px 18px;
    }}
    .ai-content {{ font-size: 13px; line-height: 1.7; color: #1f3332; }}
    .ai-empty {{ font-size: 12.5px; color: #4c6260; }}
    .ai-foot {{ margin-top: 10px; padding-top: 8px; border-top: 1px dashed rgba(44, 70, 69, 0.15); font-size: 11px; color: #5d7270; }}
    table {{ width: 100%; border-collapse: collapse; margin-bottom: 10px; font-size: 12.5px; }}
    th {{
      text-align: left;
      background: #f4f7f6;
      color: #4b615f;
      font-weight: 700;
      padding: 8px 10px;
      border-bottom: 1.5px solid rgba(44, 70, 69, 0.16);
      white-space: nowrap;
    }}
    td {{ padding: 9px 10px; border-bottom: 1px solid rgba(44, 70, 69, 0.09); vertical-align: top; }}
    .sub {{ font-size: 11px; color: #5d7270; margin-top: 3px; }}
    .plain-conseq {{ color: #9c241d; font-weight: 600; }}
    .plain-fix {{ color: #1a6b4d; font-weight: 600; }}
    .badge {{
      display: inline-block;
      padding: 2px 8px;
      border-radius: 99px;
      font-size: 10.5px;
      font-weight: 700;
    }}
    .sev-crit {{ background: #fdeceb; color: #c93b32; }}
    .sev-warn {{ background: #fef6e4; color: #b7791f; }}
    .bus-pill {{
      display: inline-block;
      padding: 2px 8px;
      border-radius: 99px;
      background: #eef4f3;
      color: #2c4645;
      font-weight: 700;
      font-size: 10.5px;
    }}
    .banner-ok {{
      background: #e6f5ee;
      border: 1px solid rgba(31, 127, 92, 0.25);
      border-radius: 12px;
      padding: 12px 15px;
      color: #186448;
    }}
    .banner-ok strong {{ display: block; margin-bottom: 4px; font-size: 13.5px; }}
    details.appendix {{
      margin-top: 20px;
      border: 1px solid rgba(44, 70, 69, 0.12);
      border-radius: 12px;
      padding: 12px 15px;
      background: #fafcfb;
    }}
    details.appendix summary {{
      cursor: pointer;
      font-weight: 700;
      color: #4b615f;
      font-size: 12.5px;
    }}
    .muted {{ color: #647b79; font-size: 12px; }}
    .foot {{
      margin-top: 22px;
      padding-top: 12px;
      border-top: 1px solid rgba(44, 70, 69, 0.12);
      display: flex;
      justify-content: space-between;
      font-size: 11px;
      color: #6b807e;
    }}
    #fixStatusMsg {{ margin-top: 10px; font-size: 12.5px; font-weight: 600; }}
    @media print {{
      body {{ background: #ffffff; padding: 0; }}
      .toolbar, .verdict-actions {{ display: none !important; }}
      .sheet {{ box-shadow: none; padding: 12px; max-width: 100%; }}
    }}
  </style>
</head>
<body>
  <div class="toolbar">
    <span style="color:#4f6664;font-size:12.5px;">PinBridge AI 软硬协同诊断报告 · 面向外行与硬件工程师双视角</span>
    <div style="display:flex;gap:8px;">
      <button class="act-btn act-soft" onclick="window.location.href='/'">← 返回工作台</button>
      <button class="act-btn act-primary" onclick="window.print()">打印 / 另存为 PDF</button>
    </div>
  </div>

  <div class="sheet">
    <div class="head">
      <div class="brand">
        {logo_svg}
        <div>
          <h1>PinBridge AI 软硬协同诊断与修复报告</h1>
          <p>神经符号硬件防炸板护栏 + 自动改图（ECO）+ 固件代码零漂移对齐</p>
        </div>
      </div>
      <div class="mono" style="font-size:11.5px;color:#5d7270;">报告时间：{now_str}</div>
    </div>

    <div class="verdict {verdict_cls}">
      <h2>{verdict_title}</h2>
      <p>{esc(verdict_desc)}</p>
      <div class="verdict-actions">
        {action_bar_html}
      </div>
      <div id="fixStatusMsg"></div>
    </div>

    <div class="meta-grid">
      <div class="meta-box"><div class="meta-lbl">工程名称</div><div class="meta-val">{esc(ir.project_name)}</div></div>
      <div class="meta-box"><div class="meta-lbl">主控芯片</div><div class="meta-val mono">{esc(ir.mcu_chip or '独立扩展板')}</div></div>
      <div class="meta-box"><div class="meta-lbl">可自动改图项</div><div class="meta-val">{auto_fixable_cnt} / {len(crit_conflicts)} 项致命问题</div></div>
      <div class="meta-box"><div class="meta-lbl">器件与板卡</div><div class="meta-val">{len(ir.components)} 器件 · {esc(sz_str)}</div></div>
    </div>

    <div class="sec-h">
      <span>1. 🤖 AI 硬件工程师白话解读与改板建议</span>
    </div>
    <div class="ai-box">
      {ai_body_html}
    </div>

    <div class="sec-h"><span>2. 外行也能秒懂：问题在哪、不改会怎样、AI 怎么帮你修</span></div>
    {faults_html}

    <div class="sec-h"><span>3. 软硬协同对齐：原理图外设与代码引脚映射表</span></div>
    {periph_html}

    <details class="appendix">
      <summary>附录：回板物理调试参考清单与 PCB 坐标（焊完板子给硬件工程师排查用，默认折叠）</summary>
      {flash_appendix_html}
      <table style="margin-top:10px;">
        <thead><tr><th>核对</th><th>步骤</th><th>阶段</th><th>实板验证项</th><th>参考位置</th></tr></thead>
        <tbody>{chk_rows}</tbody>
      </table>
      {pcb_html}
    </details>

    <div class="foot">
      <span>PinBridge v0.3 · Neuro-Symbolic Hardware-Software Co-Design AI Agent</span>
      <span>支持嘉立创EDA专业版 .eprj3 / .epro2 自动改图与 PlatformIO 实编验证</span>
    </div>
  </div>

  <script>
    let CURRENT_PROJECT = {proj_ref_js};

    function escapeHtml(s) {{
      return String(s || "").replace(/[&<>"']/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[c]));
    }}

    function renderMd(md) {{
      return escapeHtml(md || "")
        .replace(/^###\\s+(.+)$/gm, '<h4 style="margin:10px 0 4px;font-size:13.5px;color:#1f6f52;">$1</h4>')
        .replace(/^##\\s+(.+)$/gm, '<h3 style="margin:12px 0 5px;font-size:14.5px;color:#2c4645;">$1</h3>')
        .replace(/\\*\\*(.+?)\\*\\*/g, "<strong>$1</strong>")
        .replace(/`([^`]+)`/g, '<code class="mono" style="background:#ffffff;padding:1px 5px;border-radius:4px;font-size:11.5px;">$1</code>')
        .replace(/^[-*]\\s+(.+)$/gm, '<div style="margin:3px 0 3px 10px;">• $1</div>')
        .replace(/\\n\\n/g, '<div style="height:8px;"></div>')
        .replace(/\\n/g, "<br>");
    }}

    async function runReportAiExplain() {{
      const btn = document.getElementById("btnAiExplain");
      const box = document.getElementById("aiReportBody");
      if (btn) btn.disabled = true;
      box.innerHTML = "🤖 正在调用大模型结合原理图真实连线生成白话诊断，请稍候...";
      try {{
        const res = await fetch("/api/ai-advise", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify({{ project_path: CURRENT_PROJECT }}),
        }});
        const d = await res.json();
        const txt = d.advice || d.message || d.error || "暂未返回解读内容";
        box.className = "ai-content";
        box.innerHTML = renderMd(txt) +
          `<div class="ai-foot">由 ${{escapeHtml(d.vendor || "AI 大模型")}} · ${{escapeHtml(d.model || "")}} 实时生成（严格基于当前原理图真值网表）</div>`;
      }} catch (e) {{
        box.innerHTML = "调用大模型失败：" + escapeHtml(String(e));
      }} finally {{
        if (btn) btn.disabled = false;
      }}
    }}

    async function runReportAutoFix() {{
      const btn = document.getElementById("btnAutoFix");
      const msg = document.getElementById("fixStatusMsg");
      if (btn) btn.disabled = true;
      msg.style.color = "#2c4645";
      msg.textContent = "⚡ 正在自动修改原理图并重新校验全部 20 项防炸板规则，请稍候...";
      try {{
        const res = await fetch("/api/fix", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify({{ project_path: CURRENT_PROJECT, prefer_live_cli: true }}),
        }});
        const d = await res.json();
        if (!res.ok) {{
          msg.style.color = "#c93b32";
          msg.textContent = "自动修复失败：" + (d.detail || "未知错误");
          if (btn) btn.disabled = false;
          return;
        }}
        const fixedDir = d.eco?.output_project_dir || CURRENT_PROJECT;
        if (d.recheck && d.recheck.passed) {{
          msg.style.color = "#1f7f5c";
          msg.textContent = "✅ 原理图已自动修好（致命冲突已全部归零）！正在跳转到修复后的绿色通过报告...";
          setTimeout(() => {{
            window.location.href = "/api/report/html?project_path=" + encodeURIComponent(fixedDir);
          }}, 650);
        }} else {{
          msg.style.color = "#b7791f";
          msg.textContent = "已完成部分自动修复，剩余项目请返回工作台查看。";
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
        headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{ project_path: CURRENT_PROJECT }}),
      }});
      if (!res.ok) {{ alert("请先修复原理图后再下载固件"); return; }}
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
        headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{ project_path: CURRENT_PROJECT }}),
      }});
      if (!res.ok) {{ alert("当前不是可导出的 .eprj3 目录"); return; }}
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
