const { withShare } = require('../../utils/share')
const { request } = require('../../utils/request')

Page(withShare({
  data: { agreed:false, loggingIn:false, error:'', entry:false },
  onLoad(options = {}) {
    if (!['entry','home','profile'].includes(options.intent)) { wx.reLaunch({url:'/pages/home/index'}); return }
    this.intent = options.intent
    this.setData({entry:options.intent === 'entry'})
  },
  agree(event) { this.setData({agreed:event.detail.value.includes('agree'),error:''}) },
  showPrivacy() { wx.navigateTo({url:'/pages/privacy/index'}) },
  cancel() {
    this.cancelled = true
    if (this.data.loggingIn) getApp().clearIdentity()
    wx.reLaunch({url:'/pages/home/index'})
  },
  onUnload() { this.cancelled = true },
  async login() {
    if (this.data.loggingIn) return
    if (!this.data.agreed) { this.setData({error:'请先阅读隐私说明并确认监护人授权'}); return }
    this.setData({loggingIn:true,error:''})
    try {
      await getApp().login()
      if (this.cancelled) { getApp().clearIdentity(); return }
      // 登录成功后默认直达首页，不留在“我的”页面；仅当明确点击“录入成绩”进入时按建档状态跳转。
      let url = '/pages/home/index'
      if (this.data.entry) {
        const profile = await request({path:'/profile',retryRead:true})
        if (this.cancelled) return
        url = profile.student_name && profile.junior_school && profile.grade
          ? '/pages/score-entry/index' : '/pages/profile/index?intent=entry'
      }
      if (this.data.entry && getCurrentPages().length > 1) wx.redirectTo({url})
      else wx.reLaunch({url})
    } catch (error) {
      if (!this.cancelled) this.setData({error:error.message})
    } finally {
      if (!this.cancelled) this.setData({loggingIn:false})
    }
  }
}))
