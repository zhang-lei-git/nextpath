const { request } = require('./request')

function signedIn() {
  return getApp().isSignedIn()
}

async function startEntry() {
  if (!signedIn()) {
    getApp().openLogin('entry')
    return
  }
  try {
    const profile = await request({path:'/profile',retryRead:true})
    if (!signedIn()) return
    const path = profile.student_name && profile.junior_school && profile.grade
      ? '/pages/score-entry/index' : '/pages/profile/index?intent=entry'
    wx.navigateTo({url:path})
  } catch (error) {
    if (error.status !== 401) wx.showToast({title:'档案暂时无法读取，请重试',icon:'none'})
  }
}

module.exports = { signedIn, startEntry }
