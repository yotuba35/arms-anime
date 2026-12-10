'use strict';
const {chromium, webkit, devices} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');

const portraits = [
  ['pc',chromium,{viewport:{width:1440,height:1000},colorScheme:'light'}],
  ['iphone',webkit,{...devices['iPhone 13'],colorScheme:'dark'}],
  ['android',chromium,{...devices['Pixel 7'],colorScheme:'light'}],
];
const local = process.env.REVIEW_STATIC === '1';
const base = process.env.ARMS_BROWSER_URL || (local ? 'file:///out/preview.html' : 'http://127.0.0.1:8080/');
const screenshots = process.env.ARMS_BROWSER_SCREENSHOTS || '/out';
(async()=>{
for (const [label,driver,options] of portraits) {
  if (process.env.ARMS_BROWSER_DEVICE && process.env.ARMS_BROWSER_DEVICE !== label) continue;
  const browser=await driver.launch();
  const page=await browser.newPage(options);
  await page.setViewportSize(options.viewport);
  const errors=[]; page.on('pageerror',error=>errors.push(error.message));
  await page.goto(base);
  if (!local) {
    await page.getByLabel('パスワード').fill('fictional-browser-password');
    await page.getByRole('button',{name:'ログイン',exact:true}).click();
    await page.getByRole('navigation').getByRole('button',{name:'作品',exact:true}).click();
  }
  const search=page.getByRole('searchbox',{name:'作品名・別名で検索'});
  const grid=page.locator('.work-grid');
  const card=name=>grid.locator('.work-card').filter({has:page.getByRole('heading',{name,exact:true})});
  const selectFilter=name=>page.locator('.work-filter-chips').getByRole('button',{name,exact:true});
  const clickPolicy=(row,name)=>row.getByRole('group').getByRole('button',{name,exact:true});
  await search.waitFor();
  await page.screenshot({path:screenshots+'/'+label+(local?'-preview':'-list')+'.png'});
  assert(await grid.locator('.work-card').count()===12);
  await selectFilter('収録済み').click();
  await search.fill('STAR HARBOR');
  const star=card('星降る港の夜話');
  await star.waitFor();
  assert.equal(await grid.locator('.work-card').count(),1);
  await clickPolicy(star,'優先').click();
  await star.getByText('保存しました').waitFor();
  assert.equal(await clickPolicy(star,'優先').getAttribute('aria-pressed'),'true');
  assert.equal(await search.inputValue(),'STAR HARBOR');
  assert.equal(await selectFilter('収録済み').getAttribute('aria-pressed'),'true');
  await clickPolicy(star,'録画').click();
  await clickPolicy(star,'低優先').click();
  await page.waitForFunction(()=>document.querySelector('[data-card] [data-policy=low]')?.getAttribute('aria-pressed')==='true');
  await search.fill('');
  await star.getByRole('button',{name:'詳細'}).click();
  const details=page.locator('.work-detail');
  await details.getByRole('heading',{name:'星降る港の夜話'}).waitFor();
  await details.getByText('総話数不明',{exact:false}).waitFor();
  await details.getByText('予約済み',{exact:true}).first().waitFor();
  if (options.viewport.width > 880) assert(await grid.isVisible());
  else assert(!(await grid.isVisible()));
  await page.screenshot({path:screenshots+'/'+label+(local?'-preview-detail':'-detail')+'.png'});
  await details.getByRole('button',{name:'第1話のみ'}).click();
  await page.waitForFunction(()=>document.querySelector('.work-detail [data-scope=first]')?.getAttribute('aria-pressed')==='true');
  await details.getByRole('button',{name:'作品一覧に戻る'}).click();
  assert.equal(await search.inputValue(),'');
  assert.equal(await selectFilter('収録済み').getAttribute('aria-pressed'),'true');
  await search.fill('');
  await selectFilter('すべて').click();
  const genre=page.locator('.work-filters').getByLabel('ジャンル');
  await genre.selectOption('ファンタジー');
  assert.equal(await grid.locator('.work-card').count(),3);
  await genre.selectOption('');
  const series=page.locator('.work-filters').getByLabel('シリーズ');
  await series.selectOption('s:fictional');
  assert.equal(await grid.locator('.work-card').count(),3);
  await series.selectOption('');

  if (local) {
    await page.locator('#fixture-error').click();
  } else {
    await page.route('**/admin/command',async route => {
      await route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({detail:'保存エラー（試験）'})});
    },{times:1});
  }
  await search.fill('星降る港の夜話');
  await clickPolicy(star,'除外').click();
  await star.getByRole('button',{name:'再試行'}).waitFor();
  assert.equal(await clickPolicy(star,'低優先').getAttribute('aria-pressed'),'true');
  await star.getByRole('button',{name:'再試行'}).click();
  await page.waitForFunction(()=>document.querySelector('[data-card] [data-policy=exclude]')?.getAttribute('aria-pressed')==='true');

  await search.fill('');
  const all=grid.locator('.work-card');
  const firstName=await all.nth(0).locator('.work-title').innerText();
  const secondName=await all.nth(1).locator('.work-title').innerText();
  await card(firstName).getByRole('checkbox').check();
  await card(secondName).getByRole('checkbox').check();
  const bulk=page.locator('.work-bulk');
  await bulk.getByText('2作品を選択').waitFor();
  page.once('dialog',d=>d.dismiss());
  await bulk.getByRole('button',{name:/お気に入り/}).click();
  assert(await bulk.isVisible());
  page.once('dialog',d=>d.accept());
  await bulk.getByRole('button',{name:/お気に入り/}).click();
  await page.waitForFunction(()=>document.querySelector('.work-bulk')?.hidden);
  assert.equal(await clickPolicy(card(firstName),'お気に入り').getAttribute('aria-pressed'),'true');
  assert.equal(await clickPolicy(card(secondName),'お気に入り').getAttribute('aria-pressed'),'true');

  await page.getByRole('button',{name:'次へ ›'}).click();
  await page.locator('.work-pagination').getByText('2 / 3').waitFor();
  const row=all.nth(7);
  const button=clickPolicy(row,'おまかせ');
  await button.scrollIntoViewIfNeeded();
  const y=await page.evaluate(()=>window.scrollY);
  assert(y>100);
  await button.click();
  await row.getByText('保存しました').waitFor();
  const after=await page.evaluate(()=>window.scrollY);
  assert(Math.abs(after-y)<15, `scroll moved from ${y} to ${after}`);
  await page.locator('.work-pagination').getByText('2 / 3').waitFor();
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1));
  for (const [tab,heading] of [
    ['ホーム','自動録画'],['録画','候補・代替放送枠・重複判定'],['確認','新作の録画方針'],['設定','嗜好設定']
  ]) {
    await page.getByRole('navigation').getByRole('button',{name:tab,exact:true}).click();
    await page.getByRole('heading',{name:heading,exact:true}).waitFor();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1));
  }
  assert.equal(errors.length,0,errors.join(','));
  await browser.close();
  console.log(label+': continuous save, alias search, filters, detail, failure retry, bulk confirmation, pagination and scroll passed');
}
})().catch(err=>{console.error(err);process.exit(1)});
