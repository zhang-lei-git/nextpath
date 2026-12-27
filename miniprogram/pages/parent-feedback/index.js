const { withShare } = require('../../utils/share')
const { request } = require('../../utils/request')
const { decodeOption } = require('../../utils/navigation')
const {
  YEAR_OPTIONS,
  ADMISSION_TYPE_OPTIONS,
  OUTCOME_OPTIONS,
  PRIVACY_PROMISE,
  PRIVACY_DETAIL,
  DEFAULT_SUCCESS_MESSAGE,
  scoreScaleForYear,
  defaultReferenceYear,
  hasSensitiveContactHint,
  validateParentFeedbackForm
} = require('../../utils/parent-feedback')

Page(withShare({
  data: {
    signedIn: false,
    schoolName: '',
    schoolCode: '',
    campus: '',
    schoolLocked: false,
    schoolOptions: [],
    schoolQuery: '',
    filteredSchools: [],
    yearOptions: YEAR_OPTIONS,
    admissionTypeOptions: ADMISSION_TYPE_OPTIONS,
    outcomeOptions: OUTCOME_OPTIONS,
    referenceYear: 2026,
    scaleInfo: scoreScaleForYear(2026),
    admissionType: '统招',
    outcome: 'admitted',
    score: '',
    reportedRank: '',
    note: '',
    noteHasSensitiveHint: false,
    privacyPromise: PRIVACY_PROMISE,
    privacyDetail: PRIVACY_DETAIL,
    busy: false,
    error: '',
    submitted: false,
    successMessage: ''
  },
  onLoad(options = {}) {
    const schoolName = decodeOption(options.name)
    const schoolCode = decodeOption(options.code)
    const campus = decodeOption(options.campus)
    const referenceYear = defaultReferenceYear(options.year)
    const scaleInfo = scoreScaleForYear(referenceYear)
    this.setData({
      signedIn: getApp().isSignedIn(),
      schoolName,
      schoolCode,
      campus,
      schoolLocked: Boolean(schoolName),
      referenceYear,
      scaleInfo
    })
    if (!schoolName) {
      this.loadSchoolOptions()
    }
  },
  onShow() {
    this.setData({ signedIn: getApp().isSignedIn() })
  },
  async loadSchoolOptions() {
    try {
      const result = await request({ path: '/data/consumer/school-options', retryRead: true })
      const list = Array.isArray(result?.schools) ? result.schools : []
      this.setData({ schoolOptions: list, filteredSchools: list.slice(0, 12) })
    } catch (_) {
      this.setData({ schoolOptions: [], filteredSchools: [] })
    }
  },
  inputSchoolQuery(event) {
    const query = String(event.detail.value || '').trim()
    const matched = query
      ? this.data.schoolOptions.filter(name => String(name).includes(query)).slice(0, 12)
      : this.data.schoolOptions.slice(0, 12)
    this.setData({ schoolQuery: query, filteredSchools: matched, error: '' })
  },
  chooseSchool(event) {
    const name = event.currentTarget.dataset.name || ''
    this.setData({ schoolName: name, schoolCode: '', campus: '', schoolQuery: '', filteredSchools: [], error: '' })
  },
  changeSchool() {
    this.setData({ schoolLocked: false, schoolName: '', schoolCode: '', campus: '', error: '' })
    if (!this.data.schoolOptions.length) {
      this.loadSchoolOptions()
    }
  },
  selectYear(event) {
    const referenceYear = Number(event.currentTarget.dataset.year)
    this.setData({ referenceYear, scaleInfo: scoreScaleForYear(referenceYear), error: '' })
  },
  selectAdmissionType(event) {
    this.setData({ admissionType: event.currentTarget.dataset.type, error: '' })
  },
  selectOutcome(event) {
    this.setData({ outcome: event.currentTarget.dataset.value, error: '' })
  },
  inputField(event) {
    const key = event.currentTarget.dataset.key
    const raw = String(event.detail.value || '')
    const next = { [key]: key === 'note' ? raw : raw.trim(), error: '' }
    if (key === 'note') {
      next.noteHasSensitiveHint = hasSensitiveContactHint(raw)
    }
    this.setData(next)
  },
  openLogin() {
    getApp().openLogin('home')
  },
  async submit() {
    if (this.data.busy) return
    if (!getApp().isSignedIn()) {
      this.setData({ signedIn: false, error: '请先登录后再匿名提交，登录仅用于防止重复提交。' })
      return
    }
    const checked = validateParentFeedbackForm({
      schoolName: this.data.schoolName,
      schoolCode: this.data.schoolCode,
      campus: this.data.campus,
      referenceYear: this.data.referenceYear,
      admissionType: this.data.admissionType,
      outcome: this.data.outcome,
      score: this.data.score,
      reportedRank: this.data.reportedRank,
      note: this.data.note
    })
    if (!checked.valid) {
      this.setData({ error: checked.error })
      return
    }
    this.setData({ busy: true, error: '' })
    try {
      const response = await request({
        path: '/evidence/parent-feedback',
        method: 'POST',
        data: checked.payload
      })
      this.setData({
        submitted: true,
        successMessage: response?.message || DEFAULT_SUCCESS_MESSAGE
      })
      wx.showToast({ title: '已匿名收录', icon: 'success' })
    } catch (error) {
      this.setData({ error: error.message || '提交未成功，请稍后重试' })
    } finally {
      this.setData({ busy: false })
    }
  },
  submitAnother() {
    this.setData({
      submitted: false,
      score: '',
      reportedRank: '',
      note: '',
      noteHasSensitiveHint: false,
      error: ''
    })
  },
  goBack() {
    if (getCurrentPages().length > 1) wx.navigateBack()
    else wx.reLaunch({ url: '/pages/home/index' })
  }
}))
