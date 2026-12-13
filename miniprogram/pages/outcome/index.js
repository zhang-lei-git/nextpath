const { withShare } = require('../../utils/share')
const { request } = require('../../utils/request')

function optionalNumber(value) {
  return value === '' ? null : Number(value)
}

Page(withShare({
  data: {loading:true, busy:false, error:'', result:null, options:[], examIndex:-1, score:'', rank:'', count:'', agreed:false},
  async onLoad() {
    if (!getApp().isSignedIn()) { wx.reLaunch({url:'/pages/home/index'}); return }
    try {
      const result = await request({path:'/profile/outcome'})
      const prior = result.submission?.cohort_year === result.cohort_year ? result.submission : null
      this.setData({result, options:result.exams.map(exam => `${exam.stage} · ${exam.date} · ${exam.total_score} 分`),
        examIndex:result.exams.findIndex(exam => exam.id === prior?.exam_id), score:String(prior?.final_total_score ?? ''),
        rank:String(prior?.final_city_rank ?? ''), count:String(prior?.final_candidate_count ?? '')})
    } catch (error) { this.setData({error:error.message}) }
    finally { this.setData({loading:false}) }
  },
  examChange(event) { this.setData({examIndex:Number(event.detail.value), error:''}) },
  input(event) { this.setData({[event.currentTarget.dataset.key]:event.detail.value.trim(),error:''}) },
  consentChange(event) { this.setData({agreed:event.detail.value.includes('agree'),error:''}) },
  async submit() {
    const {result, examIndex, score, rank, count, agreed, busy} = this.data
    if (busy) return
    if (examIndex < 0) return this.setData({error:'请选择一场模考。'})
    const total = optionalNumber(score)
    if (total === null || !Number.isFinite(total) || total < 0 || total > result.final_full_mark) {
      return this.setData({error:`请输入 0 到 ${result.final_full_mark} 分之间的中考总分。`})
    }
    const cityRank = optionalNumber(rank), candidateCount = optionalNumber(count)
    if ([cityRank,candidateCount].some(value => value !== null && (!Number.isInteger(value) || value < 1 || value > 1000000)) ||
        (candidateCount !== null && (cityRank === null || cityRank > candidateCount))) {
      return this.setData({error:'请核对城六区排名和参考人数，不知道可以留空。'})
    }
    if (!agreed) return this.setData({error:'请确认是否同意分享这条配对记录。'})
    this.setData({busy:true,error:''})
    try {
      const response = await request({path:'/profile/outcome',method:'PUT',data:{exam_id:result.exams[examIndex].id,
        final_total_score:total,final_city_rank:cityRank,final_candidate_count:candidateCount,consent:true}})
      this.setData({'result.submission':response.submission,agreed:false})
      wx.showToast({title:response.submission.status === 'pending_review' ? '已提交核验' : '回填已保存',icon:'success'})
    } catch (error) { this.setData({error:error.message}) }
    finally { this.setData({busy:false}) }
  },
  revoke() {
    if (this.data.busy) return
    wx.showModal({title:'撤回回填',content:'撤回后会删除已分享的配对。孩子原来的成绩和报告会保留。',
      confirmText:'撤回',confirmColor:'#B42318',success:async ({confirm}) => {
        if (!confirm || this.data.busy) return
        this.setData({busy:true,error:''})
        try {
          await request({path:'/profile/outcome',method:'DELETE'})
          this.setData({'result.submission':null,examIndex:-1,score:'',rank:'',count:'',agreed:false})
          wx.showToast({title:'已撤回',icon:'success'})
        } catch (error) { this.setData({error:error.message}) }
        finally { this.setData({busy:false}) }
      }})
  },
  goBack() { wx.navigateBack() }
}))
