// 运行：node --test miniprogram-tests/parent-feedback.test.js
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')

const {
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
} = require('../miniprogram/utils/parent-feedback')

const {
  PARENT_PROHIBITED_JARGON_TERMS,
  findParentJargonTerms,
  findProhibitedPromiseTerms
} = require('../miniprogram/utils/confidence-guardrails')

const EXTRA_FORBIDDEN_ENGINEERING_TERMS = [
  'L1',
  'L2',
  'L3',
  'L4',
  'N_eff',
  'C_medium',
  'B_high',
  'D_low_lead',
  'A_official',
  '校准',
  '护栏',
  '防呆'
]

function findAnyForbiddenTerm(text) {
  if (typeof text !== 'string' || !text) return []
  const hits = new Set([
    ...findParentJargonTerms(text),
    ...findProhibitedPromiseTerms(text)
  ])
  for (const term of EXTRA_FORBIDDEN_ENGINEERING_TERMS) {
    if (text.includes(term)) hits.add(term)
  }
  return [...hits]
}

function validateWxmlConditionalChains(wxml, fileLabel) {
  const cleaned = wxml.replace(/<!--[\s\S]*?-->/g, '')
  const tokenRe = /<(\/)?([a-zA-Z][\w-]*)([^>]*?)(\/)?>/g
  const prevCondByDepth = [null]
  let match
  while ((match = tokenRe.exec(cleaned)) !== null) {
    const [, isClose, , attrs, selfClose] = match
    if (isClose) {
      prevCondByDepth.pop()
      continue
    }
    const hasIf = /\bwx:if\s*=/.test(attrs)
    const hasElif = /\bwx:elif\s*=/.test(attrs)
    const hasElse = /\bwx:else(?:\b|=|\s|$)/.test(attrs)
    const depth = prevCondByDepth.length - 1
    if (hasElif || hasElse) {
      const prev = prevCondByDepth[depth]
      assert.ok(
        prev === 'if' || prev === 'elif',
        `${fileLabel}: detached ${hasElse ? 'wx:else' : 'wx:elif'} without immediately preceding wx:if/wx:elif`
      )
    }
    prevCondByDepth[depth] = hasIf ? 'if' : hasElif ? 'elif' : hasElse ? 'else' : null
    if (!selfClose) {
      prevCondByDepth.push(null)
    }
  }
}

test('年份分制自动匹配与表单前端校验规则（640/820分制、路径、滑档/录取、排名）', () => {
  assert.equal(scoreScaleForYear(2026).fullMark, 640)
  assert.equal(scoreScaleForYear(2027).fullMark, 640)
  assert.equal(scoreScaleForYear(2025).fullMark, 820)
  assert.equal(defaultReferenceYear(2027), 2026)
  assert.equal(defaultReferenceYear(2025), 2025)
  assert.deepEqual(ADMISSION_TYPE_OPTIONS, ['统招', '定转统', '定向', '实验班'])
  assert.deepEqual(OUTCOME_OPTIONS.map(o => o.value), ['admitted', 'rejected'])
  assert.equal(YEAR_OPTIONS.length, 3)

  // Missing school
  const noSchool = validateParentFeedbackForm({
    referenceYear: 2026,
    admissionType: '统招',
    outcome: 'admitted',
    score: '590'
  })
  assert.equal(noSchool.valid, false)
  assert.deepEqual(findAnyForbiddenTerm(noSchool.error), [])

  // 2026 640-scale out-of-range
  const over640 = validateParentFeedbackForm({
    schoolName: '西安市曲江第一中学',
    referenceYear: 2026,
    admissionType: '统招',
    outcome: 'admitted',
    score: '680'
  })
  assert.equal(over640.valid, false)
  assert.match(over640.error, /640/)
  assert.deepEqual(findAnyForbiddenTerm(over640.error), [])

  const under300 = validateParentFeedbackForm({
    schoolName: '西安市曲江第一中学',
    referenceYear: 2026,
    admissionType: '统招',
    outcome: 'rejected',
    score: '290'
  })
  assert.equal(under300.valid, false)

  // 2025 820-scale valid and out-of-range
  const under400For2025 = validateParentFeedbackForm({
    schoolName: '西安市曲江第一中学',
    referenceYear: 2025,
    admissionType: '统招',
    outcome: 'admitted',
    score: '395'
  })
  assert.equal(under400For2025.valid, false)
  assert.match(under400For2025.error, /820/)

  const valid2025 = validateParentFeedbackForm({
    schoolName: '西安市曲江第一中学',
    schoolCode: '010441',
    campus: '本部',
    referenceYear: 2025,
    admissionType: '定转统',
    outcome: 'rejected',
    score: '675.5',
    reportedRank: '12000',
    note: '差 2 分滑档'
  })
  assert.equal(valid2025.valid, true)
  assert.deepEqual(valid2025.payload, {
    school_name: '西安市曲江第一中学',
    school_code: '010441',
    campus: '本部',
    reference_year: 2025,
    admission_type: '定转统',
    outcome: 'rejected',
    score: 675.5,
    reported_rank: 12000,
    note: '差 2 分滑档'
  })

  // Invalid rank
  const badRank = validateParentFeedbackForm({
    schoolName: '西安市曲江第一中学',
    referenceYear: 2026,
    admissionType: '统招',
    outcome: 'admitted',
    score: '590',
    reportedRank: '12.5'
  })
  assert.equal(badRank.valid, false)
})

test('匿名脱敏提示与敏感联系方式即时提醒', () => {
  assert.equal(PRIVACY_PROMISE, '全程匿名脱敏，仅用于统计参考')
  assert.equal(PRIVACY_LOGIN_NOTE, '登录仅用于防重复提交，不会展示或公开您的个人账号')
  assert.ok(PRIVACY_DETAIL.includes('登录仅用于防重复提交，不会展示或公开您的个人账号'))
  assert.match(PRIVACY_DETAIL, /手机号|微信号/)
  assert.equal(DEFAULT_SUCCESS_MESSAGE, '感谢匿名分享，已脱敏收录用于帮助更多西安家长参考')
  assert.match(ENTRY_CARD_COPY.title, /匿名分享/)

  assert.equal(hasSensitiveContactHint('差 2 分滑档，仅作参考'), false)
  assert.equal(hasSensitiveContactHint('联系我手机 13912345678'), true)
  assert.equal(hasSensitiveContactHint('微信：xian_parent_01'), true)
  assert.equal(hasSensitiveContactHint('身份证 61010320110512123X'), true)
  assert.equal(hasSensitiveContactHint('准考证号：202601010888'), true)

  const url = buildFeedbackPageUrl({ name: '西安市曲江第一中学', code: '010441', campus: '本部', year: 2027 })
  assert.ok(url.startsWith('/pages/parent-feedback/index?'))
  assert.ok(url.includes('year=2026'))
  assert.ok(url.includes('code=010441'))
})

test('无预填学校时的手动选校：补齐 region/reference_year 参数并正确渲染与选中学校对象', async () => {
  // Pure helper unit assertions
  assert.deepEqual(buildSchoolOptionsParams(2026), {
    region: '西安',
    reference_year: 2026,
    band: 'all'
  })
  assert.deepEqual(buildSchoolOptionsParams(2025, '曲江'), {
    region: '西安',
    reference_year: 2025,
    band: 'all',
    query: '曲江'
  })

  const rawBackendSchools = [
    { name: '西安市曲江第一中学', school_code: '010441', campus: '本部', district: '雁塔区', ownership: '公办' },
    { name: '铁一中陆港高级中学', school_code: '010617', campus: '陆港', district: '灞桥区', ownership: '公办' },
    { name: '西咸新区铁一中金湾中学', school_code: '010617', campus: '金湾', district: '西咸新区', ownership: '民办' }
  ]
  const normalized = normalizeSchoolOptions(rawBackendSchools)
  assert.equal(normalized.length, 3)
  assert.equal(normalized[1].name, '铁一中陆港高级中学')
  assert.equal(normalized[1].school_code, '010617')
  assert.equal(normalized[1].campus, '陆港')
  assert.notEqual(normalized[1].key, normalized[2].key)
  assert.equal(filterSchoolOptions(normalized, '陆港').length, 1)
  assert.equal(filterSchoolOptions(normalized, '010617').length, 2)

  // Page-level integration when opened WITHOUT pre-filled school name
  const root = path.resolve(__dirname, '../miniprogram')
  let pageDef
  const requestsSeen = []

  const reqMock = async (opts) => {
    requestsSeen.push(opts)
    if (opts.path === '/data/consumer/school-options') {
      assert.equal(opts.data.region, '西安')
      assert.equal(opts.data.reference_year, 2026)
      assert.equal(opts.data.band, 'all')
      return { schools: rawBackendSchools }
    }
    if (opts.path === '/evidence/parent-feedback') {
      return { accepted: true, message: DEFAULT_SUCCESS_MESSAGE }
    }
    throw new Error(`Unexpected path: ${opts.path}`)
  }

  vm.runInNewContext(
    fs.readFileSync(path.join(root, 'pages/parent-feedback/index.js'), 'utf8'),
    {
      Page: def => { pageDef = def },
      getApp: () => ({ isSignedIn: () => true, openLogin: () => {} }),
      getCurrentPages: () => [{}],
      require: (id) => {
        if (id.endsWith('/share')) return require(path.join(root, 'utils/share.js'))
        if (id.endsWith('/navigation')) return require(path.join(root, 'utils/navigation.js'))
        if (id.endsWith('/parent-feedback')) return require(path.join(root, 'utils/parent-feedback.js'))
        if (id.endsWith('/request')) return { request: reqMock }
        throw new Error(`Unexpected require: ${id}`)
      },
      wx: { showToast() {}, showShareMenu() {}, hideShareMenu() {}, navigateBack() {}, reLaunch() {} },
      console
    }
  )

  pageDef.data = JSON.parse(JSON.stringify(pageDef.data))
  pageDef.setData = function (patch) { Object.assign(this.data, patch) }

  pageDef.onLoad({})
  await new Promise(resolve => setTimeout(resolve, 10))

  assert.equal(requestsSeen.length, 1)
  assert.equal(requestsSeen[0].path, '/data/consumer/school-options')
  assert.equal(pageDef.data.schoolLocked, false)
  assert.equal(pageDef.data.schoolOptions.length, 3)
  assert.equal(pageDef.data.filteredSchools[0].name, '西安市曲江第一中学')

  // Search by keyword on object array (must NOT stringify to [object Object])
  pageDef.inputSchoolQuery({ detail: { value: '铁一' } })
  assert.equal(pageDef.data.filteredSchools.length, 2)
  assert.equal(pageDef.data.filteredSchools[0].name, '铁一中陆港高级中学')

  // Choose shared-code school carrying name + code + campus
  const picked = pageDef.data.filteredSchools[0]
  pageDef.chooseSchool({
    currentTarget: {
      dataset: {
        name: picked.name,
        code: picked.school_code,
        campus: picked.campus
      }
    }
  })
  assert.equal(pageDef.data.schoolName, '铁一中陆港高级中学')
  assert.equal(pageDef.data.schoolCode, '010617')
  assert.equal(pageDef.data.campus, '陆港')

  // Submit selected school cleanly
  pageDef.inputField({ currentTarget: { dataset: { key: 'score' } }, detail: { value: '588' } })
  await pageDef.submit()
  const postReq = requestsSeen.find(r => r.path === '/evidence/parent-feedback')
  assert.ok(postReq)
  assert.equal(postReq.data.school_name, '铁一中陆港高级中学')
  assert.equal(postReq.data.school_code, '010617')
  assert.equal(postReq.data.campus, '陆港')
  assert.equal(pageDef.data.submitted, true)
})

test('匿名分享页面逻辑：自动带入学校、登录拦截、提交流程与零工程术语', async () => {
  const root = path.resolve(__dirname, '../miniprogram')
  let pageDef
  let signedIn = false
  let navigatedUrl = ''
  let lastRequest = null
  let toastTitle = ''

  const mockWx = {
    navigateTo: ({ url }) => { navigatedUrl = url },
    navigateBack: () => { navigatedUrl = 'BACK' },
    reLaunch: ({ url }) => { navigatedUrl = url },
    showToast: ({ title }) => { toastTitle = title },
    showShareMenu() {},
    hideShareMenu() {}
  }

  const reqMock = async (opts) => {
    lastRequest = opts
    if (opts.path === '/evidence/parent-feedback') {
      return {
        accepted: true,
        message: DEFAULT_SUCCESS_MESSAGE
      }
    }
    return { schools: ['西安市曲江第一中学', '西安市高新第一中学'] }
  }

  vm.runInNewContext(
    fs.readFileSync(path.join(root, 'pages/parent-feedback/index.js'), 'utf8'),
    {
      Page: def => { pageDef = def },
      getApp: () => ({
        isSignedIn: () => signedIn,
        openLogin: (intent) => { navigatedUrl = `/pages/login/index?intent=${intent}` }
      }),
      getCurrentPages: () => [{}, {}],
      require: (id) => {
        if (id.endsWith('/share')) return require(path.join(root, 'utils/share.js'))
        if (id.endsWith('/navigation')) return require(path.join(root, 'utils/navigation.js'))
        if (id.endsWith('/parent-feedback')) return require(path.join(root, 'utils/parent-feedback.js'))
        if (id.endsWith('/request')) return { request: reqMock }
        throw new Error(`Unexpected require: ${id}`)
      },
      wx: mockWx,
      console
    }
  )

  pageDef.data = JSON.parse(JSON.stringify(pageDef.data))
  pageDef.setData = function (patch) {
    Object.assign(this.data, patch)
  }

  // Load with pre-filled school from school-detail
  pageDef.onLoad({
    name: encodeURIComponent('西安市曲江第一中学'),
    code: '010441',
    campus: encodeURIComponent('本部'),
    year: '2026'
  })
  assert.equal(pageDef.data.schoolName, '西安市曲江第一中学')
  assert.equal(pageDef.data.schoolCode, '010441')
  assert.equal(pageDef.data.schoolLocked, true)
  assert.equal(pageDef.data.referenceYear, 2026)

  // Unauthenticated submit is blocked gently
  await pageDef.submit()
  assert.equal(lastRequest, null)
  assert.match(pageDef.data.error, /请先登录/)
  assert.deepEqual(findAnyForbiddenTerm(pageDef.data.error), [])

  // Sign in and submit valid feedback
  signedIn = true
  pageDef.onShow()
  pageDef.selectAdmissionType({ currentTarget: { dataset: { type: '统招' } } })
  pageDef.selectOutcome({ currentTarget: { dataset: { value: 'rejected' } } })
  pageDef.inputField({ currentTarget: { dataset: { key: 'score' } }, detail: { value: '582' } })
  pageDef.inputField({ currentTarget: { dataset: { key: 'note' } }, detail: { value: '差2分，电话13800138000' } })
  assert.equal(pageDef.data.noteHasSensitiveHint, true)

  await pageDef.submit()
  assert.equal(lastRequest.path, '/evidence/parent-feedback')
  assert.equal(lastRequest.method, 'POST')
  assert.equal(lastRequest.data.school_code, '010441')
  assert.equal(lastRequest.data.outcome, 'rejected')
  assert.equal(lastRequest.data.score, 582)
  assert.equal(pageDef.data.submitted, true)
  assert.equal(pageDef.data.successMessage, DEFAULT_SUCCESS_MESSAGE)
  assert.equal(toastTitle, '已匿名收录')
  assert.deepEqual(findAnyForbiddenTerm(pageDef.data.successMessage), [])

  pageDef.goBack()
  assert.equal(navigatedUrl, 'BACK')
})

test('文案红线审计：学校详情入口与匿名分享页零内部工程术语 + WXML 条件链合法', () => {
  const root = path.resolve(__dirname, '../miniprogram')
  const files = [
    'utils/parent-feedback.js',
    'pages/parent-feedback/index.js',
    'pages/parent-feedback/index.wxml',
    'pages/school-detail/index.js',
    'pages/school-detail/index.wxml'
  ]

  for (const rel of files) {
    const content = fs.readFileSync(path.join(root, rel), 'utf8')
    const hits = findAnyForbiddenTerm(content)
    assert.deepEqual(hits, [], `${rel} contains forbidden engineering/promise terms: ${hits.join(', ')}`)
    if (rel.endsWith('.wxml')) {
      validateWxmlConditionalChains(content, rel)
    }
  }

  // Verify app.json registers pages/parent-feedback/index
  const appJson = JSON.parse(fs.readFileSync(path.join(root, 'app.json'), 'utf8'))
  assert.ok(appJson.pages.includes('pages/parent-feedback/index'))

  // Verify school-detail entry card and privacy promise exist
  const detailWxml = fs.readFileSync(path.join(root, 'pages/school-detail/index.wxml'), 'utf8')
  assert.ok(detailWxml.includes('我了解这所学校的实际录取情况 · 匿名分享'))
  assert.ok(detailWxml.includes('全程匿名脱敏，仅用于统计参考'))
  assert.ok(detailWxml.includes('openParentFeedback'))

  const feedbackWxml = fs.readFileSync(path.join(root, 'pages/parent-feedback/index.wxml'), 'utf8')
  assert.ok(feedbackWxml.includes('{{privacyPromise}}'))
  assert.ok(feedbackWxml.includes('自动脱敏'))

  // Double-check shared constants contain zero jargon
  for (const text of [PRIVACY_PROMISE, PRIVACY_LOGIN_NOTE, PRIVACY_DETAIL, DEFAULT_SUCCESS_MESSAGE, ENTRY_CARD_COPY.title, ENTRY_CARD_COPY.subtitle]) {
    assert.deepEqual(findAnyForbiddenTerm(text), [])
  }
  assert.ok(PARENT_PROHIBITED_JARGON_TERMS.length > 0)
  assert.ok(feedbackWxml.includes('data-code="{{item.school_code}}"'))
  assert.ok(feedbackWxml.includes('data-campus="{{item.campus}}"'))
})
