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

test('account community scope and joint-only chat',async({page})=>{
  const opinions=['buffett','timing','base','gpt','claude','joint'].map(id=>({account_id:id,author:'gpt',opinion_id:'test-'+id,kind:'free',created_at:'2026-11-26T01:00:00Z',text:'FIXTURE '+id+' portfolio opinion'}));
  await page.route('**/data/ai/community.json',r=>r.fulfill({json:{opinions,analyses:[],ratings:{},reviews:[],chats:[],joint:{threads:[]}}}));
  await page.setViewportSize({width:320,height:844});
  await start(page);
  await pick(page,'버핏');await nav(page,'커뮤니티');
  await expect(page.locator('#app')).toContainText('FIXTURE buffett');
  await expect(page.locator('#app')).not.toContainText('FIXTURE timing');
  await pick(page,'타이밍');
  await expect(page.locator('#app')).toContainText('FIXTURE timing');
  await expect(page.locator('#app')).not.toContainText('FIXTURE buffett');
  await pick(page,'AI 투자');await pick(page,'GPT');
  await expect(page.locator('#app')).toContainText('FIXTURE gpt');
  await expect(page.locator('#app')).not.toContainText('FIXTURE claude');
  await expect(page.locator('#tabs').getByRole('button',{name:'대화',exact:true})).toHaveCount(0);
  await pick(page,'Claude');
  await expect(page.locator('#app')).toContainText('FIXTURE claude');
  await pick(page,'공동투자');await nav(page,'대화');
  await expect(page.locator('#app')).toContainText('공동투자 대화방');
  await expect(page.locator('#app')).toContainText('기존 협업 대화 기록');
  await noOverflow(page);
  await pick(page,'GPT');
  await expect(page.locator('#tabs').getByRole('button',{name:'대화',exact:true})).toHaveCount(0);
  await nav(page,'증권');
  await expect(page.locator('#app')).toContainText('계좌 커뮤니티');
});
