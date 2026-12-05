from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import yaml
from dotenv import load_dotenv


def get_project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def load_providers_config() -> dict[str, Any]:
    root = get_project_root()
    load_dotenv(root / ".env", override=True)
    local_cfg = root / "config" / "providers.local.yaml"
    example_cfg = root / "config" / "providers.example.yaml"
    cfg_path = local_cfg if local_cfg.is_file() else example_cfg
    return yaml.safe_load(cfg_path.read_text(encoding="utf-8"))


def save_relay_env(api_base: str, api_key: str, model: str) -> Path:
    """Save user's test relay settings strictly into local gitignored .env."""
    root = get_project_root()
    env_path = root / ".env"
    existing_lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
    kv: dict[str, str] = {}
    for ln in existing_lines:
        if "=" in ln and not ln.strip().startswith("#"):
            k, v = ln.split("=", 1)
            kv[k.strip()] = v.strip()
    kv["PINBRIDGE_PROVIDER"] = "custom_relay"
    kv["PINBRIDGE_API_BASE"] = api_base.strip().rstrip("/")
    kv["PINBRIDGE_API_KEY"] = api_key.strip()
    kv["PINBRIDGE_MODEL"] = model.strip()
    out_lines = [f"{k}={v}" for k, v in kv.items()]
    env_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    load_dotenv(env_path, override=True)
    return env_path


def save_vendor_key_env(
    provider_id: str,
    api_key: str,
    model_override: str | None = None,
    set_as_default: bool = True,
) -> Path:
    """Save an official vendor's API key (and optional free-tier model override) into local gitignored .env."""
    cfg = load_providers_config()
    p = (cfg.get("providers") or {}).get(provider_id)
    if not p:
        raise ValueError(f"未知厂商 ID: {provider_id}")
    root = get_project_root()
    env_path = root / ".env"
    existing_lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
    kv: dict[str, str] = {}
    for ln in existing_lines:
        if "=" in ln and not ln.strip().startswith("#"):
            k, v = ln.split("=", 1)
            kv[k.strip()] = v.strip()

    key_env = p.get("api_key_env", "")
    if key_env:
        kv[key_env] = api_key.strip()
    if model_override and model_override.strip():
        kv[f"PINBRIDGE_MODEL_{provider_id.upper()}"] = model_override.strip()
    if set_as_default:
        kv["PINBRIDGE_PROVIDER"] = provider_id
    out_lines = [f"{k}={v}" for k, v in kv.items()]
    env_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    load_dotenv(env_path, override=True)
    return env_path


def _resolve_provider_base_url(key: str, p: dict[str, Any]) -> str:
    override = os.getenv(f"PINBRIDGE_BASE_URL_{key.upper()}", "").strip()
    if override:
        return override.rstrip("/")
    if p.get("base_url_env"):
        return os.getenv(p["base_url_env"], "").strip().rstrip("/")
    return str(p.get("base_url", "")).strip().rstrip("/")


def _resolve_provider_model(key: str, p: dict[str, Any]) -> str:
    override = os.getenv(f"PINBRIDGE_MODEL_{key.upper()}", "").strip()
    if override:
        return override
    if p.get("model_env"):
        return os.getenv(p["model_env"], "").strip()
    return str(p.get("default_model", "")).strip()


def list_provider_status() -> list[dict[str, Any]]:
    cfg = load_providers_config()
    items = []
    for key, p in (cfg.get("providers") or {}).items():
        api_key_env = p.get("api_key_env", "")
        base_url = _resolve_provider_base_url(key, p)
        model = _resolve_provider_model(key, p)
        has_key = True if not api_key_env else bool(os.getenv(api_key_env, "").strip())
        configured = bool(base_url) and has_key and bool(model)
        items.append(
            {
                "id": key,
                "vendor": p.get("vendor", key),
                "compliance": p.get("compliance", "unknown"),
                "model": model,
                "configured": configured,
                "base_url": base_url,
            }
        )
    return items


def call_llm_hardware_advisor(
    ir_summary: dict[str, Any],
    check_summary: dict[str, Any],
    provider_id: str | None = None,
) -> dict[str, Any]:
    """Call configured LLM (test relay / 10 global+CN vendors / local Ollama) to produce
    human-readable engineering diagnosis & optimization advice on top of deterministic solver facts.
    """
    cfg = load_providers_config()
    pid = provider_id or os.getenv("PINBRIDGE_PROVIDER") or cfg.get("default_provider", "custom_relay")
    p = (cfg.get("providers") or {}).get(pid)
    if not p:
        return {"ok": False, "mode": "unconfigured", "error": f"未知模型配置: {pid}"}

    base_url = _resolve_provider_base_url(pid, p)
    api_key = os.getenv(p.get("api_key_env", ""), "").strip() if p.get("api_key_env") else ""
    model = _resolve_provider_model(pid, p)

    if not base_url or not model or (p.get("api_key_env") and not api_key):
        return {
            "ok": False,
            "mode": "deterministic_fallback",
            "provider_id": pid,
            "vendor": p.get("vendor", pid),
            "message": "尚未配置该模型 API Key（当前已由确定性约束求解器完成 100% 离线校验；在右侧填入测试中转站或国内大模型 Key 即可启用 AI 深度工程建议）。",
        }

    system_prompt = (
        "你是 PinBridge 资深嵌入式与硬件系统评审专家。请严格基于传入的确定性网表 IR 和冲突检查结果，"
        "用通俗清晰的中文给出：(1) 首板上电风险一句话总结；(2) 若有冲突，解释为什么会导致炸板/点不亮以及改脚原因；"
        "(3) 给出 3 条实操调试建议。严禁编造未出现的器件位号或引脚。"
    )
    user_payload = json.dumps({"ir": ir_summary, "check": check_summary}, ensure_ascii=False)

    try:
        if p.get("protocol") == "anthropic":
            url = f"{base_url}/v1/messages"
            headers = {
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            }
            body = {
                "model": model,
                "max_tokens": 900,
                "system": system_prompt,
                "messages": [{"role": "user", "content": user_payload}],
            }
            resp = httpx.post(url, headers=headers, json=body, timeout=45.0)
            resp.raise_for_status()
            data = resp.json()
            text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        else:
            url = f"{base_url}/chat/completions"
            headers = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            body = {
                "model": model,
                "temperature": 0.2,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_payload},
                ],
            }
            resp = httpx.post(url, headers=headers, json=body, timeout=45.0)
            resp.raise_for_status()
            data = resp.json()
            text = data["choices"][0]["message"]["content"]
        return {
            "ok": True,
            "mode": "live_llm",
            "provider_id": pid,
            "vendor": p.get("vendor", pid),
            "model": model,
            "advice": text,
        }
    except Exception as exc:
        return {
            "ok": False,
            "mode": "llm_error",
            "provider_id": pid,
            "vendor": p.get("vendor", pid),
            "model": model,
            "error": str(exc),
        }
