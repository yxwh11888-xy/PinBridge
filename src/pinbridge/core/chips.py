from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def normalize_family(family: str | None) -> str:
    """Normalize chip JSON family labels to the canonical implementation branch.

    - stm32f4 / gd32* -> stm32
    - esp8266 -> esp32
    - ch32 / ch32v* -> ch32v
    - nrf52 / rp2040 / other stay as-is
    """
    raw = str(family or "").strip().lower()
    if raw.startswith(("stm32", "gd32")):
        return "stm32"
    if raw.startswith("esp"):
        return "esp32"
    if raw.startswith("ch32"):
        return "ch32v"
    return raw


def get_chips_dir() -> Path:
    repo_chips = Path(__file__).resolve().parents[3] / "chips"
    if repo_chips.is_dir():
        return repo_chips
    # Non-editable wheel / site-packages install: fall back to bundled package data
    pkg_chips = Path(__file__).resolve().parent.parent / "_data" / "chips"
    if pkg_chips.is_dir():
        return pkg_chips
    return repo_chips


class ChipRegistry:
    def __init__(self, chips_dir: Path | None = None) -> None:
        self.chips_dir = chips_dir or get_chips_dir()
        self._chips: dict[str, dict[str, Any]] = {}
        self._alias_map: dict[str, str] = {}
        self.reload()

    def reload(self) -> None:
        self._chips.clear()
        self._alias_map.clear()
        if not self.chips_dir.is_dir():
            return
        for fp in sorted(self.chips_dir.glob("*.json")):
            if fp.name.startswith("_"):
                continue
            data = json.loads(fp.read_text(encoding="utf-8"))
            cid = data["chip_id"]
            self._chips[cid] = data
            self._alias_map[cid.upper()] = cid
            for alias in data.get("aliases", []):
                self._alias_map[alias.upper()] = cid

    def list_chips(self) -> list[dict[str, Any]]:
        return [
            {
                "chip_id": c["chip_id"],
                "family": c["family"],
                "vdd_nominal": c["vdd_nominal"],
                "pin_count": len(c.get("pins", {})),
                "datasheet_ref": c.get("datasheet_ref", ""),
            }
            for c in self._chips.values()
        ]

    def resolve(self, name: str | None) -> dict[str, Any] | None:
        if not name:
            return None
        key = name.strip().upper()
        if key in self._alias_map:
            return self._chips[self._alias_map[key]]
        compact = key.replace("-", "").replace("_", "")
        # Reject unknown distinct Espressif generations (ESP32-P4 / H2 / S2 / C2 / C5 / C61) from silently falling back!
        if any(unk in compact for unk in ("ESP32P4", "ESP32H2", "ESP32S2", "ESP32C2", "ESP32C5", "ESP32C61")):
            return None
        # Substring match for module names like "ESP32-S3-WROOM-1-N16R8" (skip bare "ESP32" if it's another gen)
        for alias, cid in sorted(self._alias_map.items(), key=lambda kv: len(kv[0]), reverse=True):
            if alias == "ESP32" and cid == "ESP32":
                # Only match classic ESP32 modules/chips, never arbitrary ESP32-X unknown variants
                if any(
                    tok in compact
                    for tok in ("ESP32WROOM", "ESP32WROVER", "ESP32D0WD", "ESP32PICO", "ESP32SOLO", "ESP32U4WDH", "ESP32DEV")
                ) or compact == "ESP32":
                    return self._chips[cid]
                continue
            if alias in key:
                return self._chips[cid]
        # Same-generation package-variant prefix fallback (never cross-map different MCU families like STM32F401 -> F411!)
        family_rules = (
            ("ESP32S31", "ESP32-S31"),
            ("ESP32S3", "ESP32-S3"),
            ("ESP32C3", "ESP32-C3"),
            ("ESP32C6", "ESP32-C6"),
            ("ESP8266", "ESP8266"),
            ("ESP12", "ESP8266"),
            ("STM32F072", "STM32F072C8T6"),
            ("STM32F103", "STM32F103C8T6"),
            ("STM32F407", "STM32F407VET6"),
            ("STM32F411", "STM32F411CEU6"),
            ("STM32G431", "STM32G431CBU6"),
            ("GD32F103", "GD32F103C8T6"),
            ("CH32V307", "CH32V307VCT6"),
            ("CH32V208", "CH32V208GBU6"),
            ("CH32V003", "CH32V003F4P6"),
            ("NRF52840", "nRF52840"),
            ("RP2040", "RP2040"),
        )
        for prefix, target_cid in family_rules:
            if prefix in compact and target_cid in self._chips:
                return self._chips[target_cid]
        return None
