// Pure renderer checks: no browser, network, or recording operations.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const context = vm.createContext({Intl, Date, state:null,
  escape:value=>String(value ?? '').replace(/[&<>"']/g, ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[ch]),
  when:value=>value || '未確認', policyNames:{favorite:'お気に入り',exclude:'除外'},
});
const source=fs.readFileSync('arms/web/manage-library.js','utf8').replace('return {mount,open};','return {mount,open,duplicates,works};');
vm.runInContext(source,context);
const run = expr=>vm.runInContext(expr,context);
context.state={catalog:{works:{'syoboi:1':{title:'星降る港'}},observations:{}},aliases:{'epg:a':'syoboi:1'},
 original_titles:{'epg:a':'旧作品名'},works:{}, duplicate_candidates:[{
 source:{id:'epg:<source>',title:'<script>alert(1)</script>',episodes:12,collected:3,latest:null},
 target:{id:'syoboi:1',title:'星降る港',episodes:12,collected:4,policy:'favorite',scope:'all'},
 recommended:true,reason:'同名'}],merge_history:[{source:'epg:a',target:'syoboi:1',source_title:'旧作品名',target_title:'星降る港',at:'2026-12-11',active:true}]};
const html=run('workLibrary.duplicates()');
for(const part of ['重複作品の候補 (1)','推奨：しょぼいカレンダー','観測 12話','収録 3話','統合を取り消す','統合先と統合元を入れ替える','残る作品（統合先）','安定した作品ID','この組を統合','data-form="merge"','data-form="unmerge"','&lt;script&gt;']) assert(html.includes(part),part);
assert(!html.includes('<script>'));
assert.equal(run('workLibrary.works().size'),1);
assert(run(`workLibrary.works().get('syoboi:1').aliases.includes('旧作品名')`));
context.state={...context.state,merge_history:[{...context.state.merge_history[0],active:false}],duplicate_candidates:[]};
const undone=run('workLibrary.duplicates()');
assert(undone.includes('取り消し済み') && !undone.includes('data-form="unmerge"'));
console.log('Duplicate merge renderer regression checks passed');


// Exercise the actual submission path: cancelling the dialog must prevent the command API call.
const manage = fs.readFileSync('arms/web/manage.js','utf8');
const submissions = [], prompts = [];
const actions = vm.createContext({state:{revision:1,duplicate_candidates:[]},
  api:async(path,payload)=>{submissions.push(payload);}, load:async()=>{}, notify:()=>{}, render:()=>{},
  content:{setAttribute(){},removeAttribute(){}}, escape:value=>String(value ?? ''),
  window:{confirm:question=>{prompts.push(question);return false;}}});
vm.runInContext(manage.slice(manage.indexOf('async function mergeWork('),manage.indexOf("tabs.addEventListener('click'")),actions);
(async()=>{
  for (const [work,target,exact,recommended] of [
    ['syoboi:1','syoboi:2',true,false],
    ['syoboi:1','syoboi:2',false,false],
    ['epg:a','syoboi:2',false,false],
    ['syoboi:1','epg:a',true,false],
    ['epg:a','epg:b',true,false],
    // Even a malformed/stale recommendation must not bypass the source and exact-match checks.
    ['syoboi:1','syoboi:2',true,true],
    ['epg:a','syoboi:2',false,true],
  ]) {
    actions.state.duplicate_candidates=[{source:{id:work},target:{id:target},exact,recommended}];
    const count=prompts.length;
    await vm.runInContext(`mergeWork(${JSON.stringify(work)},${JSON.stringify(target)},true)`,actions);
    assert.equal(prompts.length,count+1);
    assert(prompts.at(-1).includes('続編・別クール'));
    assert.equal(submissions.length,0);
  }
  actions.state.duplicate_candidates=[];
  await vm.runInContext(`mergeWork('epg:missing','syoboi:2',true)`,actions);
  assert.equal(submissions.length,0);
  actions.window.confirm=()=>true;
  await vm.runInContext(`mergeWork('syoboi:1','syoboi:2',true)`,actions);
  assert.equal(submissions.length,1);
  actions.state.duplicate_candidates=[{source:{id:'epg:a'},target:{id:'syoboi:2'},exact:true,recommended:true}];
  actions.window.confirm=()=>{throw new Error('Exact EPG to syoboi should remain one click');};
  await vm.runInContext(`mergeWork('epg:a','syoboi:2',true)`,actions);
  assert.equal(submissions.length,2);
  context.state={...context.state,duplicate_candidates:[{source:{id:'syoboi:1',title:'長い作品タイトル',episodes:1,collected:0},target:{id:'syoboi:2',title:'長い作品タイトル 2期',episodes:1,collected:0},recommended:false,exact:false,reason:'類似名'}]};
  assert(!run('workLibrary.duplicates()').includes('推奨：しょぼいカレンダー'));
  console.log('Duplicate merge confirmation regression checks passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
