(function () {
  "use strict";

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

  // Self-service Stripe Billing Portal trigger (/pricing & /checkout/success)
  const portalForm = document.getElementById("billingPortalForm");
  if (portalForm) {
    portalForm.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      const keyInput = document.getElementById("portalApiKey");
      const msgEl = document.getElementById("portalMsg");
      const submitBtn = document.getElementById("portalSubmitBtn");
      const key = (keyInput && keyInput.value || "").trim();
      if (!key) {
        if (msgEl) { msgEl.style.display = "block"; msgEl.textContent = "Please paste your ChargeGate API key (cg_live_...)."; }
        return;
      }
      if (msgEl) msgEl.style.display = "none";
      if (submitBtn) { submitBtn.disabled = true; submitBtn.textContent = "Opening Stripe Billing Portal…"; }
      try {
        const res = await fetch("/api/billing-portal", {
          method: "POST",
          headers: { "X-API-Key": key },
        });
        const data = await res.json();
        if (res.ok && data.portal_url) {
          window.location.href = data.portal_url;
          return;
        }
        if (msgEl) {
          msgEl.style.display = "block";
          msgEl.textContent = data.detail || "Could not open billing portal. Verify your API key.";
        }
      } catch (_) {
        if (msgEl) { msgEl.style.display = "block"; msgEl.textContent = "Network error opening Stripe Billing Portal."; }
      } finally {
        if (submitBtn) { submitBtn.disabled = false; submitBtn.textContent = "Open Stripe Billing Portal →"; }
      }
    });
  }

  // Savings Calculator (homepage & SEO alternative pages — honest at low AND high volume!)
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

    const saveCf = cfFee - cgFee;
    const saveStripe = stripeFee - cgFee;

    const setText = function (id, val) {
      const el = document.getElementById(id);
      if (el) el.textContent = val;
    };
    setText("calcDisputesVal", n + " disputes/mo");
    setText("calcAmountVal", "€" + amt);
    setText("calcWinRateVal", Math.round(winRate * 100) + "% (" + won.toFixed(1).replace(/\.0$/, "") + " won/mo)");
    setText("calcCgMo", "€" + cgFee + "/mo");
    setText("calcCgYr", "€" + (cgFee * 12).toLocaleString("en-US") + "/yr");
    setText("calcCfMo", "€" + cfFee.toLocaleString("en-US") + "/mo");
    setText("calcCfYr", "€" + (cfFee * 12).toLocaleString("en-US") + "/yr");
    setText("calcStripeMo", "€" + stripeFee.toLocaleString("en-US") + "/mo");
    setText("calcStripeYr", "€" + (stripeFee * 12).toLocaleString("en-US") + "/yr");
    setText("calcDispMo", "€" + dispFee.toLocaleString("en-US") + "/mo");
    setText("calcDispYr", "€" + (dispFee * 12).toLocaleString("en-US") + "/yr");

    const summaryBox = document.getElementById("calcSummaryBox");
    if (summaryBox) {
      if (saveCf > 0) {
        summaryBox.className = "alert-box alert-ok";
        summaryBox.innerHTML =
          "<strong>Estimated ongoing savings vs. 25% fee:</strong> €" + saveCf.toLocaleString("en-US") + "/mo " +
          "(<strong>€" + (saveCf * 12).toLocaleString("en-US") + "/year</strong>, after any $10k introductory allowance).<br>" +
          '<span style="font-size:0.82rem;">vs. Stripe Smart Disputes (30%): <strong>€' + Math.max(0, saveStripe).toLocaleString("en-US") + "/mo</strong> difference before Smart Disputes' countered-fee waiver.</span>";
      } else {
        summaryBox.className = "alert-box alert-warn";
        summaryBox.innerHTML =
          "<strong>At this low volume, a percentage tool costs less</strong> (~€" + cfFee + "/mo at 25% vs. €" + cgFee + "/mo flat). " +
          "ChargeGate's €59/mo flat rate pays off once monthly won dispute value exceeds ~€236 (vs. 25%) or ~€197 (vs. 30%).";
      }
    }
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
        outRec.textContent = "Negative EV — Accept loss unless evidence raises win readiness above " + (breakeven * 100).toFixed(1) + "%";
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
  let activeSampleId = null;

  const reasonSelect = document.getElementById("reason_code");
  const cardNetworkSelect = document.getElementById("card_network");
  const currencySelect = document.getElementById("currency");
  const ce3Box = document.getElementById("ce3Box");

  function syncCe3Visibility() {
    if (!ce3Box || !reasonSelect) return;
    const isFraud = reasonSelect.value === "fraudulent";
    const isVisa = !cardNetworkSelect || cardNetworkSelect.value === "visa";
    ce3Box.style.display = isFraud && isVisa ? "block" : "none";
  }
  if (reasonSelect) reasonSelect.addEventListener("change", syncCe3Visibility);
  if (cardNetworkSelect) cardNetworkSelect.addEventListener("change", syncCe3Visibility);

  // Update regional Stripe default fees when currency changes (EU/UK 20/20, US 15/15)
  if (currencySelect) {
    currencySelect.addEventListener("change", function () {
      const df = document.getElementById("dispute_fee");
      const cf = document.getElementById("counter_fee");
      const def = (currencySelect.value === "EUR" || currencySelect.value === "GBP") ? 20 : 15;
      if (df) df.value = def;
      if (cf) cf.value = def;
    });
  }

  // Clear activeSampleId if user edits any form input so custom runs use custom quota cleanly
  form.addEventListener("input", function () { activeSampleId = null; });

  function loadSample(key) {
    const s = samples[key];
    if (!s) return;
    const setVal = function (id, val) { const el = document.getElementById(id); if (el) el.value = val; };
    const setChk = function (id, val) { const el = document.getElementById(id); if (el) el.checked = Boolean(val); };
    setVal("platform", s.platform);
    setVal("card_network", s.card_network || "visa");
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
    setChk("pod_or_signature_attached", s.pod_or_signature_attached);
    setVal("ce3_prior_tx_count", s.ce3_prior_tx_count);
    setChk("ce3_match_ip", s.ce3_match_ip);
    setChk("ce3_match_device", s.ce3_match_device);
    setChk("ce3_match_account", s.ce3_match_account);
    setChk("ce3_match_email", s.ce3_match_email);
    setChk("ce3_match_shipping", s.ce3_match_shipping);
    setVal("support_chat", s.support_chat);
    setVal("usage_and_tracking", s.usage_and_tracking);
    activeSampleId = key;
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

  if (samples.fraudulent_ce3) {
    loadSample("fraudulent_ce3");
  } else {
    syncCe3Visibility();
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
        if (podStatus) podStatus.textContent = "Optional: PNG/JPEG/WebP POD photo (<=4 MB, EU multimodal)";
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
        activeSampleId = null;
        if (podStatus) podStatus.textContent = "Attached: " + file.name + " (" + Math.round(file.size / 1024) + " KB · zero retention)";
        if (podClear) podClear.style.display = "inline-flex";
      };
      reader.readAsDataURL(file);
    });
  }
  if (podClear) {
    podClear.addEventListener("click", function () {
      podImageDataUrl = null;
      if (podInput) podInput.value = "";
      if (podStatus) podStatus.textContent = "Optional: PNG/JPEG/WebP POD photo (<=4 MB, EU multimodal)";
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

  function scrollResultIntoView(el) {
    if (!el) return;
    const rect = el.getBoundingClientRect();
    if (window.innerWidth <= 960 || rect.top < 40 || rect.top > window.innerHeight - 160) {
      el.scrollIntoView({ behavior: "smooth", block: "start" });
    }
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

    const banner = document.getElementById("resVerdictBanner");
    banner.className = "verdict-banner " + (data.verdict || "neutral");
    document.getElementById("resVerdictTag").textContent = data.verdict_label;
    document.getElementById("resVerdictReason").textContent = data.verdict_reason;

    document.getElementById("resPwin").textContent = data.p_win_pct + "%";
    document.getElementById("resBreakeven").textContent = "Break-even: " + data.breakeven_p_pct + "%";
    document.getElementById("resEvNet").textContent = (data.ev_net >= 0 ? "+" : "-") + cur + Math.abs(data.ev_net).toFixed(2);
    document.getElementById("resRecovery").textContent = "Gross exp: " + cur + Number(data.expected_recovery).toFixed(2);
    document.getElementById("resComplete").textContent = data.completeness_pct + "%";
    document.getElementById("resCe3").textContent = data.ce3_qualified ? "Visa CE 3.0 Qualified" : data.reason_spec.visa_mc_codes;

    const fc = data.fee_comparison;
    document.getElementById("resFeeStrip").innerHTML =
      "<strong>If won (" + cur + Number(data.amount).toFixed(0) + "):</strong> " +
      "€0 success fee on ChargeGate (€59/mo flat) vs. <strong>" +
      cur + Number(fc.chargeflow_25pct).toFixed(2) + "</strong> at 25% (Chargeflow, after $10k allowance) or <strong>" +
      cur + Number(fc.stripe_smart_disputes_30pct).toFixed(2) + "</strong> at 30% (Stripe Smart Disputes, counter fee waived).";

    const ai = data.ai || {};
    const aiMeta = document.getElementById("resAiMeta");
    if (ai.status === "ok") {
      aiMeta.innerHTML =
        "<span><strong>Model:</strong> " + escapeHtml(ai.model || "reax-1.5") + (ai.multimodal ? " (POD Multimodal)" : " (Text)") + "</span>" +
        (ai.tier ? "<span><strong>Tier:</strong> " + escapeHtml(String(ai.tier).toUpperCase()) + "</span>" : "") +
        (ai.execution_region ? "<span><strong>Region:</strong> " + escapeHtml(ai.execution_region) + "</span>" : "") +
        "<span><strong>Latency:</strong> " + escapeHtml(ai.latency_ms) + " ms</span>" +
        "<span><strong>Rubric Score:</strong> " + (ai.evidence_strength_noul != null ? Math.round(ai.evidence_strength_noul * 100) + "%" : "n/a") + "</span>" +
        (ai.critical_gap_short ? "<span><strong>Top Finding:</strong> " + escapeHtml(ai.critical_gap_short) + "</span>" : "");
    } else {
      aiMeta.innerHTML =
        "<span><strong>Mode:</strong> Deterministic card-network rules only (AI scorer unavailable: " + escapeHtml(ai.error || ai.status) + ")</span>";
    }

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

    const actionsEl = document.getElementById("resActions");
    actionsEl.innerHTML = (data.action_items || []).map(function (a) {
      return "<li>" + escapeHtml(a) + "</li>";
    }).join("");

    lastDossierMd = data.dossier_markdown || "";
    const dossierEl = document.getElementById("resDossier");
    if (dossierEl) dossierEl.value = lastDossierMd;

    // Populate clean issuer-only formatted HTML print view (M11 & Minor 9 fix: no raw Markdown, no internal Part A)
    const printView = document.getElementById("printDossierView");
    if (printView) {
      const doc = data.issuer_document || { title: "Chargeback Evidence Submission", subtitle: "", sections: [] };
      const secsHtml = (doc.sections || []).map(function (sec) {
        return (
          '<div class="pd-section">' +
          '<h2 style="margin:0 0 4px;font-size:13pt;color:#0f172a;">' + escapeHtml(sec.heading) + "</h2>" +
          '<div class="pd-field">' + escapeHtml(sec.stripe_field) + "</div>" +
          '<p class="pd-body">' + escapeHtml(sec.body) + "</p>" +
          "</div>"
        );
      }).join("");
      printView.innerHTML =
        '<h1 style="margin:0 0 4px;font-size:17pt;color:#0f172a;">' + escapeHtml(doc.title) + "</h1>" +
        '<p style="margin:0 0 16px;color:#475569;font-size:10pt;">' + escapeHtml(doc.subtitle) + "</p>" +
        secsHtml;
      document.body.classList.add("has-print-dossier");
    }

    const qPill = document.getElementById("quotaPill");
    if (qPill && data.quota) {
      if (data.quota.tier === "free") {
        qPill.textContent = "Custom free checks left today: " + data.quota.free_remaining + " / " + data.quota.free_limit;
      } else if (data.quota.monthly_limit != null) {
        qPill.textContent = "Plan usage: " + data.quota.monthly_used + " / " + data.quota.monthly_limit + " this month";
      }
    }

    scrollResultIntoView(document.getElementById("resultPanel"));
  }

  function numOrDefault(id, fallback) {
    const el = document.getElementById(id);
    if (!el || el.value === "") return fallback;
    return Number(el.value);
  }

  function showFormError(title, msg, showUpgrade) {
    const errEl = document.getElementById("resultError");
    const contentEl = document.getElementById("resultContent");
    const emptyEl = document.getElementById("resultEmpty");
    if (contentEl) contentEl.style.display = "none";
    if (emptyEl) emptyEl.style.display = "none";
    document.body.classList.remove("has-print-dossier");
    if (!errEl) return;
    errEl.style.display = "block";
    errEl.innerHTML =
      "<strong>" + escapeHtml(title) + ":</strong> " + escapeHtml(msg) +
      (showUpgrade ? ' <a href="/pricing" style="font-weight:700;text-decoration:underline;">View €59/mo Flatrate →</a>' : "");
    scrollResultIntoView(document.getElementById("resultPanel"));
  }

  async function runEvidenceCheck(ev) {
    if (ev) ev.preventDefault();
    const errEl = document.getElementById("resultError");
    if (errEl) errEl.style.display = "none";

    const amountVal = numOrDefault("amount", NaN);
    if (!Number.isFinite(amountVal) || amountVal <= 0 || amountVal > 250000) {
      showFormError("Invalid Input", "Dispute amount must be greater than 0 (and at most 250,000).", false);
      return;
    }

    const payload = {
      platform: document.getElementById("platform").value,
      card_network: document.getElementById("card_network").value,
      reason_code: document.getElementById("reason_code").value,
      currency: document.getElementById("currency").value,
      amount: amountVal,
      dispute_fee: numOrDefault("dispute_fee", 20),
      counter_fee: numOrDefault("counter_fee", 20),
      ops_cost: numOrDefault("ops_cost", 15),
      days_to_deadline: numOrDefault("days_to_deadline", 10),
      avs_match: document.getElementById("avs_match").checked,
      cvv_match: document.getElementById("cvv_match").checked,
      three_ds_authenticated: document.getElementById("three_ds_authenticated").checked,
      tracking_delivered: document.getElementById("tracking_delivered").checked,
      address_match: document.getElementById("address_match").checked,
      policy_disclosed: document.getElementById("policy_disclosed").checked,
      pod_or_signature_attached: document.getElementById("pod_or_signature_attached").checked,
      ce3_prior_tx_count: numOrDefault("ce3_prior_tx_count", 0),
      ce3_match_ip: document.getElementById("ce3_match_ip").checked,
      ce3_match_device: document.getElementById("ce3_match_device").checked,
      ce3_match_account: document.getElementById("ce3_match_account").checked,
      ce3_match_email: document.getElementById("ce3_match_email").checked,
      ce3_match_shipping: document.getElementById("ce3_match_shipping").checked,
      support_chat: document.getElementById("support_chat").value,
      usage_and_tracking: document.getElementById("usage_and_tracking").value,
      pod_image_data_url: podImageDataUrl,
      sample_id: activeSampleId,
    };

    const headers = { "Content-Type": "application/json" };
    const apiKeyInput = document.getElementById("proApiKeyInput");
    if (apiKeyInput && apiKeyInput.value.trim()) {
      headers["X-API-Key"] = apiKeyInput.value.trim();
    }

    const buttons = [document.getElementById("runCheckBtnTop"), document.getElementById("runCheckBtn")].filter(Boolean);
    const origTexts = buttons.map(function (b) { return b.textContent; });
    buttons.forEach(function (b) { b.disabled = true; b.textContent = "Evaluating in EU…"; });

    try {
      const res = await fetch("/api/check", {
        method: "POST",
        headers: headers,
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        let errText = "Unable to complete check.";
        if (typeof data.message === "string" && data.message) {
          errText = data.message;
        } else if (typeof data.detail === "string" && data.detail) {
          errText = data.detail;
        } else if (Array.isArray(data.detail) && data.detail.length > 0) {
          errText = data.detail.map(function (item) {
            const loc = Array.isArray(item.loc) ? item.loc[item.loc.length - 1] : "";
            const label = loc ? String(loc).replace(/_/g, " ") + ": " : "";
            return label + (item.msg || "invalid value");
          }).join("; ");
        }
        showFormError(res.status === 429 ? "Quota Limit Reached" : "Check Error", errText, res.status === 429);
        return;
      }
      renderResult(data);
    } catch (_) {
      showFormError("Network Error", "Could not reach ChargeGate API. Please retry.", false);
    } finally {
      buttons.forEach(function (b, i) { b.disabled = false; b.textContent = origTexts[i]; });
    }
  }

  form.addEventListener("submit", runEvidenceCheck);
  const topBtn = document.getElementById("runCheckBtnTop");
  if (topBtn) {
    topBtn.addEventListener("click", runEvidenceCheck);
  }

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
      if (!lastDossierMd) return;
      track("dossier_exported", "print_pdf");
      window.print();
    });
  }
})();
