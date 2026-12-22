(() => {
  "use strict";

  const FRAME_SECONDS = 1 / 30;
  const PRE_ROLL_SECONDS = 0.3;

  const state = {
    session: null,
    mode: null,
    activeQueue: "must_review",
    activeFilter: "all",
    activeCardId: null,
    activeEvidenceTab: "fusion",
    stepSeconds: 2,
    mediaKind: null,
    allCuesByTime: [],
    lastSeekMs: 0,
  };

  const $ = (id) => document.getElementById(id);

  function fmtTimecode(ms) {
    if (typeof ms !== "number" || !Number.isFinite(ms) || ms < 0) return "00:00:00.000";
    const total = Math.floor(ms);
    const millis = total % 1000;
    const secTotal = Math.floor(total / 1000);
    const s = secTotal % 60;
    const minTotal = Math.floor(secTotal / 60);
    const m = minTotal % 60;
    const h = Math.floor(minTotal / 60);
    return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}.${String(millis).padStart(3, "0")}`;
  }

  function fmtPct(val, digits = 2) {
    if (typeof val !== "number" || !Number.isFinite(val)) return "—";
    return `${val.toFixed(digits)}%`;
  }

  function fmtRatioPct(val) {
    if (typeof val !== "number" || !Number.isFinite(val)) return "—";
    return `${(val * 100).toFixed(1)}%`;
  }

  function escapeHtml(text) {
    return String(text ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function highlightTokens(text, tokens) {
    let html = escapeHtml(text);
    if (!Array.isArray(tokens) || !tokens.length) return html;
    for (const tok of tokens) {
      if (!tok || tok.length < 1) continue;
      const escapedTok = escapeHtml(tok).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      html = html.replace(new RegExp(escapedTok, "g"), (m) => `<span class="hl-token">${m}</span>`);
    }
    return html;
  }

  let toastTimer = null;
  function showToast(msg, isError = false) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.toggle("error", isError);
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  function getActiveMediaEl() {
    const video = $("media-player");
    const audio = $("audio-player");
    return state.mediaKind === "audio" ? audio : video;
  }

  function getCurrentTimeMs() {
    const el = getActiveMediaEl();
    if (el && el.readyState > 0 && Number.isFinite(el.currentTime)) {
      return Math.round(el.currentTime * 1000);
    }
    return state.lastSeekMs;
  }

  function seekToMs(ms, { play = false } = {}) {
    const durationMs = state.session?.duration_ms || 0;
    const clamped = Math.max(0, durationMs > 0 ? Math.min(durationMs, ms) : ms);
    state.lastSeekMs = clamped;
    const el = getActiveMediaEl();
    if (el && el.src) {
      try {
        el.currentTime = clamped / 1000;
        if (play) {
          el.play().catch(() => {});
        }
      } catch (_) {}
    }
    updatePlayheadAndHud(clamped);
    syncActiveCueHighlight(clamped);
  }

  function stepPlayback(deltaSeconds) {
    const currentMs = getCurrentTimeMs();
    seekToMs(currentMs + Math.round(deltaSeconds * 1000), { play: false });
    showToast(`定位 ${deltaSeconds >= 0 ? "+" : ""}${deltaSeconds}s → ${fmtTimecode(state.lastSeekMs)}`);
  }

  function stepFrame(deltaFrames) {
    const el = getActiveMediaEl();
    if (el && !el.paused) {
      el.pause();
    }
    const currentMs = getCurrentTimeMs();
    const nextMs = Math.max(0, currentMs + Math.round(deltaFrames * FRAME_SECONDS * 1000));
    seekToMs(nextMs, { play: false });
    showToast(`逐帧 ${deltaFrames > 0 ? "+1f" : "-1f"} → ${fmtTimecode(state.lastSeekMs)}`);
  }

  function togglePlayPause() {
    const el = getActiveMediaEl();
    if (!el || !el.src) return;
    if (el.paused) {
      el.play().catch(() => {});
    } else {
      el.pause();
    }
  }

  function getCardCueList(card) {
    if (!card) return [];
    return [
      ...(card.context_before || []),
      ...(card.target_cues || []),
      ...(card.context_after || []),
    ];
  }

  function jumpAdjacentCue(direction) {
    const card = getActiveCard();
    const cues = getCardCueList(card);
    if (!cues.length) return;
    const curMs = getCurrentTimeMs();
    let idx = cues.findIndex((c) => curMs >= c.start_ms - 350 && curMs <= c.end_ms);
    if (idx === -1) {
      idx = direction > 0 ? 0 : cues.length - 1;
    } else {
      idx = Math.max(0, Math.min(cues.length - 1, idx + direction));
    }
    const target = cues[idx];
    seekToMs(Math.max(0, target.start_ms - PRE_ROLL_SECONDS * 1000), { play: false });
    showToast(`跳转 ${target.cue_id}（提前 0.3s）→ ${fmtTimecode(state.lastSeekMs)}`);
  }

  function getQueueCards(queueName = state.activeQueue) {
    const q = state.session?.review_queue || {};
    const list = q[queueName] || [];
    const decisions = state.session?.decisions || {};
    return list.filter((card) => {
      if (state.activeFilter === "all") return true;
      if (state.activeFilter === "unreviewed") return !decisions[card.card_id];
      return (card.rule_ids || []).includes(state.activeFilter);
    });
  }

  function getActiveCard() {
    const all = state.session?.review_queue?.all_cards || [];
    return all.find((c) => c.card_id === state.activeCardId) || null;
  }

  function selectCard(cardId, { seek = true } = {}) {
    const all = state.session?.review_queue?.all_cards || [];
    const card = all.find((c) => c.card_id === cardId);
    if (!card) return;
    state.activeCardId = card.card_id;
    if (card.queue && state.activeQueue !== card.queue) {
      state.activeQueue = card.queue;
      renderQueueTabs();
    }
    renderQueueList();
    renderActiveCard();
    highlightTimelineMarker(card.card_id);
    if (seek && typeof card.start_ms === "number") {
      seekToMs(Math.max(0, card.start_ms - PRE_ROLL_SECONDS * 1000), { play: false });
    }
  }

  function moveCard(delta) {
    const cards = getQueueCards();
    if (!cards.length) return;
    const idx = cards.findIndex((c) => c.card_id === state.activeCardId);
    const nextIdx = idx === -1 ? 0 : Math.max(0, Math.min(cards.length - 1, idx + delta));
    selectCard(cards[nextIdx].card_id, { seek: true });
  }

  function updatePlayheadAndHud(ms) {
    const durationMs = state.session?.duration_ms || 0;
    $("timecode-hud").textContent = `${fmtTimecode(ms)} / ${fmtTimecode(durationMs)}`;
    const pct = durationMs > 0 ? Math.max(0, Math.min(100, (ms / durationMs) * 100)) : 0;
    $("timeline-playhead").style.left = `${pct}%`;
    $("timeline-progress").style.width = `${pct}%`;
    $("timeline-track").setAttribute("aria-valuenow", String(Math.round(pct)));
  }

  function syncActiveCueHighlight(ms) {
    const card = getActiveCard();
    const cues = getCardCueList(card);
    const decisions = state.session?.decisions || {};
    const dec = card ? decisions[card.card_id] : null;
    const editsByCue = {};
    for (const edit of dec?.inline_edits || []) {
      editsByCue[edit.cue_id] = edit.after_chinese;
    }
    let activeCue = null;
    for (const row of document.querySelectorAll("#context-flow .cue-row")) {
      const s = Number(row.dataset.startMs);
      const e = Number(row.dataset.endMs);
      const isPlaying = ms >= s - 150 && ms <= e + 150;
      row.classList.toggle("playing", isPlaying);
      if (isPlaying && !activeCue) {
        activeCue = cues.find((c) => c.cue_id === row.dataset.cueId) || null;
      }
    }
    if (activeCue) {
      $("overlay-zh").textContent = editsByCue[activeCue.cue_id] || activeCue.chinese_text || "";
      $("overlay-en").textContent = activeCue.english_text || "";
    } else {
      $("overlay-zh").textContent = "";
      $("overlay-en").textContent = "";
    }
  }

  function renderDecisionBar() {
    const s = state.session;
    const gate = s.gate || {};
    const rm = s.review_metrics || {};
    const o1 = rm.o1 || {};
    const o2 = rm.o2 || {};
    const m1 = rm.m1 || {};
    const o3 = s.outcome_metrics?.O3 || {};

    $("asset-id-badge").textContent = s.asset_id || "unknown";

    const gateStatus = gate.gate_status || "BLOCKED";
    const gateBadge = $("gate-badge");
    gateBadge.textContent = gateStatus;
    gateBadge.className = `gate-pill gate-${gateStatus}`;

    const unresolvedS0 = gate.unresolved_s0_count ?? 0;
    $("unresolved-s0-count").textContent = String(unresolvedS0);
    $("jump-s0-btn").classList.toggle("zero", unresolvedS0 === 0);

    const keepStr = o1.keep_cue == null ? "—" : fmtRatioPct(o1.keep_cue);
    const hterStr = o1.one_minus_hter_zh == null ? "—" : fmtRatioPct(o1.one_minus_hter_zh);
    $("metric-o1").textContent = `${keepStr} / ${hterStr}`;

    const densStr = o2.cat_b_weighted_defect_density == null ? "—" : `${o2.cat_b_weighted_defect_density}/100`;
    $("metric-o2").textContent = `${densStr} · S0=${o2.confirmed_s0_total ?? unresolvedS0}`;

    $("metric-o3").textContent = o3.value == null ? "—" : fmtPct(o3.value);
    $("metric-m1").textContent = m1.cat_a_hit_rate == null ? "—" : `${fmtRatioPct(m1.cat_a_hit_rate)} (${m1.cat_a_hit_count}/${m1.cat_a_reviewed_count})`;

    $("continue-render-btn").disabled = !gate.hard_redline_passed || !s.capabilities?.can_continue_render;
    $("apply-rerun-btn").disabled = !s.capabilities?.can_apply_and_rerun;

    // Redline pills R1-R13
    const pillsEl = $("redline-pills");
    pillsEl.innerHTML = "";
    const redlines = gate.effective_redlines || {};
    const order = ["R1","R2","R3","R4","R5","R6","R7","R8","R9","R10","R11","R12","R13"];
    for (const r of order) {
      if (!(r in redlines)) continue;
      const st = redlines[r];
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `r-pill r-${st}`;
      btn.textContent = `${r} ${st}`;
      btn.title = `筛选 ${r}`;
      btn.addEventListener("click", () => {
        if (st === "FAIL" || st === "WAIVED") {
          state.activeQueue = "must_review";
          state.activeFilter = ["R8","R9","R10","R11","R12"].includes(r) ? r : "all";
          renderQueueTabs();
          renderFilters();
          renderQueueList();
          const list = getQueueCards();
          if (list.length) selectCard(list[0].card_id);
        }
      });
      pillsEl.appendChild(btn);
    }
  }

  function renderTimeline() {
    const markers = state.session?.review_queue?.timeline_markers || [];
    const durationMs = state.session?.duration_ms || 1;
    const container = $("timeline-markers");
    container.innerHTML = "";
    for (const m of markers) {
      const leftPct = Math.max(0, Math.min(99.5, (m.start_ms / durationMs) * 100));
      const widthPct = Math.max(0.45, ((Math.max(m.end_ms, m.start_ms + 1000) - m.start_ms) / durationMs) * 100);
      const el = document.createElement("div");
      el.className = `t-marker kind-${m.kind}`;
      el.dataset.cardId = m.card_id;
      el.style.left = `${leftPct}%`;
      el.style.width = `${Math.min(100 - leftPct, widthPct)}%`;
      el.title = `${fmtTimecode(m.start_ms)} · ${m.label}`;
      el.addEventListener("mouseenter", () => {
        $("timeline-hover-info").textContent = `${fmtTimecode(m.start_ms)} · ${m.label}`;
      });
      el.addEventListener("click", (ev) => {
        ev.stopPropagation();
        selectCard(m.card_id, { seek: true });
      });
      container.appendChild(el);
    }
    highlightTimelineMarker(state.activeCardId);
  }

  function highlightTimelineMarker(cardId) {
    for (const el of document.querySelectorAll("#timeline-markers .t-marker")) {
      el.classList.toggle("active", el.dataset.cardId === cardId);
    }
  }

  function renderBulletGauges() {
    const dm = state.session?.direct_metrics || {};
    const o3 = state.session?.outcome_metrics?.O3;
    const deltas = state.session?.comparison_summary?.kpi_deltas || {};
    const specs = [
      { id: "D1", label: "融合分歧率", max: 15, unit: "%" },
      { id: "D2", label: "中文语速 P95", max: 14, unit: "字/秒" },
      { id: "D3", label: "中文闪屏率", max: 20, unit: "条/h" },
      { id: "D4", label: "中文折行占比", max: 15, unit: "%" },
      { id: "D5", label: "Pass 1 改写率", max: 15, unit: "%" },
      { id: "D6", label: "Pass 2 拒合率", max: 50, unit: "%" },
    ];
    const grid = $("bullet-gauges");
    grid.innerHTML = "";
    for (const sp of specs) {
      const m = dm[sp.id] || {};
      const val = m.value;
      const band = m.comfort_band || [0, sp.max * 0.5];
      const leftPct = Math.min(100, (band[0] / sp.max) * 100);
      const widthPct = Math.max(2, Math.min(100 - leftPct, ((band[1] - band[0]) / sp.max) * 100));
      const valPct = typeof val === "number" ? Math.min(100, (val / sp.max) * 100) : 0;
      const outOfComfort = typeof val === "number" && (val < band[0] || val > band[1]);
      const deltaVal = deltas[m.key];
      const deltaStr = typeof deltaVal === "number" ? `Δ ${deltaVal > 0 ? "+" : ""}${deltaVal.toFixed(2)}` : "无基线";
      const extra = sp.id === "D6" && m.coverage_pct != null ? `合屏 ${m.coverage_pct}%` : `舒适 ${band[0]}–${band[1]}`;
      grid.insertAdjacentHTML("beforeend", `
        <div class="bullet-card">
          <div class="bullet-top">
            <span class="bullet-name">${sp.id} ${sp.label}</span>
            <span class="bullet-val">${val == null ? "—" : val}${val == null ? "" : " " + sp.unit}</span>
          </div>
          <div class="bullet-track">
            <div class="bullet-comfort" style="left:${leftPct}%;width:${widthPct}%"></div>
            <div class="bullet-bar ${outOfComfort ? "warn" : ""}" style="width:${valPct}%"></div>
          </div>
          <div class="bullet-foot"><span>${extra}</span><span class="mono">${deltaStr}</span></div>
        </div>
      `);
    }
    if (o3) {
      const val = o3.value ?? 0;
      grid.insertAdjacentHTML("beforeend", `
        <div class="bullet-card">
          <div class="bullet-top">
            <span class="bullet-name">O3 阅读舒适时长</span>
            <span class="bullet-val">${val}%</span>
          </div>
          <div class="bullet-track">
            <div class="bullet-comfort" style="left:92%;width:8%"></div>
            <div class="bullet-bar good" style="width:${Math.min(100, val)}%"></div>
          </div>
          <div class="bullet-foot"><span>物理舒适（非语义分）</span><span class="mono">目标 ≥92%</span></div>
        </div>
      `);
    }
  }

  function renderHealthFunnel() {
    const funnel = state.session?.health_funnel || [];
    const el = $("health-funnel");
    el.innerHTML = "";
    for (const stage of funnel) {
      const pm = stage.primary_metric || {};
      const st = stage.status || "PASS";
      el.insertAdjacentHTML("beforeend", `
        <div class="funnel-stage">
          <div class="funnel-top">
            <span class="funnel-title">${escapeHtml(stage.title)}</span>
            <span class="r-pill r-${st === "WARN" ? "NOT_RUN" : st}">${st}</span>
          </div>
          <div class="funnel-metric">${pm.value == null ? "—" : pm.value} <span class="muted-text">${escapeHtml(pm.unit || "")}</span></div>
          <div class="funnel-sub">${escapeHtml(pm.label || "")} · S0阻断: <strong>${stage.s0_blockers ?? 0}</strong></div>
        </div>
      `);
    }
  }

  function renderBaselineDrawer() {
    const comp = state.session?.comparison_summary || {};
    const fp = state.session?.config_fingerprint || {};
    const el = $("baseline-content");
    const baseline = comp.baseline;
    const fpRows = Object.entries(fp).map(([k, v]) => `<div><span class="muted-text">${escapeHtml(k)}:</span> <span class="mono">${escapeHtml(typeof v === "string" ? v : JSON.stringify(v))}</span></div>`).join("");
    if (!baseline) {
      el.innerHTML = `
        <div class="ev-box"><div class="ev-label">历史基线</div><div class="muted-text">暂无同资产历史基线快照（本次将作为首轮基线参考）。</div></div>
        <div class="ev-box"><div class="ev-label">当前配置指纹</div>${fpRows}</div>
      `;
      return;
    }
    const deltaHtml = Object.entries(comp.kpi_deltas || {}).map(([k, v]) =>
      `<div><span class="muted-text">${escapeHtml(k)}:</span> <span class="mono">${v > 0 ? "+" : ""}${v}</span></div>`
    ).join("");
    el.innerHTML = `
      <div class="ev-box"><div class="ev-label">对比基线 · ${escapeHtml(baseline.run_label)}</div>${deltaHtml || "<span class='muted-text'>无数值变化</span>"}</div>
      <div class="ev-box"><div class="ev-label">当前配置指纹</div>${fpRows}</div>
    `;
  }

  function renderQueueTabs() {
    const q = state.session?.review_queue || {};
    $("count-must").textContent = String((q.must_review || []).length);
    $("count-cata").textContent = String((q.cat_a || []).length);
    $("count-catb").textContent = String((q.cat_b || []).length);
    for (const tab of document.querySelectorAll("#queue-tabs .q-tab")) {
      tab.classList.toggle("active", tab.dataset.queue === state.activeQueue);
    }
  }

  function renderFilters() {
    for (const chip of document.querySelectorAll("#queue-filters .filter-chip")) {
      chip.classList.toggle("active", chip.dataset.filter === state.activeFilter);
    }
  }

  function renderQueueList() {
    const list = getQueueCards();
    const decisions = state.session?.decisions || {};
    const el = $("queue-list");
    el.innerHTML = "";
    if (!list.length) {
      el.innerHTML = `<div class="muted-text" style="padding:18px;text-align:center">当前筛选条件下无审片卡片</div>`;
      return;
    }
    for (const card of list) {
      const dec = decisions[card.card_id];
      const item = document.createElement("div");
      item.className = `q-item${card.card_id === state.activeCardId ? " active" : ""}`;
      item.dataset.cardId = card.card_id;
      const sevClass = card.severity === "s0" ? "badge-s0" : (card.severity === "s1" ? "badge-s1" : "badge-info");
      const ruleTag = (card.rule_ids && card.rule_ids.length) ? card.rule_ids.join("/") : (card.queue === "cat_b" ? "Cat-B" : `分 ${card.risk_score}`);
      const decLabel = dec ? (dec.action || dec.status || "").toUpperCase() : "";
      const decBadge = dec ? `<span class="badge badge-decision">${escapeHtml(decLabel)}${dec.r11_disposition ? "·" + escapeHtml(dec.r11_disposition.action) : ""}</span>` : "";
      item.innerHTML = `
        <div class="q-item-top">
          <span class="badge ${sevClass}">${escapeHtml(ruleTag)}</span>
          <span class="mono muted-text">${fmtTimecode(card.start_ms)}</span>
        </div>
        <div class="q-item-title">${escapeHtml(card.title)}</div>
        <div class="q-item-meta">
          <span class="mono">${escapeHtml((card.cue_ids || []).slice(0, 3).join(", "))}</span>
          ${decBadge}
        </div>
      `;
      item.addEventListener("click", () => selectCard(card.card_id, { seek: true }));
      el.appendChild(item);
    }
  }

  function renderActiveCard() {
    const card = getActiveCard();
    if (!card) {
      $("empty-card-state").classList.remove("hidden");
      $("active-card-view").classList.add("hidden");
      return;
    }
    $("empty-card-state").classList.add("hidden");
    $("active-card-view").classList.remove("hidden");

    const dec = (state.session?.decisions || {})[card.card_id] || null;
    const sevClass = card.severity === "s0" ? "badge-s0" : (card.severity === "s1" ? "badge-s1" : "badge-info");
    const badges = [
      `<span class="badge ${sevClass}">${escapeHtml((card.severity || "info").toUpperCase())}</span>`,
      `<span class="badge badge-score">风险分 ${card.risk_score ?? 0}</span>`,
      ...(card.rule_ids || []).map((r) => `<span class="badge badge-s0">${escapeHtml(r)}</span>`),
      `<span class="mono-chip">${escapeHtml(card.card_id)}</span>`,
    ];
    if (dec) {
      const decLabel = (dec.action || dec.status || "").toUpperCase();
      badges.push(`<span class="badge badge-decision">已处置: ${escapeHtml(decLabel)}</span>`);
    }
    $("card-badges").innerHTML = badges.join("");
    $("card-title").textContent = card.title || card.card_id;
    $("card-time-range").textContent = `${fmtTimecode(card.start_ms)} – ${fmtTimecode(card.end_ms)}`;
    $("card-push-reasons").innerHTML = (card.push_reasons || []).map(
      (r) => `<span class="reason-pill">${escapeHtml(r)}</span>`
    ).join("");

    // R11 Panel
    const pd = card.pause_detail;
    const r11Panel = $("r11-panel");
    if (pd) {
      r11Panel.classList.remove("hidden");
      $("r11-summary-text").textContent = `${pd.cue_id} · ${(pd.gap_ms / 1000).toFixed(2)}s 静音 · ${fmtTimecode(pd.pause_start_ms)}→${fmtTimecode(pd.pause_end_ms)}`;
      $("r11-visual").innerHTML = `
        <span class="r11-word">${escapeHtml(pd.left_word)}</span>
        <span class="r11-gap-bar">静音 ${(pd.gap_ms / 1000).toFixed(2)}s</span>
        <span class="r11-word">${escapeHtml(pd.right_word)}</span>
      `;
      const currentAction = dec?.r11_disposition?.action || null;
      for (const btn of r11Panel.querySelectorAll("[data-r11-action]")) {
        btn.classList.toggle("selected", btn.dataset.r11Action === currentAction);
      }
      $("r11-split-inputs").classList.toggle("hidden", currentAction !== "split_at_pause");
      $("r11-split-left").value = dec?.r11_disposition?.split_chinese_left || "";
      $("r11-split-right").value = dec?.r11_disposition?.split_chinese_right || "";
    } else {
      r11Panel.classList.add("hidden");
    }

    // Context flow + inline editing on target cues (or 3-way candidate picker for pre_chunking mode)
    const flow = $("context-flow");
    flow.innerHTML = "";
    if (card.candidates) {
      const cands = card.candidates;
      const box = document.createElement("div");
      box.className = "cue-row target";
      box.innerHTML = `
        <div class="cue-row-meta">
          <span class="mono"><strong>${escapeHtml(card.item_id || card.card_id)}</strong> · ${fmtTimecode(card.start_ms)} → ${fmtTimecode(card.end_ms)} · Arbiter: ${escapeHtml(card.arbiter_status || "n/a")}</span>
        </div>
        <div class="cue-en-line" style="margin:6px 0;opacity:0.85">${escapeHtml(card.context_before_text || "")} <mark>${escapeHtml(cands.whisper || cands.official || "[空]")}</mark> ${escapeHtml(card.context_after_text || "")}</div>
        <div style="display:flex;flex-wrap:wrap;gap:8px;margin-top:8px">
          <button type="button" class="btn btn-secondary btn-xs" data-fusion-action="adopt_official">采用官网: ${escapeHtml(cands.official || "[空]")}</button>
          <button type="button" class="btn btn-secondary btn-xs" data-fusion-action="adopt_whisper">采用 Whisper: ${escapeHtml(cands.whisper || "[空]")}</button>
          ${cands.parakeet != null ? `<button type="button" class="btn btn-secondary btn-xs" data-fusion-action="adopt_parakeet">采用 Parakeet: ${escapeHtml(cands.parakeet || "[空]")}</button>` : ""}
          <button type="button" class="btn btn-ghost btn-xs" data-fusion-action="delete_asr">删除 ASR 词</button>
          <button type="button" class="btn btn-ghost btn-xs" data-fusion-action="confirm_drop">确认原声未说 (消解R10)</button>
        </div>
        <div class="inline-editor" style="margin-top:8px;display:flex;gap:6px">
          <input type="text" id="fusion-custom-input" value="${escapeHtml(dec?.custom_text || card.recommended_text || "")}" placeholder="自定义人工听写英文...">
          <button type="button" class="btn btn-primary btn-xs" id="fusion-custom-save">保存听写</button>
        </div>
      `;
      box.addEventListener("click", async (ev) => {
        const btn = ev.target.closest("[data-fusion-action]");
        if (!btn) return;
        await submitFusionDecision(card.item_id || card.card_id, btn.dataset.fusionAction, null);
      });
      box.querySelector("#fusion-custom-save").addEventListener("click", async () => {
        const txt = box.querySelector("#fusion-custom-input").value.trim();
        if (!txt) return;
        await submitFusionDecision(card.item_id || card.card_id, "custom_text", txt);
      });
      flow.appendChild(box);
      return;
    }
    const editsByCue = {};
    for (const edit of dec?.inline_edits || []) {
      editsByCue[edit.cue_id] = edit;
    }

    const renderCueRow = (cue, isTarget) => {
      const existingEdit = editsByCue[cue.cue_id];
      const currentZh = existingEdit ? existingEdit.after_chinese : cue.chinese_text;
      const row = document.createElement("div");
      row.className = `cue-row${isTarget ? " target" : ""}`;
      row.dataset.cueId = cue.cue_id;
      row.dataset.startMs = String(cue.start_ms);
      row.dataset.endMs = String(cue.end_ms);
      const tokens = cue.highlight_tokens || [];
      row.innerHTML = `
        <div class="cue-row-meta">
          <span class="mono"><strong>${escapeHtml(cue.cue_id)}</strong> ${cue.chinese_display_group_id ? `(${escapeHtml(cue.chinese_display_group_id)})` : ""} · ${fmtTimecode(cue.start_ms)} → ${fmtTimecode(cue.end_ms)}</span>
          <span class="mono">ZH CPS ${cue.zh_cps ?? "—"} ${isTarget ? "· 目标句" : "· 上下文"}</span>
        </div>
        <div class="cue-zh-line">${highlightTokens(currentZh, tokens)}</div>
        <div class="cue-en-line">${highlightTokens(cue.english_text, tokens)}</div>
      `;
      row.addEventListener("click", (ev) => {
        if (ev.target.closest(".inline-editor")) return;
        seekToMs(Math.max(0, cue.start_ms - PRE_ROLL_SECONDS * 1000), { play: true });
      });

      if (isTarget) {
        const editorWrap = document.createElement("div");
        editorWrap.className = "inline-editor";
        const input = document.createElement("input");
        input.type = "text";
        input.value = currentZh;
        input.dataset.cueId = cue.cue_id;
        input.dataset.beforeChinese = cue.chinese_text;
        input.dataset.displayGroupId = cue.chinese_display_group_id || "";
        input.placeholder = "直接内联修改中文字幕...";
        const saveBtn = document.createElement("button");
        saveBtn.type = "button";
        saveBtn.className = "btn btn-primary btn-xs";
        saveBtn.textContent = "保存改字";
        const commitEdit = () => {
          saveInlineEdit(card, cue, input.value);
        };
        saveBtn.addEventListener("click", commitEdit);
        input.addEventListener("keydown", (ev) => {
          if (ev.key === "Enter") {
            ev.preventDefault();
            commitEdit();
          }
        });
        editorWrap.appendChild(input);
        editorWrap.appendChild(saveBtn);
        row.appendChild(editorWrap);
        if (existingEdit && existingEdit.before_chinese !== existingEdit.after_chinese) {
          row.insertAdjacentHTML("beforeend", `<div class="edit-diff-badge">已修订: 「${escapeHtml(existingEdit.before_chinese)}」 → 「${escapeHtml(existingEdit.after_chinese)}」</div>`);
        }
      }
      flow.appendChild(row);
    };

    for (const c of card.context_before || []) renderCueRow(c, false);
    for (const c of card.target_cues || []) renderCueRow(c, true);
    for (const c of card.context_after || []) renderCueRow(c, false);

    // Upstream evidence
    renderEvidenceBody(card);

    // Tag buttons & note
    const activeStatus = dec?.status || null;
    for (const btn of document.querySelectorAll("#tag-buttons .tag-btn")) {
      btn.classList.toggle("active", btn.dataset.status === activeStatus);
    }
    $("decision-note").value = dec?.note || "";
  }

  function renderEvidenceBody(card) {
    const ev = card.upstream_evidence || {};
    const body = $("evidence-body");
    for (const tab of document.querySelectorAll("#evidence-tabs .e-tab")) {
      tab.classList.toggle("active", tab.dataset.ev === state.activeEvidenceTab);
    }
    if (state.activeEvidenceTab === "fusion") {
      const f = ev.fusion || {};
      const drops = (f.dropped_official || []).map((d) => `
        <div class="ev-box" style="border-color:rgba(239,68,68,.5);margin-bottom:8px">
          <div class="ev-label" style="color:#fca5a5">R10 官网稿丢弃片段（${d.token_count} 词 / ${d.content_word_count} 实词）</div>
          <div>${escapeHtml(d.dropped_text)}</div>
          <div class="muted-text" style="margin-top:4px">${escapeHtml(d.reason || "")}</div>
        </div>
      `).join("");
      const divs = (f.divergences || []).map((d) =>
        `<span class="div-chip">${escapeHtml(d.match_type)}: ${escapeHtml(d.official_text || "∅")} ↔ ${escapeHtml(d.asr_text || "∅")} (score=${d.alignment_score ?? "—"})</span>`
      ).join("");
      body.innerHTML = `
        ${drops}
        <div class="ev-grid">
          <div class="ev-box"><div class="ev-label">官网稿原文 (Official)</div><div>${escapeHtml(f.official_text || "（无官网稿词级映射）")}</div></div>
          <div class="ev-box"><div class="ev-label">ASR 识别原文 (min score=${f.min_alignment_score ?? "—"})</div><div>${escapeHtml(f.asr_text || "（无 ASR 对齐证据）")}</div></div>
        </div>
        <div>${divs || "<span class='muted-text'>词级对齐无显著分歧</span>"}</div>
      `;
    } else if (state.activeEvidenceTab === "pass1") {
      const items = ev.pass1 || [];
      if (!items.length) {
        body.innerHTML = `<div class="muted-text">当前卡片未触发 Pass 1 改写窗口</div>`;
        return;
      }
      body.innerHTML = items.map((w) => `
        <div class="ev-box" style="margin-bottom:8px">
          <div class="ev-label">${escapeHtml(w.window_id || "Pass 1")} · 触发 ${(w.triggers || []).join(",")} · Judge=${escapeHtml(w.decision || "—")}</div>
          <div style="margin-bottom:4px"><strong>改写前:</strong> ${escapeHtml(w.before_chinese)}</div>
          <div style="margin-bottom:4px"><strong>改写后:</strong> ${escapeHtml(w.after_chinese)}</div>
          <div class="muted-text">Judge 理由: ${escapeHtml(w.guidance || "无")}</div>
        </div>
      `).join("");
    } else {
      const items = ev.pass2 || [];
      if (!items.length) {
        body.innerHTML = `<div class="muted-text">当前卡片未涉及 Pass 2 单行合屏候选组</div>`;
        return;
      }
      body.innerHTML = items.map((g) => `
        <div class="ev-box" style="margin-bottom:8px">
          <div class="ev-label">${escapeHtml(g.group_id || "Pass 2")} · action=${escapeHtml(g.action || "—")} ${g.fallback_reason ? "· 拒合原因: " + escapeHtml(g.fallback_reason) : ""}</div>
          <div><strong>合屏前:</strong> ${escapeHtml(g.before_chinese || "—")}</div>
          <div><strong>合屏后:</strong> ${escapeHtml(g.after_chinese || "（保持原两屏）")}</div>
        </div>
      `).join("");
    }
  }

  async function postDecision(payload, message) {
    $("save-status").textContent = "保存中...";
    try {
      const res = await fetch(`/api/decisions?mode=${encodeURIComponent(state.mode)}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "保存失败");
      state.session = data;
      renderDecisionBar();
      renderQueueList();
      renderActiveCard();
      const targetFile = state.mode === "pre_chunking" ? "fusion_review_decisions.json" : "review_decisions.json";
      $("save-status").textContent = `已自动落盘 · ${targetFile} · ${new Date().toLocaleTimeString()}`;
      showToast(message || `裁决已写入 ${targetFile}`);
    } catch (err) {
      $("save-status").textContent = "保存失败";
      showToast(err.message, true);
    }
  }

  async function submitFusionDecision(itemId, action, customText) {
    const note = $("decision-note")?.value ?? "";
    const payload = {
      item_id: itemId,
      action,
      note,
      actual_listening_evidence: true,
    };
    if (customText !== null) {
      payload.custom_text = customText;
    }
    await postDecision(payload, `已保存切块前核听裁决 ${itemId} → ${action}`);
  }

  function buildBaseDecisionPayload(card, overrides = {}) {
    const existing = (state.session?.decisions || {})[card.card_id] || {};
    return {
      card_id: card.card_id,
      queue: card.queue,
      status: overrides.status ?? existing.status ?? "pass",
      note: overrides.note ?? $("decision-note")?.value ?? existing.note ?? "",
      inline_edits: overrides.inline_edits ?? existing.inline_edits ?? [],
      r11_disposition: overrides.r11_disposition !== undefined ? overrides.r11_disposition : (existing.r11_disposition ?? null),
    };
  }

  function tagActiveCard(status) {
    const card = getActiveCard();
    if (!card) return;
    postDecision(buildBaseDecisionPayload(card, { status }), `已标记 ${card.card_id} → ${status.toUpperCase()}`);
  }

  function saveInlineEdit(card, cue, newChinese) {
    const cleaned = String(newChinese || "").trim();
    if (!cleaned) {
      showToast("中文字幕不能为空", true);
      return;
    }
    const existing = (state.session?.decisions || {})[card.card_id] || {};
    const edits = (existing.inline_edits || []).filter((e) => e.cue_id !== cue.cue_id);
    if (cleaned !== cue.chinese_text.trim()) {
      edits.push({
        cue_id: cue.cue_id,
        before_chinese: cue.chinese_text,
        after_chinese: cleaned,
        display_group_id: cue.chinese_display_group_id || null,
      });
    }
    const nextStatus = existing.status || (card.queue === "cat_b" ? "pass" : "s1");
    postDecision(
      buildBaseDecisionPayload(card, { status: nextStatus, inline_edits: edits }),
      `已保存 ${cue.cue_id} 改字并刷新 O1/O2/M1`
    );
  }

  function applyR11Action(action, { splitLeft = null, splitRight = null } = {}) {
    const card = getActiveCard();
    if (!card || !card.pause_detail) return;
    const pd = card.pause_detail;
    const disp = {
      action,
      cue_id: pd.cue_id,
      pause_word_index: pd.pause_word_index,
      pause_start_ms: pd.pause_start_ms,
      pause_end_ms: pd.pause_end_ms,
      split_chinese_left: splitLeft || null,
      split_chinese_right: splitRight || null,
      note: $("decision-note")?.value || "",
    };
    const nextStatus = action === "waive" ? "waive" : "pass";
    postDecision(
      buildBaseDecisionPayload(card, { status: nextStatus, r11_disposition: disp }),
      `R11 处置已保存: ${pd.cue_id} → ${action}`
    );
  }

  function setupMedia() {
    const media = state.session?.media || {};
    const select = $("media-source-select");
    select.innerHTML = "";
    const options = [];
    if (media.has_rendered_video) options.push({ kind: "rendered_video", label: "成片视频", url: media.rendered_video_url });
    if (media.has_source_video) options.push({ kind: "source_video", label: "原始视频", url: media.source_video_url });
    if (media.has_audio) options.push({ kind: "audio", label: "原声音频", url: media.audio_url });

    const videoEl = $("media-player");
    const audioEl = $("audio-player");
    const placeholder = $("player-placeholder");

    if (!options.length) {
      select.innerHTML = `<option value="">无本地媒体</option>`;
      videoEl.classList.add("hidden");
      audioEl.classList.add("hidden");
      placeholder.classList.remove("hidden");
      state.mediaKind = null;
      return;
    }

    for (const opt of options) {
      const o = document.createElement("option");
      o.value = opt.kind;
      o.textContent = opt.label;
      select.appendChild(o);
    }

    const loadKind = (kind) => {
      const chosen = options.find((o) => o.kind === kind) || options[0];
      state.mediaKind = chosen.kind;
      select.value = chosen.kind;
      if (chosen.kind === "audio") {
        videoEl.pause();
        videoEl.classList.add("hidden");
        placeholder.classList.remove("hidden");
        audioEl.src = chosen.url;
      } else {
        audioEl.pause();
        placeholder.classList.add("hidden");
        videoEl.classList.remove("hidden");
        if (!videoEl.src.endsWith(chosen.url)) {
          videoEl.src = chosen.url;
        }
      }
    };

    select.onchange = () => loadKind(select.value);
    loadKind(state.mediaKind || options[0].kind);
  }

  function bindEvents() {
    const videoEl = $("media-player");
    const audioEl = $("audio-player");
    for (const el of [videoEl, audioEl]) {
      el.addEventListener("timeupdate", () => {
        const ms = Math.round(el.currentTime * 1000);
        state.lastSeekMs = ms;
        updatePlayheadAndHud(ms);
        syncActiveCueHighlight(ms);
      });
      el.addEventListener("play", () => { $("btn-play-pause").textContent = "❚❚ 暂停"; });
      el.addEventListener("pause", () => { $("btn-play-pause").textContent = "▶ 播放"; });
    }

    $("btn-play-pause").addEventListener("click", togglePlayPause);
    $("btn-step-back").addEventListener("click", () => stepPlayback(-state.stepSeconds));
    $("btn-step-fwd").addEventListener("click", () => stepPlayback(state.stepSeconds));
    $("btn-step-back-fine").addEventListener("click", () => stepPlayback(-0.5));
    $("btn-step-fwd-fine").addEventListener("click", () => stepPlayback(0.5));
    $("btn-prev-cue").addEventListener("click", () => jumpAdjacentCue(-1));
    $("btn-next-cue").addEventListener("click", () => jumpAdjacentCue(1));
    $("btn-frame-back").addEventListener("click", () => stepFrame(-1));
    $("btn-frame-fwd").addEventListener("click", () => stepFrame(1));

    $("step-selector").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-step]");
      if (!btn) return;
      state.stepSeconds = Number(btn.dataset.step);
      for (const b of document.querySelectorAll("#step-selector .seg-btn")) {
        b.classList.toggle("active", b === btn);
      }
      $("btn-step-back").textContent = `← -${state.stepSeconds}s`;
      $("btn-step-fwd").textContent = `+${state.stepSeconds}s →`;
      $("step-hud").textContent = `步长 ±${state.stepSeconds}s · 精调 ±0.5s`;
      $("shortcut-step-label").textContent = String(state.stepSeconds);
    });

    $("playback-rate").addEventListener("change", (ev) => {
      const rate = Number(ev.target.value);
      videoEl.playbackRate = rate;
      audioEl.playbackRate = rate;
    });

    // Timeline click scrub
    $("timeline-track").addEventListener("click", (ev) => {
      const rect = ev.currentTarget.getBoundingClientRect();
      const ratio = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
      const targetMs = Math.round(ratio * (state.session?.duration_ms || 0));
      seekToMs(targetMs, { play: false });
      // Select nearest marker if within 15s
      const markers = state.session?.review_queue?.timeline_markers || [];
      let nearest = null;
      let bestDist = Infinity;
      for (const m of markers) {
        const dist = Math.abs(m.start_ms - targetMs);
        if (dist < bestDist) {
          bestDist = dist;
          nearest = m;
        }
      }
      if (nearest && bestDist <= 30_000) {
        selectCard(nearest.card_id, { seek: false });
      }
    });

    // Jump to first unresolved S0
    $("jump-s0-btn").addEventListener("click", () => {
      const must = state.session?.review_queue?.must_review || [];
      const decisions = state.session?.decisions || {};
      const firstUnresolved = must.find((c) => c.severity === "s0" && !decisions[c.card_id]) || must[0];
      if (firstUnresolved) {
        state.activeQueue = "must_review";
        state.activeFilter = "all";
        renderQueueTabs();
        renderFilters();
        selectCard(firstUnresolved.card_id, { seek: true });
      } else {
        showToast("当前无未处置 S0 红线！");
      }
    });

    // Mode switch (final_qc / pre_chunking)
    $("mode-switch").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-mode]");
      if (!btn || btn.dataset.mode === state.mode) return;
      if (btn.dataset.mode === "pre_chunking") {
        window.location.href = "/?mode=pre_chunking";
        return;
      }
      state.mode = btn.dataset.mode;
      for (const b of document.querySelectorAll("#mode-switch .mode-btn")) {
        b.classList.toggle("active", b === btn);
      }
      loadSession();
    });

    // Queue tabs & filters
    $("queue-tabs").addEventListener("click", (ev) => {
      const tab = ev.target.closest("[data-queue]");
      if (!tab) return;
      state.activeQueue = tab.dataset.queue;
      state.activeFilter = "all";
      renderQueueTabs();
      renderFilters();
      renderQueueList();
      const cards = getQueueCards();
      if (cards.length) selectCard(cards[0].card_id, { seek: false });
    });

    $("queue-filters").addEventListener("click", (ev) => {
      const chip = ev.target.closest("[data-filter]");
      if (!chip) return;
      state.activeFilter = chip.dataset.filter;
      renderFilters();
      renderQueueList();
    });

    // Evidence tabs
    $("evidence-tabs").addEventListener("click", (ev) => {
      const tab = ev.target.closest("[data-ev]");
      if (!tab) return;
      state.activeEvidenceTab = tab.dataset.ev;
      const card = getActiveCard();
      if (card) renderEvidenceBody(card);
    });

    // Card prev/next
    $("btn-prev-card").addEventListener("click", () => moveCard(-1));
    $("btn-next-card").addEventListener("click", () => moveCard(1));

    // Tag buttons
    $("tag-buttons").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-status]");
      if (!btn) return;
      tagActiveCard(btn.dataset.status);
    });

    // Note save
    const saveNote = () => {
      const card = getActiveCard();
      if (!card) return;
      postDecision(buildBaseDecisionPayload(card, { note: $("decision-note").value }), "审片备注已保存");
    };
    $("save-note-btn").addEventListener("click", saveNote);
    $("decision-note").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        saveNote();
      }
    });

    // R11 actions
    $("r11-panel").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-r11-action]");
      if (!btn) return;
      const action = btn.dataset.r11Action;
      if (action === "split_at_pause") {
        $("r11-split-inputs").classList.remove("hidden");
        applyR11Action("split_at_pause", {
          splitLeft: $("r11-split-left").value.trim() || null,
          splitRight: $("r11-split-right").value.trim() || null,
        });
      } else {
        $("r11-split-inputs").classList.add("hidden");
        applyR11Action(action);
      }
    });
    $("r11-split-confirm").addEventListener("click", () => {
      applyR11Action("split_at_pause", {
        splitLeft: $("r11-split-left").value.trim() || null,
        splitRight: $("r11-split-right").value.trim() || null,
      });
    });

    // Toggle Overview Deck & Baseline Drawer
    $("toggle-deck-btn").addEventListener("click", () => {
      const deck = $("overview-deck");
      const hidden = deck.classList.toggle("hidden");
      $("toggle-deck-btn").setAttribute("aria-expanded", String(!hidden));
    });
    $("baseline-btn").addEventListener("click", () => $("baseline-drawer").classList.toggle("hidden"));
    $("close-baseline-btn").addEventListener("click", () => $("baseline-drawer").classList.add("hidden"));

    // Signoff / Apply & Rerun / Continue Render
    $("signoff-btn").addEventListener("click", async () => {
      try {
        const res = await fetch(`/api/signoff?mode=${encodeURIComponent(state.mode)}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ signed_by: "reviewer", decision: "approved", note: "WebUI 签字放行" }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || "签字放行失败");
        state.session = data;
        renderDecisionBar();
        showToast("已签字放行，门禁状态更新为 READY");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("apply-rerun-btn").addEventListener("click", async () => {
      try {
        showToast("正在应用修订并重检 QC...");
        const res = await fetch(`/api/apply-and-rerun?mode=${encodeURIComponent(state.mode)}`, { method: "POST" });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || "应用修订失败");
        state.session = data;
        renderAll();
        showToast("已完成修订叠加重导出与 QC 重检");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("continue-render-btn").addEventListener("click", async () => {
      try {
        showToast("正在触发全片烧录...");
        const res = await fetch("/api/continue-render", { method: "POST" });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || "烧录触发失败");
        showToast(`烧录已返回: ${data.status || "ok"}`);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Global Editor-Grade Keyboard Handler (non-input mode)
    document.addEventListener("keydown", (ev) => {
      const tag = (ev.target?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select" || ev.target?.isContentEditable) {
        return;
      }
      if (ev.key === "ArrowLeft") {
        ev.preventDefault();
        stepPlayback(ev.shiftKey ? -0.5 : -state.stepSeconds);
      } else if (ev.key === "ArrowRight") {
        ev.preventDefault();
        stepPlayback(ev.shiftKey ? 0.5 : state.stepSeconds);
      } else if (ev.key === " ") {
        ev.preventDefault();
        togglePlayPause();
      } else if (ev.key === "[") {
        ev.preventDefault();
        jumpAdjacentCue(-1);
      } else if (ev.key === "]") {
        ev.preventDefault();
        jumpAdjacentCue(1);
      } else if (ev.key === ",") {
        ev.preventDefault();
        stepFrame(-1);
      } else if (ev.key === ".") {
        ev.preventDefault();
        stepFrame(1);
      } else if (ev.key === "1") {
        ev.preventDefault();
        tagActiveCard("pass");
      } else if (ev.key === "2") {
        ev.preventDefault();
        tagActiveCard("s0");
      } else if (ev.key === "3") {
        ev.preventDefault();
        tagActiveCard("s1");
      } else if (ev.key === "4") {
        ev.preventDefault();
        tagActiveCard("s2");
      } else if (ev.key === "w" || ev.key === "W") {
        ev.preventDefault();
        tagActiveCard("waive");
      } else if (ev.key === "j" || ev.key === "J") {
        ev.preventDefault();
        moveCard(1);
      } else if (ev.key === "k" || ev.key === "K") {
        ev.preventDefault();
        moveCard(-1);
      }
    });
  }

  function renderAll() {
    renderDecisionBar();
    renderTimeline();
    renderBulletGauges();
    renderHealthFunnel();
    renderBaselineDrawer();
    renderQueueTabs();
    renderFilters();
    setupMedia();

    const currentStillExists = getActiveCard();
    if (!currentStillExists) {
      const q = state.session?.review_queue || {};
      const first = (q.must_review || [])[0] || (q.cat_a || [])[0] || (q.cat_b || [])[0];
      if (first) {
        state.activeQueue = first.queue;
        renderQueueTabs();
        selectCard(first.card_id, { seek: true });
      } else {
        renderQueueList();
        renderActiveCard();
      }
    } else {
      renderQueueList();
      renderActiveCard();
    }
  }

  async function loadSession() {
    try {
      const url = state.mode ? `/api/session?mode=${encodeURIComponent(state.mode)}` : "/api/session";
      const res = await fetch(url);
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "加载审片会话失败");
      state.session = data;
      if (data.mode) {
        state.mode = data.mode;
        for (const b of document.querySelectorAll("#mode-switch .mode-btn")) {
          b.classList.toggle("active", b.dataset.mode === state.mode);
        }
      }
      renderAll();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  bindEvents();
  loadSession();
})();
