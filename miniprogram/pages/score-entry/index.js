const { withShare } = require('../../utils/share')
const { request, uploadScoreImage, track } = require('../../utils/request')

const DEFAULT_PE = 60

function roundScore(value) {
  return Math.round(value * 100) / 100
}

function cultureFromTotal(total, includesPe, physicalScore) {
  if (total === '' || total == null) return ''
  if (!includesPe) return String(total)
  if (physicalScore == null) return ''
  const culture = roundScore(Number(total) - Number(physicalScore))
  return culture >= 0 ? String(culture) : ''
}

function asCultureForm(record) {
  const { total_score, score_includes_pe, physical_score, ...fields } = record
  const recordedPe = record.scores?.pe ?? physical_score
  return {
    ...fields,
    culture_total: record.culture_total ?? cultureFromTotal(total_score, score_includes_pe, recordedPe),
    scores: { ...record.scores, pe: String(recordedPe ?? DEFAULT_PE) }
  }
}

Page(withShare({
  data: {
    form: { name: '', exam_date: '', culture_total: '', class_rank: '', grade_rank: '', grade_size: '', district_rank: '', comparison_mode: 'standard', scores: { pe: String(DEFAULT_PE) } },
    subjects: [],
    examFullMark: null,
    totalFromSubjects: false, cultureReview: '',
    uploading: false,
    saving: false,
    deleting: false,
    examId: '',
    warnings: [], specialPrompt:false, ocrReady:false,
    profileGradeSize: '', showSubjects:false, inclusivePreview:'', specialFullMark:''
  },
  async onLoad(options) {
    if (!getApp().isSignedIn()) { wx.reLaunch({url:'/pages/home/index'}); return }
    track('entry_open')
    this.draftKey = `nextpath-score-draft-${getApp().globalData.accessToken.slice(-12)}-${options.id || 'new'}`
    const draft = wx.getStorageSync(this.draftKey)
    this.submissionKey = draft && draft.submissionKey || `${Date.now()}-${Math.random().toString(36).slice(2)}`
    const now = new Date()
    const date = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`
    this.setData({ 'form.exam_date': date, 'form.name': this.shortExamName('', date) })
    await this.loadScoringScheme()
    if (!options.id) await this.loadProfileDefaults()
    if (options.id) {
      try {
        const exam = await request({ path: `/exams/${options.id}` })
        this.savedExamName = exam.name
        const form = asCultureForm(exam)
        const sum = this.calculatedCulture(form.scores)
        this.setData({
          examId: exam.id,
          form: { ...form, class_rank: exam.class_rank || '', grade_rank: exam.grade_rank || '', grade_size: exam.grade_size || '', district_rank: exam.district_rank || '' },
          examFullMark: exam.total_full_mark || this.data.examFullMark,
          showSubjects:false,
          cultureReview: this.cultureReview(form.culture_total, sum, exam.total_score, '原记录')
        })
        wx.setNavigationBarTitle({ title: '修改成绩' })
      } catch (error) { wx.showToast({ title: error.message, icon: 'none' }) }
    }
    if (draft) this.restoreDraft(draft)
    this.refreshPreview()
  },
  restoreDraft(draft) {
    const { specialPrompt, specialFullMark, showSubjects, ocrReady, cultureReview, manualTotal } = draft.confirmation || {}
    const form = asCultureForm(draft.form)
    const pe = draft.form.scores?.pe ?? draft.form.physical_score
    this.manualTotal = manualTotal === undefined ? form.culture_total : cultureFromTotal(manualTotal, draft.form.score_includes_pe, pe)
    this.setData({
      form: { ...form, name: form.name || this.shortExamName('', form.exam_date, form.comparison_mode === 'special') },
      specialPrompt: Boolean(specialPrompt), specialFullMark: specialFullMark || '', showSubjects: Boolean(showSubjects),
      ocrReady: Boolean(ocrReady), cultureReview: cultureReview || '',
      totalFromSubjects: manualTotal !== undefined && this.isCompleteSubjectSet(form.scores)
    })
  },
  onHide() { this.saveDraft() },
  onUnload() { this.saveDraft() },
  saveDraft() {
    const { form, specialPrompt, specialFullMark, showSubjects, ocrReady, cultureReview } = this.data
    if (!this.saved && this.draftKey && getApp().isSignedIn() && this.draftKey.startsWith('nextpath-score-draft-' + getApp().globalData.accessToken.slice(-12) + '-')) wx.setStorageSync(this.draftKey, {
      form, submissionKey: this.submissionKey,
      confirmation: { specialPrompt, specialFullMark, showSubjects, ocrReady, cultureReview, manualTotal: this.manualTotal }
    })
  },
  updateField(event) {
    const key = event.currentTarget.dataset.key
    const value = event.detail.value
    if (key === 'culture_total' && this.data.totalFromSubjects) return
    if (key === 'culture_total' && !this.manualTracked) {
      track('method_manual')
      this.manualTracked = true
    }
    const values = { [`form.${key}`]: value, warnings: [] }
    if (key === 'culture_total') values.cultureReview = ''
    if (key === 'exam_date' && this.data.form.name === this.shortExamName('', this.data.form.exam_date, this.data.form.comparison_mode === 'special')) values['form.name'] = this.shortExamName('', value, this.data.form.comparison_mode === 'special')
    this.setData(values)
    this.refreshPreview()
  },
  updateSubject(event) {
    const key = event.currentTarget.dataset.key
    const scores = { ...this.data.form.scores, [key]: event.detail.value }
    this.setData({ 'form.scores': scores, warnings: [], ...(key !== 'pe' ? {cultureReview: ''} : {}) })
    this.refreshPreview()
  },
  chooseImage() {
    if (this.data.uploading || this.data.deleting) return
    track('method_image')
    wx.chooseMedia({
      count: 1,
      mediaType: ['image'],
      sourceType: ['album', 'camera'],
      sizeType: ['original'],
      success: async ({ tempFiles }) => {
        this.setData({ uploading: true })
        try {
          const result = await uploadScoreImage(tempFiles[0].tempFilePath)
          if (!result.extraction || result.recognition_status === 'manual_required') throw new Error('暂时无法识别这张图片，请重试或手动录入')
          this.applyExtractedExam(result.extraction, result)
          this.setData({ ocrReady:true })
          track(result.recognition_status === 'manual_required' ? 'recognition_failure' : 'recognition_success')
        } catch (error) { track('recognition_failure'); wx.showToast({ title: error.message, icon: 'none' }) }
        finally { this.setData({ uploading: false }) }
      }
    })
  },
  async submit() {
    if (this.saved || this.data.saving || this.data.uploading || this.data.deleting) return
    this.refreshPreview()
    const form = this.data.form
    if (!form.exam_date || form.culture_total === '') {
      wx.showToast({ title: '请填写考试日期和文化课总分', icon: 'none' })
      return
    }
    const warnings = this.validateAnomalies()
    if (warnings.length) {
      this.setData({ warnings })
      wx.showToast({ title: `发现 ${warnings.length} 项异常，请核对`, icon: 'none', duration: 2500 })
      return
    }
    this.setData({ saving: true })
    try {
      const hasSubjectScores = this.hasAcademicScores(form.scores)
      const { culture_total, ...examFields } = form
      const physicalScore = this.physicalScore(form.scores)
      const savedExam = await request({
        path: this.data.examId ? `/exams/${this.data.examId}` : '/exams', method: this.data.examId ? 'PUT' : 'POST',
        data: {
          ...examFields,
          name: form.name.trim() || this.shortExamName('', form.exam_date, form.comparison_mode === 'special'),
          submission_key: this.submissionKey,
          total_score: Number(culture_total),
          total_full_mark: form.comparison_mode === 'special' ? Number(this.data.specialFullMark || form.total_full_mark) || null : this.data.examFullMark,
          physical_score: physicalScore,
          score_includes_pe: false,
          class_rank: form.class_rank ? Number(form.class_rank) : null,
          grade_rank: form.grade_rank ? Number(form.grade_rank) : null,
          grade_size: form.grade_size ? Number(form.grade_size) : null,
          district_rank: form.district_rank ? Number(form.district_rank) : null,
          scores: hasSubjectScores
            ? Object.fromEntries(Object.entries(form.scores).filter(([, value]) => value !== '').map(([key, value]) => [key, Number(value)]))
            : {}
        }
      })
      wx.showToast({ title: this.data.examId ? '成绩已更新' : '成绩已保存', icon: 'success' })
      this.saved = true
      track('save_success')
      wx.removeStorageSync(this.draftKey)
      setTimeout(() => wx.redirectTo({ url: `/pages/analysis/index?exam_id=${savedExam.id}${this.isFirstExam && !this.data.examId ? '&first=1' : ''}` }), 300)
    } catch (error) { track('save_failure'); wx.showToast({ title: error.message, icon: 'none' }) }
    finally { this.setData({ saving: false }) }
  },
  confirmDelete() {
    const { examId, saving, uploading, deleting } = this.data
    if (!examId || this.saved || saving || uploading || deleting) return
    this.setData({ deleting:true })
    wx.showModal({
      title:'删除这次成绩？',
      content:`将删除「${this.savedExamName}」及本场报告。关联的中考结果回填也会移除，受影响的报告会重新生成。删除后无法恢复。`,
      confirmText:'删除',
      confirmColor:'#B42318',
      success:async ({confirm}) => {
        try {
          if (!confirm) return
          await request({path:`/exams/${examId}`,method:'DELETE'})
          this.saved = true
          wx.removeStorageSync(this.draftKey)
          wx.showToast({title:'成绩已删除',icon:'success'})
          const pages = getCurrentPages()
          if (pages[pages.length - 2]?.route === 'pages/scores/index') {
            wx.navigateBack({fail:() => wx.redirectTo({url:'/pages/scores/index'})})
          } else {
            wx.redirectTo({url:'/pages/scores/index'})
          }
        } catch (error) {
          wx.showToast({title:error.message,icon:'none'})
        } finally {
          this.setData({deleting:false})
        }
      },
      fail:() => this.setData({deleting:false})
    })
  },
  validateAnomalies() {
    const form = this.data.form
    const warnings = []
    if (this.data.specialPrompt) warnings.push('请确认专项考试口径')
    if (form.comparison_mode === 'special' && !Number(this.data.specialFullMark || form.total_full_mark)) warnings.push('请填写本次特殊考试满分')
    const total = Number(form.culture_total)
    if (!Number.isFinite(total) || total < 0) warnings.push('请填写有效的文化课总分')
    const pe = this.physicalScore(form.scores)
    const fullMark = form.comparison_mode === 'special' ? Number(this.data.specialFullMark || form.total_full_mark) : this.data.examFullMark
    if (fullMark && roundScore(total + pe) > fullMark) warnings.push('文化课和体育合计超过本次满分，请核对')
    if (!Number.isFinite(pe) || pe < 0 || pe > (this.data.subjects.find(({key}) => key === 'pe')?.fullMark ?? DEFAULT_PE)) warnings.push('请核对体育成绩')
    this.data.subjects.forEach((subject) => {
      const value = Number(form.scores[subject.key])
      if (form.scores[subject.key] !== '' && form.scores[subject.key] !== undefined && (!Number.isFinite(value) || value < 0)) warnings.push(`${subject.name}请填写有效分数`)
      if (subject.key !== 'pe' && value && value > subject.fullMark) warnings.push(`${subject.name} ${value} 超过满分 ${subject.fullMark}`)
    })
    const gradeRank = Number(form.grade_rank)
    const gradeSize = Number(form.grade_size)
    if (gradeRank && gradeSize && gradeRank > gradeSize) warnings.push(`年级排名 ${gradeRank} 超过年级人数 ${gradeSize}`)
    for (const key of ['class_rank', 'grade_rank', 'grade_size', 'district_rank']) {
      if (form[key] !== '' && form[key] !== null && form[key] !== undefined && (!Number.isInteger(Number(form[key])) || Number(form[key]) < 1)) warnings.push('排名和人数请填写正整数')
    }
    return warnings
  },
  toggleSubjects() { this.setData({showSubjects:!this.data.showSubjects}) },
  updateSpecialFullMark(event) { this.setData({specialFullMark:event.detail.value}) },
  physicalScore(scores) {
    return scores.pe === '' || scores.pe == null ? DEFAULT_PE : Number(scores.pe)
  },
  calculatedCulture(scores) {
    if (!this.isCompleteSubjectSet(scores)) return null
    const academicTotal = this.data.subjects.filter(({key}) => key !== 'pe')
      .reduce((total, {key}) => total + Number(scores[key]), 0)
    return roundScore(academicTotal)
  },
  cultureReview(culture, sum, sourceTotal, source = '原图') {
    if (culture !== '' && sum !== null && Number(culture) !== sum) {
      return `按原总分换算为 ${culture} 分，按文化课分科合计为 ${sum} 分，请核对。`
    }
    if (culture === '' && sum === null) return `${source}总分为 ${sourceTotal} 分，请核对并填写文化课总分。`
    return ''
  },
  refreshPreview() {
    const form = this.data.form
    const calculated = this.calculatedCulture(form.scores)
    const values = { totalFromSubjects: calculated !== null }
    if (calculated !== null && !this.data.totalFromSubjects) this.manualTotal = form.culture_total
    if (calculated !== null) values['form.culture_total'] = String(calculated)
    else if (this.data.totalFromSubjects) values['form.culture_total'] = this.manualTotal ?? ''
    const culture = values['form.culture_total'] ?? form.culture_total
    const inclusive = Number(culture) + this.physicalScore(form.scores)
    values.inclusivePreview = culture !== '' && Number.isFinite(inclusive) ? String(roundScore(inclusive)) : ''
    this.setData(values)
  },
  dismissWarning() {
    if (this.data.warnings.length) {
      this.setData({ warnings: [] })
    }
  },
  hasAcademicScores(scores) {
    return Object.entries(scores).some(([key, value]) => key !== 'pe' && value !== '' && value !== undefined && value !== null)
  },
  isCompleteSubjectSet(scores) {
    const academic = this.data.subjects.filter((item) => item.key !== 'pe')
    return academic.length > 0 && academic.every(({key}) => {
      const value = scores[key]
      return value !== '' && value != null && Number.isFinite(Number(value))
    })
  },
  async loadScoringScheme() {
    try {
      this.applyScoringScheme(await request({ path: '/profile/scoring-scheme' }))
    } catch (_) { this.setData({ examFullMark: null, subjects: [] }) }
  },
  applyScoringScheme(scheme) {
    const labels = { chinese: '语文', math: '数学', english: '英语', physics: '物理', history: '历史', politics: '道法', chemistry: '化学', biology: '生物', geography: '地理', pe: '体育' }
    this.setData({
      examFullMark: scheme.total_full_mark,
      subjects: Object.entries(scheme.counted_subjects).map(([key, fullMark]) => ({
        key, name: labels[key] || (/[\u3400-\u9fff]/.test(key) ? key : '其他科目'), fullMark
      }))
    })
  },
  async loadProfileDefaults() {
    try {
      const defaults = await request({ path: '/exams/entry-defaults' })
      this.isFirstExam = defaults.has_exams === false
      if (defaults.has_exams) {
        track('repeat_entry')
        const gradeSize = defaults.grade_size ? String(defaults.grade_size) : ''
        this.setData({ profileGradeSize: gradeSize, 'form.grade_size': gradeSize })
      }
    } catch (_) { /* silent */ }
  },
  applyExtractedExam(extraction, recognition = {}) {
    const current = this.data.form
    const scores = { ...(extraction.scores || {}) }
    const detectedPe = recognition.pe_detected ?? (scores.pe != null || extraction.physical_score != null)
    const recognizedPe = detectedPe ? (scores.pe ?? extraction.physical_score) : null
    scores.pe = String(recognizedPe ?? DEFAULT_PE)
    const detectedDate = recognition.exam_date_detected === false ? current.exam_date : (extraction.exam_date || current.exam_date)
    const detectedTotal = recognition.total_detected ?? (!recognition.total_from_subjects && Number(extraction.total_score) > 0)
    const detectedName = extraction.name === '待确认成绩' ? '' : extraction.name
    const special = Boolean(extraction.total_full_mark && this.data.examFullMark && extraction.total_full_mark !== this.data.examFullMark)
    const includesPe = recognition.pe_confirmation_required ? detectedPe : (extraction.score_includes_pe ?? detectedPe)
    const culture = detectedTotal ? cultureFromTotal(extraction.total_score, includesPe, recognizedPe) : ''
    const sum = this.calculatedCulture(scores)
    const cultureReview = detectedTotal ? this.cultureReview(culture, sum, extraction.total_score) : ''
    this.setData({
      form: {
        ...current,
        name: detectedName || (current.name && current.name !== this.shortExamName('', current.exam_date) ? current.name : this.shortExamName('', detectedDate)),
        exam_date: detectedDate,
        culture_total: culture,
        total_full_mark: extraction.total_full_mark ?? current.total_full_mark ?? null,
        scores,
        class_rank: extraction.class_rank ?? '',
        grade_rank: extraction.grade_rank ?? '',
        grade_size: extraction.grade_size ?? this.data.profileGradeSize,
        district_rank: extraction.district_rank ?? ''
      },
      cultureReview, totalFromSubjects: false, showSubjects:true, warnings: [],
      specialPrompt: special && current.comparison_mode !== 'special',
      specialFullMark: special ? String(extraction.total_full_mark) : this.data.specialFullMark
    })
    this.refreshPreview()
  },

  shortExamName(name, date, special = false) {
    const match = String(date || '').match(/^(\d{4})-(\d{2})-(\d{2})$/)
    const suffix = match ? `${match[2]}${match[3]}` : ''
    const base = String(name || '').trim().replace(/[-－]\d{6}$/, '')
    if (base && suffix) return `${base}-${String(match[1]).slice(-2)}${suffix}`
    if (base) return base
    return `${special ? '专项' : '模考'}-${match ? String(match[1]).slice(-2) + suffix : '记录'}`
  },
  confirmSpecial() {
    const values = {'form.comparison_mode':'special', specialPrompt:false, specialFullMark:this.data.specialFullMark || this.data.form.total_full_mark || this.data.examFullMark}
    if (this.data.form.name === this.shortExamName('', this.data.form.exam_date)) values['form.name'] = this.shortExamName('', this.data.form.exam_date, true)
    this.setData(values)
    this.refreshPreview()
  },
}))
