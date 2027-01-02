const { withShare } = require('../../utils/share')
const { signedIn, startEntry } = require('../../utils/onboarding')
const { request } = require('../../utils/request')

Page(withShare({
  data: {
    guest:false,
    exams: [],
    points: [],
    loading: true, loadError:false,
    activeTab: 'score',
    rankScope: 'grade',
    cityViewMode: 'projected',
    hasDistinctCityViews: false,
    hasClassRanks: false,
    fullMark: 640,
    chartTitle: '总分变化',
    hasIncomplete: false
  },
  onShow() { this.load() },
  async load() {
    if (!signedIn()) { this.setData({guest:true,exams:[],points:[],loading:false,loadError:false}); return }
    this.setData({guest:false,loading:true,loadError:false})
    try {
      const exams = await request({ path: '/exams' })
      let points = []
      try {
        const trend = await request({ path: '/exams/trend' })
        points = trend.points || []
      } catch (_) {
        points = []
      }
      const hasGradeRanks = points.some((point) => point.grade_rank)
      const hasClassRanks = points.some((point) => point.class_rank)
      const hasDistinctCityViews = points.some((point) => point.has_distinct_views && point.projected_rank_range)
      this.setData({
        exams: exams.map((item) => ({
          ...item,
          score_rate: item.analysis_full_mark ? `${(item.inclusive_total_score / item.analysis_full_mark * 100).toFixed(1)}%` : '—',
          grade_percentile: item.grade_rank && item.grade_size ? `年级前 ${(item.grade_rank / item.grade_size * 100).toFixed(1)}%` : '年级位置待补充',
          position_summary: item.grade_rank && item.grade_size ? `年级第 ${item.grade_rank} / ${item.grade_size} 名` : item.class_rank ? `班级第 ${item.class_rank} 名` : '排名待补充'
        })),
        points,
        fullMark: points.length ? points[0].full_mark : 640,
        hasIncomplete: points.some((p) => !p.grade_percentile),
        hasClassRanks,
        hasDistinctCityViews,
        cityViewMode: 'projected',
        rankScope: hasGradeRanks ? 'grade' : (hasClassRanks ? 'class' : 'grade')
      })
      this.updateChartTitle()
    }
    catch (_) { this.setData({ loadError:true }) }
    finally { this.setData({ loading: false }) }
  },
  switchTab(event) {
    const tab = event.currentTarget.dataset.tab
    this.setData({ activeTab: tab })
    this.updateChartTitle()
  },
  updateChartTitle() {
    const cityTitle = this.data.hasDistinctCityViews
      ? (this.data.cityViewMode === 'current' ? '全区位次估算（仅看卷面分）' : '全区位次估算（综合预估）')
      : '历次排名估算'
    const titles = { score: '总分变化', rate: '得分率变化', city: cityTitle, rank: this.data.rankScope === 'class' ? '班级名次变化' : '年级名次变化' }
    this.setData({ chartTitle: titles[this.data.activeTab] || '' })
  },
  switchCityViewMode(event) {
    const mode = event.currentTarget.dataset.mode
    if (!['projected', 'current'].includes(mode)) return
    this.setData({ cityViewMode: mode, activeTab: 'city' })
    this.updateChartTitle()
  },
  switchRankScope(event) { this.setData({ rankScope: event.currentTarget.dataset.scope, activeTab: 'rank' }); this.updateChartTitle() },
  add() { return startEntry() },
  result(event) { wx.navigateTo({url:`/pages/analysis/index?exam_id=${event.currentTarget.dataset.id}`}) },
  edit(event) { wx.navigateTo({ url: `/pages/score-entry/index?id=${event.currentTarget.dataset.id}` }) },
  goHome() { wx.redirectTo({ url: '/pages/home/index' }) },
  showProfile() { wx.redirectTo({ url: '/pages/profile/index' }) }
}))
