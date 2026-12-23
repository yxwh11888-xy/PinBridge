from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from pinbridge.core.chips import ChipRegistry, resolve_pin_name, resolve_pin_spec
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

    - I2C/SPI/UART allocation is role-aware AND same-instance aware using chip JSON ``bus_roles``
      plus atomic ``bus_remap_variants`` (e.g. STM32F103 I2C1 PB6/PB7 OR PB8/PB9, never PB6/PB9).
    - ``shared_peripheral_blocks`` prevents assigning mutually-exclusive peripherals (e.g. nRF
      TWIM0 + SPIM0) as distinct active buses.
    - External UART device TXD/TX pins map to MCU RX and RXD/RX pins map to MCU TX (full-duplex
      crossover endpoint semantics).
    - CS/NSS and control signals are flexible safe GPIO outputs; weak/current-limited pins
      (PC13 3 mA backup domain) are never selected, even when preserving source pins.
    - Non-peripheral MCU power/boot/reset evidence is preserved (including fault rail nets),
      unmapped dedicated pins are marked explicitly, and MCU nets use real target package pin
      numbers from chip JSON ``pin_num``.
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
    target_board = str((target_chip.get("platformio") or {}).get("board") or "")
    role_map: dict[str, Any] = target_chip.get("bus_roles") or {}
    remap_variants_map: dict[str, Any] = target_chip.get("bus_remap_variants") or {}
    shared_blocks: dict[str, str] = target_chip.get("shared_peripheral_blocks") or {}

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
        r"(禁止|上限|仅\s*\d|后备|弱电流|backup|limited|max\s*\d+\s*mA|\b\d+\s*mA\b)",
        re.IGNORECASE,
    )
    _RESET_TOKENS = {"EN", "CHIP_PU", "NRST", "RESET", "RST", "NRESET", "RUN", "MCU_RST"}
    _POWER_GND_NAMES = {"GND", "VSS", "PGND", "AGND", "EP", "PAD"}

    def _pin_spec(pname: str) -> dict[str, Any] | None:
        return resolve_pin_spec(target_chip, pname)

    def _canon_target_pin(pname: str) -> str:
        return resolve_pin_name(target_chip, pname) or pname

    def _funcs(pname: str) -> set[str]:
        spec = _pin_spec(pname) or {}
        return {str(f).upper() for f in spec.get("functions", [])}

    def _is_io_safe(pname: str, allow_input_only: bool = False) -> bool:
        spec = _pin_spec(pname)
        if not spec:
            return False
        if spec.get("strapping"):
            return False
        direction = spec.get("direction")
        if direction == "io":
            return True
        return allow_input_only and direction == "input_only"

    def _is_restricted_note(pname: str) -> bool:
        spec = _pin_spec(pname) or {}
        return bool(_RESTRICTED_NOTE_RE.search(str(spec.get("notes") or "")))

    def _is_weak_current_pin(pname: str) -> bool:
        spec = _pin_spec(pname) or {}
        max_ma = spec.get("max_ma")
        if isinstance(max_ma, (int, float)) and not isinstance(max_ma, bool) and max_ma <= 5:
            return True
        return _is_restricted_note(pname)

    def _is_board_reserved(pname: str) -> bool:
        spec = _pin_spec(pname) or {}
        reserved = spec.get("board_reserved") or []
        return bool(target_board and isinstance(reserved, list) and target_board in reserved)

    def _is_new_pin_ok(pname: str, allow_input_only: bool = False) -> bool:
        if not _is_io_safe(pname, allow_input_only=allow_input_only):
            return False
        if _funcs(pname) & _FORBIDDEN_FUNCS:
            return False
        if _is_weak_current_pin(pname):
            return False
        return not _is_board_reserved(pname)

    def _can_use_new(pname: str, allow_input_only: bool = False) -> bool:
        return pname not in used_pins and _is_new_pin_ok(pname, allow_input_only=allow_input_only)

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

    def _remap_variants(bus_type: str, inst: str) -> list[dict[str, str]]:
        raw = remap_variants_map.get(bus_type) if isinstance(remap_variants_map, dict) else None
        if not isinstance(raw, dict):
            return []
        inst_variants = raw.get(inst)
        if not isinstance(inst_variants, list):
            return []
        out: list[dict[str, str]] = []
        for variant in inst_variants:
            if isinstance(variant, dict):
                out.append({str(role).upper(): str(pin) for role, pin in variant.items()})
        return out

    def _classify_signal(bus_type: str, sig: str) -> tuple[str, str]:
        su = sig.strip().upper()
        if bus_type in _ROLE_BUS_ALLOWED:
            if su in _FLEX_SIGNAL_NAMES or su.startswith(("CS", "NSS")):
                return "flex", ""
            alias = _ROLE_SIGNAL_ALIASES.get(su)
            if alias and alias in _ROLE_BUS_ALLOWED[bus_type]:
                if bus_type == "UART":
                    # Peripheral pin names are device-side endpoints: device TXD/TX -> MCU RX,
                    # device RXD/RX -> MCU TX (full-duplex crossover).
                    return "role", ("RX" if alias == "TX" else "TX")
                return "role", alias
            return "unknown", su
        return "other", su

    net_to_new_pin: dict[str, str] = {}
    assigned: dict[tuple[str, str], str] = {}
    used_instances: set[tuple[str, str]] = set()
    used_blocks: dict[str, tuple[str, str]] = {}
    migration_bus_instances: dict[str, str] = {}
    migration_bus_remaps: dict[str, str] = {}
    migration_signal_roles: dict[str, dict[str, str]] = {}

    def _assign(pb: Any, sig: str, pname: str) -> None:
        pname = _canon_target_pin(pname)
        assigned[(pb.designator, sig)] = pname
        used_pins.add(pname)
        net_name = pb.signal_to_net.get(sig, "")
        if net_name:
            net_to_new_pin[net_name] = pname

    # Pass 0: strict non-role buses (I2S / ADC) allocate their real alternate-function pins first.
    for pb in migrated.peripherals:
        bt = str(pb.bus_type).upper()
        required = _FALLBACK_STRICT_FUNCS.get(bt)
        if not required:
            continue
        allow_input_only = bt == "ADC"
        for sig in pb.signal_to_mcu_pin:
            net = pb.signal_to_net.get(sig, "")
            if net and net in net_to_new_pin:
                assigned[(pb.designator, sig)] = net_to_new_pin[net]
                continue
            raw_src_pin = pb.signal_to_mcu_pin.get(sig)
            src_pin = _canon_target_pin(raw_src_pin) if raw_src_pin else None
            chosen = None
            if (
                src_pin
                and src_pin not in used_pins
                and _is_new_pin_ok(src_pin, allow_input_only=allow_input_only)
                and _func_matches(src_pin, required)
            ):
                chosen = src_pin
            if chosen is None:
                for pname in target_pins:
                    if not _can_use_new(pname, allow_input_only=allow_input_only):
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

    def _plan_instance(
        pb: Any,
        role_sigs: list[tuple[str, str]],
        reused_pins: dict[str, str],
        roles: dict[str, list[str]],
        variant: dict[str, str] | None,
    ) -> tuple[dict[str, str], int] | None:
        local_used = set(used_pins)
        plan: dict[str, str] = {}
        preserve_score = 0
        for sig, role in role_sigs:
            if sig in reused_pins:
                pin = reused_pins[sig]
                if variant is not None:
                    if variant.get(role) != pin:
                        return None
                elif pin not in roles.get(role, []):
                    return None
                plan[sig] = pin
                continue
            raw_src_pin = pb.signal_to_mcu_pin.get(sig)
            src_pin = _canon_target_pin(raw_src_pin) if raw_src_pin else None
            if variant is not None:
                pin = variant.get(role)
                if not pin or pin in local_used or not _is_new_pin_ok(pin):
                    return None
                if src_pin == pin:
                    preserve_score += 1
                plan[sig] = pin
                local_used.add(pin)
            else:
                pin_choices = roles.get(role, [])
                if not pin_choices:
                    return None
                chosen: str | None = None
                if src_pin and src_pin in pin_choices and src_pin not in local_used and _is_new_pin_ok(src_pin):
                    chosen = src_pin
                    preserve_score += 1
                if chosen is None:
                    for candidate in pin_choices:
                        if candidate not in local_used and _is_new_pin_ok(candidate):
                            chosen = candidate
                            break
                if chosen is None:
                    return None
                plan[sig] = chosen
                local_used.add(chosen)
        return plan, preserve_score

    # Pass 1: role-managed I2C / SPI / UART signals, same-instance + exact MCU role + atomic remap variants.
    for pb in migrated.peripherals:
        bt = str(pb.bus_type).upper()
        if bt not in _ROLE_BUS_ALLOWED:
            continue
        role_sigs: list[tuple[str, str]] = []
        sig_roles: dict[str, str] = {}
        for sig in pb.signal_to_mcu_pin:
            kind, role = _classify_signal(bt, sig)
            if kind == "role":
                role_sigs.append((sig, role))
                sig_roles[sig] = role
            elif kind == "unknown":
                raise ValueError(
                    f"外设 {pb.designator} ({pb.bus_type}) 的信号 `{sig}` 没有受支持的 {bt} 角色映射；"
                    "PinBridge 约束库无法保证同实例角色配对，已拒绝盲配。"
                )
        if not role_sigs:
            pb.signal_roles = sig_roles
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

        block_use_count: dict[str, int] = defaultdict(int)
        for blk in shared_blocks.values():
            block_use_count[str(blk)] += 1

        candidates: list[tuple[int, int, int, int, str, dict[str, str], dict[str, str] | None, str | None]] = []
        for inst_idx, (inst, roles) in enumerate(instances.items()):
            block = shared_blocks.get(f"{bt}:{inst}")
            if block:
                owner = used_blocks.get(block)
                if owner is not None and owner != (bt, inst):
                    continue
            all_reused = all(sig in reused_pins for sig, _ in role_sigs)
            if (bt, inst) in used_instances and not all_reused:
                continue
            block_shared_penalty = 0 if (block and block_use_count.get(block, 0) == 1) else 1
            variants = _remap_variants(bt, inst)
            if variants:
                for var_idx, variant in enumerate(variants):
                    planned = _plan_instance(pb, role_sigs, reused_pins, roles, variant)
                    if planned is None:
                        continue
                    plan, preserve_score = planned
                    label = "/".join(variant[r] for r in sorted(variant))
                    candidates.append((-preserve_score, block_shared_penalty, inst_idx, var_idx, inst, plan, variant, label))
            else:
                planned = _plan_instance(pb, role_sigs, reused_pins, roles, None)
                if planned is None:
                    continue
                plan, preserve_score = planned
                candidates.append((-preserve_score, block_shared_penalty, inst_idx, 0, inst, plan, None, None))
        if not candidates:
            raise ValueError(
                f"目标芯片 {target_chip['chip_id']} 的 PinBridge 约束库中没有可用的 {bt} 同实例角色配对"
                f"（外设 {pb.designator} 需要 MCU 角色 {[r for _, r in role_sigs]}，且不能是 Strapping/弱驱动/受限/已占用脚或共享外设块冲突）；"
                "已拒绝角色错位、跨实例混配或退回普通 GPIO。"
            )
        candidates.sort(key=lambda item: item[:4])
        _, _, _, _, chosen_inst, plan, chosen_variant, remap_label = candidates[0]
        for sig, _role in role_sigs:
            pin = plan[sig]
            if sig in reused_pins:
                assigned[(pb.designator, sig)] = pin
            else:
                _assign(pb, sig, pin)
        used_instances.add((bt, chosen_inst))
        block = shared_blocks.get(f"{bt}:{chosen_inst}")
        if block:
            used_blocks[block] = (bt, chosen_inst)
        pb.bus_instance = chosen_inst
        pb.bus_remap = remap_label or "default"
        pb.signal_roles = sig_roles
        migration_bus_instances[pb.designator] = chosen_inst
        migration_bus_remaps[pb.designator] = pb.bus_remap
        migration_signal_roles[pb.designator] = dict(sig_roles)
        _ = chosen_variant

    # Pass 2: flexible control/GPIO/PWM/WS2812 signals. CS can be any safe GPIO output.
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
            raw_src_pin = pb.signal_to_mcu_pin.get(sig)
            src_pin = _canon_target_pin(raw_src_pin) if raw_src_pin else None
            chosen = None
            if src_pin and src_pin not in used_pins and _is_new_pin_ok(src_pin):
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
                    f"{pb.designator}.{sig}（{pb.bus_type}）；已拒绝写入不安全/受限/Strapping/弱驱动引脚。"
                )
            _assign(pb, sig, chosen)

    for pb in migrated.peripherals:
        pb.signal_to_mcu_pin = {sig: assigned[(pb.designator, sig)] for sig in pb.signal_to_mcu_pin}

    # Preserve dedicated power / boot / reset evidence from the source MCU component, map dedicated pins,
    # mark unmapped dedicated pins explicitly, and rebuild nets with real target package pin numbers.
    from pinbridge.core.models import PinConnection

    source_mcu_comp = next((c for c in migrated.components if c.designator == migrated.mcu_designator), None)
    source_mcu_pins = dict(source_mcu_comp.pins) if source_mcu_comp else {}
    source_chip = reg.resolve(source_ir.mcu_chip) if source_ir.mcu_chip else None

    def _canon_source_pin(pname: str) -> str:
        return resolve_pin_name(source_chip, pname) or pname

    source_periph_pins = {
        _canon_source_pin(mpin) for pb in source_ir.peripherals for mpin in pb.signal_to_mcu_pin.values()
    }

    def _source_dedicated_priority(pname: str) -> int:
        up = pname.upper().split("/")[0].strip()
        if up in _RESET_TOKENS or "RST" in up:
            return 0
        src_spec = resolve_pin_spec(source_chip, pname) or {}
        src_funcs = {str(f).upper() for f in src_spec.get("functions", [])}
        if src_spec.get("direction") == "reset" or "RESET" in src_funcs:
            return 1
        return 2

    def _map_dedicated_pin(source_pin: str) -> str | None:
        canonical_source = resolve_pin_name(target_chip, source_pin)
        if canonical_source:
            return canonical_source
        up = source_pin.upper().split("/")[0].strip()
        if up in _RESET_TOKENS or "RST" in up:
            for pname, spec in target_pins.items():
                pfuncs = {str(f).upper() for f in spec.get("functions", [])}
                if spec.get("direction") == "reset" or "RESET" in pfuncs or pname.upper() in _RESET_TOKENS:
                    return pname
            return None
        if "BOOT" in up:
            for pname, spec in target_pins.items():
                pfuncs = {str(f).upper() for f in spec.get("functions", [])}
                if "BOOT" in pname.upper() or any("BOOT" in f for f in pfuncs):
                    return pname
            return None
        if up in _POWER_GND_NAMES or up.startswith(("GND", "VSS")):
            for pname, spec in target_pins.items():
                pfuncs = {str(f).upper() for f in spec.get("functions", [])}
                if pname.upper() in _POWER_GND_NAMES or any(t in f for f in pfuncs for t in ("GND", "VSS")):
                    return pname
            return None
        if up in ("3V3", "VDD", "VCC", "VDDA", "VDD33", "VIO", "VBAT", "VDDPST_1") or up.startswith(
            ("3V3", "VDD", "VCC", "VDDA", "VDDPST", "VDD33")
        ):
            for pref in ("3V3", "VDD", "VCC", "VDDPST_1", "VDDA", "VIO", "3V3A"):
                if pref in target_pins:
                    return pref
            for pname, spec in target_pins.items():
                pfuncs = {str(f).upper() for f in spec.get("functions", [])}
                if spec.get("direction") == "power" and "POWER" in pfuncs:
                    return pname
            return None
        return None

    target_used_by_net: dict[str, str] = {}
    for pb in migrated.peripherals:
        for sig, mpin in pb.signal_to_mcu_pin.items():
            target_used_by_net[mpin] = pb.signal_to_net.get(sig, f"{pb.designator}_{sig}")

    new_c_pins: dict[str, str] = {}
    preserved_dedicated: dict[str, str] = {}
    unmapped_dedicated: list[str] = []
    unmapped_dedicated_nets: dict[str, str] = {}
    ordered_source_mcu_pins = sorted(
        source_mcu_pins.items(), key=lambda item: _source_dedicated_priority(item[0])
    )
    for sp, net in ordered_source_mcu_pins:
        if sp in source_periph_pins or _canon_source_pin(sp) in source_periph_pins:
            continue
        if not net or str(net).upper().startswith("NC"):
            continue
        tp = _map_dedicated_pin(sp)
        if tp and tp not in target_used_by_net and tp not in new_c_pins:
            new_c_pins[tp] = net
            preserved_dedicated[sp] = tp
        else:
            unmapped_dedicated.append(sp)
            unmapped_dedicated_nets[sp] = net
            new_c_pins[f"UNMAPPED:{sp}"] = net
    for mpin, net in target_used_by_net.items():
        if mpin in new_c_pins and new_c_pins[mpin] != net:
            # Never silently drop dedicated power/boot evidence if a peripheral collides with it.
            raise ValueError(
                f"迁移冲突：外设需要目标引脚 {mpin}（网络 {net}），但该引脚已被保留的专用电源/启动连接占用（网络 {new_c_pins[mpin]}）"
            )
        new_c_pins[mpin] = net

    for c in migrated.components:
        if c.designator == migrated.mcu_designator:
            c.device_name = target_chip["chip_id"]
            c.pins = new_c_pins

    rebuilt_nets: dict[str, list[PinConnection]] = {}
    for c in migrated.components:
        for idx, (pname, nname) in enumerate(c.pins.items(), start=1):
            if not nname:
                continue
            if c.designator == migrated.mcu_designator:
                if str(pname).startswith("UNMAPPED:"):
                    pin_num = ""
                else:
                    spec = resolve_pin_spec(target_chip, pname)
                    pin_num = str(spec.get("pin_num", idx)) if isinstance(spec, dict) else str(idx)
            else:
                pin_num = str(idx)
            rebuilt_nets.setdefault(nname, []).append(
                PinConnection(
                    designator=c.designator,
                    device_name=c.device_name,
                    pin_num=pin_num,
                    pin_name=pname,
                    net_name=nname,
                )
            )
    migrated.nets = rebuilt_nets
    migrated.migration_metadata = {
        "bus_instances": migration_bus_instances,
        "bus_remaps": migration_bus_remaps,
        "signal_roles": migration_signal_roles,
        "preserved_dedicated_pins": preserved_dedicated,
        "unmapped_dedicated_pins": unmapped_dedicated,
        "unmapped_dedicated_pin_nets": unmapped_dedicated_nets,
        "target_package_pin_numbers": {
            pname: str(spec.get("pin_num", "")) for pname, spec in target_pins.items() if isinstance(spec, dict)
        },
    }

    diff_rep = diff_projects(source_ir, migrated)
    return migrated, diff_rep
