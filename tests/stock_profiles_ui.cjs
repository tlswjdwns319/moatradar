const fs=require('fs'),vm=require('vm'),assert=require('assert'),path=require('path');
const root=process.argv[2];let timers=[];const nodes={};const el=id=>nodes[id]??={innerHTML:'',style:{},classList:{active:false,add(){this.active=true},remove(){this.active=false},contains(){return this.active}},setAttribute(){}};
const history={state:null,pushState(s){this.state=s},replaceState(s){this.state=s},back(){this.state=null}};
let response;const ctx=vm.createContext({console,URL,AbortController,Date,setTimeout:f=>(timers.push(f),timers.length),clearTimeout(){},setInterval(){},fetch:async()=>response,location:{href:'https://test.invalid/app',hash:'',pathname:'/app',search:''},history,document:{getElementById:el,querySelectorAll(){return []},addEventListener(){},body:el('body')},window:{addEventListener(){},getSelection(){return {removeAllRanges(){}}}},localStorage:{getItem(){return null},setItem(){}},scrollTo(){}});
const html=fs.readFileSync(path.join(root,'docs/app.html'),'utf8');const source=html.match(/<script>([\s\S]*?)<\/script>/)[1].replace('live();setInterval(()=>{if(!loading&&!document.hidden)live()},60000);','');vm.runInContext(source,ctx);
const seed=JSON.parse(fs.readFileSync(path.join(root,'data/reference/stock_profiles.json')));
ctx.data=JSON.parse(fs.readFileSync(path.join(root,'data/paper/summary_buffett.json')));
const wait={ticker:'MSFT',reason:'대기: FCF 기준 미충족'};
const company={name:'마이크로소프트',kind:'기업',lead:'소프트웨어 기업',items:[['사업 분야','소프트웨어']],sources:[{label:'SEC','url':'https://data.sec.gov/submissions/CIK0000789019.json'}],status:'ready',checked_at:'2026-11-25'};
const ready=symbols=>({ok:true,json:async()=>({version:1,symbols})});
(async()=>{
vm.runInContext('D=data;profileCatalog={};',ctx);response=ready({...seed.symbols,MSFT:company});ctx.signal=new AbortController().signal;await vm.runInContext('loadProfiles(signal)',ctx);
// Actual holdings keep quantity/trade display and gain a sourced introduction.
for(const p of ctx.data.positions){ctx.t=p.ticker;vm.runInContext('det(t,false)',ctx);assert(el('sh').innerHTML.includes('company-profile'));assert(el('sh').innerHTML.includes(p.qty.toFixed(4)+'주'));}
// New waiting ticker is interactive without fabricating a holding or price.
ctx.wait=wait;vm.runInContext('D.waiting=[wait];D.grade_scheme="checklist5-v2";D.grades.MSFT="A0";openStock("MSFT")',ctx);let sheet=el('sh').innerHTML;assert(sheet.includes('마이크로소프트'));assert(sheet.includes('>A0</span>'));assert(sheet.includes('대기: FCF 기준 미충족'));assert(!sheet.includes('보유 수량'));assert(history.state.moatSheet);
// Long-press uses the same introduction, including keyboard accessibility.
ctx.row={dataset:{stock:'MSFT'},setPointerCapture(){}};vm.runInContext('bindStockRow(row);row.onpointerdown({isPrimary:true,pointerType:"touch",pointerId:1,clientX:1,clientY:1});',ctx);timers.at(-1)();assert(el('sh').innerHTML.includes('마이크로소프트'));
// A later server cache replaces rather than merges removed company records.
response=ready({VOO:seed.symbols.VOO});vm.runInContext('D.updated="new-frame";D.waiting=[];',ctx);await vm.runInContext('loadProfiles(signal)',ctx);assert(vm.runInContext('profileCatalog.MSFT===undefined',ctx));vm.runInContext('det("MSFT",false)',ctx);assert(!el('sheet').classList.active);assert(!history.state.moatSheet);
// Failed or aborted requests retain the last good cache.
response={ok:false};vm.runInContext('D.updated="unavailable"',ctx);await vm.runInContext('loadProfiles(signal)',ctx);assert(vm.runInContext('profileCatalog.VOO.name',ctx));const ctl=new AbortController();ctx.signal=ctl.signal;ctl.abort();response=ready({MSFT:company});await vm.runInContext('loadProfiles(signal)',ctx);assert(vm.runInContext('profileCatalog.MSFT===undefined',ctx));
// Unsupported links/text are not executable HTML. ETF classification is not a company grade.
ctx.bad={...company,name:'<img src=x>',sources:[{label:'bad',url:'javascript:alert(1)'}]};assert.equal(vm.runInContext('safeProfile(bad).sources.length',ctx),0);vm.runInContext('profileCatalog.MSFT=safeProfile(bad)',ctx);assert(!vm.runInContext('stockProfile({ticker:"MSFT"})',ctx).includes('<img'));vm.runInContext('profileCatalog.SGOV=safeProfile('+JSON.stringify(seed.symbols.SGOV)+')',ctx);assert(vm.runInContext('gradeBadge("SGOV")',ctx).includes('ETF'));assert(vm.runInContext('gradeBadge("NO_DATA")',ctx).includes('평가 자료 없음'));
console.log('profile UI: holdings/waiting, long press, lifecycle, abort/failure, escaping and grade states PASS');
})().catch(e=>{console.error(e);process.exit(1)});
