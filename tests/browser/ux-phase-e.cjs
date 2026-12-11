// UX Phase E display regression checks; no browser, network, or recording operations.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const manage = fs.readFileSync('arms/web/manage.js', 'utf8');
const library = fs.readFileSync('arms/web/manage-library.js', 'utf8');
const css = fs.readFileSync('arms/web/manage.css', 'utf8');
const escape = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[ch]);

// --- 1: a merge shows progress at once, blocks a second click, and is reflected without a reload
function control() {
  const classes = new Set(), attrs = {};
  return {disabled:false, innerHTML:'この組を統合', classList:{add:c=>classes.add(c), remove:c=>classes.delete(c), has:c=>classes.has(c)},
    setAttribute:(k,v)=>{attrs[k]=v}, removeAttribute:k=>{delete attrs[k]}, attrs};
}
function harness() {
  const log = {notes:[], api:[], loads:0, renders:0};
  let release, fail = false;
  const sandbox = vm.createContext({escape, content:{setAttribute(){}, removeAttribute(){}}, window:{confirm:()=>true},
    state:{revision:3, duplicate_candidates:[
      {source:{id:'epg:a',title:'作品A'}, target:{id:'syoboi:1',title:'作品A'}, exact:true, recommended:true},
      {source:{id:'epg:a',title:'作品A'}, target:{id:'syoboi:9',title:'作品A 2期'}},
      {source:{id:'epg:b',title:'作品B'}, target:{id:'syoboi:2',title:'作品B'}}], merge_history:[]},
    notify:(text, error = false, busy = false) => log.notes.push({text, error, busy}),
    api:payload => { log.api.push(payload); return new Promise((resolve, reject) => { release = () => fail ? reject(new Error('失敗')) : resolve({revision:4}); }); },
    load:async () => { log.loads += 1; }, render:() => { log.renders += 1; }});
  vm.runInContext(manage.slice(manage.indexOf('async function mergeWork('), manage.indexOf("tabs.addEventListener('click'")), sandbox);
  return {sandbox, log, release:() => release(), setFail:value => { fail = value; }};
}
(async () => {
  const h = harness();
  const button = control();
  h.sandbox.button = button;
  vm.runInContext('activeControl = button', h.sandbox);
  const merging = vm.runInContext(`mergeWork('epg:a','syoboi:1',true)`, h.sandbox);
  // Before the API answers: spinner, disabled control, a status line marked busy.
  assert.equal(button.disabled, true);
  assert(button.innerHTML.includes('統合しています…') && button.innerHTML.includes('spinner'));
  assert.equal(button.attrs['aria-busy'], 'true');
  assert.deepEqual(h.log.notes.at(-1), {text:'統合しています…', error:false, busy:true});
  assert.equal(h.log.api.length, 1);
  // A second click while running is ignored instead of sending a stale command.
  await vm.runInContext(`mergeWork('epg:b','syoboi:2',true)`, h.sandbox);
  assert.equal(h.log.api.length, 1);
  assert(h.log.notes.at(-1).text.includes('処理しています'));
  h.release();
  await merging;
  const after = h.sandbox.state;
  assert.equal(after.revision, 4);
  // Candidates involving the merged work disappear at once; others stay.
  assert.deepEqual(after.duplicate_candidates.map(row => row.source.id), ['epg:b']);
  assert.equal(after.merge_history.at(-1).source, 'epg:a');
  assert.equal(after.merge_history.at(-1).active, true);
  assert.equal(h.log.notes.at(-1).busy, false);
  assert(h.log.notes.at(-1).text.includes('統合しました') && h.log.notes.at(-1).text.includes('残り1組'));
  assert(!h.log.notes.some(note => note.text === '操作を受け付けました。'));
  assert.equal(h.log.renders, 1);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(h.log.loads, 1);
  assert.equal(button.disabled, false);
  assert.equal(button.innerHTML, 'この組を統合');

  // A failure restores the control, reports the error, and allows another attempt.
  const f = harness();
  const retry = control();
  f.sandbox.retry = retry;
  vm.runInContext('activeControl = retry', f.sandbox);
  f.setFail(true);
  const failing = vm.runInContext(`mergeWork('epg:a','syoboi:1',true)`, f.sandbox).catch(error => error);
  assert.equal(retry.disabled, true);
  f.release();
  const error = await failing;
  assert(error instanceof Error);
  assert.equal(retry.disabled, false);
  assert.equal(retry.innerHTML, 'この組を統合');
  assert.equal(f.sandbox.state.duplicate_candidates.length, 3);
  f.setFail(false);
  const again = vm.runInContext(`mergeWork('epg:a','syoboi:1',true)`, f.sandbox);
  assert.equal(f.log.api.length, 2);
  f.release();
  await again;

  // Operations other than merge keep the busy state until the reload ends, then say what happened.
  const u = harness();
  const undo = control();
  u.sandbox.undo = undo;
  vm.runInContext('activeControl = undo', u.sandbox);
  const unmerging = vm.runInContext(`send('unmerge',{work:'epg:a'})`, u.sandbox);
  assert(undo.innerHTML.includes('統合を取り消しています…'));
  u.release();
  await unmerging;
  assert.equal(u.log.loads, 1);
  assert.equal(u.log.notes.at(-1).text, '統合を取り消しました。');
  console.log('UX Phase E progress regression checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });

// --- 2: recording rows stay compact; evidence sits behind a disclosure; the list cannot squash rows
const rows = vm.createContext({escape, status:v=>v, when:v=>v, episodeName:v=>v, reasonText:v=>'根拠:'+v, preferenceNames:{priority:'優先'}, holdReasons:{}});
vm.runInContext(manage.slice(manage.indexOf('// A list row shows only'), manage.indexOf('// A recording only counts as verified')), rows);
const row = {name:'作品 #3', channel:'局A', start_at:'12/12', decision:'candidate', identity:{title:'作品', episode:'3'},
  evidence:['animation_text','episode_label'], preference:{value:'priority', reason:'work_preference'}, program_id:5};
const label = vm.runInContext(`rowLabel(${JSON.stringify(row)})`, rows);
const detail = vm.runInContext(`rowDetail(${JSON.stringify(row)})`, rows);
assert(label.includes('作品 #3') && label.includes('局A') && label.includes('candidate'));
assert(!label.includes('識別') && !label.includes('根拠') && !label.includes('録画方針'));
assert(detail.startsWith('<details') && detail.includes('<summary>判定の根拠</summary>'));
assert(detail.includes('識別 作品 · 第3話') && detail.includes('根拠:animation_text') && detail.includes('録画方針 優先'));
assert(!/undefined|null|NaN/.test(label + detail));
assert(!manage.includes('<label class="manage-row"'), 'rows must not be labels: .manage-panel label overrides their flex layout');
assert(/\.manage-list\{grid-auto-rows:max-content\}/.test(css));
assert(/\.manage-shell \.manage-row\{display:flex/.test(css));
assert(/#manage-message\[data-busy=true\]::before/.test(css) && /\.spinner/.test(css));
assert(/#manage-message:not\(:empty\)\{position:sticky/.test(css));

// --- 3: the library explains itself and keeps block names out of the work list
const lib = vm.createContext({Intl, Date, state:null, escape, when:v=>v || '未確認', policyNames:{favorite:'お気に入り'}});
vm.runInContext(library.replace('return {mount,open};', 'return {mount,open,works,visibleWorks,view};'), lib);
const run = expression => vm.runInContext(expression, lib);
assert(library.includes('作品は、検知した番組の台帳です。') && library.includes('録画方針') && library.includes('枠名・総称'));
lib.state = {catalog:{works:{'epg:frame':{title:'10月スタート  アニメ'}, 'syoboi:1':{title:'星降る港'}}, observations:{}}, aliases:{}, works:{},
  frame_works:['epg:frame'], broadcasts:[], bookings:[], library_history:[], library_episodes:[], season:[]};
assert.deepEqual(JSON.parse(run(`JSON.stringify(workLibrary.visibleWorks().map(w => w.id))`)), ['syoboi:1']);
run(`workLibrary.view.filter = 'frame'`);
assert.deepEqual(JSON.parse(run(`JSON.stringify(workLibrary.visibleWorks().map(w => w.id))`)), ['epg:frame']);
assert(run(`workLibrary.works().get('epg:frame').frame`) === true && run(`workLibrary.works().get('syoboi:1').frame`) === false);
console.log('UX Phase E display regression checks passed');
