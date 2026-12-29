const { withShare } = require('../../utils/share')
const { request } = require('../../utils/request')
const { decodeOption, admissionRegion } = require('../../utils/navigation')
const {buildSchoolDetail} = require('../../utils/school-detail-view')
Page(withShare({
  data: { name: '', schoolCode: '', schoolCampus: '', facts: [], schools: [], tier: '', fitTier: '', scope: '', region:'西安', year:2027, loading: true, failed:false, showDataNote:false },
  async onLoad(options = {}) {
    this.options=options
    const name = decodeOption(options.name)
    const region=admissionRegion(options.region), reference_year=Number(options.year)||2027
    const names = decodeOption(options.names).split('|').filter(Boolean)
    const isSingleSchool = Boolean(name) && names.length === 0
    const listTier = isSingleSchool ? '' : decodeOption(options.tier)
    const listScope = isSingleSchool ? '' : decodeOption(options.scope)
    const fitTier = isSingleSchool ? (decodeOption(options.fit_tier) || decodeOption(options.tier)) : ''
    this.setData({ name, schoolCode: decodeOption(options.code), schoolCampus: decodeOption(options.campus), region, year:reference_year, tier: listTier, fitTier, scope: listScope, schools: names.map((item) => ({ name: item, facts: [] })) })
    this.setData({loading:true,failed:false})
    try {
      if (names.length) {
        const results = await Promise.all(names.map((school) => request({ path: `/data/consumer/schools/${encodeURIComponent(school)}`, data: { region, reference_year } })))
        this.setData({ schools: names.map((school, index) => ({ name: school, facts: results[index].facts || [] })) })
      } else {
        const code = decodeOption(options.code)
        const campus = decodeOption(options.campus)
        const position = decodeOption(options.position).split(',').filter(Boolean).map(Number)
        const boundary = decodeOption(options.boundary).split(',').filter(Boolean).map(Number)
        const historical = options.historical === '1'
        const scoreRange = decodeOption(options.score_range).split(',').filter(Boolean).map(Number)
        const provisionalSafe = options.provisional_safe === '1'
        const data = {region, reference_year}
        if (code) data.school_code = code
        if (campus) data.campus = campus
        const result = await request({path:`/data/consumer/schools/${encodeURIComponent(name)}`,data,retryRead:true})
        const basicFact = (result.facts || []).find(row => ['学校基本信息', '学校档案'].includes(row.field))?.value || {}
        const legacyRef = result.historical_school_reference || {}
        this.setData({
          schoolCode: code || legacyRef.code || basicFact.school_code || '',
          schoolCampus: campus || legacyRef.campus || basicFact.campus || '',
          facts: result.facts || [],
          detail: buildSchoolDetail(result, {
            code, campus, position, boundary, savedResult:options.saved_result === '1', historical, scoreRange, year: reference_year, fullMark: Number(options.full_mark),
            fitTier, provisionalSafe
          }),
          showQuotas:false,
          showDataNote:false
        })

      }
    } catch (_) { this.setData({failed:true}); wx.showToast({ title: '暂时无法读取学校信息', icon: 'none' }) }
    finally { this.setData({ loading: false }) }
  },
  retry() { return this.onLoad(this.options || {}) },
  toggleQuotas() {
    this.setData({ showQuotas:!this.data.showQuotas })
  },
  toggleDataNote() {
    this.setData({ showDataNote:!this.data.showDataNote })
  },
  openParentFeedback() {
    const params = [`name=${encodeURIComponent(this.data.name || '')}`]
    if (this.data.schoolCode) params.push(`code=${encodeURIComponent(this.data.schoolCode)}`)
    if (this.data.schoolCampus) params.push(`campus=${encodeURIComponent(this.data.schoolCampus)}`)
    const feedbackYear = this.data.year === 2025 ? 2025 : 2026
    params.push(`year=${feedbackYear}`)
    wx.navigateTo({ url: `/pages/parent-feedback/index?${params.join('&')}` })
  },
  formatSchoolFact(fact) {
    const labels={summary:'介绍',level:'类型',district:'所在区',address:'地址',management:'管理',boarding:'住宿',principal:'校长',short_name:'简称',ownership:'办学性质',batch:'招生批次',campus:'校区',school_code:'学校代码',tags:'特点',tuition:'学费',phone:'联系电话',website:'学校官网',aliases:'别名',classes:'班型',note:'适用说明',cohort_year:'毕业届别',sample_size:'统计人数',statistical_scope:'统计对象',first_tier_rate:'一本比例',six_hundred_rate:'600分比例',high_score_count:'高分人数',double_first_class_rate:'双一流比例',undergraduate_rate:'本科比例',transport:'交通'}
    return Object.entries(fact.value || {}).filter(([key,value])=>value!=null && value!=='' && Object.hasOwn(labels,key)).map(([key,value])=>{
      const display=key.endsWith('_rate') && typeof value==='number' ? `${(value*100).toFixed(1)}%` : Array.isArray(value)?value.join('、'):typeof value==='object'?'':String(value)
      return display ? `${labels[key] || key}：${display}` : ''
    }).filter(Boolean).join('\n')
  },
  openSchool(event) { wx.redirectTo({ url: `/pages/school-detail/index?name=${encodeURIComponent(event.currentTarget.dataset.name)}&year=${this.data.year}&region=${encodeURIComponent(this.data.region)}` }) }
}))
