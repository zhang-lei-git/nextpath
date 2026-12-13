const fs = require('node:fs')
const vm = require('node:vm')
const assert = require('node:assert/strict')
const path = require('node:path')
const root = path.resolve(__dirname,'../../miniprogram')
let route = '', calls = [], p
const scheme = {total_full_mark:640,counted_subjects:{chinese:120,math:120,english:120,physics:80,politics:80,history:60,pe:60}}
vm.runInNewContext(fs.readFileSync(path.join(root,'pages/score-entry/index.js'),'utf8'),{
  Page: value => p=value,
  require: (name) => String(name).endsWith('/share') ? require(require('path').resolve(__dirname,'../../miniprogram/utils/share.js')) :  ({track(){}, request: async args => {
    if (args.path === '/profile/scoring-scheme') return scheme
    calls.push(args)
    return {id:'saved-old-exam'}
  }}),
  wx: {showToast(){},removeStorageSync(){},redirectTo({url}){route=url}},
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
  await p.loadScoringScheme()
  assert.equal(Array.from(p.data.subjects, ({name}) => name).join('、'), '语文、数学、英语、物理、道法、历史、体育')
  assert.equal(p.data.examFullMark,640)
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
  assert.equal(p.data.cultureReview,'')
  subject('math',98)
  assert.equal(p.data.form.culture_total,'438.5')
  assert.equal(p.data.inclusivePreview,'498.5')
  assert.equal(p.data.cultureReview,'')
  subject('pe',54)
  assert.equal(p.data.form.culture_total,'438.5')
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
  assert.equal(p.data.form.culture_total,'436.5')
  assert.equal(p.data.inclusivePreview,'436.5')
  subject('pe',56)
  assert.equal(p.data.form.culture_total,'436.5')
  assert.equal(p.data.inclusivePreview,'492.5')

  p.applyExtractedExam({name:'一模',total_score:560,
    scores:{math:98,pe:56},score_includes_pe:true},{pe_detected:true,total_detected:true})
  assert.equal(p.data.form.culture_total,'504')
  assert.equal(p.data.inclusivePreview,'560')
  subject('pe',0)
  assert.equal(p.data.form.culture_total,'504')
  assert.equal(p.data.inclusivePreview,'504')

  p.applyExtractedExam({name:'一模',total_score:560,
    scores:{math:98,pe:60},score_includes_pe:true},{pe_detected:false,total_detected:true})
  assert.equal(p.data.form.culture_total,'')
  assert.match(p.data.cultureReview,/原图总分为 560 分/)
  await p.submit()
  assert.equal(calls.length,1)
  field('culture_total','510')
  assert.equal(p.data.inclusivePreview,'570')
  assert.equal(p.data.cultureReview,'')

  p.applyExtractedExam({name:'一模',total_score:520,
    scores:{...scores,pe:56},score_includes_pe:true},{pe_detected:true,total_detected:true})
  assert.equal(p.data.form.culture_total,'436.5')
  assert.match(p.data.cultureReview,/464 分.*436.5 分/)

  p.restoreDraft({form:{name:'旧记录',exam_date:'2026-05-18',total_score:'550.5',
    score_includes_pe:true,physical_score:59,scores:{math:115}}})
  p.refreshPreview()
  assert.equal(p.data.form.culture_total,'491.5')
  assert.equal(p.data.form.scores.pe,'59')
  assert.equal(p.data.inclusivePreview,'550.5')
  p.restoreDraft({form:{name:'新草稿',exam_date:'2026-05-18',culture_total:'491.5',
    scores:{math:115,pe:'0'}}})
  p.refreshPreview()
  assert.equal(p.data.inclusivePreview,'491.5')

  p.applyExtractedExam({name:'二模',exam_date:'2027-03-02',total_score:320,total_full_mark:400,
    scores:{math:98,pe:0},physical_score:0,score_includes_pe:true},{pe_detected:true,exam_date_detected:true,total_detected:true})
  assert.equal(p.data.form.scores.chinese,undefined)
  assert.equal(p.data.form.grade_rank,'')
  assert.equal(p.data.form.name,'二模')
  assert.equal(p.data.specialPrompt,true)
  p.confirmSpecial()
  p.data.examId='saved-old-exam'
  p.saved = false // Reuse the test instance as a fresh edit page after navigation.
  await p.submit()
  assert.equal(calls[1].method,'PUT')
  assert.equal(calls[1].data.total_full_mark,400)

  p.data.form = {...p.data.form, comparison_mode:'standard',scores:{pe:'60'},culture_total:'420'}
  p.refreshPreview()
  for (const [key,value] of Object.entries(scores)) subject(key,value)
  assert.equal(p.data.form.culture_total,'436.5')
  field('culture_total','510')
  assert.equal(p.data.form.culture_total,'436.5')
  subject('english','')
  assert.equal(p.data.form.culture_total,'420')
  subject('english','100.25')
  assert.equal(p.data.form.culture_total,'438.25')
  assert.equal(p.data.inclusivePreview,'498.25')
  console.log('Score entry: OCR, automatic totals, PE zero and correction, image replacement, manual entry and save passed')
})().catch(error=>{console.error(error);process.exitCode=1})
