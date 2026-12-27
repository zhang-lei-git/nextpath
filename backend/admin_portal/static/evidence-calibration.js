// Read-only Evidence & Calibration dashboard for /ops/ (P1-4).
// Strictly uses safe DOM creation (document.createElement / textContent) to prevent XSS.

(function () {
  const ecState = {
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

  function ensureShell(root) {
    if (ecState.initialized && root.querySelector("#ecKpiArea")) return;
    ecState.initialized = true;

    const intro = el(
      "div",
      { className: "school-library-heading" },
      el(
        "div",
        null,
        el("h2", null, "证据与校准只读看板"),
        el(
          "p",
          { className: "muted" },
          "汇总原始多源证据、5 步自动交叉验证结果、置信度分级、有效独立样本量 N_eff、同源聚类与自动剔除离群值。只读展示，不影响线上预测与发布数据。"
        )
      )
    );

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

    root.replaceChildren(intro, kpiArea, tablePanel);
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

  async function loadEvidenceCalibration(page) {
    const root = document.querySelector("#evidenceCalibrationWorkspace");
    if (!root) return;
    ensureShell(root);
    if (typeof page === "number" && page >= 1) ecState.page = page;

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

  window.loadEvidenceCalibration = loadEvidenceCalibration;
})();
