// Offline rendering checks for each selectable / disabled state.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const code = fs.readFileSync('arms/web/manage.js', 'utf8');
const states = ['started_or_past','excluded','other','unknown','candidate','alternative','reserved','recorded','recording','encoding','collected','completed','operator_excluded','channel_excluded','review','access_review'];
const escape = v => String(v ?? '').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const ctx = vm.createContext({escape, state:{broadcasts:[],bookings:[],run:0}, panel:(a,b)=>b,input:()=>'',button:()=>'',rowDetail:()=>'',rowLabel:r=>r.name,status:v=>v,episodeName:v=>v});
vm.runInContext(code.slice(code.indexOf('function recordings()'), code.indexOf('function review()')), ctx);
for (const decision of states) {
  ctx.state.broadcasts = [{program_id:1,name:'<作品>',decision}];
  const html = vm.runInContext('recordings()',ctx);
  const selectable = ['candidate','alternative'].includes(decision);
  assert.equal(html.includes('type="checkbox" aria-label="&lt;作品&gt;" disabled'), !selectable);
  assert.equal(html.includes('のため選択できません'), !selectable);
  if (!selectable) assert(html.includes(decision+'のため選択できません'));
  assert(html.includes(selectable ? 'manage-row selectable' : 'manage-row unselectable'));
}
ctx.authInfo = {password_change_available:true,sessions:[{id:'safe-id',current:true,created_at:1,expires_at:2}]};
ctx.when = v=>String(v);
vm.runInContext(code.slice(code.indexOf('function securitySettings()'),code.indexOf('function settings()')),ctx);
const security = vm.runInContext('securitySettings()',ctx);
assert(security.includes('minlength="16"') && security.includes('autocomplete="current-password"'));
assert(security.includes('このセッション以外はログアウト') && security.includes('このセッションをログアウト'));
ctx.authInfo.password_change_available = false;
assert(vm.runInContext('securitySettings()',ctx).includes('ADMIN_PASSWORD_FILE'));
console.log('UX Phase F display regression checks passed');
