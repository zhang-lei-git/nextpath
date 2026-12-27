const YEAR_OPTIONS = [
  { year: 2026, label: '2026 年', scaleLabel: '640分制', fullMark: 640, minScore: 300, maxScore: 640 },
  { year: 2025, label: '2025 年', scaleLabel: '820分制', fullMark: 820, minScore: 400, maxScore: 820 },
  { year: 2027, label: '2027 届模考', scaleLabel: '640分制', fullMark: 640, minScore: 300, maxScore: 640 }
]

const ADMISSION_TYPE_OPTIONS = ['统招', '定转统', '定向', '实验班']

const OUTCOME_OPTIONS = [
  { value: 'admitted', label: '已录取', hint: '实际被该校录取' },
  { value: 'rejected', label: '未录滑档', hint: '填报该校未录或差几分滑档' }
]

const PRIVACY_PROMISE = '全程匿名脱敏，仅用于统计参考'
const PRIVACY_LOGIN_NOTE = '登录仅用于防重复提交，不会展示或公开您的个人账号'
const PRIVACY_DETAIL = '登录仅用于防重复提交，不会展示或公开您的个人账号；若补充说明中误填手机号、微信号、证件号或考号，系统也会自动隐藏处理。'
const DEFAULT_SUCCESS_MESSAGE = '感谢匿名分享，已脱敏收录用于帮助更多西安家长参考'

const ENTRY_CARD_COPY = {
  title: '我了解这所学校的实际录取情况 · 匿名分享',
  subtitle: '分享录取或模考参考，帮助更多西安家长。全程匿名脱敏，仅用于统计参考。',
  actionLabel: '匿名分享'
}

const SENSITIVE_HINT_PATTERNS = [
  /(?:\+?86[\s-]?)?1[3-9]\d[\s-]?\d{4}[\s-]?\d{4}/,
  /[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx]/,
  /(?:微信号?|微信|vx号?|wx号?|wechat|V信)\s*[:：是为加]?\s*[A-Za-z0-9_-]{5,24}/i,
  /(?:准考证号?|准考证|考号|报名号)\s*[:：#是为]?\s*[A-Za-z0-9-]{6,24}/i
]

function scoreScaleForYear(year) {
  const numericYear = Number(year)
  return YEAR_OPTIONS.find(item => item.year === numericYear) || YEAR_OPTIONS[0]
}

function defaultReferenceYear(pageYear) {
  const numericYear = Number(pageYear)
  if (numericYear === 2025) return 2025
  return 2026
}

function hasSensitiveContactHint(note) {
  if (typeof note !== 'string' || !note.trim()) return false
  return SENSITIVE_HINT_PATTERNS.some(pattern => pattern.test(note))
}

function validateParentFeedbackForm(form = {}) {
  const schoolName = String(form.schoolName || '').trim()
  const schoolCode = String(form.schoolCode || '').trim()
  const campus = String(form.campus || '').trim()
  if (!schoolName && !schoolCode) {
    return { valid: false, error: '请先选择学校后再提交。', payload: null }
  }

  const referenceYear = Number(form.referenceYear)
  const yearConfig = YEAR_OPTIONS.find(item => item.year === referenceYear)
  if (!yearConfig) {
    return { valid: false, error: '请选择 2025 至 2027 年之间的年份。', payload: null }
  }

  const admissionType = String(form.admissionType || '').trim()
  if (!ADMISSION_TYPE_OPTIONS.includes(admissionType)) {
    return { valid: false, error: '请选择录取路径。', payload: null }
  }

  const outcome = String(form.outcome || '').trim()
  if (!OUTCOME_OPTIONS.some(item => item.value === outcome)) {
    return { valid: false, error: '请选择已录取或未录滑档。', payload: null }
  }

  const scoreText = String(form.score ?? '').trim()
  if (!scoreText) {
    return {
      valid: false,
      error: `请填写总分（${yearConfig.year} 年为 ${yearConfig.fullMark} 分制，范围 ${yearConfig.minScore}–${yearConfig.maxScore} 分）。`,
      payload: null
    }
  }
  const score = Number(scoreText)
  if (!Number.isFinite(score) || score < yearConfig.minScore || score > yearConfig.maxScore) {
    return {
      valid: false,
      error: `${yearConfig.year} 年采用 ${yearConfig.fullMark} 分制，请填写 ${yearConfig.minScore} 到 ${yearConfig.maxScore} 之间的总分。`,
      payload: null
    }
  }

  const rankText = String(form.reportedRank ?? '').trim()
  let reportedRank = null
  if (rankText) {
    const parsedRank = Number(rankText)
    if (!Number.isInteger(parsedRank) || parsedRank < 1 || parsedRank > 200000) {
      return { valid: false, error: '城六区排名请填写正整数，不清楚可以留空。', payload: null }
    }
    reportedRank = parsedRank
  }

  const note = String(form.note || '').trim()
  if (note.length > 300) {
    return { valid: false, error: '补充说明请控制在 300 字以内。', payload: null }
  }

  const payload = {
    reference_year: referenceYear,
    admission_type: admissionType,
    outcome,
    score: Math.round(score * 10) / 10
  }
  if (schoolName) payload.school_name = schoolName
  if (schoolCode) payload.school_code = schoolCode
  if (campus) payload.campus = campus
  if (reportedRank !== null) payload.reported_rank = reportedRank
  if (note) payload.note = note

  return { valid: true, error: '', payload }
}

function buildSchoolOptionsParams(referenceYear, query = '') {
  const year = defaultReferenceYear(referenceYear)
  const params = {
    region: '西安',
    reference_year: year,
    band: 'all'
  }
  const trimmed = String(query || '').trim()
  if (trimmed) params.query = trimmed
  return params
}

function normalizeSchoolOptions(rawSchools) {
  if (!Array.isArray(rawSchools)) return []
  const seen = new Set()
  const result = []
  for (const raw of rawSchools) {
    let name = ''
    let schoolCode = ''
    let campus = ''
    let district = ''
    let ownership = ''
    if (typeof raw === 'string') {
      name = raw.trim()
    } else if (raw && typeof raw === 'object') {
      name = String(raw.name || raw.school_name || '').trim()
      schoolCode = String(raw.school_code || raw.code || '').trim()
      campus = String(raw.campus || '').trim()
      district = String(raw.district || '').trim()
      ownership = String(raw.ownership || '').trim()
    }
    if (!name) continue
    const key = `${schoolCode}:${campus}:${name}`
    if (seen.has(key)) continue
    seen.add(key)
    const meta = [district, campus, ownership, schoolCode].filter(Boolean).join(' · ')
    result.push({
      key,
      name,
      school_code: schoolCode,
      campus,
      district,
      ownership,
      meta
    })
  }
  return result
}

function filterSchoolOptions(options, query = '', limit = 12) {
  if (!Array.isArray(options)) return []
  const q = String(query || '').trim().toLowerCase()
  if (!q) return options.slice(0, limit)
  return options
    .filter(item => {
      const hay = [item.name, item.district, item.campus, item.school_code].filter(Boolean).join(' ').toLowerCase()
      return hay.includes(q)
    })
    .slice(0, limit)
}

function buildFeedbackPageUrl({ name = '', code = '', campus = '', year = 2026 } = {}) {
  const params = []
  if (name) params.push(`name=${encodeURIComponent(String(name))}`)
  if (code) params.push(`code=${encodeURIComponent(String(code))}`)
  if (campus) params.push(`campus=${encodeURIComponent(String(campus))}`)
  params.push(`year=${encodeURIComponent(String(defaultReferenceYear(year)))}`)
  return `/pages/parent-feedback/index?${params.join('&')}`
}

module.exports = {
  YEAR_OPTIONS,
  ADMISSION_TYPE_OPTIONS,
  OUTCOME_OPTIONS,
  PRIVACY_PROMISE,
  PRIVACY_LOGIN_NOTE,
  PRIVACY_DETAIL,
  DEFAULT_SUCCESS_MESSAGE,
  ENTRY_CARD_COPY,
  scoreScaleForYear,
  defaultReferenceYear,
  hasSensitiveContactHint,
  validateParentFeedbackForm,
  buildSchoolOptionsParams,
  normalizeSchoolOptions,
  filterSchoolOptions,
  buildFeedbackPageUrl
}
