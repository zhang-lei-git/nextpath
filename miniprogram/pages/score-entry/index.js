const { request, uploadScoreImage, track } = require('../../utils/request')

Page({
  data: {
    form: { name: '', exam_date: '', total_score: '', score_includes_pe: true, class_rank: '', grade_rank: '', grade_size: '', comparison_mode: 'standard', scores: { pe: '60' } },
    subjects: [],
    examFullMark: null,
    hasSubjectScores: false,
    uploading: false,
    saving: false,
    recording: false,
    voiceText: '',
    examId: '',
    warnings: [],
    profileGradeSize: '', peNeedsConfirmation:false, showSubjects:false, inclusivePreview:'', specialFullMark:''
  },
  async onLoad(options) {
    track('entry_open')
    this.draftKey = `nextpath-score-draft-${getApp().globalData.accessToken.slice(-12)}-${options.id || 'new'}`
    const draft = wx.getStorageSync(this.draftKey)
    this.submissionKey = draft && draft.submissionKey || `${Date.now()}-${Math.random().toString(36).slice(2)}`
    const now = new Date()
    const date = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`
    this.setData({ 'form.exam_date': date })
    await this.loadScoringScheme()
    await this.loadProfileDefaults()
    if (draft) this.setData({ form: draft.form })
    if (options.id) {
      try {
        const exam = await request({ path: `/exams/${options.id}` })
        const physical = exam.scores && exam.scores.pe !== undefined ? exam.scores.pe : (exam.physical_score === null || exam.physical_score === undefined ? 60 : exam.physical_score)
        const scores = { ...(exam.scores || {}), pe: String(physical) }
        const hasSubjectScores = false
        const total = exam.total_score
        this.setData({
          examId: exam.id,
          form: { ...exam, total_score: String(total), scores, class_rank: exam.class_rank || '', grade_rank: exam.grade_rank || '', grade_size: exam.grade_size || '' },
          examFullMark: exam.total_full_mark || this.data.examFullMark,
          hasSubjectScores
        })
        if (draft) this.setData({form:draft.form})
        wx.setNavigationBarTitle({ title: '修改成绩' })
      } catch (error) { wx.showToast({ title: error.message, icon: 'none' }) }
    }
    this.refreshPreview()
  },
  onHide() { this.saveDraft() },
  onUnload() { this.saveDraft() },
  saveDraft() {
    if (!this.saved && this.draftKey) wx.setStorageSync(this.draftKey, {form: this.data.form, submissionKey: this.submissionKey})
  },
  updateField(event) {
    const key = event.currentTarget.dataset.key
    const value = event.detail.value
    if (key === 'total_score') { this.autoTotal = false; if(!this.manualTracked){track('method_manual');this.manualTracked=true} }
    this.setData({ [`form.${key}`]: value, warnings: [] })
    this.refreshPreview()
  },
  peModeChange(event) { this.setData({'form.score_includes_pe': event.detail.value, peNeedsConfirmation:false}); this.refreshPreview() },
  comparisonModeChange(event) {
    this.setData({ 'form.comparison_mode': event.detail.value ? 'special' : 'standard' }); this.refreshPreview()
  },
  updateSubject(event) {
    const key = event.currentTarget.dataset.key
    const scores = { ...this.data.form.scores, [key]: event.detail.value }
    const hasSubjectScores = this.hasAcademicScores(scores)
    const complete = this.isCompleteSubjectSet(scores)
    const auto = complete && (this.data.form.total_score === '' || this.autoTotal)
    const total = auto ? this.subjectTotal(scores) : this.data.form.total_score
    this.autoTotal = auto
    this.setData({ 'form.scores': scores, 'form.total_score': total, 'form.score_includes_pe': auto ? true : this.data.form.score_includes_pe, hasSubjectScores: false, warnings: [] }); this.refreshPreview()
  },
  chooseImage() {
    if (this.data.uploading) return
    track('method_image')
    wx.chooseMedia({
      count: 1,
      mediaType: ['image'],
      sourceType: ['album', 'camera'],
      success: async ({ tempFiles }) => {
        this.setData({ uploading: true })
        try {
          const result = await uploadScoreImage(tempFiles[0].tempFilePath)
          if (!result.extraction) throw new Error('暂时无法识别这张图片，请重试或手动录入')
          this.applyExtractedExam(result.extraction)
          this.setData({peNeedsConfirmation:result.pe_confirmation_required === true}); this.refreshPreview()
          track(result.recognition_status === 'manual_required' ? 'recognition_failure' : 'recognition_success')
          wx.showToast({ title: '请核对并补全成绩', icon: 'none' })
        } catch (error) { track('recognition_failure'); wx.showToast({ title: error.message, icon: 'none' }) }
        finally { this.setData({ uploading: false }) }
      }
    })
  },
  ocrFromImage(imagePath) {
    return new Promise((resolve) => {
      // wx.ocr is not available in every developer-tool/base-library version.
      // Let the existing server upload flow handle those environments.
      if (!wx.ocr || typeof wx.ocr.generalBasicOcr !== 'function') {
        resolve(null)
        return
      }
      wx.ocr.generalBasicOcr({
        path: imagePath,
        success: ({ textDetections }) => {
          if (!textDetections || !textDetections.length) { resolve(null); return }
          const text = textDetections.map((item) => item.text).join('\n')
          const parsed = this.parseOcrText(text)
          resolve(parsed)
        },
        fail: () => resolve(null)
      })
    })
  },
  parseOcrText(text) {
    const labels = { chinese: '语文', math: '数学', english: '英语', physics: '物理', history: '历史', politics: '(?:道法|政治)', pe: '体育', chemistry: '化学', biology: '生物', geography: '地理' }
    const scores = {}
    Object.entries(labels).forEach(([key, label]) => {
      const matched = text.match(new RegExp(`${label}[：: ]*(\\d+(?:\\.\\d+)?)`))
      if (matched) scores[key] = matched[1]
    })
    if (scores.pe === undefined) scores.pe = '60'
    const totalMatch = text.match(/总分[：: ]*(\d+(?:\.\d+)?)/)
    const nameMatch = text.match(/([^\n]*(?:月考|期中|期末|模考|测验|考试)[^\n]*)/i)
    const gradeRankMatch = text.match(/年级(?:第)?(\d+)名/)
    const classRankMatch = text.match(/班(?:级)?(?:第)?(\d+)名/)
    const gradeSizeMatch = text.match(/年级(?:共|总)?(\d+)人/)
    const hasSubjectScores = this.hasAcademicScores(scores)
    return {
      name: nameMatch ? nameMatch[1].trim() : '',
      total_score: totalMatch ? Number(totalMatch[1]) : (this.isCompleteSubjectSet(scores) ? this.subjectTotal(scores) : 0),
      scores,
      class_rank: classRankMatch ? Number(classRankMatch[1]) : null,
      grade_rank: gradeRankMatch ? Number(gradeRankMatch[1]) : null,
      grade_size: gradeSizeMatch ? Number(gradeSizeMatch[1]) : null,
      physical_score: scores.pe ? Number(scores.pe) : 60
    }
  },
  voiceInput() {
    if (this.data.recording) { wx.stopRecord(); return }
    wx.startRecord({
      timeout: 60000,
      success: (record) => {
        this.setData({ recording: false })
        wx.translateVoice({
          localId: record.tempFilePath,
          isShowProgressTips: 1,
          success: ({ translateResult }) => this.applyVoiceText(translateResult),
          fail: () => wx.showToast({ title: '语音转文字失败，请改用手动录入', icon: 'none' })
        })
      },
      fail: () => { this.setData({ recording: false }); wx.showToast({ title: '需要开启录音权限', icon: 'none' }) }
    })
    this.setData({ recording: true })
  },
  applyVoiceText(text) {
    const labels = { chinese: '语文', math: '数学', english: '英语', physics: '物理', history: '历史', politics: '(?:道法|政治)', pe: '体育' }
    const scores = { ...this.data.form.scores }
    Object.entries(labels).forEach(([key, label]) => {
      const matched = text.match(new RegExp(`${label}[为是：: ]*(\\d+(?:\\.\\d+)?)`))
      if (matched) scores[key] = matched[1]
    })
    if (scores.pe === undefined || scores.pe === '') scores.pe = '60'
    const hasSubjectScores = this.isCompleteSubjectSet(scores)
    const total = hasSubjectScores ? this.subjectTotal(scores) : this.data.form.total_score
    const classRank = text.match(/班(?:级)?(?:第)?(\d+)名/)
    const gradeRank = text.match(/年级(?:第)?(\d+)名/)
    this.setData({
      voiceText: text,
      'form.scores': scores,
      'form.total_score': total,
      'form.class_rank': classRank ? classRank[1] : this.data.form.class_rank,
      'form.grade_rank': gradeRank ? gradeRank[1] : this.data.form.grade_rank,
      hasSubjectScores: false,
      'form.score_includes_pe': hasSubjectScores ? true : this.data.form.score_includes_pe
    })
    wx.showToast({ title: '已填入待确认成绩', icon: 'none' })
  },
  async submit() {
    if (this.data.saving) return
    const form = this.data.form
    if (!form.name || !form.exam_date || form.total_score === '') {
      wx.showToast({ title: '请填写考试名称、日期和总分', icon: 'none' })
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
      const physicalScore = Number(form.scores.pe === '' || form.scores.pe === undefined ? 60 : form.scores.pe)
      const savedExam = await request({
        path: this.data.examId ? `/exams/${this.data.examId}` : '/exams', method: this.data.examId ? 'PUT' : 'POST',
        data: {
          ...form,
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
    if (this.data.peNeedsConfirmation) warnings.push('请确认总分是否已含体育')
    if (form.comparison_mode === 'special' && !Number(this.data.specialFullMark || form.total_full_mark)) warnings.push('请填写本次特殊考试满分')
    const total = Number(form.total_score)
    if (!Number.isFinite(total)) warnings.push('请填写有效总分')
    if (this.isCompleteSubjectSet(form.scores)) {
      const pe = form.scores.pe === '' || form.scores.pe === undefined ? 60 : Number(form.scores.pe)
      const inclusive = total + (form.score_includes_pe ? 0 : pe)
      if (Math.abs(this.subjectTotal(form.scores) - inclusive) > .11) warnings.push('完整分科之和与总分不同，请核对总分及体育计入方式')
    }
    const pe = form.scores.pe === '' || form.scores.pe === undefined ? 60 : Number(form.scores.pe)
    if ((form.comparison_mode === 'special' ? Number(this.data.specialFullMark || form.total_full_mark) : this.data.examFullMark) && total + (form.score_includes_pe ? 0 : pe) > (form.comparison_mode === 'special' ? Number(this.data.specialFullMark || form.total_full_mark) : this.data.examFullMark)) warnings.push('含体育总分超过本次满分，请核对考试口径')
    if (total < 0) warnings.push('总分不能为负数')
    this.data.subjects.forEach((subject) => {
      const value = Number(form.scores[subject.key])
      if (form.scores[subject.key] !== '' && form.scores[subject.key] !== undefined && (!Number.isFinite(value) || value < 0)) warnings.push(`${subject.name}请填写有效分数`)
      if (value && value > subject.fullMark) warnings.push(`${subject.name} ${value} 超过满分 ${subject.fullMark}`)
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
  confirmPe() { this.setData({peNeedsConfirmation:false}); this.refreshPreview() },
  updateSpecialFullMark(event) { this.setData({specialFullMark:event.detail.value}) },
  refreshPreview() { const f=this.data.form; this.setData({inclusivePreview:f.total_score === '' ? '' : (Number(f.total_score)+(f.score_includes_pe ? 0 : Number(f.scores.pe || 60))).toFixed(1)}) },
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
    return academic.length > 0 && academic.every((item) => scores[item.key] !== '' && scores[item.key] !== undefined && scores[item.key] !== null)
  },
  subjectTotal(scores) {
    return Object.values(scores).reduce((sum, value) => sum + (Number(value) || 0), 0)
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
      const dashboard = await request({ path: '/dashboard' })
      if (dashboard.latest_exam && !this.data.examId) track('repeat_entry')
      if (dashboard.latest_exam && dashboard.latest_exam.grade_size) {
        this.setData({
          profileGradeSize: String(dashboard.latest_exam.grade_size),
          'form.grade_size': String(dashboard.latest_exam.grade_size)
        })
      }
    } catch (_) { /* silent */ }
  },
  applyExtractedExam(extraction) {
    const scores = { ...(extraction.scores || {}) }
    scores.pe = scores.pe === undefined ? (extraction.physical_score === undefined || extraction.physical_score === null ? '60' : String(extraction.physical_score)) : String(scores.pe)
    const hasSubjectScores = this.isCompleteSubjectSet(scores)
    const extractedTotal = Number(extraction.total_score)
    this.setData({
      form: {
        ...this.data.form,
        ...extraction,
        name: extraction.name || this.data.form.name,
        total_score: extractedTotal > 0 ? String(extractedTotal) : this.data.form.total_score,
        scores,
        class_rank: extraction.class_rank || this.data.form.class_rank,
        grade_rank: extraction.grade_rank || this.data.form.grade_rank,
        grade_size: extraction.grade_size || this.data.form.grade_size || this.data.profileGradeSize
      },
      examFullMark: this.data.examFullMark,
      hasSubjectScores: false
    }); this.refreshPreview()
  }
})
