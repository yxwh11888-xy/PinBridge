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
    base_url_override: str | None = None,
) -> Path:
    """Save an official or relay-backed vendor's API key into its own isolated .env slot."""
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
    if base_url_override and base_url_override.strip():
        kv[f"PINBRIDGE_BASE_URL_{provider_id.upper()}"] = base_url_override.strip().rstrip("/")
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

    has_conflicts = not bool(check_summary.get("passed", True))
    if has_conflicts:
        system_prompt = (
            "你是 PinBridge 资深嵌入式与硬件系统评审专家。请严格基于传入的确定性网表 IR 和冲突检查结果，"
            "用清晰干练的中文 Markdown 分三节回答："
            "### 1. 首板上电风险一句话预警；"
            "### 2. 逐条硬件冲突原理与安全改脚说明（讲清为什么会烧板或无法启动）；"
            "### 3. 修复后首板上电 3 步万用表/串口实测清单。"
            "严禁编造输入中不存在的器件位号、引脚或网络名。"
        )
    else:
        system_prompt = (
            "你是 PinBridge 资深嵌入式与硬件系统评审专家。当前工程已通过确定性防炸板硬约束体检（0 致命冲突）。"
            "请勿假设或编造不存在的冲突，直接用清晰干练的中文 Markdown 分三节回答："
            "### 1. 首板上电安全结论（一句话）；"
            "### 2. 已识别主控与外设总线核对摘要；"
            "### 3. 结合板载测试点与外设的 3 条实板上电冒烟调试建议。"
            "严禁编造输入中不存在的器件位号、引脚或网络名。"
        )
    user_payload = json.dumps({"ir": ir_summary, "check": check_summary}, ensure_ascii=False)

    import time as _time

    def _post_with_retry(url: str, headers: dict[str, str], body: dict[str, Any]) -> httpx.Response:
        last_exc: Exception | None = None
        req_body = dict(body)
        req_headers = {"User-Agent": "PinBridge/0.1.0", "Connection": "close", **headers}
        m_low = str(req_body.get("model", "")).lower()
        if any(tok in m_low for tok in ("kimi", "o1", "o3", "o4", "deepseek-r1")):
            req_body.pop("temperature", None)
        for attempt in range(6):
            try:
                with httpx.Client(trust_env=True, timeout=120.0) as client:
                    resp = client.post(url, headers=req_headers, json=req_body)
                    # Reasoning models reject custom temperature with HTTP 400
                    if resp.status_code == 400 and "temperature" in req_body:
                        req_body.pop("temperature", None)
                        continue
                    if resp.status_code in (429, 500, 502, 503, 504) and attempt < 5:
                        _time.sleep(2.0 * (attempt + 1))
                        continue
                    if resp.status_code == 403 and "INSUFFICIENT_BALANCE" not in resp.text and attempt < 3:
                        _time.sleep(2.0 * (attempt + 1))
                        continue
                    resp.raise_for_status()
                    return resp
            except (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadTimeout, OSError) as exc:
                last_exc = exc
                if attempt < 5:
                    _time.sleep(2.0 * (attempt + 1))
                    continue
                raise
        raise last_exc  # type: ignore[misc]

    def _post_openai_stream(url: str, headers: dict[str, str], body: dict[str, Any]) -> str:
        """Use SSE streaming to prevent reverse-proxy 60s read timeouts on long-thinking models (e.g. Kimi K3)."""
        req_body = {**body, "stream": True}
        req_headers = {"User-Agent": "PinBridge/0.1.0", "Connection": "close", **headers}
        m_low = str(req_body.get("model", "")).lower()
        if any(tok in m_low for tok in ("kimi", "o1", "o3", "o4", "deepseek-r1")):
            req_body.pop("temperature", None)
        last_exc: Exception | None = None
        for attempt in range(4):
            try:
                content_parts: list[str] = []
                reasoning_parts: list[str] = []
                with (
                    httpx.Client(trust_env=True, timeout=120.0) as client,
                    client.stream("POST", url, headers=req_headers, json=req_body) as resp,
                ):
                        if resp.status_code == 400 and "temperature" in req_body:
                            req_body.pop("temperature", None)
                            continue
                        if resp.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                            _time.sleep(2.0 * (attempt + 1))
                            continue
                        resp.raise_for_status()
                        for line in resp.iter_lines():
                            if not line or not line.startswith("data:"):
                                continue
                            payload = line[5:].strip()
                            if payload == "[DONE]":
                                break
                            try:
                                obj = json.loads(payload)
                            except json.JSONDecodeError:
                                continue
                            delta = (obj.get("choices") or [{}])[0].get("delta") or {}
                            if delta.get("content"):
                                content_parts.append(str(delta["content"]))
                            elif delta.get("reasoning_content"):
                                reasoning_parts.append(str(delta["reasoning_content"]))
                return ("".join(content_parts) or "".join(reasoning_parts)).strip()
            except (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadTimeout, OSError) as exc:
                last_exc = exc
                if attempt < 3:
                    _time.sleep(2.0 * (attempt + 1))
                    continue
                raise
        raise last_exc  # type: ignore[misc]

    try:
        if p.get("protocol") == "anthropic":
            clean_base = base_url.rstrip("/")
            url = f"{clean_base}/messages" if clean_base.endswith("/v1") else f"{clean_base}/v1/messages"
            headers = {
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            }
            body = {
                "model": model,
                "max_tokens": 1100,
                "system": system_prompt,
                "messages": [{"role": "user", "content": user_payload}],
            }
            resp = _post_with_retry(url, headers, body)
            data = resp.json()
            text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        else:
            clean_base = base_url.rstrip("/")
            if clean_base.endswith("/chat/completions"):
                url = clean_base
            elif any(clean_base.endswith(sfx) for sfx in ("/v1", "/v2", "/v3", "/v4", "/openai")):
                url = f"{clean_base}/chat/completions"
            else:
                url = f"{clean_base}/v1/chat/completions"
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
            if any(tok in model.lower() for tok in ("kimi", "deepseek-r1", "o1", "o3", "o4")):
                text = _post_openai_stream(url, headers, body)
            else:
                try:
                    resp = _post_with_retry(url, headers, body)
                    data = resp.json()
                    msg = data["choices"][0]["message"]
                    text = (msg.get("content") or msg.get("reasoning_content") or "").strip()
                except httpx.RemoteProtocolError:
                    text = _post_openai_stream(url, headers, body)
        return {
            "ok": bool(text),
            "mode": "live_llm",
            "provider_id": pid,
            "vendor": p.get("vendor", pid),
            "model": model,
            "advice": text,
        }
    except (httpx.HTTPError, KeyError, ValueError, OSError) as exc:
        return {
            "ok": False,
            "mode": "llm_error",
            "provider_id": pid,
            "vendor": p.get("vendor", pid),
            "model": model,
            "error": str(exc),
        }
