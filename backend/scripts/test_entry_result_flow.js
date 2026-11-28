const fs = require('node:fs')
const vm = require('node:vm')
const assert = require('node:assert/strict')
const path = require('node:path')
const root = path.resolve(__dirname,'../../miniprogram')
let route = '', calls = [], p, choosePe
vm.runInNewContext(fs.readFileSync(path.join(root,'pages/score-entry/index.js'),'utf8'),{
  Page: value => p=value,
  require: () => ({track(){}, request: async args => {calls.push(args); return {id:'saved-old-exam'}}}),
  wx: {showToast(){},removeStorageSync(){},redirectTo({url}){route=url},showActionSheet(options){choosePe=options.success}},
  setTimeout: fn => fn(), getApp: () => ({globalData:{accessToken:''}})
})
p.setData = function(values) {
  for (const [key,value] of Object.entries(values)) {
    const parts = key.split('.')
    let cursor = this.data
    for (const name of parts.slice(0,-1)) cursor = cursor[name]
    cursor[parts.at(-1)] = value
  }
}
const subject = (key,value) => p.updateSubject({currentTarget:{dataset:{key}},detail:{value:String(value)}})
const field = (key,value) => p.updateField({currentTarget:{dataset:{key}},detail:{value:String(value)}})
const scores = {chinese:92, math:96, english:98.5, physics:59, politics:69, history:22}

;(async()=>{
  p.data.subjects = Object.entries({chinese:120,math:120,english:120,physics:80,politics:80,history:60,pe:60})
    .map(([key,fullMark])=>({key,name:key,fullMark}))
  p.data.examFullMark = 640
  p.data.form.exam_date = '2027-03-01'
  p.data.form.name = '模考-270301'
  p.data.form.class_rank = 27
  p.data.form.grade_rank = 120
  p.data.form.scores.pe = '48'
  p.applyExtractedExam({name:'初三适应性训练5',exam_date:'2026-05-19',total_score:436.5,
    scores,score_includes_pe:false,class_rank:34},{pe_detected:false,total_detected:true})
  assert.equal(p.data.form.name,'初三适应性训练5')
  assert.equal(p.data.form.class_rank,34)
  assert.equal(p.data.form.grade_rank,'')
  assert.equal(p.data.form.scores.pe,'60')
  assert.equal(p.data.inclusivePreview,'496.5')
  assert.equal(p.data.originalTotalDiffers,false)
  subject('math',98)
  assert.equal(p.data.form.total_score,'438.5')
  assert.equal(p.data.inclusivePreview,'498.5')
  assert.equal(p.data.originalTotalDiffers,true)
  subject('pe',54)
  assert.equal(p.data.form.total_score,'438.5')
  assert.equal(p.data.inclusivePreview,'492.5')
  await p.submit()
  assert.ok(route.includes('exam_id=saved-old-exam'))
  assert.equal(calls[0].data.total_score,438.5)
  assert.equal(calls[0].data.physical_score,54)
  assert.equal(calls[0].data.score_includes_pe,false)

  p.applyExtractedExam({name:'第二次模拟考试',exam_date:'2026-05-21',total_score:436.5,
    scores:{...scores,pe:0},score_includes_pe:true,grade_rank:116},{pe_detected:true,total_detected:true})
  assert.equal(p.data.form.class_rank,'')
  assert.equal(p.data.form.grade_rank,116)
  assert.equal(p.data.form.scores.pe,'0')
  assert.equal(p.data.form.score_includes_pe,true)
  assert.equal(p.data.inclusivePreview,'436.5')
  subject('pe',56)
  assert.equal(p.data.form.total_score,'492.5')
  assert.equal(p.data.inclusivePreview,'492.5')
  p.correctPeMode()
  choosePe({tapIndex:1})
  assert.equal(p.data.form.total_score,'436.5')
  assert.equal(p.data.inclusivePreview,'492.5')

  p.applyExtractedExam({name:'二模',exam_date:'2027-03-02',total_score:320,total_full_mark:400,
    scores:{math:98,pe:0},physical_score:0,score_includes_pe:true},{pe_detected:true,exam_date_detected:true,total_detected:true})
  assert.equal(p.data.form.scores.chinese,undefined)
  assert.equal(p.data.form.grade_rank,'')
  assert.equal(p.data.form.name,'二模')
  assert.equal(p.data.specialPrompt,true)
  p.confirmSpecial()
  p.data.examId='saved-old-exam'
  await p.submit()
  assert.equal(calls[1].method,'PUT')
  assert.equal(calls[1].data.total_full_mark,400)

  p.data.form = {...p.data.form, comparison_mode:'standard',scores:{pe:'60'},total_score:'420'}
  p.data.originalTotal = null
  p.refreshPreview()
  for (const [key,value] of Object.entries(scores)) subject(key,value)
  assert.equal(p.data.form.total_score,'496.5')
  field('total_score','510')
  assert.equal(p.data.form.total_score,'496.5')
  subject('english','')
  assert.equal(p.data.form.total_score,'420')
  subject('english','100.25')
  assert.equal(p.data.form.total_score,'498.25')
  console.log('Score entry: OCR, automatic totals, PE zero and correction, image replacement, manual entry and save passed')
})().catch(error=>{console.error(error);process.exitCode=1})
