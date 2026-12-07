// TIGER 미국3개지수액티브 가상 적립 화면. 실제 주문 없음. 금액은 이 기기(localStorage)에만 저장한다.
(function(){
'use strict';
const KEY='sonar-etf3-v1';
const FIRST='2026-12-01';
const validStart=v=>/^\d{4}-\d{2}(-\d{2})?$/.test(v||'')&&(v.length===7?v+'-01':v)>=FIRST?(v.length===7?v+'-01':v):FIRST;

// 매월 첫 거래일 종가로 1주 단위 매수, 남는 돈은 이월.
function simulate(prices,amount,startMonth){
  const buys=[];let shares=0,carry=0,invested=0,month='';
  for(const [date,close] of prices){
    const m=date.slice(0,7);
    if(m===month||date<validStart(startMonth))continue;
    month=m;
    const cash=carry+amount,qty=Math.floor(cash/close);
    carry=cash-qty*close;shares+=qty;invested+=amount;
    buys.push({date,close,qty,carry});
  }
  const last=prices.length?prices[prices.length-1][1]:0;
  const value=shares*last+carry;
  return {buys,shares,carry,invested,last,value,stock:shares*last,profit:value-invested};
}
window.etf3Simulate=simulate;

const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const won=n=>Math.round(n).toLocaleString('ko-KR')+'원';
const sign=n=>n>0?'+':'';
const tone=n=>n>0?'up':n<0?'dn':'z';
let data=null,error='',view='hold',limit=50,root=null,query='';

function load(){try{const p=JSON.parse(localStorage.getItem(KEY)||'{}');return {amount:Number(p.amount)>0?Number(p.amount):1502000,start:validStart(p.start)}}catch{return {amount:1502000,start:FIRST}}}
function save(v){try{localStorage.setItem(KEY,JSON.stringify(v))}catch{}}
let pref=load();

async function refresh(){
  error='';
  for(const base of ['../data/etf3/','data/etf3/']){
    try{
      const r=await fetch(new URL(base+'etf3.json',location.href),{cache:'no-store'});
      if(!r.ok)throw Error('HTTP '+r.status);
      const d=await r.json();
      if(d.version!==1||!Array.isArray(d.prices)||!Array.isArray(d.holdings))throw Error('형식 오류');
      data=d;error='';render();return;
    }catch(e){error='데이터를 못 불러옴'}
  }
  render();
}

function summary(s){
  if(!data.prices.length)return '<div class="empty">종가 데이터가 아직 없음. 수집되면 자동 계산됨.</div>';
  if(!pref.amount)return '<div class="empty">월 적립 금액을 넣으면 수량과 평가금이 계산됨.</div>';
  const rate=s.invested?s.profit/s.invested*100:0;
  return `<div class="big" id="etf3-value">${won(s.value)}</div>
  <div class="dlt ${tone(s.profit)}">${sign(s.profit)}${won(s.profit)} (${sign(rate)}${rate.toFixed(2)}%)</div>
  <div class="cardx"><div class="kv"><span>보유 수량</span><span id="etf3-shares">${s.shares.toLocaleString('ko-KR')}주</span></div>
  <div class="kv"><span>넣은 돈</span><span>${won(s.invested)}</span></div>
  <div class="kv"><span>이월 현금</span><span>${won(s.carry)}</span></div>
  <div class="kv"><span>최근 종가 (${esc(data.prices[data.prices.length-1][0])})</span><span>${won(s.last)}</span></div></div>`;
}

function holdings(s){
  const total=pref.amount&&s.stock?s.stock:0;
  const matches=data.holdings.map((h,i)=>({h,i})).filter(({h})=>(h[0]+' '+h[1]).toLowerCase().includes(query.toLowerCase()));
  const rows=matches.slice(0,limit).map(({h,i})=>`<div class="row"><div class="l"><div class="ic">${esc(h[0])}</div><div><div class="nm">${esc(h[1])}</div><div class="sm">${i+1}위 · ${h[2].toFixed(3)}%</div></div></div><div class="r"><div class="nm">${total?won(total*h[2]/100):h[2].toFixed(2)+'%'}</div></div></div>`).join('');
  return `<div class="sm">${data.holdings.length}개 기업 / 구성 기준 ${esc(data.as_of)}</div><input id="etf3-query" type="search" placeholder="기업명 또는 티커 검색" value="${esc(query)}" style="width:100%;box-sizing:border-box;margin:12px 0;padding:12px"><div class="kv"><span>${matches.length}개 검색 결과</span><button class="chip" data-act="all">전체 보기</button></div>${rows}<div class="kv"><span>현금 및 기타 ${Number(data.other_pct||0).toFixed(3)}%</span><span>${won(total*(data.other_pct||0)/100)}</span></div>`+(limit<matches.length?'<button class="btn" data-act="more">더 보기</button>':'');
}

function changes(){
  if(!data.log?.length)return '<div class="empty">아직 비교할 이전 기록이 없음. 구성 기준일이 바뀌면 여기에 쌓임.</div>';
  return data.log.map(c=>`<div class="cardx"><div class="nm">${esc(c.as_of)}</div>
  <div class="kv"><span>편입</span><span>${esc(c.added.join(', ')||'없음')}</span></div>
  <div class="kv"><span>제외</span><span>${esc(c.removed.join(', ')||'없음')}</span></div>
  ${c.moves.map(m=>`<div class="kv"><span>${esc(m[0])}</span><span class="${tone(m[1])}">${sign(m[1])}${Number(m[1]).toFixed(3)}%p</span></div>`).join('')}</div>`).join('');
}

function buys(s){
  if(!pref.amount||!s.buys.length)return '<div class="empty">매수 기록 없음.</div>';
  return s.buys.slice().reverse().map(b=>`<div class="activity-row"><div><div class="nm">${b.qty}주 매수</div><div class="sm">${esc(b.date)} 종가 ${won(b.close)}</div></div><div class="r"><div class="nm">${won(b.qty*b.close)}</div><div class="sm">이월 ${won(b.carry)}</div></div></div>`).join('');
}

function render(){
  if(!root)return;
  const head='<div class="hd" style="gap:8px;flex-wrap:wrap"><b style="font-size:17px">미국3개지수액티브</b><a class="chip" href="./etf3">전체 계산기</a><button class="chip" data-act="close">닫기</button></div>';
  if(!data){root.firstChild.innerHTML=head+`<div class="empty">${esc(error||'불러오는 중')}</div>`;return}
  const s=simulate(data.prices,pref.amount,pref.start);
  const tabs=[['hold','구성'],['change','비중 변화'],['buy','매수 기록']].map(([k,n])=>`<button class="${view===k?'on':''}" aria-pressed="${view===k}" data-view="${k}">${n}</button>`).join('');
  root.firstChild.innerHTML=head+
  `<div class="cardx" style="margin:16px 0"><div class="sm">가상 적립 설정</div><form data-form style="display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:10px"><div style="min-width:0"><label class="sm" for="etf3-amount">월 적립</label><input id="etf3-amount" inputmode="numeric" placeholder="금액(원)" value="${pref.amount?pref.amount.toLocaleString('ko-KR'):''}" style="width:100%;box-sizing:border-box;padding:12px"></div><div style="min-width:0"><label class="sm" for="etf3-start">투자 시작일</label><input id="etf3-start" type="date" min="2026-12-01" value="${esc(pref.start)}" style="width:100%;min-width:0;box-sizing:border-box;padding:12px"></div><div style="grid-column:1/-1;display:flex;gap:6px;flex-wrap:wrap"><button type="button" class="chip" data-amt="1000000">100만원</button><button type="button" class="chip" data-amt="1502000">150.2만원</button><button type="button" class="chip" data-amt="2000000">200만원</button></div><button class="pill" type="submit" style="grid-column:1/-1;width:100%">적용</button></form><div class="sm" style="margin-top:10px">첫 매수는 시작일 이후 첫 확인 거래일, 이후 매월 첫 확인 거래일 종가</div></div><div class="sm">현재 평가금 / 시세 ${esc(data.prices.at(-1)?.[0]||"없음")} ${error?" / 갱신 실패":""}</div>`+
  summary(s)+`<div class="bar2"><div class="tg">${tabs}</div></div>`+
  (view==='hold'?holdings(s):view==='change'?changes():buys(s))+
  '<div class="note">실제 주문이 아닌 가상 장부. 시작일 이후 첫 확인 거래일 및 이후 매월 첫 확인 거래일 종가, 1주 단위, 수수료와 분배금 제외. 종목 비중은 목표 40/40/20 기준 추정이며 펀드의 당일 실제 편입비중이 아님.</div>';
}

function close(){if(root){root.remove();root=null;document.body.classList.remove('holding-open')}}
window.etf3Open=function(){
  if(root)return;
  root=document.createElement('div');root.id='etf3';
  root.style.cssText='position:fixed;inset:0;z-index:15;background:var(--bg);overflow-y:auto';
  root.innerHTML='<div class="app"></div>';
  root.addEventListener('click',e=>{
    const t=e.target.closest('[data-act],[data-view],[data-amt]');if(!t)return;
    if(t.dataset.amt){root.querySelector('#etf3-amount').value=Number(t.dataset.amt).toLocaleString('ko-KR');return;}
    if(t.dataset.act==='close')close();
    else if(t.dataset.act==='more'){limit+=100;render()}
    else if(t.dataset.act==='all'){limit=Infinity;render()}
    else{view=t.dataset.view;render()}
  });
  root.addEventListener('input',e=>{if(e.target.id==='etf3-query'){query=e.target.value;limit=50;render();root.querySelector('#etf3-query').focus()}});
  root.addEventListener('submit',e=>{
    e.preventDefault();
    const amount=Number(root.querySelector('#etf3-amount').value.replace(/[^0-9]/g,''));
    const start=root.querySelector('#etf3-start').value;
    pref={amount:amount>0&&amount<=1e9?amount:0,start:validStart(start)};
    save(pref);render();
  });
  document.body.appendChild(root);document.body.classList.add('holding-open');
  render();refresh();
};
})();
