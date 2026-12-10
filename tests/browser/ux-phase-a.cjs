// Display-only regression checks; no browser, network, or recording operations.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const vocab = fs.readFileSync('arms/web/vocab.js', 'utf8');
const source = vocab + fs.readFileSync('arms/web/app.js', 'utf8').split('const systemTheme=')[0];
const context = vm.createContext({document:{querySelector:()=>({})}, Intl});
vm.runInContext(source, context);
const run = expression => vm.runInContext(expression, context);
for (const value of ['undefined', 'null', 'NaN']) assert.equal(run(`text(${value})`), '未確認');
const unknown = run(`channel({name:'未観測局',reception:'unknown'})`);
assert(!/undefined|null|NaN/.test(unknown));
assert(unknown.includes('未確認 / 未確認'));
// Real inventory/admin payload shapes: subscription remains three-valued.
const cases = [
  [{type:'GR',subscription:'unknown',observed_free:0,observed_paid:0}, '無料'],
  [{type:'GR',subscription:'unknown'}, '無料'],
  [{type:'BS',subscription:'unknown',observed_free:3,observed_paid:0}, '無料'],
  [{type:'CS',subscription:'unknown',observed_free:1}, '無料'],
  [{type:'BS',subscription:'unknown',observed_free:3,observed_paid:2}, '未確認'],
  [{type:'BS',subscription:'unknown',observed_free:0,observed_paid:0}, '未確認'],
  [{type:'BS',subscription:'unknown'}, '未確認'],
  [{type:'GR',subscription:'unsubscribed',observed_free:3,observed_paid:0}, '契約なし'],
  [{type:'BS',subscription:'subscribed',observed_free:3,observed_paid:0}, '契約あり'],
  [{type:'GR',subscription:'unknown',policy:{subscription:'unsubscribed'}}, '契約なし'],
];
const manageSource = fs.readFileSync('arms/web/manage.js', 'utf8');
const manageContext = vm.createContext({});
vm.runInContext(manageSource.match(/function subscriptionLabel\(row\) \{[\s\S]*?\n\}/)[0], manageContext);
for (const [row, expected] of cases) {
  const json = JSON.stringify(row);
  assert(run(`channel(${json})`).includes(`<dt>契約</dt><dd>${expected}</dd>`), json);
  assert.equal(vm.runInContext(`subscriptionLabel(${json})`, manageContext), expected, json);
}
const free = run(`channel({type:'GR',subscription:'unknown',observed_free:0,observed_paid:0})`);
assert(free.includes('0 / 0'));
assert(free.includes('<dt>録画対象</dt><dd>対象</dd>'));
const trialHtml = run(`trial({episodes:[{primary:{},attempt:{reserve_id:701,state:'reserved'},events:[],observation:{},alternatives:[],proof:[]}]})`);
assert.equal((trialHtml.match(/<dt>予約ID<\/dt>/g) || []).length, 1);
const systemHtml = run(`system({settings:{},channels:[],calendar:{},events:[]})`);
assert(!systemHtml.includes('未確認 秒'));
assert(!systemHtml.includes('未確認 試行'));
assert(run(`system({interval:0,settings:{trial_limit:0},channels:[],calendar:{},events:[]})`).includes('0 秒'));
const planned = run(`record({name:'作品 #2',state:'reserved',reserve_id:3,identity:{confidence:'low'}})`);
assert(planned.includes('作品 第2話'));
assert(planned.includes('低信頼'));
for (const label of ['録画実尺','ドロップ数','TS 容量','MP4 容量','整合性','QNAP 変換','変換時間']) assert(!planned.includes(label), label);
const completed = run(`record({state:'completed',ts_bytes:0,mp4_bytes:1024,integrity_verified:true,qnap_worker:{state:'done'},epg_drop_counts:{dropCnt:0}})`);
for (const label of ['収録済み','ドロップ数','TS 容量','MP4 容量','整合性','確認済み','変換完了']) assert(completed.includes(label), label);
assert(run(`status('dry_run')`).includes('予約は書き込みません'));
assert(run(`status('trial')`).includes('試験運用'));
assert.equal(run(`status('completed')`), run(`status('collected')`));
assert.notEqual(run(`status('recorded')`), run(`status('completed')`));
assert(!run(`library({})`).includes('未収録済み'));
const html = fs.readFileSync('arms/web/index.html', 'utf8');
assert(html.includes('<span>ARMs <b>/</b>'));
assert(html.includes('id="ui-version"'));
assert(!html.includes('v0.2.3'));
console.log('UX Phase A display regression checks passed');
