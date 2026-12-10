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
for(const part of ['重複作品の候補 (1)','推奨：しょぼいカレンダー','観測 12話','収録 3話','統合を取り消す','逆方向に統合','この組を統合','data-form="merge"','data-form="unmerge"','&lt;script&gt;']) assert(html.includes(part),part);
assert(!html.includes('<script>'));
assert.equal(run('workLibrary.works().size'),1);
assert(run(`workLibrary.works().get('syoboi:1').aliases.includes('旧作品名')`));
context.state={...context.state,merge_history:[{...context.state.merge_history[0],active:false}],duplicate_candidates:[]};
const undone=run('workLibrary.duplicates()');
assert(undone.includes('取り消し済み') && !undone.includes('data-form="unmerge"'));
console.log('Duplicate merge renderer regression checks passed');
