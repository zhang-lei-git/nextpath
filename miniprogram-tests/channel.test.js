// 运行：node --test miniprogram-tests/*.test.js
// 渠道码生命周期：以最近一次分享入口为准（DES-SHARE-017 第 4 节）。
const test = require('node:test')
const assert = require('node:assert')
const path = require('node:path')

const appFile = path.resolve(__dirname, '../miniprogram/app.js')
const { shareMessage, shareTimeline } = require('../miniprogram/utils/share')

function launch(options) {
  let app
  global.App = value => { app = value }
  global.wx = { getStorageSync: () => '' }
  delete require.cache[appFile]
  require(appFile)
  app.globalData = { ...app.globalData }
  global.getApp = () => app
  app.onLaunch(options)
  app.onShow(options)
  return app
}

function channelOf(result) {
  const query = result.path ? result.path.split('?')[1] : result.query
  return new URLSearchParams(query).get('ch')
}

test.afterEach(() => { delete global.App; delete global.wx; delete global.getApp })

test('冷启动：从带 ch 的分享链接进入，转发沿用该渠道', () => {
  launch({ query: { example: '1', ch: 'xhs', from: 'share' } })
  assert.strictEqual(channelOf(shareMessage({})), 'xhs')
  assert.strictEqual(channelOf(shareTimeline({})), 'xhs')
})

test('冷启动：没有分享参数时不带渠道', () => {
  launch({ query: {} })
  assert.strictEqual(channelOf(shareMessage({})), null)
})

test('热启动：被另一个渠道的分享链接唤醒后，新旧页面都转发新渠道', () => {
  const app = launch({ query: { example: '1', ch: 'xhs', from: 'share' } })
  const oldPageOptions = { example: '1', ch: 'xhs', from: 'share' }
  app.onShow({ query: { example: '1', ch: 'group', from: 'share' } })
  assert.strictEqual(channelOf(shareMessage(oldPageOptions)), 'group')
  assert.strictEqual(channelOf(shareMessage({ example: '1', ch: 'group' })), 'group')
  assert.strictEqual(channelOf(shareTimeline(oldPageOptions)), 'group')
})

test('普通回到前台：没有 ch 和 from，渠道保持不变', () => {
  const app = launch({ query: { ch: 'mp', from: 'timeline' } })
  app.onShow({ query: {} })
  app.onShow({})
  assert.strictEqual(channelOf(shareMessage({})), 'mp')
})

test('无渠道的新分享入口：清空旧渠道，不再沿用', () => {
  const app = launch({ query: { ch: 'group', from: 'share' } })
  app.onShow({ query: { example: '1', from: 'share' } })
  assert.strictEqual(channelOf(shareMessage({})), null)
})

test('非法渠道码的入口按无渠道处理', () => {
  const app = launch({ query: { ch: 'xhs', from: 'share' } })
  app.onShow({ query: { ch: 'Bad Value!', from: 'share' } })
  assert.strictEqual(channelOf(shareMessage({})), null)
})
