const { request } = require('../../utils/request')
const { admissionRegion } = require('../../utils/navigation')
Page({
  data: { rank:'', rankLow:null, rankHigh:null, query:'', band:'nearby', region:'西安', year:2027, schools:[], loading:false, failed:false, filtersOpen:false, message:'' },
  onLoad(options) { this.setData({rank:options.rank || '', rankLow:Number(options.rank_low)||null, rankHigh:Number(options.rank_high)||null, region:admissionRegion(options.region), year:Number(options.year)||2027}); return this.search() },
  toggleFilters() { this.setData({filtersOpen:!this.data.filtersOpen}) },
  input(event) { const field=event.currentTarget.dataset.field; this.setData({[field]:event.detail.value,...(field === 'rank' ? {rankLow:null,rankHigh:null} : {})}) },
  changeBand(event) { this.setData({band:event.detail.value ? 'all':'nearby'}); this.search() },
  async search() {
    // A newer filter supersedes an in-flight query; stale responses cannot win.
    if (this.data.rank && (!Number.isInteger(Number(this.data.rank)) || Number(this.data.rank)<1)) { wx.showToast({title:'请输入正确的全区排名',icon:'none'}); return }
    const requestId = (this.requestId || 0) + 1
    this.requestId = requestId
    this.setData({loading:true, failed:false, message:''})
    try {
      const data={region:this.data.region, reference_year:this.data.year, query:this.data.query, band:this.data.band}
      if (this.data.rank) data.rank=Number(this.data.rank)
      if (this.data.rankLow && this.data.rankHigh) { data.rank_low=this.data.rankLow; data.rank_high=this.data.rankHigh }
      const result=await request({path:'/data/consumer/school-options',data})
      if (requestId !== this.requestId) return
      this.setData({schools:result.schools||[],message:result.message||''})
    } catch (_) { if (requestId === this.requestId) this.setData({schools:[],failed:true,message:'暂时没有加载成功，请重试'}) }
    finally { if (requestId === this.requestId) this.setData({loading:false}) }
  },
  open(event) { wx.navigateTo({url:`/pages/school-detail/index?name=${encodeURIComponent(event.currentTarget.dataset.name)}&region=${encodeURIComponent(this.data.region)}&year=${this.data.year}`}) }
})
