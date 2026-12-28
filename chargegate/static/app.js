(function () {
  "use strict";

  // Mobile nav toggle
  const navToggle = document.getElementById("navToggle");
  const navLinks = document.getElementById("navLinks");
  if (navToggle && navLinks) {
    navToggle.addEventListener("click", function () {
      const open = navLinks.classList.toggle("open");
      navToggle.setAttribute("aria-expanded", String(open));
    });
  }

  function track(event, page) {
    try {
      fetch("/api/track", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ event: event, page: page || window.location.pathname }),
        keepalive: true,
      }).catch(function () {});
    } catch (_) {}
  }

  // Stripe Checkout triggers
  document.querySelectorAll("[data-checkout-plan]").forEach(function (btn) {
    btn.addEventListener("click", async function () {
      const plan = btn.getAttribute("data-checkout-plan") || "starter";
      const origText = btn.textContent;
      btn.disabled = true;
      btn.textContent = "Opening Stripe Checkout…";
      try {
        const res = await fetch("/api/checkout", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ plan: plan }),
        });
        const data = await res.json();
        if (res.ok && data.checkout_url) {
          window.location.href = data.checkout_url;
          return;
        }
        alert(data.detail || "Could not start Stripe Checkout right now. Please try again.");
      } catch (_) {
        window.location.href = "/checkout/start/" + encodeURIComponent(plan);
        return;
      }
      btn.disabled = false;
      btn.textContent = origText;
    });
  });

  // Savings Calculator (homepage & SEO alternative pages)
  const calcDisputes = document.getElementById("calcDisputes");
  const calcAmount = document.getElementById("calcAmount");
  const calcWinRate = document.getElementById("calcWinRate");

  function updateSavingsCalc() {
    if (!calcDisputes || !calcAmount || !calcWinRate) return;
    const n = Number(calcDisputes.value);
    const amt = Number(calcAmount.value);
    const winRate = Number(calcWinRate.value) / 100;
    const won = n * winRate;
    const recovered = won * amt;

    const cgFee = n <= 200 ? 59 : 149;
    const cfFee = Math.round(recovered * 0.25);
    const stripeFee = Math.round(recovered * 0.30);
    const dispFee = Math.round(won * Math.min(250, amt * 0.20));

    const saveCf = Math.max(0, cfFee - cgFee);
    const saveStripe = Math.max(0, stripeFee - cgFee);

    const setText = function (id, val) {
      const el = document.getElementById(id);
      if (el) el.textContent = val;
    };
    setText("calcDisputesVal", n + " disputes/mo");
    setText("calcAmountVal", "€" + amt);
    setText("calcWinRateVal", Math.round(winRate * 100) + "% (" + Math.round(won) + " won/mo)");
    setText("calcCgMo", "€" + cgFee + "/mo");
    setText("calcCgYr", "€" + (cgFee * 12).toLocaleString("en-US") + "/yr");
    setText("calcCfMo", "€" + cfFee.toLocaleString("en-US") + "/mo");
    setText("calcCfYr", "€" + (cfFee * 12).toLocaleString("en-US") + "/yr");
    setText("calcStripeMo", "€" + stripeFee.toLocaleString("en-US") + "/mo");
    setText("calcStripeYr", "€" + (stripeFee * 12).toLocaleString("en-US") + "/yr");
    setText("calcDispMo", "€" + dispFee.toLocaleString("en-US") + "/mo");
    setText("calcDispYr", "€" + (dispFee * 12).toLocaleString("en-US") + "/yr");
    setText("calcSaveCfMo", "€" + saveCf.toLocaleString("en-US") + "/mo");
    setText("calcSaveCfYr", "€" + (saveCf * 12).toLocaleString("en-US") + "/year");
    setText("calcSaveStripeMo", "€" + saveStripe.toLocaleString("en-US") + "/mo");
  }

  if (calcDisputes && calcAmount && calcWinRate) {
    [calcDisputes, calcAmount, calcWinRate].forEach(function (el) {
      el.addEventListener("input", updateSavingsCalc);
    });
    updateSavingsCalc();
  }

  // Standalone EV Break-Even Calculator (/chargeback-win-probability-calculator)
  const evAmt = document.getElementById("evAmt");
  const evPwin = document.getElementById("evPwin");
  const evCounter = document.getElementById("evCounter");
  const evOps = document.getElementById("evOps");

  function updateEvCalc() {
    if (!evAmt || !evPwin || !evCounter || !evOps) return;
    const amt = Math.max(1, Number(evAmt.value) || 0);
    const p = Math.min(100, Math.max(0, Number(evPwin.value) || 0)) / 100;
    const cf = Math.max(0, Number(evCounter.value) || 0);
    const ops = Math.max(0, Number(evOps.value) || 0);

    const ev = p * amt - (1 - p) * cf - ops;
    const breakeven = (cf + ops) / Math.max(1, amt + cf);
    const outEv = document.getElementById("evOutNet");
    const outBe = document.getElementById("evOutBreakeven");
    const outRec = document.getElementById("evOutRec");
    if (outEv) outEv.textContent = (ev >= 0 ? "+€" : "-€") + Math.abs(ev).toFixed(2);
    if (outBe) outBe.textContent = (breakeven * 100).toFixed(1) + "%";
    if (outRec) {
      if (ev > 10 && p >= breakeven + 0.08) {
        outRec.textContent = "Positive EV — Fight / Submit (keep 100% of recovery on €59/mo flat fee)";
        outRec.className = "alert-box alert-ok";
      } else if (ev > -5) {
        outRec.textContent = "Borderline EV — Collect missing high-impact proof before committing";
        outRec.className = "alert-box alert-warn";
      } else {
        outRec.textContent = "Negative EV — Accept loss unless you can raise P(win) above " + (breakeven * 100).toFixed(1) + "%";
        outRec.className = "alert-box alert-error";
      }
    }
  }
  if (evAmt && evPwin && evCounter && evOps) {
    [evAmt, evPwin, evCounter, evOps].forEach(function (el) {
      el.addEventListener("input", updateEvCalc);
    });
    updateEvCalc();
  }

  // Live Above-the-Fold Dispute Evidence Checker
  const form = document.getElementById("checkerForm");
  if (!form) return;

  const samplesEl = document.getElementById("sampleCasesData");
  const samples = samplesEl ? JSON.parse(samplesEl.textContent || "{}") : {};
  let podImageDataUrl = null;
  let lastDossierMd = "";

  const reasonSelect = document.getElementById("reason_code");
  const ce3Box = document.getElementById("ce3Box");
  function syncCe3Visibility() {
    if (!ce3Box || !reasonSelect) return;
    ce3Box.style.display = reasonSelect.value === "fraudulent" ? "block" : "none";
  }
  if (reasonSelect) {
    reasonSelect.addEventListener("change", syncCe3Visibility);
    syncCe3Visibility();
  }

  function loadSample(key) {
    const s = samples[key];
    if (!s) return;
    const setVal = function (id, val) {
      const el = document.getElementById(id);
      if (el) el.value = val;
    };
    const setChk = function (id, val) {
      const el = document.getElementById(id);
      if (el) el.checked = Boolean(val);
    };
    setVal("platform", s.platform);
    setVal("reason_code", s.reason_code);
    setVal("currency", s.currency);
    setVal("amount", s.amount);
    setVal("dispute_fee", s.dispute_fee);
    setVal("counter_fee", s.counter_fee);
    setVal("ops_cost", s.ops_cost);
    setVal("days_to_deadline", s.days_to_deadline);
    setChk("avs_match", s.avs_match);
    setChk("cvv_match", s.cvv_match);
    setChk("three_ds_authenticated", s.three_ds_authenticated);
    setChk("tracking_delivered", s.tracking_delivered);
    setChk("address_match", s.address_match);
    setChk("policy_disclosed", s.policy_disclosed);
    setVal("ce3_prior_tx_count", s.ce3_prior_tx_count);
    setVal("ce3_matching_elements", s.ce3_matching_elements);
    setVal("support_chat", s.support_chat);
    setVal("usage_and_tracking", s.usage_and_tracking);
    syncCe3Visibility();

    document.querySelectorAll(".sample-chip").forEach(function (c) {
      c.classList.toggle("active", c.getAttribute("data-sample") === key);
    });
    track("example_loaded", key);
  }

  document.querySelectorAll(".sample-chip").forEach(function (chip) {
    chip.addEventListener("click", function () {
      loadSample(chip.getAttribute("data-sample"));
    });
  });

  // Pre-populate first realistic sample on page load so 1 click runs immediately
  if (samples.fraudulent_ce3) {
    loadSample("fraudulent_ce3");
  }

  // Optional POD image upload
  const podInput = document.getElementById("podFile");
  const podStatus = document.getElementById("podStatus");
  const podClear = document.getElementById("podClear");
  if (podInput) {
    podInput.addEventListener("change", function () {
      const file = podInput.files && podInput.files[0];
      if (!file) {
        podImageDataUrl = null;
        if (podStatus) podStatus.textContent = "Optional: PNG/JPEG/WebP POD photo (<=4 MB, EU-TEE multimodal)";
        return;
      }
      if (file.size > 4 * 1024 * 1024) {
        alert("POD image must be 4 MB or smaller.");
        podInput.value = "";
        return;
      }
      const reader = new FileReader();
      reader.onload = function () {
        podImageDataUrl = String(reader.result || "");
        if (podStatus) podStatus.textContent = "Attached: " + file.name + " (" + Math.round(file.size / 1024) + " KB · EU-TEE zero-retention)";
        if (podClear) podClear.style.display = "inline-flex";
      };
      reader.readAsDataURL(file);
    });
  }
  if (podClear) {
    podClear.addEventListener("click", function () {
      podImageDataUrl = null;
      if (podInput) podInput.value = "";
      if (podStatus) podStatus.textContent = "Optional: PNG/JPEG/WebP POD photo (<=4 MB, EU-TEE multimodal)";
      podClear.style.display = "none";
    });
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderResult(data) {
    const emptyEl = document.getElementById("resultEmpty");
    const contentEl = document.getElementById("resultContent");
    const errEl = document.getElementById("resultError");
    if (errEl) errEl.style.display = "none";
    if (emptyEl) emptyEl.style.display = "none";
    if (!contentEl) return;
    contentEl.style.display = "block";

    const cur = data.currency === "USD" ? "$" : data.currency === "GBP" ? "£" : "€";

    // Verdict banner
    const banner = document.getElementById("resVerdictBanner");
    banner.className = "verdict-banner " + (data.verdict || "neutral");
    document.getElementById("resVerdictTag").textContent = data.verdict_label;
    document.getElementById("resVerdictReason").textContent = data.verdict_reason;

    // KPIs
    document.getElementById("resPwin").textContent = data.p_win_pct + "%";
    document.getElementById("resBreakeven").textContent = "Break-even: " + data.breakeven_p_pct + "%";
    document.getElementById("resEvNet").textContent = (data.ev_net >= 0 ? "+" : "-") + cur + Math.abs(data.ev_net).toFixed(2);
    document.getElementById("resRecovery").textContent = "Gross exp: " + cur + Number(data.expected_recovery).toFixed(2);
    document.getElementById("resComplete").textContent = data.completeness_pct + "%";
    document.getElementById("resCe3").textContent = data.ce3_qualified ? "Visa CE 3.0 Qualified" : data.reason_spec.visa_mc_codes;

    // Fee comparison strip
    const fc = data.fee_comparison;
    document.getElementById("resFeeStrip").innerHTML =
      "<strong>If won (" + cur + Number(data.amount).toFixed(0) + "):</strong> " +
      "You pay <strong>€0 commission</strong> on ChargeGate (€59/mo flat) vs. <strong>" +
      cur + Number(fc.chargeflow_25pct).toFixed(2) + "</strong> with Chargeflow (25%) or <strong>" +
      cur + Number(fc.stripe_smart_disputes_30pct).toFixed(2) + "</strong> with Stripe Smart Disputes (30%).";

    // AI metadata
    const ai = data.ai || {};
    const aiMeta = document.getElementById("resAiMeta");
    if (ai.status === "ok") {
      aiMeta.innerHTML =
        "<span><strong>Model:</strong> " + escapeHtml(ai.model) + (ai.multimodal ? " (Multimodal POD)" : " (Text)") + "</span>" +
        "<span><strong>Region:</strong> " + escapeHtml((ai.tier || "eu").toUpperCase()) + (ai.tee ? " Attested TEE" : "") + "</span>" +
        "<span><strong>Latency:</strong> " + escapeHtml(ai.latency_ms) + " ms</span>" +
        "<span><strong>Noul P(refute):</strong> " + (ai.evidence_strength_noul != null ? Math.round(ai.evidence_strength_noul * 100) + "%" : "n/a") + "</span>" +
        (ai.critical_gap ? "<span><strong>Top Gap:</strong> " + escapeHtml(ai.critical_gap) + "</span>" : "");
    } else {
      aiMeta.innerHTML =
        "<span><strong>Engine Mode:</strong> Deterministic card-network rules only (EU-TEE AI unavailable: " + escapeHtml(ai.error || ai.status) + ")</span>";
    }

    // Checklist
    const listEl = document.getElementById("resChecklist");
    listEl.innerHTML = (data.checks || []).map(function (c) {
      return (
        '<li class="checklist-item">' +
        '<span class="status-dot ' + escapeHtml(c.status) + '">' + escapeHtml(c.status) + "</span>" +
        "<div><strong>" + escapeHtml(c.label) + '</strong> <span class="mono-code">' + escapeHtml(c.stripe_field) + "</span>" +
        '<div style="color:#475569;font-size:0.8rem;margin-top:2px;">' + escapeHtml(c.detail) + "</div></div>" +
        "</li>"
      );
    }).join("");

    // Action items
    const actionsEl = document.getElementById("resActions");
    actionsEl.innerHTML = (data.action_items || []).map(function (a) {
      return "<li>" + escapeHtml(a) + "</li>";
    }).join("");

    // Dossier
    lastDossierMd = data.dossier_markdown || "";
    const dossierEl = document.getElementById("resDossier");
    if (dossierEl) dossierEl.value = lastDossierMd;

    // Quota update
    if (data.quota && data.quota.tier === "free") {
      const qPill = document.getElementById("quotaPill");
      if (qPill) {
        qPill.textContent = "Free checks left today: " + data.quota.free_remaining + " / " + data.quota.free_limit;
      }
    }
  }

  form.addEventListener("submit", async function (ev) {
    ev.preventDefault();
    const submitBtn = document.getElementById("runCheckBtn");
    const errEl = document.getElementById("resultError");
    if (errEl) errEl.style.display = "none";

    const payload = {
      platform: document.getElementById("platform").value,
      reason_code: document.getElementById("reason_code").value,
      currency: document.getElementById("currency").value,
      amount: Number(document.getElementById("amount").value),
      dispute_fee: Number(document.getElementById("dispute_fee").value || 15),
      counter_fee: Number(document.getElementById("counter_fee").value || 0),
      ops_cost: Number(document.getElementById("ops_cost").value || 15),
      days_to_deadline: Number(document.getElementById("days_to_deadline").value || 10),
      avs_match: document.getElementById("avs_match").checked,
      cvv_match: document.getElementById("cvv_match").checked,
      three_ds_authenticated: document.getElementById("three_ds_authenticated").checked,
      tracking_delivered: document.getElementById("tracking_delivered").checked,
      address_match: document.getElementById("address_match").checked,
      policy_disclosed: document.getElementById("policy_disclosed").checked,
      ce3_prior_tx_count: Number(document.getElementById("ce3_prior_tx_count").value || 0),
      ce3_matching_elements: Number(document.getElementById("ce3_matching_elements").value || 0),
      support_chat: document.getElementById("support_chat").value,
      usage_and_tracking: document.getElementById("usage_and_tracking").value,
      pod_image_data_url: podImageDataUrl,
    };

    const headers = { "Content-Type": "application/json" };
    const apiKeyInput = document.getElementById("proApiKeyInput");
    if (apiKeyInput && apiKeyInput.value.trim()) {
      headers["X-API-Key"] = apiKeyInput.value.trim();
    }

    submitBtn.disabled = true;
    const origText = submitBtn.textContent;
    submitBtn.textContent = "Evaluating in EU-TEE (reax-1.5)…";
    try {
      const res = await fetch("/api/check", {
        method: "POST",
        headers: headers,
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        if (errEl) {
          errEl.style.display = "block";
          errEl.innerHTML =
            "<strong>" + (res.status === 429 ? "Daily Free Limit Reached" : "Check Error") + ":</strong> " +
            escapeHtml(data.message || data.detail || "Unable to complete check.") +
            (res.status === 429 ? ' <a href="/pricing" style="font-weight:700;text-decoration:underline;">Unlock unlimited checks (€59/mo flat) →</a>' : "");
        }
        return;
      }
      renderResult(data);
    } catch (_) {
      if (errEl) {
        errEl.style.display = "block";
        errEl.textContent = "Network error contacting ChargeGate API. Please retry.";
      }
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = origText;
    }
  });

  // Dossier copy / download / print
  const copyBtn = document.getElementById("copyDossierBtn");
  if (copyBtn) {
    copyBtn.addEventListener("click", async function () {
      if (!lastDossierMd) return;
      try {
        await navigator.clipboard.writeText(lastDossierMd);
        const old = copyBtn.textContent;
        copyBtn.textContent = "Copied Markdown!";
        setTimeout(function () { copyBtn.textContent = old; }, 1600);
        track("dossier_exported", "copy_md");
      } catch (_) {}
    });
  }
  const dlBtn = document.getElementById("downloadDossierBtn");
  if (dlBtn) {
    dlBtn.addEventListener("click", function () {
      if (!lastDossierMd) return;
      const blob = new Blob([lastDossierMd], { type: "text/markdown;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "chargegate-evidence-dossier.md";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      track("dossier_exported", "download_md");
    });
  }
  const printBtn = document.getElementById("printDossierBtn");
  if (printBtn) {
    printBtn.addEventListener("click", function () {
      track("dossier_exported", "print_pdf");
      window.print();
    });
  }
})();
