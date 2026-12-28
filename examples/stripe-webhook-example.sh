#!/usr/bin/env bash
# Example: call ChargeGate's Backend REST API from your own Stripe webhook handler
set -euo pipefail

: "${CHARGEGATE_API_KEY:?Set CHARGEGATE_API_KEY (cg_live_...)}"

curl -sS -X POST "https://chargegate.decisionmodels.io/api/v1/disputes/check" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: ${CHARGEGATE_API_KEY}" \
  -d '{
    "type": "charge.dispute.created",
    "data": {
      "object": {
        "id": "dp_example_12345",
        "amount": 28900,
        "currency": "eur",
        "reason": "fraudulent",
        "card_network": "visa",
        "evidence_details": {
          "due_by": 1893456000
        },
        "evidence": {
          "customer_communication": "Customer confirmed annual upgrade via verified billing email on 2026-12-03.",
          "access_activity_log": "42 authenticated sessions from matching IP 195.201.44.18 after purchase."
        }
      }
    }
  }' | python3 -m json.tool
