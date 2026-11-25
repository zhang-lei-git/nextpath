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
      if (target !== this.data.current) wx.redirectTo({ url: '/pages/' + target + '/index' })
    }
  }
})
