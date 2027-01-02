#!/usr/bin/env node
'use strict';

const fs = require('fs');
const path = require('path');
const { validateInput, loadJson } = require('./validate-input');

const SKILL_ROOT = path.resolve(__dirname, '..');
const TEMPLATE_PATH = path.join(SKILL_ROOT, 'skill_assets', 'report-template.html');
const CSS_PATH = path.join(SKILL_ROOT, 'skill_assets', 'report.css');
const CHART_PATH = path.join(SKILL_ROOT, 'skill_assets', 'chart-runtime.js');

const JARGON_PATTERNS = [
  'A_official', 'B_high', 'C_medium', 'D_low_lead',
  '校准区间', '防呆', '保底护栏', '护栏提醒', '保底锚点',
  '多源交叉验证', '多源收敛区间', 'N_eff', '有效独立样本', '独立平台',
  '线索待验证', '待验证线索', '高确定性保底门槛', '严防滑档', '已拦截',
];

function escapeHtml(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function hasInternalJargon(text) {
  return typeof text === 'string' && JARGON_PATTERNS.some(term => text.includes(term));
}

function sanitizeText(text) {
  if (typeof text !== 'string' || !text) return '';
  return text;
}

function cleanParentNote(guardrail, fallbackSchool) {
  if (!guardrail) return '';
  const summary = guardrail.evidence_disclosure?.summary || '';
  if (summary && !hasInternalJargon(summary)) return sanitizeText(summary);
  const caliber = guardrail.caliber_tags || {};
  const year = caliber.reference_year ? `${caliber.reference_year}年` : '近年';
  const type = (!caliber.admission_type || caliber.admission_type === '路径待核实') ? '录取参考' : caliber.admission_type;
  const fullMark = caliber.full_mark_label && !caliber.full_mark_label.includes('待核实') ? ` · ${caliber.full_mark_label}` : '';
  const grade = guardrail.confidence_grade;
  if (grade === 'D_low_lead' || guardrail.display_value_mode === 'hidden_unverified') {
    return '暂缺近年公开分数参考，建议以学校招办当年公布为准。';
  }
  if (grade === 'A_official') {
    return `${year}${type}${fullMark} · 数据来自官方公布，仅供志愿参考，以当年招生政策为准。`;
  }
  if (grade === 'B_high') {
    return `${year}${type}${fullMark} · 数据来自多方公开信息整理，可供参考，建议以学校招办公布为准。`;
  }
  if (grade === 'C_medium') {
    return `${year}${type}${fullMark} · 数据来自多方整理，存在一定波动，建议以学校招办公布为准。`;
  }
  return `${year}${type}${fullMark} · 依据往年公开资料整理，正式填报建议以${fallbackSchool || '学校'}招办当年公布为准。`;
}

function cleanParentTip(text) {
  if (!text) return '';
  if (!hasInternalJargon(text)) return sanitizeText(text);
  return '部分备选学校近年参考存在一定波动，正式填报建议再多备一所历史位次更稳的学校。';
}

function formatRoundedScore(guardrail) {
  if (!guardrail) return '';
  const isC = guardrail.confidence_grade === 'C_medium' || guardrail.display_value_mode === 'interval_only';
  const interval = guardrail.display_interval;
  if (Array.isArray(interval) && interval.length === 2) {
    const a = Number(interval[0]);
    const b = Number(interval[1]);
    if (Number.isFinite(a) && Number.isFinite(b) && a > 0 && b > 0) {
      const loR = Math.round(Math.min(a, b));
      const hiR = Math.round(Math.max(a, b));
      if (isC) return loR === hiR ? `${Math.max(0, loR - 1)}–${hiR + 1} 分` : `${loR}–${hiR} 分`;
      return loR === hiR ? `${loR} 分` : `${loR}–${hiR} 分`;
    }
  }
  if (!isC && Number.isFinite(Number(guardrail.display_point_estimate)) && Number(guardrail.display_point_estimate) > 0) {
    return `${Math.round(Number(guardrail.display_point_estimate))} 分`;
  }
  const raw = typeof guardrail.display_score_text === 'string'
    ? guardrail.display_score_text.replace(/（[^）]*）/g, '').trim()
    : '';
  if (!raw || hasInternalJargon(raw)) return '';
  const mRange = raw.match(/^(\d+(?:\.\d+)?)\s*[–-]\s*(\d+(?:\.\d+)?)\s*分$/);
  if (mRange) {
    const loR = Math.round(Math.min(Number(mRange[1]), Number(mRange[2])));
    const hiR = Math.round(Math.max(Number(mRange[1]), Number(mRange[2])));
    if (isC) return loR === hiR ? `${Math.max(0, loR - 1)}–${hiR + 1} 分` : `${loR}–${hiR} 分`;
    return loR === hiR ? `${loR} 分` : `${loR}–${hiR} 分`;
  }
  const mSingle = raw.match(/^(\d+(?:\.\d+)?)\s*分$/);
  if (mSingle && !isC) return `${Math.round(Number(mSingle[1]))} 分`;
  return raw;
}

function parsePositiveNumber(value) {
  if (value === null || value === undefined || value === '') return null;
  const num = Number(value);
  return Number.isFinite(num) && num > 0 ? num : null;
}

function serializeInlineJson(value) {
  return JSON.stringify(value)
    .replace(/</g, '\\u003c')
    .replace(/>/g, '\\u003e')
    .replace(/&/g, '\\u0026')
    .replace(/\u2028/g, '\\u2028')
    .replace(/\u2029/g, '\\u2029');
}

function roundToHundred(val) {
  const n = parsePositiveNumber(val);
  if (n === null) return null;
  return Math.max(100, Math.round(n / 100) * 100);
}

/* ==================== Static SVG Chart #1: Exam Score Trend ==================== */
function renderTrendSvg(report) {
  const allExams = Array.isArray(report.data?.exams) ? report.data.exams : [];
  const exams = allExams.filter(item => item.total_score !== null && item.total_score !== undefined && item.total_score !== '' && Number.isFinite(Number(item.total_score)));
  const targetBench = report.target_benchmark || report.parent_analysis?.target_benchmark || null;
  const targetScore = targetBench && !targetBench.hide_score
    ? parsePositiveNumber(targetBench.reference_score_mid)
    : null;
  const targetShort = targetBench?.school ? String(targetBench.school).slice(0, 8) : '目标校';
  const fullMark = parsePositiveNumber(report.meta?.fullMark) || 640;

  const w = 320;
  const h = 152;
  const padL = 28;
  const padR = 16;
  const padT = 24;
  const padB = 26;
  const innerW = w - padL - padR;
  const innerH = h - padT - padB;

  if (exams.length <= 1) {
    const score = exams.length === 1 ? Number(exams[0].total_score) : Number(report.meta?.reportedTotal) || 0;
    const label = exams.length === 1 ? String(exams[0].label || '本次考试') : '本次考试';
    const pct = Math.max(4, Math.min(100, (score / fullMark) * 100));
    const barW = (innerW * pct) / 100;
    const tX = targetScore ? padL + Math.max(0, Math.min(1, targetScore / fullMark)) * innerW : null;
    return `<svg id="trendSvg" width="100%" viewBox="0 0 ${w} ${h}" role="img" aria-label="考试总分基准图" xmlns="http://www.w3.org/2000/svg">
      <text x="${padL}" y="22" font-size="11" font-weight="600" fill="#143F43">${escapeHtml(label)} · 实考 ${escapeHtml(score)} / ${escapeHtml(fullMark)} 分</text>
      <rect x="${padL}" y="58" width="${innerW}" height="16" rx="8" fill="#E6EEEC"/>
      <rect x="${padL}" y="58" width="${barW.toFixed(1)}" height="16" rx="8" fill="#16766D"/>
      <text x="${(padL + Math.min(innerW - 24, barW)).toFixed(1)}" y="50" text-anchor="middle" font-size="11" font-weight="700" fill="#143F43">${escapeHtml(score)} 分</text>
      ${tX !== null ? `
        <line x1="${tX.toFixed(1)}" y1="46" x2="${tX.toFixed(1)}" y2="86" stroke="#C2781A" stroke-width="2" stroke-dasharray="3 2"/>
        <text x="${Math.min(w - padR, tX).toFixed(1)}" y="102" text-anchor="end" font-size="10" font-weight="600" fill="#9A5B13">${escapeHtml(targetShort)}参考 ${Math.round(targetScore)} 分</text>
      ` : ''}
      <text x="${padL}" y="128" font-size="10.5" fill="#5C6F6D">继续录入下一次模考后将自动绘制多场折线走势</text>
    </svg>`;
  }

  const scores = exams.map(item => Number(item.total_score));
  const refVals = targetScore ? [...scores, targetScore] : scores;
  const rawMin = Math.min(...refVals);
  const rawMax = Math.max(...refVals);
  const span = Math.max(20, rawMax - rawMin);
  const minY = Math.max(0, Math.floor((rawMin - span * 0.18) / 5) * 5);
  const maxY = Math.min(fullMark, Math.ceil((rawMax + span * 0.18) / 5) * 5);
  const yScale = v => padT + innerH - ((v - minY) / Math.max(1, maxY - minY)) * innerH;
  const step = innerW / Math.max(1, exams.length - 1);
  const pts = exams.map((item, idx) => [padL + idx * step, yScale(Number(item.total_score))]);
  const poly = pts.map(p => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ');
  const area = `${pts[0][0].toFixed(1)},${(padT + innerH).toFixed(1)} ${poly} ${pts[pts.length - 1][0].toFixed(1)},${(padT + innerH).toFixed(1)}`;
  const targetY = targetScore !== null ? yScale(targetScore) : null;

  const pointsMarkup = pts.map((p, idx) => {
    const isLast = idx === pts.length - 1;
    const rawLbl = String(exams[idx].label || `考试${idx + 1}`).replace(/^初三适应性/, '');
    const shortLbl = rawLbl.length > 5 ? rawLbl.slice(-4) : rawLbl;
    return `
      <circle cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="${isLast ? 4.5 : 3.2}" fill="${isLast ? '#143F43' : '#FFFFFF'}" stroke="#16766D" stroke-width="2"/>
      <text x="${p[0].toFixed(1)}" y="${(p[1] - 8).toFixed(1)}" text-anchor="middle" font-size="10" font-weight="${isLast ? '700' : '600'}" fill="#143F43">${Math.round(scores[idx])}</text>
      <text x="${p[0].toFixed(1)}" y="${h - 7}" text-anchor="middle" font-size="9.5" fill="#647674">${escapeHtml(shortLbl)}</text>
    `;
  }).join('');

  return `<svg id="trendSvg" width="100%" viewBox="0 0 ${w} ${h}" role="img" aria-label="历次考试总分走势图" xmlns="http://www.w3.org/2000/svg">
    <defs>
      <linearGradient id="gScoreStatic" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#16766D" stop-opacity="0.22"/>
        <stop offset="100%" stop-color="#16766D" stop-opacity="0.01"/>
      </linearGradient>
    </defs>
    ${targetY !== null ? `
      <line x1="${padL}" y1="${targetY.toFixed(1)}" x2="${w - padR}" y2="${targetY.toFixed(1)}" stroke="#C2781A" stroke-width="1.2" stroke-dasharray="4 3"/>
      <text x="${w - padR}" y="${(targetY - 4).toFixed(1)}" text-anchor="end" font-size="9.5" font-weight="600" fill="#9A5B13">${escapeHtml(targetShort)}参考 ${Math.round(targetScore)} 分</text>
    ` : ''}
    <polygon points="${area}" fill="url(#gScoreStatic)"/>
    <polyline points="${poly}" fill="none" stroke="#16766D" stroke-width="2.2" stroke-linejoin="round"/>
    ${pointsMarkup}
  </svg>`;
}

/* ==================== Static SVG Chart #2: Cultural 6-Subject Score Rates ==================== */
function renderSubjectBarsSvg(report) {
  const cultural = (report.subjects || [])
    .filter(item => item.profile !== false && item.table !== false && item.key !== 'pe' && Number.isFinite(Number(item.finalScore)) && Number(item.max) > 0)
    .map(item => ({
      name: String(item.name || '').replace('道德与法治', '道法'),
      score: Number(item.finalScore),
      max: Number(item.max),
      rate: Math.round((Number(item.finalScore) / Number(item.max)) * 100),
      tone: item.tone || 'mid',
    }))
    .sort((a, b) => b.rate - a.rate || b.max - a.max);

  const w = 320;
  if (!cultural.length) {
    return `<svg id="subjectBarsSvg" width="100%" viewBox="0 0 ${w} 84" role="img" aria-label="文化课得分率概览" xmlns="http://www.w3.org/2000/svg">
      <rect x="8" y="14" width="${w - 16}" height="56" rx="10" fill="#F2F7F5" stroke="#DDE7E3"/>
      <text x="${w / 2}" y="46" text-anchor="middle" font-size="11.5" fill="#5C6F6D">本次仅录入总分，补录各科成绩后展示 6 科得分率图</text>
    </svg>`;
  }

  const rowH = 24;
  const padT = 8;
  const h = padT * 2 + cultural.length * rowH;
  const barX = 46;
  const barW = 176;
  const colorMap = { high: '#16766D', mid: '#C2781A', risk: '#C95142' };

  const rowsMarkup = cultural.map((sub, idx) => {
    const y = padT + idx * rowH;
    const fillW = Math.max(4, Math.min(barW, (barW * sub.rate) / 100));
    const fillColor = colorMap[sub.tone] || '#16766D';
    const scoreTxt = `${sub.score}/${sub.max} (${sub.rate}%)`;
    return `
      <text x="4" y="${y + 13}" font-size="11.5" font-weight="700" fill="#162221">${escapeHtml(sub.name)}</text>
      <rect x="${barX}" y="${y + 6}" width="${barW}" height="8" rx="4" fill="#EBF1EF"/>
      <rect x="${barX}" y="${y + 6}" width="${fillW.toFixed(1)}" height="8" rx="4" fill="${fillColor}"/>
      <text x="${w - 4}" y="${y + 13}" text-anchor="end" font-size="11" font-weight="600" fill="#48605D">${escapeHtml(scoreTxt)}</text>
    `;
  }).join('');

  return `<svg id="subjectBarsSvg" width="100%" viewBox="0 0 ${w} ${h}" role="img" aria-label="文化课 6 科得分率横条图" xmlns="http://www.w3.org/2000/svg">${rowsMarkup}</svg>`;
}

/* ==================== Static SVG Chart #3: Target High School Scale ==================== */
function renderTargetScaleSvg(report) {
  const bench = report.target_benchmark || report.parent_analysis?.target_benchmark || null;
  const scale = bench?.scale || {};
  const reported = parsePositiveNumber(report.meta?.reportedTotal) ?? 540;
  const low = parsePositiveNumber(scale.projected_low) ?? Math.max(0, Math.round(reported - 10));
  const mid = parsePositiveNumber(scale.projected_mid) ?? Math.round(reported);
  const high = parsePositiveNumber(scale.projected_high) ?? Math.round(reported + 10);
  const targetMid = bench && !bench.hide_score ? parsePositiveNumber(scale.target_mid) : null;

  const vals = [low, mid, high];
  if (targetMid !== null) vals.push(targetMid);
  const minS = Math.max(0, Math.floor((Math.min(...vals) - 18) / 5) * 5);
  const maxS = Math.ceil((Math.max(...vals) + 18) / 5) * 5;
  const w = 580;
  const h = 70;
  const padL = 24;
  const padR = 24;
  const innerW = w - padL - padR;
  const x = v => padL + ((v - minS) / Math.max(1, maxS - minS)) * innerW;

  const xL = x(low);
  const xM = x(mid);
  const xH = x(high);
  const xT = targetMid !== null ? x(targetMid) : null;
  const targetLabel = bench?.school
    ? `${bench.school} ${bench.reference_score_text || `${targetMid} 分`}`
    : '';

  return `<svg id="targetScaleSvg" width="100%" viewBox="0 0 ${w} ${h}" role="img" aria-label="目标高中位置刻度条" xmlns="http://www.w3.org/2000/svg">
    <rect x="${padL}" y="31" width="${innerW}" height="8" rx="4" fill="#E6EEEC"/>
    <rect x="${xL.toFixed(1)}" y="31" width="${Math.max(8, xH - xL).toFixed(1)}" height="8" rx="4" fill="#16766D" opacity="0.35"/>
    <circle cx="${xM.toFixed(1)}" cy="35" r="5.5" fill="#143F43" stroke="#FFFFFF" stroke-width="2"/>
    <text x="${Math.max(64, Math.min(w - 64, xM)).toFixed(1)}" y="58" text-anchor="middle" font-size="11" font-weight="700" fill="#143F43">孩子约 ${Math.round(mid)} 分</text>
    ${xT !== null ? `
      <line x1="${xT.toFixed(1)}" y1="21" x2="${xT.toFixed(1)}" y2="45" stroke="#C2781A" stroke-width="2.2"/>
      <circle cx="${xT.toFixed(1)}" cy="21" r="3.5" fill="#C2781A"/>
      <text x="${Math.max(84, Math.min(w - 84, xT)).toFixed(1)}" y="14" text-anchor="middle" font-size="11" font-weight="700" fill="#9A5B13">${escapeHtml(targetLabel)}</text>
    ` : ''}
  </svg>`;
}

function renderHeader(report) {
  const meta = report.meta || {};
  const kpis = (report.glance?.kpis || []).slice(0, 3);
  const examMeta = [meta.examDate, meta.examName].filter(Boolean).join(' · ') || `${meta.year || 2026}`;
  const headline = sanitizeText(report.parent_analysis?.headline || meta.title || '升学分析报告');
  const studentSummary = sanitizeText(meta.studentSummary || meta.admissionLabel || '学生档案');
  const reportedTotal = meta.reportedTotal ?? '';
  const fullMark = meta.fullMark || 640;
  const peStatus = report.pe_status || report.parent_analysis?.pe_status;
  const cultureTotal = Number.isFinite(Number(meta.cultureTotal)) && Number(meta.cultureTotal) > 0 ? Number(meta.cultureTotal) : null;
  const breakdown = cultureTotal && peStatus ? `（文化 ${cultureTotal} + 体育 ${peStatus.score}）` : '';

  const kpiCards = kpis.map(item => `
    <div class="ed-kpi">
      <div class="ed-kpi-lbl">${escapeHtml(sanitizeText(item.label))}</div>
      <div class="ed-kpi-val">${escapeHtml(sanitizeText(item.value))}</div>
      <div class="ed-kpi-sub">${escapeHtml(sanitizeText(item.note))}</div>
    </div>
  `).join('');

  return `<header class="ed-header">
    <div class="ed-top">
      <span>NEXTPATH · 西安中考升学诊断简报（分享版）</span>
      <span>${escapeHtml(examMeta)}</span>
    </div>
    <h1 class="ed-title">${escapeHtml(sanitizeText(meta.title || headline))}</h1>
    <div class="ed-sub">${escapeHtml(studentSummary)} · 实考卷面 ${escapeHtml(reportedTotal)} / ${escapeHtml(fullMark)} 分${escapeHtml(breakdown)}</div>
    <div class="ed-kpi-grid">${kpiCards}</div>
  </header>`;
}

function renderDualViewStrip(report) {
  const outcomes = Array.isArray(report.outcomes) ? report.outcomes : [];
  if (!outcomes.length) return '';
  const cards = outcomes.slice(0, 2).map((item, idx) => `
    <div class="dual-card ${idx === 0 ? 'primary' : ''}">
      <div class="dual-lbl">${escapeHtml(sanitizeText(item.title || (idx === 0 ? '综合预估' : '仅看卷面分')))}</div>
      <div class="dual-val">${escapeHtml(sanitizeText(item.rank || item.scope || '待计算'))}</div>
      <div class="dual-sub">${escapeHtml(sanitizeText(item.score || ''))}${item.pct_label ? ` · ${escapeHtml(item.pct_label)}` : ''}</div>
    </div>
  `).join('');
  return `<div class="dual-strip">${cards}</div>`;
}

function renderTrendAndSubjects(report) {
  const exams = Array.isArray(report.data?.exams) ? report.data.exams : [];
  const trendSummary = sanitizeText(report.parent_analysis?.trend_summary || report.data?.sectionLead || '持续记录成绩变化。');
  const peStatus = report.pe_status || report.parent_analysis?.pe_status;
  const peBadge = peStatus
    ? `<span class="pe-tag">体育 ${escapeHtml(peStatus.score)}/${escapeHtml(peStatus.full_mark || 60)}${peStatus.is_full ? ' 满分' : ''}</span>`
    : '';
  const leverPoints = report.parent_analysis?.lever_points || [];
  const subjNote = leverPoints.length
    ? leverPoints.map(item => `<div>${escapeHtml(sanitizeText(item))}</div>`).join('')
    : escapeHtml(sanitizeText(report.parent_analysis?.subject_note || '持续记录各科成绩以定位提分重点。'));

  return `<div class="ed-grid-2">
    <section class="ed-sec">
      <div class="sec-head">
        <div class="sec-title-wrap"><span class="sec-num">02</span><h2 class="sec-title">${exams.length > 1 ? `${exams.length} 场总分走势` : '成绩基准走势'}</h2></div>
      </div>
      <div class="svg-wrap">${renderTrendSvg(report)}</div>
      <div class="note-line">${escapeHtml(trendSummary)}</div>
    </section>
    <section class="ed-sec">
      <div class="sec-head">
        <div class="sec-title-wrap"><span class="sec-num">03</span><h2 class="sec-title">文化课 6 科得分率</h2></div>
        ${peBadge}
      </div>
      <div class="svg-wrap">${renderSubjectBarsSvg(report)}</div>
      <div class="note-line">${subjNote}</div>
    </section>
  </div>`;
}

function renderTargetSection(report) {
  const bench = report.target_benchmark || report.parent_analysis?.target_benchmark || null;
  const targetGuardrail = report.confidence_guardrails?.target_guardrail || null;
  const targetName = bench?.school || report.meta?.targetLabel || '尚未设置目标高中';
  const metaTags = [bench?.commuter_zone, bench?.school_nature].filter(Boolean).join(' · ');
  const proj = bench?.projected || {};
  const chipTone = proj.chip_tone || 'gap';
  const chipText = sanitizeText(proj.chip || '参考对比');
  const scoreGap = sanitizeText(proj.score_gap_text || '');
  const chipFull = scoreGap && scoreGap !== '暂缺对比' && !chipText.includes(scoreGap) ? `${chipText} · ${scoreGap}` : chipText;

  let summaryLine = '';
  const hasTargetRef = Boolean(bench && !bench.hide_score && (parsePositiveNumber(bench.reference_score_mid) !== null || parsePositiveNumber(bench.reference_rank_approx) !== null));
  if (hasTargetRef) {
    const planPart = bench.plan_2026 ? `，2026 招生计划 ${bench.plan_2026} 人` : '';
    summaryLine = `${bench.reference_year || 2026} 统招参考 <strong>${escapeHtml(bench.reference_score_text)}（${escapeHtml(bench.reference_rank_text)}）</strong>${escapeHtml(planPart)}。${escapeHtml(sanitizeText(proj.bridge_note || ''))}`;
  } else if (bench) {
    summaryLine = '暂缺该校近年公开参考分，正式填报建议以学校招办当年公布为准。';
  } else {
    summaryLine = escapeHtml(sanitizeText(report.school?.interpretationHtml?.replace(/<[^>]+>/g, '') || '尚未设置目标高中。'));
  }

  const targetNoteText = targetGuardrail ? cleanParentNote(targetGuardrail, targetGuardrail.school || targetName) : '';
  const targetTipText = targetGuardrail?.safety_guardrail_warning ? cleanParentTip(targetGuardrail.safety_guardrail_warning) : '';
  const dataNoteHtml = targetGuardrail && (targetNoteText || targetTipText)
    ? `<div class="data-note"><strong>数据说明：</strong>${escapeHtml(targetGuardrail.school || targetName)}${targetNoteText ? `：${escapeHtml(targetNoteText)}` : ''}${targetTipText ? ` ${escapeHtml(targetTipText)}` : ''}</div>`
    : '';

  return `<section class="ed-sec">
    <div class="sec-head">
      <div class="sec-title-wrap"><span class="sec-num">04</span><h2 class="sec-title">目标高中对标 · ${escapeHtml(targetName)}${metaTags ? `（${escapeHtml(metaTags)}）` : ''}</h2></div>
      <span class="status-chip st-${escapeHtml(chipTone)}">${escapeHtml(chipFull)}</span>
    </div>
    <div class="svg-wrap">${renderTargetScaleSvg(report)}</div>
    <div class="note-line">${summaryLine}</div>
    ${dataNoteHtml}
  </section>`;
}

function renderTiersSection(report) {
  const outcomes = Array.isArray(report.outcomes) ? report.outcomes : [];
  const primary = outcomes.find(item => item.key === 'reasonable_projection' || item.title === '综合预估') || outcomes[0];
  if (!primary) return '';

  const counts = primary.counts || {};
  const groups = Array.isArray(primary.groups) ? primary.groups : [];
  const guardrails = primary.school_guardrails || {};
  const totalCount = Number.isFinite(counts.total)
    ? counts.total
    : groups.reduce((acc, g) => acc + (Array.isArray(g.school_rows) ? g.school_rows.length : (g.schools || []).length), 0);

  const natureSummary = (counts.public_count || counts.private_count)
    ? `公办 ${counts.public_count || 0} · 民办 ${counts.private_count || 0}`
    : sanitizeText(primary.title || '综合预估');

  const colsHtml = groups.map(group => {
    const key = group.key || 'match';
    const label = group.label || '';
    const rows = Array.isArray(group.school_rows) && group.school_rows.length
      ? group.school_rows
      : (group.schools || []).map(name => {
          const g = guardrails[name] || {};
          if (g.confidence_grade === 'D_low_lead' || g.ranking_excluded === true) return null;
          const r100 = roundToHundred(g.reference_rank);
          return {
            name,
            commuter_zone: g.commuter_zone || g.district || '',
            school_nature: g.school_nature || g.ownership || '',
            score_text: formatRoundedScore(g),
            rank_text: r100 ? `约 ${r100.toLocaleString()} 名` : '',
            is_target: name === report.meta?.targetLabel,
            is_provisional_safety: Boolean(g.is_provisional_safety),
          };
        }).filter(Boolean);

    const provRows = key === 'safe' && rows.length === 0
      ? (Array.isArray(group.provisional_rows) && group.provisional_rows.length
        ? group.provisional_rows
        : (primary.fallback_safe_schools || []).map(entry => {
            const name = typeof entry === 'string' ? entry : entry?.school;
            if (!name) return null;
            const g = guardrails[name] || (typeof entry === 'object' ? entry : {});
            if (g.confidence_grade === 'D_low_lead' || g.ranking_excluded === true) return null;
            const r100 = roundToHundred(g.reference_rank);
            return {
              name,
              commuter_zone: g.commuter_zone || g.district || '',
              school_nature: g.school_nature || g.ownership || '',
              score_text: formatRoundedScore(g),
              rank_text: r100 ? `约 ${r100.toLocaleString()} 名` : '',
              is_target: name === report.meta?.targetLabel,
              is_provisional_safety: true,
            };
          }).filter(Boolean))
      : [];

    const displayRows = rows.length ? rows : provRows;
    const itemsHtml = displayRows.length
      ? displayRows.map(s => {
          const metaParts = [
            [s.commuter_zone, s.school_nature].filter(Boolean).join('·'),
            s.score_text,
            s.rank_text,
          ].filter(Boolean).join(' · ');
          const badges = `${s.is_target ? '<span class="pin-target">目标校</span>' : ''}${s.is_provisional_safety ? '<span class="pin-prov">备选保底</span>' : ''}`;
          return `<div class="ed-tier-item">
            <div class="ed-tier-name">${escapeHtml(s.name)}${badges}</div>
            ${metaParts ? `<div class="ed-tier-sub">${escapeHtml(metaParts)}</div>` : ''}
          </div>`;
        }).join('')
      : `<div class="ed-tier-item"><div class="ed-tier-sub">${key === 'safe' ? '暂缺合适保底参考' : '暂无符合条件的学校'}</div></div>`;

    const countLabel = rows.length ? `${rows.length} 所` : (provRows.length ? `备选 ${provRows.length} 所` : '0 所');
    return `<div class="ed-tier-col">
      <div class="ed-tier-head ${escapeHtml(key)}"><span>${escapeHtml(label)}（${escapeHtml(countLabel)}）</span></div>
      ${itemsHtml}
    </div>`;
  }).join('');

  // Show at most ONE isolated safety tip across the entire HTML report body (N3 deduplication)
  const primaryTip = cleanParentTip(primary.safety_guardrail_warning);
  const targetTip = cleanParentTip(report.confidence_guardrails?.target_guardrail?.safety_guardrail_warning);
  const duplicatedSafetyNotice = Boolean(
    targetTip && primaryTip && (
      primaryTip === targetTip ||
      (primaryTip.includes('多备一所') && targetTip.includes('多备一所'))
    )
  );
  const tipHtml = primaryTip && !duplicatedSafetyNotice
    ? `<div class="data-note">${escapeHtml(primaryTip)}</div>`
    : '';

  return `<section class="ed-sec">
    <div class="sec-head">
      <div class="sec-title-wrap"><span class="sec-num">05</span><h2 class="sec-title">完整冲稳保梯度（共 ${totalCount} 所）</h2></div>
      <span class="sec-badge">${escapeHtml(natureSummary)}</span>
    </div>
    <div class="ed-tiers-grid">${colsHtml}</div>
    ${tipHtml}
  </section>`;
}

function renderActionsSection(report) {
  const items = Array.isArray(report.action?.timeline) && report.action.timeline.length
    ? report.action.timeline.slice(0, 3)
    : (report.parent_analysis?.actions || []).slice(0, 3);
  if (!items.length) return '';

  const rows = items.map((item, idx) => `
    <div class="action-row">
      <span class="action-idx">${idx + 1}</span>
      <div><strong>${escapeHtml(sanitizeText(item.title || `行动 ${idx + 1}`))}：</strong>${escapeHtml(sanitizeText(item.text || ''))}</div>
    </div>
  `).join('');

  return `<section class="ed-sec soft">
    <div class="sec-head">
      <div class="sec-title-wrap"><span class="sec-num">06</span><h2 class="sec-title">下阶段关键行动</h2></div>
    </div>
    <div class="action-list">${rows}</div>
  </section>`;
}

function renderFooter() {
  return `<footer class="ed-brand-foot">
    <div class="ed-brand-left">
      <strong>NextPath · 西安中考升学规划</strong><br/>
      分享版 · 已隐藏姓名 · 分数与位次仅供参考
    </div>
    <div class="ed-badge">NextPath 分享版</div>
  </footer>`;
}

function renderBody(report) {
  return `<div class="report">
    ${renderHeader(report)}
    <main class="ed-body">
      ${renderDualViewStrip(report)}
      ${renderTrendAndSubjects(report)}
      ${renderTargetSection(report)}
      ${renderTiersSection(report)}
      ${renderActionsSection(report)}
    </main>
    ${renderFooter()}
  </div>`;
}

function buildReport(report) {
  const validation = validateInput(report);
  if (validation.errors.length) {
    throw new Error(`Input validation failed:\n${validation.errors.map(error => `- ${error}`).join('\n')}`);
  }
  const template = fs.readFileSync(TEMPLATE_PATH, 'utf8');
  const css = fs.readFileSync(CSS_PATH, 'utf8');
  const chartRuntime = fs.readFileSync(CHART_PATH, 'utf8');
  const html = template
    .replace('{{DOCUMENT_TITLE}}', escapeHtml(sanitizeText(report.meta?.title || '升学分析报告')))
    .replace('{{REPORT_CSS}}', css)
    .replace('{{REPORT_BODY}}', renderBody(report))
    .replace('{{REPORT_DATA_JSON}}', serializeInlineJson(report))
    .replace('{{CHART_RUNTIME}}', chartRuntime);
  return { html, validation };
}

if (require.main === module) {
  const [inputPath, outputPath] = process.argv.slice(2);
  if (!inputPath || !outputPath) {
    console.error('Usage: node build-report.js <input.json> <output.html>');
    process.exit(2);
  }
  try {
    const report = loadJson(inputPath);
    const result = buildReport(report);
    fs.writeFileSync(outputPath, result.html, 'utf8');
    for (const warning of result.validation.warnings) console.warn(`WARNING: ${warning}`);
    console.log(`Built report: ${path.resolve(outputPath)}`);
  } catch (error) {
    console.error(error.message);
    process.exit(1);
  }
}

module.exports = { buildReport, renderBody, serializeInlineJson };
