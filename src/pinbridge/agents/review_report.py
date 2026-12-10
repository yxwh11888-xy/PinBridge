from __future__ import annotations

import html
from datetime import datetime
from pathlib import Path
from typing import Any

from pinbridge.core.models import CheckReport, SemanticNetlistIR


def _load_logo_svg() -> str:
    logo_path = Path(__file__).resolve().parents[1] / "studio" / "favicon.svg"
    if logo_path.is_file():
        return logo_path.read_text(encoding="utf-8")
    return ""


def generate_pre_tapeout_html_report(
    ir: SemanticNetlistIR,
    check: CheckReport,
    smoke_checklist: list[dict[str, Any]] | None = None,
) -> str:
    """Generate a self-contained, zero-CDN, print-ready (A4 PDF) pre-tapeout hardware-software review report."""
    esc = html.escape
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    logo_svg = _load_logo_svg()
    sz_str = f"{ir.pcb_board_size_mm[0]} × {ir.pcb_board_size_mm[1]} mm" if ir.pcb_board_size_mm else "未检出 PCB 尺寸"
    pwr = check.power_health or {}
    decap_caps = pwr.get("decoupling_caps", [])
    decap_text = (
        f"检出 {len(decap_caps)} 颗旁路/去耦电容（{', '.join(c['designator'] for c in decap_caps[:8])}"
        + (" 等" if len(decap_caps) > 8 else "")
        + "）"
        if decap_caps
        else "未检出标准旁路电容（如为精简模块板请确认模块内置去耦）"
    )

    stamp_cls = "stamp-pass" if check.passed else "stamp-fail"
    stamp_title = "PASS · 允许打样与首板验证" if check.passed else f"BLOCKED · 拦截 {check.critical_count} 项致命冲突"

    # Rules rows
    if not check.conflicts:
        rules_html = """
        <div class="banner-ok">
          <strong>全部 20 项确定性电气/通电/烧录与器件降额硬约束校验通过（0 致命冲突 / 0 提醒）</strong>
          <span>已覆盖：芯片保留脚、Strapping 启动脚、I2C 上拉与地址冲突、5V 电平耐压、供电轨短路与去耦、Type-C CC 5.1kΩ、复位电路、CH340 收发与 V3 引脚、USB D+/D- 差分极性、LDO 过压/电流裕量、LED 限流、BOOT0 悬空与电容耐压降额。</span>
        </div>"""
    else:
        rows = []
        for c in check.conflicts:
            sev_cls = "sev-crit" if c.severity == "CRITICAL" else "sev-warn"
            eco_txt = esc(c.suggested_eco.rationale) if c.suggested_eco else "人工复核确认"
            rows.append(
                f"<tr>"
                f"<td><span class='badge {sev_cls}'>{esc(c.severity)}</span></td>"
                f"<td class='mono'>{esc(c.code)}</td>"
                f"<td class='mono'>{esc(c.mcu_pin or c.designator)}</td>"
                f"<td><strong>{esc(c.title)}</strong><div class='sub'>{esc(c.detail)}</div></td>"
                f"<td>{eco_txt}</td>"
                f"</tr>"
            )
        rules_html = f"""
        <table>
          <thead><tr><th>级别</th><th>规则码</th><th>引脚/位号</th><th>问题描述</th><th>建议 ECO / 处理方式</th></tr></thead>
          <tbody>{''.join(rows)}</tbody>
        </table>"""

    # Peripherals table
    periph_rows = []
    for p in ir.peripherals:
        pin_map = ", ".join(f"{s} → {m}" for s, m in p.signal_to_mcu_pin.items())
        periph_rows.append(
            f"<tr>"
            f"<td class='mono'><strong>{esc(p.designator)}</strong></td>"
            f"<td>{esc(p.device_name)}</td>"
            f"<td><span class='bus-pill'>{esc(p.bus_type)}</span></td>"
            f"<td class='mono'>{esc(p.i2c_address or '—')}</td>"
            f"<td class='mono'>{esc(pin_map)}</td>"
            f"</tr>"
        )
    periph_html = (
        f"<table><thead><tr><th>位号</th><th>外设器件</th><th>总线</th><th>I2C 地址</th><th>主控引脚映射</th></tr></thead>"
        f"<tbody>{''.join(periph_rows)}</tbody></table>"
        if periph_rows
        else "<p class='muted'>当前工程未识别出独立外设总线。</p>"
    )

    # Test points & key PCB coordinates
    tp_rows = []
    for tp in ir.test_points:
        tp_rows.append(
            f"<tr><td class='mono'><strong>{esc(tp.get('designator', ''))}</strong></td>"
            f"<td class='mono'>{esc(tp.get('net', '—'))}</td>"
            f"<td class='mono'>({tp.get('x_mm', 0)}, {tp.get('y_mm', 0)}) mm</td>"
            f"<td>{esc(tp.get('layer', 'Top'))}</td></tr>"
        )
    if not tp_rows:
        # Show key placed IC coordinates when no dedicated TP pads exist
        for comp in [c for c in ir.components if c.role in ("mcu", "peripheral") and c.pcb_x_mm is not None][:12]:
            tp_rows.append(
                f"<tr><td class='mono'><strong>{esc(comp.designator)}</strong></td>"
                f"<td>{esc(comp.device_name)}</td>"
                f"<td class='mono'>({comp.pcb_x_mm}, {comp.pcb_y_mm}) mm</td>"
                f"<td>{esc(comp.pcb_layer or 'Top')}</td></tr>"
            )
    pcb_html = (
        f"<table><thead><tr><th>位号/测试点</th><th>网络 / 器件</th><th>PCB 物理坐标</th><th>所在层</th></tr></thead>"
        f"<tbody>{''.join(tp_rows)}</tbody></table>"
        if tp_rows
        else "<p class='muted'>无 PCB 坐标数据。</p>"
    )

    # Smoke bring-up checklist
    default_steps = smoke_checklist or [
        {"step": 1, "stage": "断电蜂鸣", "check": "万用表二极管/通断档测 3V3 与 GND 阻值，确认无短路", "location": "主供电 3V3 / GND"},
        {"step": 2, "stage": "限流上电", "check": "直流电源设 5V / 200mA 限流上电，测量 3V3 轨稳定在 3.25V–3.35V", "location": f"主控 {ir.mcu_designator or 'U1'} 供电脚"},
        {"step": 3, "stage": "烧录自检", "check": "烧录 PinBridge 生成的 smoke_test.cpp，核对串口 I2C/SPI/外设扫描全通过", "location": "USB / UART0 调试口"},
    ]
    chk_rows = "".join(
        f"<tr><td style='width:48px;text-align:center;'>☐</td><td class='mono' style='width:52px;'>#{item.get('step')}</td>"
        f"<td style='white-space:nowrap;'>{esc(str(item.get('stage', '')))}</td><td>{esc(str(item.get('check', '')).replace('`', ''))}</td>"
        f"<td class='mono'>{esc(str(item.get('location', '')).replace('`', ''))}</td></tr>"
        for item in default_steps
    )

    fh = check.flash_health or {}
    fh_channels = " · ".join(fh.get("channels") or []) or "模块最小系统（请确认板边预留烧录焊盘）"
    cc_map = {"ok": "正常（已检出 5.1kΩ 对地下拉）", "missing_5k1": "异常：缺失 5.1kΩ 下拉（C-to-C 线无供电！）", "shared_cc_warn": "警告：CC1/CC2 共用电阻", "na": "未检出 Type-C 接口"}
    rst_map = {"ok": "正常（已检出上拉/RC 复位电路）", "shorted_gnd": "致命异常：复位脚直连 GND 锁死！", "missing_rc": "提示：建议补 10kΩ 上拉 + 0.1uF RC 延时", "direct_vdd": "直连供电轨", "na": "未引出独立复位脚"}
    flash_box_html = f"""
    <div class="pwr-box" style="margin-top:10px;">
      <div><strong>烧录与调试通道：</strong>{esc(fh_channels)}</div>
      <div style="margin-top:4px;"><strong>Type-C CC 供电体检：</strong>{esc(cc_map.get(fh.get('usbc_cc_status', 'na'), '—'))} &nbsp;|&nbsp; <strong>复位电路：</strong>{esc(rst_map.get(fh.get('reset_circuit_status', 'na'), '—'))}</div>
      <div style="margin-top:4px;"><strong>推荐烧录工具与命令：</strong><span class="mono">{esc(fh.get('recommended_cmd') or 'pio run -t upload')}</span></div>
    </div>"""

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>PinBridge 打样前软硬评审报告 — {esc(ir.project_name)}</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: "PingFang SC", "Inter", "Microsoft YaHei", -apple-system, sans-serif;
      color: #1f3332;
      background: #f2f5f4;
      font-size: 12.5px;
      line-height: 1.55;
      padding: 24px;
    }}
    .mono {{ font-family: "JetBrains Mono", Consolas, ui-monospace, monospace; }}
    .toolbar {{
      max-width: 960px;
      margin: 0 auto 14px;
      display: flex;
      justify-content: space-between;
      align-items: center;
    }}
    .print-btn {{
      background: #2c4645;
      color: #ffffff;
      border: none;
      padding: 9px 18px;
      border-radius: 99px;
      font-weight: 600;
      cursor: pointer;
      font-size: 12.5px;
    }}
    .print-btn:hover {{ background: #213736; }}
    .sheet {{
      max-width: 960px;
      margin: 0 auto;
      background: #ffffff;
      border-radius: 18px;
      padding: 32px 36px;
      box-shadow: 0 12px 36px rgba(24, 48, 47, 0.08);
    }}
    .head {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding-bottom: 18px;
      border-bottom: 2px solid #2c4645;
      margin-bottom: 20px;
      gap: 16px;
    }}
    .brand {{ display: flex; align-items: center; gap: 12px; }}
    .brand svg {{ width: 44px; height: 44px; flex-shrink: 0; }}
    .brand h1 {{ font-size: 19px; font-weight: 800; color: #1f3332; }}
    .brand p {{ font-size: 11.5px; color: #5d7270; margin-top: 2px; }}
    .stamp {{
      padding: 8px 16px;
      border-radius: 12px;
      font-weight: 800;
      font-size: 12.5px;
      letter-spacing: 0.3px;
      border: 2px solid;
      white-space: nowrap;
    }}
    .stamp-pass {{ background: #e6f5ee; color: #1f7f5c; border-color: #1f7f5c; }}
    .stamp-fail {{ background: #fdeceb; color: #c93b32; border-color: #c93b32; }}
    .meta-grid {{
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 10px;
      margin-bottom: 22px;
    }}
    .meta-box {{
      background: #f6f8f7;
      border: 1px solid rgba(44, 70, 69, 0.1);
      border-radius: 10px;
      padding: 10px 12px;
    }}
    .meta-lbl {{ font-size: 10.5px; color: #5d7270; font-weight: 600; }}
    .meta-val {{ font-size: 13.5px; font-weight: 700; margin-top: 2px; color: #1f3332; }}
    h2 {{
      font-size: 14px;
      font-weight: 800;
      color: #2c4645;
      margin: 20px 0 10px;
      padding-left: 10px;
      border-left: 3.5px solid #c9972e;
    }}
    table {{ width: 100%; border-collapse: collapse; margin-bottom: 10px; font-size: 12px; }}
    th {{
      text-align: left;
      background: #f4f7f6;
      color: #4b615f;
      font-weight: 700;
      padding: 8px 10px;
      border-bottom: 1.5px solid rgba(44, 70, 69, 0.16);
      white-space: nowrap;
    }}
    td {{ padding: 8px 10px; border-bottom: 1px solid rgba(44, 70, 69, 0.09); vertical-align: top; }}
    .sub {{ font-size: 11px; color: #5d7270; margin-top: 2px; }}
    .badge {{
      display: inline-block;
      padding: 2px 7px;
      border-radius: 99px;
      font-size: 10px;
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
      padding: 12px 14px;
      color: #186448;
      display: flex;
      flex-direction: column;
      gap: 4px;
    }}
    .pwr-box {{
      background: #f6f8f7;
      border-radius: 12px;
      padding: 12px 14px;
      font-size: 12px;
    }}
    .muted {{ color: #64748b; font-size: 12px; }}
    .signoff {{
      margin-top: 24px;
      padding-top: 16px;
      border-top: 1px dashed rgba(44, 70, 69, 0.24);
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 16px;
      font-size: 12px;
      color: #5d7270;
    }}
    .sign-line {{ border-bottom: 1px solid #94a3b8; height: 26px; margin-top: 6px; }}
    @media print {{
      body {{ background: #ffffff; padding: 0; }}
      .toolbar {{ display: none; }}
      .sheet {{ box-shadow: none; padding: 0; max-width: 100%; border-radius: 0; }}
    }}
  </style>
</head>
<body>
  <div class="toolbar">
    <span style="color:#5d7270;font-size:12px;">PinBridge 打样前工程签核文档 · 离线独立 HTML（支持直接另存为 A4 PDF）</span>
    <button class="print-btn" onclick="window.print()">打印 / 另存为 PDF</button>
  </div>
  <article class="sheet">
    <header class="head">
      <div class="brand">
        {logo_svg}
        <div>
          <h1>PinBridge 打样前软硬协同评审报告</h1>
          <p>工程：{esc(ir.project_name)} · 生成时间：{now_str}</p>
        </div>
      </div>
      <div class="stamp {stamp_cls}">{esc(stamp_title)}</div>
    </header>

    <section class="meta-grid">
      <div class="meta-box"><div class="meta-lbl">主控芯片 (MCU)</div><div class="meta-val mono">{esc(ir.mcu_chip or '未识别')} ({esc(ir.mcu_designator or 'U1')})</div></div>
      <div class="meta-box"><div class="meta-lbl">PCB 板框尺寸</div><div class="meta-val mono">{esc(sz_str)}</div></div>
      <div class="meta-box"><div class="meta-lbl">网表规模</div><div class="meta-val">{len(ir.components)} 器件 · {len(ir.nets)} 网络 · {len(ir.peripherals)} 总线</div></div>
      <div class="meta-box"><div class="meta-lbl">检查结论</div><div class="meta-val">{check.critical_count} 致命 · {check.warning_count} 提醒</div></div>
    </section>

    <h2>1. 电气硬约束与冲突审计结果</h2>
    {rules_html}

    <h2>2. 电源轨、去耦电容与通电/烧录通道健康度</h2>
    <div class="pwr-box">
      <div><strong>识别供电轨：</strong><span class="mono">{esc(', '.join(ir.power_rails[:12]) or '—')}</span></div>
      <div style="margin-top:4px;"><strong>去耦电容体检：</strong>{esc(decap_text)}</div>
    </div>
    {flash_box_html}

    <h2>3. 外设总线与主控引脚映射真值表</h2>
    {periph_html}

    <h2>4. PCB 测试点与关键器件物理坐标</h2>
    {pcb_html}

    <h2>5. 首板上电冒烟核对清单（Bring-Up Sign-Off）</h2>
    <table>
      <thead><tr><th>核对</th><th>步骤</th><th>阶段</th><th>操作检查项</th><th>PCB 物理定位</th></tr></thead>
      <tbody>{chk_rows}</tbody>
    </table>

    <footer class="signoff">
      <div>硬件工程师签核：<div class="sign-line"></div></div>
      <div>固件工程师签核：<div class="sign-line"></div></div>
      <div>打样放行日期：<div class="sign-line"></div></div>
    </footer>
  </article>
</body>
</html>
"""
