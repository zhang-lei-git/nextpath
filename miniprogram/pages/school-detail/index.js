const { request } = require('../../utils/request')
const { decodeOption, admissionRegion } = require('../../utils/navigation')
Page({
  data: { name: '', facts: [], schools: [], tier: '', scope: '', region:'西安', year:2027, loading: true, failed:false },
  async onLoad(options) {
    this.options=options
    const name = decodeOption(options.name)
    const region=admissionRegion(options.region), reference_year=Number(options.year)||2027
    const names = decodeOption(options.names).split('|').filter(Boolean)
    this.setData({ name, region, year:reference_year, tier: options.tier || '', scope: options.scope || '', schools: names.map((item) => ({ name: item, facts: [] })) })
    this.setData({loading:true,failed:false})
    try {
      if (names.length) {
        const results = await Promise.all(names.map((school) => request({ path: `/data/consumer/schools/${encodeURIComponent(school)}`, data: { region, reference_year } })))
        this.setData({ schools: names.map((school, index) => ({ name: school, facts: results[index].facts || [] })) })
      } else {
        const result = await request({ path: `/data/consumer/schools/${encodeURIComponent(name)}`, data: { region, reference_year } })
        this.setData({ facts: (result.facts || []).map(fact => ({...fact, display:fact.field === '录取参考线'
          ? `历史录取参考：${fact.value.score} 分（${fact.reference_year}年原始计分口径，不能直接与当年分数比较）`
          : this.formatSchoolFact(fact) })) })
      }
    } catch (_) { this.setData({failed:true}); wx.showToast({ title: '暂时无法读取学校信息', icon: 'none' }) }
    finally { this.setData({ loading: false }) }
  },
  retry() { return this.onLoad(this.options || {}) },
  formatSchoolFact(fact) {
    const labels={summary:'介绍',level:'类型',district:'所在区',address:'地址',management:'管理',boarding:'住宿',principal:'校长',short_name:'简称',ownership:'办学性质',batch:'招生批次',campus:'校区',school_code:'学校代码',tags:'特点',tuition:'学费',phone:'联系电话',website:'学校官网',aliases:'别名',classes:'班型',source_title:'资料来源',source_url:'来源链接',note:'适用说明',cohort_year:'毕业届别',sample_size:'统计人数',statistical_scope:'统计对象',first_tier_rate:'一本比例',six_hundred_rate:'600分比例',high_score_count:'高分人数',double_first_class_rate:'双一流比例',undergraduate_rate:'本科比例',transport:'交通'}
    return Object.entries(fact.value || {}).filter(([key,value])=>value!=null && value!=='' && !['source','school_stage','historical_admission_lines','source_fact_id'].includes(key)).map(([key,value])=>{
      const display=key.endsWith('_rate') && typeof value==='number' ? `${(value*100).toFixed(1)}%` : Array.isArray(value)?value.join('、'):typeof value==='object'?'':String(value)
      return display ? `${labels[key] || key}：${display}` : ''
    }).filter(Boolean).join('\n')
  },
  openSchool(event) { wx.redirectTo({ url: `/pages/school-detail/index?name=${encodeURIComponent(event.currentTarget.dataset.name)}&year=${this.data.year}&region=${encodeURIComponent(this.data.region)}` }) }
})
