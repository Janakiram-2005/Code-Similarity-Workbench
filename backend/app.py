"""Flask server, Option-B Admin Auth, Single Team Session Lock, 5-day History, Rate Limiting, and Pipeline API."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any, Callable, Generator

from flask import Flask, Response, jsonify, make_response, request, send_from_directory, stream_with_context
from flask_cors import CORS

from auth_store import (
    ADMIN_COOKIE_NAME,
    ADMIN_SESSION_TTL_SECONDS,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    AccessDeniedError,
    AdminPasscodeError,
    AdminPasscodeNotConfiguredError,
    AllowlistStoreError,
    AuthError,
    QuotaExceededError,
    TeamSessionConflictError,
    add_user_history,
    authorize_user_profile,
    consume_user_quota,
    create_session_token,
    delete_friend,
    delete_user_history,
    dismiss_pending_request,
    get_auth_config,
    heartbeat_team_session,
    is_admin_unlocked,
    list_admin_state,
    list_user_history,
    prune_expired_history,
    release_team_session,
    resolve_current_user,
    submit_access_request,
    update_friend,
    upsert_friend,
    verify_admin_passcode,
    verify_google_token,
)
from heuristics import compute_local_style_score, compute_max_similarity
from rate_limit import RateLimitError, ResponseTTLCache, SlidingWindowRateLimiter
from sandbox import (
    check_completeness,
    get_available_runtimes,
    run_code_on_tests,
    verify_equivalence,
)
from vertex_client import (
    VALID_THINKING_LEVELS,
    MissingVertexKeyError,
    VertexAttachmentError,
    VertexAuthError,
    VertexClientError,
    VertexModelError,
    VertexQuotaError,
    VertexSafetyError,
    VertexTruncationError,
    audit_code,
    extract_problem_contract,
    generate_clean_code,
    get_available_models,
    get_runtime_config,
    inspect_key_status,
    normalize_model_choice,
    normalize_thinking_level,
    probe_vertex_connection,
    solve_from_question,
    summarize_usage,
)

MAX_RETRIES = 3
DEFAULT_THRESHOLD = 30
SUPPORTED_LANGUAGES = {"C++", "Python", "Java", "JavaScript", "C"}

FRIEND_AI_MAX_PER_MIN = 6
FRIEND_AI_COOLDOWN_SEC = 5
ADMIN_AI_MAX_PER_MIN = 15
ADMIN_AI_COOLDOWN_SEC = 2
ADMIN_LOGIN_MAX_ATTEMPTS = 5
ADMIN_LOGIN_WINDOW_SEC = 15 * 60

FRONTEND_DIST_DIR = Path(__file__).resolve().parent.parent / "frontend" / "dist"

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024
CORS(app, supports_credentials=True)

_CANCEL_LOCK = threading.Lock()
_CANCELLED_REQUESTS: set[str] = set()
_ACTIVE_REQUESTS: set[str] = set()
_RATE_LIMITER = SlidingWindowRateLimiter()
_RESPONSE_CACHE = ResponseTTLCache(max_items=128, ttl_seconds=1800)


class PipelineCancelledError(Exception):
    """Raised when an in-flight pipeline is cancelled by the user."""


def _client_ip() -> str:
    fwd = (request.headers.get("X-Forwarded-For") or "").split(",", 1)[0].strip()
    return fwd or (request.remote_addr or "unknown")


def _rate_limit_response(exc: RateLimitError) -> tuple[Response, int]:
    resp = make_response(
        jsonify(
            {
                "error": str(exc),
                "code": exc.code,
                "retry_after": exc.retry_after,
            }
        ),
        429,
    )
    resp.headers["Retry-After"] = str(exc.retry_after)
    return resp, 429


def _ai_limit_params(user: dict[str, Any] | None) -> tuple[str, int, int, int]:
    ident = (user or {}).get("email") or _client_ip()
    if (user or {}).get("role") == "admin":
        return f"ai:{ident}", ADMIN_AI_MAX_PER_MIN, 60, ADMIN_AI_COOLDOWN_SEC
    return f"ai:{ident}", FRIEND_AI_MAX_PER_MIN, 60, FRIEND_AI_COOLDOWN_SEC


def _enforce_ai_rate_limit(user: dict[str, Any]) -> dict[str, int]:
    key, max_req, window_sec, cooldown = _ai_limit_params(user)
    return _RATE_LIMITER.check_and_consume(
        key,
        max_requests=max_req,
        window_seconds=window_sec,
        min_interval_seconds=cooldown,
        code="RATE_LIMITED",
        action_label="AI requests",
        consume=True,
    )


def _peek_ai_rate_limit(user: dict[str, Any] | None) -> dict[str, int] | None:
    if not user:
        return None
    key, max_req, window_sec, cooldown = _ai_limit_params(user)
    info = _RATE_LIMITER.peek(key, max_req, window_sec, min_interval_seconds=cooldown)
    info["cooldown_seconds"] = cooldown
    return info


def _register_request(request_id: str | None) -> Callable[[], bool]:
    """Track an active request ID and return a cancellation-check callback."""
    req_id = (request_id or "").strip()
    if req_id:
        with _CANCEL_LOCK:
            _CANCELLED_REQUESTS.discard(req_id)
            _ACTIVE_REQUESTS.add(req_id)

    def _is_cancelled() -> bool:
        if not req_id:
            return False
        with _CANCEL_LOCK:
            return req_id in _CANCELLED_REQUESTS

    return _is_cancelled


def _release_request(request_id: str | None) -> None:
    req_id = (request_id or "").strip()
    if req_id:
        with _CANCEL_LOCK:
            _ACTIVE_REQUESTS.discard(req_id)
            _CANCELLED_REQUESTS.discard(req_id)


def _check_cancelled(is_cancelled: Callable[[], bool] | None) -> None:
    if is_cancelled and is_cancelled():
        raise PipelineCancelledError("Operation cancelled by user.")


@app.errorhandler(413)
def handle_payload_too_large(_exc: Any) -> tuple[Response, int]:
    return jsonify({"error": "Uploaded payload exceeds the 16 MB limit.", "code": "PAYLOAD_TOO_LARGE"}), 413


@app.errorhandler(404)
def handle_not_found(_exc: Any) -> tuple[Response, int]:
    return jsonify({"error": "Requested API endpoint was not found.", "code": "NOT_FOUND"}), 404


@app.errorhandler(405)
def handle_method_not_allowed(_exc: Any) -> tuple[Response, int]:
    return jsonify({"error": "HTTP method not allowed on this endpoint.", "code": "METHOD_NOT_ALLOWED"}), 405


def _normalize_language(raw_language: Any) -> str:
    language = str(raw_language or "C++").strip() or "C++"
    if language not in SUPPORTED_LANGUAGES:
        lookup = {lang.lower(): lang for lang in SUPPORTED_LANGUAGES}
        language = lookup.get(language.lower(), language)
    return language


def _parse_threshold(raw_threshold: Any) -> int:
    try:
        threshold = int(raw_threshold if raw_threshold is not None else DEFAULT_THRESHOLD)
    except (TypeError, ValueError) as exc:
        raise ValueError("threshold must be an integer between 0 and 100.") from exc
    return max(0, min(100, threshold))


def _attachment_fingerprint(attachment: dict[str, Any] | None) -> str:
    if not attachment or not isinstance(attachment, dict):
        return ""
    raw = str(attachment.get("data_base64") or "")
    name = str(attachment.get("filename") or "")
    return hashlib.sha256(f"{name}:{raw[:2048]}:{len(raw)}".encode("utf-8")).hexdigest()[:16]


def _parse_judge_payload(
    data: dict[str, Any],
    require_code: bool = True,
) -> tuple[str, str, str, int, dict[str, Any] | None, str, str]:
    """Validate and normalize request parameters including model & thinking_level."""
    if not isinstance(data, dict):
        raise ValueError("Request body must be a JSON object.")

    code = str(data.get("code") or "")
    if require_code and not code.strip():
        raise ValueError("Please provide non-empty code to audit.")

    language = _normalize_language(data.get("language"))
    problem_statement = str(data.get("problem_statement") or "").strip()
    threshold = _parse_threshold(data.get("threshold"))

    attachment = data.get("question_attachment")
    if attachment is not None and not isinstance(attachment, dict):
        raise ValueError("question_attachment must be an object when provided.")

    if not require_code and not problem_statement and not attachment:
        raise ValueError("Please paste a problem statement or upload a question file.")

    model_id, _ = normalize_model_choice(data.get("model"))
    thinking_level = normalize_thinking_level(data.get("thinking_level"))
    return code, language, problem_statement, threshold, attachment, model_id, thinking_level


def _evaluate_original(
    code: str,
    language: str,
    problem_statement: str,
    problem_contract: dict[str, Any] | None = None,
    question_attachment: dict[str, Any] | None = None,
    model_name: str | None = None,
    thinking_level: str | None = None,
    usage_collector: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run stateless Vertex AI audit and local style heuristics on source code."""
    original_audit = audit_code(
        code,
        language,
        problem_statement,
        problem_contract=problem_contract,
        question_attachment=question_attachment,
        model_name=model_name,
        thinking_level=thinking_level,
        usage_collector=usage_collector,
    )
    original_style = compute_local_style_score(code, language)
    original_hybrid = round(0.75 * original_audit["ai_score"] + 0.25 * original_style["style_score"])
    return {
        "hybrid_score": original_hybrid,
        "ai_score": original_audit["ai_score"],
        "style_score": original_style["style_score"],
        "style_signals": original_style["signals"],
        "audit": original_audit,
    }


def _build_local_fallback_audit(
    style_result: dict[str, Any],
    issues: list[str],
    preserves_topic: bool = True,
) -> dict[str, Any]:
    """Synthesize local audit metrics without calling Vertex when equivalence/compile already failed."""
    style_score = int(style_result.get("style_score") or 50)
    return {
        "ai_score": min(100, max(40, style_score + 25)),
        "category_scores": {
            "syntax_boilerplate": style_score,
            "logic_predictability": 60,
            "comment_naming_tells": style_score,
            "contest_realism": max(0, 100 - style_score),
        },
        "flagged_lines": [],
        "mistakes_summary": f"Skipped remote audit to save API cost because local checks failed: {'; '.join(issues)}",
        "preserves_topic": preserves_topic,
        "topic_drift_reason": "; ".join(issues) if not preserves_topic else "",
    }


def _is_valid_existing_original(obj: Any) -> bool:
    """Check whether a client-supplied cached original audit payload is structurally intact."""
    return (
        isinstance(obj, dict)
        and isinstance(obj.get("hybrid_score"), (int, float))
        and isinstance(obj.get("audit"), dict)
        and isinstance(obj["audit"].get("mistakes_summary"), str)
    )


def _safe_extract_contract(
    problem_statement: str,
    question_attachment: dict[str, Any] | None,
    original_code: str = "",
    model_name: str | None = None,
    thinking_level: str | None = None,
    usage_collector: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Extract problem invariants & tests with response cache deduplication."""
    cache_key = _RESPONSE_CACHE.build_key(
        "contract",
        {
            "m": model_name or "",
            "lvl": "LOW" if thinking_level == "LOW" else "MEDIUM",
            "ps": problem_statement.strip(),
            "att": _attachment_fingerprint(question_attachment),
            "code": "" if problem_statement.strip() else original_code.strip()[:4000],
        },
    )
    cached = _RESPONSE_CACHE.get(cache_key)
    if cached is not None:
        return cached

    try:
        contract = extract_problem_contract(
            problem_statement=problem_statement,
            question_attachment=question_attachment,
            original_code=original_code,
            model_name=model_name,
            thinking_level=thinking_level,
            usage_collector=usage_collector,
        )
        if contract:
            _RESPONSE_CACHE.set(cache_key, contract)
        return contract
    except (MissingVertexKeyError, VertexAuthError, VertexQuotaError, VertexModelError):
        raise
    except VertexClientError:
        if question_attachment:
            raise
        return None
    except Exception:
        return None


def _persist_history_from_result(
    user_email: str | None,
    result: dict[str, Any],
    original_code: str,
    problem_statement: str,
) -> dict[str, Any] | None:
    """Auto-save completed run into user's 5-day history without failing the pipeline on IO issues."""
    if not user_email:
        return None
    try:
        mode = result.get("mode") or "audit"
        best = result.get("best_attempt") or {}
        orig = result.get("original") or {}
        clean_code = best.get("code") or (original_code if not result.get("needs_regeneration") and mode != "question_solve" else "")
        saved_mode = "solve" if mode == "question_solve" else ("audit" if result.get("audited_only") else "regenerate")
        entry = add_user_history(
            user_email,
            {
                "mode": saved_mode,
                "title": (result.get("contract") or {}).get("title") or "",
                "language": result.get("language") or "C++",
                "model": result.get("model") or "",
                "thinking_level": result.get("thinking_level") or "LOW",
                "problem_statement": problem_statement or (result.get("contract") or {}).get("extracted_text") or "",
                "original_code": original_code,
                "clean_code": clean_code,
                "original_score": orig.get("hybrid_score"),
                "clean_score": best.get("hybrid_score") if best else orig.get("hybrid_score"),
                "threshold": result.get("threshold"),
                "passed": result.get("passed"),
                "why_it_changed": best.get("why_it_changed") or [],
            },
        )
        return entry
    except Exception:
        return None


def _make_cache_key(mode: str, model_id: str, active_level: str, language: str, threshold: int, force: bool, problem_statement: str, attachment: dict[str, Any] | None, code: str) -> str:
    return _RESPONSE_CACHE.build_key(
        mode,
        {
            "m": model_id,
            "lvl": active_level,
            "lang": language,
            "th": threshold if mode != "audit" else 0,
            "force": force if mode == "regenerate" else False,
            "ps": problem_statement.strip(),
            "att": _attachment_fingerprint(attachment),
            "code": code.strip(),
        },
    )


def _charge_quota_if_miss(
    user: dict[str, Any] | None,
    is_bypass: bool,
    cache_key: str,
) -> tuple[Response, int] | None:
    """Charge daily friend quota ONLY when a request is not already satisfied by cache."""
    if _RESPONSE_CACHE.get(cache_key) is not None:
        return None
    if not user or is_bypass:
        return None
    try:
        consume_user_quota(user["email"])
        return None
    except QuotaExceededError as exc:
        return jsonify({"error": str(exc), "code": "QUOTA_EXCEEDED"}), 429
    except AccessDeniedError as exc:
        return jsonify({"error": str(exc), "code": "FORBIDDEN"}), 403


def _run_audit_only_pipeline(
    code: str,
    language: str,
    problem_statement: str,
    threshold: int,
    question_attachment: dict[str, Any] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    model_name: str | None = None,
    thinking_level: str | None = None,
    existing_contract: dict[str, Any] | None = None,
    user_email: str | None = None,
) -> Generator[dict[str, Any], None, None]:
    """Yield status and final result for strict AI audit without regeneration."""
    _check_cancelled(is_cancelled)
    model_id, _ = normalize_model_choice(model_name)
    active_level = normalize_thinking_level(thinking_level)
    usage_log: list[dict[str, Any]] = []

    cache_key = _make_cache_key("audit", model_id, active_level, language, threshold, False, problem_statement, question_attachment, code)
    cached_orig = _RESPONSE_CACHE.get(cache_key)
    if cached_orig is not None:
        result = {
            "mode": "student_audit",
            "threshold": threshold,
            "language": language,
            "model": model_id,
            "thinking_level": active_level,
            "original": cached_orig["original"],
            "contract": existing_contract or cached_orig.get("contract"),
            "audited_only": True,
            "needs_regeneration": cached_orig["original"]["hybrid_score"] > threshold,
            "passed": cached_orig["original"]["hybrid_score"] <= threshold,
            "passed_attempt": None,
            "attempts": [],
            "best_attempt": None,
            "usage": summarize_usage([], cache_hit=True),
        }
        entry = _persist_history_from_result(user_email, result, code, problem_statement)
        if entry:
            result["history_id"] = entry["id"]
        yield {"event": "complete", "result": result}
        return

    contract = existing_contract if isinstance(existing_contract, dict) else None
    effective_problem = problem_statement

    if question_attachment and not contract:
        yield {
            "event": "status",
            "stage": "extracting_contract",
            "message": f"Reading question via {model_id} ({active_level})...",
        }
        contract = _safe_extract_contract(
            problem_statement,
            question_attachment,
            code,
            model_name=model_id,
            thinking_level=active_level,
            usage_collector=usage_log,
        )
        _check_cancelled(is_cancelled)
        if contract and contract.get("extracted_text") and not effective_problem:
            effective_problem = contract["extracted_text"]

    yield {
        "event": "status",
        "stage": "auditing_original",
        "message": f"Auditing code with {model_id} · Thinking: {active_level}...",
    }

    original_payload = _evaluate_original(
        code,
        language,
        effective_problem,
        problem_contract=contract,
        question_attachment=question_attachment,
        model_name=model_id,
        thinking_level=active_level,
        usage_collector=usage_log,
    )
    _check_cancelled(is_cancelled)
    _RESPONSE_CACHE.set(cache_key, {"original": original_payload, "contract": contract})

    original_hybrid = original_payload["hybrid_score"]
    result = {
        "mode": "student_audit",
        "threshold": threshold,
        "language": language,
        "model": model_id,
        "thinking_level": active_level,
        "original": original_payload,
        "contract": contract,
        "audited_only": True,
        "needs_regeneration": original_hybrid > threshold,
        "passed": original_hybrid <= threshold,
        "passed_attempt": None,
        "attempts": [],
        "best_attempt": None,
        "usage": summarize_usage(usage_log, cache_hit=False),
    }
    entry = _persist_history_from_result(user_email, result, code, effective_problem)
    if entry:
        result["history_id"] = entry["id"]

    yield {"event": "complete", "result": result}


def _pick_best_attempt(attempts: list[dict[str, Any]]) -> dict[str, Any]:
    """Select the strongest attempt, strictly prioritizing verified on-topic code."""
    return min(
        attempts,
        key=lambda item: (
            not (item.get("verification") or {}).get("logic_ok", True),
            item.get("hybrid_score", 100),
            item.get("attempt_number", 1),
        ),
    )


def _seed_retry_state(
    previous_attempts: list[dict[str, Any]] | None,
    retry_for_better: bool,
    threshold: int,
    fallback_audit: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any] | None, str | None, str | None, str | None, int, int]:
    """Initialize retry state from prior attempts when judge requests Retry Better."""
    seeded = [a for a in (previous_attempts or []) if isinstance(a, dict) and isinstance(a.get("code"), str)]
    if not retry_for_better or not seeded:
        return [], [], fallback_audit, None, None, None, 1, threshold

    prev_best = _pick_best_attempt(seeded)
    prev_score = int(prev_best.get("hybrid_score", threshold))
    prev_summary = (prev_best.get("audit") or {}).get("mistakes_summary") or ""
    prev_issues = "; ".join((prev_best.get("verification") or {}).get("issues") or [])
    mistakes_note = (
        f"Quality retry requested (previous best scored {prev_score}%). "
        f"Produce an even cleaner, lower-risk, more human-idiomatic implementation. {prev_summary}"
    ).strip()
    stricter_target = min(threshold, max(10, prev_score - 5))
    return (
        seeded,
        [a["code"] for a in seeded],
        prev_best.get("audit") or fallback_audit,
        prev_best.get("code"),
        mistakes_note,
        prev_issues or None,
        len(seeded) + 1,
        stricter_target,
    )


def _run_regenerate_pipeline(
    code: str,
    language: str,
    problem_statement: str,
    threshold: int,
    existing_original: dict[str, Any] | None = None,
    force: bool = False,
    question_attachment: dict[str, Any] | None = None,
    existing_contract: dict[str, Any] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    previous_attempts: list[dict[str, Any]] | None = None,
    retry_for_better: bool = False,
    model_name: str | None = None,
    thinking_level: str | None = None,
    user_email: str | None = None,
) -> Generator[dict[str, Any], None, None]:
    """Yield live pipeline status events followed by the final clean rewrite result."""
    _check_cancelled(is_cancelled)
    model_id, _ = normalize_model_choice(model_name)
    active_level = normalize_thinking_level(thinking_level)
    usage_log: list[dict[str, Any]] = []

    if not retry_for_better and not _is_valid_existing_original(existing_original):
        regen_cache_key = _RESPONSE_CACHE.build_key(
            "regenerate",
            {
                "m": model_id,
                "lvl": active_level,
                "lang": language,
                "th": threshold,
                "force": force,
                "ps": problem_statement.strip(),
                "att": _attachment_fingerprint(question_attachment),
                "code": code.strip(),
            },
        )
        cached_full = _RESPONSE_CACHE.get(regen_cache_key)
        if cached_full is not None:
            cached_out = dict(cached_full)
            cached_out["usage"] = summarize_usage([], cache_hit=True)
            entry = _persist_history_from_result(user_email, cached_out, code, problem_statement)
            if entry:
                cached_out["history_id"] = entry["id"]
            yield {"event": "complete", "result": cached_out}
            return
    else:
        regen_cache_key = ""

    contract = existing_contract if isinstance(existing_contract, dict) else None
    effective_problem = problem_statement

    if _is_valid_existing_original(existing_original):
        original_payload = existing_original
    else:
        yield {
            "event": "status",
            "stage": "auditing_original",
            "message": f"Auditing submission ({model_id} · {active_level})...",
        }
        original_payload = _evaluate_original(
            code,
            language,
            effective_problem,
            problem_contract=contract,
            question_attachment=question_attachment,
            model_name=model_id,
            thinking_level=active_level,
            usage_collector=usage_log,
        )
        _check_cancelled(is_cancelled)

    original_hybrid = original_payload["hybrid_score"]
    original_audit = original_payload["audit"]

    if not force and original_hybrid <= threshold:
        result = {
            "mode": "student_audit",
            "threshold": threshold,
            "language": language,
            "model": model_id,
            "thinking_level": active_level,
            "original": original_payload,
            "contract": contract,
            "audited_only": False,
            "needs_regeneration": False,
            "passed": True,
            "passed_attempt": None,
            "attempts": [],
            "best_attempt": None,
            "usage": summarize_usage(usage_log, cache_hit=False),
        }
        if regen_cache_key:
            _RESPONSE_CACHE.set(regen_cache_key, result)
        entry = _persist_history_from_result(user_email, result, code, effective_problem)
        if entry:
            result["history_id"] = entry["id"]
        yield {"event": "complete", "result": result}
        return

    if not contract:
        _check_cancelled(is_cancelled)
        yield {
            "event": "status",
            "stage": "extracting_contract",
            "message": "Locking algorithm invariants & generating equivalence test inputs...",
        }
        contract = _safe_extract_contract(
            effective_problem,
            question_attachment,
            code,
            model_name=model_id,
            thinking_level=active_level,
            usage_collector=usage_log,
        )
        _check_cancelled(is_cancelled)

    if contract and contract.get("extracted_text") and not effective_problem:
        effective_problem = contract["extracted_text"]

    test_inputs: list[str] = []
    if contract:
        test_inputs.extend(
            t["input"] for t in (contract.get("sample_tests") or []) if t.get("input")
        )
        test_inputs.extend(contract.get("adversarial_inputs") or [])

    (
        attempts,
        prior_codes,
        latest_audit,
        previous_attempt_code,
        previous_mistakes,
        last_equiv_feedback,
        start_attempt_num,
        target_threshold,
    ) = _seed_retry_state(previous_attempts, retry_for_better, threshold, original_audit)

    for offset in range(MAX_RETRIES):
        attempt_number = start_attempt_num + offset
        _check_cancelled(is_cancelled)
        prev_score = original_hybrid if not attempts else attempts[-1]["hybrid_score"]
        yield {
            "event": "status",
            "stage": "generating",
            "attempt": attempt_number,
            "message": (
                f"Retrying for better result via {model_id} ({active_level}) — Try {attempt_number} (target <= {target_threshold}%)..."
                if retry_for_better
                else f"Risk {prev_score}% > {threshold}% — Generating clean version via {model_id} ({active_level}) Attempt {offset + 1}/{MAX_RETRIES}..."
            ),
        }

        generated = generate_clean_code(
            original_code=code,
            language=language,
            problem_statement=effective_problem,
            audit_feedback=latest_audit,
            attempt_number=attempt_number,
            previous_attempt=previous_attempt_code,
            previous_mistakes=previous_mistakes,
            problem_contract=contract,
            equivalence_feedback=last_equiv_feedback,
            retry_better=retry_for_better,
            model_name=model_id,
            thinking_level=active_level,
            usage_collector=usage_log,
        )
        _check_cancelled(is_cancelled)
        clean_code = generated["clean_code"]
        why_it_changed = generated["why_it_changed"]

        yield {
            "event": "status",
            "stage": "auditing_attempt",
            "attempt": attempt_number,
            "message": f"Verifying logic equivalence & auditing Try {attempt_number}...",
        }

        completeness = check_completeness(clean_code, language, expect_full_program=False)
        equiv = verify_equivalence(code, clean_code, language, test_inputs)
        attempt_style = compute_local_style_score(clean_code, language)
        orig_sim, max_sim = compute_max_similarity(clean_code, [code, *prior_codes], language)

        local_issues: list[str] = []
        if not completeness["complete"]:
            local_issues.extend(completeness["issues"])
        if not equiv["equivalent"] and equiv.get("mismatch_reason"):
            local_issues.append(equiv["mismatch_reason"])

        # Billing optimization: skip paid LLM audit when local completeness/equivalence already failed
        if local_issues:
            attempt_audit = _build_local_fallback_audit(attempt_style, local_issues, preserves_topic=True)
        else:
            attempt_audit = audit_code(
                clean_code,
                language,
                effective_problem,
                problem_contract=contract,
                question_attachment=question_attachment,
                model_name=model_id,
                thinking_level=active_level,
                usage_collector=usage_log,
            )
            _check_cancelled(is_cancelled)

        attempt_hybrid = round(
            0.60 * attempt_audit["ai_score"]
            + 0.20 * attempt_style["style_score"]
            + 0.20 * max_sim
        )

        preserves_topic = bool(attempt_audit.get("preserves_topic", True))
        topic_drift_reason = str(attempt_audit.get("topic_drift_reason") or "").strip()

        issues = list(local_issues)
        if not preserves_topic:
            issues.append(topic_drift_reason or "Detected algorithmic or I/O topic drift.")

        logic_ok = completeness["complete"] and equiv["equivalent"] and preserves_topic

        attempt_record = {
            "attempt_number": attempt_number,
            "code": clean_code,
            "hybrid_score": attempt_hybrid,
            "ai_score": attempt_audit["ai_score"],
            "style_score": attempt_style["style_score"],
            "style_signals": attempt_style["signals"],
            "structural_similarity": orig_sim,
            "max_similarity": max_sim,
            "audit": attempt_audit,
            "why_it_changed": why_it_changed,
            "verification": {
                "logic_ok": logic_ok,
                "complete": completeness["complete"],
                "completeness_issues": completeness["issues"],
                "equivalence": equiv,
                "preserves_topic": preserves_topic,
                "topic_drift_reason": topic_drift_reason,
                "issues": issues,
            },
        }
        attempts.append(attempt_record)
        prior_codes.append(clean_code)

        if logic_ok and attempt_hybrid <= target_threshold:
            break

        latest_audit = attempt_audit
        previous_attempt_code = clean_code
        previous_mistakes = attempt_audit["mistakes_summary"]
        last_equiv_feedback = "; ".join(issues) if issues else None

    best_attempt = _pick_best_attempt(attempts)
    passed_candidates = [
        a for a in attempts
        if (a.get("verification") or {}).get("logic_ok", True) and a["hybrid_score"] <= threshold
    ]
    passed = len(passed_candidates) > 0
    passed_attempt = best_attempt["attempt_number"] if passed and (best_attempt.get("verification") or {}).get("logic_ok", True) and best_attempt["hybrid_score"] <= threshold else (
        passed_candidates[0]["attempt_number"] if passed_candidates else None
    )

    result = {
        "mode": "student_audit",
        "threshold": threshold,
        "language": language,
        "model": model_id,
        "thinking_level": active_level,
        "original": original_payload,
        "contract": contract,
        "audited_only": False,
        "needs_regeneration": True,
        "passed": passed,
        "passed_attempt": passed_attempt,
        "attempts": attempts,
        "best_attempt": best_attempt,
        "usage": summarize_usage(usage_log, cache_hit=False),
    }
    if regen_cache_key:
        _RESPONSE_CACHE.set(regen_cache_key, result)
    entry = _persist_history_from_result(user_email, result, code, effective_problem)
    if entry:
        result["history_id"] = entry["id"]

    yield {"event": "complete", "result": result}


def _run_solve_from_question_pipeline(
    language: str,
    problem_statement: str,
    threshold: int,
    question_attachment: dict[str, Any] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    existing_contract: dict[str, Any] | None = None,
    previous_attempts: list[dict[str, Any]] | None = None,
    retry_for_better: bool = False,
    model_name: str | None = None,
    thinking_level: str | None = None,
    user_email: str | None = None,
) -> Generator[dict[str, Any], None, None]:
    """Synthesize and verify a full human-idiomatic solution directly from an uploaded/pasted question."""
    _check_cancelled(is_cancelled)
    model_id, _ = normalize_model_choice(model_name)
    active_level = normalize_thinking_level(thinking_level)
    usage_log: list[dict[str, Any]] = []

    if isinstance(existing_contract, dict) and existing_contract.get("problem_summary"):
        contract = existing_contract
    else:
        yield {
            "event": "status",
            "stage": "extracting_contract",
            "message": f"Parsing question constraints via {model_id}...",
        }

        contract = _safe_extract_contract(
            problem_statement=problem_statement,
            question_attachment=question_attachment,
            original_code="",
            model_name=model_id,
            thinking_level=active_level,
            usage_collector=usage_log,
        )
        if not contract:
            contract = extract_problem_contract(
                problem_statement=problem_statement,
                question_attachment=question_attachment,
                original_code="",
                model_name=model_id,
                thinking_level=active_level,
                usage_collector=usage_log,
            )

    _check_cancelled(is_cancelled)
    effective_problem = problem_statement or contract.get("extracted_text") or contract.get("problem_summary", "")
    sample_tests = contract.get("sample_tests") or []

    (
        attempts,
        prior_codes,
        _latest_audit,
        previous_attempt_code,
        previous_mistakes,
        last_equiv_feedback,
        start_attempt_num,
        target_threshold,
    ) = _seed_retry_state(previous_attempts, retry_for_better, threshold)

    for offset in range(MAX_RETRIES):
        attempt_number = start_attempt_num + offset
        _check_cancelled(is_cancelled)
        yield {
            "event": "status",
            "stage": "generating",
            "attempt": attempt_number,
            "message": (
                f"Retrying question solution via {model_id} ({active_level}) Try {attempt_number} (target <= {target_threshold}%)..."
                if retry_for_better
                else f"Synthesizing {language} solution via {model_id} ({active_level}) Attempt {offset + 1}/{MAX_RETRIES}..."
            ),
        }

        generated = solve_from_question(
            problem_statement=effective_problem,
            language=language,
            problem_contract=contract,
            attempt_number=attempt_number,
            previous_attempt=previous_attempt_code,
            previous_mistakes=previous_mistakes,
            equivalence_feedback=last_equiv_feedback,
            question_attachment=question_attachment,
            retry_better=retry_for_better,
            model_name=model_id,
            thinking_level=active_level,
            usage_collector=usage_log,
        )
        _check_cancelled(is_cancelled)
        clean_code = generated["clean_code"]
        why_it_changed = generated["why_it_changed"]

        yield {
            "event": "status",
            "stage": "auditing_attempt",
            "attempt": attempt_number,
            "message": f"Testing sample cases & auditing Try {attempt_number}...",
        }

        completeness = check_completeness(clean_code, language, expect_full_program=True)
        sample_run = run_code_on_tests(clean_code, language, sample_tests)
        samples_ok = (
            not sample_run["executed"]
            or (sample_run["compiled"] and sample_run["passed_count"] == sample_run["total_count"])
        )

        local_issues: list[str] = []
        if not completeness["complete"]:
            local_issues.extend(completeness["issues"])
        if sample_run["executed"] and not sample_run["compiled"]:
            local_issues.append(f"Compilation failed: {sample_run['compile_error']}")
        elif sample_run["executed"] and sample_run["passed_count"] < sample_run["total_count"]:
            failed_details = [
                f"Sample #{idx} expected {r['expected_output']!r}, got {r['stdout']!r}"
                for idx, r in enumerate(sample_run["results"], start=1)
                if not r["matched"]
            ]
            local_issues.extend(failed_details[:2])

        attempt_style = compute_local_style_score(clean_code, language)
        _, max_prior_sim = compute_max_similarity(clean_code, prior_codes, language)

        # Billing optimization: skip LLM audit when local compile/completeness/sample tests fail
        if local_issues:
            attempt_audit = _build_local_fallback_audit(attempt_style, local_issues, preserves_topic=True)
        else:
            attempt_audit = audit_code(
                clean_code,
                language,
                effective_problem,
                problem_contract=contract,
                question_attachment=question_attachment,
                model_name=model_id,
                thinking_level=active_level,
                usage_collector=usage_log,
            )
            _check_cancelled(is_cancelled)

        attempt_hybrid = round(
            0.60 * attempt_audit["ai_score"]
            + 0.20 * attempt_style["style_score"]
            + 0.20 * max_prior_sim
        )

        preserves_topic = bool(attempt_audit.get("preserves_topic", True))
        topic_drift_reason = str(attempt_audit.get("topic_drift_reason") or "").strip()

        issues = list(local_issues)
        if not preserves_topic:
            issues.append(topic_drift_reason or "Solution drifted from the uploaded problem constraints.")

        logic_ok = completeness["complete"] and samples_ok and preserves_topic

        attempt_record = {
            "attempt_number": attempt_number,
            "code": clean_code,
            "hybrid_score": attempt_hybrid,
            "ai_score": attempt_audit["ai_score"],
            "style_score": attempt_style["style_score"],
            "style_signals": attempt_style["signals"],
            "structural_similarity": max_prior_sim,
            "max_similarity": max_prior_sim,
            "audit": attempt_audit,
            "why_it_changed": why_it_changed,
            "verification": {
                "logic_ok": logic_ok,
                "complete": completeness["complete"],
                "completeness_issues": completeness["issues"],
                "sample_run": sample_run,
                "preserves_topic": preserves_topic,
                "topic_drift_reason": topic_drift_reason,
                "issues": issues,
            },
        }
        attempts.append(attempt_record)
        prior_codes.append(clean_code)

        if logic_ok and attempt_hybrid <= target_threshold:
            break

        previous_attempt_code = clean_code
        previous_mistakes = attempt_audit["mistakes_summary"]
        last_equiv_feedback = "; ".join(issues) if issues else None

    best_attempt = _pick_best_attempt(attempts)
    passed_candidates = [
        a for a in attempts
        if (a.get("verification") or {}).get("logic_ok", True) and a["hybrid_score"] <= threshold
    ]
    passed = len(passed_candidates) > 0
    passed_attempt = best_attempt["attempt_number"] if passed and (best_attempt.get("verification") or {}).get("logic_ok", True) and best_attempt["hybrid_score"] <= threshold else (
        passed_candidates[0]["attempt_number"] if passed_candidates else None
    )

    result = {
        "mode": "question_solve",
        "threshold": threshold,
        "language": language,
        "model": model_id,
        "thinking_level": active_level,
        "original": None,
        "contract": contract,
        "audited_only": False,
        "needs_regeneration": True,
        "passed": passed,
        "passed_attempt": passed_attempt,
        "attempts": attempts,
        "best_attempt": best_attempt,
        "usage": summarize_usage(usage_log, cache_hit=False),
    }
    entry = _persist_history_from_result(user_email, result, "", effective_problem)
    if entry:
        result["history_id"] = entry["id"]

    yield {"event": "complete", "result": result}


def _map_exception_to_error(exc: Exception) -> tuple[str, str, int]:
    """Map backend exceptions to structured (code, message, http_status)."""
    if isinstance(exc, RateLimitError):
        return exc.code, str(exc), 429
    if isinstance(exc, PipelineCancelledError):
        return "CANCELLED", str(exc), 499
    if isinstance(exc, MissingVertexKeyError):
        return "MISSING_VERTEX_KEY", str(exc), 400
    if isinstance(exc, VertexAttachmentError):
        return "INVALID_ATTACHMENT", str(exc), 400
    if isinstance(exc, VertexSafetyError):
        return "VERTEX_SAFETY_BLOCKED", str(exc), 422
    if isinstance(exc, VertexTruncationError):
        return "VERTEX_TRUNCATED", str(exc), 502
    if isinstance(exc, VertexAuthError):
        return "VERTEX_AUTH_ERROR", str(exc), 403
    if isinstance(exc, VertexQuotaError):
        return "VERTEX_QUOTA_ERROR", str(exc), 429
    if isinstance(exc, VertexModelError):
        return "VERTEX_MODEL_ERROR", str(exc), 400
    if isinstance(exc, AllowlistStoreError):
        return "STORE_ERROR", str(exc), 502
    if isinstance(exc, VertexClientError):
        return "VERTEX_ERROR", str(exc), 502
    return "INTERNAL_ERROR", f"Unexpected server error: {exc}", 500


def _run_json_pipeline(
    generator: Generator[dict[str, Any], None, None],
    request_id: str | None = None,
) -> tuple[Response, int] | Response:
    """Consume a pipeline generator and return its final JSON result or structured error."""
    try:
        final_result: dict[str, Any] | None = None
        for event in generator:
            if event.get("event") == "complete":
                final_result = event["result"]
        return jsonify(final_result)
    except Exception as exc:
        err_code, msg, status = _map_exception_to_error(exc)
        return jsonify({"error": msg, "code": err_code}), status
    finally:
        _release_request(request_id)


def _stream_pipeline(
    generator: Generator[dict[str, Any], None, None],
    request_id: str | None = None,
) -> Response:
    """Stream pipeline status and result events over Server-Sent Events."""
    def event_stream() -> Generator[str, None, None]:
        try:
            for item in generator:
                yield f"data: {json.dumps(item)}\n\n"
        except PipelineCancelledError as exc:
            yield f"data: {json.dumps({'event': 'cancelled', 'code': 'CANCELLED', 'message': str(exc)})}\n\n"
        except Exception as exc:
            err_code, msg, _ = _map_exception_to_error(exc)
            yield f"data: {json.dumps({'event': 'error', 'code': err_code, 'error': msg})}\n\n"
        finally:
            _release_request(request_id)

    return Response(
        stream_with_context(event_stream()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


def _is_local_dev_bypass() -> bool:
    """Allow local-only admin identity when GOOGLE_CLIENT_ID is unset on localhost."""
    cfg = get_auth_config()
    if cfg["google_client_id"] or cfg["is_cloud_run"]:
        return False
    host = (request.host or "").split(":", 1)[0].lower()
    remote = (request.remote_addr or "").lower()
    return host in ("localhost", "127.0.0.1") and remote in ("127.0.0.1", "::1", "localhost")


def _current_authenticated_user() -> tuple[dict[str, Any] | None, bool]:
    """Return (user_dict, is_local_dev_bypass)."""
    if _is_local_dev_bypass():
        cfg = get_auth_config()
        return {
            "email": cfg["admin_email"] or "local-admin@localhost",
            "name": "Local Admin",
            "picture": "",
            "role": "admin",
            "local_dev": True,
        }, True
    user = resolve_current_user(request.cookies.get(SESSION_COOKIE_NAME))
    return user, False


def _require_user(
    consume_quota: bool = False,
    enforce_rate_limit: bool = False,
) -> tuple[dict[str, Any] | None, tuple[Response, int] | None]:
    """Verify user session, rate limits, and optional daily quota for protected endpoints."""
    cfg = get_auth_config()
    user, is_bypass = _current_authenticated_user()
    if not user:
        if not cfg["google_client_id"]:
            return None, (
                jsonify({
                    "error": "GOOGLE_CLIENT_ID is not configured on this server.",
                    "code": "AUTH_NOT_CONFIGURED",
                }),
                503,
            )
        return None, (
            jsonify({
                "error": "Sign in required (or your team session timed out / was ended by Admin).",
                "code": "UNAUTHORIZED",
            }),
            401,
        )

    if enforce_rate_limit:
        try:
            _enforce_ai_rate_limit(user)
        except RateLimitError as exc:
            return None, _rate_limit_response(exc)

    if consume_quota and not is_bypass:
        try:
            consume_user_quota(user["email"])
        except QuotaExceededError as exc:
            return None, (jsonify({"error": str(exc), "code": "QUOTA_EXCEEDED"}), 429)
        except AccessDeniedError as exc:
            return None, (jsonify({"error": str(exc), "code": "FORBIDDEN"}), 403)
    return user, None


def _require_admin() -> tuple[dict[str, Any] | None, tuple[Response, int] | None]:
    """Option B: Require Google Admin identity AND valid .env ADMIN_PASSCODE cookie."""
    user, err = _require_user(consume_quota=False, enforce_rate_limit=False)
    if err:
        return None, err
    if not user or user.get("role") != "admin":
        return None, (jsonify({"error": "Admin Google account is required for /admin.", "code": "ADMIN_FORBIDDEN"}), 403)
    cfg = get_auth_config()
    if not cfg["admin_passcode"]:
        return None, (
            jsonify({
                "error": "ADMIN_PASSCODE is not configured in backend environment.",
                "code": "ADMIN_PASSCODE_NOT_CONFIGURED",
            }),
            503,
        )
    if not is_admin_unlocked(user, request.cookies.get(ADMIN_COOKIE_NAME)):
        return None, (
            jsonify({
                "error": "Enter the Admin Passcode from .env to unlock /admin.",
                "code": "ADMIN_PASSCODE_REQUIRED",
            }),
            403,
        )
    return user, None


def _is_https_request() -> bool:
    proto = (request.headers.get("X-Forwarded-Proto") or "").split(",", 1)[0].strip().lower()
    return request.is_secure or proto == "https"


@app.get("/api/auth/session")
def auth_session() -> Response:
    """Return auth state, Option-B admin lock status, model catalog, and rate-limit state."""
    cfg = get_auth_config()
    runtime_cfg = get_runtime_config()
    user, is_bypass = _current_authenticated_user()
    admin_unlocked = is_admin_unlocked(user, request.cookies.get(ADMIN_COOKIE_NAME))
    return jsonify(
        {
            "auth_required": not is_bypass,
            "local_dev_mode": is_bypass,
            "google_client_id": cfg["google_client_id"],
            "user": user,
            "admin_unlocked": admin_unlocked,
            "admin_passcode_configured": bool(cfg["admin_passcode"]),
            "models": get_available_models(),
            "default_model": runtime_cfg["model_name"],
            "default_thinking_level": runtime_cfg["thinking_level"],
            "thinking_levels": list(VALID_THINKING_LEVELS),
            "rate_limit": _peek_ai_rate_limit(user),
            "history_retention_days": 5,
        }
    )


@app.post("/api/auth/google")
def auth_google() -> tuple[Response, int] | Response:
    """Verify Google Sign-In ID token, check admin/allowlist & single team lock, set session cookie."""
    try:
        _RATE_LIMITER.check_and_consume(
            f"auth_google:{_client_ip()}",
            max_requests=20,
            window_seconds=60,
            code="RATE_LIMITED",
            action_label="sign-in attempts",
        )
    except RateLimitError as exc:
        return _rate_limit_response(exc)

    payload = request.get_json(silent=True) or {}
    id_token_str = str(payload.get("id_token") or "").strip()
    try:
        profile = verify_google_token(id_token_str)
        user = authorize_user_profile(
            profile,
            existing_session_cookie=request.cookies.get(SESSION_COOKIE_NAME),
        )
    except TeamSessionConflictError as exc:
        return jsonify(
            {
                "error": str(exc),
                "code": "TEAM_SESSION_ACTIVE",
                "active_email": exc.active_email,
                "started_at": exc.started_at,
                "expires_at": exc.expires_at,
                "remaining_seconds": exc.remaining_seconds,
            }
        ), 423
    except AccessDeniedError as exc:
        return jsonify(
            {
                "error": str(exc),
                "code": "ACCESS_DENIED",
                "email": exc.email,
                "can_request_access": exc.can_request,
                "access_status": exc.status,
            }
        ), 403
    except AuthError as exc:
        return jsonify({"error": str(exc), "code": "AUTH_ERROR"}), 401

    session_val = create_session_token(user)
    resp = make_response(jsonify({"user": user}))
    resp.set_cookie(
        SESSION_COOKIE_NAME,
        session_val,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="Lax",
        secure=_is_https_request(),
        path="/",
    )
    return resp


@app.post("/api/auth/request-access")
def auth_request_access() -> tuple[Response, int] | Response:
    """Submit an authenticated pending access request for admin approval."""
    try:
        _RATE_LIMITER.check_and_consume(
            f"req_access:{_client_ip()}",
            max_requests=5,
            window_seconds=600,
            code="RATE_LIMITED",
            action_label="access requests",
        )
    except RateLimitError as exc:
        return _rate_limit_response(exc)

    payload = request.get_json(silent=True) or {}
    id_token_str = str(payload.get("id_token") or "").strip()
    note = str(payload.get("note") or "").strip()
    try:
        profile = verify_google_token(id_token_str)
        res = submit_access_request(profile, note)
        return jsonify({"status": res["status"], "email": profile["email"]})
    except AuthError as exc:
        return jsonify({"error": str(exc), "code": "AUTH_ERROR"}), 401


@app.post("/api/auth/heartbeat")
def auth_heartbeat() -> tuple[Response, int] | Response:
    """Keep active friend team session alive while workspace tab remains open."""
    res = heartbeat_team_session(request.cookies.get(SESSION_COOKIE_NAME))
    if not res.get("active"):
        return jsonify({"error": "Session ended or timed out.", "code": "UNAUTHORIZED"}), 401
    return jsonify(res)


@app.post("/api/auth/logout")
def auth_logout() -> Response:
    """Release single team session lock (if held by caller) and clear auth/admin cookies."""
    release_team_session(request.cookies.get(SESSION_COOKIE_NAME), force=False)
    resp = make_response(jsonify({"status": "logged_out"}))
    resp.delete_cookie(SESSION_COOKIE_NAME, path="/")
    resp.delete_cookie(ADMIN_COOKIE_NAME, path="/")
    return resp


@app.post("/api/admin/login")
def admin_passcode_login() -> tuple[Response, int] | Response:
    """Option-B Admin unlock: verify Admin Google session AND .env ADMIN_PASSCODE."""
    user, err = _require_user(consume_quota=False, enforce_rate_limit=False)
    if err:
        return err
    if not user or user.get("role") != "admin":
        return jsonify({"error": "Only the Admin Google account can unlock /admin.", "code": "ADMIN_FORBIDDEN"}), 403

    bucket_key = f"admin_login:{_client_ip()}:{user['email']}"
    try:
        _RATE_LIMITER.check_and_consume(
            bucket_key,
            max_requests=ADMIN_LOGIN_MAX_ATTEMPTS,
            window_seconds=ADMIN_LOGIN_WINDOW_SEC,
            min_interval_seconds=2,
            code="ADMIN_RATE_LIMITED",
            action_label="admin passcode attempts",
            consume=True,
        )
    except RateLimitError as exc:
        return _rate_limit_response(exc)

    payload = request.get_json(silent=True) or {}
    passcode = str(payload.get("passcode") or "")
    try:
        admin_cookie_val = verify_admin_passcode(passcode, user["email"])
    except AdminPasscodeNotConfiguredError as exc:
        return jsonify({"error": str(exc), "code": "ADMIN_PASSCODE_NOT_CONFIGURED"}), 503
    except AdminPasscodeError as exc:
        return jsonify({"error": str(exc), "code": "ADMIN_INVALID_PASSCODE"}), 401

    _RATE_LIMITER.reset(bucket_key)
    resp = make_response(jsonify({"admin_unlocked": True, "admin_email": user["email"]}))
    resp.set_cookie(
        ADMIN_COOKIE_NAME,
        admin_cookie_val,
        max_age=ADMIN_SESSION_TTL_SECONDS,
        httponly=True,
        samesite="Lax",
        secure=_is_https_request(),
        path="/",
    )
    return resp


@app.post("/api/admin/logout")
def admin_passcode_logout() -> Response:
    """Lock the Admin panel by clearing the passcode unlock cookie."""
    resp = make_response(jsonify({"admin_unlocked": False}))
    resp.delete_cookie(ADMIN_COOKIE_NAME, path="/")
    return resp


@app.get("/api/admin/users")
def admin_list_users() -> tuple[Response, int] | Response:
    """List allowlisted friends, pending requests, active team session, and stats."""
    _, err = _require_admin()
    if err:
        return err
    try:
        return jsonify(list_admin_state())
    except Exception as exc:
        return jsonify({"error": f"Failed to load allowlist: {exc}", "code": "STORE_ERROR"}), 500


@app.post("/api/admin/release-session")
def admin_release_team_session() -> tuple[Response, int] | Response:
    """Force-end the currently active non-admin team session lock."""
    _, err = _require_admin()
    if err:
        return err
    try:
        released = release_team_session(force=True)
        return jsonify({"released": released, "state": list_admin_state()})
    except Exception as exc:
        return jsonify({"error": f"Failed to release team session: {exc}", "code": "STORE_ERROR"}), 500


@app.post("/api/admin/users")
def admin_add_user() -> tuple[Response, int] | Response:
    """Add or approve a friend email with a daily quota."""
    _, err = _require_admin()
    if err:
        return err
    payload = request.get_json(silent=True) or {}
    email = str(payload.get("email") or "").strip()
    name = str(payload.get("name") or "").strip()
    daily_limit = payload.get("daily_limit")
    try:
        friend = upsert_friend(email, name, int(daily_limit) if daily_limit else None)
        return jsonify({"friend": friend, "state": list_admin_state()})
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "INVALID_REQUEST"}), 400
    except Exception as exc:
        return jsonify({"error": f"Failed to save friend: {exc}", "code": "STORE_ERROR"}), 500


@app.patch("/api/admin/users/<path:email>")
def admin_patch_user(email: str) -> tuple[Response, int] | Response:
    """Update a friend's status (active/paused), daily limit, or display name."""
    _, err = _require_admin()
    if err:
        return err
    payload = request.get_json(silent=True) or {}
    try:
        friend = update_friend(
            email,
            status=payload.get("status"),
            daily_limit=payload.get("daily_limit"),
            name=payload.get("name"),
        )
        return jsonify({"friend": friend, "state": list_admin_state()})
    except KeyError as exc:
        return jsonify({"error": str(exc), "code": "NOT_FOUND"}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "INVALID_REQUEST"}), 400
    except Exception as exc:
        return jsonify({"error": f"Failed to update friend: {exc}", "code": "STORE_ERROR"}), 500


@app.delete("/api/admin/users/<path:email>")
def admin_delete_user(email: str) -> tuple[Response, int] | Response:
    """Remove a friend from the allowlist."""
    _, err = _require_admin()
    if err:
        return err
    try:
        delete_friend(email)
        return jsonify({"state": list_admin_state()})
    except Exception as exc:
        return jsonify({"error": f"Failed to delete friend: {exc}", "code": "STORE_ERROR"}), 500


@app.delete("/api/admin/requests/<path:email>")
def admin_dismiss_request(email: str) -> tuple[Response, int] | Response:
    """Dismiss a pending access request."""
    _, err = _require_admin()
    if err:
        return err
    try:
        dismiss_pending_request(email)
        return jsonify({"state": list_admin_state()})
    except Exception as exc:
        return jsonify({"error": f"Failed to dismiss request: {exc}", "code": "STORE_ERROR"}), 500


@app.get("/api/history")
def get_history() -> tuple[Response, int] | Response:
    """Return signed-in user's own saved code history (auto-pruned after 5 days)."""
    user, err = _require_user(consume_quota=False, enforce_rate_limit=False)
    if err:
        return err
    try:
        entries = list_user_history(user["email"])
        return jsonify({"entries": entries, "retention_days": 5})
    except Exception as exc:
        return jsonify({"error": f"Failed to load history: {exc}", "code": "STORE_ERROR"}), 500


@app.post("/api/history")
def save_history_manual() -> tuple[Response, int] | Response:
    """Manually save current code snippet/output into caller's 5-day history."""
    user, err = _require_user(consume_quota=False, enforce_rate_limit=False)
    if err:
        return err
    payload = request.get_json(silent=True) or {}
    if not str(payload.get("original_code") or "").strip() and not str(payload.get("clean_code") or "").strip():
        return jsonify({"error": "Cannot save empty code to history.", "code": "INVALID_REQUEST"}), 400
    try:
        entry = add_user_history(user["email"], payload)
        return jsonify({"entry": entry, "entries": list_user_history(user["email"])}), 201
    except Exception as exc:
        return jsonify({"error": f"Failed to save history entry: {exc}", "code": "STORE_ERROR"}), 500


@app.delete("/api/history/<entry_id>")
def delete_history_item(entry_id: str) -> tuple[Response, int] | Response:
    """Delete one saved history entry owned by caller."""
    user, err = _require_user(consume_quota=False, enforce_rate_limit=False)
    if err:
        return err
    try:
        deleted = delete_user_history(user["email"], entry_id)
        if not deleted:
            return jsonify({"error": "History item not found or expired.", "code": "NOT_FOUND"}), 404
        return jsonify({"deleted": True, "entries": list_user_history(user["email"])})
    except Exception as exc:
        return jsonify({"error": f"Failed to delete history entry: {exc}", "code": "STORE_ERROR"}), 500


@app.post("/api/cancel")
def cancel_pipeline() -> Response | tuple[Response, int]:
    """Cooperatively cancel an in-flight audit, regeneration, or solve request."""
    _, err = _require_user(consume_quota=False, enforce_rate_limit=False)
    if err:
        return err
    payload = request.get_json(silent=True) or {}
    req_id = str(payload.get("request_id") or "").strip()
    with _CANCEL_LOCK:
        if req_id:
            _CANCELLED_REQUESTS.add(req_id)
            cancelled_count = 1
        else:
            _CANCELLED_REQUESTS.update(_ACTIVE_REQUESTS)
            cancelled_count = len(_ACTIVE_REQUESTS)
    return jsonify({"status": "cancelled", "cancelled_count": cancelled_count})


@app.get("/api/health")
def health() -> Response | tuple[Response, int]:
    """Return server status, model catalog, local runtimes, and optional live API probe."""
    cfg = get_runtime_config()
    key_info = inspect_key_status()
    pruned_count = 0
    try:
        pruned_count = prune_expired_history()
    except Exception:
        pass
    payload: dict[str, Any] = {
        "status": "ok",
        "key_found": key_info["key_found"],
        "key_valid": key_info["key_valid"],
        "key_error": key_info["key_error"],
        "auth_mode": key_info.get("auth_mode", ""),
        "location": cfg["location"],
        "model": cfg["model_name"],
        "thinking_level": cfg["thinking_level"],
        "models": get_available_models(),
        "thinking_levels": list(VALID_THINKING_LEVELS),
        "runtimes": get_available_runtimes(),
        "pruned_expired_history": pruned_count,
    }
    if request.args.get("probe") in ("1", "true", "yes"):
        _, err = _require_user(consume_quota=False, enforce_rate_limit=False)
        if err:
            return err
        requested_model = (request.args.get("model") or "").strip() or None
        payload["api_probe"] = probe_vertex_connection(requested_model)
    return jsonify(payload)


@app.post("/api/extract-question")
def extract_question() -> tuple[Response, int] | Response:
    """Parse an uploaded question file (.txt/.md/.pdf/image) into text and cached contract."""
    user, err = _require_user(consume_quota=False, enforce_rate_limit=True)
    if err:
        return err
    try:
        payload = request.get_json(silent=True) or {}
        _, _, problem_statement, _, attachment, model_id, thinking_level = _parse_judge_payload(payload, require_code=False)
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "INVALID_REQUEST"}), 400

    contract_level = "LOW" if thinking_level == "LOW" else "MEDIUM"
    contract_cache_key = _RESPONSE_CACHE.build_key(
        "contract",
        {
            "m": model_id,
            "lvl": contract_level,
            "ps": problem_statement.strip(),
            "att": _attachment_fingerprint(attachment),
            "code": "",
        },
    )
    quota_err = _charge_quota_if_miss(user, _is_local_dev_bypass(), contract_cache_key)
    if quota_err:
        return quota_err

    try:
        usage_log: list[dict[str, Any]] = []
        contract = _safe_extract_contract(
            problem_statement=problem_statement,
            question_attachment=attachment,
            original_code="",
            model_name=model_id,
            thinking_level=thinking_level,
            usage_collector=usage_log,
        )
        if not contract:
            contract = extract_problem_contract(
                problem_statement=problem_statement,
                question_attachment=attachment,
                original_code="",
                model_name=model_id,
                thinking_level=thinking_level,
                usage_collector=usage_log,
            )
        return jsonify(
            {
                "contract": contract,
                "extracted_text": contract.get("extracted_text", ""),
                "usage": summarize_usage(usage_log, cache_hit=len(usage_log) == 0),
                "rate_limit": _peek_ai_rate_limit(user),
            }
        )
    except Exception as exc:
        err_code, msg, status = _map_exception_to_error(exc)
        return jsonify({"error": msg, "code": err_code}), status


@app.post("/api/audit")
def audit_only() -> tuple[Response, int] | Response:
    """Run strict forensic audit only on submitted code."""
    user, err = _require_user(consume_quota=False, enforce_rate_limit=True)
    if err:
        return err
    try:
        payload = request.get_json(silent=True) or {}
        code, language, problem_statement, threshold, attachment, model_id, thinking_level = _parse_judge_payload(payload)
        existing_contract = payload.get("existing_contract")
        req_id = str(payload.get("request_id") or "").strip() or None
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "INVALID_REQUEST"}), 400

    cache_key = _make_cache_key("audit", model_id, thinking_level, language, threshold, False, problem_statement, attachment, code)
    quota_err = _charge_quota_if_miss(user, _is_local_dev_bypass(), cache_key)
    if quota_err:
        return quota_err

    is_cancelled = _register_request(req_id)
    return _run_json_pipeline(
        _run_audit_only_pipeline(
            code,
            language,
            problem_statement,
            threshold,
            attachment,
            is_cancelled,
            model_name=model_id,
            thinking_level=thinking_level,
            existing_contract=existing_contract,
            user_email=user["email"] if user else None,
        ),
        request_id=req_id,
    )


@app.post("/api/audit/stream")
def audit_only_stream() -> Response | tuple[Response, int]:
    """Stream strict forensic audit events without running regeneration."""
    user, err = _require_user(consume_quota=False, enforce_rate_limit=True)
    if err:
        return err
    try:
        payload = request.get_json(silent=True) or {}
        code, language, problem_statement, threshold, attachment, model_id, thinking_level = _parse_judge_payload(payload)
        existing_contract = payload.get("existing_contract")
        req_id = str(payload.get("request_id") or "").strip() or None
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "INVALID_REQUEST"}), 400

    cache_key = _make_cache_key("audit", model_id, thinking_level, language, threshold, False, problem_statement, attachment, code)
    quota_err = _charge_quota_if_miss(user, _is_local_dev_bypass(), cache_key)
    if quota_err:
        return quota_err

    is_cancelled = _register_request(req_id)
    return _stream_pipeline(
        _run_audit_only_pipeline(
            code,
            language,
            problem_statement,
            threshold,
            attachment,
            is_cancelled,
            model_name=model_id,
            thinking_level=thinking_level,
            existing_contract=existing_contract,
            user_email=user["email"] if user else None,
        ),
        request_id=req_id,
    )


@app.post("/api/regenerate")
def regenerate() -> tuple[Response, int] | Response:
    """Generate and verify clean human-idiomatic rewritten code (up to 3 retries)."""
    user, err = _require_user(consume_quota=False, enforce_rate_limit=True)
    if err:
        return err
    try:
        payload = request.get_json(silent=True) or {}
        code, language, problem_statement, threshold, attachment, model_id, thinking_level = _parse_judge_payload(payload)
        existing_original = payload.get("existing_original")
        existing_contract = payload.get("existing_contract")
        previous_attempts = payload.get("previous_attempts")
        retry_for_better = bool(payload.get("retry_for_better", False))
        force = bool(payload.get("force", False))
        req_id = str(payload.get("request_id") or "").strip() or None
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "INVALID_REQUEST"}), 400

    regen_key = (
        ""
        if (retry_for_better or _is_valid_existing_original(existing_original))
        else _RESPONSE_CACHE.build_key(
            "regenerate",
            {
                "m": model_id,
                "lvl": thinking_level,
                "lang": language,
                "th": threshold,
                "force": force,
                "ps": problem_statement.strip(),
                "att": _attachment_fingerprint(attachment),
                "code": code.strip(),
            },
        )
    )
    quota_err = _charge_quota_if_miss(user, _is_local_dev_bypass(), regen_key)
    if quota_err:
        return quota_err

    is_cancelled = _register_request(req_id)
    return _run_json_pipeline(
        _run_regenerate_pipeline(
            code,
            language,
            problem_statement,
            threshold,
            existing_original=existing_original,
            force=force,
            question_attachment=attachment,
            existing_contract=existing_contract,
            is_cancelled=is_cancelled,
            previous_attempts=previous_attempts,
            retry_for_better=retry_for_better,
            model_name=model_id,
            thinking_level=thinking_level,
            user_email=user["email"] if user else None,
        ),
        request_id=req_id,
    )


@app.post("/api/regenerate/stream")
def regenerate_stream() -> Response | tuple[Response, int]:
    """Stream clean-code regeneration attempts, equivalence checks, and audit scores over SSE."""
    user, err = _require_user(consume_quota=False, enforce_rate_limit=True)
    if err:
        return err
    try:
        payload = request.get_json(silent=True) or {}
        code, language, problem_statement, threshold, attachment, model_id, thinking_level = _parse_judge_payload(payload)
        existing_original = payload.get("existing_original")
        existing_contract = payload.get("existing_contract")
        previous_attempts = payload.get("previous_attempts")
        retry_for_better = bool(payload.get("retry_for_better", False))
        force = bool(payload.get("force", False))
        req_id = str(payload.get("request_id") or "").strip() or None
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "INVALID_REQUEST"}), 400

    regen_key = (
        ""
        if (retry_for_better or _is_valid_existing_original(existing_original))
        else _RESPONSE_CACHE.build_key(
            "regenerate",
            {
                "m": model_id,
                "lvl": thinking_level,
                "lang": language,
                "th": threshold,
                "force": force,
                "ps": problem_statement.strip(),
                "att": _attachment_fingerprint(attachment),
                "code": code.strip(),
            },
        )
    )
    quota_err = _charge_quota_if_miss(user, _is_local_dev_bypass(), regen_key)
    if quota_err:
        return quota_err

    is_cancelled = _register_request(req_id)
    return _stream_pipeline(
        _run_regenerate_pipeline(
            code,
            language,
            problem_statement,
            threshold,
            existing_original=existing_original,
            force=force,
            question_attachment=attachment,
            existing_contract=existing_contract,
            is_cancelled=is_cancelled,
            previous_attempts=previous_attempts,
            retry_for_better=retry_for_better,
            model_name=model_id,
            thinking_level=thinking_level,
            user_email=user["email"] if user else None,
        ),
        request_id=req_id,
    )


@app.post("/api/solve-from-question")
def solve_question_endpoint() -> tuple[Response, int] | Response:
    """Synthesize and verify a full clean solution directly from an uploaded/pasted question."""
    user, err = _require_user(consume_quota=False, enforce_rate_limit=True)
    if err:
        return err
    try:
        payload = request.get_json(silent=True) or {}
        _, language, problem_statement, threshold, attachment, model_id, thinking_level = _parse_judge_payload(payload, require_code=False)
        existing_contract = payload.get("existing_contract")
        previous_attempts = payload.get("previous_attempts")
        retry_for_better = bool(payload.get("retry_for_better", False))
        req_id = str(payload.get("request_id") or "").strip() or None
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "INVALID_REQUEST"}), 400

    quota_err = _charge_quota_if_miss(user, _is_local_dev_bypass(), "__no_cache__")
    if quota_err:
        return quota_err

    is_cancelled = _register_request(req_id)
    return _run_json_pipeline(
        _run_solve_from_question_pipeline(
            language,
            problem_statement,
            threshold,
            attachment,
            is_cancelled,
            existing_contract=existing_contract,
            previous_attempts=previous_attempts,
            retry_for_better=retry_for_better,
            model_name=model_id,
            thinking_level=thinking_level,
            user_email=user["email"] if user else None,
        ),
        request_id=req_id,
    )


@app.post("/api/solve-from-question/stream")
def solve_question_stream() -> Response | tuple[Response, int]:
    """Stream full-code generation and sample-test verification from a question over SSE."""
    user, err = _require_user(consume_quota=False, enforce_rate_limit=True)
    if err:
        return err
    try:
        payload = request.get_json(silent=True) or {}
        _, language, problem_statement, threshold, attachment, model_id, thinking_level = _parse_judge_payload(payload, require_code=False)
        existing_contract = payload.get("existing_contract")
        previous_attempts = payload.get("previous_attempts")
        retry_for_better = bool(payload.get("retry_for_better", False))
        req_id = str(payload.get("request_id") or "").strip() or None
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "INVALID_REQUEST"}), 400

    quota_err = _charge_quota_if_miss(user, _is_local_dev_bypass(), "__no_cache__")
    if quota_err:
        return quota_err

    is_cancelled = _register_request(req_id)
    return _stream_pipeline(
        _run_solve_from_question_pipeline(
            language,
            problem_statement,
            threshold,
            attachment,
            is_cancelled,
            existing_contract=existing_contract,
            previous_attempts=previous_attempts,
            retry_for_better=retry_for_better,
            model_name=model_id,
            thinking_level=thinking_level,
            user_email=user["email"] if user else None,
        ),
        request_id=req_id,
    )


@app.post("/api/judge")
def judge() -> tuple[Response, int] | Response:
    """Audit code and run the up-to-3-retry Evaluator-Optimizer refinement loop."""
    user, err = _require_user(consume_quota=False, enforce_rate_limit=True)
    if err:
        return err
    try:
        payload = request.get_json(silent=True) or {}
        code, language, problem_statement, threshold, attachment, model_id, thinking_level = _parse_judge_payload(payload)
        req_id = str(payload.get("request_id") or "").strip() or None
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "INVALID_REQUEST"}), 400

    regen_key = _RESPONSE_CACHE.build_key(
        "regenerate",
        {
            "m": model_id,
            "lvl": thinking_level,
            "lang": language,
            "th": threshold,
            "force": False,
            "ps": problem_statement.strip(),
            "att": _attachment_fingerprint(attachment),
            "code": code.strip(),
        },
    )
    quota_err = _charge_quota_if_miss(user, _is_local_dev_bypass(), regen_key)
    if quota_err:
        return quota_err

    is_cancelled = _register_request(req_id)
    return _run_json_pipeline(
        _run_regenerate_pipeline(
            code,
            language,
            problem_statement,
            threshold,
            question_attachment=attachment,
            is_cancelled=is_cancelled,
            model_name=model_id,
            thinking_level=thinking_level,
            user_email=user["email"] if user else None,
        ),
        request_id=req_id,
    )


@app.post("/api/judge/stream")
def judge_stream() -> Response | tuple[Response, int]:
    """Stream live Evaluator-Optimizer pipeline events over Server-Sent Events."""
    user, err = _require_user(consume_quota=False, enforce_rate_limit=True)
    if err:
        return err
    try:
        payload = request.get_json(silent=True) or {}
        code, language, problem_statement, threshold, attachment, model_id, thinking_level = _parse_judge_payload(payload)
        req_id = str(payload.get("request_id") or "").strip() or None
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "INVALID_REQUEST"}), 400

    regen_key = _RESPONSE_CACHE.build_key(
        "regenerate",
        {
            "m": model_id,
            "lvl": thinking_level,
            "lang": language,
            "th": threshold,
            "force": False,
            "ps": problem_statement.strip(),
            "att": _attachment_fingerprint(attachment),
            "code": code.strip(),
        },
    )
    quota_err = _charge_quota_if_miss(user, _is_local_dev_bypass(), regen_key)
    if quota_err:
        return quota_err

    is_cancelled = _register_request(req_id)
    return _stream_pipeline(
        _run_regenerate_pipeline(
            code,
            language,
            problem_statement,
            threshold,
            question_attachment=attachment,
            is_cancelled=is_cancelled,
            model_name=model_id,
            thinking_level=thinking_level,
            user_email=user["email"] if user else None,
        ),
        request_id=req_id,
    )


@app.get("/")
@app.get("/<path:subpath>")
def serve_frontend(subpath: str = "") -> Response | tuple[Response, int]:
    """Serve the built React frontend in Cloud Run / production deployments."""
    if subpath.startswith("api/"):
        return jsonify({"error": "Requested API endpoint was not found.", "code": "NOT_FOUND"}), 404
    if FRONTEND_DIST_DIR.is_dir():
        target = FRONTEND_DIST_DIR / subpath
        if subpath and target.is_file():
            return send_from_directory(FRONTEND_DIST_DIR, subpath)
        index_file = FRONTEND_DIST_DIR / "index.html"
        if index_file.is_file():
            return send_from_directory(FRONTEND_DIST_DIR, "index.html")
    return jsonify({"message": "CodeRefactor AI API server running. Run Vite frontend dev server or build frontend/dist."})


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.getenv("PORT") or "5000"), debug=True)
