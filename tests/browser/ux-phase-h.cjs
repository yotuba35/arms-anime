// Nested decorative tab icons must behave exactly like the tab label. No API writes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('arms/web/manage.js', 'utf8');
const handler = source.slice(source.indexOf("tabs.addEventListener('click'"), source.indexOf("document.addEventListener('visibilitychange'"));
const context = vm.createContext({});
vm.runInContext(`let tab='monitor', channelFocus='test', renders=0, loads=0, click;
const tabs={addEventListener:(_,fn)=>click=fn};
const render=()=>renders++;
const load=()=>{loads++;return Promise.resolve()};
const notify=()=>{};
${handler}
this.test=()=>{
 click({target:{closest:selector=>({dataset:{tab:'recordings'}})}});
 if(tab!=='recordings'||renders!==1||loads!==0||channelFocus!==null)throw Error('icon click did not select recordings');
 click({target:{closest:()=>null}});
 if(renders!==1)throw Error('blank nav click rendered');
 click({target:{closest:()=>({dataset:{tab:'review'}})}});
 if(tab!=='review'||loads!==1)throw Error('review load changed');
};`, context);
context.test();
assert(source.includes('content.dataset.screen = tab'));
console.log('UX Phase H nested tab icon regression checks passed');
