const fs=require('fs'),vm=require('vm'),assert=require('assert/strict'),path=require('path');
const root=path.resolve(__dirname,'../../miniprogram');let route='',calls=[],p;
vm.runInNewContext(fs.readFileSync(path.join(root,'pages/score-entry/index.js'),'utf8'),{
 Page:value=>p=value,require:()=>({track(){},request:async args=>{calls.push(args);return{id:'saved-old-exam'}}}),
 wx:{showToast(){},removeStorageSync(){},redirectTo({url}){route=url}},setTimeout:fn=>fn(),getApp:()=>({globalData:{accessToken:''}})
});p.setData=function(values){for(const [k,v]of Object.entries(values)){let obj=this.data;const parts=k.split('.');for(const part of parts.slice(0,-1))obj=obj[part];obj[parts.at(-1)]=v}};
(async()=>{p.data.form={name:'补录一模',exam_date:'2027-03-01',total_score:'520',scores:{pe:'48'},score_includes_pe:true,comparison_mode:'standard'};p.data.examFullMark=640;
 p.data.peNeedsConfirmation=true;await p.submit();assert.equal(calls.length,0);
 p.confirmPe();await p.submit();assert.ok(route.includes('exam_id=saved-old-exam'));assert.equal(calls[0].data.physical_score,48);assert.equal(calls[0].data.total_score,520);
 p.data.examId='saved-old-exam';p.data.form.comparison_mode='special';p.data.specialFullMark='600';await p.submit();assert.equal(calls[1].method,'PUT');assert.equal(calls[1].data.total_full_mark,600);
 p.data.form={name:'模考-270301',exam_date:'2027-03-01',total_score:'520',scores:{pe:'48'},score_includes_pe:true,comparison_mode:'standard',grade_size:'680'};p.data.examFullMark=640;
 p.applyExtractedExam({name:'待确认成绩',exam_date:'2027-04-01',total_score:520,scores:{pe:60},physical_score:60},{pe_detected:false,exam_date_detected:false});
 assert.equal(p.data.form.scores.pe,'48');assert.equal(p.data.form.exam_date,'2027-03-01');assert.equal(p.data.showSubjects,true);
 p.applyExtractedExam({name:'二模',exam_date:'2027-04-02',total_score:320,total_full_mark:400,scores:{pe:0},physical_score:0},{pe_detected:true,exam_date_detected:true});
 assert.equal(p.data.form.scores.pe,'0');assert.equal(p.data.form.name,'二模-270402');assert.equal(p.data.specialPrompt,true);
 console.log(JSON.stringify({suite:'entry-confirmation-result',checks:13,passed:13}));})().catch(e=>{console.error(e);process.exitCode=1});
