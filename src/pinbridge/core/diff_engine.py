from __future__ import annotations

import re
from typing import Any

from pinbridge.core.chips import ChipRegistry
from pinbridge.core.models import DiffChange, SemanticNetlistIR, SyncDiffReport


def diff_projects(base_ir: SemanticNetlistIR, new_ir: SemanticNetlistIR) -> SyncDiffReport:
    """Compare two .eprj3 revisions and identify exact pin/peripheral/MCU changes."""
    changes: list[DiffChange] = []

    if base_ir.mcu_chip != new_ir.mcu_chip:
        changes.append(
            DiffChange(
                change_type="mcu_changed",
                target=new_ir.mcu_designator or "U1",
                before=base_ir.mcu_chip,
                after=new_ir.mcu_chip,
                impact_files=["platformio.ini", "include/board_pins.h", "src/bsp_init.cpp", "src/smoke_test.cpp"],
                detail=f"主控芯片已从 {base_ir.mcu_chip} 迁移至 {new_ir.mcu_chip}，需重新计算引脚复用、时钟与编译平台配置。",
            )
        )

    base_periphs = {p.designator: p for p in base_ir.peripherals}
    new_periphs = {p.designator: p for p in new_ir.peripherals}

    for desig, np in new_periphs.items():
        if desig not in base_periphs:
            changes.append(
                DiffChange(
                    change_type="peripheral_added",
                    target=f"{desig} ({np.device_name})",
                    before=None,
                    after=f"{np.bus_type}: {np.signal_to_mcu_pin}",
                    impact_files=["include/board_pins.h", "src/bsp_init.cpp", "src/smoke_test.cpp"],
                    detail=f"新增 {np.bus_type} 外设 {desig}({np.device_name})，已自动补全引脚宏与自检项。",
                )
            )
        else:
            bp = base_periphs[desig]
            all_sigs = sorted(set(bp.signal_to_mcu_pin.keys()) | set(np.signal_to_mcu_pin.keys()))
            for sig in all_sigs:
                old_pin = bp.signal_to_mcu_pin.get(sig)
                new_pin = np.signal_to_mcu_pin.get(sig)
                if old_pin != new_pin:
                    detail_msg = (
                        f"外设 {desig} 信号 {sig} 已断开（原接 {old_pin}），请同步清理固件引用。"
                        if new_pin is None
                        else (
                            f"外设 {desig} 新增信号 {sig} 接入 {new_pin}，增量补全引脚宏。"
                            if old_pin is None
                            else f"外设 {desig} 信号 {sig} 引脚由 {old_pin} 挪动至 {new_pin}，仅增量更新引脚映射与初始化代码。"
                        )
                    )
                    changes.append(
                        DiffChange(
                            change_type="pin_remapped",
                            target=f"{desig}.{sig}",
                            before=old_pin,
                            after=new_pin,
                            impact_files=["include/board_pins.h", "src/bsp_init.cpp"],
                            detail=detail_msg,
                        )
                    )

    for desig, bp in base_periphs.items():
        if desig not in new_periphs:
            changes.append(
                DiffChange(
                    change_type="peripheral_removed",
                    target=f"{desig} ({bp.device_name})",
                    before=f"{bp.bus_type}: {bp.signal_to_mcu_pin}",
                    after=None,
                    impact_files=["include/board_pins.h", "src/bsp_init.cpp", "src/smoke_test.cpp"],
                    detail=f"原外设 {desig}({bp.device_name}) 已移除，同步清理无用引脚定义。",
                )
            )

    return SyncDiffReport(
        base_project=base_ir.project_name,
        new_project=new_ir.project_name,
        mcu_before=base_ir.mcu_chip,
        mcu_after=new_ir.mcu_chip,
        changes=changes,
        preserved_user_files=["src/user_app.cpp (整文件零覆盖，含标记区内外用户代码)"],
        updated_files=sorted({f for c in changes for f in c.impact_files}),
    )


def plan_cross_mcu_migration(
    source_ir: SemanticNetlistIR,
    target_chip_name: str,
    registry: ChipRegistry | None = None,
) -> tuple[SemanticNetlistIR, SyncDiffReport]:
    """Deterministically remap all peripherals from source MCU to a target MCU family.

    For I2C/SPI/UART the allocator is role-aware and bus-instance-aware: SCL/SDA, SCLK/MOSI/MISO and
    TX/RX must come from the same target peripheral instance (using chip JSON ``bus_roles`` metadata).
    Source pins that are already valid for the same target role are preserved when possible. CS/NSS
    chip-select and control signals are treated as flexible safe GPIO outputs (never forced onto
    dedicated SPI pins). When no compatible role-matched assignment exists, migration fails cleanly
    instead of silently scrambling roles or falling back to plain GPIO.
    """
    reg = registry or ChipRegistry()
    target_chip = reg.resolve(target_chip_name)
    if not target_chip:
        raise ValueError(f"目标芯片 `{target_chip_name}` 未在 chips/ 约束库中定义")

    migrated = source_ir.model_copy(deep=True)
    migrated.project_name = f"{source_ir.project_name}_migrated_{target_chip['chip_id'].lower().replace('-', '')}"
    migrated.mcu_chip = target_chip["chip_id"]

    used_pins: set[str] = set()
    target_pins: dict[str, dict[str, Any]] = target_chip.get("pins", {})
    role_map: dict[str, Any] = target_chip.get("bus_roles") or {}

    _ROLE_SIGNAL_ALIASES = {
        "SCL": "SCL",
        "SDA": "SDA",
        "SCLK": "SCLK",
        "SCK": "SCLK",
        "MOSI": "MOSI",
        "MISO": "MISO",
        "TX": "TX",
        "TXD": "TX",
        "RX": "RX",
        "RXD": "RX",
    }
    _ROLE_BUS_ALLOWED: dict[str, set[str]] = {
        "I2C": {"SCL", "SDA"},
        "SPI": {"SCLK", "MOSI", "MISO"},
        "UART": {"TX", "RX"},
    }
    _FLEX_SIGNAL_NAMES = {"CS", "NSS", "SS", "CSN", "EN", "IRQ", "INT", "INTN", "RST", "RESET", "DC", "D/C"}
    _FORBIDDEN_FUNCS = {"USB_DN", "USB_DP", "UART0_TX", "UART0_RX", "SWDIO", "SWCLK"}
    _FALLBACK_STRICT_FUNCS: dict[str, set[str]] = {"I2S": {"I2S"}, "ADC": {"ADC"}}
    _FLEX_PREF_ORDER: dict[str, list[set[str]]] = {
        "PWM": [{"PWM"}, {"GPIO"}],
        "WS2812": [{"WS2812"}, {"PWM"}, {"GPIO"}],
        "GPIO": [{"GPIO"}],
    }
    _RESTRICTED_NOTE_RE = re.compile(
        r"(禁止|上限|仅\s*\d|后备|backup|limited|max\s*\d+\s*mA|\b\d+\s*mA\b)",
        re.IGNORECASE,
    )

    def _pin_spec(pname: str) -> dict[str, Any] | None:
        spec = target_pins.get(pname)
        return spec if isinstance(spec, dict) else None

    def _funcs(pname: str) -> set[str]:
        spec = _pin_spec(pname) or {}
        return {str(f).upper() for f in spec.get("functions", [])}

    def _is_io_safe(pname: str) -> bool:
        spec = _pin_spec(pname)
        if not spec:
            return False
        return spec.get("direction") == "io" and not spec.get("strapping")

    def _is_restricted_note(pname: str) -> bool:
        spec = _pin_spec(pname) or {}
        return bool(_RESTRICTED_NOTE_RE.search(str(spec.get("notes") or "")))

    def _can_use_new(pname: str) -> bool:
        if pname in used_pins or not _is_io_safe(pname):
            return False
        if _funcs(pname) & _FORBIDDEN_FUNCS:
            return False
        return not _is_restricted_note(pname)

    def _func_matches(pname: str, required: set[str]) -> bool:
        funcs = _funcs(pname)
        if required == {"ADC"}:
            return any(f.startswith("ADC") for f in funcs)
        return bool(funcs & required)

    def _role_instances(bus_type: str) -> dict[str, dict[str, list[str]]]:
        raw = role_map.get(bus_type) if isinstance(role_map, dict) else None
        out: dict[str, dict[str, list[str]]] = {}
        if not isinstance(raw, dict):
            return out
        for inst, roles in raw.items():
            if not isinstance(roles, dict):
                continue
            norm_roles: dict[str, list[str]] = {}
            for role, pins in roles.items():
                if isinstance(pins, list):
                    norm_roles[str(role).upper()] = [str(p) for p in pins]
            if norm_roles:
                out[str(inst)] = norm_roles
        return out

    def _classify_signal(bus_type: str, sig: str) -> tuple[str, str]:
        su = sig.strip().upper()
        if bus_type in _ROLE_BUS_ALLOWED:
            if su in _FLEX_SIGNAL_NAMES or su.startswith(("CS", "NSS")):
                return "flex", ""
            alias = _ROLE_SIGNAL_ALIASES.get(su)
            if alias and alias in _ROLE_BUS_ALLOWED[bus_type]:
                return "role", alias
            return "unknown", su
        return "other", su

    net_to_new_pin: dict[str, str] = {}
    assigned: dict[tuple[str, str], str] = {}
    used_instances: set[tuple[str, str]] = set()

    def _assign(pb: Any, sig: str, pname: str) -> None:
        assigned[(pb.designator, sig)] = pname
        used_pins.add(pname)
        net_name = pb.signal_to_net.get(sig, "")
        if net_name:
            net_to_new_pin[net_name] = pname

    # Pass 0: strict non-role buses (I2S / ADC) allocate their real alternate-function pins first,
    # so scarce ADC pins are never consumed by flexible GPIO/PWM or role-bus allocation.
    for pb in migrated.peripherals:
        bt = str(pb.bus_type).upper()
        required = _FALLBACK_STRICT_FUNCS.get(bt)
        if not required:
            continue
        for sig in pb.signal_to_mcu_pin:
            net = pb.signal_to_net.get(sig, "")
            if net and net in net_to_new_pin:
                assigned[(pb.designator, sig)] = net_to_new_pin[net]
                continue
            src_pin = pb.signal_to_mcu_pin.get(sig)
            chosen = None
            if (
                src_pin
                and src_pin not in used_pins
                and _is_io_safe(src_pin)
                and not _is_restricted_note(src_pin)
                and _func_matches(src_pin, required)
            ):
                chosen = src_pin
            if chosen is None:
                for pname in target_pins:
                    if not _can_use_new(pname):
                        continue
                    if _func_matches(pname, required):
                        chosen = pname
                        break
            if chosen is None:
                raise ValueError(
                    f"目标芯片 {target_chip['chip_id']} 的 PinBridge 约束库中没有可用的 {bt} 复用引脚承载外设 "
                    f"{pb.designator}.{sig}（需要功能 {sorted(required)}，且不能是 Strapping/保留/调试/受限脚）；"
                    "已拒绝退回普通 GPIO，请更换目标芯片或手工指定引脚。"
                )
            _assign(pb, sig, chosen)

    # Pass 1: role-managed I2C / SPI / UART signals, strictly same-instance + exact signal role.
    for pb in migrated.peripherals:
        bt = str(pb.bus_type).upper()
        if bt not in _ROLE_BUS_ALLOWED:
            continue
        role_sigs: list[tuple[str, str]] = []
        for sig in pb.signal_to_mcu_pin:
            kind, role = _classify_signal(bt, sig)
            if kind == "role":
                role_sigs.append((sig, role))
            elif kind == "unknown":
                raise ValueError(
                    f"外设 {pb.designator} ({pb.bus_type}) 的信号 `{sig}` 没有受支持的 {bt} 角色映射；"
                    "PinBridge 约束库无法保证同实例角色配对，已拒绝盲配。"
                )
        if not role_sigs:
            continue
        instances = _role_instances(bt)
        if not instances:
            raise ValueError(
                f"目标芯片 {target_chip['chip_id']} 的 PinBridge 约束库未提供 {bt} 的 bus_roles 角色映射，"
                f"无法保证外设 {pb.designator} 的同实例角色配对（需要 {', '.join(r for _, r in role_sigs)}）；"
                "已拒绝盲配，请补充芯片 JSON 的 bus_roles 或手工指定引脚。"
            )

        reused_pins: dict[str, str] = {}
        for sig, _role in role_sigs:
            net = pb.signal_to_net.get(sig, "")
            if net and net in net_to_new_pin:
                reused_pins[sig] = net_to_new_pin[net]

        candidate_instances: list[str] = []
        if reused_pins:
            for inst, roles in instances.items():
                if all(
                    reused_pins[sig] in roles.get(role, [])
                    for sig, role in role_sigs
                    if sig in reused_pins
                ):
                    candidate_instances.append(inst)
            if not candidate_instances:
                raise ValueError(
                    f"外设 {pb.designator} ({pb.bus_type}) 的共享网络已映射到 {reused_pins}，但目标芯片 "
                    f"{target_chip['chip_id']} 的 {bt} bus_roles 中不存在同时匹配这些角色/实例的配对；已拒绝错位迁移。"
                )
        else:
            scored: list[tuple[int, int, str]] = []
            for inst_idx, (inst, roles) in enumerate(instances.items()):
                if (bt, inst) in used_instances:
                    continue
                possible = True
                preserve_score = 0
                for sig, role in role_sigs:
                    pin_choices = roles.get(role, [])
                    if not pin_choices:
                        possible = False
                        break
                    src_pin = pb.signal_to_mcu_pin.get(sig)
                    if (
                        src_pin
                        and src_pin in pin_choices
                        and src_pin not in used_pins
                        and _is_io_safe(src_pin)
                        and not _is_restricted_note(src_pin)
                    ):
                        preserve_score += 1
                        continue
                    if not any(_can_use_new(p) for p in pin_choices):
                        possible = False
                        break
                if possible:
                    scored.append((-preserve_score, inst_idx, inst))
            if not scored:
                raise ValueError(
                    f"目标芯片 {target_chip['chip_id']} 的 PinBridge 约束库中没有可用的 {bt} 同实例角色配对"
                    f"（外设 {pb.designator} 需要角色 {[r for _, r in role_sigs]}，且不能是 Strapping/保留/受限/已占用脚）；"
                    "已拒绝角色错位或退回普通 GPIO。"
                )
            scored.sort()
            candidate_instances = [scored[0][2]]

        inst = candidate_instances[0]
        roles = instances[inst]
        for sig, role in role_sigs:
            if sig in reused_pins:
                assigned[(pb.designator, sig)] = reused_pins[sig]
                continue
            pin_choices = roles.get(role, [])
            src_pin = pb.signal_to_mcu_pin.get(sig)
            chosen: str | None = None
            if (
                src_pin
                and src_pin in pin_choices
                and src_pin not in used_pins
                and _is_io_safe(src_pin)
                and not _is_restricted_note(src_pin)
            ):
                chosen = src_pin
            if chosen is None:
                for pname in pin_choices:
                    if _can_use_new(pname):
                        chosen = pname
                        break
            if chosen is None:
                raise ValueError(
                    f"目标芯片 {target_chip['chip_id']} 的 {bt} 实例 {inst} 缺少可用的 {role} 角色引脚承载外设 "
                    f"{pb.designator}.{sig}；已拒绝角色错位或退回普通 GPIO。"
                )
            _assign(pb, sig, chosen)
        used_instances.add((bt, inst))

    # Pass 3: flexible control/GPIO/PWM/WS2812 signals. CS can be any safe GPIO output.
    for pb in migrated.peripherals:
        bt = str(pb.bus_type).upper()
        for sig in pb.signal_to_mcu_pin:
            if (pb.designator, sig) in assigned:
                continue
            net = pb.signal_to_net.get(sig, "")
            if net and net in net_to_new_pin:
                assigned[(pb.designator, sig)] = net_to_new_pin[net]
                continue
            if bt in _ROLE_BUS_ALLOWED:
                prefs = [{"GPIO"}]
            else:
                prefs = _FLEX_PREF_ORDER.get(bt, [{"GPIO"}])
            src_pin = pb.signal_to_mcu_pin.get(sig)
            chosen = None
            if src_pin and _can_use_new(src_pin):
                src_funcs = _funcs(src_pin)
                if any(src_funcs & req for req in prefs):
                    chosen = src_pin
            if chosen is None:
                for req in prefs:
                    for pname in target_pins:
                        if not _can_use_new(pname):
                            continue
                        if _funcs(pname) & req:
                            chosen = pname
                            break
                    if chosen is not None:
                        break
            if chosen is None:
                raise ValueError(
                    f"目标芯片 {target_chip['chip_id']} 的 PinBridge 约束库中没有可用的安全 GPIO/PWM 引脚承载外设 "
                    f"{pb.designator}.{sig}（{pb.bus_type}）；已拒绝写入不安全/受限/Strapping 引脚。"
                )
            _assign(pb, sig, chosen)

    for pb in migrated.peripherals:
        pb.signal_to_mcu_pin = {sig: assigned[(pb.designator, sig)] for sig in pb.signal_to_mcu_pin}

    # Also update MCU component pins map AND rebuild migrated.nets so IR stays 100% self-consistent
    from pinbridge.core.models import PinConnection

    for c in migrated.components:
        if c.designator == migrated.mcu_designator:
            c.device_name = target_chip["chip_id"]
            new_c_pins = {"3V3": "3V3", "GND": "GND"}
            for pb in migrated.peripherals:
                for sig, mpin in pb.signal_to_mcu_pin.items():
                    new_c_pins[mpin] = pb.signal_to_net.get(sig, f"{pb.designator}_{sig}")
            c.pins = new_c_pins

    rebuilt_nets: dict[str, list[PinConnection]] = {}
    for c in migrated.components:
        for idx, (pname, nname) in enumerate(c.pins.items(), start=1):
            if not nname:
                continue
            rebuilt_nets.setdefault(nname, []).append(
                PinConnection(
                    designator=c.designator,
                    device_name=c.device_name,
                    pin_num=str(idx),
                    pin_name=pname,
                    net_name=nname,
                )
            )
    migrated.nets = rebuilt_nets

    diff_rep = diff_projects(source_ir, migrated)
    return migrated, diff_rep
