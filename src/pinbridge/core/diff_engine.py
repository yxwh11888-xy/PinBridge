from __future__ import annotations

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
        preserved_user_files=["src/user_app.cpp (PINBRIDGE:USER_CODE_BEGIN..END 业务代码区零破坏)"],
        updated_files=sorted({f for c in changes for f in c.impact_files}),
    )


def plan_cross_mcu_migration(
    source_ir: SemanticNetlistIR,
    target_chip_name: str,
    registry: ChipRegistry | None = None,
) -> tuple[SemanticNetlistIR, SyncDiffReport]:
    """Deterministically remap all peripherals from source MCU to a target MCU family."""
    reg = registry or ChipRegistry()
    target_chip = reg.resolve(target_chip_name)
    if not target_chip:
        raise ValueError(f"目标芯片 `{target_chip_name}` 未在 chips/ 约束库中定义")

    migrated = source_ir.model_copy(deep=True)
    migrated.project_name = f"{source_ir.project_name}_migrated_{target_chip['chip_id'].lower().replace('-', '')}"
    migrated.mcu_chip = target_chip["chip_id"]

    used_pins: set[str] = set()
    target_pins = target_chip["pins"]

    # Strict alternate-function matching for real peripheral buses: never silently fall back to plain GPIO.
    _STRICT_BUS_FUNCS: dict[str, set[str]] = {
        "I2C": {"I2C"},
        "SPI": {"SPI"},
        "UART": {"UART"},
        "I2S": {"I2S"},
    }
    _FLEX_BUS_FUNCS: dict[str, set[str]] = {
        "PWM": {"PWM", "GPIO"},
        "WS2812": {"WS2812", "GPIO", "PWM"},
        "GPIO": {"GPIO"},
        "ADC": {"ADC", "GPIO"},
    }
    _FORBIDDEN_FUNCS = {"USB_DN", "USB_DP", "UART0_TX", "UART0_RX", "SWDIO", "SWCLK"}

    def alloc_pin(bus_type: str, signal: str, designator: str) -> str:
        bt = bus_type.upper()
        sig_up = signal.upper()
        required = _STRICT_BUS_FUNCS.get(bt) or _FLEX_BUS_FUNCS.get(bt) or {"GPIO"}
        candidates: list[tuple[int, int, str]] = []
        for idx, (pname, spec) in enumerate(target_pins.items()):
            if pname in used_pins:
                continue
            if spec.get("direction") != "io" or spec.get("strapping"):
                continue
            funcs = {f.upper() for f in spec.get("functions", [])}
            if funcs & _FORBIDDEN_FUNCS:
                continue
            if not (funcs & required):
                continue
            # Prefer pins whose datasheet notes explicitly name this signal (e.g. I2C1_SCL / I2C1_SDA).
            notes_up = str(spec.get("notes") or "").upper()
            hint_rank = 0 if (sig_up and sig_up in notes_up) else 1
            candidates.append((hint_rank, idx, pname))
        if not candidates:
            raise ValueError(
                f"目标芯片 {target_chip['chip_id']} 没有可用的 {bt} 复用引脚承载外设 {designator}.{signal} "
                f"（需要功能 {sorted(required)}，且不能是 Strapping/保留/调试脚）；"
                "已拒绝退回普通 GPIO，请更换目标芯片或手工指定引脚。"
            )
        candidates.sort(key=lambda item: (item[0], item[1]))
        chosen = candidates[0][2]
        used_pins.add(chosen)
        return chosen

    net_to_new_pin: dict[str, str] = {}
    for pb in migrated.peripherals:
        new_map: dict[str, str] = {}
        for sig in pb.signal_to_mcu_pin:
            net_name = pb.signal_to_net.get(sig, "")
            if net_name and net_name in net_to_new_pin:
                new_map[sig] = net_to_new_pin[net_name]
            else:
                allocated = alloc_pin(pb.bus_type, sig, pb.designator)
                new_map[sig] = allocated
                if net_name:
                    net_to_new_pin[net_name] = allocated
        pb.signal_to_mcu_pin = new_map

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
