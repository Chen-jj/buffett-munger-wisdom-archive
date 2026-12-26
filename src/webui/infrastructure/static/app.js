(() => {
  "use strict";

  const FRAME_SECONDS = 1 / 30;
  const PRE_ROLL_SECONDS = 0.3;

  // Plain-language hover dictionary
  const TOOLTIPS = {
    gate: {
      title: "发布门禁总判定",
      desc: "决定这部视频当前能否进入最终烧录。",
      example: "例：只要还有哪怕 1 处未处理的致命错误（如中文字幕残留英文乱码或大段丢词），这里就会亮红「阻断发布」；全部清零并签字后变绿「可发布」。",
      action: "建议：先点旁边的红色按钮逐条处理完致命红线，再签字放行。",
    },
    s0_anchor: {
      title: "待处理致命红线直达按钮",
      desc: "统计全片必须解决的硬性出版错误总数（自动检出 + 人工新标）。",
      example: "例：显示 56 处，代表还有 56 处未改字也未豁免的硬伤。每修好或豁免 1 处，数字立刻减 1。",
      action: "操作：点击直接跳到第一条尚未处理的致命红线卡片。",
    },
    mode_final: {
      title: "终审模式（全片质检）",
      desc: "在翻译和字幕生成完成后，对成片做最终红线核查、高危抽查和随机连播抽检。",
      example: "例：处理中文字幕未译英文、句内长静音提前剧透、数字翻错等问题。",
      action: "当前默认模式。",
    },
    mode_pre: {
      title: "切块前原声核听",
      desc: "在字幕切块前，听原声核对官网稿和语音识别有分歧的片段。",
      example: "例：两份记录把同一个人名写得不一样，听完原声再选正确的写法。",
      action: "建议：进入核听页，逐条确认必听片段，再签字放行。",
    },
    hero_s0: {
      title: "必须清零的致命红线（零容忍）",
      desc: "这类问题一旦出现就是明确事故：工程错位、未译英文、源码脏符号、大段漏词、严重静音剧透或数字翻错。",
      example: "例：中文字幕直接出现「warns是对的做法」，或提问人 3 个名字整段消失。",
      action: "操作：下方红字标签可直接点击筛选对应类型；R1–R6 工程红线必须修复，R8–R13 可改字/裁剪或核听后豁免。",
    },
    hero_quality: {
      title: "成片翻译质量（仅统计随机连播抽检）",
      desc: "为避免偏差，只统计系统在正片中均匀随机抽取的 4 段连续片段（约 5 分钟），绝不混入高危问题卡片。",
      example: "例：随机连播共 20 屏，其中 19 屏一字未改就自然顺滑，则「未改字留存率 = 95%」；改动的那 1 屏共 20 字你只改了 2 字，则「字符保真度 = 99.5%」。若其中有 1 处中度误译，每百屏重大缺陷 = 5/100。",
      action: "建议：切到左侧「随机连播」连看 4 段，即可实时看到本片真实水平。",
    },
    hero_comfort: {
      title: "全片阅读舒适度（仅物理可读性）",
      desc: "按整部视频实际播放时长加权，统计观众看起来最轻松的字幕占比。",
      example: "例：一条字幕同时满足「中文单行不折行 + 停留≥0.83秒不闪屏 + 语速≤8.5字/秒」，它的播放秒数就计入舒适时长。97.14% 说明绝大部分时间看着不累眼。",
      action: "注意：这只衡量“好不好读”，不代表翻译意思一定没错！",
    },
    sys_m1: {
      title: "高危推送精准度（质检系统自检）",
      desc: "这是评价“质检工具推得准不准”的指标，不是评价视频好坏。",
      example: "例：系统按风险分推了 10 张「高危重点」卡片，你审完确认其中 7 张确实有问题，精准度就是 70%。若很低，说明系统误报太多浪费你时间。",
      action: "操作：在「高危重点」队列打标后自动刷新。",
    },
    diag_D1: {
      title: "融合分歧率（历史经验参考，无业界标准）",
      desc: "衡量官网文字稿与现场语音识别不一致的比例（替换词 + 仅语音词 + 官网丢词 / 官网总词数）。",
      example: "例：巴菲特现场即兴插话或官网编辑删改口吃较多时，分歧率通常在 4%–6%；若突然飙到 15%，往往是抓错了官网稿或音频错位。",
      action: "参考带基于同系列历史经验（非业界标准），偏高时重点核查「大段丢词」。",
    },
    diag_D2: {
      title: "中文语速 P95（字幕规范参考 ≤8.5 字/秒）",
      desc: "去掉最极端的 5% 后，全片最快那一档中文字幕的阅读速度。",
      example: "例：一条 2 秒的字幕写了 16 个汉字，语速就是 8 字/秒。Netflix 简体中文规范上限约 9 字/秒，8.5 字/秒以内普通观众不费劲。",
      action: "若超过 8.5 字/秒，说明整体译文偏啰嗦，需精简口语表达。",
    },
    diag_D3: {
      title: "中文闪屏率（字幕规范参考 ≤5 条/小时）",
      desc: "每小时出现多少条停留不到 0.83 秒（一闪而过根本来不及看）的中文展示组。",
      example: "例：2 小时视频里有 8 条中文字幕只闪了 0.5 秒就消失，闪屏率就是 4 条/小时。Netflix/广电标准要求字幕至少停留 0.83 秒。",
      action: "数值越接近 0 越好；若偏高可查看「高危重点」中的闪屏卡片。",
    },
    diag_D4: {
      title: "中文折行占比（历史经验参考 ≤4%）",
      desc: "仅统计中文字幕被迫折成 2 行及以上的展示组占比（已剥离英文单方折行）。",
      example: "例：2,000 组中文字幕里有 25 组折成了两行，占比 1.25%。中文单行扫读最轻松，折行过多会遮挡画面且拉慢阅读。",
      action: "灰带为本系列经验区间，仅在明显上升时关注是否译文变长。",
    },
    diag_D5: {
      title: "自动精修触发率（内部流水线观察，无业界标准）",
      desc: "后处理精修阶段实际改写的分块占比，用来监测初译与切块的原生健康度。",
      example: "例：2,000 个初译分块里有 27 处触发精修改写，占比 1.35%。如果突然飙升到 10%，说明上游初译退化；如果降为 0%，说明精修触发器可能失灵。",
      action: "灰带为本流水线经验观察区间（0.5%–5%），异常偏离历史时再排查。",
    },
    diag_D6: {
      title: "双屏合单屏回退率（内部流水线观察，无业界标准）",
      desc: "系统尝试把相邻两句英文共享为一行精炼中文时，因超宽或丢信息被安全回退的比例。",
      example: "例：253 组候选合屏中，32 组被安全规则拒绝回退，回退率 12.65%；全片 18% 的英文屏共享了单行中文（经验存活区间 5%–35%）。",
      action: "灰带为本流水线经验区间；合屏覆盖率若掉到 5% 以下说明合屏功能异常。",
    },
    diag_C1: {
      title: "哪些词被拆到了两屏？",
      desc: "撕裂率是句内切口中拆散紧密词组的比例。同一切口可能同时命中多项，计算比例时只算一次。",
      example: "例：把「我买了一个 | 苹果」拆成两屏，观众要等下一屏才知道买了什么。",
      action: "建议：点击样例回听切口两侧，检查换屏是否打断理解。此项只用于诊断。",
    },
    diag_C2: {
      title: "换屏跟得上说话的节奏吗？",
      desc: "看一句话中间的换屏有多少落在自然停顿上。停顿至少 400 毫秒的切口也计入至少 200 毫秒这一行。",
      example: "例：说完「到了车站」停半秒再说「给我打电话」，在停顿处换屏比在「车站」中间换屏顺畅。",
      action: "建议：若无停顿硬切率明显升高，结合左侧样例回听，检查切口位置。",
    },
    diag_C3: {
      title: "一屏字幕里藏了多长的静音？",
      desc: "按屏统计同一条字幕里相邻词间的长停顿。静音过长时，字幕可能提前透露后半句话。",
      example: "例：说完「我」停了 3 秒才说「明天去」，整句却在开口时就显示了。",
      action: "建议：先逐条核听必修红线，再看高危重点中入选的片段。较短的停顿只统计趋势。",
    },
    rule_R1: { title: "R1 词级溯源完整", desc: "检查所有英文原词是否按顺序完整覆盖，无丢词、无重复、无窜行。", example: "例：若某条字幕漏掉原词 w102 或把 w102 放进两条字幕，立即红灯阻断。", action: "工程红线，不可豁免。" },
    rule_R2: { title: "R2 时间轴无重叠越界", desc: "检查字幕起止时间是否单调递增、无重叠、不超出视频总时长。", example: "例：第 10 句 00:05.200 才结束，第 11 句 00:05.000 就提前开始，会被 R2 拦下。", action: "工程红线，不可豁免。" },
    rule_R3: { title: "R3 说话人与章节隔离", desc: "检查单屏或合屏字幕是否把两个不同说话人或不同章节混在同一屏里。", example: "例：把主持人的提问结尾和巴菲特的回答开头拼在同一条字幕中。", action: "工程红线，不可豁免。" },
    rule_R4: { title: "R4 双语字幕文件一致", desc: "检查中/英/双语 3 份 SRT 文件与底稿条数、时间轴和文字是否逐字一致。", example: "例：中文 SRT 少了一条或双语 SRT 写反了中英文上下顺序。", action: "工程红线，不可豁免。" },
    rule_R5: { title: "R5 字体缺字检查", desc: "烧录前检查选定字体是否包含字幕里的每一个字符，避免烧出豆腐块 □。", example: "例：生僻字或特殊符号在字幕字体里缺失字形。", action: "工程红线，不可豁免。" },
    rule_R6: { title: "R6 安全区与行数红线", desc: "检查字幕像素宽/高是否超出画面安全区，或超过双语 4 行上限。", example: "例：某句中文折成 3 行导致顶出安全区遮挡人脸。", action: "工程红线，不可豁免。" },
    rule_R7: { title: "R7 成片音画一致性", desc: "全片烧录完成后核验成片音频哈希、时长和色彩范围与原片一致。", example: "例：烧录前显示「—」，烧录完成且校验通过后显示「✓」。", action: "烧录后自动核验。" },
    rule_R8: { title: "R8 中文未译小写英文", desc: "拦截中文字幕中残留的非白名单小写英文词（排除网址和专有名词）。", example: "例：中文字幕出现「我不认为我们的billet」或「warns是对的做法」，通常是语音识别错词导致翻译不敢猜而原样保留。", action: "操作：听原声 2 秒，直接在右侧输入框改回正确中文。" },
    rule_R9: { title: "R9 源码脏符号与旁注", desc: "拦截官网稿未清干净的符号或编辑括号旁注。", example: "例：字幕里残留 `>`、空引号 `\"\"` 或官网编辑注释 `(CEO)`、`(an)`。", action: "操作：删掉脏符号或确认无影响后豁免。" },
    rule_R10: { title: "R10 官网稿大段丢词", desc: "拦截官网稿与语音对齐时连续丢弃 4 个及以上实词的片段。", example: "例：主持人念出 3 位以色列提问者姓名，或巴菲特一整句 18 个实词被吞掉没进字幕。", action: "操作：听原声确认现场是否真说了这段话；没说就豁免，真说了记录补修。" },
    rule_R11: { title: "R11 句内长静音 / 首词陷阱", desc: "拦截句内静音 ≥3.5 秒，或句首仅 1 个词后停顿 ≥2.5 秒的字幕（普通 2.5–3.5s 思考停顿不阻断）。", example: "例：巴菲特先说了一个「in」，停顿 5.44 秒后才说后半句，导致整句中文提前 5 秒剧透弹出。", action: "操作：在右侧点「裁去首词」或「静音处拆成两屏」一键修复。" },
    rule_R12: { title: "R12 中英数字/百分比失配", desc: "比对同屏中英文里的年份、金额、百分比和明确数字（已排除「一如既往/一段时间」等中文成语误报）。", example: "例：英文说「上涨 15%」，中文误译成「上涨 5%」或漏掉「三次」。", action: "操作：核对数字后直接内联改字，若属合理意译点豁免。" },
    rule_R13: { title: "R13 自动精修失败回退", desc: "精修阶段检测到问题但改写失败被迫回退到未修初稿。", example: "例：某窗口触发了语义问题但模型输出格式非法导致回退。", action: "操作：人工检查该窗口字幕并直接改字修复。" },
    queue_must: { title: "必修红线队列", desc: "汇总全片所有必须人工确认的致命红线（R1–R13）与标点/格式瑕疵。", example: "例：所有未译英文、脏符号、大段丢词、极端静音都在这里，按严重度置顶。", action: "审片第一步：优先把这一栏的红线清空。" },
    queue_high: { title: "高危重点复核（全片风险前 15）", desc: "综合低声学置信度、句内普通停顿、自动精修窗口、合屏回退、超快语速与闪屏，从全片挑出风险最高的 15 处。", example: "例：即使在 2 小时片尾，只要声学分极低又触发过改写，就会自动排到第 1 位。", action: "审片第二步：快速过一遍前 15 张卡，用 1/2/3/4 打标或顺手改字。" },
    queue_random: { title: "随机连播抽检（无偏抽样）", desc: "避开头尾 5 分钟，在正片中均匀随机抽取 3–4 段（合计约 5 分钟）连续播放，专门用来真实评估成片观感。", example: "例：像普通观众一样连续看 4 段，直接算出「未改字留存率」和「每百屏重大缺陷」。", action: "审片第三步：点击首句连播，不顺口直接改字，最后按 1 通过。" },
    legend_s0: { title: "红条 · 致命红线", desc: "R8–R12 等必须人工处理的硬伤位置。", example: "点击红条直接跳到该时间点并打开对应卡片。", action: "" },
    legend_s1: { title: "橙条 · 高危重点与格式瑕疵", desc: "风险排序 Top 15 高危点及标点/引号规范瑕疵。", example: "橙条密集区说明该时段识别或翻译波动较大。", action: "" },
    legend_random: { title: "蓝条 · 随机连播抽检段", desc: "分布在正片各段的连续抽检窗口（避开头尾）。", example: "点击蓝条可立即进入该段连续观影核查。", action: "" },
    r11_trim: { title: "裁去首词（最常用）", desc: "将静音前孤立的起手废词移入省略记录，字幕起点精准对齐到静音后的正句开头。", example: "例：「in [静音5.44s] our premiums…」裁去「in」后，字幕在「our」开口瞬间才弹出，不再剧透。", action: "自动保持词覆盖与时间轴完整。" },
    r11_split: { title: "静音处拆成两屏", desc: "把一条跨长静音的字幕从静音中间无损拆分为前后两条独立字幕。", example: "例：前半句和后半句都有实义，拆屏后前后两句各自对齐说话瞬间。", action: "可自定义前后中文，留空会自动按标点切分。" },
    r11_omit: { title: "省略该屏", desc: "把纯属口误或无意义填充词的整屏字幕移入省略记录，不显示在画面上。", example: "例：整屏只是「And, uh...」之类的停顿废话。", action: "不影响上游原始底稿，可追溯恢复。" },
    r11_waive: { title: "观感正常 · 豁免", desc: "核听确认这段停顿观感自然，不需要改动字幕。", example: "例：演讲者刻意停顿制造悬念，保留原字幕即可。", action: "纯豁免不会触发 SRT 重导出。" },
    tag_pass: { title: "通过（快捷键 1）", desc: "确认当前字幕准确自然，无需修改。", example: "", action: "" },
    tag_s0: { title: "致命错误 S0（快捷键 2）", desc: "存在事实反转、关键人名/数字大错、大段吞话等出版级硬伤。", example: "标记后会计入全片 S0 底数，修复前阻断烧录。", action: "" },
    tag_s1: { title: "中度缺陷 S1（快捷键 3）", desc: "明显影响专业度或理解，但未颠覆核心事实（如金融术语翻错）。", example: "在随机连播中计入缺陷密度，在高危重点中计入推送命中。", action: "" },
    tag_s2: { title: "轻微瑕疵 S2（快捷键 4）", desc: "意思对且能看懂，只是表达或断句不够顺滑。", example: "仅记录参考，不阻断放行、不拉高重大缺陷密度。", action: "" },
    tag_waive: { title: "豁免放行（快捷键 W）", desc: "核听后确认当前红线告警属于误报或可接受情况，显式签字豁免。", example: "纯豁免不修改字幕也不重导 SRT。", action: "" },
    baseline: { title: "历史基线对比", desc: "对比同资产上一次运行的核心指标变化和配置/提示词版本差异。", example: "", action: "" },
    apply_rerun: { title: "应用修订并重检", desc: "把你在网页里的改字和静音裁剪叠加到审定稿（绝不覆写原始底稿），重导 3 份 SRT 并复跑质检刷新红线。", example: "若你只做了「豁免」未改字幕，不会触发重导出。", action: "" },
    signoff: { title: "签字放行", desc: "在所有致命红线归零或处置后，写入审片签字，将门禁切换为绿色「可发布」。", example: "", action: "" },
    continue_render: { title: "继续烧录", desc: "门禁通过后直接触发全片字幕烧录（含烧录后 R7 音画一致性核验）。", example: "", action: "" },
  };

  const state = {
    session: null,
    mode: "final_qc",
    activeQueue: "must_review",
    activeFilter: "all",
    activeCardId: null,
    activeEvidenceTab: "fusion",
    stepSeconds: 2,
    mediaKind: null,
    showOverlaySub: true,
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

  // --- Rich Hover Tooltip Engine ---
  const tipEl = $("rich-tooltip");
  let activeTipTarget = null;

  function showTooltip(target, ev) {
    const key = target.dataset.tip;
    const spec = TOOLTIPS[key];
    if (!spec) return;
    activeTipTarget = target;
    $("tip-title").textContent = spec.title || "";
    $("tip-desc").textContent = spec.desc || "";
    $("tip-example").textContent = spec.example || "";
    $("tip-action").textContent = spec.action || "";
    tipEl.classList.remove("hidden");
    positionTooltip(target, ev);
  }

  function positionTooltip(target, ev) {
    const rect = target.getBoundingClientRect();
    const tipRect = tipEl.getBoundingClientRect();
    const pad = 12;
    let left = ev ? ev.clientX + 14 : rect.left;
    let top = rect.bottom + 8;
    if (left + tipRect.width > window.innerWidth - pad) {
      left = Math.max(pad, window.innerWidth - tipRect.width - pad);
    }
    if (top + tipRect.height > window.innerHeight - pad) {
      top = Math.max(pad, rect.top - tipRect.height - 8);
    }
    tipEl.style.left = `${Math.round(left)}px`;
    tipEl.style.top = `${Math.round(top)}px`;
  }

  function hideTooltip() {
    activeTipTarget = null;
    tipEl.classList.add("hidden");
  }

  document.addEventListener("mouseover", (ev) => {
    const target = ev.target.closest("[data-tip]");
    if (target) {
      showTooltip(target, ev);
    } else if (activeTipTarget) {
      hideTooltip();
    }
  });
  document.addEventListener("mousemove", (ev) => {
    if (activeTipTarget && !tipEl.classList.contains("hidden")) {
      positionTooltip(activeTipTarget, ev);
    }
  });
  document.addEventListener("mouseout", (ev) => {
    if (activeTipTarget && !ev.relatedTarget?.closest?.("[data-tip]")) {
      hideTooltip();
    }
  });

  // --- Toast ---
  let toastTimer = null;
  function showToast(msg, isError = false) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.toggle("error", isError);
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  // --- Media Controls ---
  function getActiveMediaEl() {
    return state.mediaKind === "audio" ? $("audio-player") : $("media-player");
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
        if (play) el.play().catch(() => {});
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
    if (el && !el.paused) el.pause();
    const nextMs = Math.max(0, getCurrentTimeMs() + Math.round(deltaFrames * FRAME_SECONDS * 1000));
    seekToMs(nextMs, { play: false });
    showToast(`逐帧 ${deltaFrames > 0 ? "+1帧" : "-1帧"} → ${fmtTimecode(state.lastSeekMs)}`);
  }

  function togglePlayPause() {
    const el = getActiveMediaEl();
    if (!el || !el.src) return;
    if (el.paused) el.play().catch(() => {});
    else el.pause();
  }

  function getCardCueList(card) {
    if (!card) return [];
    return [...(card.context_before || []), ...(card.target_cues || []), ...(card.context_after || [])];
  }

  function jumpAdjacentCue(direction) {
    const cues = getCardCueList(getActiveCard());
    if (!cues.length) return;
    const curMs = getCurrentTimeMs();
    let idx = cues.findIndex((c) => curMs >= c.start_ms - 350 && curMs <= c.end_ms);
    idx = idx === -1 ? (direction > 0 ? 0 : cues.length - 1) : Math.max(0, Math.min(cues.length - 1, idx + direction));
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
    const dec = card ? (state.session?.decisions || {})[card.card_id] : null;
    const editsByCue = {};
    for (const edit of dec?.inline_edits || []) editsByCue[edit.cue_id] = edit.after_chinese;

    let activeCue = null;
    for (const row of document.querySelectorAll("#context-flow .cue-row")) {
      const s = Number(row.dataset.startMs);
      const e = Number(row.dataset.endMs);
      const isPlaying = ms >= s - 150 && ms <= e + 150;
      row.classList.toggle("playing", isPlaying);
      if (isPlaying && !activeCue) activeCue = cues.find((c) => c.cue_id === row.dataset.cueId) || null;
    }

    const overlay = $("subtitle-overlay");
    if (!state.showOverlaySub || !activeCue) {
      overlay.classList.add("hidden");
      return;
    }
    overlay.classList.remove("hidden");
    $("overlay-zh").textContent = editsByCue[activeCue.cue_id] || activeCue.chinese_text || "";
    $("overlay-en").textContent = activeCue.english_text || "";
  }

  function renderTopAndHero() {
    const s = state.session;
    const gate = s.gate || {};
    const rm = s.review_metrics || {};
    const o1 = rm.o1 || {};
    const o2 = rm.o2 || {};
    const m1 = rm.m1 || {};
    const o3 = s.outcome_metrics?.O3 || {};

    $("asset-id-badge").textContent = s.asset_id || "未知素材";

    const gateStatus = gate.gate_status || "BLOCKED";
    const gateLabel = gateStatus === "READY" ? "可发布" : (gateStatus === "REVIEW_NEEDED" ? "待签字" : "阻断发布");
    const gateBadge = $("gate-badge");
    gateBadge.textContent = gateLabel;
    gateBadge.className = `gate-pill gate-${gateStatus}`;

    const unresolvedS0 = gate.unresolved_s0_count ?? 0;
    $("unresolved-s0-count").textContent = String(unresolvedS0);
    $("hero-s0-num").textContent = String(unresolvedS0);
    $("jump-s0-btn").classList.toggle("zero", unresolvedS0 === 0);
    document.querySelector(".hero-blockers")?.classList.toggle("clear", unresolvedS0 === 0);

    const lintTotal = s.s1_lint?.total ?? 0;
    $("hero-lint-badge").textContent = `标点/格式瑕疵 ${lintTotal} 处`;

    const keepStr = o1.keep_cue == null ? "未抽检" : fmtRatioPct(o1.keep_cue);
    const hterStr = o1.one_minus_hter_zh == null ? "—" : fmtRatioPct(o1.one_minus_hter_zh);
    $("metric-o1").textContent = o1.keep_cue == null ? "待连播抽检" : `${keepStr} / ${hterStr}`;

    $("metric-o2").textContent = o2.cat_b_weighted_defect_density == null
      ? "待连播抽检"
      : `${o2.cat_b_weighted_defect_density} / 百屏`;

    const o3Val = o3.value;
    $("metric-o3").textContent = o3Val == null ? "—" : fmtPct(o3Val);
    $("o3-bar").style.width = `${typeof o3Val === "number" ? Math.min(100, o3Val) : 0}%`;

    $("metric-m1").textContent = m1.cat_a_hit_rate == null
      ? "待复核"
      : `${fmtRatioPct(m1.cat_a_hit_rate)} (${m1.cat_a_hit_count}/${m1.cat_a_reviewed_count})`;

    $("continue-render-btn").disabled = !gate.hard_redline_passed || !s.capabilities?.can_continue_render;
    $("apply-rerun-btn").disabled = !s.capabilities?.can_apply_and_rerun;

    // Redline pills R1-R13 inside Hero Blocker Card (with per-rule plain-language hover!)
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
      btn.dataset.tip = `rule_${r}`;
      btn.textContent = st === "PASS" ? `${r} ✓` : (st === "FAIL" ? `${r} ✗` : (st === "WAIVED" ? `${r} 豁免` : `${r} —`));
      btn.addEventListener("click", () => {
        if (st === "FAIL" || st === "WAIVED") {
          switchQueue("must_review", ["R8","R9","R10","R11","R12"].includes(r) ? r : "all", true);
        }
      });
      pillsEl.appendChild(btn);
    }
  }

  function renderStageDiagnostics() {
    const dm = state.session?.direct_metrics || {};
    const funnel = state.session?.health_funnel || [];
    const alerts = new Set((state.session?.comparison_summary?.baseline_alerts || []).map((a) => a.metric_id));
    const deltas = state.session?.comparison_summary?.kpi_deltas || {};

    // Map each of the 6 streamlined direct metrics cleanly into its owning pipeline stage (ZERO separate panels!)
    const stageMetricSpecs = {
      fusion: [
        { id: "D1", name: "融合分歧率", unit: "%", max: 15, refLabel: "历史经验 0–6%" },
      ],
      chunking: [
        { id: "D3", name: "中文闪屏率", unit: "条/h", max: 20, refLabel: "字幕规范 ≤5条/h" },
      ],
      translation_merge: [
        { id: "D5", name: "自动精修触发率", unit: "%", max: 15, refLabel: "经验观察 0.5–5%" },
        { id: "D6", name: "合屏回退率", unit: "%", max: 50, refLabel: "合屏覆盖" },
      ],
      rendering: [
        { id: "D2", name: "中文语速 P95", unit: "字/秒", max: 14, refLabel: "字幕规范 ≤8.5" },
        { id: "D4", name: "中文折行占比", unit: "%", max: 15, refLabel: "经验参考 ≤4%" },
      ],
    };

    const chunking = funnel.find((stage) => stage.stage === "chunking");
    const diagnostics = { ...chunking?.drilldown, ...state.session.chunking_diagnostics };
    const hasDrilldown = chunking && (chunking.drilldown || diagnostics.C1 || diagnostics.C2 || diagnostics.C3);
    const drawer = $("chunking-drilldown-drawer");
    if (!hasDrilldown) drawer.classList.add("hidden");
    const expanded = !drawer.classList.contains("hidden");
    const container = $("health-funnel");
    container.innerHTML = "";
    for (const stage of funnel) {
      const st = stage.status || "PASS";
      const pillClass = st === "FAIL" ? "r-FAIL" : (st === "WARN" ? "r-WAIVED" : "r-PASS");
      const pillText = st === "FAIL" ? "有红线" : (st === "WARN" ? "需复核" : "正常");
      const blockers = stage.s0_blockers ?? 0;

      const metricBlocks = (stageMetricSpecs[stage.stage] || []).map((sp) => {
        const m = dm[sp.id] || {};
        const val = m.value;
        const band = m.comfort_band || [0, sp.max * 0.5];
        const leftPct = Math.min(100, (band[0] / sp.max) * 100);
        const widthPct = Math.max(2, Math.min(100 - leftPct, ((band[1] - band[0]) / sp.max) * 100));
        const valPct = typeof val === "number" ? Math.min(100, (val / sp.max) * 100) : 0;
        const isAlert = alerts.has(sp.id);
        const delta = deltas[m.key];
        const deltaStr = typeof delta === "number" ? `较基线 ${delta > 0 ? "+" : ""}${delta.toFixed(2)}` : "首轮基线";
        const refFoot = sp.id === "D6" && m.coverage_pct != null ? `合屏覆盖 ${m.coverage_pct}%` : sp.refLabel;
        return `
          <div class="diag-metric" data-tip="diag_${sp.id}">
            <div class="diag-row">
              <span class="diag-name">${sp.name}</span>
              <span class="diag-val">${val == null ? "—" : val}${val == null ? "" : " " + sp.unit}</span>
            </div>
            <div class="gauge-track">
              <div class="gauge-ref" style="left:${leftPct}%;width:${widthPct}%"></div>
              <div class="gauge-fill ${isAlert ? "alert" : ""}" style="width:${valPct}%"></div>
            </div>
            <div class="diag-foot"><span>${refFoot}</span><span class="mono">${deltaStr}</span></div>
          </div>
        `;
      }).join("");

      container.insertAdjacentHTML("beforeend", `
        <div class="stage-card">
          <div class="stage-top">
            <span class="stage-title">${escapeHtml(stage.title)}</span>
            <span class="r-pill ${pillClass}">${pillText}</span>
          </div>
          <div class="stage-blocker-note ${blockers === 0 ? "zero" : ""}">
            本环节致命红线：<strong>${blockers}</strong> 处
          </div>
          ${metricBlocks}
        </div>
      `);
      if (stage.stage === "chunking" && hasDrilldown) {
        container.lastElementChild.insertAdjacentHTML("beforeend", `
          <button type="button" class="btn btn-xs drilldown-toggle" id="toggle-chunking-drilldown-btn"
                  aria-controls="chunking-drilldown-drawer" aria-expanded="${expanded}">
            <span>切块下钻 C1–C3</span>
            <span class="muted-text">撕裂率 ${fmtPct(diagnostics.C1?.tear_rate_pct)} · &gt;2.5s ${escapeHtml(diagnostics.C3?.gt_2500ms_cue_count ?? "—")} 屏</span>
          </button>
        `);
        $("toggle-chunking-drilldown-btn").addEventListener("click", () => {
          const opening = drawer.classList.contains("hidden");
          if (opening) renderChunkingDrilldown(diagnostics);
          drawer.classList.toggle("hidden", !opening);
          $("toggle-chunking-drilldown-btn").setAttribute("aria-expanded", String(opening));
        });
        if (expanded) renderChunkingDrilldown(diagnostics);
      }
    }
  }

  const splitLabels = {
    dangling_determiner: "悬空限定词",
    dangling_preposition: "悬空介词",
    pronoun_subject_verb: "代词主语|动词",
    infinitive_to_verb: "不定式 to|verb",
    phrasal_verb_particle: "短语动词 verb|RP",
    proper_name_split: "专名拆裂",
    reduplication_split: "叠词拆裂",
    bare_conjunction_after: "裸连词后硬切",
  };

  function renderChunkingDrilldown({ C1 = {}, C2 = {}, C3 = {} }) {
    $("tear-rate").textContent = `撕裂率 ${fmtPct(C1.tear_rate_pct)}`;
    $("tear-summary").textContent = `${C1.violating_cut_count ?? "—"} / ${C1.intra_sentence_cut_count ?? "—"} 个句内切口，共 ${C1.total_violations ?? "—"} 项`;
    $("split-breakdown").innerHTML = Object.entries(splitLabels).map(([key, label]) =>
      `<div class="diag-row">${label}<strong class="mono">${escapeHtml(C1.breakdown?.[key] ?? "—")}</strong></div>`
    ).join("");
    const samples = $("split-samples");
    samples.textContent = C1.samples?.length ? "" : "暂无样例";
    for (const sample of C1.samples || []) {
      const button = document.createElement("button");
      button.type = "button";
      const left = sample.left_text.trim().split(/\s+/).slice(-3).join(" ");
      const right = sample.right_text.trim().split(/\s+/).slice(0, 3).join(" ");
      button.title = `${sample.left_text} | ${sample.right_text}`;
      button.innerHTML = `<span>[${splitLabels[sample.category] || "其他"}] ${escapeHtml(left)} | ${escapeHtml(right)}</span>
        <span class="mono">${escapeHtml(sample.gap_ms)} ms</span>`;
      button.addEventListener("click", () => {
        seekToMs(Math.max(0, sample.start_ms - PRE_ROLL_SECONDS * 1000));
        showToast(`已定位到切块样例 · ${fmtTimecode(state.lastSeekMs)}`);
      });
      samples.appendChild(button);
    }

    $("pause-gauges").innerHTML = [
      ["≥200ms 停顿切口占比", C2.pause_ge_200ms_rate_pct, C2.pause_ge_200ms_count],
      ["≥400ms 停顿切口占比", C2.pause_ge_400ms_rate_pct, C2.pause_ge_400ms_count],
      ["&lt;50ms 无停顿硬切率", C2.hard_cut_lt_50ms_rate_pct, C2.hard_cut_lt_50ms_count],
    ].map(([label, rate, count]) => `
      <div class="diag-metric">
        <div class="diag-row">
          <span class="diag-name">${label}</span>
          <span class="diag-val">${fmtPct(rate)} · ${escapeHtml(count ?? "—")} 处</span>
        </div>
        <div class="gauge-track"><div class="gauge-fill" style="width:${Number(rate) || 0}%"></div></div>
      </div>
    `).join("");
    $("median-pause").textContent = `${C2.median_cut_pause_ms ?? "—"} ms`;
    $("cut-count").textContent = C2.intra_sentence_cut_count ?? "—";

    $("pause-over-2").textContent = C3.gt_2000ms_cue_count ?? "—";
    $("pause-over-2-5").textContent = C3.gt_2500ms_cue_count ?? "—";
    $("longest-pause").textContent = C3.max_internal_pause_ms == null ? "—" : `${(C3.max_internal_pause_ms / 1000).toFixed(2)}s`;
    $("mandatory-count").textContent = `${C3.r11_s0_cue_count ?? "—"} 屏`;
    $("priority-count").textContent = `${C3.s1_mid_pause_cue_count ?? "—"} 屏`;
    $("trend-count").textContent = `${C3.band_2000_2500_count ?? "—"} 屏`;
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
      el.addEventListener("mouseenter", () => {
        $("timeline-hover-info").textContent = `${fmtTimecode(m.start_ms)} · ${friendlyQueueText(m.label)}`;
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

  function renderBaselineDrawer() {
    const comp = state.session?.comparison_summary || {};
    const fp = state.session?.config_fingerprint || {};
    const el = $("baseline-content");
    const baseline = comp.baseline;
    const fpRows = Object.entries(fp).map(([k, v]) => `<div><span class="muted-text">${escapeHtml(k)}:</span> <span class="mono">${escapeHtml(typeof v === "string" ? v : JSON.stringify(v))}</span></div>`).join("");
    if (!baseline) {
      el.innerHTML = `
        <div class="ev-box"><div class="ev-label">历史基线</div><div class="muted-text">暂无同资产历史运行记录（本次数据将作为后续对比的基准）。</div></div>
        <div class="ev-box"><div class="ev-label">当前配置版本指纹</div>${fpRows}</div>
      `;
      return;
    }
    const deltaHtml = Object.entries(comp.kpi_deltas || {}).map(([k, v]) =>
      `<div><span class="muted-text">${escapeHtml(k)}:</span> <span class="mono">${v > 0 ? "+" : ""}${v}</span></div>`
    ).join("");
    el.innerHTML = `
      <div class="ev-box"><div class="ev-label">对比基线 · ${escapeHtml(baseline.run_label)}</div>${deltaHtml || "<span class='muted-text'>无数值变化</span>"}</div>
      <div class="ev-box"><div class="ev-label">当前配置版本指纹</div>${fpRows}</div>
    `;
  }

  function switchQueue(queue, filter = "all", seek = false) {
    state.activeQueue = queue;
    state.activeFilter = filter;
    renderQueueTabs();
    renderFilters();
    const [first] = getQueueCards();
    if (first) {
      selectCard(first.card_id, { seek });
    } else {
      state.activeCardId = null;
      renderQueueList();
      renderActiveCard();
      highlightTimelineMarker(null);
      syncActiveCueHighlight(getCurrentTimeMs());
    }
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

  function friendlyTitle(card) {
    return friendlyQueueText(card.title || card.card_id);
  }

  function friendlyQueueText(text) {
    return String(text || "")
      .replaceAll("Cat-B 无偏连续盲抽片段", "随机连播抽检片段")
      .replaceAll("Cat-A", "高危重点")
      .replaceAll("Cat-B", "随机连播");
  }

  function friendlyReasons(card) {
    return (card.push_reasons || []).map((r) =>
      friendlyQueueText(r)
        .replace(/O1 留存率与 O2 缺陷密度/g, "未改字留存率与缺陷密度")
        .replace(/Pass 1/g, "自动精修")
        .replace(/Pass 2/g, "双屏合单屏")
    );
  }

  const decisionLabels = { pass: "通过", s0: "致命错误", s1: "中度缺陷", s2: "轻微瑕疵", waive: "豁免" };
  const pauseActionLabels = { trim_start: "裁去首词", split_at_pause: "静音处拆屏", omit: "省略该屏", waive: "豁免" };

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
      const ruleTag = (card.rule_ids && card.rule_ids.length)
        ? card.rule_ids.join("/")
        : (card.queue === "cat_b" ? "随机连播" : `风险 ${card.risk_score}`);
      const decBadge = dec
        ? `<span class="badge badge-decision">${decisionLabels[dec.status]}${dec.r11_disposition ? " · " + pauseActionLabels[dec.r11_disposition.action] : ""}</span>`
        : "";
      item.innerHTML = `
        <div class="q-item-top">
          <span class="badge ${sevClass}">${escapeHtml(ruleTag)}</span>
          <span class="mono muted-text">${fmtTimecode(card.start_ms)}</span>
        </div>
        <div class="q-item-title">${escapeHtml(friendlyTitle(card))}</div>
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
    const sevText = card.severity === "s0" ? "致命红线 S0" : (card.severity === "s1" ? "高危/警示 S1" : "随机连播");
    const badges = [
      `<span class="badge ${sevClass}">${sevText}</span>`,
      ...(card.risk_score > 0 ? [`<span class="badge badge-score">风险分 ${card.risk_score}</span>`] : []),
    ];
    for (const rule of card.rule_ids || []) {
      badges.push(`<span class="badge badge-s0" data-tip="rule_${escapeHtml(rule)}">${escapeHtml(rule)}</span>`);
      if (rule === "R11" && state.session.clips?.some((clip) =>
        clip.dimension === "R11" || clip.cue_ids?.some((id) => card.cue_ids?.includes(id))
      )) {
        badges.push('<span class="badge badge-info">已全量截取核听片段</span>');
      }
    }
    if (dec) badges.push(`<span class="badge badge-decision">已处置 · ${decisionLabels[dec.status]}</span>`);
    $("card-badges").innerHTML = badges.join("");
    $("card-title").textContent = friendlyTitle(card);
    $("card-time-range").textContent = `${fmtTimecode(card.start_ms)} – ${fmtTimecode(card.end_ms)}`;
    $("card-push-reasons").innerHTML = friendlyReasons(card).map(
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

    // Context flow
    const flow = $("context-flow");
    flow.innerHTML = "";
    const editsByCue = {};
    for (const edit of dec?.inline_edits || []) editsByCue[edit.cue_id] = edit;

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
          <span class="mono"><strong>${escapeHtml(cue.cue_id)}</strong> · ${fmtTimecode(cue.start_ms)} → ${fmtTimecode(cue.end_ms)}</span>
          <span class="mono">语速 ${cue.zh_cps ?? "—"} 字/秒 · ${isTarget ? "目标句" : "上下文"}</span>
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
        input.placeholder = "直接内联修改中文字幕...";
        const saveBtn = document.createElement("button");
        saveBtn.type = "button";
        saveBtn.className = "btn btn-primary btn-xs";
        saveBtn.textContent = "保存改字";
        const commitEdit = () => saveInlineEdit(card, cue, input.value);
        saveBtn.addEventListener("click", commitEdit);
        input.addEventListener("keydown", (ev) => {
          if (ev.key === "Enter") { ev.preventDefault(); commitEdit(); }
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

    renderEvidenceBody(card);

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
        <div class="ev-box" style="border-color:var(--danger-border);margin-bottom:8px">
          <div class="ev-label" style="color:#fca5a5">官网稿丢弃片段（${d.token_count} 词 / ${d.content_word_count} 实词）</div>
          <div>${escapeHtml(d.dropped_text)}</div>
          <div class="muted-text" style="margin-top:4px">${escapeHtml(d.reason || "")}</div>
        </div>
      `).join("");
      const divs = (f.divergences || []).map((d) =>
        `<span class="div-chip">${escapeHtml(d.match_type)}: ${escapeHtml(d.official_text || "∅")} ↔ ${escapeHtml(d.asr_text || "∅")} (声学分 ${d.alignment_score ?? "—"})</span>`
      ).join("");
      body.innerHTML = `
        ${drops}
        <div class="ev-grid">
          <div class="ev-box"><div class="ev-label">官网稿原文</div><div>${escapeHtml(f.official_text || "（无官网稿词级映射）")}</div></div>
          <div class="ev-box"><div class="ev-label">语音识别原文（最低声学分 ${f.min_alignment_score ?? "—"}）</div><div>${escapeHtml(f.asr_text || "（无语音对齐证据）")}</div></div>
        </div>
        <div>${divs || "<span class='muted-text'>词级对齐无显著分歧</span>"}</div>
      `;
    } else if (state.activeEvidenceTab === "pass1") {
      const items = ev.pass1 || [];
      if (!items.length) {
        body.innerHTML = `<div class="muted-text">当前片段未触发自动精修改写</div>`;
        return;
      }
      body.innerHTML = items.map((w) => `
        <div class="ev-box" style="margin-bottom:8px">
          <div class="ev-label">窗口 ${escapeHtml(w.window_id || "—")} · 触发 ${(w.triggers || []).join(",")} · 判定 ${escapeHtml(w.decision || "—")}</div>
          <div style="margin-bottom:4px"><strong>改写前：</strong>${escapeHtml(w.before_chinese)}</div>
          <div style="margin-bottom:4px"><strong>改写后：</strong>${escapeHtml(w.after_chinese)}</div>
          <div class="muted-text">自动评审理由：${escapeHtml(w.guidance || "无")}</div>
        </div>
      `).join("");
    } else {
      const items = ev.pass2 || [];
      if (!items.length) {
        body.innerHTML = `<div class="muted-text">当前片段未涉及双屏合单屏操作</div>`;
        return;
      }
      body.innerHTML = items.map((g) => `
        <div class="ev-box" style="margin-bottom:8px">
          <div class="ev-label">合屏组 ${escapeHtml(g.group_id || "—")} · 结果 ${escapeHtml(g.action || "—")} ${g.fallback_reason ? "· 回退原因: " + escapeHtml(g.fallback_reason) : ""}</div>
          <div><strong>合屏前：</strong>${escapeHtml(g.before_chinese || "—")}</div>
          <div><strong>合屏后：</strong>${escapeHtml(g.after_chinese || "（保持原两屏）")}</div>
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
      renderTopAndHero();
      renderStageDiagnostics();
      renderQueueList();
      renderActiveCard();
      $("save-status").textContent = `已自动落盘 · ${new Date().toLocaleTimeString()}`;
      showToast(message || "裁决已写入 review_decisions.json");
    } catch (err) {
      $("save-status").textContent = "保存失败";
      showToast(err.message, true);
    }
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
    postDecision(buildBaseDecisionPayload(card, { status }), `已标记为「${decisionLabels[status]}」`);
  }

  function saveInlineEdit(card, cue, newChinese) {
    const cleaned = String(newChinese || "").trim();
    if (!cleaned) { showToast("中文字幕不能为空", true); return; }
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
    postDecision(buildBaseDecisionPayload(card, { status: nextStatus, inline_edits: edits }), `已保存 ${cue.cue_id} 改字并实时刷新指标`);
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
    postDecision(buildBaseDecisionPayload(card, { status: nextStatus, r11_disposition: disp }), `静音处置已保存 · ${pd.cue_id} → ${pauseActionLabels[action]}`);
  }

  function setupMedia() {
    const media = state.session?.media || {};
    const select = $("media-source-select");
    select.innerHTML = "";
    const options = [];
    // Prefer clean source video first so live edited subtitle overlay has zero double-captioning!
    if (media.has_source_video) options.push({ kind: "source_video", label: "原始视频（推荐）", url: media.source_video_url });
    if (media.has_rendered_video) options.push({ kind: "rendered_video", label: "已烧录成片", url: media.rendered_video_url });
    if (media.has_audio) options.push({ kind: "audio", label: "纯音频", url: media.audio_url });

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
      // Auto-hide web overlay on burned-in video to prevent double subtitles; auto-show on clean source video.
      state.showOverlaySub = chosen.kind !== "rendered_video";
      $("toggle-overlay-sub").checked = state.showOverlaySub;
      if (chosen.kind === "audio") {
        videoEl.pause();
        videoEl.classList.add("hidden");
        placeholder.classList.remove("hidden");
        audioEl.src = chosen.url;
      } else {
        audioEl.pause();
        placeholder.classList.add("hidden");
        videoEl.classList.remove("hidden");
        if (!videoEl.src.endsWith(chosen.url)) videoEl.src = chosen.url;
      }
      syncActiveCueHighlight(getCurrentTimeMs());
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

    $("toggle-overlay-sub").addEventListener("change", (ev) => {
      state.showOverlaySub = ev.target.checked;
      syncActiveCueHighlight(getCurrentTimeMs());
    });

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
      for (const b of document.querySelectorAll("#step-selector .seg-btn")) b.classList.toggle("active", b === btn);
      $("btn-step-back").textContent = `← -${state.stepSeconds}s`;
      $("btn-step-fwd").textContent = `+${state.stepSeconds}s →`;
      $("step-hud").textContent = `方向键 ±${state.stepSeconds}s · Shift ±0.5s`;
      $("shortcut-step-label").textContent = String(state.stepSeconds);
    });

    $("playback-rate").addEventListener("change", (ev) => {
      const rate = Number(ev.target.value);
      videoEl.playbackRate = rate;
      audioEl.playbackRate = rate;
    });

    $("timeline-track").addEventListener("click", (ev) => {
      const rect = ev.currentTarget.getBoundingClientRect();
      const ratio = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
      const targetMs = Math.round(ratio * (state.session?.duration_ms || 0));
      seekToMs(targetMs, { play: false });
      const markers = state.session?.review_queue?.timeline_markers || [];
      let nearest = null, bestDist = Infinity;
      for (const m of markers) {
        const dist = Math.abs(m.start_ms - targetMs);
        if (dist < bestDist) { bestDist = dist; nearest = m; }
      }
      if (nearest && bestDist <= 30_000) selectCard(nearest.card_id, { seek: false });
    });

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
        showToast("当前无未处理致命红线！");
      }
    });

    $("mode-switch").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-mode]");
      if (btn?.dataset.mode === "pre_chunking") {
        window.location.href = "/?mode=pre_chunking";
      }
    });

    $("close-chunking-drilldown-btn").addEventListener("click", () => {
      const toggle = $("toggle-chunking-drilldown-btn");
      toggle.click();
      toggle.focus();
    });
    $("review-r11").addEventListener("click", () => {
      switchQueue("must_review", "R11", true);
      $("workspace").scrollIntoView({ behavior: "smooth" });
    });
    $("review-high-risk").addEventListener("click", () => {
      switchQueue("cat_a", "all", true);
      $("workspace").scrollIntoView({ behavior: "smooth" });
    });

    $("queue-tabs").addEventListener("click", (ev) => {
      const tab = ev.target.closest("[data-queue]");
      if (!tab) return;
      switchQueue(tab.dataset.queue);
    });

    $("queue-filters").addEventListener("click", (ev) => {
      const chip = ev.target.closest("[data-filter]");
      if (!chip) return;
      state.activeFilter = chip.dataset.filter;
      renderFilters();
      renderQueueList();
    });

    $("evidence-tabs").addEventListener("click", (ev) => {
      const tab = ev.target.closest("[data-ev]");
      if (!tab) return;
      state.activeEvidenceTab = tab.dataset.ev;
      const card = getActiveCard();
      if (card) renderEvidenceBody(card);
    });

    $("btn-prev-card").addEventListener("click", () => moveCard(-1));
    $("btn-next-card").addEventListener("click", () => moveCard(1));

    $("tag-buttons").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-status]");
      if (btn) tagActiveCard(btn.dataset.status);
    });

    const saveNote = () => {
      const card = getActiveCard();
      if (card) postDecision(buildBaseDecisionPayload(card, { note: $("decision-note").value }), "审片备注已保存");
    };
    $("save-note-btn").addEventListener("click", saveNote);
    $("decision-note").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); saveNote(); }
    });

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

    $("toggle-deck-btn").addEventListener("click", () => {
      const deck = $("overview-deck");
      const hidden = deck.classList.toggle("hidden");
      $("toggle-deck-btn").setAttribute("aria-expanded", String(!hidden));
      $("toggle-deck-btn").textContent = hidden ? "展开质量总览" : "收起质量总览";
    });
    $("baseline-btn").addEventListener("click", () => $("baseline-drawer").classList.toggle("hidden"));
    $("close-baseline-btn").addEventListener("click", () => $("baseline-drawer").classList.add("hidden"));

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
        renderTopAndHero();
        showToast("已签字放行，可以发布");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("apply-rerun-btn").addEventListener("click", async () => {
      try {
        showToast("正在应用修订并重新质检…");
        const res = await fetch(`/api/apply-and-rerun?mode=${encodeURIComponent(state.mode)}`, { method: "POST" });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || "应用修订失败");
        state.session = data;
        renderAll();
        showToast("已应用修订、重新导出并完成质检");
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

    // Global Keyboard Handler (non-input mode)
    document.addEventListener("keydown", (ev) => {
      const tag = (ev.target?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select" || ev.target?.isContentEditable) return;
      if (ev.key === "ArrowLeft") { ev.preventDefault(); stepPlayback(ev.shiftKey ? -0.5 : -state.stepSeconds); }
      else if (ev.key === "ArrowRight") { ev.preventDefault(); stepPlayback(ev.shiftKey ? 0.5 : state.stepSeconds); }
      else if (ev.key === " ") { ev.preventDefault(); togglePlayPause(); }
      else if (ev.key === "[") { ev.preventDefault(); jumpAdjacentCue(-1); }
      else if (ev.key === "]") { ev.preventDefault(); jumpAdjacentCue(1); }
      else if (ev.key === ",") { ev.preventDefault(); stepFrame(-1); }
      else if (ev.key === ".") { ev.preventDefault(); stepFrame(1); }
      else if (ev.key === "1") { ev.preventDefault(); tagActiveCard("pass"); }
      else if (ev.key === "2") { ev.preventDefault(); tagActiveCard("s0"); }
      else if (ev.key === "3") { ev.preventDefault(); tagActiveCard("s1"); }
      else if (ev.key === "4") { ev.preventDefault(); tagActiveCard("s2"); }
      else if (ev.key === "w" || ev.key === "W") { ev.preventDefault(); tagActiveCard("waive"); }
      else if (ev.key === "j" || ev.key === "J") { ev.preventDefault(); moveCard(1); }
      else if (ev.key === "k" || ev.key === "K") { ev.preventDefault(); moveCard(-1); }
    });
  }

  function renderAll() {
    renderTopAndHero();
    renderStageDiagnostics();
    renderTimeline();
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
      const res = await fetch(`/api/session?mode=${encodeURIComponent(state.mode)}`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "加载审片会话失败");
      state.session = data;
      renderAll();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  bindEvents();
  loadSession();
})();
