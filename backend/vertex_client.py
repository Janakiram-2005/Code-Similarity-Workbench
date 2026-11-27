"""Stateless Vertex AI client with multi-model catalog, thinking-level control, cost tracking, and local/ADC auth."""

from __future__ import annotations

import base64
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Literal

import google.auth
from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from google.oauth2 import service_account
from pydantic import BaseModel, Field, ValidationError

from heuristics import compact_code_formatting

BACKEND_DIR = Path(__file__).resolve().parent
load_dotenv(BACKEND_DIR / ".env")

CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
DEFAULT_LOCATION = "us-central1"
GLOBAL_LOCATION = "global"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_THINKING_LEVEL = "LOW"
VALID_THINKING_LEVELS = ("LOW", "MEDIUM", "HIGH")
MAX_OUTPUT_TOKENS = 65536
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024

MODEL_CATALOG: list[dict[str, Any]] = [
    {
        "id": "gemini-3.5-flash-lite",
        "label": "Gemini 3.5 Flash-Lite",
        "tier": "low",
        "badge": "Low Cost (Default)",
        "location": GLOBAL_LOCATION,
        "input_per_1m": 0.30,
        "output_per_1m": 0.30,
        "description": "Ultra-fast & lowest cost ($0.30 / 1M in & out)",
    },
    {
        "id": "gemini-3.8-flash",
        "label": "Gemini 3.8 Flash",
        "tier": "balanced",
        "badge": "Balanced",
        "location": GLOBAL_LOCATION,
        "input_per_1m": 0.75,
        "output_per_1m": 3.75,
        "description": "Balanced speed & refactoring quality ($0.75 / $3.75 per 1M)",
    },
    {
        "id": "gemini-4-hydrogen",
        "label": "Gemini 4 Hydrogen",
        "tier": "high",
        "badge": "Stealth",
        "location": GLOBAL_LOCATION,
        "input_per_1m": 1.50,
        "output_per_1m": 7.50,
        "description": "High-stealth human idioms ($1.50 / $7.50 per 1M)",
    },
    {
        "id": "gemini-4-argon",
        "label": "Gemini 4 Argon",
        "tier": "max",
        "badge": "Heavy",
        "location": GLOBAL_LOCATION,
        "input_per_1m": 2.00,
        "output_per_1m": 10.00,
        "description": "Deepest contest reasoning for tough algorithms ($2 / $10 promo)",
    },
]
_MODEL_BY_ID: dict[str, dict[str, Any]] = {m["id"]: m for m in MODEL_CATALOG}


class MissingVertexKeyError(Exception):
    """Raised when backend/vertex-api-key.json has not been placed yet."""


class VertexClientError(Exception):
    """Raised when Vertex AI configuration or inference fails."""


class VertexAuthError(VertexClientError):
    """Raised on invalid service account JSON or 401/403 IAM permission failures."""


class VertexQuotaError(VertexClientError):
    """Raised when Vertex AI quota / rate limits (429 RESOURCE_EXHAUSTED) are exceeded."""


class VertexModelError(VertexClientError):
    """Raised when the requested Vertex AI model or region is unavailable (404 NOT_FOUND)."""


class VertexTruncationError(VertexClientError):
    """Raised when output hits MAX_TOKENS before finishing."""


class VertexSafetyError(VertexClientError):
    """Raised when Vertex AI blocks prompt or generation via safety/recitation filters."""


class VertexAttachmentError(VertexClientError):
    """Raised when an uploaded question attachment is malformed, unsupported, or oversized."""


class CategoryScoresSchema(BaseModel):
    syntax_boilerplate: int = Field(ge=0, le=100)
    logic_predictability: int = Field(ge=0, le=100)
    comment_naming_tells: int = Field(ge=0, le=100)
    contest_realism: int = Field(ge=0, le=100)


class FlaggedLineSchema(BaseModel):
    line: int = Field(ge=1)
    severity: Literal["high", "medium"]
    reason: str


class AuditResultSchema(BaseModel):
    ai_score: int = Field(ge=0, le=100)
    category_scores: CategoryScoresSchema
    flagged_lines: list[FlaggedLineSchema] = Field(default_factory=list)
    mistakes_summary: str
    preserves_topic: bool = Field(default=True)
    topic_drift_reason: str = Field(default="")


class CleanCodeResultSchema(BaseModel):
    clean_code: str
    why_it_changed: list[str] = Field(min_length=3, max_length=4)


class SampleTestSchema(BaseModel):
    input: str
    expected_output: str


class ProblemContractSchema(BaseModel):
    title: str
    extracted_text: str
    problem_summary: str
    input_format: str
    output_format: str
    constraints: str
    expected_complexity: str
    core_algorithm: str
    edge_cases: list[str] = Field(default_factory=list)
    sample_tests: list[SampleTestSchema] = Field(default_factory=list)
    adversarial_inputs: list[str] = Field(default_factory=list)


def get_key_path() -> Path:
    """Resolve local or mounted service account key path."""
    local_path = Path(__file__).resolve().parent / "vertex-api-key.json"
    if local_path.is_file():
        return local_path
    secret_path = Path("/etc/secrets/vertex-api-key.json")
    if secret_path.is_file():
        return secret_path
    return local_path


def is_key_present() -> bool:
    """Return True when a key file, env JSON, or Cloud Run ADC is available."""
    return bool(
        get_key_path().is_file()
        or (os.getenv("VERTEX_SERVICE_ACCOUNT_JSON") or "").strip()
        or os.getenv("K_SERVICE")
    )


def inspect_key_status() -> dict[str, Any]:
    """Validate Vertex AI credential availability locally or via Cloud Run IAM."""
    raw_env_json = (os.getenv("VERTEX_SERVICE_ACCOUNT_JSON") or "").strip()
    if raw_env_json:
        try:
            data = json.loads(
                raw_env_json if raw_env_json.startswith("{") else base64.b64decode(raw_env_json).decode("utf-8")
            )
            if isinstance(data, dict) and data.get("project_id") and data.get("private_key"):
                return {"key_found": True, "key_valid": True, "key_error": "", "auth_mode": "env_json"}
        except Exception as exc:
            return {"key_found": True, "key_valid": False, "key_error": f"Invalid VERTEX_SERVICE_ACCOUNT_JSON: {exc}", "auth_mode": "env_json"}

    key_path = get_key_path()
    if not key_path.is_file():
        if os.getenv("K_SERVICE"):
            return {"key_found": True, "key_valid": True, "key_error": "", "auth_mode": "cloud_run_adc"}
        return {
            "key_found": False,
            "key_valid": False,
            "key_error": "vertex-api-key.json not found in backend/.",
            "auth_mode": "missing",
        }
    try:
        data = json.loads(key_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "key_found": True,
            "key_valid": False,
            "key_error": f"Invalid JSON in vertex-api-key.json: {exc}",
            "auth_mode": "key_file",
        }

    if not isinstance(data, dict):
        return {
            "key_found": True,
            "key_valid": False,
            "key_error": "vertex-api-key.json must contain a JSON object.",
            "auth_mode": "key_file",
        }

    missing = [
        k for k in ("type", "project_id", "private_key", "client_email")
        if not str(data.get(k) or "").strip()
    ]
    if missing:
        return {
            "key_found": True,
            "key_valid": False,
            "key_error": f"Missing required service account fields: {', '.join(missing)}.",
            "auth_mode": "key_file",
        }
    if str(data.get("type")).strip() != "service_account":
        return {
            "key_found": True,
            "key_valid": False,
            "key_error": "JSON key 'type' must be 'service_account'.",
            "auth_mode": "key_file",
        }

    return {"key_found": True, "key_valid": True, "key_error": "", "auth_mode": "key_file"}


def get_available_models() -> list[dict[str, Any]]:
    """Return the approved Vertex AI model options for UI display and selection."""
    return [dict(item) for item in MODEL_CATALOG]


def normalize_model_choice(model_name: str | None = None) -> tuple[str, str]:
    """Validate and resolve `(model_id, location)` against catalog or configured env default."""
    cfg = get_runtime_config()
    chosen = (model_name or "").strip() or cfg["model_name"]
    meta = _MODEL_BY_ID.get(chosen)
    if meta:
        return meta["id"], meta["location"]
    if chosen == cfg["model_name"]:
        return chosen, cfg["location"]
    raise ValueError(
        f"Unsupported model '{chosen}'. Allowed models: {', '.join(m['id'] for m in MODEL_CATALOG)}."
    )


def normalize_thinking_level(level: str | None = None) -> str:
    """Normalize thinking effort level to LOW, MEDIUM, or HIGH."""
    raw = (level or "").strip().upper()
    if not raw:
        return get_runtime_thinking_default()
    if raw not in VALID_THINKING_LEVELS:
        raise ValueError(f"Unsupported thinking level '{level}'. Choose LOW, MEDIUM, or HIGH.")
    return raw


def get_runtime_thinking_default() -> str:
    load_dotenv(BACKEND_DIR / ".env", override=False)
    env_lvl = (os.getenv("GENERATION_THINKING_LEVEL") or DEFAULT_THINKING_LEVEL).strip().upper()
    return env_lvl if env_lvl in VALID_THINKING_LEVELS else DEFAULT_THINKING_LEVEL


def get_runtime_config() -> dict[str, str]:
    """Return active Vertex AI location and default model name from environment defaults."""
    load_dotenv(BACKEND_DIR / ".env", override=False)
    model_name = (os.getenv("MODEL_NAME") or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    env_location = (os.getenv("GOOGLE_CLOUD_LOCATION") or "").strip()
    if env_location:
        location = env_location
    elif model_name in _MODEL_BY_ID:
        location = _MODEL_BY_ID[model_name]["location"]
    elif model_name.startswith("gemini-3") or model_name.startswith("gemini-4"):
        location = GLOBAL_LOCATION
    else:
        location = DEFAULT_LOCATION
    return {
        "location": location,
        "model_name": model_name,
        "thinking_level": get_runtime_thinking_default(),
    }


def _build_thinking_config(model_name: str, level: str) -> types.ThinkingConfig | None:
    """Apply thinking_level for Gemini 3/4 models so reasoning budget matches user choice."""
    if model_name.startswith("gemini-3") or model_name.startswith("gemini-4"):
        return types.ThinkingConfig(thinking_level=level)
    return None


def _build_client_for_location(
    location_override: str | None = None,
    model_override: str | None = None,
) -> tuple[genai.Client, str, str]:
    """Build a fresh Vertex AI genai.Client via service-account JSON or Cloud Run ADC."""
    cfg = get_runtime_config()
    model_name = (model_override or cfg["model_name"]).strip() or cfg["model_name"]
    if location_override:
        location = location_override
    elif model_name in _MODEL_BY_ID:
        location = _MODEL_BY_ID[model_name]["location"]
    elif model_name.startswith("gemini-3") or model_name.startswith("gemini-4"):
        location = GLOBAL_LOCATION
    else:
        location = cfg["location"]

    env_project = (os.getenv("GOOGLE_CLOUD_PROJECT") or "").strip()
    key_path = get_key_path()
    raw_env_json = (os.getenv("VERTEX_SERVICE_ACCOUNT_JSON") or "").strip()

    credentials = None
    project_id = env_project

    if key_path.is_file():
        try:
            key_data = json.loads(key_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise VertexClientError(f"Failed to read vertex-api-key.json: {exc}") from exc
        project_id = project_id or str(key_data.get("project_id") or "").strip()
        credentials = service_account.Credentials.from_service_account_file(
            str(key_path),
            scopes=[CLOUD_PLATFORM_SCOPE],
        )
    elif raw_env_json:
        try:
            key_data = json.loads(
                raw_env_json if raw_env_json.startswith("{") else base64.b64decode(raw_env_json).decode("utf-8")
            )
            project_id = project_id or str(key_data.get("project_id") or "").strip()
            credentials = service_account.Credentials.from_service_account_info(
                key_data,
                scopes=[CLOUD_PLATFORM_SCOPE],
            )
        except Exception as exc:
            raise VertexClientError(f"Invalid VERTEX_SERVICE_ACCOUNT_JSON: {exc}") from exc
    elif os.getenv("K_SERVICE"):
        try:
            credentials, adc_project = google.auth.default(scopes=[CLOUD_PLATFORM_SCOPE])
            project_id = project_id or str(adc_project or "").strip()
        except Exception as exc:
            raise VertexClientError(f"Cloud Run ADC initialization failed: {exc}") from exc
    else:
        raise MissingVertexKeyError(
            "vertex-api-key.json was not found. Please paste your GCP service account JSON file at backend/vertex-api-key.json."
        )

    if not project_id:
        raise VertexClientError(
            "No GCP project_id resolved. Set GOOGLE_CLOUD_PROJECT or include project_id in vertex-api-key.json."
        )

    try:
        client = genai.Client(
            vertexai=True,
            project=project_id,
            location=location,
            credentials=credentials,
        )
    except Exception as exc:
        raise VertexClientError(f"Failed to initialize Vertex AI client: {exc}") from exc

    return client, model_name, location


def probe_vertex_connection(model_name: str | None = None) -> dict[str, Any]:
    """Perform a lightweight live ping against the configured or chosen Vertex AI model."""
    t0 = time.monotonic()
    resolved_model, resolved_loc = normalize_model_choice(model_name)
    try:
        client, active_model, location = _build_client_for_location(resolved_loc, resolved_model)
        probe_cfg = types.GenerateContentConfig(
            temperature=0.0,
            max_output_tokens=512,
            thinking_config=_build_thinking_config(active_model, "LOW"),
        )
        try:
            resp = client.models.generate_content(
                model=active_model,
                contents="Reply with OK",
                config=probe_cfg,
            )
        except Exception as exc:
            if location != GLOBAL_LOCATION and _is_not_found_error(exc):
                location = GLOBAL_LOCATION
                client, active_model, _ = _build_client_for_location(GLOBAL_LOCATION, active_model)
                resp = client.models.generate_content(
                    model=active_model,
                    contents="Reply with OK",
                    config=probe_cfg,
                )
            elif "thinking" in str(exc).lower():
                probe_cfg.thinking_config = None
                resp = client.models.generate_content(
                    model=active_model,
                    contents="Reply with OK",
                    config=probe_cfg,
                )
            else:
                raise
        _validate_response_finish_reason(resp)
        return {
            "api_ok": True,
            "location": location,
            "model": active_model,
            "latency_ms": round((time.monotonic() - t0) * 1000),
            "error": "",
        }
    except MissingVertexKeyError as exc:
        return {"api_ok": False, "latency_ms": round((time.monotonic() - t0) * 1000), "error": str(exc)}
    except Exception as exc:
        mapped = _translate_vertex_exception(exc, resolved_model, resolved_loc)
        return {"api_ok": False, "latency_ms": round((time.monotonic() - t0) * 1000), "error": str(mapped)}


def _build_contents_with_attachment(
    prompt: str,
    question_attachment: dict[str, Any] | None = None,
) -> str | list[Any]:
    """Combine prompt with an optional text, PDF, or image question attachment."""
    if not question_attachment or not isinstance(question_attachment, dict):
        return prompt

    b64_data = str(question_attachment.get("data_base64") or "").strip()
    if not b64_data:
        return prompt

    if "," in b64_data and b64_data.startswith("data:"):
        b64_data = b64_data.split(",", 1)[1]

    try:
        raw_bytes = base64.b64decode(b64_data, validate=True)
    except Exception as exc:
        raise VertexAttachmentError(f"Invalid uploaded question file encoding: {exc}") from exc

    if len(raw_bytes) > MAX_ATTACHMENT_BYTES:
        raise VertexAttachmentError("Uploaded question file exceeds the 10 MB limit.")

    filename = str(question_attachment.get("filename") or "question").strip()
    mime_type = str(question_attachment.get("mime_type") or "").strip().lower()
    lower_name = filename.lower()

    if mime_type.startswith("text/") or lower_name.endswith((".txt", ".md", ".csv")):
        decoded_text = raw_bytes.decode("utf-8", errors="replace").strip()
        return f"{prompt}\n\nUploaded Question File ({filename}):\n{decoded_text}"

    allowed_binary = {
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/jpg",
        "image/webp",
    }
    if mime_type == "image/jpg":
        mime_type = "image/jpeg"
    if not mime_type:
        if lower_name.endswith(".pdf"):
            mime_type = "application/pdf"
        elif lower_name.endswith(".png"):
            mime_type = "image/png"
        elif lower_name.endswith((".jpg", ".jpeg")):
            mime_type = "image/jpeg"
        elif lower_name.endswith(".webp"):
            mime_type = "image/webp"

    if mime_type not in allowed_binary:
        raise VertexAttachmentError(
            f"Unsupported question attachment type ({mime_type or filename}). Use .txt, .md, .pdf, .png, .jpg, or .webp."
        )

    part = types.Part.from_bytes(data=raw_bytes, mime_type=mime_type)
    return [part, prompt]


def _validate_response_finish_reason(response: Any) -> None:
    """Raise a descriptive VertexClientError if Gemini truncated or blocked the output."""
    prompt_feedback = getattr(response, "prompt_feedback", None)
    block_reason = str(getattr(prompt_feedback, "block_reason", "") or "").upper()
    if block_reason and block_reason != "BLOCK_REASON_UNSPECIFIED":
        raise VertexSafetyError(f"Vertex AI blocked the prompt ({block_reason}).")

    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        raise VertexClientError("Vertex AI returned zero candidate responses.")

    finish_reason = str(getattr(candidates[0], "finish_reason", "") or "").upper()
    if "MAX_TOKENS" in finish_reason:
        raise VertexTruncationError(
            "Vertex AI output hit the token limit and was truncated before completing the full program."
        )
    if any(tag in finish_reason for tag in ("SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED", "SPII")):
        raise VertexSafetyError(
            f"Vertex AI stopped generation due to policy filter ({finish_reason})."
        )


def _extract_json_fallback(raw_text: str) -> str:
    """Strip markdown fences or stray prose surrounding a JSON object."""
    cleaned = _strip_markdown_fences(raw_text)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return cleaned[start : end + 1]
    return cleaned


def _parse_structured_response(response: Any, schema_cls: type[BaseModel]) -> dict[str, Any]:
    """Extract and validate structured Pydantic output from a genai response."""
    _validate_response_finish_reason(response)
    parsed = getattr(response, "parsed", None)
    if parsed is not None:
        if isinstance(parsed, BaseModel):
            return parsed.model_dump()
        return schema_cls.model_validate(parsed).model_dump()

    raw_text = (getattr(response, "text", None) or "").strip()
    if not raw_text:
        raise VertexClientError("Vertex AI returned an empty response payload.")
    try:
        return schema_cls.model_validate_json(raw_text).model_dump()
    except (ValidationError, ValueError):
        recovered = _extract_json_fallback(raw_text)
        return schema_cls.model_validate_json(recovered).model_dump()


def _record_usage(
    response: Any,
    model_name: str,
    thinking_level: str,
    usage_collector: list[dict[str, Any]] | None,
) -> None:
    if usage_collector is None:
        return
    meta = getattr(response, "usage_metadata", None)
    in_tok = int(getattr(meta, "prompt_token_count", 0) or 0)
    think_tok = int(getattr(meta, "thoughts_token_count", 0) or 0)
    out_tok = int(getattr(meta, "candidates_token_count", 0) or 0)
    cached_tok = int(getattr(meta, "cached_content_token_count", 0) or 0)

    rates = _MODEL_BY_ID.get(model_name) or _MODEL_BY_ID[DEFAULT_MODEL]
    billable_in = max(0, in_tok - cached_tok)
    est_cost = (
        (billable_in * rates["input_per_1m"] / 1_000_000.0)
        + (cached_tok * rates["input_per_1m"] * 0.05 / 1_000_000.0)
        + ((out_tok + think_tok) * rates["output_per_1m"] / 1_000_000.0)
    )
    usage_collector.append(
        {
            "model": model_name,
            "thinking_level": thinking_level,
            "input_tokens": in_tok,
            "thinking_tokens": think_tok,
            "output_tokens": out_tok,
            "cached_tokens": cached_tok,
            "estimated_cost_usd": round(est_cost, 6),
        }
    )


def summarize_usage(records: list[dict[str, Any]] | None, cache_hit: bool = False) -> dict[str, Any]:
    """Aggregate per-call Vertex token & cost telemetry for pipeline results."""
    items = records or []
    return {
        "api_calls": len(items),
        "cache_hit": cache_hit,
        "input_tokens": sum(r.get("input_tokens", 0) for r in items),
        "thinking_tokens": sum(r.get("thinking_tokens", 0) for r in items),
        "output_tokens": sum(r.get("output_tokens", 0) for r in items),
        "estimated_cost_usd": round(sum(r.get("estimated_cost_usd", 0.0) for r in items), 6),
    }


def _is_not_found_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    msg = str(exc).upper()
    return code == 404 or "404" in msg or "NOT_FOUND" in msg


def _is_transient_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    msg = str(exc).upper()
    if code in (429, 500, 502, 503, 504):
        return True
    transient_tokens = (
        "429", "500", "502", "503", "504",
        "RESOURCE_EXHAUSTED", "UNAVAILABLE", "DEADLINE_EXCEEDED",
        "INTERNAL", "TIMED OUT", "TIMEOUT", "CONNECTIONRESET", "CONNECTIONABORTED",
    )
    return any(tok in msg for tok in transient_tokens)


def _translate_vertex_exception(exc: Exception, model_name: str, location: str) -> VertexClientError:
    """Convert raw Google GenAI / OAuth errors into clear, actionable exceptions."""
    if isinstance(exc, VertexClientError):
        return exc

    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    msg = str(exc)
    upper = msg.upper()

    if code in (401, 403) or any(t in upper for t in ("PERMISSION_DENIED", "UNAUTHENTICATED", "INVALID_GRANT", "INVALID JWT")):
        return VertexAuthError(
            f"Vertex AI authentication/permission error ({code or 'AUTH'}). Ensure your service account in backend/vertex-api-key.json has the 'Vertex AI User' role. Details: {msg[:260]}"
        )
    if code == 429 or "RESOURCE_EXHAUSTED" in upper or "QUOTA" in upper:
        return VertexQuotaError(
            f"Vertex AI quota or rate limit exceeded for {model_name} ({location}). Please wait a few seconds and retry. Details: {msg[:220]}"
        )
    if _is_not_found_error(exc):
        return VertexModelError(
            f"Model '{model_name}' was not found or is unavailable in location '{location}'. Details: {msg[:220]}"
        )
    if isinstance(exc, (ValidationError, json.JSONDecodeError)):
        return VertexClientError(
            f"Vertex AI returned malformed JSON that failed schema validation: {exc}"
        )
    if isinstance(exc, genai_errors.APIError):
        return VertexClientError(f"Vertex AI API error ({code or 'API'}): {msg[:280]}")
    return VertexClientError(f"Vertex AI request failed: {msg[:280]}")


def _generate_with_location_fallback(
    contents: str | list[Any],
    config: types.GenerateContentConfig,
    schema_cls: type[BaseModel],
    model_name: str | None = None,
    thinking_level: str = DEFAULT_THINKING_LEVEL,
    usage_collector: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run stateless generate_content with location/thinking fallbacks and token telemetry."""
    resolved_model, resolved_loc = normalize_model_choice(model_name)
    client, active_model, active_location = _build_client_for_location(resolved_loc, resolved_model)
    active_level = thinking_level
    last_exc: Exception | None = None

    for retry_idx in range(3):
        try:
            response = client.models.generate_content(
                model=active_model,
                contents=contents,
                config=config,
            )
            parsed = _parse_structured_response(response, schema_cls)
            _record_usage(response, active_model, active_level, usage_collector)
            return parsed
        except Exception as exc:
            last_exc = exc
            if active_location != GLOBAL_LOCATION and _is_not_found_error(exc):
                active_location = GLOBAL_LOCATION
                client, active_model, _ = _build_client_for_location(GLOBAL_LOCATION, active_model)
                continue

            if getattr(config, "thinking_config", None) is not None and "thinking" in str(exc).lower():
                config.thinking_config = None
                continue

            if isinstance(exc, VertexTruncationError) and retry_idx < 2:
                active_level = "LOW"
                config.thinking_config = _build_thinking_config(active_model, "LOW")
                config.max_output_tokens = MAX_OUTPUT_TOKENS
                continue

            is_schema_hiccup = isinstance(exc, (ValidationError, json.JSONDecodeError))
            if retry_idx < 2 and (_is_transient_error(exc) or is_schema_hiccup):
                time.sleep(1.0 * (retry_idx + 1))
                continue

            raise _translate_vertex_exception(exc, active_model, active_location) from exc

    raise _translate_vertex_exception(last_exc or RuntimeError("Unknown error"), active_model, active_location)


def _format_numbered_code(code: str) -> str:
    """Prefix each source line with its 1-based line number while stripping trailing line whitespace."""
    lines = [ln.rstrip() for ln in code.splitlines()] or [""]
    width = len(str(len(lines)))
    return "\n".join(f"{idx:>{width}} | {line}" for idx, line in enumerate(lines, start=1))


def _compact_json(data: Any) -> str:
    """Compact JSON serialization without indent whitespace to reduce billed input tokens."""
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False)


def _compact_source_whitespace(code: str) -> str:
    """Trim trailing line spaces and collapse consecutive empty lines to save prompt input tokens."""
    out: list[str] = []
    prev_blank = False
    for raw in code.splitlines():
        stripped = raw.rstrip()
        if not stripped:
            if not prev_blank:
                out.append("")
            prev_blank = True
        else:
            out.append(stripped)
            prev_blank = False
    return "\n".join(out).strip()


def _strip_markdown_fences(text: str) -> str:
    """Remove accidental markdown code fences from generated code."""
    stripped = text.strip()
    fence_match = re.match(r"^```[A-Za-z0-9_+-]*\s*\n([\s\S]*?)\n?```\s*$", stripped)
    if fence_match:
        return fence_match.group(1).strip("\n")
    return stripped


def _safe_int(value: Any, default: int = 1) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _clamp_score(value: Any) -> int:
    try:
        return max(0, min(100, int(round(float(value)))))
    except (TypeError, ValueError):
        return 0


def _clean_code_token_budget(thinking_level: str) -> int:
    if thinking_level == "LOW":
        return 16384
    if thinking_level == "MEDIUM":
        return 32768
    return MAX_OUTPUT_TOKENS


def _extract_clean_code_payload(result: dict[str, Any], language: str) -> dict[str, Any]:
    clean_code = compact_code_formatting(
        _strip_markdown_fences(str(result.get("clean_code") or "")),
        language,
    )
    bullets = [str(b).strip() for b in (result.get("why_it_changed") or []) if str(b).strip()]
    return {"clean_code": clean_code, "why_it_changed": bullets[:4]}


def extract_problem_contract(
    problem_statement: str = "",
    question_attachment: dict[str, Any] | None = None,
    original_code: str = "",
    model_name: str | None = None,
    thinking_level: str | None = None,
    usage_collector: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Lock problem specification, constraints, sample tests, and adversarial inputs."""
    resolved_model, _ = normalize_model_choice(model_name)
    # Cap contract extraction at MEDIUM (LOW by default) to minimize reasoning token billing
    req_level = normalize_thinking_level(thinking_level)
    contract_level = "LOW" if req_level == "LOW" else "MEDIUM"

    problem_block = problem_statement.strip() if problem_statement and problem_statement.strip() else "(None pasted; check uploaded file or infer from code.)"
    code_block = _compact_source_whitespace(original_code) if original_code and original_code.strip() else "(Not provided.)"

    prompt = f"""Extract a concise, immutable competitive programming specification ("Problem Contract") from the problem statement, uploaded file, and/or code.
1. Lock exact task, I/O format, constraints, expected complexity, core algorithm, and <=5 critical edge cases.
2. Transcribe any PDF/image question cleanly into `extracted_text`.
3. Extract explicit sample tests (`sample_tests`) if present.
4. Generate 3-5 valid `adversarial_inputs` (stdin strings) covering normal, minimal, negative/zero, and corner cases (or empty list if no stdin).

Problem Statement:
{problem_block}

Code:
{code_block}
"""

    contents = _build_contents_with_attachment(prompt, question_attachment)
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=ProblemContractSchema,
        temperature=0.1,
        max_output_tokens=4096 if contract_level == "LOW" else 8192,
        thinking_config=_build_thinking_config(resolved_model, contract_level),
    )

    try:
        result = _generate_with_location_fallback(
            contents,
            config,
            ProblemContractSchema,
            model_name=resolved_model,
            thinking_level=contract_level,
            usage_collector=usage_collector,
        )
    except (MissingVertexKeyError, VertexClientError):
        raise
    except Exception as exc:
        raise VertexClientError(f"Vertex AI extract_problem_contract failed: {exc}") from exc

    result["edge_cases"] = [str(x).strip() for x in (result.get("edge_cases") or []) if str(x).strip()][:5]
    result["adversarial_inputs"] = [str(x) for x in (result.get("adversarial_inputs") or []) if str(x).strip()][:5]
    result["sample_tests"] = [
        {"input": str(t.get("input") or ""), "expected_output": str(t.get("expected_output") or "")}
        for t in (result.get("sample_tests") or [])
        if str(t.get("input") or "").strip()
    ][:5]
    return result


def audit_code(
    code: str,
    language: str,
    problem_statement: str = "",
    problem_contract: dict[str, Any] | None = None,
    question_attachment: dict[str, Any] | None = None,
    model_name: str | None = None,
    thinking_level: str | None = None,
    usage_collector: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run a strict, stateless forensic competitive-programming plagiarism and topic-alignment audit."""
    resolved_model, _ = normalize_model_choice(model_name)
    active_level = normalize_thinking_level(thinking_level)

    total_lines = max(1, len(code.splitlines()))
    numbered_code = _format_numbered_code(code)
    problem_block = problem_statement.strip() if problem_statement and problem_statement.strip() else "Not provided."
    contract_block = _compact_json(problem_contract) if problem_contract else "Not extracted."

    prompt = f"""Strict AI code plagiarism detector. Score {language} code for LLM tells (ChatGPT/Claude/Gemini/Copilot) vs natural human contest style.
Check: (1) textbook boilerplate/defensive guards, (2) canonical LLM control flow, (3) verbose naming/tutorial comments, (4) human realism (100=human, 0=AI; penalize tidy vertical paragraph spacing), (5) preserves_topic vs problem/contract.
Output flagged_lines using exact 1..{total_lines} line numbers (1-6 strongest lines if risk>25).

Language: {language}
Problem: {problem_block}
Contract: {contract_block}
Code:
{numbered_code}
"""

    contents = prompt if problem_contract else _build_contents_with_attachment(prompt, question_attachment)
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=AuditResultSchema,
        temperature=0.1,
        max_output_tokens=4096 if active_level != "HIGH" else 8192,
        thinking_config=_build_thinking_config(resolved_model, active_level),
    )

    try:
        result = _generate_with_location_fallback(
            contents,
            config,
            AuditResultSchema,
            model_name=resolved_model,
            thinking_level=active_level,
            usage_collector=usage_collector,
        )
    except (MissingVertexKeyError, VertexClientError):
        raise
    except Exception as exc:
        raise VertexClientError(f"Vertex AI audit_code failed: {exc}") from exc

    result["ai_score"] = _clamp_score(result.get("ai_score"))
    cats = result.get("category_scores") or {}
    result["category_scores"] = {
        "syntax_boilerplate": _clamp_score(cats.get("syntax_boilerplate")),
        "logic_predictability": _clamp_score(cats.get("logic_predictability")),
        "comment_naming_tells": _clamp_score(cats.get("comment_naming_tells")),
        "contest_realism": _clamp_score(cats.get("contest_realism")),
    }

    normalized_flags: list[dict[str, Any]] = []
    seen_lines: set[int] = set()
    for item in result.get("flagged_lines") or []:
        line_num = max(1, min(total_lines, _safe_int(item.get("line"), 1)))
        if line_num in seen_lines:
            continue
        seen_lines.add(line_num)
        severity = item.get("severity", "medium")
        if severity not in ("high", "medium"):
            severity = "medium"
        reason = str(item.get("reason") or "").strip() or "AI-typical pattern detected."
        normalized_flags.append({"line": line_num, "severity": severity, "reason": reason})

    result["flagged_lines"] = normalized_flags
    result["mistakes_summary"] = str(result.get("mistakes_summary") or "").strip()
    result["preserves_topic"] = bool(result.get("preserves_topic", True))
    result["topic_drift_reason"] = str(result.get("topic_drift_reason") or "").strip()
    return result


def generate_clean_code(
    original_code: str,
    language: str,
    problem_statement: str,
    audit_feedback: dict[str, Any],
    attempt_number: int,
    previous_attempt: str | None = None,
    previous_mistakes: str | None = None,
    problem_contract: dict[str, Any] | None = None,
    equivalence_feedback: str | None = None,
    retry_better: bool = False,
    model_name: str | None = None,
    thinking_level: str | None = None,
    usage_collector: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Rewrite submission into a complete, compact, human-idiomatic version."""
    resolved_model, _ = normalize_model_choice(model_name)
    active_level = normalize_thinking_level(thinking_level)

    problem_block = problem_statement.strip() if problem_statement and problem_statement.strip() else "Not provided."
    contract_block = _compact_json(problem_contract) if problem_contract else "Follow original submission semantics strictly."
    feedback_json = _compact_json(audit_feedback)
    compact_orig = _compact_source_whitespace(original_code)

    retry_block = ""
    if attempt_number > 1 or retry_better:
        equiv_note = f"\nFIX FAILURE FIRST:\n{equivalence_feedback}\n" if equivalence_feedback else ""
        better_note = "\nQUALITY UPGRADE: Choose a fresher, even cleaner human contest structure.\n" if retry_better else ""
        compact_prev = _compact_source_whitespace(previous_attempt) if previous_attempt else "(none)"
        retry_block = f"""
RETRY (Attempt {attempt_number}):
Prior Attempt:
{compact_prev}
Issues: {previous_mistakes or "(none)"}
{equiv_note}{better_note}Change control-flow/idioms vs original and prior attempt while keeping exact I/O semantics!
"""

    prompt = f"""Rewrite {language} code into a complete, compact, plagiarism-free human contest implementation.
RULES:
1. ZERO TOPIC DRIFT: preserve exact I/O, edge cases, and complexity from Contract/original code.
2. COMPLETE FILE: no omissions or placeholders (`// ...`).
3. STRUCTURAL REDESIGN: change control-flow & language idioms (never just rename variables).
4. STRIP AI TELLS: remove LLM comments, docstrings, Step banners, typing bloat, redundant defensive guards/try-catch.
5. COMPACT STYLE: zero blank lines inside blocks, 2-space indent, short natural names (`n`, `m`, `dp`, `ans`, `cur`, `l`, `r`), tight spacing (`for(int i=0;i<n;i++)`, `cin>>x;`).
6. Raw code in `clean_code` (no ```), plus 3-4 bullets in `why_it_changed`.

Language: {language}
Problem: {problem_block}
Contract: {contract_block}
Audit: {feedback_json}{retry_block}
Original Code:
{compact_orig}
"""

    temperature = 0.35 if (attempt_number == 1 and not retry_better) else 0.55
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=CleanCodeResultSchema,
        temperature=temperature,
        max_output_tokens=_clean_code_token_budget(active_level),
        thinking_config=_build_thinking_config(resolved_model, active_level),
    )

    try:
        result = _generate_with_location_fallback(
            prompt,
            config,
            CleanCodeResultSchema,
            model_name=resolved_model,
            thinking_level=active_level,
            usage_collector=usage_collector,
        )
    except (MissingVertexKeyError, VertexClientError):
        raise
    except Exception as exc:
        raise VertexClientError(f"Vertex AI generate_clean_code failed: {exc}") from exc

    return _extract_clean_code_payload(result, language)


def solve_from_question(
    problem_statement: str,
    language: str,
    problem_contract: dict[str, Any],
    attempt_number: int = 1,
    previous_attempt: str | None = None,
    previous_mistakes: str | None = None,
    equivalence_feedback: str | None = None,
    question_attachment: dict[str, Any] | None = None,
    retry_better: bool = False,
    model_name: str | None = None,
    thinking_level: str | None = None,
    usage_collector: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Synthesize a complete, compact, plagiarism-free human-idiomatic solution from a question."""
    resolved_model, _ = normalize_model_choice(model_name)
    active_level = normalize_thinking_level(thinking_level)

    extracted_txt = str((problem_contract or {}).get("extracted_text") or "").strip()
    problem_block = problem_statement.strip() if problem_statement and problem_statement.strip() else extracted_txt
    contract_block = _compact_json(problem_contract)

    retry_block = ""
    if attempt_number > 1 or retry_better:
        equiv_note = f"\nFIX SAMPLE/LOGIC FAILURE:\n{equivalence_feedback}\n" if equivalence_feedback else ""
        better_note = "\nQUALITY UPGRADE: Write an even cleaner, lower-risk contest solution passing all samples.\n" if retry_better else ""
        compact_prev = _compact_source_whitespace(previous_attempt) if previous_attempt else "(none)"
        retry_block = f"""
RETRY (Attempt {attempt_number}):
Prior Attempt:
{compact_prev}
Feedback: {previous_mistakes or "(none)"}
{equiv_note}{better_note}Use a fresh human-idiomatic approach passing every sample test.
"""

    prompt = f"""Competitive programmer task: write a complete, compact, plagiarism-free human-idiomatic {language} solution.
RULES:
1. COMPLETE RUNNABLE PROGRAM: all imports/headers, fast I/O, helpers, `main()`. Zero placeholders.
2. STRICT CONTRACT MATCH: handle all bounds, 64-bit overflow, edge cases, exact output format.
3. HUMAN CONTEST STYLE: concise natural vars (`n`, `m`, `dp`, `ans`, `cur`, `l`, `r`), zero docstrings/comments/defensive boilerplate.
4. COMPACT FORMATTING: zero blank lines inside functions/loops/conditionals, 2-space indent, tight spacing.
5. Raw {language} code in `clean_code` (no ```), plus 3-4 bullets in `why_it_changed`.

Language: {language}
Problem: {problem_block}
Contract: {contract_block}{retry_block}
"""

    # Cost optimization: avoid re-uploading heavy binary PDF/images once problem_contract already extracted text
    attach_for_call = None if extracted_txt else question_attachment
    contents = _build_contents_with_attachment(prompt, attach_for_call)
    temperature = 0.3 if (attempt_number == 1 and not retry_better) else 0.5
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=CleanCodeResultSchema,
        temperature=temperature,
        max_output_tokens=_clean_code_token_budget(active_level),
        thinking_config=_build_thinking_config(resolved_model, active_level),
    )

    try:
        result = _generate_with_location_fallback(
            contents,
            config,
            CleanCodeResultSchema,
            model_name=resolved_model,
            thinking_level=active_level,
            usage_collector=usage_collector,
        )
    except (MissingVertexKeyError, VertexClientError):
        raise
    except Exception as exc:
        raise VertexClientError(f"Vertex AI solve_from_question failed: {exc}") from exc

    return _extract_clean_code_payload(result, language)
