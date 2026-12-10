'use strict';
const {chromium,webkit,devices}=require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert=require('node:assert/strict');

(async()=>{
  const origins=process.env.ARMS_BROWSER_URL || 'http://127.0.0.1:8080/';
  const screenshots=process.env.ARMS_BROWSER_SCREENSHOTS;
  for (const [name,browserType,options] of [
    ['pc',chromium,{viewport:{width:1440,height:960}}],
    ['iphone',webkit,{...devices['iPhone 13'],colorScheme:'dark'}],
    ['android',chromium,{...devices['Pixel 7']}],
  ]) {
    const browser=await browserType.launch(),page=await browser.newPage(options);
    const errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    await page.goto(origins);
    await page.getByLabel('パスワード').fill('fictional-browser-password');
    await page.getByRole('button',{name:'ログイン',exact:true}).click();
    await page.getByRole('navigation').getByRole('button',{name:'作品',exact:true}).click();
    const search=page.getByRole('searchbox',{name:'作品名・別名で検索'});
    await search.fill('星降る港の夜話');
    const card=page.locator('.work-card').first(), desc=card.locator('.work-description');
    await desc.getByText('架空の番組概要。',{exact:false}).waitFor();
    const collapsed=await desc.evaluate(el=>el.clientHeight);
    assert(collapsed>0&&collapsed<70);
    const expander=card.getByRole('button',{name:'もっと見る'});
    await expander.click();
    assert.equal(await card.getByRole('button',{name:'折りたたむ'}).getAttribute('aria-expanded'),'true');
    assert(await desc.evaluate(el=>el.clientHeight)>collapsed);
    assert.equal(await search.inputValue(),'星降る港の夜話');
    await card.getByRole('button',{name:'折りたたむ'}).click();
    assert.equal(await desc.evaluate(el=>el.clientHeight),collapsed);
    assert(await card.getByRole('button',{name:'録画',exact:true}).isEnabled());
    if (screenshots) await page.screenshot({path:screenshots+'/'+name+'-card.png'});
    await card.getByRole('button',{name:'詳細'}).click();
    const detail=page.locator('.work-detail');
    await detail.getByRole('heading',{name:'EPGの番組概要・詳細'}).waitFor();
    await detail.getByText('EPGStation 番組表',{exact:false}).waitFor();
    await detail.getByText('第3話',{exact:false}).first().waitFor();
    await detail.getByText('<script>window.epgScriptExecuted=true</script>',{exact:false}).waitFor();
    assert.equal(await page.evaluate(()=>window.epgScriptExecuted),undefined);
    assert.equal(await detail.locator('script').count(),0);
    assert.equal(await detail.getByText('https://example.com/promo',{exact:false}).count(),0);
    assert(!await detail.getByText('架空出演者',{exact:true}).isVisible());
    await detail.getByText('出演者・スタッフ',{exact:true}).click();
    await detail.getByText('架空出演者',{exact:true}).waitFor();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1));
    if (screenshots) await page.screenshot({path:screenshots+'/'+name+'-details.png'});
    await detail.getByRole('button',{name:'作品一覧に戻る'}).click();
    await search.fill('月灯り郵便航路');
    await page.locator('.work-card').first().getByText('番組概要なし',{exact:true}).waitFor();
    assert.equal(errors.length,0,errors.join(','));
    await browser.close();
    console.log(name+': overview clamp, expand, details, credits, missing text, literal markup and policy controls passed');
  }
})().catch(error=>{console.error(error);process.exit(1)});
