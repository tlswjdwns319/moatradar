// Real browser, local deployment, no brokerage calls or production credentials.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const root = path.resolve(__dirname, '../docs');
const server = http.createServer((req,res)=>{
  const url = new URL(req.url,'http://localhost');
  const name = url.pathname === '/' || url.pathname === '/app' ? '/app.html' : url.pathname;
  const file = path.resolve(root, '.'+name);
  if (!file.startsWith(root+path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {res.writeHead(404);res.end();return;}
  res.setHeader('Content-Type', file.endsWith('.json')?'application/json':file.endsWith('.html')?'text/html; charset=utf-8':'application/octet-stream');
  res.end(fs.readFileSync(file));
});
(async()=>{
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const browser=await chromium.launch({headless:true});
  try {
    for(const width of [320,360,412,768]){
      const page=await browser.newPage({viewport:{width,height:800},deviceScaleFactor:1});
      const errors=[];
      page.on('pageerror',e=>errors.push(e.message));
      await page.route('**/*',route=>new URL(route.request().url()).hostname==='127.0.0.1'?route.continue():route.abort());
      await page.goto('http://127.0.0.1:'+server.address().port+'/app');
      await page.waitForFunction(()=>typeof D!=='undefined'&&!!D);
      async function ready(){await page.waitForFunction(()=>aiMode?!!aiData&&!aiLoading:!!D&&!loading);}
      async function check(label){
        await page.waitForTimeout(50);
        assert.deepEqual(errors,[],width+'px '+label+' JS errors');
        assert.equal(await page.locator('#account-inner').isVisible(),true,label+' account selector');
        assert.equal(await page.locator('#tabs button').count()>0,true,label+' bottom navigation');
        assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2),true,width+'px '+label+' horizontal overflow');
      }
      for(const [key,label] of [['buffett','버핏'],['timing','타이밍'],['base','기본'],['voo','VOO']]){
        await page.locator('#account-inner button').filter({hasText:new RegExp('^'+label+'
        await ready();await page.waitForFunction(k=>acct===k,key);await check(key);
        await page.locator('#tabs button').filter({hasText:'거래'}).click();await check(key+' trades');
        await page.locator('#tabs button').filter({hasText:'증권'}).click();
        if(key!=='voo'&&await page.evaluate(()=>D.positions.length>0)){
          await page.evaluate(()=>openStock(D.positions[0].ticker));
          await page.waitForFunction(()=>!!stockPosition());
          assert.equal(await page.locator('#app').innerText().then(t=>t.includes('커뮤니티')),true,'stock community');
          await page.evaluate(()=>closeStock());
          await page.waitForFunction(()=>!stockPosition());await ready();
        }
      }
      await page.locator('#account-inner button').filter({hasText:'AI 투자'}).click();await ready();
      for(const [key,label] of [['gpt','GPT'],['claude','Claude'],['joint','공동투자']]){
        await page.locator('#account-inner button').filter({hasText:new RegExp('^'+label+'$')}).click();
        await page.locator('#tabs button').filter({hasText:'증권'}).click();await check(key);
        await page.locator('#tabs button').filter({hasText:'거래'}).click();await check(key+' trades');
        await page.locator('#tabs button').filter({hasText:'학습'}).click();await check(key+' learning');
        const community=page.locator('#tabs button').filter({hasText:'커뮤니티'});
        if(await community.count()){await community.click();await check(key+' community');}
        const chat=page.locator('#tabs button').filter({hasText:'대화'});
        if(await chat.count()){await chat.click();await check(key+' chat');}
      }
      await page.reload();await ready();await check('reload');
      await page.close();
      console.log('PASS viewport '+width);
    }
  }finally{await browser.close();server.close();}
})().catch(e=>{console.error(e);server.close();process.exitCode=1;});
)}).click();
        await ready();await page.waitForFunction(k=>acct===k,key);await check(key);
        await page.locator('#tabs button').filter({hasText:'거래'}).click();await check(key+' trades');
        await page.locator('#tabs button').filter({hasText:'증권'}).click();
        if(key!=='voo'&&await page.evaluate(()=>D.positions.length>0)){
          await page.evaluate(()=>openStock(D.positions[0].ticker));
          await page.waitForFunction(()=>!!stockPosition());
          assert.equal(await page.locator('#app').innerText().then(t=>t.includes('커뮤니티')),true,'stock community');
          await page.evaluate(()=>closeStock());
          await page.waitForFunction(()=>!stockPosition());await ready();
        }
      }
      await page.locator('#account-inner button').filter({hasText:'AI 투자'}).click();await ready();
      for(const [key,label] of [['gpt','GPT'],['claude','Claude'],['joint','공동투자']]){
        await page.locator('#account-inner button').filter({hasText:new RegExp('^'+label+'$')}).click();
        await page.locator('#tabs button').filter({hasText:'증권'}).click();await check(key);
        await page.locator('#tabs button').filter({hasText:'거래'}).click();await check(key+' trades');
        await page.locator('#tabs button').filter({hasText:'학습'}).click();await check(key+' learning');
        const community=page.locator('#tabs button').filter({hasText:'커뮤니티'});
        if(await community.count()){await community.click();await check(key+' community');}
        const chat=page.locator('#tabs button').filter({hasText:'대화'});
        if(await chat.count()){await chat.click();await check(key+' chat');}
      }
      await page.reload();await ready();await check('reload');
      await page.close();
      console.log('PASS viewport '+width);
    }
  }finally{await browser.close();server.close();}
})().catch(e=>{console.error(e);server.close();process.exitCode=1;});
