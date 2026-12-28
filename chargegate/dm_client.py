"""Live Decision Models (reax-1.5 EU-tier) typed-decision adapter.

Never fabricates AI probabilities when the API key is absent or upstream returns 503.
Reports exact upstream headers (model, tier, execution_region, request_id, latency_ms) without synthetic flags.
Zero-retention: request bodies and images are held only in volatile memory for the single HTTP call.
"""

from __future__ import annotations

import base64
import io
import time
from typing import Any

import httpx
from PIL import Image

from chargegate.config import Settings
from chargegate.engine import REASON_SPECS, DisputeInput, RuleAssessment


def validate_pod_image_data_url(
    data_url: str,
    max_bytes: int = 4 * 1024 * 1024,
    max_pixels: int = 2_000_000,
) -> tuple[bool, str]:
    """Validate optional Proof-of-Delivery image data URL against reax-1.5 multimodal limits."""
    if not data_url.startswith("data:image/"):
        return False, "POD image must be a PNG, JPEG, or WebP data URL."
    try:
        header, b64_part = data_url.split(",", 1)
    except ValueError:
        return False, "Malformed image data URL."
    mime = header.split(";")[0].replace("data:", "").lower()
    if mime not in {"image/png", "image/jpeg", "image/jpg", "image/webp"}:
        return False, "Unsupported image format. Please upload PNG, JPEG, or WebP."
    try:
        raw = base64.b64decode(b64_part, validate=True)
    except Exception:
        return False, "Invalid base64 image encoding."
    if len(raw) == 0 or len(raw) > max_bytes:
        return False, f"Image exceeds 4 MiB decoded size limit ({len(raw)} bytes)."
    try:
        with Image.open(io.BytesIO(raw)) as img:
            w, h = img.size
            if w * h > max_pixels:
                return False, f"Image exceeds 2,000,000 pixel limit ({w}x{h} = {w * h:,} px)."
            if (img.format or "").upper() not in {"PNG", "JPEG", "WEBP"}:
                return False, "Decoded image format must be PNG, JPEG, or WebP."
    except Exception:
        return False, "Could not decode image file."
    return True, ""


def build_reax_payload(
    inp: DisputeInput,
    rules: RuleAssessment,
    model: str,
    pod_image_data_url: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build a 3-question typed-decision request for reax-1.5 (text or multimodal)."""
    spec = REASON_SPECS[inp.reason_code]
    state: dict[str, Any] = {
        "platform": inp.platform,
        "card_network": inp.card_network,
        "reason_code": inp.reason_code,
        "card_network_codes": spec.visa_mc_codes,
        "rubric": spec.rubric_guidance,
        "amount": inp.amount,
        "currency": inp.currency,
        "days_to_deadline": inp.days_to_deadline,
        "hard_signals": {
            "avs_match": inp.avs_match,
            "cvv_match": inp.cvv_match,
            "three_ds_authenticated": inp.three_ds_authenticated,
            "tracking_delivered": inp.tracking_delivered,
            "address_match": inp.address_match,
            "policy_disclosed": inp.policy_disclosed,
            "pod_or_signature_attached": inp.pod_or_signature_attached or bool(pod_image_data_url),
            "visa_ce3_qualified": rules.ce3_qualified,
            "ce3_prior_tx_count": inp.ce3_prior_tx_count,
            "ce3_matched_elements": rules.ce3_matched_names,
            "pod_photo_attached": bool(pod_image_data_url),
        },
        "support_communication": inp.support_chat.strip()[:4500] or "(none provided)",
        "usage_and_tracking_logs": inp.usage_and_tracking.strip()[:4500] or "(none provided)",
    }

    questions: dict[str, Any] = {
        "evidence_strength": {
            "type": "noul",
            "instructions": (
                f"Evaluate whether this merchant's evidence package persuasively refutes a "
                f"{inp.reason_code} ({spec.visa_mc_codes}) chargeback under issuer representment rules. "
                "If the support chat shows the merchant missed a timely cancellation or promised a refund, "
                "or if mandatory proof is absent, return low probability."
            ),
            "criteria": {
                "true": "Evidence strongly corroborates the merchant's case, has no self-contradictions, and satisfies card-network representment criteria.",
                "false": "Evidence has critical gaps, lacks verifiable proof, or contradicts the merchant's rebuttal.",
            },
        },
        "critical_gap": {
            "type": "choice",
            "instructions": "Identify the single biggest weakness or remaining gap in this dispute evidence package before submission.",
            "criteria": {
                "none_ready_to_submit": "Evidence directly refutes the dispute with corroborated records and no major gap.",
                "missing_delivery_or_usage_proof": "Missing verified delivery confirmation, POD photo/signature, or post-purchase usage/access logs.",
                "missing_policy_or_consent_proof": "Missing pre-checkout disclosure or customer consent proof for refund/cancellation terms.",
                "contradiction_in_support_chat": "Support transcript contradicts the merchant rebuttal (e.g., valid cancellation ignored or defect acknowledged without resolution).",
                "weak_rebuttal_narrative": "Core facts exist, but rebuttal lacks specific dates, matching identifiers, or explicit tie-back to the reason code.",
            },
        },
        "dispute_outcome": {
            "type": "score",
            "instructions": "Score overall issuer representment win readiness from 0 (almost certain loss) to 4 (compelling evidence).",
            "criteria": [
                "Almost certain loss — clear contradiction in merchant records or zero mandatory proof",
                "Weak — major mandatory evidence missing; submitting as-is is likely to lose",
                "Borderline — partial proof present; merchant should collect missing evidence before submitting",
                "Strong — solid corroborated evidence meeting the reason-code rubric",
                "Compelling — overwhelming corroborated proof (e.g. Visa CE 3.0, 3DS + usage logs, or signed/POD delivery + clear rebuttal)",
            ],
        },
    }

    payload: dict[str, Any] = {
        "model": model,
        "state": state,
        "questions": questions,
    }
    if pod_image_data_url:
        payload["images"] = [pod_image_data_url]
        return "/v1/multimodal", payload
    return "/v1/systemone", payload


async def evaluate_with_reax(
    settings: Settings,
    inp: DisputeInput,
    rules: RuleAssessment,
    pod_image_data_url: str | None = None,
) -> dict[str, Any]:
    """Call live Decision Models EU-tier API (reax-1.5). Never fakes a response."""
    if not settings.dm_api_key:
        return {
            "status": "unconfigured",
            "error": "Decision Models EU API key is not configured on this server.",
        }

    path, payload = build_reax_payload(inp, rules, settings.dm_model, pod_image_data_url)
    url = f"{settings.dm_api_url}{path}"
    headers = {
        "Authorization": f"Bearer {settings.dm_api_key}",
        "Content-Type": "application/json",
        "S1-Region": "eu",
    }

    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=settings.dm_timeout_seconds) as client:
            resp = await client.post(url, json=payload, headers=headers)
    except httpx.TimeoutException:
        return {
            "status": "error",
            "error": "EU inference timed out. Please retry in a few seconds.",
        }
    except httpx.HTTPError as exc:
        return {
            "status": "error",
            "error": f"Upstream connection error ({type(exc).__name__}).",
        }

    elapsed_ms = round((time.perf_counter() - t0) * 1000)
    if resp.status_code == 200:
        data = resp.json()
        try:
            latency_ms = round(float(resp.headers.get("S1-Latency-Ms") or elapsed_ms))
        except (TypeError, ValueError):
            latency_ms = elapsed_ms
        return {
            "status": "ok",
            "model": data.get("model"),
            "model_version": data.get("model_version") or resp.headers.get("S1-Model-Version"),
            "tier": data.get("tier") or resp.headers.get("S1-Region"),
            "execution_region": resp.headers.get("S1-Execution-Region"),
            "request_id": data.get("id") or resp.headers.get("S1-Request-Id"),
            "latency_ms": latency_ms,
            "answers": data.get("answers") or {},
            "usage": data.get("usage") or {},
        }

    if resp.status_code == 503:
        return {
            "status": "capacity_limit",
            "http_status": 503,
            "error": "EU-TEE capacity is momentarily busy (HTTP 503, unbilled). Retry shortly.",
        }
    if resp.status_code == 429:
        return {
            "status": "rate_limited",
            "http_status": 429,
            "error": "Upstream rate limit reached. Please retry in a few seconds.",
        }

    err_msg = f"Upstream returned HTTP {resp.status_code}."
    try:
        body = resp.json()
        if isinstance(body, dict) and isinstance(body.get("error"), dict):
            err_msg = body["error"].get("message") or err_msg
    except Exception:
        pass
    return {
        "status": "error",
        "http_status": resp.status_code,
        "error": err_msg,
    }
