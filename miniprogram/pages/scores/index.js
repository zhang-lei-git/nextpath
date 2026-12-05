const { signedIn, startEntry } = require('../../utils/onboarding')
const { request } = require('../../utils/request')

Page({
  data: {
    guest:false,
    exams: [],
    points: [],
    loading: true, loadError:false,
    activeTab: 'score',
    rankScope: 'grade',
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
    const titles = { score: '总分变化', rate: '得分率变化', city:'历次排名估算', rank: this.data.rankScope === 'class' ? '班级名次变化' : '年级名次变化' }
    this.setData({ chartTitle: titles[this.data.activeTab] || '' })
  },
  switchRankScope(event) { this.setData({ rankScope: event.currentTarget.dataset.scope, activeTab: 'rank' }); this.updateChartTitle() },
  add() { return startEntry() },
  result(event) { wx.navigateTo({url:`/pages/analysis/index?exam_id=${event.currentTarget.dataset.id}`}) },
  edit(event) { wx.navigateTo({ url: `/pages/score-entry/index?id=${event.currentTarget.dataset.id}` }) },
  confirmDelete(event) {
    if (this.data.deletingId || this.data.loading) return
    const exam = this.data.exams.find(item => item.id === event.currentTarget.dataset.id)
    if (!exam) return
    this.setData({ deletingId:exam.id })
    wx.showModal({
      title:'删除这次成绩？',
      content:`将删除「${exam.name}」及本场报告。关联的中考结果回填也会移除，受影响的报告会重新生成。删除后无法恢复。`,
      confirmText:'删除',
      confirmColor:'#B42318',
      success:async ({confirm}) => {
        try {
          if (!confirm) return
          const token = getApp().globalData.accessToken
          await request({path:`/exams/${exam.id}`,method:'DELETE'})
          wx.removeStorageSync(`nextpath-score-draft-${token.slice(-12)}-${exam.id}`)
          this.setData({
            exams:this.data.exams.filter(item => item.id !== exam.id),
            points:this.data.points.filter(point => point.exam_id !== exam.id)
          })
          wx.showToast({title:'成绩已删除',icon:'success'})
          await this.load()
        } catch (error) {
          wx.showToast({title:error.message,icon:'none'})
        } finally {
          this.setData({deletingId:''})
        }
      },
      fail:() => this.setData({deletingId:''})
    })
  },
  goHome() { wx.redirectTo({ url: '/pages/home/index' }) },
  showProfile() { wx.redirectTo({ url: '/pages/profile/index' }) }
})
