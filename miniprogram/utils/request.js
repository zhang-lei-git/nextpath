const { API_BASE_URL } = require('./config')

function isPublicSchoolRequest(path, method) {
  return method === 'GET' && (
    ['/data/consumer/school-options', '/data/consumer/school-directory', '/data/consumer/school-search'].includes(path)
    || /^\/data\/consumer\/schools\/[^/?]+$/.test(path)
  )
}

async function request({ path, method = 'GET', data, retryRead = false }) {
  const app = getApp()
  const publicRead = isPublicSchoolRequest(path, method)
  if (!publicRead) await app.whenIdentityReady()
  const token = publicRead ? '' : app.globalData.accessToken
  const send = () => sendRequest(app, { path, method, data, publicRead, token })
  try {
    return await send()
  } catch (error) {
    if (!retryRead || method !== 'GET' || !error.retryable) throw error
    await new Promise(resolve => setTimeout(resolve, 500))
    if (!publicRead && app.globalData.accessToken !== token) throw new Error('登录状态已变化')
    return send()
  }
}

function sendRequest(app, { path, method, data, publicRead, token }) {
  return new Promise((resolve, reject) => {
    const authorization = token ? `Bearer ${token}` : ''
    wx.request({
      url: `${API_BASE_URL}${path}`,
      method,
      timeout: 15000,
      data,
      header: {
        'content-type': 'application/json',
        ...(authorization ? { Authorization: authorization } : {}),
      },
      success(response) {
        if (!publicRead && app.globalData.accessToken !== token) { reject(new Error('登录状态已变化')); return }
        if (response.statusCode >= 200 && response.statusCode < 300) {
          resolve(response.data)
        } else {
          if (response.statusCode === 401 && !publicRead) app.leavePersonalService()
          const detail = response.data?.detail
          const error = new Error(typeof detail === 'string' ? detail : '服务暂时不可用')
          error.status = response.statusCode
          error.retryable = [502, 503, 504].includes(response.statusCode)
          reject(error)
        }
      },
      fail() {
        const error = new Error('网络连接失败，请稍后重试')
        error.retryable = true
        reject(error)
      }
    })
  })
}

function uploadScoreImage(filePath) {
  const app = getApp()
  return new Promise((resolve, reject) => {
    app.whenIdentityReady().then(() => {
      const token = app.globalData.accessToken
      const authorization = token ? `Bearer ${token}` : ''
      let settled = false
      let uploadTask = null
      const finish = (callback, value) => {
        if (settled) return
        settled = true
        clearTimeout(timeout)
        callback(value)
      }
      const timeout = setTimeout(() => {
        finish(reject, new Error('图片识别等待时间较长，请稍后重试或改用手动录入'))
        if (uploadTask && typeof uploadTask.abort === 'function') uploadTask.abort()
      }, 45000)
      uploadTask = wx.uploadFile({
        url: `${API_BASE_URL}/score-imports`,
        filePath,
        name: 'image',
        header: {
          ...(authorization ? { Authorization: authorization } : {}),
        },
        success(response) {
          if (app.globalData.accessToken !== token) { finish(reject, new Error('登录状态已变化')); return }
          if (response.statusCode === 401) app.leavePersonalService()
          let body = {}
          try { body = JSON.parse(response.data || '{}') } catch (_) { body = {} }
          if (response.statusCode >= 200 && response.statusCode < 300) finish(resolve, body)
          else finish(reject, new Error(body.detail || '上传失败，请稍后重试'))
        },
        fail(error) { finish(reject, new Error(error && error.errMsg ? '图片上传失败，请检查网络' : '图片上传失败，请稍后重试')) }
      })
    }).catch(reject)
  })
}

function track(event) { if (!getApp().isSignedIn()) return; request({path:'/exams/events',method:'POST',data:{event}}).catch(()=>{}) }
module.exports = { request, uploadScoreImage, track }
