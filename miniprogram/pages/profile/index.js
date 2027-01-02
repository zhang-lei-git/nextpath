const { withShare } = require('../../utils/share')
const { signedIn } = require('../../utils/onboarding')
const { request } = require('../../utils/request')
const { XIAN_COMMUTER_ZONES, sanitizeCommuterZones } = require('../../utils/navigation')

function buildZoneOptions(selected = []) {
  const active = new Set(sanitizeCommuterZones(selected))
  return XIAN_COMMUTER_ZONES.map(zone => ({ zone, selected: active.has(zone) }))
}

Page(withShare({
  data: {
    guest:false, profileReady:false,
    form: { student_name: '', junior_school: '', grade: '初三', cohort_year: 2027, class_type_raw: '', class_type_standard: '未知', target_school: '', preferred_zones: [] },
    grades: ['初一', '初二', '初三'], gradeIndex: 2, saving: false,
    regions: ['西安城六区', '西咸新区', '周边县区'], regionIndex: 0,
    cohorts: [2025, 2026, 2027, 2028, 2029], cohortIndex: 2,
    classTypes: ['未知', '创新', '重点', '平行'], classTypeIndex: 0,
    zoneOptions: buildZoneOptions([]),
    juniorMatches: [], targetMatches: []
  },
  async onShow() {
    if (!signedIn()) {
      this.setData({guest:true,profileReady:false,canShareOutcome:false,juniorMatches:[],targetMatches:[]})
      this.toLogin()
      return
    }
    try {
      const result = await request({path:'/profile/outcome'})
      this.setData({canShareOutcome: Boolean(result.submission || result.exams.length)})
    } catch (_) {}
  },
  openOutcome() { wx.navigateTo({url:'/pages/outcome/index'}) },
  async onLoad(options = {}) {
    this.intent = options.intent === 'entry' ? 'entry' : 'home'
    if (!signedIn()) { this.setData({guest:true}); return }
    try {
      const profile = await request({ path: '/profile' })
      const preferredZones = sanitizeCommuterZones(profile.preferred_zones || [])
      const form = {
        student_name: profile.student_name || '',
        junior_school: profile.junior_school || '',
        grade: profile.grade || '初三', cohort_year: profile.cohort_year || 2027, admission_region: profile.admission_region || '西安城六区',
        class_type_raw: profile.class_type_raw || '',
        class_type_standard: profile.class_type_standard || '未知',
        target_school: profile.target_school || '',
        preferred_zones: preferredZones
      }
      this.setData({
        form, guest:false, profileReady:true,
        zoneOptions: buildZoneOptions(preferredZones),
        gradeIndex: this.data.grades.indexOf(form.grade),
        classTypeIndex: Math.max(0, this.data.classTypes.indexOf(form.class_type_standard)),
        cohortIndex: Math.max(0, this.data.cohorts.indexOf(form.cohort_year)),
        regionIndex: Math.max(0, this.data.regions.indexOf(form.admission_region))
      })
    } catch (_) { wx.showToast({ title: '暂时无法读取档案', icon: 'none' }) }
  },
  // 未登录不显示中间页，直接换成登录页；登录后直达首页。
  toLogin() {
    if (this.leaving) return
    this.leaving = true
    wx.redirectTo({ url: '/pages/login/index?intent=profile' })
  },
  logout() { getApp().leavePersonalService() },
  input(event) {
    const key = event.currentTarget.dataset.key
    const value = event.detail.value
    this.setData({ [`form.${key}`]: value })
    if (key === 'junior_school') this.searchSchool(value, 'junior', 'juniorMatches')
    if (key === 'target_school') this.searchSchool(value, 'senior', 'targetMatches')
  },
  searchSchool(query, schoolStage, resultKey) {
    clearTimeout(this.searchTimer)
    if (query.trim().length < 2) {
      this.setData({ [resultKey]: [] })
      return
    }
    this.searchTimer = setTimeout(async () => {
      try {
        const result = await request({
          path: '/data/consumer/school-search',
          data: { region: '西安', reference_year: this.data.form.cohort_year || 2027, query: query.trim(), school_stage: schoolStage }
        })
        if (this.data.form[schoolStage === 'junior' ? 'junior_school' : 'target_school'] === query) {
          this.setData({ [resultKey]: result.facts || [] })
        }
      } catch (_) { this.setData({ [resultKey]: [] }) }
    }, 250)
  },
  selectSchool(event) {
    const key = event.currentTarget.dataset.key
    this.setData({ [`form.${key}`]: event.currentTarget.dataset.name, [key === 'junior_school' ? 'juniorMatches' : 'targetMatches']: [] })
  },
  gradeChange(event) {
    const gradeIndex = Number(event.detail.value)
    this.setData({ 'form.grade': this.data.grades[gradeIndex], gradeIndex })
  },
  cohortChange(event) {
    const cohortIndex = Number(event.detail.value)
    this.setData({ 'form.cohort_year': this.data.cohorts[cohortIndex], cohortIndex })
  },
  regionChange(event) {
    const regionIndex = Number(event.detail.value)
    this.setData({ 'form.admission_region': this.data.regions[regionIndex], regionIndex })
  },
  classTypeChange(event) {
    const classTypeIndex = Number(event.detail.value)
    this.setData({ 'form.class_type_standard': this.data.classTypes[classTypeIndex], classTypeIndex })
  },
  togglePreferredZone(event) {
    const zone = event.currentTarget.dataset.zone
    if (!zone) return
    const current = sanitizeCommuterZones(this.data.form.preferred_zones || [])
    const idx = current.indexOf(zone)
    if (idx >= 0) current.splice(idx, 1)
    else current.push(zone)
    this.setData({
      'form.preferred_zones': current,
      zoneOptions: buildZoneOptions(current)
    })
  },
  async save() {
    if (!signedIn() || !this.data.profileReady) return
    const form = this.data.form
    if (!form.student_name.trim() || !form.junior_school.trim()) {
      wx.showToast({ title: '请填写孩子称呼和所在初中', icon: 'none' }); return
    }
    this.setData({ saving: true })
    try {
      await request({ path: '/profile', method: 'PUT', data: form })
      wx.showToast({ title: '档案已保存', icon: 'success' })
      setTimeout(() => wx.redirectTo({ url: this.intent === 'entry' ? '/pages/score-entry/index' : '/pages/home/index' }), 400)
    } catch (error) { wx.showToast({ title: error.message, icon: 'none' }) }
    finally { this.setData({ saving: false }) }
  },
  deleteData() {
    wx.showModal({
      title: '删除孩子数据',
      content: '将删除档案、成绩、报告、成绩图片和已回填的中考结果，删除后无法恢复。',
      confirmText: '确认删除',
      confirmColor: '#B42318',
      success: async ({ confirm }) => {
        if (!confirm) return
        try {
          await request({ path: '/profile', method: 'DELETE' })
          wx.showToast({ title: '数据已删除', icon: 'success' })
          setTimeout(() => wx.redirectTo({ url: '/pages/home/index' }), 500)
        } catch (error) { wx.showToast({ title: error.message, icon: 'none' }) }
      }
    })
  },
  async exportData() {
    try {
      const data=await request({path:'/profile/export'})
      const filePath=wx.env.USER_DATA_PATH+'/nextpath-data.json'
      wx.getFileSystemManager().writeFile({filePath,data:JSON.stringify(data,null,2),encoding:'utf8',
        success:()=>wx.shareFileMessage({filePath,fileName:'孩子的升学记录.json',fail:()=>wx.showToast({title:'文件已保存，可稍后重试分享',icon:'none'})}),
        fail:()=>wx.showToast({title:'导出失败，请重试',icon:'none'})})
    } catch(error){wx.showToast({title:error.message,icon:'none'})}
  },
  goHome() { wx.redirectTo({ url: '/pages/home/index' }) },
  goScores() { wx.redirectTo({ url: '/pages/scores/index' }) },
  showPrivacy() { wx.navigateTo({ url: '/pages/privacy/index' }) }
}))
