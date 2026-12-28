// Read-only Evidence & Calibration dashboard for /ops/ (P1-4).
// Strictly uses safe DOM creation (document.createElement / textContent) to prevent XSS.

(function () {
  const ecState = {
    activeTab: "facts",
    page: 1,
    pageSize: 50,
    district: "",
    confidenceGrade: "",
    conflictStatus: "",
    admissionType: "",
    q: "",
    filtersMeta: null,
    controller: null,
    initialized: false,
  };

  const radarState = {
    district: "",
    gapType: "",
    priority: "",
    admissionType: "统招",
    q: "",
    controller: null,
    lastData: null,
    loaded: false,
  };

  const releaseState = {
    region: "西安",
    referenceYear: 2026,
    admissionType: "统招",
    includeActiveCMedium: false,
    releaseNote: "",
    rollbackTargetId: "",
    lastPreview: null,
    lastActionBanner: null,
    previewSeq: 0,
    busy: false,
    loaded: false,
  };

  const PRIORITY_ORDER = ["P0", "P1", "P2", "OK"];
  const PRIORITY_LABELS = {
    P0: "P0 · 紧急补采/核实",
    P1: "P1 · 高优补采/核实",
    P2: "P2 · 常规补采冲B",
    OK: "OK · 已达高置信",
  };
  const PRIORITY_CLASS = {
    P0: "ec-prio-p0",
    P1: "ec-prio-p1",
    P2: "ec-prio-p2",
    OK: "ec-prio-ok",
  };
  const GAP_TYPE_ORDER = [
    "no_2026_evidence",
    "conflict_or_outlier",
    "single_source",
    "below_b_threshold",
    "healthy",
  ];
  const GAP_TYPE_LABELS = {
    no_2026_evidence: "无2026证据",
    conflict_or_outlier: "多源冲突/离群",
    single_source: "仅单一来源",
    below_b_threshold: "未达B级样本门槛",
    healthy: "已达高置信",
  };
  const GAP_TYPE_CLASS = {
    no_2026_evidence: "ec-conflict-danger",
    conflict_or_outlier: "ec-conflict-warn",
    single_source: "ec-grade-c",
    below_b_threshold: "ec-conflict-minor",
    healthy: "ec-conflict-ok",
  };

  const GRADE_ORDER = ["A_official", "B_high", "C_medium", "D_low_lead"];
  const GRADE_LABELS = {
    A_official: "官方发布",
    B_high: "多源交叉验证",
    C_medium: "参考区间（存在波动）",
    D_low_lead: "线索待验证",
  };
  const GRADE_SHORT_LABELS = {
    A_official: "A · 官方发布",
    B_high: "B · 多源交叉验证",
    C_medium: "C · 参考区间",
    D_low_lead: "D · 线索待验证",
  };
  const GRADE_CLASS = {
    A_official: "ec-grade-a",
    B_high: "ec-grade-b",
    C_medium: "ec-grade-c",
    D_low_lead: "ec-grade-d",
  };
  const CONFLICT_ORDER = [
    "consistent",
    "minor_spread",
    "bimodal_split",
    "major_conflict",
    "frozen_anomaly",
    "insufficient",
  ];
  const CONFLICT_LABELS = {
    consistent: "多源一致",
    minor_spread: "轻度离散",
    bimodal_split: "双峰分歧",
    major_conflict: "严重冲突",
    frozen_anomaly: "异常冻结",
    insufficient: "样本不足",
  };
  const CONFLICT_CLASS = {
    consistent: "ec-conflict-ok",
    minor_spread: "ec-conflict-minor",
    bimodal_split: "ec-conflict-warn",
    major_conflict: "ec-conflict-danger",
    frozen_anomaly: "ec-conflict-danger",
    insufficient: "ec-conflict-muted",
  };

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [key, val] of Object.entries(attrs)) {
        if (val === null || val === undefined || val === false) continue;
        if (key === "className") {
          node.className = val;
        } else if (key === "dataset" && typeof val === "object") {
          for (const [dk, dv] of Object.entries(val)) {
            if (dv !== null && dv !== undefined) node.dataset[dk] = String(dv);
          }
        } else if (key.startsWith("on") && typeof val === "function") {
          node.addEventListener(key.slice(2).toLowerCase(), val);
        } else if (key === "disabled" || key === "open" || key === "hidden") {
          node[key] = Boolean(val);
        } else {
          node.setAttribute(key, String(val));
        }
      }
    }
    for (const child of children) {
      if (child === null || child === undefined || child === false) continue;
      if (Array.isArray(child)) {
        for (const item of child) {
          if (item === null || item === undefined || item === false) continue;
          node.appendChild(typeof item === "string" || typeof item === "number"
            ? document.createTextNode(String(item))
            : item);
        }
      } else {
        node.appendChild(typeof child === "string" || typeof child === "number"
          ? document.createTextNode(String(child))
          : child);
      }
    }
    return node;
  }

  function safeHttpUrl(rawUrl) {
    if (typeof rawUrl !== "string") return null;
    const trimmed = rawUrl.trim();
    if (!trimmed) return null;
    if (/^https?:\/\//i.test(trimmed)) return trimmed;
    return null;
  }

  function makeBadge(label, extraClass) {
    return el("span", { className: `badge ${extraClass || ""}`.trim() }, label);
  }

  function formatNumber(val, digits) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
    const num = Number(val);
    if (typeof digits === "number") return num.toFixed(digits);
    return String(num);
  }

  function renderKpis(container, kpis, filters) {
    const grid = el("div", { className: "metrics ec-metrics" });

    // Card 1: Raw evidence & school coverage
    const districtText = (kpis.district_coverage || [])
      .map((d) => `${d.district} ${d.school_count} 校`)
      .join(" · ");
    grid.appendChild(
      el(
        "div",
        { className: "metric" },
        el("span", null, "原始多源证据"),
        el("strong", null, String(kpis.raw_evidence_total ?? 0)),
        el(
          "small",
          null,
          `覆盖 ${kpis.covered_school_count ?? 0} 所已校准校` +
            (kpis.raw_covered_school_count && kpis.raw_covered_school_count !== kpis.covered_school_count
              ? `（原始库 ${kpis.raw_covered_school_count} 校）`
              : "")
        )
      )
    );

    // Card 2: Effective calibrated facts
    grid.appendChild(
      el(
        "div",
        { className: "metric" },
        el("span", null, "当前有效校准事实"),
        el("strong", null, String(kpis.active_calibrated_fact_count ?? 0)),
        el("small", null, districtText || "暂未按行政区汇总")
      )
    );

    // Card 3: Outliers & safety anchor interception
    grid.appendChild(
      el(
        "div",
        { className: "metric" },
        el("span", null, "自动剔除离群证据"),
        el("strong", null, String(kpis.outlier_evidence_total ?? 0)),
        el(
          "small",
          null,
          `保底锚点拦截 ${kpis.safety_anchor_intercepted_count ?? 0} 条 · 可用锚点 ${kpis.safety_anchor_eligible_count ?? 0} 条`
        )
      )
    );

    // Card 4: D-grade / ranking exclusion
    const gradeDist = kpis.confidence_grade_distribution || {};
    grid.appendChild(
      el(
        "div",
        { className: "metric" },
        el("span", null, "高置信度（官方 + 多源）"),
        el("strong", null, String((gradeDist.A_official || 0) + (gradeDist.B_high || 0))),
        el(
          "small",
          null,
          `参考区间 ${gradeDist.C_medium || 0} · 线索待验证 ${gradeDist.D_low_lead || 0}（排除排序 ${kpis.ranking_excluded_count ?? 0}）`
        )
      )
    );

    // Distribution strip: Confidence Grades & Conflict Statuses
    const strip = el("div", { className: "ec-dist-strip" });

    const gradeLabelMap = Object.assign(
      {},
      GRADE_LABELS,
      Object.fromEntries(((filters && filters.confidence_grades) || []).map((g) => [g.value, g.label]))
    );
    const conflictLabelMap = Object.assign(
      {},
      CONFLICT_LABELS,
      Object.fromEntries(((filters && filters.conflict_statuses) || []).map((c) => [c.value, c.label]))
    );

    const gradeGroup = el("div", { className: "ec-dist-group" }, el("span", { className: "ec-dist-title" }, "置信度分布"));
    const gradePills = el("div", { className: "ec-pill-row" });
    for (const key of GRADE_ORDER) {
      const count = gradeDist[key] || 0;
      const prefix = key.split("_")[0];
      gradePills.appendChild(
        el(
          "span",
          { className: `ec-pill ${GRADE_CLASS[key] || ""}` },
          `${prefix} · ${gradeLabelMap[key] || GRADE_SHORT_LABELS[key] || key}：${count}`
        )
      );
    }
    gradeGroup.appendChild(gradePills);

    const conflictDist = kpis.conflict_status_distribution || {};
    const conflictGroup = el("div", { className: "ec-dist-group" }, el("span", { className: "ec-dist-title" }, "冲突状态分布"));
    const conflictPills = el("div", { className: "ec-pill-row" });
    for (const key of CONFLICT_ORDER) {
      const count = conflictDist[key] || 0;
      conflictPills.appendChild(
        el(
          "span",
          { className: `ec-pill ${CONFLICT_CLASS[key] || ""}` },
          `${conflictLabelMap[key] || key}：${count}`
        )
      );
    }
    conflictGroup.appendChild(conflictPills);

    strip.append(gradeGroup, conflictGroup);
    container.replaceChildren(grid, strip);
  }

  function populateSelect(select, options, currentValue, defaultLabel) {
    select.replaceChildren();
    select.appendChild(el("option", { value: "" }, defaultLabel));
    for (const opt of options) {
      const value = typeof opt === "string" ? opt : opt.value;
      const label = typeof opt === "string" ? opt : opt.label;
      select.appendChild(el("option", { value }, label));
    }
    select.value = currentValue || "";
  }

  function csvEscapeCell(value) {
    let text = value === null || value === undefined ? "" : String(value);
    // Neutralize spreadsheet formula injection (=, +, -, @, tab, CR) on export.
    if (/^[=+\-@\t\r]/.test(text)) {
      text = `'${text}`;
    }
    if (/[",\r\n]/.test(text)) {
      text = `"${text.replace(/"/g, '""')}"`;
    }
    return text;
  }

  function triggerBlobDownload(filename, mimeType, content) {
    const blob = new Blob([content], { type: mimeType });
    const url = URL.createObjectURL(blob);
    const link = el("a", { href: url, download: filename, hidden: true });
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function buildGapRadarFilename(ext) {
    const stamp = new Date().toISOString().slice(0, 10);
    const distPart = radarState.district ? `-${radarState.district}` : "-all";
    const gapPart = radarState.gapType ? `-${radarState.gapType}` : "";
    return `nextpath-gap-radar-${stamp}${distPart}${gapPart}.${ext}`;
  }

  function exportGapRadarCsv() {
    const data = radarState.lastData;
    const items = (data && data.items) || [];
    if (!items.length) {
      notice("当前筛选条件下暂无可导出的缺口清单", true);
      return;
    }
    const headers = [
      "补采优先级",
      "优先级分值",
      "学校代码",
      "学校名称",
      "校区",
      "行政区",
      "计划归属区",
      "批次",
      "年度",
      "录取路径",
      "置信度等级",
      "冲突状态",
      "当前安全区间",
      "原始帖数",
      "有效独立样本N_eff",
      "独立平台数",
      "独立簇数",
      "有效L2簇数",
      "离群剔除数",
      "距B级直通缺L2数",
      "距B级缺平台数",
      "主要缺口类型",
      "全部缺口标签",
      "已有渠道",
      "建议补采渠道",
      "下一步建议补采动作",
    ];
    const rows = [headers.map(csvEscapeCell).join(",")];
    for (const item of items) {
      const cols = [
        item.priority_level || "",
        item.priority_score ?? "",
        item.school_code || "",
        item.school_name || "",
        item.campus || "",
        item.district || "",
        item.plan_district || "",
        item.batch || "",
        item.reference_year ?? "",
        item.admission_type || "",
        item.confidence_label || item.confidence_grade || "",
        item.conflict_status_label || item.conflict_status || "",
        item.display_score_text || "已隐藏待验证",
        item.raw_post_count ?? 0,
        item.effective_independent_samples ?? 0,
        item.independent_platform_count ?? 0,
        item.independent_cluster_count ?? 0,
        item.inlier_l2_clusters ?? 0,
        item.outlier_evidence_count ?? 0,
        item.l2_needed_for_b_high ?? 0,
        item.platforms_needed_for_b_high ?? 0,
        item.primary_gap_label || item.primary_gap_type || "",
        (item.gap_type_labels || []).join(" / "),
        (item.existing_platform_labels || []).join(" / "),
        (item.missing_channels || []).join(" / "),
        item.recommended_action_summary || "",
      ];
      rows.push(cols.map(csvEscapeCell).join(","));
    }
    const csvContent = "\uFEFF" + rows.join("\r\n");
    triggerBlobDownload(buildGapRadarFilename("csv"), "text/csv;charset=utf-8", csvContent);
    notice(`已导出 ${items.length} 所学校的 CSV 缺口清单`);
  }

  function exportGapRadarJson() {
    const data = radarState.lastData;
    const items = (data && data.items) || [];
    if (!items.length) {
      notice("当前筛选条件下暂无可导出的缺口清单", true);
      return;
    }
    const payload = {
      exported_at: new Date().toISOString(),
      applied_filters: {
        district: radarState.district || null,
        gap_type: radarState.gapType || null,
        priority: radarState.priority || null,
        admission_type: radarState.admissionType || "统招",
        q: radarState.q || null,
      },
      summary: data.summary || {},
      districts: data.districts || [],
      total: items.length,
      items,
    };
    triggerBlobDownload(
      buildGapRadarFilename("json"),
      "application/json;charset=utf-8",
      JSON.stringify(payload, null, 2)
    );
    notice(`已导出 ${items.length} 所学校的 JSON 缺口清单`);
  }

  const socialImportState = {
    platform: "xiaohongshu",
    authorType: "parent_student",
    hasPrimaryArtifact: true,
    mode: "rule",
    splitMode: "line",
    sourceUrl: "",
    rawText: "",
    uploadedItems: [],
    uploadedFileName: "",
    lastPayload: null,
    lastPreview: null,
    lastCommit: null,
    busy: false,
  };

  const SOCIAL_PLATFORM_OPTIONS = [
    { value: "xiaohongshu", label: "小红书" },
    { value: "wechat_mp", label: "微信公众号" },
    { value: "douyin", label: "抖音评论区" },
    { value: "weibo", label: "微博" },
    { value: "web_public", label: "公开网页" },
    { value: "zhihu", label: "知乎" },
    { value: "baijiahao", label: "百家号" },
    { value: "platform_ai_assistant", label: "平台 AI 检索（需附原帖 URL）" },
  ];

  const SOCIAL_PLATFORM_LABELS = Object.fromEntries(
    SOCIAL_PLATFORM_OPTIONS.map((opt) => [opt.value, opt.label])
  );

  const BOOKMARKLET_MAX_TEXT_CHARS = 1500;
  const BOOKMARKLET_MAX_URL_LENGTH = 14500;
  const BOOKMARKLET_MAX_TITLE_CHARS = 160;
  const BOOKMARKLET_MAX_RECEIVER_TEXT_CHARS = 20000;
  const BOOKMARKLET_MAX_SOURCE_URL_CHARS = 1024;
  const BOOKMARKLET_ALLOWED_PLATFORMS = new Set(SOCIAL_PLATFORM_OPTIONS.map((opt) => opt.value));

  function resolveBookmarkletOpsBase(originInput) {
    let raw = originInput;
    if (!raw && typeof window !== "undefined" && window.location && window.location.origin) {
      raw = window.location.origin;
    }
    const safe = safeHttpUrl(typeof raw === "string" ? raw : "");
    if (!safe) return null;
    try {
      const parsed = new URL(safe);
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return null;
      return `${parsed.origin}/ops/`;
    } catch (_) {
      return null;
    }
  }

  function inferPlatformFromHost(hostOrUrl) {
    let host = "";
    if (typeof hostOrUrl === "string") {
      const trimmed = hostOrUrl.trim().toLowerCase();
      if (/^https?:\/\//.test(trimmed)) {
        try {
          host = new URL(trimmed).hostname.toLowerCase();
        } catch (_) {
          host = "";
        }
      } else {
        host = trimmed.replace(/:\d+$/, "");
      }
    }
    if (!host) return "web_public";
    const matchDomain = (domain) => host === domain || host.endsWith(`.${domain}`);
    if (matchDomain("xiaohongshu.com") || matchDomain("xhslink.com")) return "xiaohongshu";
    if (matchDomain("weixin.qq.com")) return "wechat_mp";
    if (matchDomain("douyin.com") || matchDomain("iesdouyin.com")) return "douyin";
    if (matchDomain("weibo.com") || matchDomain("weibo.cn")) return "weibo";
    return "web_public";
  }

  function buildBookmarkletCode(originInput) {
    const opsBase = resolveBookmarkletOpsBase(originInput);
    if (!opsBase) return "";
    const baseLiteral = JSON.stringify(opsBase);
    const code =
      "(function(){" +
      "var base=" + baseLiteral + ";" +
      "var maxChars=" + BOOKMARKLET_MAX_TEXT_CHARS + ";" +
      "var maxUrl=" + BOOKMARKLET_MAX_URL_LENGTH + ";" +
      "var maxTitle=" + BOOKMARKLET_MAX_TITLE_CHARS + ";" +
      "function sl(s,n){if(n<=0)return '';var r=s.slice(0,n);var c=r.charCodeAt(r.length-1);if(c>=55296&&c<=56319)r=r.slice(0,-1);return r;}" +
      "var u=sl(String(location.href||'')," + BOOKMARKLET_MAX_SOURCE_URL_CHARS + ");" +
      "var h=String(location.hostname||'').toLowerCase();" +
      "function md(d){return h===d||h.slice(-(d.length+1))==='.'+d;}" +
      "var p=md('xiaohongshu.com')||md('xhslink.com')?'xiaohongshu'" +
      ":md('weixin.qq.com')?'wechat_mp'" +
      ":md('douyin.com')||md('iesdouyin.com')?'douyin'" +
      ":md('weibo.com')||md('weibo.cn')?'weibo':'web_public';" +
      "var title=sl(String(document.title||'').replace(/\\s+/g,' ').trim(),maxTitle);" +
      "var sel='';" +
      "try{sel=window.getSelection?String(window.getSelection()||'').trim():'';}catch(e){}" +
      "var raw=sel;" +
      "if(!raw){" +
      "var root=document.querySelector('#js_content,.note-content,article,main,[role=\"main\"]');" +
      "raw=root?String(root.innerText||root.textContent||'').trim():'';" +
      "if(!raw&&document.body)raw=String(document.body.innerText||document.body.textContent||'');" +
      "}" +
      "raw=raw.replace(/\\r\\n?/g,'\\n').replace(/[ \\t\\f\\v]+/g,' ').replace(/\\n{3,}/g,'\\n\\n').trim();" +
      "if(!raw&&title)raw=title;" +
      "var trunc=false;" +
      "if(raw.length>maxChars){raw=sl(raw,maxChars);trunc=true;}" +
      "function mk(txt,tr){" +
      "var q='import_url='+encodeURIComponent(u)+'&import_platform='+encodeURIComponent(p)+'&import_text='+encodeURIComponent(txt);" +
      "if(title)q+='&import_title='+encodeURIComponent(title);" +
      "if(tr)q+='&import_truncated=1';" +
      "return base+'#evidence-calibration?'+q;" +
      "}" +
      "var target=mk(raw,trunc);" +
      "if(target.length>maxUrl){" +
      "trunc=true;" +
      "var lo=0,hi=raw.length;" +
      "while(lo<hi){var mid=(lo+hi+1)>>1;if(mk(sl(raw,mid),true).length<=maxUrl)lo=mid;else hi=mid-1;}" +
      "raw=sl(raw,lo);" +
      "target=mk(raw,true);" +
      "}" +
      "var win=window.open(target,'_blank');" +
      "if(!win&&typeof alert==='function'){alert('浏览器拦截了新窗口，请允许当前站点弹出窗口后重试。');}" +
      "})();";
    return "javascript:" + code;
  }

  function parseBookmarkletImportParams(locInput) {
    const loc = locInput || (typeof window !== "undefined" ? window.location : null);
    if (!loc) return null;
    const hash = typeof loc.hash === "string" ? loc.hash : "";
    const search = typeof loc.search === "string" ? loc.search : "";
    let queryString = "";
    let fromEvidenceHash = false;

    if (hash.startsWith("#evidence-calibration?")) {
      queryString = hash.slice("#evidence-calibration?".length);
      fromEvidenceHash = true;
    } else if (search) {
      const spCheck = new URLSearchParams(search);
      if (spCheck.has("import_url") || spCheck.has("import_platform") || spCheck.has("import_text")) {
        queryString = search.startsWith("?") ? search.slice(1) : search;
      }
    }

    if (!queryString) return null;
    const params = new URLSearchParams(queryString);
    const hasAnyKey =
      params.has("import_url") ||
      params.has("import_platform") ||
      params.has("import_text") ||
      params.has("import_title");
    if (!hasAnyKey) return null;

    const rawUrl = (params.get("import_url") || "").trim();
    const validatedUrl = safeHttpUrl(rawUrl);
    const sourceUrl = validatedUrl ? validatedUrl.slice(0, BOOKMARKLET_MAX_SOURCE_URL_CHARS) : "";
    const rejectedUnsafeUrl = Boolean(rawUrl && !validatedUrl);

    const rawPlatform = (params.get("import_platform") || "").trim();
    const platform = BOOKMARKLET_ALLOWED_PLATFORMS.has(rawPlatform)
      ? rawPlatform
      : sourceUrl
        ? inferPlatformFromHost(sourceUrl)
        : "web_public";

    const rawTitle = (params.get("import_title") || "").trim().slice(0, BOOKMARKLET_MAX_TITLE_CHARS);
    let rawText = String(params.get("import_text") || "");
    let wasLengthCapped = false;
    if (rawText.length > BOOKMARKLET_MAX_RECEIVER_TEXT_CHARS) {
      rawText = rawText.slice(0, BOOKMARKLET_MAX_RECEIVER_TEXT_CHARS);
      wasLengthCapped = true;
    }
    if (!rawText.trim() && rawTitle) {
      rawText = rawTitle;
    }

    const truncParam = (params.get("import_truncated") || "").trim().toLowerCase();
    const truncated = truncParam === "1" || truncParam === "true" || wasLengthCapped;

    return {
      hasImportParams: true,
      fromEvidenceHash,
      sourceUrl,
      rejectedUnsafeUrl,
      platform,
      rawText,
      title: rawTitle,
      truncated,
    };
  }

  function clearBookmarkletUrlParams(winObj) {
    const targetWin = winObj || (typeof window !== "undefined" ? window : null);
    if (!targetWin || !targetWin.history || typeof targetWin.history.replaceState !== "function") return;
    try {
      const loc = targetWin.location || {};
      const pathname = loc.pathname || "/ops/";
      let nextSearch = "";
      if (loc.search) {
        const sp = new URLSearchParams(loc.search);
        for (const key of ["import_url", "import_platform", "import_text", "import_title", "import_truncated"]) {
          sp.delete(key);
        }
        const qs = sp.toString();
        nextSearch = qs ? `?${qs}` : "";
      }
      const nextHash = loc.hash && !loc.hash.startsWith("#evidence-calibration") ? loc.hash : "";
      targetWin.history.replaceState(null, "", `${pathname}${nextSearch}${nextHash}`);
    } catch (_) {
      // Ignore replaceState failures in restricted environments.
    }
  }

  const SOCIAL_AUTHOR_OPTIONS = [
    { value: "parent_student", label: "家长 / 考生（一手）" },
    { value: "media_vertical", label: "升学垂直媒体 / 博主" },
    { value: "unknown", label: "未知来源" },
    { value: "official", label: "官方发布" },
    { value: "agency_suspected", label: "疑似机构 / 营销号" },
  ];

  const SOCIAL_MODE_OPTIONS = [
    { value: "rule", label: "规则确定性抽提（离线快速）" },
    { value: "llm", label: "大模型结构化抽提（未配 Key 自动回退规则）" },
  ];

  const SOCIAL_SPLIT_OPTIONS = [
    { value: "line", label: "按换行拆分（每行 1 条帖文/评论）" },
    { value: "separator", label: "按 --- 或空行拆分（适合长帖文）" },
    { value: "single", label: "整段作为单条帖文（支持一帖多拆）" },
  ];

  const CANDIDATE_STATUS_LABELS = {
    valid: "有效证据",
    downgraded_l4: "AI无原帖→L4隔离",
    downgraded_marketing: "营销引流→压权",
  };

  const CANDIDATE_STATUS_CLASS = {
    valid: "ec-conflict-ok",
    downgraded_l4: "ec-grade-d",
    downgraded_marketing: "ec-conflict-warn",
  };

  const REJECT_REASON_LABELS = {
    rejected_incomplete: "口径残缺拒收",
    cross_region_school_rejected: "跨省/非西安拦截",
    ambiguous_school_rejected: "歧义校名拦截",
    unresolved_school: "未匹配116校",
    rejected_hallucinated_school: "学校幻觉拦截",
    hallucination_ungrounded: "防幻觉校验拦截",
    invalid_llm_output: "LLM输出异常",
  };

  const STANDARD_CSV_HEADER_HINT = "platform,source_url,author_name,publish_time,has_primary_artifact,raw_text";
  const RECOGNIZED_CSV_TEXT_KEYS = ["raw_text", "content_text", "text", "content", "body", "post_text"];

  // RFC-4180 state-machine CSV parser supporting multiline quoted fields.
  function parseCsvRecords(text) {
    const rows = [];
    let row = [];
    let field = "";
    let inQuotes = false;
    for (let i = 0; i < text.length; i += 1) {
      const ch = text[i];
      if (inQuotes) {
        if (ch === '"' && text[i + 1] === '"') {
          field += '"';
          i += 1;
        } else if (ch === '"') {
          inQuotes = false;
        } else {
          field += ch;
        }
      } else if (ch === '"') {
        inQuotes = true;
      } else if (ch === ",") {
        row.push(field.trim());
        field = "";
      } else if (ch === "\r" || ch === "\n") {
        if (ch === "\r" && text[i + 1] === "\n") i += 1;
        row.push(field.trim());
        if (row.some((cell) => cell.length > 0)) {
          rows.push(row);
        }
        row = [];
        field = "";
      } else {
        field += ch;
      }
    }
    row.push(field.trim());
    if (row.some((cell) => cell.length > 0)) {
      rows.push(row);
    }
    return rows;
  }

  function coerceBoolFlag(raw, fallback) {
    if (raw === undefined || raw === null || raw === "") return fallback;
    if (typeof raw === "boolean") return raw;
    const lowered = String(raw).trim().toLowerCase();
    if (["1", "true", "yes", "y", "是", "有"].includes(lowered)) return true;
    if (["0", "false", "no", "n", "否", "无"].includes(lowered)) return false;
    return fallback;
  }

  function firstNonEmptyCell(row, keys) {
    for (const key of keys) {
      const val = row[key];
      if (val !== undefined && val !== null && String(val).trim().length > 0) {
        return String(val).trim();
      }
    }
    return "";
  }

  function normalizeUploadedRow(row, defaults) {
    const content = firstNonEmptyCell(row, RECOGNIZED_CSV_TEXT_KEYS);
    if (!content) return null;
    const platform =
      firstNonEmptyCell(row, ["platform", "source_platform"]) || defaults.platform || "xiaohongshu";
    let retrieval = String(row.retrieval_channel || "").trim();
    if (!retrieval) {
      retrieval = platform === "platform_ai_assistant" ? "platform_ai_search" : "direct_post";
    }
    const sourceUrl = firstNonEmptyCell(row, ["source_url", "url", "original_post_url"]) || null;
    const authorHandle = firstNonEmptyCell(row, ["author_name", "author_handle"]);
    const item = {
      source_platform: platform,
      source_url: sourceUrl,
      author_type: String(row.author_type || defaults.authorType || "unknown").trim(),
      has_primary_artifact: coerceBoolFlag(row.has_primary_artifact, Boolean(defaults.hasPrimaryArtifact)),
      retrieval_channel: retrieval,
      content_text: content,
    };
    if (row.post_id && String(row.post_id).trim()) item.post_id = String(row.post_id).trim();
    if (authorHandle) item.author_handle = authorHandle;
    if (row.ai_assistant_name && String(row.ai_assistant_name).trim()) {
      item.ai_assistant_name = String(row.ai_assistant_name).trim();
    }
    if (row.publish_time && String(row.publish_time).trim()) {
      item.publish_time = String(row.publish_time).trim();
    }
    if (row.origin_cluster_key && String(row.origin_cluster_key).trim()) {
      item.origin_cluster_key = String(row.origin_cluster_key).trim();
    }
    if (row.is_ai_summary_without_source !== undefined) {
      item.is_ai_summary_without_source = coerceBoolFlag(row.is_ai_summary_without_source, false);
    }
    return item;
  }

  function parseSocialUploadText(fileName, fileText, defaults) {
    const lower = (fileName || "").toLowerCase();
    const cleaned = String(fileText || "").replace(/^\uFEFF/, "").trim();
    if (!cleaned) {
      throw new Error("上传的文件为空，请检查文件内容后重试");
    }
    const rawRows = [];

    if (lower.endsWith(".jsonl") || lower.endsWith(".ndjson")) {
      const lines = cleaned.split(/\r?\n/);
      for (let idx = 0; idx < lines.length; idx += 1) {
        const line = lines[idx].trim();
        if (!line) continue;
        const parsed = JSON.parse(line);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
          throw new Error(`JSONL 第 ${idx + 1} 行必须是 JSON 对象`);
        }
        rawRows.push(parsed);
      }
    } else if (lower.endsWith(".json")) {
      const parsed = JSON.parse(cleaned);
      if (Array.isArray(parsed)) {
        rawRows.push(...parsed);
      } else if (parsed && Array.isArray(parsed.items)) {
        rawRows.push(...parsed.items);
      } else {
        throw new Error("JSON 文件需为对象数组或包含 items 数组的对象");
      }
    } else if (lower.endsWith(".csv")) {
      const records = parseCsvRecords(cleaned);
      if (records.length < 2) {
        throw new Error(`CSV 文件至少需要表头行和 1 条数据行（标准表头：${STANDARD_CSV_HEADER_HINT}）`);
      }
      const headers = records[0].map((h) => h.trim());
      if (!headers.some((h) => RECOGNIZED_CSV_TEXT_KEYS.includes(h))) {
        throw new Error(
          `CSV 表头缺少正文必填列（检测到：${headers.join(", ") || "空"}）。` +
            `请包含 raw_text（或 content_text），运营采编标准表头：${STANDARD_CSV_HEADER_HINT}`
        );
      }
      for (let i = 1; i < records.length; i += 1) {
        const vals = records[i];
        const obj = {};
        for (let c = 0; c < headers.length; c += 1) {
          if (headers[c]) obj[headers[c]] = vals[c] ?? "";
        }
        rawRows.push(obj);
      }
    } else {
      throw new Error("仅支持上传 .csv、.jsonl 或 .json 文件");
    }

    const items = [];
    for (const row of rawRows) {
      const normalized = normalizeUploadedRow(row, defaults);
      if (normalized) items.push(normalized);
    }
    if (!items.length) {
      throw new Error(
        `文件已读取但有效记录为 0 条，请确认正文列 raw_text（或 content_text）非空（标准 CSV 表头：${STANDARD_CSV_HEADER_HINT}）`
      );
    }
    if (items.length > 500) {
      throw new Error(`单次导入最多支持 500 条记录（当前文件包含 ${items.length} 条），请分批导入`);
    }
    return items;
  }

  function buildSocialItemsFromForm() {
    const items = [];
    const platform = socialImportState.platform || "xiaohongshu";
    const retrievalChannel = platform === "platform_ai_assistant" ? "platform_ai_search" : "direct_post";
    const sourceUrl = (socialImportState.sourceUrl || "").trim() || null;

    if (socialImportState.uploadedItems.length) {
      for (const row of socialImportState.uploadedItems) {
        items.push(row);
      }
    }

    const rawText = (socialImportState.rawText || "").trim();
    if (rawText) {
      let chunks = [];
      if (socialImportState.splitMode === "single") {
        chunks = [rawText];
      } else if (socialImportState.splitMode === "separator") {
        chunks = rawText
          .split(/\r?\n\s*---+\s*\r?\n|\r?\n\s*\r?\n/)
          .map((s) => s.trim())
          .filter(Boolean);
      } else {
        chunks = rawText
          .split(/\r?\n/)
          .map((s) => s.trim())
          .filter(Boolean);
      }
      for (const chunk of chunks) {
        items.push({
          source_platform: platform,
          source_url: sourceUrl,
          author_type: socialImportState.authorType || "unknown",
          has_primary_artifact: Boolean(socialImportState.hasPrimaryArtifact),
          retrieval_channel: retrievalChannel,
          content_text: chunk,
        });
      }
    }
    return items;
  }

  async function ensureCsrfToken() {
    if (typeof state !== "undefined" && state.csrfToken) return state.csrfToken;
    const me = await api("auth/me", { cache: "no-store" });
    if (typeof state !== "undefined") state.csrfToken = me.csrf_token || "";
    return me.csrf_token || "";
  }

  function renderSocialPreviewResult(host, report) {
    const st = report.stats || {};
    const candidates = report.candidates || [];
    const rejected = report.rejected_items || [];
    const affected = report.affected_schools || [];

    const container = el("div", { className: "ec-import-section" });

    // Summary metrics
    const metrics = el(
      "div",
      { className: "metrics ec-metrics" },
      el(
        "div",
        { className: "metric" },
        el("span", null, "试跑输入 / 抽提候选"),
        el("strong", null, `${st.input_post_count ?? 0} → ${st.extracted_candidate_count ?? 0}`),
        el(
          "small",
          null,
          `模式：${report.mode_used === "llm" ? "大模型" : "规则"}` +
            (report.fallback_reason ? "（未配 Key 已自动回退规则）" : "")
        )
      ),
      el(
        "div",
        { className: "metric" },
        el("span", null, "预计新增入库"),
        el("strong", null, String(st.new_candidate_count ?? 0)),
        el("small", null, `有效 ${st.valid_candidate_count ?? 0} · 重复将跳过 ${st.duplicate_candidate_count ?? 0}`)
      ),
      el(
        "div",
        { className: "metric" },
        el("span", null, "降级隔离统计"),
        el("strong", null, String((st.ai_summary_without_source_l4_count || 0) + (st.marketing_downweighted_count || 0))),
        el(
          "small",
          null,
          `无原帖AI→L4：${st.ai_summary_without_source_l4_count ?? 0} · 营销压权：${st.marketing_downweighted_count ?? 0}`
        )
      ),
      el(
        "div",
        { className: "metric" },
        el("span", null, "拦截拒收统计"),
        el("strong", null, String(rejected.length)),
        el(
          "small",
          null,
          `残缺 ${st.rejected_incomplete_count ?? 0} · 跨省 ${st.rejected_cross_region_count ?? 0} · 歧义/幻觉 ${(st.rejected_ambiguous_count || 0) + (st.rejected_hallucination_count || 0)}`
        )
      )
    );
    container.appendChild(metrics);

    // Affected schools preview
    if (affected.length) {
      const affSection = el("section", { className: "panel ec-import-section" });
      affSection.appendChild(
        el(
          "div",
          { className: "panel-head" },
          el("h3", null, `预计受影响学校（${affected.length} 个口径）`),
          el("span", { className: "muted" }, "确认入库后将自动对以下学校重跑 5 步交叉验证")
        )
      );
      const thead = el(
        "tr",
        null,
        ["学校 / 行政区", "年度与口径", "当前置信度", "本次新增 / 重复", "当前保底状态"].map((h) =>
          el("th", { scope: "col" }, h)
        )
      );
      const tbody = el("tbody");
      for (const sc of affected) {
        const curGrade = sc.current_confidence_grade;
        tbody.appendChild(
          el(
            "tr",
            null,
            el(
              "td",
              null,
              el("strong", null, sc.school_name),
              el("div", { className: "muted" }, [sc.school_code, sc.campus, sc.district].filter(Boolean).join(" · "))
            ),
            el("td", null, `${sc.reference_year}年 · ${sc.admission_type} · ${sc.metric_type}`),
            el(
              "td",
              null,
              curGrade
                ? makeBadge(sc.current_confidence_label || GRADE_LABELS[curGrade] || curGrade, GRADE_CLASS[curGrade])
                : makeBadge("尚无校准记录", "ec-grade-d")
            ),
            el(
              "td",
              null,
              el("strong", null, `新增 ${sc.new_candidate_count} 条`),
              el("div", { className: "muted" }, `有效 ${sc.effective_new_candidate_count} · 重复 ${sc.duplicate_candidate_count}`)
            ),
            el(
              "td",
              null,
              el(
                "span",
                { className: sc.current_safety_anchor_eligible ? "ec-anchor-ok" : "ec-anchor-blocked" },
                sc.current_safety_anchor_eligible ? "已可作保底锚点" : "暂不可作保底锚点"
              )
            )
          )
        );
      }
      affSection.appendChild(
        el(
          "div",
          { className: "school-table-scroll ec-table-top" },
          el("table", { className: "school-table workspace-table ec-table" }, el("thead", null, thead), tbody)
        )
      );
      container.appendChild(affSection);
    }

    // Extracted candidates table
    const candSection = el("section", { className: "panel ec-import-section" });
    candSection.appendChild(
      el(
        "div",
        { className: "panel-head" },
        el("h3", null, `结构化抽提候选明细（${candidates.length} 条）`),
        el("span", { className: "muted" }, "严格只读试跑，尚未写入数据库")
      )
    );
    if (!candidates.length) {
      candSection.appendChild(el("p", { className: "muted" }, "本次试跑未抽提到可入库候选记录，请检查下方拦截拒收详情。"));
    } else {
      const cHead = el(
        "tr",
        null,
        ["状态", "标准学校（原文）", "年度 / 路径 / 指标", "抽取数值", "平台 / 层级 / 风险", "同源聚类键 / 引文"].map((h) =>
          el("th", { scope: "col" }, h)
        )
      );
      const cBody = el("tbody");
      for (const c of candidates) {
        const valText =
          c.numeric_min !== null && c.numeric_min !== undefined
            ? c.numeric_max !== null && c.numeric_max !== undefined && c.numeric_max !== c.numeric_min
              ? `${c.numeric_min}–${c.numeric_max}`
              : String(c.numeric_min)
            : c.reported_rank
              ? `第 ${c.reported_rank} 名`
              : "—";
        const rowClass =
          c.status === "downgraded_l4"
            ? "ec-row-l4"
            : c.status === "downgraded_marketing"
              ? "ec-row-downgraded"
              : "";
        cBody.appendChild(
          el(
            "tr",
            { className: rowClass },
            el(
              "td",
              null,
              makeBadge(CANDIDATE_STATUS_LABELS[c.status] || c.status, CANDIDATE_STATUS_CLASS[c.status] || ""),
              c.already_exists ? el("div", { className: "ec-subnote" }, "库内已存在（将幂等跳过）") : null,
              c.status_reason ? el("div", { className: "ec-subnote" }, c.status_reason) : null
            ),
            el(
              "td",
              null,
              el("strong", null, c.school_name),
              el("div", { className: "muted" }, `${c.school_code || ""} · 原文「${c.school_name_raw}」`)
            ),
            el("td", null, `${c.reference_year}年 · ${c.admission_type} · ${c.metric_type}`),
            el(
              "td",
              null,
              el("strong", null, valText),
              c.reported_rank && c.metric_type !== "cutoff_rank"
                ? el("div", { className: "muted" }, `位次 ${c.reported_rank}`)
                : null
            ),
            el(
              "td",
              null,
              el("div", null, `${c.source_platform_label || c.source_platform} · ${c.source_tier}`),
              el(
                "div",
                { className: c.marketing_risk_score >= 0.8 ? "ec-subnote ec-danger-text" : "ec-subnote" },
                `营销风险 ${formatNumber(c.marketing_risk_score, 2)}` +
                  (c.has_primary_artifact ? " · 含原图" : "")
              )
            ),
            el(
              "td",
              null,
              el("div", { className: "mono" }, c.origin_cluster_key || "—"),
              c.quote ? el("div", { className: "ec-subnote" }, c.quote) : null
            )
          )
        );
      }
      candSection.appendChild(
        el(
          "div",
          { className: "school-table-scroll ec-table-top" },
          el("table", { className: "school-table workspace-table ec-table" }, el("thead", null, cHead), cBody)
        )
      );
    }
    container.appendChild(candSection);

    // Rejected items table
    if (rejected.length) {
      const rejSection = el("section", { className: "panel ec-import-section" });
      rejSection.appendChild(
        el(
          "div",
          { className: "panel-head" },
          el("h3", null, `自动拦截 / 拒收明细（${rejected.length} 条）`),
          makeBadge("不会入库", "ec-outlier-badge")
        )
      );
      const rHead = el(
        "tr",
        null,
        ["拦截原因", "原文校名", "详细说明", "原文摘录"].map((h) => el("th", { scope: "col" }, h))
      );
      const rBody = el("tbody");
      for (const r of rejected) {
        rBody.appendChild(
          el(
            "tr",
            { className: "ec-row-outlier" },
            el("td", null, makeBadge(REJECT_REASON_LABELS[r.reason_code] || r.reason_code, "ec-outlier-badge")),
            el("td", null, r.school_name_raw || "—"),
            el("td", null, r.reason_detail || "—"),
            el("td", null, el("span", { className: "muted" }, r.excerpt || "—"))
          )
        );
      }
      rejSection.appendChild(
        el(
          "div",
          { className: "school-table-scroll ec-table-top" },
          el("table", { className: "school-table workspace-table ec-table" }, el("thead", null, rHead), rBody)
        )
      );
      container.appendChild(rejSection);
    }

    host.replaceChildren(container);
  }

  function renderSocialCommitResult(host, report) {
    const interception = report.interception_stats || {};
    const diffs = report.school_comparisons || [];
    const promoted = report.promoted_to_b_high_schools || [];
    const redAlerts = report.red_alert_schools || [];

    const container = el("div", { className: "ec-import-section" });

    // Highlight Banner 1: Promoted to B_high schools!
    if (promoted.length) {
      const promoBanner = el(
        "div",
        { className: "ec-promo-banner", role: "status" },
        el("strong", null, `晋升喜报：${promoted.length} 所学校成功晋升至 B 级高置信（多源交叉验证）`),
        el(
          "div",
          { className: "ec-pill-row" },
          promoted.map((p) =>
            el(
              "span",
              { className: "ec-pill ec-grade-b" },
              `${p.school_name}（${p.admission_type}）：${p.before_confidence_grade || "无"} → B_high` +
                (p.after_safety_anchor_eligible ? " · 已解锁保底锚点" : "")
            )
          )
        )
      );
      container.appendChild(promoBanner);
    }

    // Highlight Banner 2: Red-alert schools (frozen_anomaly / major_conflict)
    if (redAlerts.length) {
      const alertBanner = el(
        "div",
        { className: "ec-red-alert-banner", role: "alert" },
        el("strong", null, `红灯熔断预警：${redAlerts.length} 所学校触发严重冲突或异常冻结`),
        el(
          "div",
          { className: "ec-pill-row" },
          redAlerts.map((a) =>
            el(
              "span",
              { className: "ec-pill ec-conflict-danger" },
              `${a.school_name}（${a.admission_type}）：${a.after_conflict_status_label || a.after_conflict_status}`
            )
          )
        )
      );
      container.appendChild(alertBanner);
    }

    // Summary KPIs
    const metrics = el(
      "div",
      { className: "metrics ec-metrics" },
      el(
        "div",
        { className: "metric" },
        el("span", null, "原始输入 / 成功入库有效证据"),
        el("strong", null, `${report.input_post_count ?? 0} → ${report.inserted_valid_count ?? 0}`),
        el("small", null, `总落库 ${report.inserted_total_count ?? 0} 条 · 重复幂等跳过 ${report.duplicate_skipped_count ?? 0} 条`)
      ),
      el(
        "div",
        { className: "metric" },
        el("span", null, "晋升至 B 级高置信"),
        el("strong", null, String(promoted.length)),
        el(
          "small",
          null,
          `解锁保底锚点 ${promoted.filter((p) => p.after_safety_anchor_eligible).length} 校`
        )
      ),
      el(
        "div",
        { className: "metric" },
        el("span", null, "冲突 / 熔断红灯校"),
        el("strong", null, String(redAlerts.length)),
        el("small", null, `重算后自动剔除离群 ${interception.outlier_excluded_after_recalc ?? 0} 条`)
      ),
      el(
        "div",
        { className: "metric" },
        el("span", null, "拦截与降级统计"),
        el(
          "strong",
          null,
          String(
            (interception.ai_summary_without_source_l4 || 0) +
              (interception.marketing_downweighted || 0) +
              (interception.rejected_incomplete || 0) +
              (interception.rejected_cross_region || 0)
          )
        ),
        el(
          "small",
          null,
          `AI→L4 ${interception.ai_summary_without_source_l4 ?? 0} · 营销 ${interception.marketing_downweighted ?? 0} · 残缺 ${interception.rejected_incomplete ?? 0} · 跨省 ${interception.rejected_cross_region ?? 0}`
        )
      )
    );
    container.appendChild(metrics);

    // Before/After comparison table
    const diffSection = el("section", { className: "panel ec-import-section" });
    diffSection.appendChild(
      el(
        "div",
        { className: "panel-head" },
        el("h3", null, `导入重算前后对比（受影响 ${diffs.length} 个学校口径）`),
        el("span", { className: "muted" }, "点击任意行可下钻查看 5 步自动交叉验证审计与原始证据")
      )
    );
    if (!diffs.length) {
      diffSection.appendChild(el("p", { className: "muted" }, "本次导入无需要重算的学校口径。"));
    } else {
      const thead = el(
        "tr",
        null,
        ["学校 / 口径", "置信度变化（前 → 后）", "保底锚点变化", "N_eff / 独立平台变化", "校准区间 / 点估计", "冲突状态与下钻"].map((h) =>
          el("th", { scope: "col" }, h)
        )
      );
      const tbody = el("tbody");
      for (const d of diffs) {
        const rowClass = d.promoted_to_b_high
          ? "ec-clickable-row ec-row-promoted"
          : d.is_red_alert
            ? "ec-clickable-row ec-row-outlier"
            : "ec-clickable-row";

        const beforeGradeBadge = d.before_confidence_grade
          ? makeBadge(GRADE_SHORT_LABELS[d.before_confidence_grade] || d.before_confidence_grade, GRADE_CLASS[d.before_confidence_grade])
          : makeBadge("无", "ec-grade-d");
        const afterGradeBadge = makeBadge(
          GRADE_SHORT_LABELS[d.after_confidence_grade] || d.after_confidence_grade,
          GRADE_CLASS[d.after_confidence_grade]
        );

        const intervalStr =
          d.after_interval && d.after_interval.length === 2
            ? `${d.after_interval[0]}–${d.after_interval[1]} 分`
            : "—";

        const detailBtn = el(
          "button",
          {
            type: "button",
            className: "button text-action",
            onClick: (event) => {
              event.stopPropagation();
              openEvidenceFactDrawer(d.fact_id, event.currentTarget);
            },
          },
          "下钻审计 ›"
        );

        tbody.appendChild(
          el(
            "tr",
            {
              className: rowClass,
              onClick: (event) => {
                if (event.target.closest("button, a")) return;
                openEvidenceFactDrawer(d.fact_id, detailBtn);
              },
            },
            el(
              "td",
              null,
              el("strong", null, d.school_name),
              el("div", { className: "muted" }, `${d.reference_year}年 · ${d.admission_type} · 新增 ${d.new_evidence_inserted} 条`)
            ),
            el(
              "td",
              null,
              beforeGradeBadge,
              el("span", { className: "muted" }, " → "),
              afterGradeBadge,
              d.promoted_to_b_high ? el("div", { className: "ec-anchor-ok" }, "已晋升 B 级高置信") : null
            ),
            el(
              "td",
              null,
              el(
                "div",
                { className: d.after_safety_anchor_eligible ? "ec-anchor-ok" : "ec-anchor-blocked" },
                `${d.before_safety_anchor_eligible ? "可用" : "拦截"} → ${d.after_safety_anchor_eligible ? "可用" : "拦截"}`
              ),
              d.safety_anchor_unlocked ? makeBadge("解锁保底锚点", "ec-grade-a") : null
            ),
            el(
              "td",
              null,
              el(
                "div",
                null,
                `N_eff: ${d.before_n_eff !== null && d.before_n_eff !== undefined ? formatNumber(d.before_n_eff, 2) : "—"} → ${formatNumber(d.after_n_eff, 2)}`
              ),
              el(
                "div",
                { className: "muted" },
                `平台: ${d.before_platform_count ?? 0} → ${d.after_platform_count ?? 0}`
              )
            ),
            el(
              "td",
              null,
              el("strong", null, intervalStr),
              d.after_point_estimate !== null && d.after_point_estimate !== undefined
                ? el("div", { className: "muted" }, `点估 ${d.after_point_estimate} 分`)
                : null
            ),
            el(
              "td",
              null,
              makeBadge(d.after_conflict_status_label || d.after_conflict_status, CONFLICT_CLASS[d.after_conflict_status]),
              el("div", null, detailBtn)
            )
          )
        );
      }
      diffSection.appendChild(
        el(
          "div",
          { className: "school-table-scroll ec-table-top" },
          el("table", { className: "school-table workspace-table ec-table" }, el("thead", null, thead), tbody)
        )
      );
    }
    container.appendChild(diffSection);

    host.replaceChildren(container);
  }

  function buildSocialImportPane(root) {
    const platformSelect = el(
      "select",
      { id: "ecSocialPlatform", "aria-label": "社媒平台" },
      SOCIAL_PLATFORM_OPTIONS.map((o) => el("option", { value: o.value }, o.label))
    );
    platformSelect.value = socialImportState.platform;
    platformSelect.addEventListener("change", () => {
      socialImportState.platform = platformSelect.value;
      invalidateSocialPreview(root);
    });

    const authorSelect = el(
      "select",
      { id: "ecSocialAuthorType", "aria-label": "作者类型" },
      SOCIAL_AUTHOR_OPTIONS.map((o) => el("option", { value: o.value }, o.label))
    );
    authorSelect.value = socialImportState.authorType;
    authorSelect.addEventListener("change", () => {
      socialImportState.authorType = authorSelect.value;
      invalidateSocialPreview(root);
    });

    const modeSelect = el(
      "select",
      { id: "ecSocialMode", "aria-label": "抽提模式" },
      SOCIAL_MODE_OPTIONS.map((o) => el("option", { value: o.value }, o.label))
    );
    modeSelect.value = socialImportState.mode;
    modeSelect.addEventListener("change", () => {
      socialImportState.mode = modeSelect.value;
      invalidateSocialPreview(root);
    });

    const splitSelect = el(
      "select",
      { id: "ecSocialSplitMode", "aria-label": "文本拆分方式" },
      SOCIAL_SPLIT_OPTIONS.map((o) => el("option", { value: o.value }, o.label))
    );
    splitSelect.value = socialImportState.splitMode;
    splitSelect.addEventListener("change", () => {
      socialImportState.splitMode = splitSelect.value;
      invalidateSocialPreview(root);
    });

    const urlInput = el("input", {
      id: "ecSocialSourceUrl",
      type: "url",
      placeholder: "可选：原帖 URL（平台 AI 检索缺失原帖 URL 将自动强制标为 L4）",
      "aria-label": "原帖链接",
    });
    urlInput.addEventListener("input", () => {
      socialImportState.sourceUrl = urlInput.value;
      invalidateSocialPreview(root);
    });

    const artifactCheck = el("input", {
      id: "ecSocialHasArtifact",
      type: "checkbox",
    });
    artifactCheck.checked = socialImportState.hasPrimaryArtifact;
    artifactCheck.addEventListener("change", () => {
      socialImportState.hasPrimaryArtifact = artifactCheck.checked;
      invalidateSocialPreview(root);
    });

    const fileInput = el("input", {
      id: "ecSocialFileInput",
      type: "file",
      accept: ".csv,.jsonl,.ndjson,.json",
      "aria-label": "上传 CSV 或 JSONL 文件",
    });
    const fileSummary = el("div", { id: "ecSocialFileSummary", className: "ec-file-summary" });
    fileInput.addEventListener("change", () => {
      const file = fileInput.files && fileInput.files[0];
      if (!file) {
        socialImportState.uploadedItems = [];
        socialImportState.uploadedFileName = "";
        fileSummary.textContent = "";
        invalidateSocialPreview(root);
        return;
      }
      if (typeof FileReader === "undefined") {
        notice("当前环境不支持读取本地文件", true);
        return;
      }
      const reader = new FileReader();
      reader.onload = () => {
        try {
          const parsed = parseSocialUploadText(file.name, String(reader.result || ""), {
            platform: socialImportState.platform,
            authorType: socialImportState.authorType,
            hasPrimaryArtifact: socialImportState.hasPrimaryArtifact,
          });
          socialImportState.uploadedItems = parsed;
          socialImportState.uploadedFileName = file.name;
          fileSummary.className = "ec-file-summary";
          fileSummary.textContent = `已解析文件「${file.name}」：共 ${parsed.length} 条社媒原始记录`;
          invalidateSocialPreview(root);
        } catch (err) {
          socialImportState.uploadedItems = [];
          socialImportState.uploadedFileName = "";
          fileSummary.className = "ec-file-summary ec-danger-text";
          fileSummary.textContent = `文件解析失败：${err.message || "无法识别的 CSV/JSONL 格式"}`;
          invalidateSocialPreview(root);
          notice(err.message || "文件解析失败", true);
        }
      };
      reader.onerror = () => notice("读取文件失败", true);
      reader.readAsText(file, "utf-8");
    });

    const textArea = el("textarea", {
      id: "ecSocialRawText",
      className: "ec-import-textarea",
      rows: "7",
      placeholder:
        "粘贴小红书、微信公众号、抖音评论区或平台 AI 召回原帖文本（支持一帖多拆）：\n" +
        "示例：2026年西安三中统招线595，签约线588，我家596已录，隔壁593滑档\n" +
        "示例：2026西工大附中统招612，铁一中607，交大附中606",
      "aria-label": "社媒原始文本输入",
    });
    textArea.addEventListener("input", () => {
      socialImportState.rawText = textArea.value;
      invalidateSocialPreview(root);
    });

    const previewBtn = el(
      "button",
      {
        type: "button",
        id: "ecSocialPreviewBtn",
        className: "button secondary",
        onClick: () => runSocialPreview(root),
      },
      "试跑抽提预览"
    );
    const commitBtn = el(
      "button",
      {
        type: "button",
        id: "ecSocialCommitBtn",
        className: "button",
        disabled: true,
        onClick: () => runSocialCommit(root),
      },
      "确认入库并自动重算"
    );
    const clearBtn = el(
      "button",
      {
        type: "button",
        id: "ecSocialClearBtn",
        className: "button text-action",
        onClick: () => {
          socialImportState.rawText = "";
          socialImportState.sourceUrl = "";
          socialImportState.uploadedItems = [];
          socialImportState.uploadedFileName = "";
          socialImportState.lastPayload = null;
          socialImportState.lastPreview = null;
          socialImportState.lastCommit = null;
          textArea.value = "";
          urlInput.value = "";
          fileInput.value = "";
          fileSummary.textContent = "";
          commitBtn.disabled = true;
          const resHost = root.querySelector("#ecSocialResultHost");
          if (resHost) resHost.replaceChildren();
          const bannerHost = root.querySelector("#ecBookmarkletPrefillBanner");
          if (bannerHost) bannerHost.replaceChildren();
        },
      },
      "清空"
    );

    const statusLine = el("p", { id: "ecSocialStatus", className: "muted", role: "status" });

    const bookmarkletCard = buildBookmarkletInstallCard();
    const prefillBannerHost = el("div", { id: "ecBookmarkletPrefillBanner", "aria-live": "polite" });

    const formPanel = el(
      "section",
      { id: "ecSocialImportFormPanel", className: "panel form-panel" },
      el("h3", null, "批量社媒线索结构化抽提与自动重算"),
      el(
        "p",
        { className: "muted" },
        "仅读写 raw_admission_evidence 与 calibrated_admission_fact 两张表，不触碰预测核心与其他业务表。先试跑预览确认抽提与拦截结果，再原子落库并自动重跑 5 步交叉验证。"
      ),
      el(
        "div",
        { className: "form-stack" },
        el(
          "div",
          { className: "ec-import-grid" },
          el("label", null, "来源平台", platformSelect),
          el("label", null, "作者类型", authorSelect),
          el("label", null, "抽提模式", modeSelect)
        ),
        el(
          "div",
          { className: "ec-import-grid" },
          el("label", null, "批量粘贴拆分方式", splitSelect),
          el("label", null, "原帖链接（可选）", urlInput),
          el("label", { className: "ec-import-checkbox" }, artifactCheck, "含录取截图 / 成绩单原图凭证（L2 门槛）")
        ),
        el(
          "label",
          null,
          "上传 CSV / JSONL / JSON 文件（可选，与下方粘贴文本可叠加）",
          fileInput,
          fileSummary
        ),
        el("label", null, "批量粘贴原始帖文 / 评论区文本", textArea),
        el("div", { className: "actions" }, previewBtn, commitBtn, clearBtn),
        statusLine
      )
    );

    const resultHost = el("div", { id: "ecSocialResultHost", "aria-live": "polite" });
    return el(
      "div",
      { id: "ecSocialImportPane", hidden: true },
      bookmarkletCard,
      prefillBannerHost,
      formPanel,
      resultHost
    );
  }

  function buildBookmarkletInstallCard() {
    const opsBase = resolveBookmarkletOpsBase() || "/ops/";
    const bookmarkletHref = buildBookmarkletCode();

    const dragLink = el(
      "a",
      {
        id: "ecBookmarkletLink",
        className: "button ec-bookmarklet-drag",
        href: bookmarkletHref || "#evidence-calibration",
        draggable: "true",
        title: "将此按钮直接拖到浏览器书签栏",
        onClick: (event) => {
          event.preventDefault();
          notice("请将「推送到 NextPath」按钮直接拖到浏览器书签栏，或点击右侧「复制书签代码」手动新建书签");
        },
      },
      "推送到 NextPath"
    );

    const codeArea = el("textarea", {
      id: "ecBookmarkletCodeText",
      className: "ec-bookmarklet-code",
      rows: "3",
      readonly: "readonly",
      "aria-label": "书签工具代码",
    });
    codeArea.value = bookmarkletHref;

    const copyBtn = el(
      "button",
      {
        type: "button",
        id: "ecBookmarkletCopyBtn",
        className: "button secondary",
        onClick: async () => {
          const code = codeArea.value;
          if (!code) {
            notice("当前站点地址无效，无法生成书签代码", true);
            return;
          }
          try {
            if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
              await navigator.clipboard.writeText(code);
              notice("已复制书签代码：请在浏览器新建书签并将代码粘贴到「网址/URL」栏");
              return;
            }
          } catch (_) {
            // Fall back to textarea selection copy below.
          }
          try {
            codeArea.focus();
            codeArea.select();
            const ok = typeof document.execCommand === "function" && document.execCommand("copy");
            notice(
              ok
                ? "已复制书签代码：请在浏览器新建书签并将代码粘贴到「网址/URL」栏"
                : "请展开下方代码框全选复制，并粘贴到新建书签的「网址/URL」栏"
            );
          } catch (_) {
            notice("请展开下方代码框全选复制，并粘贴到新建书签的「网址/URL」栏");
          }
        },
      },
      "复制书签代码"
    );

    const stepsList = el(
      "ol",
      { className: "ec-bookmarklet-steps" },
      el("li", null, "在桌面浏览器显示书签栏（macOS: Cmd+Shift+B / Windows: Ctrl+Shift+B），将上方「推送到 NextPath」按钮拖入书签栏；或点击「复制书签代码」手动新建书签并粘贴为网址。"),
      el("li", null, "在小红书、微信公众号文章、抖音网页版、微博或任意公开网页看到真实晒单时，可用鼠标选中关键文字（不选则自动截取页面正文前 1500 字），点击书签。"),
      el("li", null, "浏览器将自动打开当前运营台并预填平台、原帖链接与原始文本；如未登录会先走正常管理员登录流程，登录后继续预填。")
    );

    const details = el(
      "details",
      { className: "ec-bookmarklet-details" },
      el("summary", null, "查看安装步骤与书签代码（动态指向 ", opsBase, "）"),
      stepsList,
      el("label", { className: "ec-bookmarklet-code-label" }, "手动新建书签用代码（只读）", codeArea)
    );

    return el(
      "section",
      { id: "ecBookmarkletCard", className: "panel ec-bookmarklet-card" },
      el(
        "div",
        { className: "ec-bookmarklet-head" },
        el(
          "div",
          null,
          el("h3", null, "1 秒采集书签（Bookmarklet）"),
          el(
            "p",
            { className: "muted" },
            "刷小红书、公众号、抖音、微博时点一下书签，1 秒自动抓取原帖 URL、识别平台并带入下方预览表单，无需整理 CSV。"
          )
        ),
        el("div", { className: "actions ec-bookmarklet-actions" }, dragLink, copyBtn)
      ),
      el(
        "p",
        { className: "selection-note ec-bookmarklet-safety" },
        "安全阀说明：书签仅在浏览器端预填表单，绝不绕过管理员登录鉴权与 CSRF 防护，也不会自动写库；最终仍需人工点击「试跑抽提预览」与「确认入库并自动重算」。"
      ),
      details
    );
  }

  function renderBookmarkletPrefillBanner(host, payload) {
    if (!host) return;
    const platformLabel = SOCIAL_PLATFORM_LABELS[payload.platform] || payload.platform;
    const detailParts = [`识别平台：${platformLabel}`];
    if (payload.title) detailParts.push(`来源标题：${payload.title}`);
    if (payload.sourceUrl) detailParts.push("已带入原帖链接");
    detailParts.push(`共 ${payload.rawText.length} 字`);

    const banner = el(
      "div",
      { className: "ec-bookmarklet-banner", role: "status" },
      el("strong", null, "已通过 1 秒采集书签自动预填下方表单（未入库，请先试跑抽提预览）"),
      el("div", { className: "ec-subnote" }, detailParts.join(" · ")),
      payload.truncated
        ? el(
            "div",
            { className: "ec-subnote ec-danger-text" },
            `提示：原文超过 URL 安全长度上限，已自动截断至前 ${payload.rawText.length} 字；如需补充其余内容，请直接在下方文本框编辑。`
          )
        : null,
      payload.rejectedUnsafeUrl
        ? el(
            "div",
            { className: "ec-subnote ec-danger-text" },
            "提示：已拦截并忽略非 http/https 协议的异常来源链接。"
          )
        : null
    );
    host.replaceChildren(banner);
  }

  function activateEvidenceCalibrationView() {
    const navButtons = document.querySelectorAll(".nav-item");
    for (const item of navButtons) {
      const isEc = item.dataset && item.dataset.view === "evidenceCalibration";
      if (item.classList && typeof item.classList.toggle === "function") {
        item.classList.toggle("active", isEc);
      }
    }
    const views = document.querySelectorAll(".view");
    for (const view of views) {
      const isEc = view.id === "evidenceCalibration";
      if (view.classList && typeof view.classList.toggle === "function") {
        view.classList.toggle("active", isEc);
      }
    }
    const pageTitle = document.querySelector("#pageTitle");
    if (pageTitle) pageTitle.textContent = "证据与校准";
  }

  function applyBookmarkletImportToPane(root, payload) {
    ensureShell(root);
    switchEcSubTab(root, "social-import");

    socialImportState.platform = payload.platform;
    socialImportState.sourceUrl = payload.sourceUrl;
    socialImportState.rawText = payload.rawText;
    socialImportState.splitMode = "single";
    socialImportState.lastPayload = null;
    socialImportState.lastPreview = null;
    socialImportState.lastCommit = null;

    const platformSelect = root.querySelector("#ecSocialPlatform");
    const splitSelect = root.querySelector("#ecSocialSplitMode");
    const urlInput = root.querySelector("#ecSocialSourceUrl");
    const textArea = root.querySelector("#ecSocialRawText");
    const commitBtn = root.querySelector("#ecSocialCommitBtn");
    const statusLine = root.querySelector("#ecSocialStatus");
    const resultHost = root.querySelector("#ecSocialResultHost");
    const bannerHost = root.querySelector("#ecBookmarkletPrefillBanner");
    const formPanel = root.querySelector("#ecSocialImportFormPanel");

    if (platformSelect) platformSelect.value = payload.platform;
    if (splitSelect) splitSelect.value = "single";
    if (urlInput) urlInput.value = payload.sourceUrl;
    if (textArea) textArea.value = payload.rawText;
    if (commitBtn) commitBtn.disabled = true;
    if (resultHost) resultHost.replaceChildren();
    renderBookmarkletPrefillBanner(bannerHost, payload);

    const platformLabel = SOCIAL_PLATFORM_LABELS[payload.platform] || payload.platform;
    if (statusLine) {
      statusLine.textContent =
        `已从书签预填「${platformLabel}」线索（${payload.rawText.length} 字，尚未试跑且未入库）。` +
        (payload.truncated ? "原文超长已安全截断。" : "") +
        "请核对后点击「试跑抽提预览」。";
    }
    if (typeof notice === "function") {
      notice(
        payload.truncated
          ? `已从书签预填「${platformLabel}」线索（原文超长已安全截断，未自动入库）`
          : `已从书签预填「${platformLabel}」线索（未自动入库，请先点击试跑预览）`
      );
    }
    if (formPanel && typeof formPanel.scrollIntoView === "function") {
      formPanel.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  function hasPendingEvidenceBookmarkletImport(locInput) {
    return Boolean(parseBookmarkletImportParams(locInput));
  }

  function consumeEvidenceBookmarkletImport(options) {
    const opts = options || {};
    const payload = parseBookmarkletImportParams(opts.location);
    if (!payload) return null;

    // Immediately strip URL parameters so refresh/back cannot replay or leak text.
    clearBookmarkletUrlParams(opts.window);

    const role = opts.role !== undefined
      ? opts.role
      : typeof state !== "undefined"
        ? state.operatorRole
        : "";
    if (role !== "admin") {
      if (typeof notice === "function") {
        notice("当前账号无「证据与校准」管理权限，无法导入书签线索", true);
      }
      return { applied: false, reason: "forbidden", payload };
    }

    const root = opts.root || document.querySelector("#evidenceCalibrationWorkspace");
    if (!root) return { applied: false, reason: "missing_workspace", payload };

    activateEvidenceCalibrationView();
    applyBookmarkletImportToPane(root, payload);
    return { applied: true, payload };
  }

  function invalidateSocialPreview(root) {
    socialImportState.lastPayload = null;
    socialImportState.lastPreview = null;
    const commitBtn = root.querySelector("#ecSocialCommitBtn");
    if (commitBtn) commitBtn.disabled = true;
  }

  async function runSocialPreview(root) {
    if (socialImportState.busy) return;
    const items = buildSocialItemsFromForm();
    if (!items.length) {
      notice("请粘贴原始社媒文本或上传 CSV/JSONL 文件", true);
      return;
    }
    if (items.length > 500) {
      notice(`单次最多支持 500 条记录（当前 ${items.length} 条），请分批导入`, true);
      return;
    }

    const previewBtn = root.querySelector("#ecSocialPreviewBtn");
    const commitBtn = root.querySelector("#ecSocialCommitBtn");
    const statusLine = root.querySelector("#ecSocialStatus");
    const resultHost = root.querySelector("#ecSocialResultHost");

    socialImportState.busy = true;
    if (previewBtn) previewBtn.disabled = true;
    if (commitBtn) commitBtn.disabled = true;
    if (statusLine) statusLine.textContent = `正在试跑抽提预览（共 ${items.length} 条原始输入）…`;

    try {
      const csrfToken = await ensureCsrfToken();
      const payload = { items, mode: socialImportState.mode || "rule" };
      const report = await api("evidence-calibration/social-import/preview", {
        method: "POST",
        headers: { "X-CSRF-Token": csrfToken },
        body: JSON.stringify(payload),
      });
      socialImportState.lastPayload = payload;
      socialImportState.lastPreview = report;
      renderSocialPreviewResult(resultHost, report);
      const extractedCount = (report.stats && report.stats.extracted_candidate_count) || 0;
      if (commitBtn) commitBtn.disabled = extractedCount === 0;
      if (statusLine) {
        statusLine.textContent =
          `试跑预览完成：抽提 ${extractedCount} 条候选（新增 ${(report.stats && report.stats.new_candidate_count) || 0} 条，拦截 ${(report.rejected_items || []).length} 条）。` +
          (extractedCount > 0 ? "可点击「确认入库并自动重算」提交。" : "无有效可入库候选。");
      }
      notice("试跑抽提预览完成（未写库）");
    } catch (error) {
      if (statusLine) statusLine.textContent = `试跑失败：${error.message || "请求异常"}`;
      notice(error.message || "试跑抽提预览失败", true);
    } finally {
      socialImportState.busy = false;
      if (previewBtn) previewBtn.disabled = false;
    }
  }

  async function runSocialCommit(root) {
    if (socialImportState.busy) return;
    const payload = socialImportState.lastPayload;
    if (!payload || !payload.items || !payload.items.length) {
      notice("请先点击「试跑抽提预览」核对抽提结果", true);
      return;
    }

    const previewBtn = root.querySelector("#ecSocialPreviewBtn");
    const commitBtn = root.querySelector("#ecSocialCommitBtn");
    const statusLine = root.querySelector("#ecSocialStatus");
    const resultHost = root.querySelector("#ecSocialResultHost");

    socialImportState.busy = true;
    if (previewBtn) previewBtn.disabled = true;
    if (commitBtn) commitBtn.disabled = true;
    if (statusLine) statusLine.textContent = "正在原子入库并重跑 5 步交叉验证引擎…";

    try {
      const csrfToken = await ensureCsrfToken();
      const report = await api("evidence-calibration/social-import/commit", {
        method: "POST",
        headers: { "X-CSRF-Token": csrfToken },
        body: JSON.stringify(payload),
      });
      socialImportState.lastCommit = report;
      radarState.loaded = false;
      renderSocialCommitResult(resultHost, report);
      const promoCount = (report.promoted_to_b_high_schools || []).length;
      if (statusLine) {
        statusLine.textContent =
          `入库重算完成：有效入库 ${report.inserted_valid_count ?? 0} 条（总落库 ${report.inserted_total_count ?? 0}，重复跳过 ${report.duplicate_skipped_count ?? 0}），晋升 B 级高置信 ${promoCount} 校。`;
      }
      notice(
        promoCount > 0
          ? `入库重算成功！${promoCount} 所学校成功晋升至 B 级高置信`
          : `入库重算成功（新增 ${report.inserted_total_count ?? 0} 条，重复跳过 ${report.duplicate_skipped_count ?? 0} 条）`
      );
    } catch (error) {
      if (statusLine) statusLine.textContent = `入库失败（已完整回滚）：${error.message || "请求异常"}`;
      if (commitBtn) commitBtn.disabled = false;
      notice(error.message || "入库重算失败", true);
    } finally {
      socialImportState.busy = false;
      if (previewBtn) previewBtn.disabled = false;
    }
  }

  const RELEASE_ACTION_LABELS = {
    added: "新增上线",
    updated: "更新参考线",
    unchanged: "线上已一致",
  };
  const RELEASE_ACTION_CLASS = {
    added: "ec-grade-a",
    updated: "ec-grade-b",
    unchanged: "ec-conflict-muted",
  };
  const DATA_FACT_CONF_LABELS = {
    official: "official（官方）",
    verified: "verified（已核验）",
    observation: "observation（待核验）",
  };

  function openSafeConfirmDialog({ title, messageLines, confirmLabel, confirmClass, reasonPlaceholder, onConfirm }) {
    const dialog = el("dialog", {
      className: "school-drawer ec-confirm-dialog",
      "aria-label": title,
    });
    let reasonInput = null;
    if (reasonPlaceholder) {
      reasonInput = el("textarea", {
        rows: "3",
        placeholder: reasonPlaceholder,
        "aria-label": "操作说明",
      });
    }
    const cancelBtn = el(
      "button",
      {
        type: "button",
        className: "button secondary",
        onClick: () => dialog.close(),
      },
      "取消"
    );
    const confirmBtn = el(
      "button",
      {
        type: "button",
        className: `button ${confirmClass || ""}`.trim(),
        onClick: () => {
          const reasonVal = reasonInput ? reasonInput.value.trim() : "";
          dialog.close();
          onConfirm(reasonVal);
        },
      },
      confirmLabel || "确认"
    );

    const bodyNodes = (messageLines || []).map((line) => el("p", null, line));
    if (reasonInput) {
      bodyNodes.push(el("label", { className: "form-stack" }, "回滚原因（可选）", reasonInput));
    }
    bodyNodes.push(el("div", { className: "actions ec-confirm-actions" }, cancelBtn, confirmBtn));

    dialog.append(
      el(
        "header",
        { className: "school-drawer-header" },
        el("h2", null, title),
        el("button", { type: "button", className: "button text-action", onClick: () => dialog.close() }, "关闭")
      ),
      el("div", { className: "school-drawer-body" }, bodyNodes)
    );
    dialog.addEventListener("close", () => dialog.remove());
    document.body.appendChild(dialog);
    if (typeof dialog.showModal === "function") {
      dialog.showModal();
    } else {
      dialog.setAttribute("open", "open");
    }
  }

  function formatDeltaScore(delta) {
    if (delta === null || delta === undefined || Number.isNaN(Number(delta))) return "—";
    const num = Number(delta);
    if (num > 0) return `+${num.toFixed(1)} 分`;
    if (num < 0) return `${num.toFixed(1)} 分`;
    return "0.0 分";
  }

  function renderReleaseKpis(container, report) {
    const cur = report.current_release;
    const intercepted = report.intercepted_counts || {};
    const preserved = report.preserved_summary || {};
    const grid = el("div", { className: "metrics ec-metrics" });

    grid.appendChild(
      el(
        "div",
        { className: "metric" },
        el("span", null, `当前线上生效预测包（${report.region} · ${report.reference_year}）`),
        el("strong", null, cur ? `${cur.fact_count} 条事实` : "暂无生效版本"),
        el(
          "small",
          null,
          cur
            ? `${cur.name} · ID ${cur.id.slice(0, 8)} · ${formatDate(cur.published_at)}`
            : "首次发布将创建该年度生产预测包"
        )
      )
    );

    const abCount = report.eligible_high_confidence_count ?? report.eligible_count ?? 0;
    const cCount = report.eligible_c_medium_count ?? 0;
    const totalEligible = report.eligible_count ?? 0;
    grid.appendChild(
      el(
        "div",
        { className: "metric" },
        el("span", null, report.include_active_c_medium ? "合格发布候选（含有效 C 级）" : "合格 A/B 级发布候选"),
        el("strong", null, `${totalEligible} 校`),
        el(
          "small",
          null,
          `高可信 B/A 级 ${abCount} 校 + 多源参考 C 级 ${cCount} 校 = 共 ${totalEligible} 校（新增 ${report.added_count ?? 0} · 更新 ${report.updated_count ?? 0} · 一致 ${report.unchanged_count ?? 0}）`
        )
      )
    );

    grid.appendChild(
      el(
        "div",
        { className: "metric" },
        el("span", null, "门禁强拦截（绝不入预测包）"),
        el("strong", null, `${intercepted.total_intercepted ?? 0} 条`),
        el(
          "small",
          null,
          `C级 ${intercepted.C_medium ?? 0} · 双峰/冲突 ${intercepted.bimodal_or_conflict ?? 0} · D级 ${intercepted.D_low_lead ?? 0} · 熔断 ${intercepted.frozen_anomaly ?? 0} · 降级/旧版 ${(intercepted.downgraded || 0) + (intercepted.superseded || 0)}`
        )
      )
    );

    grid.appendChild(
      el(
        "div",
        { className: "metric" },
        el("span", null, "增量保留既有线上事实"),
        el("strong", null, `${preserved.total_preserved_facts ?? 0} 条`),
        el(
          "small",
          null,
          `他校参考线 ${preserved.preserved_other_school_cutoffs ?? 0} · 曲线 ${preserved.preserved_curve_facts ?? 0} · 计划/政策 ${(preserved.preserved_plan_facts || 0) + (preserved.preserved_policy_facts || 0)}`
        )
      )
    );

    container.replaceChildren(grid);
  }

  function renderReleasePreviewBody(root, report) {
    const kpiArea = root.querySelector("#ecReleaseKpiArea");
    const bannerHost = root.querySelector("#ecReleaseBannerHost");
    const diffHost = root.querySelector("#ecReleaseDiffHost");
    const publishBtn = root.querySelector("#ecReleasePublishBtn");
    const rollbackBtn = root.querySelector("#ecReleaseRollbackBtn");
    const rollbackSelect = root.querySelector("#ecReleaseRollbackSelect");
    const statusLine = root.querySelector("#ecReleaseStatus");

    if (kpiArea) renderReleaseKpis(kpiArea, report);

    // Populate rollback candidate dropdown
    if (rollbackSelect) {
      const candidates = report.rollback_candidates || [];
      rollbackSelect.replaceChildren();
      if (!candidates.length) {
        rollbackSelect.appendChild(el("option", { value: "" }, "暂无可回滚的历史稳定版本"));
        rollbackSelect.disabled = true;
        releaseState.rollbackTargetId = "";
      } else {
        rollbackSelect.disabled = false;
        const preferredPrevId = (report.current_release && report.current_release.previous_release_id) || candidates[0].id;
        for (const rel of candidates) {
          const prefix = rel.id === preferredPrevId ? "[上一稳定版] " : "";
          rollbackSelect.appendChild(
            el(
              "option",
              { value: rel.id },
              `${prefix}${rel.name}（${rel.fact_count}条 · ${formatDate(rel.published_at)} · ${rel.id.slice(0, 8)}）`
            )
          );
        }
        const exists = candidates.some((c) => c.id === releaseState.rollbackTargetId);
        releaseState.rollbackTargetId = exists ? releaseState.rollbackTargetId : preferredPrevId;
        if (!candidates.some((c) => c.id === releaseState.rollbackTargetId)) {
          releaseState.rollbackTargetId = candidates[0].id;
        }
        rollbackSelect.value = releaseState.rollbackTargetId;
      }
      if (rollbackBtn) {
        rollbackBtn.disabled = releaseState.busy || candidates.length === 0;
      }
    }

    if (publishBtn) {
      publishBtn.disabled = releaseState.busy || !report.can_publish;
    }

    // Banner area: action result + gate blockers
    if (bannerHost) {
      const banners = [];
      if (releaseState.lastActionBanner) {
        banners.push(
          el(
            "div",
            {
              className: releaseState.lastActionBanner.isError ? "ec-red-alert-banner" : "ec-promo-banner",
              role: "status",
            },
            el("strong", null, releaseState.lastActionBanner.title),
            el("div", { className: "ec-subnote" }, releaseState.lastActionBanner.detail)
          )
        );
      }
      const blockers = report.blocking_reasons || [];
      if (blockers.length) {
        const isOnlyUnchanged = blockers.length === 1 && blockers[0].code === "no_changes_to_publish";
        banners.push(
          el(
            "div",
            {
              className: isOnlyUnchanged ? "ec-bookmarklet-banner" : "ec-red-alert-banner",
              role: "status",
            },
            el("strong", null, isOnlyUnchanged ? "当前无需重复发布" : "发布门禁阻断（发布按钮已自动禁用）"),
            el(
              "ul",
              { className: "ec-blocker-list" },
              blockers.map((b) => el("li", null, b.message || b.code))
            )
          )
        );
      }
      bannerHost.replaceChildren(...banners);
    }

    if (statusLine) {
      const abCount = report.eligible_high_confidence_count ?? report.eligible_count ?? 0;
      const cCount = report.eligible_c_medium_count ?? 0;
      statusLine.textContent = report.can_publish
        ? `预演就绪：高可信 B/A 级 ${abCount} 校 + 多源参考 C 级 ${cCount} 校 = 共 ${report.eligible_count} 校（新增 ${report.added_count}、更新 ${report.updated_count}、未变更 ${report.unchanged_count}），已拦截 ${(report.intercepted_counts && report.intercepted_counts.total_intercepted) || 0} 条不合格记录。`
        : `预演完成（只读，未写库）：高可信 B/A 级 ${abCount} 校 + 多源参考 C 级 ${cCount} 校 = 共 ${report.eligible_count ?? 0} 校，可发布变更 ${report.changed_count ?? 0} 校。`;
    }

    if (!diffHost) return;
    const container = el("div", { className: "ec-import-section" });

    // Per-school Diff Table
    const diffSection = el("section", { className: "panel ec-import-section" });
    const diffItems = report.diff_items || [];
    const abDiffCount = report.eligible_high_confidence_count ?? diffItems.length;
    const cDiffCount = report.eligible_c_medium_count ?? 0;
    diffSection.appendChild(
      el(
        "div",
        { className: "panel-head" },
        el(
          "h3",
          null,
          `逐校新旧分数 Diff 预演表（高可信 B/A 级 ${abDiffCount} 校 + 多源参考 C 级 ${cDiffCount} 校 = 共 ${diffItems.length} 校）`
        ),
        el(
          "span",
          { className: "muted" },
          report.include_active_c_medium
            ? "A→official，B→verified，有效 C→observation（区间参考，不作保底锚点）"
            : "仅展示通过硬门禁的 A_official / B_high 活跃记录；A→official，B→verified"
        )
      )
    );

    if (!diffItems.length) {
      diffSection.appendChild(
        el(
          "div",
          { className: "ec-empty-state" },
          el("strong", null, "暂无合格的 A/B 级校准学校可进入预测包"),
          el(
            "p",
            { className: "muted" },
            "只有 effective_status=active、未触发 frozen_anomaly、can_enter_prediction_model=true 且置信度为 A_official / B_high 的学校才允许进入线上预测发布包。"
          )
        )
      );
    } else {
      const headers = [
        "变更动作",
        "学校 / 代码 / 批次",
        "置信度映射",
        "线上旧分",
        "新校准分 / 区间",
        "分差 Δ",
        "独立样本量 / 来源",
      ];
      const thead = el("tr", null, headers.map((h) => el("th", { scope: "col" }, h)));
      const tbody = el("tbody");

      for (const item of diffItems) {
        const intervalText =
          item.interval_low !== null && item.interval_low !== undefined && item.interval_high !== null && item.interval_high !== undefined
            ? `区间 ${formatNumber(item.interval_low)}–${formatNumber(item.interval_high)} 分`
            : "单点估计";
        const deltaClass =
          item.delta_score !== null && item.delta_score !== undefined && item.delta_score !== 0
            ? item.delta_score > 0
              ? "ec-delta-up"
              : "ec-delta-down"
            : "muted";
        const rowClass = item.action === "added" || item.action === "updated" ? "ec-row-promoted" : "";

        tbody.appendChild(
          el(
            "tr",
            { className: rowClass },
            el("td", null, makeBadge(RELEASE_ACTION_LABELS[item.action] || item.action, RELEASE_ACTION_CLASS[item.action] || "")),
            el(
              "td",
              null,
              el("strong", null, item.school_name),
              el(
                "div",
                { className: "muted" },
                [item.school_code, item.campus, item.district, item.batch, item.admission_type].filter(Boolean).join(" · ")
              )
            ),
            el(
              "td",
              null,
              makeBadge(item.confidence_label || item.confidence_grade, GRADE_CLASS[item.confidence_grade] || ""),
              el("div", { className: "ec-subnote" }, `→ ${DATA_FACT_CONF_LABELS[item.mapped_data_fact_confidence] || item.mapped_data_fact_confidence}`)
            ),
            el(
              "td",
              null,
              item.old_score !== null && item.old_score !== undefined
                ? el("strong", null, `${formatNumber(item.old_score)} 分`)
                : el("span", { className: "muted" }, "线上暂无"),
              item.old_confidence ? el("div", { className: "ec-subnote" }, `旧等级：${item.old_confidence}`) : null
            ),
            el(
              "td",
              null,
              el("strong", null, `${formatNumber(item.new_score)} 分`),
              el("div", { className: "ec-subnote" }, intervalText),
              item.derived_rank ? el("div", { className: "ec-subnote" }, `曲线位次：第 ${item.derived_rank} 名`) : null
            ),
            el("td", null, el("strong", { className: deltaClass }, formatDeltaScore(item.delta_score))),
            el(
              "td",
              null,
              el("div", null, `N_eff=${formatNumber(item.effective_independent_samples, 2)} · ${item.independent_platform_count ?? 0}平台`),
              el("div", { className: "ec-subnote" }, `原帖 ${item.raw_post_count ?? 0} 条 · 版本 ${item.fact_version}`)
            )
          )
        );
      }

      diffSection.appendChild(
        el(
          "div",
          { className: "school-table-scroll ec-table-top" },
          el("table", { className: "school-table workspace-table ec-table" }, el("thead", null, thead), tbody)
        )
      );
    }
    container.appendChild(diffSection);

    // Intercepted C/D/frozen/superseded audit disclosure
    const interceptedItems = report.intercepted_items || [];
    if (interceptedItems.length) {
      const interceptSection = el("section", { className: "panel ec-import-section" });
      const interceptSummary = el(
        "details",
        { className: "ec-step-details" },
        el("summary", null, `查看被硬门禁 100% 拦截的记录（共 ${interceptedItems.length} 条，绝不进入预测包）`)
      );
      const iHead = el(
        "tr",
        null,
        ["学校 / 代码", "置信度等级", "有效状态 / 冲突状态", "拦截原因"].map((h) => el("th", { scope: "col" }, h))
      );
      const iBody = el("tbody");
      for (const item of interceptedItems.slice(0, 100)) {
        iBody.appendChild(
          el(
            "tr",
            { className: item.intercept_reason === "frozen_anomaly" ? "ec-row-outlier" : "" },
            el(
              "td",
              null,
              el("strong", null, item.school_name),
              el("div", { className: "muted" }, [item.school_code, item.campus, item.fact_version].filter(Boolean).join(" · "))
            ),
            el("td", null, makeBadge(item.confidence_grade, GRADE_CLASS[item.confidence_grade] || "")),
            el("td", null, `${item.effective_status} / ${item.conflict_status}`),
            el("td", null, makeBadge(item.intercept_reason_label || item.intercept_reason, "ec-outlier-badge"))
          )
        );
      }
      interceptSummary.appendChild(
        el(
          "div",
          { className: "school-table-scroll ec-table-top" },
          el("table", { className: "school-table workspace-table ec-table" }, el("thead", null, iHead), iBody)
        )
      );
      interceptSection.appendChild(interceptSummary);
      container.appendChild(interceptSection);
    }

    diffHost.replaceChildren(container);
  }

  async function runReleasePreview(root, { silentNotice = false, force = false } = {}) {
    if (releaseState.busy && !force) return;
    const previewBtn = root.querySelector("#ecReleasePreviewBtn");
    const publishBtn = root.querySelector("#ecReleasePublishBtn");
    const statusLine = root.querySelector("#ecReleaseStatus");

    const seq = ++releaseState.previewSeq;
    releaseState.busy = true;
    releaseState.lastPreview = null;
    if (previewBtn) previewBtn.disabled = true;
    if (publishBtn) publishBtn.disabled = true;
    if (statusLine) statusLine.textContent = "正在运行只读发布预演，对比当前线上生效预测包…";

    try {
      const csrfToken = await ensureCsrfToken();
      const payload = {
        region: releaseState.region || "西安",
        reference_year: Number(releaseState.referenceYear) || 2026,
        admission_type: releaseState.admissionType || "统招",
        include_active_c_medium: Boolean(releaseState.includeActiveCMedium),
      };
      const report = await api("data/ops/evidence-calibration/release/preview", {
        method: "POST",
        headers: { "X-CSRF-Token": csrfToken },
        body: JSON.stringify(payload),
      });
      if (seq !== releaseState.previewSeq) return;
      releaseState.lastPreview = report;
      releaseState.loaded = true;
      renderReleasePreviewBody(root, report);
      if (!silentNotice) {
        notice(`发布预演完成：合格 ${report.eligible_count} 校（新增 ${report.added_count}、更新 ${report.updated_count}），未写库`);
      }
    } catch (error) {
      if (seq !== releaseState.previewSeq) return;
      if (statusLine) statusLine.textContent = `发布预演失败：${error.message || "请求异常"}`;
      notice(error.message || "发布预演失败", true);
    } finally {
      if (seq === releaseState.previewSeq) {
        releaseState.busy = false;
        if (previewBtn) previewBtn.disabled = false;
        if (publishBtn) {
          publishBtn.disabled = !(releaseState.lastPreview && releaseState.lastPreview.can_publish);
        }
      }
    }
  }

  async function executeReleasePublish(root) {
    if (releaseState.busy || !releaseState.lastPreview || !releaseState.lastPreview.can_publish) return;
    const preview = releaseState.lastPreview;
    const previewBtn = root.querySelector("#ecReleasePreviewBtn");
    const publishBtn = root.querySelector("#ecReleasePublishBtn");
    const rollbackBtn = root.querySelector("#ecReleaseRollbackBtn");
    const statusLine = root.querySelector("#ecReleaseStatus");

    releaseState.busy = true;
    if (previewBtn) previewBtn.disabled = true;
    if (publishBtn) publishBtn.disabled = true;
    if (rollbackBtn) rollbackBtn.disabled = true;
    if (statusLine) statusLine.textContent = "正在单事务原子发布新版预测包…";

    try {
      const csrfToken = await ensureCsrfToken();
      const result = await api("data/ops/evidence-calibration/release/publish", {
        method: "POST",
        headers: { "X-CSRF-Token": csrfToken },
        body: JSON.stringify({
          region: preview.region,
          reference_year: preview.reference_year,
          admission_type: preview.admission_type,
          include_active_c_medium: Boolean(preview.include_active_c_medium),
          release_note: (releaseState.releaseNote || "").trim(),
          expected_preview_digest: preview.preview_digest,
        }),
      });
      releaseState.lastActionBanner = {
        isError: false,
        title: `已原子发布新版线上预测包：${result.release.name}`,
        detail: `新版本 ID ${result.release.id}（共 ${result.published_fact_count} 条事实，新增 ${result.added_count} 校、更新 ${result.updated_count} 校，完整保留 ${result.preserved_summary.total_preserved_facts} 条既有事实；发布前版本 ${result.previous_release_id || "无"} 可随时一键回滚）。`,
      };
      notice(`发布成功：新版预测包 ${result.release.id.slice(0, 8)} 已上线生效`);
    } catch (error) {
      releaseState.lastActionBanner = {
        isError: true,
        title: "发布未执行（事务已完整回滚）",
        detail: error.message || "发布失败",
      };
      notice(error.message || "发布新版预测包失败", true);
    } finally {
      releaseState.busy = false;
      if (previewBtn) previewBtn.disabled = false;
    }
    await runReleasePreview(root, { silentNotice: true });
  }

  async function executeReleaseRollback(root, targetReleaseId, reason) {
    if (releaseState.busy || !targetReleaseId) return;
    const previewBtn = root.querySelector("#ecReleasePreviewBtn");
    const publishBtn = root.querySelector("#ecReleasePublishBtn");
    const rollbackBtn = root.querySelector("#ecReleaseRollbackBtn");
    const statusLine = root.querySelector("#ecReleaseStatus");

    releaseState.busy = true;
    if (previewBtn) previewBtn.disabled = true;
    if (publishBtn) publishBtn.disabled = true;
    if (rollbackBtn) rollbackBtn.disabled = true;
    if (statusLine) statusLine.textContent = "正在原子回滚线上预测包至目标稳定版本…";

    try {
      const csrfToken = await ensureCsrfToken();
      const result = await api("data/ops/evidence-calibration/release/rollback", {
        method: "POST",
        headers: { "X-CSRF-Token": csrfToken },
        body: JSON.stringify({
          target_release_id: targetReleaseId,
          region: releaseState.region || "西安",
          reference_year: Number(releaseState.referenceYear) || 2026,
          reason: (reason || "").trim(),
        }),
      });
      releaseState.lastActionBanner = {
        isError: false,
        title: `已一键回滚至稳定版本：${result.new_release.name}`,
        detail: `已基于目标版本 ${result.rolled_back_to_release_id} 生成不可变恢复版本 ${result.new_release.id}（恢复 ${result.restored_fact_count} 条事实，同步 ${result.synced_calibrated_facts_count} 条校准回写标记，历史版本完整保留）。`,
      };
      notice(`回滚成功：线上预测包已切回目标稳定版本`);
    } catch (error) {
      releaseState.lastActionBanner = {
        isError: true,
        title: "回滚失败（线上版本未改变）",
        detail: error.message || "回滚失败",
      };
      notice(error.message || "回滚预测包失败", true);
    } finally {
      releaseState.busy = false;
      if (previewBtn) previewBtn.disabled = false;
    }
    await runReleasePreview(root, { silentNotice: true });
  }

  function buildReleasePublishPane(root) {
    const kpiArea = el("div", { id: "ecReleaseKpiArea" });
    const bannerHost = el("div", { id: "ecReleaseBannerHost", "aria-live": "polite" });

    const regionInput = el("input", {
      id: "ecReleaseRegion",
      type: "text",
      value: releaseState.region,
      "aria-label": "发布地区",
    });
    regionInput.addEventListener("input", () => {
      releaseState.region = regionInput.value.trim() || "西安";
      releaseState.lastPreview = null;
      const pubBtn = root.querySelector("#ecReleasePublishBtn");
      if (pubBtn) pubBtn.disabled = true;
    });

    const yearInput = el("input", {
      id: "ecReleaseYear",
      type: "number",
      min: "2020",
      max: "2100",
      value: String(releaseState.referenceYear),
      "aria-label": "参考年度",
    });
    yearInput.addEventListener("input", () => {
      releaseState.referenceYear = Number(yearInput.value) || 2026;
      releaseState.lastPreview = null;
      const pubBtn = root.querySelector("#ecReleasePublishBtn");
      if (pubBtn) pubBtn.disabled = true;
    });

    const admissionSelect = el(
      "select",
      { id: "ecReleaseAdmissionType", "aria-label": "录取路径" },
      el("option", { value: "统招" }, "统招（预测引擎主路径）")
    );
    admissionSelect.value = releaseState.admissionType;
    admissionSelect.addEventListener("change", () => {
      releaseState.admissionType = admissionSelect.value || "统招";
      releaseState.lastPreview = null;
      const pubBtn = root.querySelector("#ecReleasePublishBtn");
      if (pubBtn) pubBtn.disabled = true;
    });

    const includeCCheckbox = el("input", {
      id: "ecReleaseIncludeCMedium",
      type: "checkbox",
      "aria-label": "同时纳入有效多源参考 C 级学校",
    });
    includeCCheckbox.checked = Boolean(releaseState.includeActiveCMedium);
    includeCCheckbox.addEventListener("change", () => {
      releaseState.includeActiveCMedium = Boolean(includeCCheckbox.checked);
      releaseState.lastPreview = null;
      const pubBtn = root.querySelector("#ecReleasePublishBtn");
      if (pubBtn) pubBtn.disabled = true;
      runReleasePreview(root, { silentNotice: true, force: true }).catch((err) => notice(err.message, true));
    });

    const noteInput = el("input", {
      id: "ecReleaseNote",
      type: "text",
      maxlength: "500",
      placeholder: "例如：2026城六区多源交叉验证晋升B级学校首批上线",
      "aria-label": "发布备注",
    });
    noteInput.addEventListener("input", () => {
      releaseState.releaseNote = noteInput.value;
    });

    const rollbackSelect = el(
      "select",
      { id: "ecReleaseRollbackSelect", "aria-label": "回滚目标稳定版本" },
      el("option", { value: "" }, "请先运行发布预演加载历史版本")
    );
    rollbackSelect.disabled = true;
    rollbackSelect.addEventListener("change", () => {
      releaseState.rollbackTargetId = rollbackSelect.value;
    });

    const previewBtn = el(
      "button",
      {
        type: "button",
        id: "ecReleasePreviewBtn",
        className: "button secondary",
        onClick: () => {
          releaseState.lastActionBanner = null;
          runReleasePreview(root).catch((err) => notice(err.message, true));
        },
      },
      "运行发布预演"
    );

    const publishBtn = el(
      "button",
      {
        type: "button",
        id: "ecReleasePublishBtn",
        className: "button",
        disabled: true,
        onClick: () => {
          const prev = releaseState.lastPreview;
          if (!prev || !prev.can_publish) return;
          const noteText = (releaseState.releaseNote || "").trim() || "（未填写备注）";
          openSafeConfirmDialog({
            title: "二次确认：发布新版线上预测包",
            messageLines: [
              `地区与年度：${prev.region} · ${prev.reference_year} 年（${prev.admission_type}）`,
              `本次候选构成：高可信 B/A 级 ${prev.eligible_high_confidence_count ?? prev.eligible_count} 校 + 多源参考 C 级 ${prev.eligible_c_medium_count ?? 0} 校 = 共 ${prev.eligible_count} 校（本次变更 ${prev.changed_count} 校：新增 ${prev.added_count} 校、更新 ${prev.updated_count} 校），完整保留既有 ${prev.preserved_summary.total_preserved_facts} 条其他学校、一分一段曲线与政策/计划事实。`,
              `硬门禁已 100% 拦截 ${(prev.intercepted_counts && prev.intercepted_counts.total_intercepted) || 0} 条不合格记录（D级/双峰/熔断/降级/旧版绝不入预测包）。`,
              `发布备注：${noteText}`,
            ],
            confirmLabel: "确认原子发布上线",
            onConfirm: () => {
              executeReleasePublish(root).catch((err) => notice(err.message, true));
            },
          });
        },
      },
      "确认发布新版预测包"
    );

    const rollbackBtn = el(
      "button",
      {
        type: "button",
        id: "ecReleaseRollbackBtn",
        className: "button secondary ec-rollback-btn",
        disabled: true,
        onClick: () => {
          const prev = releaseState.lastPreview;
          const targetId = releaseState.rollbackTargetId;
          if (!prev || !targetId) return;
          const targetRel = (prev.rollback_candidates || []).find((r) => r.id === targetId);
          openSafeConfirmDialog({
            title: "二次确认：回滚到上一稳定版",
            messageLines: [
              `当前线上生效版本：${prev.current_release ? `${prev.current_release.name}（${prev.current_release.id}）` : "无"}`,
              `目标回滚稳定版本：${targetRel ? `${targetRel.name}（${targetRel.id}，${targetRel.fact_count} 条事实）` : targetId}`,
              "回滚将以不可变新版本形式原子切换线上生效预测包，所有历史发布记录完整保留。",
            ],
            confirmLabel: "确认回滚到所选稳定版",
            confirmClass: "danger",
            reasonPlaceholder: "例如：发现某校校准口径需复核，先回滚至上一稳定版本",
            onConfirm: (reason) => {
              executeReleaseRollback(root, targetId, reason).catch((err) => notice(err.message, true));
            },
          });
        },
      },
      "回滚到上一稳定版"
    );

    const statusLine = el("p", { id: "ecReleaseStatus", className: "muted", role: "status" });

    const controlPanel = el(
      "section",
      { className: "panel form-panel" },
      el("h3", null, "校准事实预演对比与一键发布到预测包"),
      el(
        "p",
        { className: "muted" },
        "仅允许有效且未熔断的 A_official（映射 official）与 B_high（映射 verified）校准事实进入线上预测包 DataRelease；C_medium、D_low_lead、frozen_anomaly 与 superseded 100% 强制拦截。所有未受影响的学校、一分一段曲线、招生计划与政策完整保留。"
      ),
      el(
        "div",
        { className: "form-stack" },
        el(
          "div",
          { className: "ec-import-grid" },
          el("label", null, "发布地区", regionInput),
          el("label", null, "参考年度", yearInput),
          el("label", null, "录取路径", admissionSelect)
        ),
        el(
          "label",
          { className: "ec-checkbox-row" },
          includeCCheckbox,
          el(
            "span",
            null,
            "同时纳入有效多源参考 C 级学校（保留 observation 口径与区间参考元信息，不作保底锚点；D级/双峰/降级/熔断仍 100% 拦截）"
          )
        ),
        el(
          "div",
          { className: "ec-release-action-grid" },
          el("label", null, "本次发布备注（可选）", noteInput),
          el("label", null, "回滚目标稳定版本", rollbackSelect)
        ),
        el("div", { className: "actions" }, previewBtn, publishBtn, rollbackBtn),
        statusLine
      )
    );

    const diffHost = el("div", { id: "ecReleaseDiffHost", "aria-live": "polite" });
    return el(
      "div",
      { id: "ecReleasePublishPane", hidden: true },
      kpiArea,
      bannerHost,
      controlPanel,
      diffHost
    );
  }

  function switchEcSubTab(root, tabName) {
    ecState.activeTab = tabName;
    const tabs = root.querySelectorAll("[data-ec-tab]");
    for (const btn of tabs) {
      const active = btn.dataset.ecTab === tabName;
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    }
    const factsPane = root.querySelector("#ecFactsPane");
    const radarPane = root.querySelector("#ecGapRadarPane");
    const socialPane = root.querySelector("#ecSocialImportPane");
    const releasePane = root.querySelector("#ecReleasePublishPane");
    if (factsPane) factsPane.hidden = tabName !== "facts";
    if (radarPane) radarPane.hidden = tabName !== "gap-radar";
    if (socialPane) socialPane.hidden = tabName !== "social-import";
    if (releasePane) releasePane.hidden = tabName !== "release-publish";
    if (tabName === "facts") {
      loadEvidenceCalibration(ecState.page).catch((err) => notice(err.message, true));
    } else if (tabName === "gap-radar") {
      loadGapRadar().catch((err) => notice(err.message, true));
    } else if (tabName === "release-publish") {
      runReleasePreview(root, { silentNotice: true }).catch((err) => notice(err.message, true));
    }
  }

  function ensureShell(root) {
    if (ecState.initialized && root.querySelector("#ecKpiArea")) return;
    ecState.initialized = true;

    const intro = el(
      "div",
      { className: "school-library-heading" },
      el(
        "div",
        null,
        el("h2", null, "证据与校准工作台"),
        el(
          "p",
          { className: "muted" },
          "汇总西安城六区多源原始证据、5 步自动交叉验证结果、「数据缺口雷达」补采靶点、「社媒线索导入」抽提重算，以及 A/B 级校准事实经预演对比「发布到预测包」全链路闭环。"
        )
      )
    );

    const subTabs = el(
      "div",
      { className: "workspace-tabs ec-subtabs", role: "tablist", "aria-label": "证据与校准子视图" },
      el(
        "button",
        {
          type: "button",
          className: "workspace-tab",
          dataset: { ecTab: "facts" },
          "aria-pressed": "true",
          onClick: () => switchEcSubTab(root, "facts"),
        },
        "校准明细"
      ),
      el(
        "button",
        {
          type: "button",
          className: "workspace-tab",
          dataset: { ecTab: "gap-radar" },
          "aria-pressed": "false",
          onClick: () => switchEcSubTab(root, "gap-radar"),
        },
        "数据缺口雷达"
      ),
      el(
        "button",
        {
          type: "button",
          className: "workspace-tab",
          dataset: { ecTab: "social-import" },
          "aria-pressed": "false",
          onClick: () => switchEcSubTab(root, "social-import"),
        },
        "社媒线索导入"
      ),
      el(
        "button",
        {
          type: "button",
          className: "workspace-tab",
          dataset: { ecTab: "release-publish" },
          "aria-pressed": "false",
          onClick: () => switchEcSubTab(root, "release-publish"),
        },
        "发布到预测包"
      )
    );

    // ---- Pane 1: Calibrated Facts Overview (P1-4) ----
    const kpiArea = el("div", { id: "ecKpiArea" });

    const districtSelect = el("select", { id: "ecDistrictFilter", "aria-label": "行政区筛选" });
    const gradeSelect = el("select", { id: "ecGradeFilter", "aria-label": "置信度筛选" });
    const conflictSelect = el("select", { id: "ecConflictFilter", "aria-label": "冲突状态筛选" });
    const admissionSelect = el("select", { id: "ecAdmissionFilter", "aria-label": "录取路径筛选" });
    const queryInput = el("input", {
      id: "ecQueryInput",
      type: "search",
      placeholder: "输入学校名称或招生代码",
      "aria-label": "校名或代码搜索",
    });

    const filterForm = el(
      "form",
      { id: "ecFilterForm", className: "data-filter ec-filters" },
      el("label", null, "行政区", districtSelect),
      el("label", null, "置信度等级", gradeSelect),
      el("label", null, "冲突状态", conflictSelect),
      el("label", null, "录取路径", admissionSelect),
      el("label", null, "学校名称 / 代码", queryInput),
      el(
        "div",
        { className: "actions" },
        el("button", { type: "submit", className: "button query" }, "查询"),
        el("button", { type: "button", id: "ecResetFilter", className: "button text-action" }, "重置")
      )
    );

    filterForm.addEventListener("submit", (event) => {
      event.preventDefault();
      ecState.district = districtSelect.value;
      ecState.confidenceGrade = gradeSelect.value;
      ecState.conflictStatus = conflictSelect.value;
      ecState.admissionType = admissionSelect.value;
      ecState.q = queryInput.value.trim();
      ecState.page = 1;
      loadEvidenceCalibration(1).catch((err) => notice(err.message, true));
    });

    filterForm.querySelector("#ecResetFilter").addEventListener("click", () => {
      ecState.district = "";
      ecState.confidenceGrade = "";
      ecState.conflictStatus = "";
      ecState.admissionType = "";
      ecState.q = "";
      ecState.page = 1;
      districtSelect.value = "";
      gradeSelect.value = "";
      conflictSelect.value = "";
      admissionSelect.value = "";
      queryInput.value = "";
      loadEvidenceCalibration(1).catch((err) => notice(err.message, true));
    });

    const summaryLine = el("p", { id: "ecTableSummary", className: "muted ec-summary", role: "status" });
    const tableHost = el("div", { id: "ecTableHost", "aria-live": "polite" });
    const tablePanel = el("section", { className: "school-table-panel" }, filterForm, summaryLine, tableHost);
    const factsPane = el("div", { id: "ecFactsPane" }, kpiArea, tablePanel);

    // ---- Pane 2: Data Gap Radar (P2-2) ----
    const radarKpiArea = el("div", { id: "ecRadarKpiArea" });
    const radarDistrictPanel = el(
      "section",
      { className: "school-table-panel ec-radar-district-panel" },
      el(
        "div",
        { className: "ec-panel-toolbar" },
        el(
          "div",
          null,
          el("h3", null, "按行政区数据缺口汇总"),
          el("p", { className: "muted" }, "点击任意行政区行，快速下钻该区逐校补采优先队列。")
        )
      ),
      el("div", { id: "ecRadarDistrictHost", "aria-live": "polite" })
    );

    const radarDistrictSelect = el("select", { id: "ecRadarDistrictFilter", "aria-label": "缺口雷达行政区筛选" });
    const radarGapTypeSelect = el("select", { id: "ecRadarGapTypeFilter", "aria-label": "缺口类型筛选" });
    const radarPrioritySelect = el("select", { id: "ecRadarPriorityFilter", "aria-label": "补采优先级筛选" });
    const radarAdmissionSelect = el("select", { id: "ecRadarAdmissionFilter", "aria-label": "缺口雷达录取路径" });
    const radarQueryInput = el("input", {
      id: "ecRadarQueryInput",
      type: "search",
      placeholder: "输入学校名称、代码或建议关键词",
      "aria-label": "缺口队列搜索",
    });

    const radarFilterForm = el(
      "form",
      { id: "ecRadarFilterForm", className: "data-filter ec-filters" },
      el("label", null, "行政区", radarDistrictSelect),
      el("label", null, "缺口类型", radarGapTypeSelect),
      el("label", null, "补采优先级", radarPrioritySelect),
      el("label", null, "录取路径", radarAdmissionSelect),
      el("label", null, "校名 / 代码搜索", radarQueryInput),
      el(
        "div",
        { className: "actions" },
        el("button", { type: "submit", className: "button query" }, "筛选"),
        el("button", { type: "button", id: "ecRadarResetFilter", className: "button text-action" }, "重置"),
        el(
          "button",
          {
            type: "button",
            id: "ecExportGapCsv",
            className: "button secondary",
            onClick: () => exportGapRadarCsv(),
          },
          "导出 CSV 缺口清单"
        ),
        el(
          "button",
          {
            type: "button",
            id: "ecExportGapJson",
            className: "button secondary",
            onClick: () => exportGapRadarJson(),
          },
          "导出 JSON"
        )
      )
    );

    radarFilterForm.addEventListener("submit", (event) => {
      event.preventDefault();
      radarState.district = radarDistrictSelect.value;
      radarState.gapType = radarGapTypeSelect.value;
      radarState.priority = radarPrioritySelect.value;
      radarState.admissionType = radarAdmissionSelect.value || "统招";
      radarState.q = radarQueryInput.value.trim();
      loadGapRadar().catch((err) => notice(err.message, true));
    });

    radarFilterForm.querySelector("#ecRadarResetFilter").addEventListener("click", () => {
      radarState.district = "";
      radarState.gapType = "";
      radarState.priority = "";
      radarState.admissionType = "统招";
      radarState.q = "";
      radarDistrictSelect.value = "";
      radarGapTypeSelect.value = "";
      radarPrioritySelect.value = "";
      radarAdmissionSelect.value = "统招";
      radarQueryInput.value = "";
      loadGapRadar().catch((err) => notice(err.message, true));
    });

    const radarSummaryLine = el("p", { id: "ecRadarSummary", className: "muted ec-summary", role: "status" });
    const radarQueueHost = el("div", { id: "ecRadarQueueHost", "aria-live": "polite" });
    const radarQueuePanel = el(
      "section",
      { className: "school-table-panel ec-radar-queue-panel" },
      el(
        "div",
        { className: "ec-panel-toolbar" },
        el(
          "div",
          null,
          el("h3", null, "逐校补采优先队列"),
          el("p", { className: "muted" }, "按补采紧急度排序：P0 紧急缺证/异常冻结 → P1 单源/双峰/离群 → P2 补足独立 L2 样本冲 B 级。")
        )
      ),
      radarFilterForm,
      radarSummaryLine,
      radarQueueHost
    );

    const radarPane = el(
      "div",
      { id: "ecGapRadarPane", hidden: true },
      radarKpiArea,
      radarDistrictPanel,
      radarQueuePanel
    );

    const socialImportPane = buildSocialImportPane(root);
    const releasePublishPane = buildReleasePublishPane(root);

    root.replaceChildren(intro, subTabs, factsPane, radarPane, socialImportPane, releasePublishPane);
  }

  function renderFactsTable(host, data) {
    const kpis = data.kpis || {};
    const items = data.items || [];

    if (!items.length) {
      const activeFacts = kpis.active_calibrated_fact_count || 0;
      const rawTotal = kpis.raw_evidence_total || 0;
      let titleText = "暂无符合筛选条件的校准事实";
      let descText = "请调整区县、置信度、冲突状态或校名关键词筛选条件，或点击「重置」查看全部校准事实。";
      if (activeFacts === 0 && rawTotal === 0) {
        titleText = "暂无证据与校准数据";
        descText =
          "当前数据库中的 raw_admission_evidence 与 calibrated_admission_fact 为空。请在服务端显式传入 --database-url 与 --repo-root 执行幂等导入脚本 scripts/seed_p1_pilot_to_db.py 后刷新查看 27 校试点结果。";
      } else if (activeFacts === 0 && rawTotal > 0) {
        titleText = "已有原始证据，但暂无有效校准事实";
        descText = `当前已入库 ${rawTotal} 条原始证据，但尚未生成有效的校准事实。请在服务端执行 scripts/seed_p1_pilot_to_db.py 完成 5 步交叉验证校准后刷新页面。`;
      }
      const emptyBox = el(
        "div",
        { className: "ec-empty-state" },
        el("strong", null, titleText),
        el("p", { className: "muted" }, descText)
      );
      host.replaceChildren(emptyBox);
      return;
    }

    const headers = [
      "学校 / 行政区",
      "四要素口径",
      "校准区间（安全展示）",
      "置信度等级",
      "有效独立样本 N_eff",
      "冲突与保底护栏",
      "自动剔除离群",
      "更新时间 / 明细",
    ];

    const theadRow = el("tr", null, headers.map((h) => el("th", { scope: "col" }, h)));
    const tbody = el("tbody");

    for (const item of items) {
      const schoolCell = el(
        "td",
        null,
        el("strong", null, item.school_name || "未命名学校"),
        el(
          "div",
          { className: "muted" },
          [item.school_code || "无代码", item.campus || "", item.district || "未分区"]
            .filter(Boolean)
            .join(" · ")
        ),
        item.plan_district && item.district && item.plan_district !== item.district
          ? el("div", { className: "ec-subnote" }, `招生计划归属：${item.plan_district}`)
          : null
      );

      const tags = (item.caliber_tags && item.caliber_tags.tags) || [
        `${item.reference_year}年`,
        item.admission_type,
        item.full_mark_label,
        item.confidence_label,
      ];
      const caliberCell = el(
        "td",
        null,
        el("div", { className: "ec-tag-list" }, [
          el("span", { className: "ec-tag" }, tags[0] || `${item.reference_year}年`),
          el("span", { className: "ec-tag" }, tags[1] || item.admission_type || "未知"),
          el("span", { className: "ec-tag" }, tags[2] || item.full_mark_label || "满分待核"),
        ]),
        el("div", { className: "muted" }, item.batch || "")
      );

      let scorePrimary = item.display_score_text;
      if (!scorePrimary) {
        scorePrimary =
          item.display_value_mode === "hidden_unverified"
            ? "已隐藏确定线（待验证）"
            : "暂无区间";
      }
      const intervalCell = el(
        "td",
        null,
        el(
          "strong",
          { className: item.display_value_mode === "hidden_unverified" ? "muted" : "" },
          scorePrimary
        ),
        item.display_rank_text
          ? el("div", { className: "muted" }, `对应位次：${item.display_rank_text}`)
          : item.display_value_mode === "interval_only"
            ? el("div", { className: "muted" }, "C 级仅展示区间")
            : null
      );

      const gradeCell = el(
        "td",
        null,
        makeBadge(item.confidence_label || GRADE_LABELS[item.confidence_grade] || "线索待验证", GRADE_CLASS[item.confidence_grade]),
        el("div", { className: "muted" }, `最高层级 ${item.highest_evidence_tier || "L4"}`)
      );

      const sampleCell = el(
        "td",
        null,
        el("strong", null, `N_eff = ${formatNumber(item.effective_independent_samples, 2)}`),
        el(
          "div",
          { className: "muted" },
          `${item.independent_platform_count ?? 0} 平台 · ${item.independent_cluster_count ?? 0} 独立簇 · ${item.raw_post_count ?? 0} 原帖`
        )
      );

      const statusCell = el(
        "td",
        null,
        makeBadge(
          item.conflict_status_label || CONFLICT_LABELS[item.conflict_status] || item.conflict_status,
          CONFLICT_CLASS[item.conflict_status]
        ),
        el(
          "div",
          { className: item.safety_anchor_eligible ? "ec-anchor-ok" : "ec-anchor-blocked" },
          item.safety_anchor_eligible ? "可作保底锚点" : "已拦截保底锚点"
        ),
        item.ranking_excluded
          ? el("div", { className: "ec-subnote ec-danger-text" }, "已排除推荐排序")
          : null
      );

      const outlierCount = item.outlier_evidence_count || 0;
      const outlierCell = el("td");
      if (outlierCount > 0) {
        outlierCell.appendChild(makeBadge(`剔除 ${outlierCount} 条`, "ec-outlier-badge"));
        for (const pv of (item.outlier_preview || []).slice(0, 2)) {
          const scoreLabel = pv.score !== null && pv.score !== undefined ? `${pv.score} 分` : (pv.raw_value || "");
          outlierCell.appendChild(
            el(
              "div",
              { className: "ec-subnote ec-danger-text" },
              `${pv.platform_label || pv.platform} ${scoreLabel}`
            )
          );
        }
      } else {
        outlierCell.appendChild(el("span", { className: "muted" }, "0"));
      }

      const detailBtn = el(
        "button",
        {
          type: "button",
          className: "button text-action",
          onClick: (event) => {
            event.stopPropagation();
            openEvidenceFactDrawer(item.id, event.currentTarget);
          },
        },
        "下钻明细 ›"
      );

      const actionCell = el(
        "td",
        null,
        el("div", { className: "muted" }, formatDate(item.updated_at || item.calibrated_at)),
        detailBtn
      );

      const tr = el(
        "tr",
        {
          className: "ec-clickable-row",
          onClick: (event) => {
            if (event.target.closest("button, a")) return;
            openEvidenceFactDrawer(item.id, detailBtn);
          },
        },
        schoolCell,
        caliberCell,
        intervalCell,
        gradeCell,
        sampleCell,
        statusCell,
        outlierCell,
        actionCell
      );
      tbody.appendChild(tr);
    }

    const table = el(
      "table",
      { className: "school-table workspace-table ec-table" },
      el("thead", null, theadRow),
      tbody
    );
    const scroll = el("div", { className: "school-table-scroll" }, table);

    // Safe DOM pager
    const total = data.total || 0;
    const page = data.page || 1;
    const pageSize = data.page_size || ecState.pageSize;
    const totalPages = Math.max(1, Math.ceil(total / pageSize));
    const pagerDiv = el(
      "div",
      { className: "school-pager" },
      el("span", { className: "muted" }, `共 ${total} 条 · 第 ${page} / ${totalPages} 页`),
      el(
        "div",
        { className: "actions" },
        el(
          "button",
          {
            type: "button",
            className: "button secondary",
            disabled: page <= 1,
            onClick: () => loadEvidenceCalibration(page - 1).catch((err) => notice(err.message, true)),
          },
          "上一页"
        ),
        el(
          "button",
          {
            type: "button",
            className: "button secondary",
            disabled: page >= totalPages,
            onClick: () => loadEvidenceCalibration(page + 1).catch((err) => notice(err.message, true)),
          },
          "下一页"
        )
      )
    );

    host.replaceChildren(scroll, pagerDiv);
  }

  function renderDrawerContent(dialog, detail) {
    const fact = detail.fact;
    const rawEvidence = detail.raw_evidence || [];
    const clusters = detail.clusters || [];
    const audit = detail.audit || {};
    const relatedFacts = detail.related_facts || [];

    const headerTitle = el("h2", null, `${fact.school_name} · ${fact.admission_type}`);
    const metaParts = [
      fact.school_code ? `代码 ${fact.school_code}` : null,
      fact.campus || null,
      fact.district || null,
      fact.plan_district && fact.plan_district !== fact.district ? `计划归属 ${fact.plan_district}` : null,
      `${fact.reference_year}年`,
      fact.batch || null,
      fact.full_mark_label || null,
    ].filter(Boolean);
    const headerMeta = el("p", { className: "muted" }, metaParts.join(" · "));

    const closeBtn = el(
      "button",
      {
        type: "button",
        className: "button text-action",
        onClick: () => dialog.close(),
      },
      "关闭"
    );
    const header = el(
      "header",
      { className: "school-drawer-header" },
      el("div", null, headerTitle, headerMeta),
      closeBtn
    );

    const body = el("div", { className: "school-drawer-body" });

    // Section 1: Summary & Guardrails
    const summarySection = el("section", { className: "panel" });
    const summaryHead = el(
      "div",
      { className: "panel-head" },
      el("h3", null, "校准结果与安全护栏"),
      makeBadge(fact.confidence_label || fact.confidence_grade, GRADE_CLASS[fact.confidence_grade])
    );
    summarySection.appendChild(summaryHead);

    const dl = el("dl", { className: "call-detail ec-detail-dl" });
    const summaryPairs = [
      [
        "展示口径",
        fact.display_score_text ||
          (fact.display_value_mode === "hidden_unverified" ? "已隐藏确定线（线索待验证）" : "—"),
      ],
      ["位次参考", fact.display_rank_text || "—"],
      [
        "样本充分性",
        `N_eff = ${formatNumber(fact.effective_independent_samples, 2)}（${fact.independent_platform_count} 个独立平台 · ${fact.independent_cluster_count} 个独立簇 · ${fact.raw_post_count} 条原始记录）`,
      ],
      [
        "离散度 / 冲突状态",
        `${fact.conflict_status_label || fact.conflict_status}` +
          (fact.dispersion_metric !== null && fact.dispersion_metric !== undefined
            ? `（离散度 ${fact.dispersion_metric} 分）`
            : ""),
      ],
      [
        "安全护栏",
        `${fact.safety_anchor_eligible ? "允许作为保底锚点" : "已拦截保底锚点"} · ${fact.can_enter_prediction_model ? "允许参与推荐匹配" : "禁止进入推荐排序"}`,
      ],
      ["校准版本 / 引擎", `${fact.fact_version} · ${fact.engine_version} · ${formatDate(fact.calibrated_at)}`],
    ];
    for (const [k, v] of summaryPairs) {
      dl.appendChild(el("div", null, el("dt", null, k), el("dd", null, v)));
    }
    summarySection.appendChild(dl);

    if (fact.conflict_resolution_note) {
      summarySection.appendChild(el("p", { className: "selection-note ec-note-gap" }, `冲突与裁决说明：${fact.conflict_resolution_note}`));
    }
    if (fact.safety_guardrail_warning) {
      summarySection.appendChild(el("p", { className: "library-missing ec-note-gap" }, fact.safety_guardrail_warning));
    }

    if (relatedFacts.length) {
      const relWrap = el("div", { className: "ec-related-wrap" }, el("span", { className: "muted" }, "该校其他口径校准事实："));
      for (const rf of relatedFacts) {
        relWrap.appendChild(
          el(
            "button",
            {
              type: "button",
              className: "button small secondary",
              onClick: () => loadDetailIntoDialog(dialog, rf.id),
            },
            `${rf.reference_year}年 · ${rf.admission_type}（${rf.confidence_label}）`
          )
        );
      }
      summarySection.appendChild(relWrap);
    }
    body.appendChild(summarySection);

    // Section 2: Raw Multi-Source Evidence Table (with outlier highlight!)
    const rawSection = el("section", { className: "panel" });
    const outlierRows = rawEvidence.filter((r) => r.is_outlier);
    rawSection.appendChild(
      el(
        "div",
        { className: "panel-head" },
        el("h3", null, `原始多源证据对照表（共 ${rawEvidence.length} 条）`),
        outlierRows.length
          ? makeBadge(`含 ${outlierRows.length} 条自动剔除离群值`, "ec-outlier-badge")
          : el("span", { className: "muted" }, "无自动剔除离群值")
      )
    );

    if (!rawEvidence.length) {
      rawSection.appendChild(el("p", { className: "muted" }, "该校准事实暂无关联原始证据记录。"));
    } else {
      const rawHeaders = ["角色", "平台 / 发布方", "层级（原→效）", "原始分值 / 位次", "同源聚类键", "营销风险 / 校验标记"];
      const rawThead = el("tr", null, rawHeaders.map((h) => el("th", { scope: "col" }, h)));
      const rawTbody = el("tbody");

      for (const ev of rawEvidence) {
        const rowClass = ev.is_outlier
          ? "ec-row-outlier"
          : ev.evidence_role === "isolated_l4"
            ? "ec-row-l4"
            : "";
        const roleBadgeClass = ev.is_outlier
          ? "ec-outlier-badge"
          : ev.is_supporting
            ? "approved"
            : "inactive";

        const safeUrl = safeHttpUrl(ev.source_url);
        const platformCell = el(
          "td",
          null,
          el("strong", null, ev.source_platform_label || ev.source_platform),
          ev.publisher ? el("div", { className: "muted" }, ev.publisher) : null,
          el("div", { className: "muted" }, `${ev.author_type_label || ev.author_type} · ${formatDate(ev.publish_time)}`),
          safeUrl
            ? el("a", { href: safeUrl, target: "_blank", rel: "noopener noreferrer", className: "ec-link" }, "查看原文链接")
            : null
        );

        const tierText =
          ev.effective_tier && ev.effective_tier !== ev.source_tier
            ? `${ev.source_tier} → ${ev.effective_tier}`
            : ev.effective_tier || ev.source_tier || "—";
        const tierCell = el(
          "td",
          null,
          el("strong", null, tierText),
          ev.has_primary_artifact ? el("div", { className: "muted" }, "含原始件") : null,
          ev.is_ai_summary_without_source ? el("div", { className: "ec-subnote ec-danger-text" }, "无溯源AI摘要") : null
        );

        let valText = ev.raw_value || "—";
        if (ev.numeric_min !== null && ev.numeric_min !== undefined) {
          valText =
            ev.numeric_max !== null && ev.numeric_max !== undefined && ev.numeric_max !== ev.numeric_min
              ? `${ev.numeric_min}–${ev.numeric_max} 分`
              : `${ev.numeric_min} 分`;
        }
        const rankParts = [];
        if (ev.reported_rank) rankParts.push(`原文位次 ${ev.reported_rank}`);
        if (ev.normalized_rank) rankParts.push(`换算位次 ${ev.normalized_rank}`);
        const valueCell = el(
          "td",
          null,
          el("strong", { className: ev.is_outlier ? "ec-danger-text" : "" }, valText),
          rankParts.length ? el("div", { className: "muted" }, rankParts.join(" · ")) : null
        );

        const clusterCell = el(
          "td",
          null,
          el("span", { className: "mono" }, ev.origin_cluster_key || "—"),
          ev.stale_repost_flag ? el("div", { className: "ec-subnote ec-danger-text" }, "旧年搬运标记") : null
        );

        const flagWrap = el("div", { className: "ec-flag-list" });
        const flags = ev.validation_flag_labels && ev.validation_flag_labels.length
          ? ev.validation_flag_labels
          : ev.validation_flags || [];
        for (const fl of flags) {
          flagWrap.appendChild(el("span", { className: "ec-flag-chip" }, fl));
        }
        const riskCell = el(
          "td",
          null,
          el("div", { className: "muted" }, `营销风险：${formatNumber(ev.marketing_risk_score, 2)}`),
          flags.length ? flagWrap : el("span", { className: "muted" }, "无异常标记")
        );

        rawTbody.appendChild(
          el(
            "tr",
            { className: rowClass },
            el("td", null, makeBadge(ev.evidence_role_label || ev.evidence_role, roleBadgeClass)),
            platformCell,
            tierCell,
            valueCell,
            clusterCell,
            riskCell
          )
        );
      }

      rawSection.appendChild(
        el(
          "div",
          { className: "school-table-scroll ec-table-top" },
          el("table", { className: "school-table workspace-table ec-raw-table" }, el("thead", null, rawThead), rawTbody)
        )
      );
    }
    body.appendChild(rawSection);

    // Section 3: Origin Clusters summary
    if (clusters.length) {
      const clusterSection = el("section", { className: "panel" });
      clusterSection.appendChild(
        el(
          "div",
          { className: "panel-head" },
          el("h3", null, `同源聚类概览（${clusters.length} 个聚类键）`),
          el("span", { className: "muted" }, "同簇多帖按独立簇折算，防刷屏放大")
        )
      );
      const cList = el("div", { className: "ec-cluster-list" });
      for (const cl of clusters) {
        cList.appendChild(
          el(
            "div",
            { className: "ec-cluster-item" },
            el("span", { className: "mono" }, cl.origin_cluster_key),
            el(
              "span",
              { className: "muted" },
              `${cl.count} 条原帖 · 有效 ${cl.supporting_count} · ${(cl.platforms || []).join(" / ")}`
            ),
            cl.has_outlier ? makeBadge("含离群值", "ec-outlier-badge") : null
          )
        );
      }
      clusterSection.appendChild(cList);
      body.appendChild(clusterSection);
    }

    // Section 4: Cross-Validation Checks & 5-Step Audit Log
    const auditSection = el("section", { className: "panel" });
    auditSection.appendChild(
      el(
        "div",
        { className: "panel-head" },
        el("h3", null, "5 步自动交叉验证审计日志"),
        el("span", { className: "muted" }, "每一步计算与过滤均可追溯")
      )
    );

    const checks = audit.cross_validation_checks_list || [];
    if (checks.length) {
      const checksBox = el("div", { className: "ec-checks-grid" });
      for (const chk of checks) {
        const chkClass =
          chk.status === "passed"
            ? "approved"
            : chk.status === "warning"
              ? "pending_review"
              : chk.status === "failed"
                ? "rejected"
                : "inactive";
        checksBox.appendChild(
          el(
            "div",
            { className: "ec-check-card" },
            el("div", { className: "item-title-row" }, el("strong", null, chk.check_label || chk.check_name), makeBadge(chk.status_label || chk.status, chkClass)),
            el("p", { className: "muted" }, chk.detail || "—")
          )
        );
      }
      auditSection.appendChild(checksBox);
    }

    const steps = audit.step_audit_log || [];
    if (!steps.length) {
      auditSection.appendChild(el("p", { className: "muted" }, "暂无 5 步审计日志记录。"));
    } else {
      const stepsList = el("ol", { className: "ec-audit-steps" });
      for (const st of steps) {
        const detailsObj = st.details && typeof st.details === "object" && Object.keys(st.details).length ? st.details : null;
        stepsList.appendChild(
          el(
            "li",
            { className: "ec-audit-step" },
            el(
              "div",
              { className: "ec-step-head" },
              el("span", { className: "ec-step-num" }, `Step ${st.step ?? ""}`),
              el("strong", null, st.name || "校准步骤")
            ),
            el("p", null, st.summary || ""),
            detailsObj
              ? el(
                  "details",
                  { className: "ec-step-details" },
                  el("summary", null, "查看步骤参数明细"),
                  el("pre", { className: "technical-json" }, JSON.stringify(detailsObj, null, 2))
                )
              : null
          )
        );
      }
      auditSection.appendChild(stepsList);
    }
    body.appendChild(auditSection);

    dialog.replaceChildren(header, body);
  }

  async function loadDetailIntoDialog(dialog, factId) {
    dialog.setAttribute("aria-busy", "true");
    try {
      const detail = await api(`evidence-calibration/facts/${encodeURIComponent(factId)}`, { cache: "no-store" });
      if (!dialog.isConnected) return;
      renderDrawerContent(dialog, detail);
    } catch (error) {
      const errHeader = el(
        "header",
        { className: "school-drawer-header" },
        el("h2", null, "加载明细失败"),
        el("button", { type: "button", className: "button text-action", onClick: () => dialog.close() }, "关闭")
      );
      const errBody = el("div", { className: "school-drawer-body" }, el("p", { className: "notice error" }, error.message || "请求失败"));
      dialog.replaceChildren(errHeader, errBody);
    } finally {
      dialog.removeAttribute("aria-busy");
    }
  }

  function openEvidenceFactDrawer(factId, opener) {
    const dialog = el("dialog", { className: "school-drawer workspace-drawer ec-drawer", "aria-label": "证据与校准下钻明细" });
    const loadingHeader = el(
      "header",
      { className: "school-drawer-header" },
      el("h2", null, "正在加载校准明细…"),
      el("button", { type: "button", className: "button text-action", onClick: () => dialog.close() }, "关闭")
    );
    const loadingBody = el("div", { className: "school-drawer-body" }, el("p", { className: "muted" }, "正在读取原始多源证据与 5 步交叉验证审计日志…"));
    dialog.append(loadingHeader, loadingBody);
    dialog.addEventListener("close", () => {
      dialog.remove();
      if (opener && opener.isConnected) opener.focus();
    });
    document.body.appendChild(dialog);
    if (typeof dialog.showModal === "function") dialog.showModal();
    loadDetailIntoDialog(dialog, factId);
  }

  function renderRadarKpis(container, summary) {
    const grid = el("div", { className: "metrics ec-metrics" });
    const prio = summary.priority_distribution || {};
    const grade = summary.grade_distribution || {};
    const highConf = (grade.A_official || 0) + (grade.B_high || 0);

    grid.appendChild(
      el(
        "div",
        { className: "metric" },
        el("span", null, `已校准覆盖校数（${summary.reference_year || 2026} ${summary.admission_type || "统招"}）`),
        el("strong", null, `${summary.calibrated_schools ?? 0} / ${summary.citywide_roster_total ?? 116}`),
        el("small", null, `已达 A/B 高置信 ${highConf} 校 · 未达 B 级 ${summary.below_b_count ?? 0} 校`)
      )
    );

    grid.appendChild(
      el(
        "div",
        { className: "metric" },
        el("span", null, "紧急与高优补采靶点（P0 + P1）"),
        el("strong", null, String((prio.P0 || 0) + (prio.P1 || 0))),
        el("small", null, `P0 紧急 ${prio.P0 || 0} 校 · P1 高优 ${prio.P1 || 0} 校 · P2 冲B ${prio.P2 || 0} 校`)
      )
    );

    grid.appendChild(
      el(
        "div",
        { className: "metric" },
        el("span", null, "零证据 / 单源薄弱校"),
        el("strong", null, String((summary.no_2026_evidence_count || 0) + (summary.single_source_count || 0))),
        el(
          "small",
          null,
          `无 ${summary.reference_year || 2026} 有效证据 ${summary.no_2026_evidence_count ?? 0} 校 · 仅单一来源 ${summary.single_source_count ?? 0} 校`
        )
      )
    );

    grid.appendChild(
      el(
        "div",
        { className: "metric" },
        el("span", null, "多源冲突 / 离群异常校"),
        el("strong", null, String(summary.conflict_or_anomaly_count ?? 0)),
        el(
          "small",
          null,
          `双峰/严重冲突/冻结 ${summary.severe_conflict_count ?? 0} 校 · 含离群剔除 ${summary.outlier_school_count ?? 0} 校（共 ${summary.outlier_evidence_total ?? 0} 条）`
        )
      )
    );

    container.replaceChildren(grid);
  }

  function renderRadarDistrictTable(host, districts) {
    if (!districts || !districts.length) {
      host.replaceChildren(
        el(
          "div",
          { className: "ec-empty-state" },
          el("strong", null, "暂无行政区缺口汇总数据"),
          el(
            "p",
            { className: "muted" },
            "请先在服务端运行 scripts/seed_p1_pilot_to_db.py --scope all116 完成全城 116 校入库与交叉验证后刷新。"
          )
        )
      );
      return;
    }

    const headers = [
      "行政区",
      "覆盖 / 已校准校数",
      "A / B / C / D 分布",
      "无 2026 证据",
      "仅单源",
      "未达 B 级",
      "冲突 / 异常校",
      "平均 N_eff",
      "快捷下钻",
    ];
    const thead = el("tr", null, headers.map((h) => el("th", { scope: "col" }, h)));
    const tbody = el("tbody");

    for (const d of districts) {
      const gd = d.grade_distribution || {};
      const isSelected = radarState.district === d.district;
      const selectDistrict = () => {
        radarState.district = isSelected ? "" : d.district;
        const selectEl = document.querySelector("#ecRadarDistrictFilter");
        if (selectEl) selectEl.value = radarState.district;
        loadGapRadar().catch((err) => notice(err.message, true));
      };

      const tr = el(
        "tr",
        {
          className: `ec-clickable-row${isSelected ? " ec-row-selected" : ""}`,
          onClick: (event) => {
            if (event.target.closest("button")) return;
            selectDistrict();
          },
        },
        el(
          "td",
          null,
          el("strong", null, d.district),
          d.p0_count > 0 ? el("div", null, makeBadge(`P0 紧急 ${d.p0_count}`, "ec-prio-p0")) : null
        ),
        el("td", null, `${d.total_schools} / ${d.calibrated_schools} 校`),
        el(
          "td",
          null,
          el(
            "div",
            { className: "ec-pill-row" },
            el("span", { className: "ec-mini-pill ec-grade-a" }, `A:${gd.A_official || 0}`),
            el("span", { className: "ec-mini-pill ec-grade-b" }, `B:${gd.B_high || 0}`),
            el("span", { className: "ec-mini-pill ec-grade-c" }, `C:${gd.C_medium || 0}`),
            el("span", { className: "ec-mini-pill ec-grade-d" }, `D:${gd.D_low_lead || 0}`)
          )
        ),
        el(
          "td",
          null,
          d.no_2026_evidence_count > 0
            ? makeBadge(`${d.no_2026_evidence_count} 校`, "ec-conflict-danger")
            : el("span", { className: "muted" }, "0")
        ),
        el(
          "td",
          null,
          d.single_source_count > 0
            ? makeBadge(`${d.single_source_count} 校`, "ec-grade-c")
            : el("span", { className: "muted" }, "0")
        ),
        el("td", null, `${d.below_b_count} 校`),
        el(
          "td",
          null,
          d.conflict_or_anomaly_count > 0
            ? el(
                "div",
                null,
                makeBadge(`${d.conflict_or_anomaly_count} 校`, "ec-conflict-warn"),
                el(
                  "div",
                  { className: "ec-subnote" },
                  `冲突/冻结 ${d.severe_conflict_count} · 离群 ${d.outlier_school_count} 校`
                )
              )
            : el("span", { className: "muted" }, "0")
        ),
        el("td", null, formatNumber(d.avg_n_eff, 2)),
        el(
          "td",
          null,
          el(
            "button",
            {
              type: "button",
              className: "button text-action",
              onClick: (event) => {
                event.stopPropagation();
                selectDistrict();
              },
            },
            isSelected ? "取消筛选" : "仅看本区 ›"
          )
        )
      );
      tbody.appendChild(tr);
    }

    host.replaceChildren(
      el(
        "div",
        { className: "school-table-scroll" },
        el("table", { className: "school-table workspace-table ec-table" }, el("thead", null, thead), tbody)
      )
    );
  }

  function renderRadarQueueTable(host, data) {
    const items = data.items || [];
    if (!items.length) {
      host.replaceChildren(
        el(
          "div",
          { className: "ec-empty-state" },
          el("strong", null, "当前筛选条件下暂无缺口学校"),
          el("p", { className: "muted" }, "可调整行政区、缺口类型、优先级或搜索词，或点击「重置」查看全部学校。")
        )
      );
      return;
    }

    const headers = [
      "优先级",
      "学校 / 行政区",
      "当前置信度与样本",
      "距 B 级高置信差额",
      "缺口与异常标记",
      "下一步建议补采动作",
      "下钻",
    ];
    const thead = el("tr", null, headers.map((h) => el("th", { scope: "col" }, h)));
    const tbody = el("tbody");

    for (const item of items) {
      const prioCell = el(
        "td",
        null,
        makeBadge(item.priority_level || "OK", PRIORITY_CLASS[item.priority_level] || "ec-prio-ok"),
        el("div", { className: "ec-subnote" }, `紧急度 ${item.priority_score ?? 0}`)
      );

      const schoolCell = el(
        "td",
        null,
        el("strong", null, item.school_name || "未命名学校"),
        el(
          "div",
          { className: "muted" },
          [item.school_code || "无代码", item.campus || "", item.district || "未分区", item.batch || ""]
            .filter(Boolean)
            .join(" · ")
        ),
        item.plan_district && item.district && item.plan_district !== item.district
          ? el("div", { className: "ec-subnote" }, `计划归属：${item.plan_district}`)
          : null
      );

      const sampleCell = el(
        "td",
        null,
        makeBadge(item.confidence_label || GRADE_LABELS[item.confidence_grade] || item.confidence_grade, GRADE_CLASS[item.confidence_grade]),
        el(
          "div",
          { className: "ec-subnote" },
          `N_eff=${formatNumber(item.effective_independent_samples, 2)} · ${item.independent_platform_count ?? 0}平台 · ${item.inlier_l2_clusters ?? 0}条L2`
        ),
        (item.existing_platform_labels || []).length
          ? el("div", { className: "ec-subnote" }, `已有：${item.existing_platform_labels.join(" / ")}`)
          : el("div", { className: "ec-subnote ec-danger-text" }, "暂无 2026 有效渠道")
      );

      const gapDeltaCell = el("td");
      if (item.confidence_grade === "A_official" || item.confidence_grade === "B_high") {
        gapDeltaCell.appendChild(makeBadge("已达高置信", "ec-conflict-ok"));
      } else {
        gapDeltaCell.appendChild(
          el("strong", null, `差 ${item.l2_needed_for_b_high ?? 0} 条独立 L2`)
        );
        if (item.platforms_needed_for_b_high > 0) {
          gapDeltaCell.appendChild(
            el("div", { className: "ec-subnote ec-danger-text" }, `差 ${item.platforms_needed_for_b_high} 个独立平台`)
          );
        }
        gapDeltaCell.appendChild(
          el(
            "div",
            { className: "ec-subnote" },
            `混合路径差 ${item.l2_needed_for_b_mixed ?? 0} L2 + ${formatNumber(item.n_eff_needed_for_b_mixed, 1)} N_eff`
          )
        );
      }

      const tagsWrap = el("div", { className: "ec-flag-list" });
      for (const gt of item.gap_types || []) {
        tagsWrap.appendChild(makeBadge(GAP_TYPE_LABELS[gt] || gt, GAP_TYPE_CLASS[gt] || ""));
      }
      const conflictCell = el(
        "td",
        null,
        tagsWrap,
        el(
          "div",
          { className: "ec-subnote" },
          `冲突状态：${item.conflict_status_label || item.conflict_status}` +
            (item.dispersion_metric !== null && item.dispersion_metric !== undefined
              ? `（离散 ${item.dispersion_metric} 分）`
              : "")
        ),
        item.outlier_evidence_count > 0
          ? el(
              "div",
              { className: "ec-subnote ec-danger-text" },
              `已自动剔除 ${item.outlier_evidence_count} 条离群值`
            )
          : null
      );

      const channelWrap = el("div", { className: "ec-flag-list" });
      for (const ch of item.missing_channels || []) {
        channelWrap.appendChild(el("span", { className: "ec-tag" }, `缺 ${ch}`));
      }
      const actionCell = el(
        "td",
        { className: "ec-action-col" },
        el("div", null, item.recommended_action_summary || "—"),
        (item.missing_channels || []).length ? channelWrap : null
      );

      const detailBtn = el(
        "button",
        {
          type: "button",
          className: "button text-action",
          onClick: (event) => {
            event.stopPropagation();
            openEvidenceFactDrawer(item.fact_id, event.currentTarget);
          },
        },
        "下钻明细 ›"
      );

      const rowClass =
        item.priority_level === "P0"
          ? "ec-clickable-row ec-row-outlier"
          : "ec-clickable-row";

      tbody.appendChild(
        el(
          "tr",
          {
            className: rowClass,
            onClick: (event) => {
              if (event.target.closest("button, a")) return;
              openEvidenceFactDrawer(item.fact_id, detailBtn);
            },
          },
          prioCell,
          schoolCell,
          sampleCell,
          gapDeltaCell,
          conflictCell,
          actionCell,
          el("td", null, detailBtn)
        )
      );
    }

    host.replaceChildren(
      el(
        "div",
        { className: "school-table-scroll" },
        el("table", { className: "school-table workspace-table ec-table ec-radar-table" }, el("thead", null, thead), tbody)
      )
    );
  }

  async function loadGapRadar() {
    const root = document.querySelector("#evidenceCalibrationWorkspace");
    if (!root) return;
    ensureShell(root);

    if (radarState.controller) radarState.controller.abort();
    const controller = typeof AbortController === "function" ? new AbortController() : null;
    radarState.controller = controller;

    const params = new URLSearchParams({
      admission_type: radarState.admissionType || "统招",
      reference_year: "2026",
    });
    if (radarState.district) params.set("district", radarState.district);
    if (radarState.gapType) params.set("gap_type", radarState.gapType);
    if (radarState.priority) params.set("priority", radarState.priority);
    if (radarState.q) params.set("q", radarState.q);

    const queueHost = root.querySelector("#ecRadarQueueHost");
    const summaryLine = root.querySelector("#ecRadarSummary");
    if (queueHost) queueHost.setAttribute("aria-busy", "true");

    try {
      const data = await api(`evidence-calibration/gap-radar?${params.toString()}`, {
        cache: "no-store",
        ...(controller ? { signal: controller.signal } : {}),
      });
      if (controller && controller.signal.aborted) return;

      radarState.lastData = data;
      radarState.loaded = true;

      const filters = data.filters || {};
      renderRadarKpis(root.querySelector("#ecRadarKpiArea"), data.summary || {});
      renderRadarDistrictTable(root.querySelector("#ecRadarDistrictHost"), data.districts || []);
      populateSelect(
        root.querySelector("#ecRadarDistrictFilter"),
        filters.districts || [],
        radarState.district,
        "全部行政区"
      );
      populateSelect(
        root.querySelector("#ecRadarGapTypeFilter"),
        filters.gap_types || GAP_TYPE_ORDER.map((k) => ({ value: k, label: GAP_TYPE_LABELS[k] })),
        radarState.gapType,
        "全部缺口类型"
      );
      populateSelect(
        root.querySelector("#ecRadarPriorityFilter"),
        filters.priorities || PRIORITY_ORDER.map((k) => ({ value: k, label: PRIORITY_LABELS[k] })),
        radarState.priority,
        "全部优先级"
      );
      populateSelect(
        root.querySelector("#ecRadarAdmissionFilter"),
        filters.admission_types || ["统招"],
        radarState.admissionType,
        "统招（默认）"
      );

      if (summaryLine) {
        const totalSchools = (data.summary && data.summary.total_schools) || 0;
        summaryLine.textContent = `当前筛选命中 ${data.total ?? 0} 所学校（库内 ${radarState.admissionType || "统招"} 共 ${totalSchools} 校）。支持一键导出 CSV / JSON 缺口清单用于定向补采。`;
      }
      renderRadarQueueTable(queueHost, data);
    } catch (error) {
      if (controller && controller.signal.aborted) return;
      if (queueHost) {
        queueHost.replaceChildren(el("p", { className: "notice error" }, error.message || "加载数据缺口雷达失败"));
      }
    } finally {
      if (radarState.controller === controller) radarState.controller = null;
      if (queueHost) queueHost.removeAttribute("aria-busy");
    }
  }

  async function loadEvidenceCalibration(page) {
    const root = document.querySelector("#evidenceCalibrationWorkspace");
    if (!root) return;
    ensureShell(root);
    if (typeof page === "number" && page >= 1) ecState.page = page;

    if (ecState.activeTab === "gap-radar") {
      await loadGapRadar();
      return;
    }
    if (ecState.activeTab === "social-import") {
      return;
    }
    if (ecState.activeTab === "release-publish") {
      await runReleasePreview(root, { silentNotice: true });
      return;
    }

    if (ecState.controller) ecState.controller.abort();
    const controller = typeof AbortController === "function" ? new AbortController() : null;
    ecState.controller = controller;

    const params = new URLSearchParams({
      page: String(ecState.page),
      page_size: String(ecState.pageSize),
    });
    if (ecState.district) params.set("district", ecState.district);
    if (ecState.confidenceGrade) params.set("confidence_grade", ecState.confidenceGrade);
    if (ecState.conflictStatus) params.set("conflict_status", ecState.conflictStatus);
    if (ecState.admissionType) params.set("admission_type", ecState.admissionType);
    if (ecState.q) params.set("q", ecState.q);

    const host = root.querySelector("#ecTableHost");
    const summaryLine = root.querySelector("#ecTableSummary");
    if (host) host.setAttribute("aria-busy", "true");

    try {
      const data = await api(`evidence-calibration/overview?${params.toString()}`, {
        cache: "no-store",
        ...(controller ? { signal: controller.signal } : {}),
      });
      if (controller && controller.signal.aborted) return;

      const filters = data.filters || {};
      renderKpis(root.querySelector("#ecKpiArea"), data.kpis || {}, filters);
      populateSelect(root.querySelector("#ecDistrictFilter"), filters.districts || [], ecState.district, "全部行政区");
      populateSelect(
        root.querySelector("#ecGradeFilter"),
        filters.confidence_grades || GRADE_ORDER.map((k) => ({ value: k, label: GRADE_LABELS[k] })),
        ecState.confidenceGrade,
        "全部置信度"
      );
      populateSelect(
        root.querySelector("#ecConflictFilter"),
        filters.conflict_statuses || CONFLICT_ORDER.map((k) => ({ value: k, label: CONFLICT_LABELS[k] })),
        ecState.conflictStatus,
        "全部冲突状态"
      );
      populateSelect(root.querySelector("#ecAdmissionFilter"), filters.admission_types || [], ecState.admissionType, "全部录取路径");

      const activeTotal = (data.kpis && data.kpis.active_calibrated_fact_count) || 0;
      if (summaryLine) {
        summaryLine.textContent = `当前筛选命中 ${data.total ?? 0} 条校准事实（库内有效校准事实共 ${activeTotal} 条）。点击任意行查看原始多源证据与 5 步交叉验证审计。`;
      }
      renderFactsTable(host, data);
    } catch (error) {
      if (controller && controller.signal.aborted) return;
      if (host) {
        host.replaceChildren(el("p", { className: "notice error" }, error.message || "加载证据与校准看板失败"));
      }
    } finally {
      if (ecState.controller === controller) ecState.controller = null;
      if (host) host.removeAttribute("aria-busy");
    }
  }

  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("hashchange", () => {
      if (hasPendingEvidenceBookmarkletImport() && typeof state !== "undefined" && state.operatorRole) {
        consumeEvidenceBookmarkletImport({ role: state.operatorRole });
      }
    });
  }

  window.loadEvidenceCalibration = loadEvidenceCalibration;
  window.loadGapRadar = loadGapRadar;
  window.hasPendingEvidenceBookmarkletImport = hasPendingEvidenceBookmarkletImport;
  window.consumeEvidenceBookmarkletImport = consumeEvidenceBookmarkletImport;
  window.__ecParseSocialUploadText = parseSocialUploadText;
  window.__ecBookmarklet = {
    MAX_TEXT_CHARS: BOOKMARKLET_MAX_TEXT_CHARS,
    MAX_URL_LENGTH: BOOKMARKLET_MAX_URL_LENGTH,
    MAX_TITLE_CHARS: BOOKMARKLET_MAX_TITLE_CHARS,
    resolveOpsBase: resolveBookmarkletOpsBase,
    inferPlatformFromHost,
    buildBookmarkletCode,
    parseImportParams: parseBookmarkletImportParams,
    clearUrlParams: clearBookmarkletUrlParams,
    consumeImport: consumeEvidenceBookmarkletImport,
  };
})();
