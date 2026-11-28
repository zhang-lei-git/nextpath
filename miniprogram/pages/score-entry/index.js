const { request, uploadScoreImage, track } = require('../../utils/request')

Page({
  data: {
    form: { name: '', exam_date: '', total_score: '', score_includes_pe: false, class_rank: '', grade_rank: '', grade_size: '', comparison_mode: 'standard', scores: { pe: '60' } },
    subjects: [],
    examFullMark: null,
    totalFromSubjects: false, originalTotal: null,
    uploading: false,
    saving: false,
    examId: '',
    warnings: [], specialPrompt:false, ocrReady:false,
    profileGradeSize: '', showSubjects:false, inclusivePreview:'', specialFullMark:''
  },
  async onLoad(options) {
    track('entry_open')
    this.draftKey = `nextpath-score-draft-${getApp().globalData.accessToken.slice(-12)}-${options.id || 'new'}`
    const draft = wx.getStorageSync(this.draftKey)
    this.submissionKey = draft && draft.submissionKey || `${Date.now()}-${Math.random().toString(36).slice(2)}`
    const now = new Date()
    const date = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`
    this.setData({ 'form.exam_date': date, 'form.name': this.shortExamName('', date) })
    await this.loadScoringScheme()
    if (!options.id) await this.loadProfileDefaults()
    if (draft) this.restoreDraft(draft)
    if (options.id) {
      try {
        const exam = await request({ path: `/exams/${options.id}` })
        const physical = exam.scores && exam.scores.pe !== undefined ? exam.scores.pe : (exam.physical_score === null || exam.physical_score === undefined ? 60 : exam.physical_score)
        const scores = { ...(exam.scores || {}), pe: String(physical) }
        const total = exam.total_score
        this.setData({
          examId: exam.id,
          form: { ...exam, total_score: String(total), scores, class_rank: exam.class_rank || '', grade_rank: exam.grade_rank || '', grade_size: exam.grade_size || '' },
          examFullMark: exam.total_full_mark || this.data.examFullMark,
          showSubjects:false
        })
        if (draft) this.restoreDraft(draft)
        wx.setNavigationBarTitle({ title: '修改成绩' })
      } catch (error) { wx.showToast({ title: error.message, icon: 'none' }) }
    }
    this.refreshPreview()
  },
  restoreDraft(draft) {
    const { specialPrompt, specialFullMark, showSubjects, ocrReady, originalTotal, manualTotal } = draft.confirmation || {}
    this.manualTotal = manualTotal ?? draft.form.total_score
    this.setData({
      form: { ...draft.form, name: draft.form.name || this.shortExamName('', draft.form.exam_date, draft.form.comparison_mode === 'special') },
      specialPrompt: Boolean(specialPrompt), specialFullMark: specialFullMark || '', showSubjects: Boolean(showSubjects),
      ocrReady: Boolean(ocrReady), originalTotal: originalTotal ?? null,
      totalFromSubjects: manualTotal !== undefined && this.isCompleteSubjectSet(draft.form.scores)
    })
  },
  onHide() { this.saveDraft() },
  onUnload() { this.saveDraft() },
  saveDraft() {
    const { form, specialPrompt, specialFullMark, showSubjects, ocrReady, originalTotal } = this.data
    if (!this.saved && this.draftKey) wx.setStorageSync(this.draftKey, {
      form, submissionKey: this.submissionKey,
      confirmation: { specialPrompt, specialFullMark, showSubjects, ocrReady, originalTotal, manualTotal: this.manualTotal }
    })
  },
  updateField(event) {
    const key = event.currentTarget.dataset.key
    const value = event.detail.value
    if (key === 'total_score' && this.data.totalFromSubjects) return
    if (key === 'total_score' && !this.manualTracked) {
      track('method_manual')
      this.manualTracked = true
    }
    const values = { [`form.${key}`]: value, warnings: [] }
    if (key === 'exam_date' && this.data.form.name === this.shortExamName('', this.data.form.exam_date, this.data.form.comparison_mode === 'special')) values['form.name'] = this.shortExamName('', value, this.data.form.comparison_mode === 'special')
    this.setData(values)
    this.refreshPreview()
  },
  correctPeMode() {
    wx.showActionSheet({
      itemList: ['总分已含体育', '总分不含体育'],
      success: ({ tapIndex }) => {
        this.setData({ 'form.score_includes_pe': tapIndex === 0, warnings: [] })
        this.refreshPreview()
      }
    })
  },
  updateSubject(event) {
    const key = event.currentTarget.dataset.key
    const scores = { ...this.data.form.scores, [key]: event.detail.value }
    this.setData({ 'form.scores': scores, warnings: [] })
    this.refreshPreview()
  },
  chooseImage() {
    if (this.data.uploading) return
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
    if (this.data.saving || this.data.uploading) return
    this.refreshPreview()
    const form = this.data.form
    if (!form.exam_date || form.total_score === '') {
      wx.showToast({ title: '请填写考试日期和总分', icon: 'none' })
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
      const totalScore = Number(form.total_score)
      const physicalScore = this.physicalScore(form.scores)
      const savedExam = await request({
        path: this.data.examId ? `/exams/${this.data.examId}` : '/exams', method: this.data.examId ? 'PUT' : 'POST',
        data: {
          ...form,
          name: form.name.trim() || this.shortExamName('', form.exam_date, form.comparison_mode === 'special'),
          submission_key: this.submissionKey,
          total_score: totalScore,
          total_full_mark: form.comparison_mode === 'special' ? Number(this.data.specialFullMark || form.total_full_mark) || null : this.data.examFullMark,
          physical_score: physicalScore,
          score_includes_pe: Boolean(form.score_includes_pe),
          class_rank: form.class_rank ? Number(form.class_rank) : null,
          grade_rank: form.grade_rank ? Number(form.grade_rank) : null,
          grade_size: form.grade_size ? Number(form.grade_size) : null,
          scores: hasSubjectScores
            ? Object.fromEntries(Object.entries(form.scores).filter(([, value]) => value !== '').map(([key, value]) => [key, Number(value)]))
            : {}
        }
      })
      wx.showToast({ title: this.data.examId ? '成绩已更新' : '成绩已保存', icon: 'success' })
      this.saved = true
      track('save_success')
      wx.removeStorageSync(this.draftKey)
      setTimeout(() => wx.redirectTo({ url: `/pages/analysis/index?exam_id=${savedExam.id}` }), 300)
    } catch (error) { track('save_failure'); wx.showToast({ title: error.message, icon: 'none' }) }
    finally { this.setData({ saving: false }) }
  },
  validateAnomalies() {
    const form = this.data.form
    const warnings = []
    if (this.data.specialPrompt) warnings.push('请确认专项考试口径')
    if (form.comparison_mode === 'special' && !Number(this.data.specialFullMark || form.total_full_mark)) warnings.push('请填写本次特殊考试满分')
    const total = Number(form.total_score)
    if (!Number.isFinite(total)) warnings.push('请填写有效总分')
    const calculated = this.calculatedTotal(form)
    if (calculated !== null && Math.abs(calculated - total) > 1e-6) warnings.push('成绩单总分与完整分科合计不一致')
    const pe = this.physicalScore(form.scores)
    const fullMark = form.comparison_mode === 'special' ? Number(this.data.specialFullMark || form.total_full_mark) : this.data.examFullMark
    if (fullMark && total + (form.score_includes_pe ? 0 : pe) > fullMark) warnings.push('含体育总分超过本次满分，请核对考试口径')
    if (!Number.isFinite(pe) || pe < 0 || pe > (this.data.subjects.find(({key}) => key === 'pe')?.fullMark ?? 60)) warnings.push('请核对体育成绩')
    if (total < 0) warnings.push('总分不能为负数')
    this.data.subjects.forEach((subject) => {
      const value = Number(form.scores[subject.key])
      if (form.scores[subject.key] !== '' && form.scores[subject.key] !== undefined && (!Number.isFinite(value) || value < 0)) warnings.push(`${subject.name}请填写有效分数`)
      if (subject.key !== 'pe' && value && value > subject.fullMark) warnings.push(`${subject.name} ${value} 超过满分 ${subject.fullMark}`)
    })
    const gradeRank = Number(form.grade_rank)
    const gradeSize = Number(form.grade_size)
    if (gradeRank && gradeSize && gradeRank > gradeSize) warnings.push(`年级排名 ${gradeRank} 超过年级人数 ${gradeSize}`)
    for (const key of ['class_rank', 'grade_rank', 'grade_size']) {
      if (form[key] !== '' && form[key] !== null && form[key] !== undefined && (!Number.isInteger(Number(form[key])) || Number(form[key]) < 1)) warnings.push('排名和人数请填写正整数')
    }
    return warnings
  },
  toggleSubjects() { this.setData({showSubjects:!this.data.showSubjects}) },
  updateSpecialFullMark(event) { this.setData({specialFullMark:event.detail.value}) },
  physicalScore(scores) {
    return scores.pe === '' || scores.pe == null ? 60 : Number(scores.pe)
  },
  calculatedTotal(form) {
    if (!this.isCompleteSubjectSet(form.scores)) return null
    const academicTotal = this.data.subjects.filter(({key}) => key !== 'pe')
      .reduce((total, {key}) => total + Number(form.scores[key]), 0)
    return Math.round((academicTotal + (form.score_includes_pe ? this.physicalScore(form.scores) : 0)) * 100) / 100
  },
  refreshPreview() {
    const form = this.data.form
    const calculated = this.calculatedTotal(form)
    const values = { totalFromSubjects: calculated !== null }
    if (calculated !== null && !this.data.totalFromSubjects) this.manualTotal = form.total_score
    if (calculated !== null) values['form.total_score'] = String(calculated)
    else if (this.data.totalFromSubjects) values['form.total_score'] = this.manualTotal ?? ''
    const total = values['form.total_score'] ?? form.total_score
    values.originalTotalDiffers = calculated !== null && this.data.originalTotal !== null && calculated !== this.data.originalTotal
    const inclusive = Number(total) + (form.score_includes_pe ? 0 : this.physicalScore(form.scores))
    values.inclusivePreview = total !== '' && Number.isFinite(inclusive) ? String(Math.round(inclusive * 100) / 100) : ''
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
      const scheme = await request({ path: '/profile/scoring-scheme' })
      const labels = { chinese: '语文', math: '数学', english: '英语', physics: '物理', history: '历史', politics: '道法', chemistry: '化学', biology: '生物', geography: '地理', pe: '体育' }
      const scores = { ...this.data.form.scores }
      if (scores.pe === undefined) scores.pe = '60'
      this.setData({
        examFullMark: scheme.total_full_mark,
        subjects: Object.keys(scheme.counted_subjects).map((key) => ({ key, name: labels[key] || key, fullMark: scheme.counted_subjects[key] })),
        'form.scores': scores
      })
    } catch (_) { this.setData({ examFullMark: null, subjects: [] }) }
  },
  async loadProfileDefaults() {
    try {
      const defaults = await request({ path: '/exams/entry-defaults' })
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
    scores.pe = String(detectedPe ? (scores.pe ?? extraction.physical_score ?? 60) : 60)
    const detectedDate = recognition.exam_date_detected === false ? current.exam_date : (extraction.exam_date || current.exam_date)
    const detectedTotal = recognition.total_detected ?? (!recognition.total_from_subjects && Number(extraction.total_score) > 0)
    const extractedTotal = Number(extraction.total_score)
    const detectedName = extraction.name === '待确认成绩' ? '' : extraction.name
    const special = Boolean(extraction.total_full_mark && this.data.examFullMark && extraction.total_full_mark !== this.data.examFullMark)
    const includesPe = recognition.pe_confirmation_required ? detectedPe : (extraction.score_includes_pe ?? detectedPe)
    this.setData({
      form: {
        ...current,
        name: detectedName || (current.name && current.name !== this.shortExamName('', current.exam_date) ? current.name : this.shortExamName('', detectedDate)),
        exam_date: detectedDate,
        total_score: detectedTotal && Number.isFinite(extractedTotal) ? String(extractedTotal) : '',
        total_full_mark: extraction.total_full_mark ?? current.total_full_mark ?? null,
        score_includes_pe: includesPe,
        scores,
        class_rank: extraction.class_rank ?? '',
        grade_rank: extraction.grade_rank ?? '',
        grade_size: extraction.grade_size ?? this.data.profileGradeSize
      },
      originalTotal: detectedTotal ? extractedTotal : null, totalFromSubjects: false, showSubjects:true, warnings: [],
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
})
