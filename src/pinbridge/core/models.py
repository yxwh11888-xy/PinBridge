from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class PinConnection(BaseModel):
    designator: str
    device_name: str
    pin_num: str
    pin_name: str
    net_name: str


class ComponentInfo(BaseModel):
    id: str
    designator: str
    device_name: str
    value: str = ""
    role: Literal["mcu", "peripheral", "resistor", "capacitor", "crystal", "power", "connector", "led", "other"] = "other"
    pins: dict[str, str] = Field(default_factory=dict)  # pin_name -> net_name
    pcb_x_mm: float | None = None
    pcb_y_mm: float | None = None
    pcb_layer: str | None = None


class PeripheralBinding(BaseModel):
    designator: str
    device_name: str
    bus_type: Literal["I2C", "SPI", "I2S", "UART", "PWM", "ADC", "GPIO", "WS2812", "OTHER"]
    signal_to_mcu_pin: dict[str, str] = Field(default_factory=dict)  # e.g. {"SDA": "GPIO8", "SCL": "GPIO9"}
    signal_to_net: dict[str, str] = Field(default_factory=dict)
    i2c_address: str | None = None
    notes: str = ""
    bus_instance: str | None = None
    bus_remap: str | None = None
    signal_roles: dict[str, str] = Field(default_factory=dict)


class CrystalTopology(BaseModel):
    """Extracted crystal / oscillator / resonator clock topology from schematic netlist."""

    designator: str
    device_name: str
    value: str = ""
    kind: Literal["crystal", "oscillator", "resonator"] = "crystal"
    frequency_hz: float | None = None
    frequency_label: str = ""
    oscillator_domain: Literal["hse", "lse", "xtal", "clock_in", "unknown"] = "unknown"
    pin_nets: dict[str, str] = Field(default_factory=dict)
    mcu_pin_map: dict[str, str] = Field(default_factory=dict)  # crystal pin name -> connected MCU pin name
    load_capacitors: list[str] = Field(default_factory=list)
    load_capacitance_values: list[str] = Field(default_factory=list)
    series_resistors: list[str] = Field(default_factory=list)
    notes: str = ""


class SemanticNetlistIR(BaseModel):
    project_name: str
    project_path: str
    format_version: str = "eprj3"
    mcu_designator: str | None = None
    mcu_chip: str | None = None
    power_rails: list[str] = Field(default_factory=list)
    components: list[ComponentInfo] = Field(default_factory=list)
    nets: dict[str, list[PinConnection]] = Field(default_factory=dict)
    peripherals: list[PeripheralBinding] = Field(default_factory=list)
    crystals: list[CrystalTopology] = Field(default_factory=list)
    pcb_board_size_mm: tuple[float, float] | None = None
    test_points: list[dict[str, Any]] = Field(default_factory=list)
    parse_warnings: list[str] = Field(default_factory=list)
    migration_metadata: dict[str, Any] = Field(default_factory=dict)


class EcoAction(BaseModel):
    action_id: str
    action_type: Literal[
        "remap_mcu_pin",
        "add_pullup_resistor",
        "add_pulldown_resistor",
        "swap_uart_tx_rx",
        "fix_reset_pullup",
        "fix_hv_pullup_to_3v3",
        "split_i2c_bus",
        "remove_pulldown",
        "add_schematic_note",
    ]
    target_designator: str
    net_name: str
    from_pin: str | None = None
    to_pin: str | None = None
    resistor_value: str | None = None
    rationale: str


class ConflictItem(BaseModel):
    code: str  # e.g. PB-STRAP-001, PB-I2C-002, PB-DIR-003
    severity: Literal["CRITICAL", "WARNING", "INFO"]
    title: str
    designator: str
    mcu_pin: str | None = None
    net_name: str | None = None
    detail: str
    datasheet_ref: str = ""
    suggested_eco: EcoAction | None = None


class CheckReport(BaseModel):
    project_name: str
    mcu_chip: str | None
    passed: bool
    critical_count: int
    warning_count: int
    conflicts: list[ConflictItem] = Field(default_factory=list)
    eco_plan: list[EcoAction] = Field(default_factory=list)
    power_health: dict[str, Any] = Field(default_factory=dict)
    flash_health: dict[str, Any] = Field(default_factory=dict)
    summary: str


class FirmwareAuditIssue(BaseModel):
    code: str  # FW-DRIFT-001, FW-DANGER-002, FW-UNWIRED-003
    severity: Literal["CRITICAL", "WARNING", "INFO"]
    line: int
    symbol: str
    firmware_pin: str
    schematic_pin: str | None = None
    title: str
    detail: str
    suggested_fix: str = ""


class FirmwareAuditReport(BaseModel):
    project_name: str
    mcu_chip: str | None
    filename: str
    passed: bool
    extracted_bindings: int
    matched_count: int
    drift_count: int
    danger_count: int
    warning_count: int
    issues: list[FirmwareAuditIssue] = Field(default_factory=list)
    matched_items: list[dict[str, Any]] = Field(default_factory=list)
    summary: str


class DiffChange(BaseModel):
    change_type: Literal["mcu_changed", "pin_remapped", "peripheral_added", "peripheral_removed", "net_renamed"]
    target: str
    before: str | None = None
    after: str | None = None
    impact_files: list[str] = Field(default_factory=list)
    detail: str


class SyncDiffReport(BaseModel):
    base_project: str
    new_project: str
    mcu_before: str | None
    mcu_after: str | None
    changes: list[DiffChange] = Field(default_factory=list)
    preserved_user_files: list[str] = Field(default_factory=list)
    updated_files: list[str] = Field(default_factory=list)


class FirmwareBuildResult(BaseModel):
    output_dir: str
    mcu_chip: str
    board: str
    generated_files: list[str]
    compile_attempted: bool = False
    compile_exit_code: int | None = None
    compile_stdout_tail: str = ""
    smoke_checklist: list[dict[str, Any]] = Field(default_factory=list)
