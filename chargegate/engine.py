"""Deterministic card-network rules, Visa CE 3.0 verification, EV gate, and clean issuer dossier export."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Literal

ReasonCode = Literal[
    "fraudulent",
    "product_not_received",
    "product_unacceptable",
    "subscription_canceled",
    "credit_not_processed",
    "duplicate",
]

Platform = Literal["stripe", "shopify"]
CardNetwork = Literal["visa", "mastercard", "amex", "other"]


@dataclass(frozen=True)
class ReasonCodeSpec:
    code: ReasonCode
    label: str
    visa_mc_codes: str
    summary: str
    primary_fields: list[tuple[str, str, str]]  # (check_key, label, exact_stripe_evidence_field)
    rubric_guidance: str


REASON_SPECS: dict[ReasonCode, ReasonCodeSpec] = {
    "fraudulent": ReasonCodeSpec(
        code="fraudulent",
        label="Fraudulent / Unrecognized",
        visa_mc_codes="Visa 10.4 · Mastercard 4837",
        summary="Cardholder claims they did not authorize the payment. Strongest defenses: Visa CE 3.0 prior transactions (Visa 10.4 only), AVS/CVV + 3DS, IP/device linkage, and post-purchase customer usage or communication.",
        primary_fields=[
            (
                "ce3_eligible",
                "Visa CE 3.0 (Visa 10.4 only: >=2 undisputed prior charges 120–365d + >=2 matching elements incl. IP or Device ID)",
                "evidence.enhanced_evidence.visa_compelling_evidence_3",
            ),
            ("avs_cvv_match", "AVS & CVV match recorded at authorization", "evidence.billing_address / evidence.customer_purchase_ip"),
            ("three_ds_or_device", "3D Secure authentication or IP/device continuity", "evidence.customer_purchase_ip"),
            ("delivery_or_usage", "Confirmed delivery to verified address OR active account/service usage logs", "evidence.access_activity_log / evidence.shipping_tracking_number"),
            ("customer_communication", "Direct customer communication acknowledging the account or order", "evidence.customer_communication"),
        ],
        rubric_guidance="For fraudulent disputes (Visa 10.4 / MC 4837), issuers require clear proof tying the legitimate cardholder to the transaction: device/IP continuity, prior undisputed Visa CE 3.0 history, active usage logs, or confirmed delivery to a verified address.",
    ),
    "product_not_received": ReasonCodeSpec(
        code="product_not_received",
        label="Product Not Received (PNR)",
        visa_mc_codes="Visa 13.1 · Mastercard 4855",
        summary="Cardholder claims physical goods or digital services were never delivered. Issuers require carrier delivery confirmation prior to dispute date, address match, or timestamped service access logs.",
        primary_fields=[
            ("tracking_delivered", "Carrier tracking showing Delivered status before dispute date", "evidence.shipping_tracking_number / evidence.shipping_carrier"),
            ("address_match", "Shipping address matches order & verified customer address", "evidence.shipping_address"),
            ("pod_or_signature", "Signed delivery confirmation or Proof-of-Delivery (POD) photo", "evidence.shipping_documentation"),
            ("customer_communication", "Support thread showing delivery status or customer acknowledgment", "evidence.customer_communication"),
        ],
        rubric_guidance="For product_not_received (Visa 13.1 / MC 4855), issuers look for verifiable carrier delivery confirmation to the exact shipping address before the dispute date, ideally with signature or POD photo, or timestamped digital delivery/access logs.",
    ),
    "product_unacceptable": ReasonCodeSpec(
        code="product_unacceptable",
        label="Product Unacceptable / Not as Described",
        visa_mc_codes="Visa 13.3 · Mastercard 4853",
        summary="Cardholder claims the item or service was defective, damaged, or materially different from the description. Issuers check product listing accuracy, disclosed return policy, and merchant resolution attempts.",
        primary_fields=[
            ("policy_disclosed", "Return/refund policy clearly disclosed before checkout", "evidence.refund_policy / evidence.refund_policy_disclosure"),
            ("product_match_proof", "Product description/specs & fulfillment evidence matching delivered item", "evidence.product_description"),
            ("resolution_attempt", "Support log showing merchant offered troubleshooting, replacement, or return path", "evidence.customer_communication"),
            ("delivery_proof", "Delivery confirmation or service fulfillment log", "evidence.shipping_documentation / evidence.service_documentation"),
        ],
        rubric_guidance="For product_unacceptable (Visa 13.3 / MC 4853), issuers weigh whether the merchant accurately described the product/service, clearly disclosed return terms before checkout, and responded constructively to resolve the complaint.",
    ),
    "subscription_canceled": ReasonCodeSpec(
        code="subscription_canceled",
        label="Subscription Canceled",
        visa_mc_codes="Visa 13.2 · Mastercard 4841",
        summary="Cardholder claims recurring billing continued after cancellation. Issuers require checkout recurring-billing consent, cancellation policy disclosure, absence of timely cancellation request, and post-billing usage logs.",
        primary_fields=[
            ("policy_disclosed", "Cancellation & renewal terms disclosed and accepted at checkout", "evidence.cancellation_policy / evidence.cancellation_policy_disclosure"),
            ("no_prior_cancel", "Proof no valid cancellation request was received prior to renewal cutoff", "evidence.cancellation_rebuttal"),
            ("usage_after_billing", "Active login/API/product usage logs after the disputed billing date", "evidence.access_activity_log"),
            ("customer_communication", "Renewal reminder emails & support conversation history", "evidence.customer_communication"),
        ],
        rubric_guidance="For subscription_canceled (Visa 13.2 / MC 4841), issuers strictly require checkout disclosure of renewal/cancellation terms, proof the cardholder did not cancel before the cutoff, and ideally proof the customer continued using the service after the charge.",
    ),
    "credit_not_processed": ReasonCodeSpec(
        code="credit_not_processed",
        label="Credit / Refund Not Processed",
        visa_mc_codes="Visa 13.6 · Mastercard 4860",
        summary="Cardholder claims an expected refund or credit was never issued. Issuers require either proof of refund already issued or clear non-refundable policy acceptance at checkout.",
        primary_fields=[
            ("policy_disclosed", "Refund/cancellation terms clearly disclosed and accepted prior to payment", "evidence.refund_policy / evidence.refund_policy_disclosure"),
            ("refund_rebuttal", "Evidence either refund was already processed (ARN/receipt) or claim violates disclosed terms", "evidence.refund_refusal_explanation"),
            ("customer_communication", "Support messages explaining refund eligibility or credit status", "evidence.customer_communication"),
        ],
        rubric_guidance="For credit_not_processed (Visa 13.6 / MC 4860), issuers require unambiguous pre-checkout refund policy disclosure or proof that the promised credit was already issued to the card.",
    ),
    "duplicate": ReasonCodeSpec(
        code="duplicate",
        label="Duplicate Charge",
        visa_mc_codes="Visa 12.6 · Mastercard 4834",
        summary="Cardholder claims they were billed twice for the same purchase. Issuers require distinct invoices, order IDs, timestamps, or delivered goods/services for each charge.",
        primary_fields=[
            ("distinct_orders", "Separate receipts, order IDs, timestamps, or distinct line items for each charge", "evidence.duplicate_charge_documentation"),
            ("delivery_or_usage", "Fulfillment or usage confirmation covering both transactions", "evidence.shipping_documentation / evidence.access_activity_log"),
            ("customer_communication", "Clarification sent to customer explaining both charges", "evidence.customer_communication"),
        ],
        rubric_guidance="For duplicate disputes (Visa 12.6 / MC 4834), issuers need concrete documentation proving the two charges correspond to distinct orders, billing periods, or delivered items.",
    ),
}


SAMPLE_CASES: dict[str, dict[str, Any]] = {
    "fraudulent_ce3": {
        "title": "SaaS Annual Plan · €289 · Visa Fraudulent (CE 3.0)",
        "badge": "Strong · Likely SUBMIT",
        "platform": "stripe",
        "card_network": "visa",
        "reason_code": "fraudulent",
        "currency": "EUR",
        "amount": 289.0,
        "dispute_fee": 20.0,
        "counter_fee": 20.0,
        "ops_cost": 15.0,
        "days_to_deadline": 11,
        "avs_match": True,
        "cvv_match": True,
        "three_ds_authenticated": False,
        "tracking_delivered": False,
        "address_match": False,
        "policy_disclosed": True,
        "pod_or_signature_attached": False,
        "ce3_prior_tx_count": 2,
        "ce3_match_ip": True,
        "ce3_match_device": True,
        "ce3_match_account": True,
        "ce3_match_email": True,
        "ce3_match_shipping": False,
        "support_chat": (
            "2026-12-03 09:14 UTC — Customer (alex@nordicops.example) emailed support from the billing email on file: "
            "'Hi, can we switch our workspace from monthly to the Annual Pro seat bundle before Q1?' "
            "2026-12-03 09:29 UTC — Support sent upgrade link. Customer replied 'Done, invoice received, thanks!'"
        ),
        "usage_and_tracking": (
            "Account ID acct_9812 created 2026-04-12. Prior undisputed Visa charges on same card fingerprint: "
            "2026-05-12 (€29, settled) and 2026-06-12 (€29, settled) — both within Visa CE 3.0 120–365 day window. "
            "Matching core elements: Login IP 195.201.44.18 (identical across prior charges and 2026-12-03 upgrade), "
            "verified account email alex@nordicops.example, and device fingerprint dev_44a9. "
            "42 authenticated dashboard sessions and 18 API exports logged between 2026-12-04 and 2026-12-21."
        ),
    },
    "pnr_missing_pod": {
        "title": "DTC Physical Order · €185 · Product Not Received (Gap)",
        "badge": "Gap · Likely COLLECT MORE",
        "platform": "shopify",
        "card_network": "mastercard",
        "reason_code": "product_not_received",
        "currency": "EUR",
        "amount": 185.0,
        "dispute_fee": 20.0,
        "counter_fee": 20.0,
        "ops_cost": 15.0,
        "days_to_deadline": 9,
        "avs_match": True,
        "cvv_match": True,
        "three_ds_authenticated": True,
        "tracking_delivered": True,
        "address_match": False,
        "policy_disclosed": True,
        "pod_or_signature_attached": False,
        "ce3_prior_tx_count": 0,
        "ce3_match_ip": False,
        "ce3_match_device": False,
        "ce3_match_account": False,
        "ce3_match_email": False,
        "ce3_match_shipping": False,
        "support_chat": (
            "2026-12-19 — Customer wrote in Shopify Inbox: 'Tracking says delivered on Dec 17, but nothing was in my lobby. "
            "My building requires buzz-in.' No follow-up response from merchant yet; carrier GPS/POD photo not attached yet."
        ),
        "usage_and_tracking": (
            "DHL tracking #0034043419283746 shows status 'Delivered to neighbor / front desk' on 2026-12-17. "
            "Shipping address street matches order, but apartment/unit number was omitted on label and no signature "
            "or Proof-of-Delivery photo has been requested from DHL yet."
        ),
    },
    "sub_weak_accept": {
        "title": "Monthly Subscription · €29 · Canceled (Low EV)",
        "badge": "Weak · Likely ACCEPT",
        "platform": "stripe",
        "card_network": "visa",
        "reason_code": "subscription_canceled",
        "currency": "EUR",
        "amount": 29.0,
        "dispute_fee": 20.0,
        "counter_fee": 20.0,
        "ops_cost": 20.0,
        "days_to_deadline": 6,
        "avs_match": True,
        "cvv_match": True,
        "three_ds_authenticated": False,
        "tracking_delivered": False,
        "address_match": False,
        "policy_disclosed": False,
        "pod_or_signature_attached": False,
        "ce3_prior_tx_count": 0,
        "ce3_match_ip": False,
        "ce3_match_device": False,
        "ce3_match_account": False,
        "ce3_match_email": False,
        "ce3_match_shipping": False,
        "support_chat": (
            "2026-11-28 — Customer emailed support@example: 'Please cancel my subscription before December.' "
            "Ticket was auto-closed due to backlog without confirming cancellation; renewal billed on 2026-12-01."
        ),
        "usage_and_tracking": (
            "Last customer login was 2026-11-25 (6 days before renewal). Zero logins or API activity after 2026-12-01. "
            "Checkout did not record explicit checkbox timestamp for renewal/cancellation policy."
        ),
    },
}


@dataclass
class DisputeInput:
    platform: Platform
    reason_code: ReasonCode
    currency: str
    amount: float
    card_network: CardNetwork = "visa"
    dispute_fee: float = 20.0
    counter_fee: float = 20.0
    ops_cost: float = 15.0
    days_to_deadline: int = 10
    avs_match: bool = False
    cvv_match: bool = False
    three_ds_authenticated: bool = False
    tracking_delivered: bool = False
    address_match: bool = False
    policy_disclosed: bool = False
    pod_or_signature_attached: bool = False
    ce3_prior_tx_count: int = 0
    ce3_match_ip: bool = False
    ce3_match_device: bool = False
    ce3_match_account: bool = False
    ce3_match_email: bool = False
    ce3_match_shipping: bool = False
    support_chat: str = ""
    usage_and_tracking: str = ""
    has_pod_image: bool = False


@dataclass
class CheckItem:
    key: str
    label: str
    status: Literal["pass", "missing", "warn"]
    stripe_field: str
    detail: str
    uplift_hint: str = ""


@dataclass
class RuleAssessment:
    completeness_pct: int
    rule_prior: float
    ce3_qualified: bool
    ce3_matched_names: list[str]
    deadline_urgent: bool
    deadline_expired: bool
    checks: list[CheckItem] = field(default_factory=list)
    missing_critical: list[CheckItem] = field(default_factory=list)
    hard_cap_max_p: float = 0.95
    hard_floor_min_p: float = 0.04


def evaluate_deterministic_rules(inp: DisputeInput) -> RuleAssessment:
    """Run deterministic card-network & Visa CE 3.0 checks prior to AI rubric evaluation."""
    checks: list[CheckItem] = []
    missing_critical: list[CheckItem] = []

    has_support = len(inp.support_chat.strip()) >= 25
    has_usage_or_tracking_text = len(inp.usage_and_tracking.strip()) >= 25
    has_any_text_evidence = has_support or has_usage_or_tracking_text

    matched_elements: list[str] = []
    if inp.ce3_match_ip:
        matched_elements.append("IP address")
    if inp.ce3_match_device:
        matched_elements.append("Device ID/fingerprint")
    if inp.ce3_match_account:
        matched_elements.append("Account ID")
    if inp.ce3_match_email:
        matched_elements.append("Customer email address")
    if inp.ce3_match_shipping:
        matched_elements.append("Shipping address")
    has_primary_ce3_element = inp.ce3_match_ip or inp.ce3_match_device

    ce3_qualified = (
        inp.card_network == "visa"
        and inp.reason_code == "fraudulent"
        and inp.ce3_prior_tx_count >= 2
        and len(matched_elements) >= 2
        and has_primary_ce3_element
        and has_any_text_evidence
    )
    deadline_expired = inp.days_to_deadline <= 0
    deadline_urgent = 0 < inp.days_to_deadline <= 3

    if deadline_expired:
        checks.append(
            CheckItem(
                key="deadline",
                label="Submission deadline window",
                status="missing",
                stripe_field="evidence_details.due_by",
                detail="Dispute deadline has expired (0 days left). Card networks reject late submissions.",
            )
        )
    elif deadline_urgent:
        checks.append(
            CheckItem(
                key="deadline",
                label="Submission deadline window",
                status="warn",
                stripe_field="evidence_details.due_by",
                detail=f"Only {inp.days_to_deadline} day(s) left before issuer cutoff. Submit or gather missing proof immediately.",
            )
        )
    else:
        checks.append(
            CheckItem(
                key="deadline",
                label="Submission deadline window",
                status="pass",
                stripe_field="evidence_details.due_by",
                detail=f"{inp.days_to_deadline} days remaining before submission cutoff.",
            )
        )

    hard_cap = 0.94
    hard_floor = 0.04
    score_points = 0.0
    max_points = 100.0

    if inp.reason_code == "fraudulent":
        if ce3_qualified:
            score_points += 42.0
            hard_floor = max(hard_floor, 0.68)
            checks.append(
                CheckItem(
                    key="ce3",
                    label="Visa Compelling Evidence 3.0 (Visa 10.4)",
                    status="pass",
                    stripe_field="evidence.enhanced_evidence.visa_compelling_evidence_3",
                    detail=(
                        f"Qualified (Visa 10.4): {inp.ce3_prior_tx_count} undisputed prior transactions (120–365d) "
                        f"matching {', '.join(matched_elements)}."
                    ),
                )
            )
        elif inp.card_network != "visa":
            checks.append(
                CheckItem(
                    key="ce3",
                    label="Visa Compelling Evidence 3.0",
                    status="warn",
                    stripe_field="evidence.enhanced_evidence.visa_compelling_evidence_3",
                    detail=f"Not applicable: CE 3.0 applies only to Visa 10.4 disputes (selected network: {inp.card_network.upper()}).",
                )
            )
        else:
            missing_ce3_reason = []
            if inp.ce3_prior_tx_count < 2:
                missing_ce3_reason.append("requires >=2 undisputed prior charges (120–365d)")
            if len(matched_elements) < 2:
                missing_ce3_reason.append("requires >=2 matching core elements")
            if not has_primary_ce3_element:
                missing_ce3_reason.append("at least one matching element must be IP address or Device ID")
            if not has_any_text_evidence:
                missing_ce3_reason.append("attach transaction IDs/logs proving the prior charges")
            checks.append(
                CheckItem(
                    key="ce3",
                    label="Visa Compelling Evidence 3.0 (Visa 10.4)",
                    status="warn",
                    stripe_field="evidence.enhanced_evidence.visa_compelling_evidence_3",
                    detail="Not met: " + "; ".join(missing_ce3_reason) + ".",
                    uplift_hint="Verify whether this Visa customer has 2+ prior undisputed charges (120–365d) sharing IP or Device ID plus one other element.",
                )
            )

        if inp.avs_match and inp.cvv_match:
            score_points += 18.0
            checks.append(CheckItem("avs_cvv", "AVS & CVV verification", "pass", "evidence.billing_address", "Both AVS and CVV matched at authorization."))
        elif inp.avs_match or inp.cvv_match:
            score_points += 9.0
            checks.append(CheckItem("avs_cvv", "AVS & CVV verification", "warn", "evidence.billing_address", "Partial AVS/CVV match only — supplement with IP/device/usage proof."))
        else:
            item = CheckItem("avs_cvv", "AVS & CVV verification", "missing", "evidence.billing_address", "Neither AVS nor CVV match recorded.", "Include AVS/CVV gateway logs from Stripe/Shopify payment metadata.")
            checks.append(item)
            missing_critical.append(item)

        if inp.three_ds_authenticated:
            score_points += 15.0
            checks.append(CheckItem("3ds", "3D Secure authentication", "pass", "evidence.customer_purchase_ip", "3DS authentication present (strong issuer signal / potential liability shift)."))
        else:
            checks.append(CheckItem("3ds", "3D Secure authentication", "warn", "evidence.customer_purchase_ip", "No 3DS authentication recorded; rely on CE 3.0, IP/device continuity, and usage/delivery logs."))

        if has_usage_or_tracking_text or inp.tracking_delivered or inp.has_pod_image:
            score_points += 15.0
            checks.append(CheckItem("usage_delivery", "Usage logs or delivery linkage", "pass", "evidence.access_activity_log", "Corroborating account activity or fulfillment logs supplied."))
        else:
            item = CheckItem("usage_delivery", "Usage logs or delivery linkage", "missing", "evidence.access_activity_log", "No login/IP activity log or delivery proof attached.", "Export timestamped login IPs, device IDs, or carrier delivery logs tying the cardholder to usage.")
            checks.append(item)
            missing_critical.append(item)
            hard_cap = min(hard_cap, 0.48)

        if has_support:
            score_points += 10.0
            checks.append(CheckItem("support_chat", "Customer communication", "pass", "evidence.customer_communication", "Support/email thread supplied for narrative corroboration."))
        else:
            checks.append(CheckItem("support_chat", "Customer communication", "warn", "evidence.customer_communication", "No customer email/chat included.", "Attach any pre- or post-order email confirming the account or purchase."))

    elif inp.reason_code == "product_not_received":
        if inp.tracking_delivered:
            score_points += 40.0
            checks.append(CheckItem("tracking", "Carrier tracking status = Delivered", "pass", "evidence.shipping_tracking_number", "Carrier confirms delivery before dispute date."))
        else:
            item = CheckItem("tracking", "Carrier tracking status = Delivered", "missing", "evidence.shipping_tracking_number", "No confirmed carrier delivery status.", "Attach carrier tracking URL/number showing Delivered before dispute date (or digital access timestamps).")
            checks.append(item)
            missing_critical.append(item)
            hard_cap = min(hard_cap, 0.36)

        if inp.address_match:
            score_points += 25.0
            checks.append(CheckItem("addr_match", "Verified shipping address match", "pass", "evidence.shipping_address", "Delivered destination matches customer's checkout shipping address."))
        else:
            item = CheckItem("addr_match", "Verified shipping address match", "missing", "evidence.shipping_address", "Shipping address match not confirmed.", "Confirm carrier delivered to the exact street & unit number from the checkout invoice.")
            checks.append(item)
            missing_critical.append(item)
            hard_cap = min(hard_cap, 0.58)

        if inp.has_pod_image or inp.pod_or_signature_attached:
            score_points += 20.0
            checks.append(
                CheckItem(
                    "pod",
                    "Signature / POD photo proof",
                    "pass",
                    "evidence.shipping_documentation",
                    "POD photo uploaded or signed delivery confirmation checked." if inp.has_pod_image else "Merchant confirmed signed delivery / POD documentation is attached.",
                )
            )
        else:
            item = CheckItem("pod", "Signature / POD photo proof", "warn", "evidence.shipping_documentation", "No signature confirmation or POD delivery photo attached.", "Request carrier Proof-of-Delivery photo or GPS drop-off confirmation (especially for orders >= €150).")
            checks.append(item)
            missing_critical.append(item)

        if has_support or has_usage_or_tracking_text:
            score_points += 15.0
            checks.append(CheckItem("narrative", "Fulfillment & support record", "pass", "evidence.customer_communication", "Tracking/support context included for issuer review."))
        else:
            item = CheckItem("narrative", "Fulfillment & support record", "missing", "evidence.customer_communication", "Missing tracking notes or customer support transcript.", "Include order confirmation email and full carrier tracking timeline.")
            checks.append(item)
            missing_critical.append(item)

    elif inp.reason_code == "subscription_canceled":
        if inp.policy_disclosed:
            score_points += 35.0
            checks.append(CheckItem("policy", "Cancellation policy disclosed at checkout", "pass", "evidence.cancellation_policy_disclosure", "Recurring billing & cancellation terms disclosed prior to purchase."))
        else:
            item = CheckItem("policy", "Cancellation policy disclosed at checkout", "missing", "evidence.cancellation_policy_disclosure", "Checkout cancellation policy disclosure not confirmed.", "Attach screenshot of checkout renewal terms and customer consent timestamp.")
            checks.append(item)
            missing_critical.append(item)
            hard_cap = min(hard_cap, 0.45)

        if has_usage_or_tracking_text:
            score_points += 35.0
            checks.append(CheckItem("usage_logs", "Post-billing usage / login logs", "pass", "evidence.access_activity_log", "Activity/login log supplied for semantic verification."))
        else:
            item = CheckItem("usage_logs", "Post-billing usage / login logs", "missing", "evidence.access_activity_log", "No post-billing usage logs supplied.", "Export login timestamps, IP addresses, or feature usage after the disputed billing date.")
            checks.append(item)
            missing_critical.append(item)
            hard_cap = min(hard_cap, 0.56)

        if has_support:
            score_points += 30.0
            checks.append(CheckItem("support_chat", "Cancellation rebuttal & support history", "pass", "evidence.cancellation_rebuttal", "Support communication provided to verify whether timely cancellation occurred."))
        else:
            item = CheckItem("support_chat", "Cancellation rebuttal & support history", "warn", "evidence.cancellation_rebuttal", "No support/cancellation ticket log included.", "Include billing reminder emails and confirm no cancellation ticket arrived before renewal cutoff.")
            checks.append(item)
            missing_critical.append(item)

    else:
        if inp.policy_disclosed:
            score_points += 35.0
            checks.append(CheckItem("policy", "Terms / refund policy disclosed", "pass", "evidence.refund_policy_disclosure", "Policy disclosure confirmed prior to checkout."))
        else:
            item = CheckItem("policy", "Terms / refund policy disclosed", "missing", "evidence.refund_policy_disclosure", "No pre-checkout refund/return policy disclosure confirmed.", "Attach checkout screenshot and URL of your published refund/return policy.")
            checks.append(item)
            missing_critical.append(item)
            if inp.reason_code in ("product_unacceptable", "credit_not_processed"):
                hard_cap = min(hard_cap, 0.50)

        if has_support:
            score_points += 35.0
            checks.append(CheckItem("support_chat", "Customer support & resolution history", "pass", "evidence.customer_communication", "Support thread supplied for issuer review."))
        else:
            item = CheckItem("support_chat", "Customer support & resolution history", "missing", "evidence.customer_communication", "No customer communication included.", "Include full email/helpdesk thread showing your response or resolution offer.")
            checks.append(item)
            missing_critical.append(item)

        if has_usage_or_tracking_text or inp.tracking_delivered or inp.has_pod_image:
            score_points += 30.0
            checks.append(CheckItem("fulfillment", "Order / fulfillment / receipt documentation", "pass", "evidence.service_documentation", "Supporting fulfillment or receipt records supplied."))
        else:
            item = CheckItem("fulfillment", "Order / fulfillment / receipt documentation", "missing", "evidence.service_documentation", "No fulfillment, order ID, or usage records provided.", "Attach itemized invoice, product spec page, or delivery confirmation.")
            checks.append(item)
            missing_critical.append(item)

    if deadline_expired:
        hard_cap = 0.05
        score_points = min(score_points, 10.0)

    completeness_pct = max(0, min(100, round((score_points / max_points) * 100)))
    rule_prior = max(0.05, min(0.90, 0.12 + 0.70 * (completeness_pct / 100.0)))
    if ce3_qualified:
        rule_prior = max(rule_prior, 0.76)
    if deadline_expired:
        rule_prior = 0.02

    return RuleAssessment(
        completeness_pct=completeness_pct,
        rule_prior=round(rule_prior, 4),
        ce3_qualified=ce3_qualified,
        ce3_matched_names=matched_elements,
        deadline_urgent=deadline_urgent,
        deadline_expired=deadline_expired,
        checks=checks,
        missing_critical=missing_critical,
        hard_cap_max_p=hard_cap,
        hard_floor_min_p=hard_floor,
    )


def _compute_reachable_p_win(
    inp: DisputeInput,
    rules: RuleAssessment,
    *,
    ai_available: bool,
    has_score_norm: bool,
) -> float:
    """Compute the highest win-readiness score reachable by closing only the flagged closable gaps."""
    if rules.deadline_expired:
        return 0.02
    missing_keys = {c.key for c in rules.missing_critical}
    updates: dict[str, Any] = {}
    if "avs_cvv" in missing_keys:
        updates["avs_match"] = True
        updates["cvv_match"] = True
    if missing_keys & {"usage_delivery", "usage_logs", "fulfillment", "narrative"}:
        if len(inp.usage_and_tracking.strip()) < 25:
            updates["usage_and_tracking"] = "Corroborating usage or fulfillment documentation attached."
    if "tracking" in missing_keys:
        updates["tracking_delivered"] = True
    if "addr_match" in missing_keys:
        updates["address_match"] = True
    if "pod" in missing_keys:
        updates["pod_or_signature_attached"] = True
    if "policy" in missing_keys:
        updates["policy_disclosed"] = True
    if "support_chat" in missing_keys:
        if len(inp.support_chat.strip()) < 25:
            updates["support_chat"] = "Customer support correspondence attached."

    reachable_rules = evaluate_deterministic_rules(replace(inp, **updates)) if updates else rules
    if ai_available:
        best_ai_blend = (0.58 * 1.0 + 0.42 * 0.95) if has_score_norm else 1.0
        raw_reach = 0.65 * best_ai_blend + 0.35 * reachable_rules.rule_prior
        if reachable_rules.ce3_qualified:
            raw_reach = max(raw_reach, 0.76)
        p_reach = max(reachable_rules.hard_floor_min_p, min(reachable_rules.hard_cap_max_p, raw_reach))
    else:
        p_reach = max(0.03, min(reachable_rules.hard_cap_max_p, reachable_rules.rule_prior))
    return round(max(0.02, min(0.95, p_reach)), 3)


def compute_final_decision(
    inp: DisputeInput,
    rules: RuleAssessment,
    ai_result: dict[str, Any] | None,
) -> dict[str, Any]:
    """Combine deterministic rules with live reax-1.5 rubric probabilities into a consistent EV recommendation."""
    spec = REASON_SPECS[inp.reason_code]

    ai_available = bool(ai_result and ai_result.get("status") == "ok")
    p_ai_noul: float | None = None
    p_ai_score_norm: float | None = None
    ai_critical_gap: str | None = None
    ai_gap_confidence: float | None = None

    if ai_available and ai_result is not None:
        answers = ai_result.get("answers", {})
        ev_ans = answers.get("evidence_strength") or {}
        if isinstance(ev_ans.get("noul"), (int, float)):
            p_ai_noul = max(0.0, min(1.0, float(ev_ans["noul"])))
        score_ans = answers.get("dispute_outcome") or {}
        if isinstance(score_ans.get("score"), (int, float)):
            p_ai_score_norm = max(0.05, min(0.95, (float(score_ans["score"]) / 4.0) * 0.90 + 0.05))
        gap_ans = answers.get("critical_gap") or {}
        ai_critical_gap = gap_ans.get("choice")
        if isinstance(gap_ans.get("confidence"), (int, float)):
            ai_gap_confidence = float(gap_ans["confidence"])

    if ai_available and p_ai_noul is not None:
        ai_blend = 0.58 * p_ai_noul + 0.42 * p_ai_score_norm if p_ai_score_norm is not None else p_ai_noul
        raw_p = 0.65 * ai_blend + 0.35 * rules.rule_prior
        if rules.ce3_qualified and ai_blend >= 0.45:
            raw_p = max(raw_p, 0.76)
        if ai_critical_gap == "contradiction_in_support_chat":
            raw_p = min(raw_p, 0.28)
        floor_v = 0.03 if ai_critical_gap == "contradiction_in_support_chat" else rules.hard_floor_min_p
        p_win = max(floor_v, min(rules.hard_cap_max_p, raw_p))
        scoring_source = "rules + reax-1.5 EU-tier rubric"
    else:
        p_win = max(0.03, min(rules.hard_cap_max_p, rules.rule_prior))
        scoring_source = "deterministic_rules_only"

    p_win = round(max(0.02, min(0.95, p_win)), 3)

    expected_recovery = round(p_win * inp.amount, 2)
    incremental_cost = round((1.0 - p_win) * inp.counter_fee + inp.ops_cost, 2)
    ev_net = round(expected_recovery - incremental_cost, 2)
    breakeven_p = round(
        min(1.0, max(0.0, (inp.counter_fee + inp.ops_cost) / max(1.0, inp.amount + inp.counter_fee))),
        3,
    )

    stripe_smart_fee = round(inp.amount * 0.30, 2)
    chargeflow_fee = round(inp.amount * 0.25, 2)
    disputifier_fee = round(min(250.0, inp.amount * 0.20), 2)

    has_blocking_missing = any(c.status == "missing" for c in rules.missing_critical)
    has_closable_gap = bool(rules.missing_critical) or (
        ai_critical_gap not in (None, "none_ready_to_submit", "contradiction_in_support_chat")
    )
    contradiction_flag = ai_critical_gap == "contradiction_in_support_chat"
    unprofitable_even_at_100 = inp.amount <= inp.ops_cost

    # N3 attainability check: when EV <= 0, only recommend collect_more if closing all flagged gaps
    # can actually reach positive net EV under the same scoring formula.
    p_win_reachable = _compute_reachable_p_win(
        inp,
        rules,
        ai_available=bool(ai_available and p_ai_noul is not None),
        has_score_norm=p_ai_score_norm is not None,
    )
    ev_reachable = round(
        p_win_reachable * inp.amount - ((1.0 - p_win_reachable) * inp.counter_fee + inp.ops_cost),
        2,
    )

    if rules.deadline_expired:
        verdict = "accept"
        verdict_label = "ACCEPT LOSS (DEADLINE EXPIRED)"
        verdict_reason = "Submission window has closed. Card networks automatically reject late evidence."
    elif unprofitable_even_at_100:
        verdict = "accept"
        verdict_label = "ACCEPT LOSS"
        verdict_reason = (
            f"Dispute amount ({inp.amount:.2f} {inp.currency}) does not exceed internal ops cost "
            f"({inp.ops_cost:.2f} {inp.currency}), so fighting loses money even at 100% win odds "
            f"(net EV {ev_net:+.2f} {inp.currency})."
        )
    elif contradiction_flag and (p_win < 0.35 or ev_net <= 0):
        verdict = "accept"
        verdict_label = "ACCEPT LOSS"
        if ev_net > 0:
            verdict_reason = (
                f"Support log contradicts the merchant rebuttal (estimated win readiness {round(p_win * 100)}%, "
                f"raw EV {ev_net:+.2f} {inp.currency}). The support-chat contradiction overrides the positive EV — "
                f"contesting an unhonored promise risks issuer rejection and extra fees."
            )
        else:
            verdict_reason = (
                f"Support log contradicts the merchant rebuttal (estimated win readiness {round(p_win * 100)}%, "
                f"net EV {ev_net:+.2f} {inp.currency}). Save ops time and avoid extra countered-dispute fees."
            )
    elif ev_net <= 0 and (not has_closable_gap or ev_reachable <= 0 or inp.days_to_deadline < 2):
        verdict = "accept"
        verdict_label = "ACCEPT LOSS"
        if has_closable_gap and ev_reachable <= 0:
            verdict_reason = (
                f"Expected net EV is negative ({ev_net:+.2f} {inp.currency}) at {round(p_win * 100)}% win readiness "
                f"(break-even requires >= {round(breakeven_p * 100)}%; even closing all gaps peaks at ~{round(p_win_reachable * 100)}% / "
                f"{ev_reachable:+.2f} {inp.currency}). Accepting saves ops time and countered fees."
            )
        else:
            verdict_reason = (
                f"Expected net EV is negative ({ev_net:+.2f} {inp.currency}) at {round(p_win * 100)}% win readiness "
                f"(break-even requires >= {round(breakeven_p * 100)}%). Accepting saves ops time and countered fees."
            )
    elif p_win >= 0.56 and ev_net > 0 and not has_blocking_missing and ai_critical_gap in (None, "none_ready_to_submit", "weak_rebuttal_narrative"):
        verdict = "submit"
        verdict_label = "SUBMIT EVIDENCE NOW"
        verdict_reason = (
            f"Strong evidence package (estimated win readiness {round(p_win * 100)}%, expected net EV +{ev_net:.2f} {inp.currency}). "
            f"Review and paste the clean issuer submission text below before the {inp.days_to_deadline}-day cutoff."
        )
    elif has_closable_gap and inp.days_to_deadline >= 2 and not contradiction_flag and (ev_net > 0 or ev_reachable > 0):
        verdict = "collect_more"
        verdict_label = "COLLECT MISSING PROOF FIRST"
        verdict_reason = (
            f"Estimated win readiness is {round(p_win * 100)}% (EV {ev_net:+.2f} {inp.currency}), and closable evidence gaps "
            f"remain (closing gaps can reach ~{round(p_win_reachable * 100)}% / {ev_reachable:+.2f} {inp.currency}). "
            f"Collect the missing items listed below before your {inp.days_to_deadline}-day cutoff, then re-check."
        )
    elif ev_net > 0 and not contradiction_flag:
        verdict = "submit"
        verdict_label = "SUBMIT WITH CURRENT EVIDENCE"
        if has_closable_gap:
            verdict_reason = (
                f"Expected net EV is positive (+{ev_net:.2f} {inp.currency}) at {round(p_win * 100)}% win readiness "
                f"(break-even {round(breakeven_p * 100)}%), with only {inp.days_to_deadline} day(s) left before cutoff. "
                f"Submit your current evidence now — and add any open items below if you can before the deadline."
            )
        else:
            verdict_reason = (
                f"Expected net EV is positive (+{ev_net:.2f} {inp.currency}) at {round(p_win * 100)}% win readiness "
                f"(break-even {round(breakeven_p * 100)}%), even with moderate win odds. Review and paste the clean "
                f"issuer submission text below before the {inp.days_to_deadline}-day cutoff."
            )
    else:
        verdict = "accept"
        verdict_label = "ACCEPT LOSS"
        verdict_reason = (
            f"Expected net EV ({ev_net:+.2f} {inp.currency}) at {round(p_win * 100)}% win readiness does not justify fighting "
            f"(break-even requires >= {round(breakeven_p * 100)}%)."
        )

    gap_labels = {
        "none_ready_to_submit": "No major rubric gap detected — evidence directly addresses the reason code.",
        "missing_delivery_or_usage_proof": "Missing corroborated delivery confirmation, POD photo, or post-purchase usage logs.",
        "missing_policy_or_consent_proof": "Missing clear pre-checkout disclosure or customer consent proof for refund/cancellation terms.",
        "contradiction_in_support_chat": "Support transcript appears to contradict the merchant rebuttal (e.g., unhonored cancellation or refund promise).",
        "weak_rebuttal_narrative": "Core proof exists, but the rebuttal narrative should explicitly link dates, IDs, and card-network criteria.",
    }
    gap_short = {
        "none_ready_to_submit": "No major gap detected",
        "missing_delivery_or_usage_proof": "Missing delivery or usage proof",
        "missing_policy_or_consent_proof": "Missing policy/consent proof",
        "contradiction_in_support_chat": "Contradiction in support chat",
        "weak_rebuttal_narrative": "Rebuttal narrative needs tighter linkage",
    }

    action_items: list[str] = []
    if verdict == "accept":
        action_items.append(
            "Accept this dispute inside Stripe Dashboard or Shopify Admin to save ops time and avoid incremental countered-dispute fees."
        )
        if ai_critical_gap == "contradiction_in_support_chat":
            action_items.append(f"Root cause flagged: {gap_labels['contradiction_in_support_chat']}")
    else:
        item_prefix = "Add if you can before cutoff — " if (verdict == "submit" and has_closable_gap) else ""
        if ai_critical_gap and ai_critical_gap != "none_ready_to_submit":
            action_items.append(f"{item_prefix}Rubric Gap — {gap_short.get(ai_critical_gap, ai_critical_gap)}: {gap_labels.get(ai_critical_gap, ai_critical_gap)}")
        for item in rules.missing_critical:
            if item.uplift_hint:
                action_items.append(f"{item_prefix}[{item.stripe_field}] {item.uplift_hint}")
            else:
                action_items.append(f"{item_prefix}[{item.stripe_field}] {item.detail}")
        if not action_items:
            action_items.append("Package is complete. Copy Part B (Clean Issuer Submission Text) below and submit in Stripe Dashboard or Shopify Admin after human review.")

    dossier_md, issuer_sections = build_evidence_dossier(
        inp=inp,
        spec=spec,
        rules=rules,
        verdict_label=verdict_label,
        p_win=p_win,
        ev_net=ev_net,
        action_items=action_items,
        ai_gap_text=gap_labels.get(ai_critical_gap or "", ""),
    )

    return {
        "verdict": verdict,
        "verdict_label": verdict_label,
        "verdict_reason": verdict_reason,
        "p_win": p_win,
        "p_win_pct": round(p_win * 100, 1),
        "breakeven_p_pct": round(breakeven_p * 100, 1),
        "expected_recovery": expected_recovery,
        "incremental_cost": incremental_cost,
        "ev_net": ev_net,
        "currency": inp.currency,
        "amount": inp.amount,
        "card_network": inp.card_network,
        "dispute_fee_sunk": inp.dispute_fee,
        "counter_fee": inp.counter_fee,
        "ops_cost": inp.ops_cost,
        "completeness_pct": rules.completeness_pct,
        "ce3_qualified": rules.ce3_qualified,
        "deadline_urgent": rules.deadline_urgent,
        "deadline_expired": rules.deadline_expired,
        "reason_spec": {
            "code": spec.code,
            "label": spec.label,
            "visa_mc_codes": spec.visa_mc_codes,
        },
        "checks": [
            {
                "key": c.key,
                "label": c.label,
                "status": c.status,
                "stripe_field": c.stripe_field,
                "detail": c.detail,
                "uplift_hint": c.uplift_hint,
            }
            for c in rules.checks
        ],
        "action_items": action_items,
        "fee_comparison": {
            "chargegate_per_dispute": 0.0,
            "chargegate_monthly_flat_eur": 59.0,
            "stripe_smart_disputes_30pct": stripe_smart_fee,
            "chargeflow_25pct": chargeflow_fee,
            "disputifier_20pct_cap250": disputifier_fee,
        },
        "ai": {
            "status": (ai_result or {}).get("status", "unavailable"),
            "scoring_source": scoring_source,
            "model": (ai_result or {}).get("model"),
            "model_version": (ai_result or {}).get("model_version"),
            "tier": (ai_result or {}).get("tier"),
            "execution_region": (ai_result or {}).get("execution_region"),
            "multimodal": inp.has_pod_image and ai_available,
            "latency_ms": (ai_result or {}).get("latency_ms"),
            "request_id": (ai_result or {}).get("request_id"),
            "evidence_strength_noul": p_ai_noul,
            "outcome_score_norm": round(p_ai_score_norm, 3) if p_ai_score_norm is not None else None,
            "critical_gap": ai_critical_gap,
            "critical_gap_short": gap_short.get(ai_critical_gap or "", ""),
            "critical_gap_label": gap_labels.get(ai_critical_gap or "", ""),
            "critical_gap_confidence": round(ai_gap_confidence, 3) if ai_gap_confidence is not None else None,
            "error": (ai_result or {}).get("error"),
        },
        "dossier_markdown": dossier_md,
        "issuer_document": {
            "title": f"Chargeback Representment Evidence — {spec.label} ({spec.visa_mc_codes})",
            "subtitle": f"{inp.platform.capitalize()} · {inp.card_network.upper()} · {inp.amount:.2f} {inp.currency}",
            "sections": issuer_sections,
        },
    }


def build_evidence_dossier(
    *,
    inp: DisputeInput,
    spec: ReasonCodeSpec,
    rules: RuleAssessment,
    verdict_label: str,
    p_win: float,
    ev_net: float,
    action_items: list[str],
    ai_gap_text: str,
) -> tuple[str, list[dict[str, str]]]:
    """Generate two-part Markdown dossier AND clean structured issuer-only sections for PDF printing."""
    verified_signals: list[str] = []
    if inp.avs_match:
        verified_signals.append("AVS address verification matched")
    if inp.cvv_match:
        verified_signals.append("CVV security code matched")
    if inp.three_ds_authenticated:
        verified_signals.append("3D Secure authentication completed")
    if inp.policy_disclosed:
        verified_signals.append("refund and cancellation terms were disclosed prior to checkout")
    if inp.tracking_delivered:
        verified_signals.append("carrier tracking confirms delivery prior to dispute date")
    # N4 fix: never claim a physical delivery occurred unless tracking_delivered is also true
    if inp.address_match and inp.tracking_delivered:
        verified_signals.append("delivery destination matches verified checkout shipping address")
    elif inp.address_match:
        verified_signals.append("customer address was verified at checkout")
    if inp.pod_or_signature_attached or inp.has_pod_image:
        verified_signals.append("Proof-of-Delivery / signed delivery documentation is attached")

    rebuttal_body = f"Merchant respectfully contests this {spec.label} ({spec.visa_mc_codes}) dispute for {inp.amount:.2f} {inp.currency}."
    if verified_signals:
        rebuttal_body += " Corroborated transaction records confirm: " + "; ".join(verified_signals) + "."

    issuer_sections: list[dict[str, str]] = [
        {
            "heading": "Rebuttal Summary",
            "stripe_field": "evidence.uncategorized_text",
            "body": rebuttal_body,
        }
    ]
    if rules.ce3_qualified:
        issuer_sections.append(
            {
                "heading": "Visa Compelling Evidence 3.0",
                "stripe_field": "evidence.enhanced_evidence.visa_compelling_evidence_3",
                "body": (
                    f"This Visa 10.4 dispute qualifies under Visa Compelling Evidence 3.0: {inp.ce3_prior_tx_count} prior "
                    f"undisputed transactions settled between 120 and 365 days before the disputed charge share matching "
                    f"core elements ({', '.join(rules.ce3_matched_names)})."
                ),
            }
        )
    if inp.usage_and_tracking.strip():
        issuer_sections.append(
            {
                "heading": "Fulfillment / Access & Activity Logs",
                "stripe_field": "evidence.access_activity_log / evidence.shipping_documentation",
                "body": inp.usage_and_tracking.strip(),
            }
        )
    if inp.support_chat.strip():
        issuer_sections.append(
            {
                "heading": "Customer Communication",
                "stripe_field": "evidence.customer_communication",
                "body": inp.support_chat.strip(),
            }
        )

    lines = [
        f"# ChargeGate Dispute Dossier — {spec.label} ({spec.visa_mc_codes})",
        "",
        "## Part A — Internal Merchant Pre-Check Summary (Do NOT send to bank/issuer)",
        "",
        f"- **Platform / Network:** {inp.platform.capitalize()} · {inp.card_network.upper()}",
        f"- **Dispute Amount:** {inp.amount:.2f} {inp.currency} | **Days to Deadline:** {inp.days_to_deadline}",
        f"- **Gate Recommendation:** {verdict_label}",
        f"- **Estimated Win Readiness:** {round(p_win * 100, 1)}% | **Expected Net EV:** {ev_net:+.2f} {inp.currency}",
        f"- **Visa CE 3.0 Qualified (Visa 10.4):** {'YES (' + ', '.join(rules.ce3_matched_names) + ')' if rules.ce3_qualified else 'No'}",
        "",
        "### Checklist & Stripe API Field Mapping",
        "",
        "| Check | Status | Stripe API Field | Notes |",
        "| --- | --- | --- | --- |",
    ]
    for c in rules.checks:
        icon = {"pass": "PASS", "warn": "WARN", "missing": "MISSING"}[c.status]
        lines.append(f"| {c.label} | {icon} | `{c.stripe_field}` | {c.detail} |")

    lines.extend(["", "### Merchant Next Actions", ""])
    for idx, act in enumerate(action_items, 1):
        lines.append(f"{idx}. {act}")
    if ai_gap_text:
        lines.append(f"- *EU-tier rubric note:* {ai_gap_text}")

    lines.extend([
        "",
        "---",
        "",
        "## Part B — Clean Issuer Submission Package (Copy & Paste into Stripe / Shopify)",
        "",
    ])
    for sec in issuer_sections:
        lines.append(f"### {sec['heading']} (`{sec['stripe_field']}`)")
        lines.append(sec["body"])
        lines.append("")

    return "\n".join(lines).rstrip(), issuer_sections
