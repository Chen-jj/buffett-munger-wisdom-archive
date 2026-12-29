(() => {
  "use strict";

  const TRIGGER_META = {
    F1: { short: "F1 丢词", full: "F1 官网大段未识别", hint: "官网逐字稿多出连续实词，请听原声确认是被吞词还是原声未说" },
    F2: { short: "F2 事实", full: "F2 事实 / 数字 / 否定翻转", hint: "涉及否定词、数字或关键事实方向冲突，高危必核" },
    F3: { short: "F3 分歧", full: "F3 三方分歧 / 专名冲突", hint: "两路 ASR 与官网逐字稿读数不一致，请以原声切片为准" },
    F4: { short: "F4 回声", full: "F4 句尾重复回声", hint: "疑似段落尾部 ASR 幻觉重复词，请确认保留或删除" },
    F5: { short: "F5 吞词", full: "F5 时长膨胀 / 疑吞词", hint: "连续语流中出现异常拉长词或极低语速，疑似漏听" },
  };

  const ACTION_LABELS = {
    adopt_whisper: "采用 Whisper",
    adopt_parakeet: "采用 Parakeet",
    adopt_official: "采用官网稿",
    custom_text: "自定义听写",
    delete_asr: "删除 ASR 词",
    confirm_drop: "确认原声未说",
    keep_default: "保留系统默认",
  };

  const ARBITER_LABELS = {
    ok: "Parakeet 已复核",
    abstain: "Parakeet 弃权",
    abstained: "Parakeet 弃权",
    disabled: "单路模式",
    error: "复核异常",
  };

  function isArbiterAbstained(item) {
    return item?.arbiter_status === "abstain" || item?.arbiter_status === "abstained";
  }

  function isParakeetEffective(item) {
    return item?.arbiter_status === "ok" && item?.candidates?.parakeet != null;
  }

  function resolveCandidateAction(item, srcKey) {
    const cands = item?.candidates || {};
    const hasWhisperText = Boolean(String(cands.whisper || "").trim());
    const hasOfficialText = Boolean(String(cands.official || "").trim());
    const hasAsr = Boolean((item?.asr_word_ids || []).length || hasWhisperText);
    const hasOfficial = Boolean((item?.official_token_ids || []).length || hasOfficialText);

    if (srcKey === "whisper") {
      if (hasWhisperText) return { action: "adopt_whisper", cta: "点击采纳此版本" };
      if (hasOfficial) return { action: "confirm_drop", cta: "点击采纳空结果（确认原声未说）" };
      return { action: null, cta: "不可直接采纳（空文本）" };
    }
    if (srcKey === "parakeet") {
      if (!isParakeetEffective(item)) return { action: null, cta: "未完成复核，不可采纳" };
      if (String(cands.parakeet || "").trim()) return { action: "adopt_parakeet", cta: "点击采纳此版本" };
      if (hasAsr && !hasOfficialText) return { action: "delete_asr", cta: "点击采纳空结果（删除多出 ASR 词）" };
      if (!hasWhisperText && hasOfficial) return { action: "confirm_drop", cta: "点击采纳空结果（确认原声未说）" };
      return { action: null, cta: "不可直接采纳（空文本）" };
    }
    if (srcKey === "official") {
      if (hasOfficialText) return { action: "adopt_official", cta: "点击采纳此版本" };
      if (hasAsr) return { action: "delete_asr", cta: "点击采纳空结果（删除多出 ASR 词）" };
      return { action: null, cta: "不可直接采纳（空文本）" };
    }
    return { action: null, cta: "不可直接采纳（空文本）" };
  }

  const state = {
    session: null,
    activeItemId: null,
    statusFilter: "all",
    triggerFilter: "all",
    padMs: 2500,
    playbackRate: 1,
    loopSlice: false,
    autoAdvance: localStorage.getItem("asr_review_auto_advance") !== "0",
    theme: localStorage.getItem("asr_review_theme") || "light",

    // Current audio slice runtime
    sliceCache: new Map(),
    sliceReqToken: 0,
    currentSlice: null, // { startMs, endMs, durationSec, peaks, conflictStartSec, conflictEndSec }
    conflictStopSec: null,
    rafId: null,
    hoverRatio: null,
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(text) {
    return String(text ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function fmtTimestamp(ms) {
    if (typeof ms !== "number" || !Number.isFinite(ms) || ms < 0) return "00:00:00.0";
    const total = Math.floor(ms);
    const tenths = Math.floor((total % 1000) / 100);
    const secTotal = Math.floor(total / 1000);
    const s = secTotal % 60;
    const minTotal = Math.floor(secTotal / 60);
    const m = minTotal % 60;
    const h = Math.floor(minTotal / 60);
    return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}.${tenths}`;
  }

  function fmtSec(sec) {
    if (typeof sec !== "number" || !Number.isFinite(sec) || sec < 0) return "0.00s";
    return `${sec.toFixed(2)}s`;
  }

  function normCompare(text) {
    return String(text || "")
      .toLowerCase()
      .replace(/[^a-z0-9']+/g, " ")
      .trim();
  }

  function truncate(text, maxLen = 28) {
    const clean = String(text || "").trim();
    if (!clean) return "";
    return clean.length > maxLen ? `${clean.slice(0, maxLen - 1)}…` : clean;
  }

  function humanizeReason(item) {
    const raw = String(item.reason || "").trim();
    const codes = item.rule_ids || [];
    if (!raw) {
      const first = TRIGGER_META[codes[0]];
      return first ? first.hint : "请回听本题音频切片并确认最终英文文本。";
    }
    const dropMatch = raw.match(/F1_large_official_drop\((\d+)w\)/);
    if (dropMatch) {
      return `官网逐字稿多出连续 ${dropMatch[1]} 个实词未被 ASR 对齐，请听原声判断是被漏听还是原声未念出。`;
    }
    if (raw.includes("F2_dual_asr_refutes_official")) {
      return "Whisper 与 Parakeet 双路一致，但与官网逐字稿在关键事实 / 否定 / 数字上相反，请听原声拍板。";
    }
    if (raw.includes("F2_suspicious_negation_expansion")) {
      return "疑似否定词跨度异常扩张，请核听原声确认肯定 / 否定语气。";
    }
    if (raw.includes("F2_unrecovered_official_negation_in_silence")) {
      return "静音区附近存在未恢复的官网否定词，请听原声确认是否念出。";
    }
    if (raw.includes("F2_parakeet_silent_on_asr_only")) {
      return "Whisper 听出高危词（否定 / 数字），但 Parakeet 未听到对应语音，请核听确认。";
    }
    if (raw.includes("F4_segment_tail_repetition_echo") || raw.includes("segment_tail_2gram_repetition_echo")) {
      return "段落尾部出现疑似 ASR 重复回声词，请听原声确认是否删除。";
    }
    const inflatedMatch = raw.match(/inflated.*_(\d+)ms/);
    if (inflatedMatch) {
      return `单词时长异常拉长至 ${(Number(inflatedMatch[1]) / 1000).toFixed(2)}s，疑似吞词或连读漏识别。`;
    }
    if (raw.includes("low_speech_rate")) {
      return "连续语音区间语速异常偏低，疑似存在大段漏识别。";
    }
    if (raw.includes("three_way_disagreement")) {
      return "Whisper、Parakeet 与官网逐字稿三方读数互不一致，请以原声切片为准。";
    }
    if (raw.includes("arbiter_abstained")) {
      return "Parakeet 局部锚点未能稳定对齐而弃权，需人工核听原声切片。";
    }
    if (raw.includes("divergent_proper_noun") || raw.includes("oov_proper_noun")) {
      return "专有名词或生僻词发音与文本存在明显分歧，请核听原声拼写。";
    }
    if (raw.includes("multi_word_dual_asr_contradiction")) {
      return "两路 ASR 在多词短语上一致反驳官网逐字稿，请核听确认。";
    }
    return `${TRIGGER_META[codes[0]]?.hint || "请核听原声切片并确认最终文本。"}（${raw}）`;
  }

  function applyTheme(theme) {
    state.theme = theme === "dark" ? "dark" : "light";
    document.documentElement.dataset.theme = state.theme;
    localStorage.setItem("asr_review_theme", state.theme);
    $("btn-theme").textContent = state.theme === "dark" ? "☀" : "☾";
    $("btn-theme").title = state.theme === "dark" ? "切换到浅色主题" : "切换到深色主题";
  }

  let toastTimer = null;
  function showToast(msg, isError = false) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.toggle("error", isError);
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 3000);
  }

  function setSaveState(kind, text) {
    const el = $("save-indicator");
    el.classList.remove("saving", "error");
    if (kind === "saving" || kind === "error") el.classList.add(kind);
    $("save-indicator-text").textContent = text;
  }

  function getAllItems() {
    return state.session?.review_queue?.all_cards || [];
  }

  function getDecision(itemId) {
    return (state.session?.decisions || {})[itemId] || null;
  }

  function getActiveItem() {
    return getAllItems().find((c) => (c.item_id || c.card_id) === state.activeItemId) || null;
  }

  function getFilteredItems() {
    const items = getAllItems();
    return items.filter((item) => {
      const id = item.item_id || item.card_id;
      const decided = Boolean(getDecision(id));
      if (state.statusFilter === "pending" && decided) return false;
      if (state.statusFilter === "decided" && !decided) return false;
      if (state.triggerFilter !== "all" && !(item.rule_ids || []).includes(state.triggerFilter)) {
        return false;
      }
      return true;
    });
  }

  function resolveDecisionDisplay(item, dec) {
    if (!dec) return null;
    if (item.resolved_result) {
      return {
        action: item.resolved_result.action,
        label: ACTION_LABELS[item.resolved_result.action] || item.resolved_result.action,
        text: item.resolved_result.text || "",
        isOverride: Boolean(item.resolved_result.is_override),
        note: item.resolved_result.note || dec.note || "",
        updatedAt: item.resolved_result.updated_at || dec.updated_at || "",
      };
    }
    const cands = item.candidates || {};
    const action = dec.action;
    let text = "";
    if (action === "adopt_official") text = cands.official || "";
    else if (action === "adopt_whisper") text = cands.whisper || "";
    else if (action === "adopt_parakeet") text = cands.parakeet || "";
    else if (action === "custom_text") text = dec.custom_text || "";
    else if (action === "keep_default") text = item.recommended_text || "";
    return {
      action,
      label: ACTION_LABELS[action] || action,
      text,
      isOverride: action !== item.recommended_action,
      note: dec.note || "",
      updatedAt: dec.updated_at || "",
    };
  }

  /* ======================== WAV PCM Waveform Parser ======================== */

  function parseWavPeaks(arrayBuffer, numBars = 140) {
    try {
      const view = new DataView(arrayBuffer);
      if (view.byteLength < 44) return null;
      const riff = String.fromCharCode(view.getUint8(0), view.getUint8(1), view.getUint8(2), view.getUint8(3));
      if (riff !== "RIFF") return null;

      let offset = 12;
      let channels = 1;
      let bitsPerSample = 16;
      let sampleRate = 16000;
      let dataOffset = -1;
      let dataSize = 0;

      while (offset + 8 <= view.byteLength) {
        const chunkId = String.fromCharCode(
          view.getUint8(offset),
          view.getUint8(offset + 1),
          view.getUint8(offset + 2),
          view.getUint8(offset + 3)
        );
        const chunkSize = view.getUint32(offset + 4, true);
        if (chunkId === "fmt " && offset + 24 <= view.byteLength) {
          channels = view.getUint16(offset + 10, true) || 1;
          sampleRate = view.getUint32(offset + 12, true) || 16000;
          bitsPerSample = view.getUint16(offset + 22, true) || 16;
        } else if (chunkId === "data") {
          dataOffset = offset + 8;
          dataSize = Math.min(chunkSize, view.byteLength - dataOffset);
          break;
        }
        offset += 8 + chunkSize + (chunkSize % 2);
      }

      if (dataOffset < 0 || dataSize <= 0 || bitsPerSample !== 16) return null;
      const bytesPerFrame = channels * 2;
      const totalFrames = Math.floor(dataSize / bytesPerFrame);
      if (totalFrames <= 0) return null;

      const peaks = new Float32Array(numBars);
      const framesPerBar = Math.max(1, totalFrames / numBars);
      let globalMax = 0.001;

      for (let b = 0; b < numBars; b++) {
        const startF = Math.floor(b * framesPerBar);
        const endF = Math.min(totalFrames, Math.max(startF + 1, Math.floor((b + 1) * framesPerBar)));
        const step = Math.max(1, Math.floor((endF - startF) / 48));
        let maxAbs = 0;
        for (let f = startF; f < endF; f += step) {
          const sample = Math.abs(view.getInt16(dataOffset + f * bytesPerFrame, true)) / 32768;
          if (sample > maxAbs) maxAbs = sample;
        }
        peaks[b] = maxAbs;
        if (maxAbs > globalMax) globalMax = maxAbs;
      }

      const norm = Math.max(globalMax, 0.12);
      for (let b = 0; b < numBars; b++) {
        peaks[b] = Math.min(1, peaks[b] / norm);
      }
      return { peaks, durationSec: totalFrames / sampleRate };
    } catch (_) {
      return null;
    }
  }

  /* ======================== Audio Slice Player & Canvas ======================== */

  function stopPlaybackLoop() {
    if (state.rafId != null) {
      cancelAnimationFrame(state.rafId);
      state.rafId = null;
    }
  }

  function updateSliceClock() {
    const audio = $("slice-audio");
    const dur = Number.isFinite(audio.duration) && audio.duration > 0
      ? audio.duration
      : (state.currentSlice?.durationSec || 0);
    const cur = Number.isFinite(audio.currentTime) ? audio.currentTime : 0;
    $("slice-clock").textContent = `${fmtSec(cur)} / ${fmtSec(dur)}`;
  }

  function drawWaveform() {
    const canvas = $("waveform-canvas");
    const stage = $("waveform-stage");
    if (!canvas || !stage) return;
    const rect = stage.getBoundingClientRect();
    const width = Math.max(200, Math.round(rect.width));
    const height = Math.max(70, Math.round(rect.height));
    const dpr = Math.min(2, window.devicePixelRatio || 1);

    if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
    }

    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const slice = state.currentSlice;
    const audio = $("slice-audio");
    const dur = (Number.isFinite(audio.duration) && audio.duration > 0)
      ? audio.duration
      : (slice?.durationSec || 0);
    const cur = Number.isFinite(audio.currentTime) ? audio.currentTime : 0;
    const playRatio = dur > 0 ? Math.max(0, Math.min(1, cur / dur)) : 0;

    // Subtle center baseline
    ctx.strokeStyle = "rgba(148, 163, 184, 0.14)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, height / 2);
    ctx.lineTo(width, height / 2);
    ctx.stroke();

    if (!slice) return;

    const cStartRatio = dur > 0 ? Math.max(0, Math.min(1, slice.conflictStartSec / dur)) : 0;
    const cEndRatio = dur > 0 ? Math.max(cStartRatio + 0.015, Math.min(1, slice.conflictEndSec / dur)) : 1;
    const cLeft = cStartRatio * width;
    const cWidth = Math.max(8, (cEndRatio - cStartRatio) * width);

    // Highlighted conflict span backdrop
    ctx.fillStyle = "rgba(245, 158, 11, 0.14)";
    ctx.fillRect(cLeft, 0, cWidth, height);

    ctx.strokeStyle = "rgba(251, 191, 36, 0.5)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(cLeft, 0);
    ctx.lineTo(cLeft, height);
    ctx.moveTo(cLeft + cWidth, 0);
    ctx.lineTo(cLeft + cWidth, height);
    ctx.stroke();

    // Position the conflict label cleanly inside stage bounds
    const tagEl = $("conflict-zone-tag");
    const tagCenter = Math.max(52, Math.min(width - 52, cLeft + cWidth / 2));
    tagEl.style.left = `${tagCenter}px`;
    tagEl.textContent = `冲突段 ${fmtSec(slice.conflictEndSec - slice.conflictStartSec)}`;
    tagEl.classList.remove("hidden");

    // Draw acoustic waveform bars
    const peaks = slice.peaks;
    const barCount = peaks ? peaks.length : 120;
    const gap = 2;
    const barW = Math.max(1.5, (width - 16) / barCount - gap);
    const startX = 8;
    const maxAmp = (height - 28) / 2;
    const midY = height / 2 + 5;

    for (let i = 0; i < barCount; i++) {
      const ratio = (i + 0.5) / barCount;
      const amp = peaks ? Math.max(0.06, peaks[i]) : 0.18;
      const barH = Math.max(3, amp * maxAmp * 2);
      const x = startX + i * (barW + gap);
      const y = midY - barH / 2;
      const inConflict = ratio >= cStartRatio && ratio <= cEndRatio;
      const played = ratio <= playRatio;

      if (inConflict) {
        ctx.fillStyle = played ? "#fbbf24" : "rgba(251, 191, 36, 0.58)";
      } else {
        ctx.fillStyle = played ? "#38bdf8" : "rgba(148, 163, 184, 0.34)";
      }
      if (typeof ctx.roundRect === "function") {
        ctx.beginPath();
        ctx.roundRect(x, y, barW, barH, 1.5);
        ctx.fill();
      } else {
        ctx.fillRect(x, y, barW, barH);
      }
    }

    // Hover hairline
    if (state.hoverRatio != null) {
      const hx = state.hoverRatio * width;
      ctx.strokeStyle = "rgba(226, 232, 240, 0.35)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(hx, 0);
      ctx.lineTo(hx, height);
      ctx.stroke();
    }

    // Playhead needle
    const px = playRatio * width;
    ctx.strokeStyle = "#ffffff";
    ctx.lineWidth = 2;
    ctx.shadowColor = "rgba(56, 189, 248, 0.8)";
    ctx.shadowBlur = 8;
    ctx.beginPath();
    ctx.moveTo(px, 0);
    ctx.lineTo(px, height);
    ctx.stroke();
    ctx.shadowBlur = 0;
  }

  function startPlaybackLoop() {
    stopPlaybackLoop();
    const tick = () => {
      const audio = $("slice-audio");
      if (state.conflictStopSec != null && audio.currentTime >= state.conflictStopSec) {
        if (state.loopSlice && state.currentSlice) {
          audio.currentTime = Math.max(0, state.currentSlice.conflictStartSec - 0.25);
        } else {
          audio.pause();
          state.conflictStopSec = null;
        }
      }
      updateSliceClock();
      drawWaveform();
      if (!audio.paused && !audio.ended) {
        state.rafId = requestAnimationFrame(tick);
      } else {
        state.rafId = null;
      }
    };
    state.rafId = requestAnimationFrame(tick);
  }

  function setAudioOverlay(msg) {
    const el = $("audio-status-overlay");
    if (!msg) {
      el.classList.add("hidden");
      el.textContent = "";
    } else {
      el.textContent = msg;
      el.classList.remove("hidden");
    }
  }

  async function loadAudioSliceForItem(item, { autoPlay = false } = {}) {
    const audio = $("slice-audio");
    audio.pause();
    stopPlaybackLoop();
    state.conflictStopSec = null;
    $("play-icon").textContent = "▶";
    $("play-label").textContent = "播放切片";
    $("playback-led").classList.remove("playing");

    const media = state.session?.media || {};
    const totalMs = state.session?.duration_ms || Math.max(item.end_ms + state.padMs, 1000);
    const sliceStartMs = Math.max(0, item.start_ms - state.padMs);
    const sliceEndMs = Math.min(totalMs, item.end_ms + state.padMs);
    const padLabel = state.padMs % 1000 === 0 ? `${state.padMs / 1000}s` : `${(state.padMs / 1000).toFixed(1)}s`;

    $("slice-window-meta").textContent = `切片长度 ${fmtSec((sliceEndMs - sliceStartMs) / 1000)} · 前后语境 ±${padLabel}`;
    $("conflict-zone-tag").classList.add("hidden");

    if (!media.has_audio) {
      state.currentSlice = null;
      audio.removeAttribute("src");
      setAudioOverlay("当前工作区未发现 audio.wav，仍可核对三方冲突并保存裁决");
      drawWaveform();
      updateSliceClock();
      return;
    }

    const cacheKey = `${sliceStartMs}:${sliceEndMs}`;
    const reqToken = ++state.sliceReqToken;
    const cached = state.sliceCache.get(cacheKey);
    if (cached) {
      applyLoadedSlice(cached, item, { autoPlay });
      return;
    }

    setAudioOverlay("正在切取音频片段...");
    try {
      const url = `/api/media/audio_slice?start_ms=${sliceStartMs}&end_ms=${sliceEndMs}`;
      const res = await fetch(url);
      if (reqToken !== state.sliceReqToken) return;
      if (!res.ok) {
        let errText = "音频切片加载失败";
        try {
          const errJson = await res.json();
          if (errJson?.error) errText = errJson.error;
        } catch (_) {}
        throw new Error(errText);
      }
      const actualStartMs = Number(res.headers.get("X-Slice-Start-Ms")) || sliceStartMs;
      const actualEndMs = Number(res.headers.get("X-Slice-End-Ms")) || sliceEndMs;
      const buf = await res.arrayBuffer();
      if (reqToken !== state.sliceReqToken) return;

      const parsed = parseWavPeaks(buf, 148);
      const blob = new Blob([buf], { type: "audio/wav" });
      const blobUrl = URL.createObjectURL(blob);
      const entry = {
        blobUrl,
        startMs: actualStartMs,
        endMs: actualEndMs,
        durationSec: parsed?.durationSec || Math.max(0.1, (actualEndMs - actualStartMs) / 1000),
        peaks: parsed?.peaks || null,
      };

      // Keep cache bounded to 16 slices
      if (state.sliceCache.size >= 16) {
        const oldestKey = state.sliceCache.keys().next().value;
        const oldest = state.sliceCache.get(oldestKey);
        if (oldest?.blobUrl) URL.revokeObjectURL(oldest.blobUrl);
        state.sliceCache.delete(oldestKey);
      }
      state.sliceCache.set(cacheKey, entry);
      applyLoadedSlice(entry, item, { autoPlay });
    } catch (err) {
      if (reqToken !== state.sliceReqToken) return;
      state.currentSlice = null;
      audio.removeAttribute("src");
      setAudioOverlay(`音频切片暂不可用：${err.message}`);
      drawWaveform();
      updateSliceClock();
    }
  }

  function applyLoadedSlice(entry, item, { autoPlay = false } = {}) {
    const audio = $("slice-audio");
    const conflictStartSec = Math.max(0, (item.start_ms - entry.startMs) / 1000);
    const conflictEndSec = Math.min(entry.durationSec, Math.max(conflictStartSec + 0.1, (item.end_ms - entry.startMs) / 1000));

    state.currentSlice = {
      startMs: entry.startMs,
      endMs: entry.endMs,
      durationSec: entry.durationSec,
      peaks: entry.peaks,
      conflictStartSec,
      conflictEndSec,
    };

    setAudioOverlay(null);
    const padLabel = state.padMs % 1000 === 0 ? `${state.padMs / 1000}s` : `${(state.padMs / 1000).toFixed(1)}s`;
    $("slice-window-meta").textContent = `切片长度 ${fmtSec(entry.durationSec)} · 前后语境 ±${padLabel}`;

    audio.src = entry.blobUrl;
    audio.playbackRate = state.playbackRate;
    audio.loop = state.loopSlice;
    audio.currentTime = 0;
    updateSliceClock();
    drawWaveform();

    if (autoPlay) {
      audio.play().catch(() => {});
    }
  }

  function togglePlay() {
    const audio = $("slice-audio");
    if (!audio.src) {
      showToast("当前题目无可用音频切片", true);
      return;
    }
    state.conflictStopSec = null;
    if (audio.paused) {
      if (audio.ended || (Number.isFinite(audio.duration) && audio.currentTime >= audio.duration - 0.04)) {
        audio.currentTime = 0;
      }
      audio.play().catch(() => {});
    } else {
      audio.pause();
    }
  }

  function replaySlice() {
    const audio = $("slice-audio");
    if (!audio.src) return;
    state.conflictStopSec = null;
    audio.currentTime = 0;
    audio.play().catch(() => {});
  }

  function playConflictOnly() {
    const audio = $("slice-audio");
    if (!audio.src || !state.currentSlice) return;
    const startSec = Math.max(0, state.currentSlice.conflictStartSec - 0.25);
    const endSec = Math.min(state.currentSlice.durationSec, state.currentSlice.conflictEndSec + 0.35);
    state.conflictStopSec = endSec;
    audio.currentTime = startSec;
    audio.play().catch(() => {});
  }

  function nudgeSlice(deltaSec) {
    const audio = $("slice-audio");
    if (!audio.src) return;
    const dur = Number.isFinite(audio.duration) ? audio.duration : (state.currentSlice?.durationSec || 0);
    const next = Math.max(0, Math.min(dur, (audio.currentTime || 0) + deltaSec));
    state.conflictStopSec = null;
    audio.currentTime = next;
    updateSliceClock();
    drawWaveform();
  }

  /* ======================== Conflict Diff & Diagnosis ======================== */

  function analyzeConflict(item) {
    const cands = item.candidates || {};
    const w = normCompare(cands.whisper);
    const p = isParakeetEffective(item) ? normCompare(cands.parakeet) : null;
    const o = normCompare(cands.official);
    const isNoOfficial = state.session?.fusion_mode === "no_official";

    const wpAgree = Boolean(w && p && w === p);
    const poAgree = Boolean(p && o && p === o);
    const woAgree = Boolean(w && o && w === o);

    let summaryHtml = "";
    if (isNoOfficial) {
      if (w && p && w !== p) {
        summaryHtml = `<strong>无逐字稿双路分歧：</strong>Whisper 与 Parakeet 读数不同，请以原声切片为准。`;
      } else if (w && !p) {
        summaryHtml = `<strong>Parakeet 未识别：</strong>仅 Whisper 听出文本，请确认是否为有效语音或幻觉。`;
      } else {
        summaryHtml = `<strong>无逐字稿结构异常：</strong>请核听原声切片确认是否漏词或重复。`;
      }
    } else if (!w && !p && o) {
      summaryHtml = `<strong>两路 ASR 均未识别：</strong>官网逐字稿多出该段文本，请听原声确认是 <em>被漏听（采用官网）</em> 还是 <em>原声本未说出（确认未说）</em>。`;
    } else if (w && !o) {
      summaryHtml = `<strong>官网无对应词：</strong>ASR 听出额外内容，请核听确认是保留口播还是删除幻觉词。`;
    } else if (poAgree && !woAgree) {
      summaryHtml = `<strong>Parakeet 与官网一致：</strong>两方均指向 <code>${escapeHtml(cands.official)}</code>，与 Whisper 分歧。`;
    } else if (wpAgree && !woAgree) {
      summaryHtml = `<strong>双路 ASR 一致反驳官网：</strong>Whisper 与 Parakeet 均听到 <code>${escapeHtml(cands.whisper)}</code>，与官网稿冲突。`;
    } else if (woAgree && p && !poAgree) {
      summaryHtml = `<strong>Whisper 与官网一致：</strong>仅 Parakeet 读数不同。`;
    } else if (p === null) {
      summaryHtml = `<strong>单路对照：</strong>当前条目无 Parakeet 读数，请直接对比 Whisper 与官网逐字稿。`;
    } else {
      summaryHtml = `<strong>三方各不相同：</strong>Whisper、Parakeet 与官网逐字稿存在分歧，请直接以原声切片为准。`;
    }

    return { wpAgree, poAgree, woAgree, summaryHtml };
  }

  function highlightDiffWords(text, peerTexts) {
    const clean = String(text || "").trim();
    if (!clean) return "";
    const peerWordSets = peerTexts
      .filter((t) => String(t || "").trim().length > 0)
      .map((t) => new Set(normCompare(t).split(/\s+/).filter(Boolean)));
    if (!peerWordSets.length) return escapeHtml(clean);

    return clean.split(/(\s+)/).map((part) => {
      if (/^\s+$/.test(part)) return part;
      const key = normCompare(part);
      if (!key) return escapeHtml(part);
      const supportedByPeer = peerWordSets.length >= 2
        ? peerWordSets.some((set) => set.has(key))
        : peerWordSets.every((set) => set.has(key));
      return supportedByPeer ? escapeHtml(part) : `<span class="diff-mark">${escapeHtml(part)}</span>`;
    }).join("");
  }

  /* ======================== Rendering ======================== */

  function renderHeader() {
    const s = state.session;
    const items = getAllItems();
    const decisions = s.decisions || {};
    const total = items.length;
    const decidedCount = items.filter((c) => Boolean(decisions[c.item_id || c.card_id])).length;
    const pendingCount = s.gate?.unresolved_s0_count ?? (total - decidedCount);
    const pct = total > 0 ? Math.round((decidedCount / total) * 100) : 100;

    $("asset-badge").textContent = s.asset_id || "unknown";
    const modeDesc = s.fusion_mode === "no_official"
      ? (s.arbiter_enabled ? "无逐字稿 · 双路探测" : "无逐字稿 · 单路")
      : (s.arbiter_enabled ? "有逐字稿 · 双路裁判" : "有逐字稿 · 单路");
    $("pipeline-mode-badge").textContent = modeDesc;

    $("progress-fraction").textContent = `${decidedCount} / ${total}`;
    const remEl = $("progress-remaining");
    if (pendingCount === 0) {
      remEl.textContent = s.signoff?.decision === "approved" ? "已签字放行" : "全部已审";
      remEl.classList.add("done");
    } else {
      remEl.textContent = `待审 ${pendingCount}`;
      remEl.classList.remove("done");
    }
    $("progress-fill").style.width = `${pct}%`;
    $("progress-rail").setAttribute("aria-valuenow", String(pct));

    $("btn-next-pending").disabled = pendingCount === 0;
    $("link-final-qc").classList.toggle("hidden", !s.has_qc_report);

    const signoffBtn = $("btn-signoff");
    if (s.signoff?.decision === "approved" && pendingCount === 0) {
      signoffBtn.textContent = "✓ 已签字放行";
      signoffBtn.className = "btn btn-emerald";
    } else {
      signoffBtn.textContent = pendingCount > 0 ? `签字放行（余 ${pendingCount}）` : "签字放行";
      signoffBtn.className = "btn btn-primary";
    }
    signoffBtn.disabled = pendingCount > 0;

    const applyBtn = $("btn-apply-rerun");
    applyBtn.classList.toggle("hidden", !s.capabilities?.can_apply_and_rerun);
    applyBtn.disabled = !s.capabilities?.can_apply_and_rerun;
  }

  function renderSidebarControls() {
    const items = getAllItems();
    const decisions = state.session?.decisions || {};
    const total = items.length;
    const decided = items.filter((c) => Boolean(decisions[c.item_id || c.card_id])).length;
    const pending = total - decided;

    $("tab-count-all").textContent = String(total);
    $("tab-count-pending").textContent = String(pending);
    $("tab-count-decided").textContent = String(decided);

    for (const btn of document.querySelectorAll("#status-filter .seg-tab")) {
      btn.classList.toggle("active", btn.dataset.statusFilter === state.statusFilter);
    }

    // Build trigger filter chips dynamically from present trigger codes
    const counts = {};
    for (const item of items) {
      for (const code of item.rule_ids || []) {
        counts[code] = (counts[code] || 0) + 1;
      }
    }
    const orderedCodes = ["F1", "F2", "F3", "F4", "F5"].filter((c) => counts[c] > 0);
    const wrap = $("trigger-filters");
    wrap.innerHTML = "";
    if (orderedCodes.length > 1) {
      const chips = [{ code: "all", label: "全部类型" }].concat(
        orderedCodes.map((c) => ({ code: c, label: `${TRIGGER_META[c]?.short || c} (${counts[c]})` }))
      );
      for (const ch of chips) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = `t-chip${state.triggerFilter === ch.code ? " active" : ""}`;
        b.dataset.trigger = ch.code;
        b.textContent = ch.label;
        wrap.appendChild(b);
      }
    }

    $("chk-auto-advance").checked = state.autoAdvance;
  }

  function renderQueueList() {
    const allItems = getAllItems();
    const indexById = new Map(allItems.map((c, idx) => [c.item_id || c.card_id, idx + 1]));
    const filtered = getFilteredItems();
    const el = $("conflict-list");
    el.innerHTML = "";

    if (!filtered.length) {
      el.innerHTML = `<div style="padding:28px 14px;text-align:center;color:var(--ink-muted);font-size:12.5px">当前筛选下无待核听条目</div>`;
      return;
    }

    for (const item of filtered) {
      const id = item.item_id || item.card_id;
      const seq = indexById.get(id) || 1;
      const dec = getDecision(id);
      const resolved = resolveDecisionDisplay(item, dec);
      const cands = item.candidates || {};
      const durSec = ((item.duration_ms || Math.max(0, item.end_ms - item.start_ms)) / 1000).toFixed(1);
      const primaryCode = (item.rule_ids || [])[0] || "F3";
      const trigLabel = TRIGGER_META[primaryCode]?.short || primaryCode;

      const leftPreview = truncate(cands.whisper, 20) || "[空]";
      const rightSource = cands.official ? { cls: "q-tok-o", text: truncate(cands.official, 20) }
        : (cands.parakeet ? { cls: "q-tok-p", text: truncate(cands.parakeet, 20) } : { cls: "q-tok-o", text: "[无]" });

      const card = document.createElement("div");
      card.className = `q-card${id === state.activeItemId ? " active" : ""}${dec ? " decided" : ""}`;
      card.dataset.itemId = id;
      card.setAttribute("role", "option");
      card.setAttribute("aria-selected", String(id === state.activeItemId));

      let resultHtml = "";
      if (resolved) {
        const resVal = resolved.text ? `· ${truncate(resolved.text, 24)}` : "";
        resultHtml = `<div class="q-result-line"><strong>✓ ${escapeHtml(resolved.label)}</strong> <span>${escapeHtml(resVal)}</span></div>`;
      }

      card.innerHTML = `
        <div class="q-card-top">
          <span class="q-idx mono">#${String(seq).padStart(2, "0")}</span>
          <span class="q-trigger sev-${escapeHtml(item.severity || "s1")}">${escapeHtml(trigLabel)}</span>
          <span class="q-dur mono">${durSec}s</span>
          <span class="q-status-dot ${dec ? "decided" : "pending"}" title="${dec ? "已定标" : "待核听"}">${dec ? "✓" : ""}</span>
        </div>
        <div class="q-diff-line">
          <span class="q-tok-w">${escapeHtml(leftPreview)}</span>
          <span class="q-tok-sep">↔</span>
          <span class="${rightSource.cls}">${escapeHtml(rightSource.text)}</span>
        </div>
        ${resultHtml}
      `;
      card.addEventListener("click", () => selectItem(id, { autoPlay: false }));
      el.appendChild(card);
    }
  }

  function renderActiveItem({ reloadAudio = false, autoPlay = false } = {}) {
    const items = getAllItems();
    const item = getActiveItem();
    const isFallbackSession = state.session?.schema_version !== "webui.pre-chunking-session.v1";

    if (!item) {
      $("item-workspace").classList.add("hidden");
      $("empty-state").classList.remove("hidden");
      if (isFallbackSession) {
        $("empty-title").textContent = "当前工作区尚未生成切块前核听包";
        $("empty-desc").textContent = "未找到 fusion_review_packet.json。请先运行 transcription_fusion，或切换到终审模式查看已有 QC 报告。";
        $("empty-actions").innerHTML = `<a class="btn btn-primary" href="/?mode=final_qc">前往终审台 ↗</a>`;
      } else if (!items.length) {
        $("empty-title").textContent = "本次融合无冲突，无需人工核听";
        $("empty-desc").textContent = "自动双路裁判已处理全部片段，可以直接进入后续切块与对齐。";
        $("empty-actions").innerHTML = "";
      } else {
        $("empty-title").textContent = "请选择左侧冲突条目开始核听";
        $("empty-desc").textContent = "点击左侧任意条目即可加载该题专属音频切片与三方冲突对照。";
        $("empty-actions").innerHTML = "";
      }
      return;
    }

    $("empty-state").classList.add("hidden");
    $("item-workspace").classList.remove("hidden");

    const id = item.item_id || item.card_id;
    const idx = items.findIndex((c) => (c.item_id || c.card_id) === id);
    const dec = getDecision(id);
    const resolved = resolveDecisionDisplay(item, dec);
    const cands = item.candidates || {};
    const analysis = analyzeConflict(item);

    // 1. Header
    $("item-seq").textContent = `#${String(idx + 1).padStart(2, "0")} / ${String(items.length).padStart(2, "0")}`;
    $("item-id-chip").textContent = id;
    const sevEl = $("item-severity-badge");
    sevEl.textContent = item.severity === "s0" ? "S0 必核" : "S1 关注";
    sevEl.className = `sev-badge ${item.severity === "s0" ? "s0" : "s1"}`;

    $("item-triggers-wrap").innerHTML = (item.rule_ids || []).map((code) => {
      const meta = TRIGGER_META[code];
      return `<span class="trigger-pill" title="${escapeHtml(meta?.hint || code)}">${escapeHtml(meta?.full || code)}</span>`;
    }).join("");

    const arbEl = $("item-arbiter-badge");
    arbEl.textContent = ARBITER_LABELS[item.arbiter_status] || item.arbiter_status || "单路";
    arbEl.classList.toggle("muted", item.arbiter_status !== "ok");

    $("item-reason-text").textContent = humanizeReason(item);
    $("item-reason-text").title = item.reason || "";

    $("item-span-time").textContent = `${fmtTimestamp(item.start_ms)} – ${fmtTimestamp(item.end_ms)}`;
    const durMs = item.duration_ms || Math.max(0, item.end_ms - item.start_ms);
    $("item-span-dur").textContent = `${(durMs / 1000).toFixed(2)}s`;

    // 2. Context Ribbon (with live human-result preview!)
    const beforeTxt = String(item.context_before_text || "").trim();
    const afterTxt = String(item.context_after_text || "").trim();
    const previewTag = $("context-preview-tag");
    let slotHtml = "";
    if (resolved) {
      previewTag.textContent = "已带入人审定标结果";
      previewTag.classList.add("resolved");
      if (resolved.action === "delete_asr" || resolved.action === "confirm_drop") {
        const deletedText = cands.whisper || cands.official || "该段";
        slotHtml = `<span class="ctx-slot removed" title="${escapeHtml(resolved.label)}">${escapeHtml(deletedText)}</span>`;
      } else {
        slotHtml = `<span class="ctx-slot resolved">${escapeHtml(resolved.text || "[空]")}</span>`;
      }
    } else {
      previewTag.textContent = "高亮处为待定冲突片段";
      previewTag.classList.remove("resolved");
      const previewVal = item.recommended_text || cands.whisper || cands.official || "[待核听片段]";
      slotHtml = `<span class="ctx-slot">${escapeHtml(previewVal)}</span>`;
    }
    $("context-sentence").innerHTML = `
      ${beforeTxt ? `<span class="ctx-around">… ${escapeHtml(beforeTxt)}</span> ` : ""}
      ${slotHtml}
      ${afterTxt ? ` <span class="ctx-around">${escapeHtml(afterTxt)} …</span>` : ""}
    `;

    // 3. Diagnosis Banner
    const recLabel = ACTION_LABELS[item.recommended_action] || item.recommended_action;
    const recSummary = item.recommended_text ? `「${escapeHtml(item.recommended_text)}」` : "";
    $("diagnosis-banner").innerHTML = `
      <div>${analysis.summaryHtml}</div>
      <div class="mono" style="font-size:11.5px">系统默认推荐：<strong>${escapeHtml(recLabel)}</strong> ${recSummary}</div>
    `;

    // 4. Three-Way Comparison Cards
    const isNoOfficial = state.session?.fusion_mode === "no_official";
    const grid = $("candidate-grid");
    grid.className = `candidate-grid${isNoOfficial ? " two-col" : ""}`;
    grid.innerHTML = "";

    const sources = [
      {
        key: "whisper",
        action: "adopt_whisper",
        hotkey: "1",
        title: "Whisper · 主 ASR",
        text: cands.whisper || "",
        emptyLabel: "未识别出语音",
        peers: [cands.parakeet, isNoOfficial ? "" : cands.official],
        agreeTag: analysis.wpAgree ? "与 Parakeet 一致" : (analysis.woAgree ? "与官网一致" : ""),
      },
      {
        key: "parakeet",
        action: "adopt_parakeet",
        hotkey: "2",
        title: "Parakeet · 第二路 ASR",
        text: isParakeetEffective(item) ? (cands.parakeet || "") : "",
        emptyLabel: isArbiterAbstained(item)
          ? "局部锚点失配（弃权）"
          : (item.arbiter_status === "error"
            ? "第二路复核异常"
            : (isParakeetEffective(item) ? "未听到语音（空）" : "未启用 / 无读数")),
        peers: [cands.whisper, isNoOfficial ? "" : cands.official],
        agreeTag: analysis.poAgree ? "与官网一致" : (analysis.wpAgree ? "与 Whisper 一致" : ""),
      },
    ];
    if (!isNoOfficial) {
      sources.push({
        key: "official",
        action: "adopt_official",
        hotkey: "3",
        title: "官网逐字稿 · Official",
        text: cands.official || "",
        emptyLabel: "官网逐字稿无此词",
        peers: [cands.whisper, cands.parakeet],
        agreeTag: analysis.poAgree ? "与 Parakeet 一致" : (analysis.woAgree ? "与 Whisper 一致" : ""),
      });
    }

    for (const src of sources) {
      const hasText = Boolean(String(src.text || "").trim());
      const resolvedCard = resolveCandidateAction(item, src.key);
      const clickAction = resolvedCard.action;
      const isClickable = Boolean(clickAction);
      const isSelected = Boolean(clickAction && dec?.action === clickAction);
      const isRecommended = Boolean(clickAction && item.recommended_action === clickAction);
      const cardEl = document.createElement("div");
      cardEl.className = `cand-card src-${src.key}${isSelected ? " selected" : ""}${!isClickable ? " disabled" : ""}`;

      const badges = [];
      if (isSelected) badges.push(`<span class="mini-badge chosen">✓ 已采纳</span>`);
      else {
        if (isRecommended) badges.push(`<span class="mini-badge rec">系统推荐</span>`);
        if (src.agreeTag) badges.push(`<span class="mini-badge agree">${escapeHtml(src.agreeTag)}</span>`);
      }

      const bodyHtml = hasText
        ? highlightDiffWords(src.text, src.peers)
        : `<span class="cand-empty">${escapeHtml(src.emptyLabel)}</span>`;

      cardEl.innerHTML = `
        <div class="cand-head">
          <span class="cand-name">${escapeHtml(src.title)}</span>
          <div class="cand-badges">${badges.join("")}</div>
        </div>
        <div class="cand-text">${bodyHtml}</div>
        <div class="cand-foot">
          <span class="cand-cta">${isSelected ? "✓ 当前人审结果" : escapeHtml(resolvedCard.cta)}</span>
          ${isClickable ? `<kbd>${src.hotkey}</kbd>` : ""}
        </div>
      `;
      if (isClickable) {
        cardEl.addEventListener("click", () => submitDecision(id, clickAction, null));
      }
      grid.appendChild(cardEl);
    }

    // 5. Custom Transcription & Quick Fill Chips
    const fillWrap = $("quick-fill-chips");
    fillWrap.innerHTML = "";
    const fillOptions = [
      { label: "填入 Whisper", val: cands.whisper },
      { label: "填入 Parakeet", val: cands.parakeet },
      { label: "填入官网稿", val: cands.official },
    ].filter((opt) => Boolean(String(opt.val || "").trim()));
    for (const opt of fillOptions) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "fill-chip";
      chip.textContent = opt.label;
      chip.addEventListener("click", () => {
        const input = $("custom-text-input");
        input.value = opt.val;
        input.focus();
        input.select();
      });
      fillWrap.appendChild(chip);
    }

    $("custom-text-input").value = dec?.action === "custom_text" ? (dec.custom_text || "") : "";
    $("reviewer-note-input").value = dec?.note || "";
    $("btn-save-note").disabled = !dec;

    // 6. Special Action Buttons
    const hasAsr = Boolean((item.asr_word_ids || []).length || String(cands.whisper || "").trim());
    const hasOfficial = Boolean((item.official_token_ids || []).length || String(cands.official || "").trim());

    const btnDefault = $("btn-keep-default");
    const btnDelete = $("btn-delete-asr");
    const btnDrop = $("btn-confirm-drop");

    btnDefault.classList.toggle("selected", dec?.action === "keep_default");
    btnDelete.disabled = !hasAsr;
    btnDelete.classList.toggle("selected", dec?.action === "delete_asr");
    btnDelete.classList.toggle("recommended", item.recommended_action === "delete_asr");
    btnDrop.disabled = !hasOfficial;
    btnDrop.classList.toggle("selected", dec?.action === "confirm_drop");
    btnDrop.classList.toggle("recommended", item.recommended_action === "confirm_drop");

    // 7. Human Review Result Card
    renderHumanResultCard(item, resolved);

    // 8. Audio Slice
    if (reloadAudio) {
      loadAudioSliceForItem(item, { autoPlay });
    }
  }

  function renderHumanResultCard(item, resolved) {
    const card = $("human-result-card");
    if (!resolved) {
      card.className = "human-result-card pending";
      const recLabel = ACTION_LABELS[item.recommended_action] || item.recommended_action;
      const recText = item.recommended_text ? `「${escapeHtml(item.recommended_text)}」` : "（空 / 不插入词）";
      card.innerHTML = `
        <div class="result-top">
          <div class="result-title-group">
            <span>○ 人审结果：尚未定标</span>
          </div>
          <span class="result-time">请听上方音频切片后选择对应卡片、听写或处置动作</span>
        </div>
        <div class="result-body">
          <div class="result-final-empty">若未人工改判，系统默认方案为 <strong>${escapeHtml(recLabel)}</strong> → ${recText}</div>
        </div>
      `;
      return;
    }

    card.className = "human-result-card decided";
    const timeStr = resolved.updatedAt ? new Date(resolved.updatedAt).toLocaleTimeString() : "";
    let finalHtml = "";
    if (resolved.action === "delete_asr") {
      finalHtml = `<div class="result-final-empty">已标记删除此段 ASR 词（不进入下游切块与字幕）</div>`;
    } else if (resolved.action === "confirm_drop") {
      finalHtml = `<div class="result-final-empty">已确认原声未说出该官网片段（保持丢弃并消解 R10 告警）</div>`;
    } else {
      finalHtml = `<div class="result-final-text">${escapeHtml(resolved.text || "[空]")}</div>`;
    }

    card.innerHTML = `
      <div class="result-top">
        <div class="result-title-group">
          <span>✓ 人审结果</span>
          <span class="result-action-pill">${escapeHtml(resolved.label)}</span>
          ${resolved.isOverride ? `<span class="result-override-pill">已改判系统默认</span>` : ""}
        </div>
        <span class="result-time mono">${timeStr ? `${timeStr} 已落盘至 fusion_review_decisions.json` : "已保存"}</span>
      </div>
      <div class="result-body">
        ${finalHtml}
        ${resolved.note ? `<div class="result-note">备注：${escapeHtml(resolved.note)}</div>` : ""}
      </div>
    `;
  }

  function renderSummaryModal() {
    const items = getAllItems();
    const decisions = state.session?.decisions || {};
    const decidedCount = items.filter((c) => Boolean(decisions[c.item_id || c.card_id])).length;
    const pendingCount = state.session?.gate?.unresolved_s0_count ?? (items.length - decidedCount);

    $("summary-modal-sub").textContent = `${state.session?.asset_id || ""} · 共 ${items.length} 条冲突，已定标 ${decidedCount} 条，待审 ${pendingCount} 条`;

    const actionCounts = {};
    for (const item of items) {
      const dec = decisions[item.item_id || item.card_id];
      const key = dec ? dec.action : "_pending";
      actionCounts[key] = (actionCounts[key] || 0) + 1;
    }
    const statOrder = [
      { key: "_pending", label: "待审" },
      { key: "adopt_official", label: "采用官网" },
      { key: "adopt_whisper", label: "采用 Whisper" },
      { key: "adopt_parakeet", label: "采用 Parakeet" },
      { key: "custom_text", label: "自定义听写" },
      { key: "delete_asr", label: "删 ASR" },
      { key: "confirm_drop", label: "确认未说" },
      { key: "keep_default", label: "保留默认" },
    ];
    $("summary-stats-bar").innerHTML = statOrder
      .filter((s) => (actionCounts[s.key] || 0) > 0)
      .map((s) => `<span class="stat-chip">${escapeHtml(s.label)}<strong class="mono">${actionCounts[s.key]}</strong></span>`)
      .join("");

    const tbody = $("summary-table-body");
    tbody.innerHTML = "";
    items.forEach((item, idx) => {
      const id = item.item_id || item.card_id;
      const dec = decisions[id];
      const res = resolveDecisionDisplay(item, dec);
      const cands = item.candidates || {};
      const tr = document.createElement("tr");
      const resCell = res
        ? `<strong style="color:var(--emerald)">${escapeHtml(res.label)}</strong>${res.text ? `<div style="margin-top:2px">${escapeHtml(res.text)}</div>` : ""}`
        : `<span style="color:var(--amber);font-weight:600">待核听</span>`;
      tr.innerHTML = `
        <td class="mono">#${String(idx + 1).padStart(2, "0")}</td>
        <td><span class="q-trigger sev-${escapeHtml(item.severity || "s1")}">${escapeHtml((item.rule_ids || []).join("/"))}</span></td>
        <td>${escapeHtml(cands.whisper || "—")}</td>
        <td>${escapeHtml(cands.parakeet || "—")}</td>
        <td>${escapeHtml(cands.official || "—")}</td>
        <td>${resCell}</td>
        <td>${escapeHtml(res?.note || "")}</td>
      `;
      tr.addEventListener("click", () => {
        $("summary-modal").classList.add("hidden");
        selectItem(id, { autoPlay: false });
      });
      tbody.appendChild(tr);
    });

    $("btn-modal-signoff").disabled = pendingCount > 0;
  }

  /* ======================== Navigation & Actions ======================== */

  function selectItem(itemId, { autoPlay = false } = {}) {
    const items = getAllItems();
    const found = items.find((c) => (c.item_id || c.card_id) === itemId);
    if (!found) return;
    const changed = state.activeItemId !== itemId;
    state.activeItemId = itemId;
    renderQueueList();
    renderActiveItem({ reloadAudio: changed || !state.currentSlice, autoPlay });
    const row = document.querySelector(`.q-card[data-item-id="${CSS.escape(itemId)}"]`);
    if (row) row.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  function moveRelative(delta) {
    const list = getFilteredItems();
    if (!list.length) return;
    const idx = list.findIndex((c) => (c.item_id || c.card_id) === state.activeItemId);
    const nextIdx = idx === -1 ? 0 : Math.max(0, Math.min(list.length - 1, idx + delta));
    selectItem(list[nextIdx].item_id || list[nextIdx].card_id, { autoPlay: false });
  }

  function jumpToNextPending({ fromCurrent = true } = {}) {
    const items = getAllItems();
    if (!items.length) return false;
    const decisions = state.session?.decisions || {};
    const curIdx = fromCurrent ? items.findIndex((c) => (c.item_id || c.card_id) === state.activeItemId) : -1;
    const ordered = curIdx >= 0
      ? [...items.slice(curIdx + 1), ...items.slice(0, curIdx + 1)]
      : items;
    const next = ordered.find((c) => !decisions[c.item_id || c.card_id]);
    if (!next) {
      showToast("所有待核听冲突均已完成定标！");
      return false;
    }
    const nextId = next.item_id || next.card_id;
    // Ensure visible if current filters hide it
    if (!getFilteredItems().some((c) => (c.item_id || c.card_id) === nextId)) {
      state.statusFilter = "all";
      state.triggerFilter = "all";
      renderSidebarControls();
    }
    selectItem(nextId, { autoPlay: false });
    return true;
  }

  async function submitDecision(itemId, action, customText, { keepPosition = false } = {}) {
    const note = $("reviewer-note-input")?.value ?? "";
    const payload = {
      item_id: itemId,
      action,
      note,
      actual_listening_evidence: true,
    };
    if (customText !== null && customText !== undefined) {
      payload.custom_text = customText;
    }

    setSaveState("saving", "保存中...");
    try {
      const res = await fetch("/api/decisions?mode=pre_chunking", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const prevPending = state.session?.gate?.unresolved_s0_count ?? 0;
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "保存裁决失败");
      state.session = data;
      setSaveState("ok", `已保存 · ${new Date().toLocaleTimeString()}`);
      renderHeader();
      renderSidebarControls();
      renderQueueList();
      renderActiveItem({ reloadAudio: false });
      const nextPending = state.session?.gate?.unresolved_s0_count ?? 0;
      if (prevPending > 0 && nextPending === 0) {
        showToast("全部待核听冲突已完成定标，可点击右上角「签字放行」！");
      } else {
        showToast(`已定标 ${itemId} → ${ACTION_LABELS[action] || action}`);
      }

      if (state.autoAdvance && !keepPosition && nextPending > 0) {
        setTimeout(() => jumpToNextPending({ fromCurrent: true }), 260);
      }
    } catch (err) {
      setSaveState("error", "保存失败");
      showToast(err.message, true);
    }
  }

  async function submitSignoff() {
    setSaveState("saving", "签字中...");
    try {
      const res = await fetch("/api/signoff?mode=pre_chunking", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ signed_by: "reviewer", decision: "approved", note: "ASR 核听工作台签字放行" }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "签字放行失败");
      state.session = data;
      setSaveState("ok", "已签字放行");
      renderHeader();
      $("summary-modal").classList.add("hidden");
      showToast("已完成切块前核听签字放行（READY）");
    } catch (err) {
      setSaveState("error", "签字失败");
      showToast(err.message, true);
    }
  }

  async function triggerApplyAndRerun() {
    setSaveState("saving", "执行对齐...");
    showToast("正在应用人审结果并重建 source_alignment.json...");
    try {
      const res = await fetch("/api/apply-and-rerun?mode=pre_chunking", { method: "POST" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "应用失败");
      state.session = data;
      setSaveState("ok", "对齐已更新");
      renderAll();
      showToast("人审裁决已应用并完成重跑对齐");
    } catch (err) {
      setSaveState("error", "重跑失败");
      showToast(err.message, true);
    }
  }

  /* ======================== Events & Boot ======================== */

  function bindEvents() {
    const audio = $("slice-audio");
    audio.addEventListener("play", () => {
      $("play-icon").textContent = "❚❚";
      $("play-label").textContent = "暂停";
      $("playback-led").classList.add("playing");
      startPlaybackLoop();
    });
    audio.addEventListener("pause", () => {
      $("play-icon").textContent = "▶";
      $("play-label").textContent = "播放切片";
      $("playback-led").classList.remove("playing");
      stopPlaybackLoop();
      updateSliceClock();
      drawWaveform();
    });
    audio.addEventListener("ended", () => {
      $("play-icon").textContent = "▶";
      $("play-label").textContent = "播放切片";
      $("playback-led").classList.remove("playing");
      state.conflictStopSec = null;
      stopPlaybackLoop();
      updateSliceClock();
      drawWaveform();
    });
    audio.addEventListener("loadedmetadata", () => {
      updateSliceClock();
      drawWaveform();
    });

    // Waveform interactive scrub & hover
    const stage = $("waveform-stage");
    stage.addEventListener("mousemove", (ev) => {
      if (!state.currentSlice) return;
      const rect = stage.getBoundingClientRect();
      const ratio = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
      state.hoverRatio = ratio;
      const dur = Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : state.currentSlice.durationSec;
      const tip = $("waveform-hover-tip");
      tip.textContent = fmtSec(ratio * dur);
      tip.style.left = `${Math.max(26, Math.min(rect.width - 26, ev.clientX - rect.left))}px`;
      tip.classList.remove("hidden");
      drawWaveform();
    });
    stage.addEventListener("mouseleave", () => {
      state.hoverRatio = null;
      $("waveform-hover-tip").classList.add("hidden");
      drawWaveform();
    });
    stage.addEventListener("click", (ev) => {
      if (!state.currentSlice || !audio.src) return;
      const rect = stage.getBoundingClientRect();
      const ratio = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
      const dur = Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : state.currentSlice.durationSec;
      state.conflictStopSec = null;
      audio.currentTime = ratio * dur;
      audio.play().catch(() => {});
      updateSliceClock();
      drawWaveform();
    });

    window.addEventListener("resize", () => drawWaveform());

    // Transport buttons
    $("btn-play").addEventListener("click", togglePlay);
    $("btn-replay").addEventListener("click", replaySlice);
    $("btn-play-conflict").addEventListener("click", playConflictOnly);
    $("btn-loop").addEventListener("click", () => {
      state.loopSlice = !state.loopSlice;
      audio.loop = state.loopSlice;
      const btn = $("btn-loop");
      btn.classList.toggle("active", state.loopSlice);
      btn.setAttribute("aria-pressed", String(state.loopSlice));
      showToast(state.loopSlice ? "已开启切片循环播放" : "已关闭循环播放");
    });
    $("btn-nudge-back").addEventListener("click", () => nudgeSlice(-0.5));
    $("btn-nudge-fwd").addEventListener("click", () => nudgeSlice(0.5));

    // Context padding buttons
    $("pad-switcher").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-pad-ms]");
      if (!btn) return;
      const nextPad = Number(btn.dataset.padMs);
      if (nextPad === state.padMs) return;
      state.padMs = nextPad;
      for (const b of document.querySelectorAll("#pad-switcher .pad-btn")) {
        b.classList.toggle("active", b === btn);
      }
      const item = getActiveItem();
      if (item) loadAudioSliceForItem(item, { autoPlay: false });
    });

    // Playback speed pills
    $("speed-group").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-rate]");
      if (!btn) return;
      state.playbackRate = Number(btn.dataset.rate);
      audio.playbackRate = state.playbackRate;
      for (const b of document.querySelectorAll("#speed-group .speed-btn")) {
        b.classList.toggle("active", b === btn);
      }
    });

    // Header actions
    $("btn-theme").addEventListener("click", () => applyTheme(state.theme === "dark" ? "light" : "dark"));
    $("btn-next-pending").addEventListener("click", () => jumpToNextPending({ fromCurrent: true }));
    $("btn-signoff").addEventListener("click", submitSignoff);
    $("btn-modal-signoff").addEventListener("click", submitSignoff);
    $("btn-apply-rerun").addEventListener("click", triggerApplyAndRerun);

    // Summary modal
    $("btn-summary").addEventListener("click", () => {
      renderSummaryModal();
      $("summary-modal").classList.remove("hidden");
    });
    $("btn-close-summary").addEventListener("click", () => $("summary-modal").classList.add("hidden"));
    $("summary-modal").addEventListener("click", (ev) => {
      if (ev.target === $("summary-modal")) $("summary-modal").classList.add("hidden");
    });

    // Sidebar filters
    $("status-filter").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-status-filter]");
      if (!btn) return;
      state.statusFilter = btn.dataset.statusFilter;
      renderSidebarControls();
      renderQueueList();
    });
    $("trigger-filters").addEventListener("click", (ev) => {
      const chip = ev.target.closest("[data-trigger]");
      if (!chip) return;
      state.triggerFilter = chip.dataset.trigger;
      renderSidebarControls();
      renderQueueList();
    });
    $("chk-auto-advance").addEventListener("change", (ev) => {
      state.autoAdvance = Boolean(ev.target.checked);
      localStorage.setItem("asr_review_auto_advance", state.autoAdvance ? "1" : "0");
    });

    // Prev / Next item
    $("btn-prev-item").addEventListener("click", () => moveRelative(-1));
    $("btn-next-item").addEventListener("click", () => moveRelative(1));

    // Custom transcription & special actions
    const commitCustom = () => {
      const item = getActiveItem();
      if (!item) return;
      const txt = $("custom-text-input").value.trim();
      if (!txt) {
        showToast("请输入自定义英文听写内容", true);
        $("custom-text-input").focus();
        return;
      }
      submitDecision(item.item_id || item.card_id, "custom_text", txt);
    };
    $("btn-save-custom").addEventListener("click", commitCustom);
    $("custom-text-input").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        commitCustom();
      }
    });

    $("special-buttons").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-action]");
      if (!btn || btn.disabled) return;
      const item = getActiveItem();
      if (!item) return;
      submitDecision(item.item_id || item.card_id, btn.dataset.action, null);
    });

    const commitNoteOnly = () => {
      const item = getActiveItem();
      if (!item) return;
      const id = item.item_id || item.card_id;
      const dec = getDecision(id);
      if (!dec) {
        showToast("请先选择一种定标动作，备注会自动一并保存", true);
        return;
      }
      submitDecision(id, dec.action, dec.custom_text ?? null, { keepPosition: true });
    };
    $("btn-save-note").addEventListener("click", commitNoteOnly);
    $("reviewer-note-input").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        commitNoteOnly();
      }
    });

    // Keyboard shortcuts (disabled while typing or holding OS modifier keys)
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && !$("summary-modal").classList.contains("hidden")) {
        $("summary-modal").classList.add("hidden");
        return;
      }
      if (ev.metaKey || ev.ctrlKey || ev.altKey) {
        return;
      }
      const tag = (ev.target?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select" || ev.target?.isContentEditable) {
        return;
      }
      const item = getActiveItem();
      if (ev.key === " ") {
        ev.preventDefault();
        togglePlay();
      } else if (ev.key === "r" || ev.key === "R") {
        ev.preventDefault();
        replaySlice();
      } else if (ev.key === "c" || ev.key === "C") {
        ev.preventDefault();
        playConflictOnly();
      } else if (ev.key === "l" || ev.key === "L") {
        ev.preventDefault();
        $("btn-loop").click();
      } else if (ev.key === "ArrowLeft") {
        ev.preventDefault();
        nudgeSlice(ev.shiftKey ? -1.5 : -0.5);
      } else if (ev.key === "ArrowRight") {
        ev.preventDefault();
        nudgeSlice(ev.shiftKey ? 1.5 : 0.5);
      } else if (ev.key === "j" || ev.key === "J" || ev.key === "ArrowDown") {
        ev.preventDefault();
        moveRelative(1);
      } else if (ev.key === "k" || ev.key === "K" || ev.key === "ArrowUp") {
        ev.preventDefault();
        moveRelative(-1);
      } else if (ev.key === "n" || ev.key === "N") {
        ev.preventDefault();
        jumpToNextPending({ fromCurrent: true });
      } else if (item && ev.key === "1") {
        ev.preventDefault();
        const act = resolveCandidateAction(item, "whisper").action;
        if (act) {
          submitDecision(item.item_id || item.card_id, act, null);
        }
      } else if (item && ev.key === "2") {
        ev.preventDefault();
        const act = resolveCandidateAction(item, "parakeet").action;
        if (act) {
          submitDecision(item.item_id || item.card_id, act, null);
        }
      } else if (item && ev.key === "3") {
        ev.preventDefault();
        if (state.session?.fusion_mode !== "no_official") {
          const act = resolveCandidateAction(item, "official").action;
          if (act) {
            submitDecision(item.item_id || item.card_id, act, null);
          }
        }
      } else if (item && ev.key === "4") {
        ev.preventDefault();
        $("custom-text-input").focus();
      } else if (item && (ev.key === "d" || ev.key === "D")) {
        ev.preventDefault();
        if (!$("btn-delete-asr").disabled) {
          submitDecision(item.item_id || item.card_id, "delete_asr", null);
        }
      } else if (item && (ev.key === "x" || ev.key === "X")) {
        ev.preventDefault();
        if (!$("btn-confirm-drop").disabled) {
          submitDecision(item.item_id || item.card_id, "confirm_drop", null);
        }
      }
    });
  }

  function renderAll() {
    renderHeader();
    renderSidebarControls();
    const items = getAllItems();
    const exists = items.some((c) => (c.item_id || c.card_id) === state.activeItemId);
    if (!exists) {
      const decisions = state.session?.decisions || {};
      const firstPending = items.find((c) => !decisions[c.item_id || c.card_id]) || items[0];
      state.activeItemId = firstPending ? (firstPending.item_id || firstPending.card_id) : null;
    }
    renderQueueList();
    renderActiveItem({ reloadAudio: true, autoPlay: false });
  }

  async function loadSession() {
    setSaveState("saving", "加载会话...");
    try {
      const res = await fetch("/api/session?mode=pre_chunking");
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "加载切块前核听会话失败");
      state.session = data;
      setSaveState("ok", "已连接 · fusion_review_decisions.json");
      renderAll();
    } catch (err) {
      setSaveState("error", "加载失败");
      showToast(err.message, true);
    }
  }

  applyTheme(state.theme);
  bindEvents();
  loadSession();
})();
