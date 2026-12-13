Component({
  properties: { current: String },
  data: {
    items: [
      { key: 'home', label: '首页' },
      { key: 'scores', label: '成绩' },
      { key: 'profile', label: '我的' }
    ]
  },
  methods: {
    select(event) {
      const target = event.currentTarget.dataset.key
      if (target === this.data.current) return
      // 未登录点“我的”直接进入登录页，不再经过只有一个登录按钮的中间页。
      if (target === 'profile' && !getApp().isSignedIn()) { getApp().openLogin('profile'); return }
      wx.redirectTo({ url: '/pages/' + target + '/index' })
    }
  }
})
