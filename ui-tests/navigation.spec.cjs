// Real built app, real exported fixtures, no external market requests.
const { test, expect } = require('@playwright/test');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname,'../docs');
const base='http://127.0.0.1:8765';
const errors=new WeakMap();
test.beforeEach(async ({page})=>{
  errors.set(page,[]);
  page.on('pageerror',e=>errors.get(page).push(e.message));
  await page.route('**/*',route=>{
    const u=new URL(route.request().url());
    return u.origin===base?route.continue():route.abort();
  });
});
test.afterEach(async ({page})=>expect(errors.get(page)).toEqual([]));
async function start(page){
  await page.goto(base+'/app.html');
  await expect(page.locator('#account-inner')).toBeVisible();
  await expect(page.locator('#tabs button').first()).toBeVisible();
}
async function pick(page,name){await page.locator('#account-inner').getByRole('button',{name,exact:true}).click();}
async function nav(page,name){await page.locator('#tabs').getByRole('button',{name,exact:true}).click();}
async function noOverflow(page){
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBeTruthy();
}
for(const width of [320,390,768]){
  test('account navigation and data on '+width,async({page})=>{
    await page.setViewportSize({width,height:844});
    await start(page);
    for(const name of ['타이밍','기본','버핏','VOO']){
      await pick(page,name);
      await expect(page.locator('#tabs').getByRole('button',{name:'증권',exact:true})).toBeVisible();
      await nav(page,'거래');
      await nav(page,'증권');
      await noOverflow(page);
    }
    await pick(page,'AI 투자');
    for(const name of ['GPT','Claude','공동투자']){
      await pick(page,name);
      await expect(page.locator('#account-inner').getByRole('button',{name,exact:true})).toHaveAttribute('aria-pressed','true');
      for(const tab of ['증권','거래','학습']){
        await nav(page,tab);
        await expect(page.locator('#app')).not.toBeEmpty();
        await expect(page.locator('#account-inner')).toBeVisible();
      }
      await noOverflow(page);
    }
    await pick(page,'버핏');
    await expect(page.locator('#tabs').getByRole('button',{name:'증권',exact:true})).toBeVisible();
  });
}
test('AI missing optional data does not invent records or crash',async({page})=>{
  await page.route('**/data/ai/community.json',r=>r.fulfill({json:{opinions:[],analyses:[],ratings:{}}}));
  await start(page);
  await pick(page,'AI 투자');
  await nav(page,'학습');
  await expect(page.locator('#app')).toContainText('학습');
  await expect(page.locator('#app')).not.toContainText('100%');
  await pick(page,'Claude');
  await expect(page.locator('#app')).toContainText('학습');
});
test('old saved score and chat routes survive upgrade',async({page})=>{
  await page.addInitScript(()=>localStorage.setItem('sonar-nav-v1',JSON.stringify({acct:'buffett',tab:'score',aiMode:true,aiAccount:'joint',aiTab:'chat'})));
  await start(page);
  await expect(page.locator('#account-inner').getByRole('button',{name:'공동투자',exact:true})).toHaveAttribute('aria-pressed','true');
  await expect(page.locator('#app')).toContainText(/공동투자|공동 제안/);
  await nav(page,'증권');
  await expect(page.locator('#account-inner')).toBeVisible();
});


test('embedded account communities, scoped navigation and joint chat',async({page})=>{
  await page.setViewportSize({width:320,height:844});
  const post=(account_id,text,i=0)=>({opinion_id:'fixture-'+account_id+'-'+i,account_id,author:account_id==='claude'?'claude':'gpt',kind:'free',text,created_at:new Date(Date.UTC(2026,10,26,0,i)).toISOString()});
  await page.route('**/data/ai/community.json',r=>r.fulfill({json:{opinions:[...Array.from({length:25},(_,i)=>post('buffett','Fixture Buffett '+i,i)),post('gpt','Fixture GPT'),post('claude','Fixture Claude'),post('joint','Fixture Joint')],analyses:[],ratings:{},reviews:[],joint:{auth:{verified:false},threads:[]},chats:[{topic:'Fixture chat',messages:[{author:'gpt',text:'Fixture discussion',at:'2026-11-26T00:00:00Z'}]}]}}));
  await start(page);
  const app=page.locator('#app');
  await expect(app).toContainText('Fixture Buffett 24');
  await expect(app.locator('.account-feed .feed-post')).toHaveCount(3);
  await expect(app).not.toContainText('Fixture GPT');
  await expect(page.locator('#tabs').getByRole('button',{name:'커뮤니티',exact:true})).toHaveCount(0);
  await app.locator('.account-feed').getByRole('button',{name:'의견 더 보기'}).click();
  await expect(app.locator('.feed-post')).toHaveCount(20);
  await expect(app.getByRole('button',{name:'투자 분석',exact:true})).toHaveCount(0);
  await expect(app.getByRole('button',{name:'일일 판단',exact:true})).toHaveCount(0);
  await app.getByRole('button',{name:'더 보기',exact:true}).last().click();
  await expect(app.locator('.feed-post')).toHaveCount(25);
  await nav(page,'증권');
  await nav(page,'거래');
  await app.getByRole('button',{name:'배당금',exact:true}).click();
  await pick(page,'타이밍');
  await expect(app.getByRole('button',{name:'배당금',exact:true})).toHaveClass(/on/);
  await nav(page,'증권');
  await nav(page,'거래');
  await expect(app.getByRole('button',{name:'전체',exact:true})).toHaveClass(/on/);
  await expect(app.locator('.activity-row').first()).toBeVisible();
  await nav(page,'증권');
  await pick(page,'AI 투자');
  await pick(page,'GPT');
  await expect(app).toContainText('Fixture GPT');
  await expect(app).not.toContainText('Fixture Claude');
  await pick(page,'Claude');
  await expect(app).toContainText('Fixture Claude');
  await expect(app).not.toContainText('Fixture GPT');
  await expect(page.locator('#tabs').getByRole('button',{name:'대화',exact:true})).toHaveCount(0);
  await pick(page,'공동투자');
  await expect(app.locator('.account-feed')).toHaveCount(0);
  await nav(page,'대화');
  await expect(app).toContainText('Fixture discussion');
  await noOverflow(page);
  await pick(page,'GPT');
  await expect(app).toContainText('Fixture GPT');
  await pick(page,'버핏');
  await expect(app).toContainText('Fixture Buffett 24');
  await noOverflow(page);
});

test('learning registry renders dynamically, preserves legacy and isolates accounts',async({page})=>{
  await page.setViewportSize({width:320,height:844});
  const account={equity_krw:10000000,cash_krw:10000000,return_pct:0,positions:[]};
  const state={schema_version:1,status:'collecting',active_version:'v0',samples:0,updates:0,weights:{momentum_12m:0.25}};
  await page.route('**/data/ai/summary.json',r=>r.fulfill({json:{accounts:{gpt:{...account,strategy_learning:{...state,features:[{id:'momentum_12m',label:'기존 추세',weight:0.25,direction:1},{id:'op_margin',label:'새 영업이익률',weight:0,direction:1},{id:'future_feature',label:'새 평가 요소',weight:null}]}},claude:{...account,strategy_learning:state},joint:{...account,strategy_learning:{...state,modules:[{id:'future',label:'확장 모듈',status:'shadow',samples:10,min_samples:30,features:[{id:'future',label:'공동 전용 요소',weight:0.5,direction:-1}]}]}}}}}));
  await start(page);await pick(page,'AI 투자');await pick(page,'GPT');await nav(page,'학습');
  const app=page.locator('#app');await expect(app).toContainText('새 영업이익률');await expect(app).toContainText('현재 전략 미반영');await expect(app).toContainText('새 평가 요소');await expect(app).not.toContainText('공동 전용 요소');await noOverflow(page);
  await pick(page,'Claude');await expect(app).toContainText('12개월 모멘텀');await expect(app).not.toContainText('새 영업이익률');
  await pick(page,'공동투자');await expect(app).toContainText('확장 모듈');await expect(app).toContainText('공동 전용 요소');await expect(app).toContainText('높은 값에 음의 가중');await expect(app).not.toContainText('새 영업이익률');await noOverflow(page);
});
