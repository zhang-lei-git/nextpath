const { withShare } = require('../../utils/share')
Page(withShare({
  continue() {
    if (getCurrentPages().length > 1) wx.navigateBack()
    else wx.reLaunch({url:'/pages/home/index'})
  }
}))
