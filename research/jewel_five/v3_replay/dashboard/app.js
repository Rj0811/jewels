'use strict';
const $=id=>document.getElementById(id), canvas=$('chart'),ctx=canvas.getContext('2d');
let data=null,at=0,span=110,timer=null,mode='',firstPoint=null,marks=[],selected=null,geom=null,hover=null;
const colors={sweep:'#efc06b',structure:'#6fb1fd',confirm:'#6fb1fd',entry:'#45d5a3',tp1:'#45d5a3',exit:'#f17e83',cancel:'#91a2b9',flow_reject:'#f4ab79',blocked:'#91a2b9'};
const names={sweep:'Liquidity sweep',structure:'Structure break',confirm:'Pullback confirmed',entry:'Entry',tp1:'TP1 · 70%',exit:'Exit',cancel:'Setup cancelled',flow_reject:'Flow rejected',blocked:'Position blocked'};
const fmt=n=>Number.isFinite(n)?n.toFixed(2):'—';
const stamp=i=>new Date((data.start+(i+1)*data.interval)*1000).toISOString().slice(0,16).replace('T',' ');
function revealed(){return data?data.variants[$('variant').value].events.filter(e=>e.i<=at):[]}
function setAt(n){if(!data)return;at=Math.max(0,Math.min(data.candles.length-1,Math.trunc(n)));if(selected&&selected.i>at)selected=null;render()}
function stop(){clearInterval(timer);timer=null;$('play').textContent='▶ Play'}
function play(){if(!data)return;if(timer){stop();return}if(at===data.candles.length-1)setAt(0);$('play').textContent='Ⅱ Pause';timer=setInterval(()=>{if(at>=data.candles.length-1){stop();return}setAt(at+Number($('speed').value))},350)}
function markKey(){return 'jewels-replay-marks:'+data.symbol+':'+data.month}
function loadMarks(){try{const a=JSON.parse(localStorage.getItem(markKey())||'[]');marks=Array.isArray(a)?a:[]}catch{marks=[]}}
function saveMarks(){try{localStorage.setItem(markKey(),JSON.stringify(marks))}catch{$('status').textContent='Drawings cannot be stored in this browser.'}}
function load(obj){
 if(!obj||obj.schema!==1||!Array.isArray(obj.candles)||!obj.candles.length||!Array.isArray(obj.levels)||obj.levels.length!==obj.candles.length||!Number.isFinite(obj.start)||obj.interval!==60||!obj.variants)throw Error('Invalid JEWELS replay bundle');
 for(const n of ['confirmed_flow','confirmed_no_flow'])if(!obj.variants[n]||!Array.isArray(obj.variants[n].events)||obj.variants[n].events.some(e=>!Number.isInteger(e.i)||e.i<0||e.i>=obj.candles.length))throw Error('Invalid strategy events');
 stop();data=obj;$('month').value=obj.month;selected=null;firstPoint=null;mode='';hover=null;span=110;at=Math.min(59,obj.candles.length-1);loadMarks();$('seek').max=obj.candles.length-1;$('symbol').textContent=obj.symbol;$('source').textContent='Binance raw replay · '+obj.month;$('status').textContent=obj.month+' · '+obj.candles.length.toLocaleString()+' one-minute candles · No live orders';$('empty').style.display='none';render()
}
$('file').addEventListener('change',async e=>{try{const f=e.target.files[0];if(f)load(JSON.parse(await f.text()))}catch(err){$('status').textContent='Unable to load: '+err.message}});
$('play').onclick=play;$('back').onclick=()=>{stop();setAt(at-Number($('tf').value))};$('step').onclick=()=>{stop();setAt(at+Number($('tf').value))};$('seek').oninput=()=>{stop();setAt(Number($('seek').value))};
$('next').onclick=()=>{if(!data)return;stop();const e=data.variants[$('variant').value].events.find(e=>e.i>at);if(e){selected=e;setAt(e.i);render()}};
$('jump').onclick=()=>{if(!data||!$('date').value)return;stop();const ts=Date.parse($('date').value+'Z');if(Number.isFinite(ts))setAt(Math.floor((ts/1000-data.start)/60)-1)};
$('variant').onchange=()=>{selected=null;render()};$('tf').onchange=render;$('eventFilter').onchange=render;for(const id of ['keylevels','markers','risk'])$(id).onchange=render;
$('zoomin').onclick=()=>{span=Math.max(25,Math.floor(span*.75));render()};$('zoomout').onclick=()=>{span=Math.min(400,Math.ceil(span*1.35));render()};
function setMode(v){mode=mode===v?'':v;firstPoint=null;$('draw').classList.toggle('active',mode==='level');$('trend').classList.toggle('active',mode==='trend');$('drawhint').textContent=mode==='level'?'Click chart to place a horizontal level.':mode==='trend'?'Click two chart points to draw a trendline.':'Click “Level” to mark a price.'}
$('draw').onclick=()=>setMode('level');$('trend').onclick=()=>setMode('trend');$('undo').onclick=()=>{marks.pop();saveMarks();render()};$('export').onclick=()=>{if(!data)return;const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify({symbol:data.symbol,month:data.month,marks},null,2)],{type:'application/json'}));a.download='jewels-'+data.month+'-drawings.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)};
function filterEvent(e){const v=$('eventFilter').value;return v==='all'||(v==='trade'&&['entry','tp1','exit'].includes(e.kind))||(v==='setup'&&['sweep','structure','confirm'].includes(e.kind))||(v==='reject'&&['cancel','flow_reject','blocked'].includes(e.kind))}
function inspector(events){
 const exits=events.filter(e=>e.kind==='exit'),net=exits.reduce((a,e)=>a+e.net,0),wins=exits.filter(e=>e.net>0).length;
 $('count').textContent=exits.length;$('pnl').textContent=fmt(net);$('pnl').className=net>=0?'positive':'negative';$('win').textContent=exits.length?(100*wins/exits.length).toFixed(1)+'%':'—';
 const lastEntry=events.filter(e=>e.kind==='entry').at(-1),open=lastEntry&&!exits.some(e=>e.id===lastEntry.id);
 $('position').textContent=open?(lastEntry.side===1?'Long':'Short'):'Flat';
 const e=selected||events.at(-1);$('current').textContent=e?names[e.kind]+' · '+stamp(e.i):'No revealed event';
 if(e){const same=events.filter(v=>v.id===e.id&&v.i<=at);const values={};for(const v of same){for(const k of ['level','anchor','mid','stop','tp1','tp2','ctc','ratio','net','reason','level_type'])if(v[k]!=null)values[k]=v[k];if(v.kind==='sweep')values.level=v.price;if(v.kind==='entry')values.entry=v.price}const lines=[e.side===1?'LONG setup':'SHORT setup','Event price  '+fmt(e.price)];for(const [k,v] of Object.entries(values))lines.push(k.toUpperCase()+'  '+(typeof v==='number'?k==='ratio'?(v*100).toFixed(1)+'%':fmt(v):v));$('detail').textContent=lines.join('\n')}else $('detail').textContent='Select a revealed event to inspect its levels.';
 const log=$('events');log.replaceChildren();for(const e of events.filter(filterEvent).slice(-120).reverse()){const b=document.createElement('button');b.className='event'+(selected===e?' selected':'');const dot=document.createElement('i');dot.style.background=colors[e.kind];const txt=document.createElement('span');txt.textContent=(e.side===1?'Long':'Short')+' · '+names[e.kind];const small=document.createElement('small');small.textContent=stamp(e.i);txt.append(small);const price=document.createElement('span');price.textContent=fmt(e.price);b.append(dot,txt,price);b.onclick=()=>{stop();selected=e;setAt(e.i)};log.append(b)}
}
function render(){if(!data){paint([]);return}const tf=Number($('tf').value),c=data.candles[at];$('seek').value=at;$('clock').textContent=stamp(at);$('date').value=stamp(at).replace(' ','T');$('progress').textContent='Candle '+(at+1).toLocaleString()+' / '+data.candles.length.toLocaleString();$('range-label').textContent=((at+1)*100/data.candles.length).toFixed(1)+'% revealed';$('chart-title').textContent=data.symbol+' / '+tf+'m';$('ohlc').textContent='O '+fmt(c[0])+'  H '+fmt(c[1])+'  L '+fmt(c[2])+'  C '+fmt(c[3])+'  ·  Taker buy '+(c[5]==null?'—':((c[5]+1)*50).toFixed(1)+'%');const ev=revealed();inspector(ev);paint(ev)}
function line(x1,y1,x2,y2,color,width=1,dash=[]){ctx.beginPath();ctx.setLineDash(dash);ctx.strokeStyle=color;ctx.lineWidth=width;ctx.moveTo(x1,y1);ctx.lineTo(x2,y2);ctx.stroke();ctx.setLineDash([])}
function text(s,x,y,color='#91a2b9',align='left'){ctx.fillStyle=color;ctx.font='11px ui-monospace, monospace';ctx.textAlign=align;ctx.fillText(s,x,y)}
function paint(events){
 const r=canvas.getBoundingClientRect(),dpr=window.devicePixelRatio||1,W=r.width,H=r.height;if(!W||!H)return;canvas.width=Math.round(W*dpr);canvas.height=Math.round(H*dpr);ctx.setTransform(dpr,0,0,dpr,0,0);ctx.fillStyle='#101925';ctx.fillRect(0,0,W,H);
 if(!data){geom=null;return}
 const tf=Number($('tf').value),lastGroup=Math.floor(at/tf),firstGroup=Math.max(0,lastGroup-span+1),start=firstGroup*tf,groups=[];
 for(let g=firstGroup;g<=lastGroup;g++){const a=g*tf,b=Math.min(at,a+tf-1);let high=-Infinity,low=Infinity,vol=0;for(let i=a;i<=b;i++){const q=data.candles[i];high=Math.max(high,q[1]);low=Math.min(low,q[2]);vol+=q[4]}groups.push({a,b,o:data.candles[a][0],h:high,l:low,c:data.candles[b][3],vol})}
 const L=12,R=W-83,T=15,B=H-85,volBase=H-26,step=(R-L)/span;
 let lo=Math.min(...groups.map(g=>g.l)),hi=Math.max(...groups.map(g=>g.h));const pad=Math.max((hi-lo)*.10,.5);lo-=pad;hi+=pad;
 const px=i=>L+(Math.floor(i/tf)-firstGroup+.5)*step,py=p=>T+(hi-p)*(B-T)/(hi-lo);geom={L,R,T,B,lo,hi,px,py,start,step,tf,firstGroup};
 ctx.save();ctx.beginPath();ctx.rect(L,T,R-L,B-T);ctx.clip();
 for(let j=0;j<=6;j++){const y=T+(B-T)*j/6;line(L,y,R,y,'#263548')}
 for(let n=0;n<groups.length;n+=Math.max(1,Math.floor(span/7))){const g=groups[n];line(px(g.a),T,px(g.a),B,'#202d3e')}
 for(const g of groups){const x=px(g.a),color=g.c>=g.o?'#45d5a3':'#f17e83';line(x,py(g.h),x,py(g.l),color);ctx.fillStyle=color;ctx.fillRect(x-Math.max(1,step*.29),Math.min(py(g.o),py(g.c)),Math.max(2,step*.58),Math.max(1.3,Math.abs(py(g.o)-py(g.c))))}
 const labels=[];
 function level(p,label,col,from=start){if(!Number.isFinite(p)||p<lo||p>hi)return;line(Math.max(L,px(from)),py(p),R,py(p),col,1,[5,4]);labels.push({p,label,col})}
 if($('keylevels').checked)data.levels[at].forEach((v,n)=>level(v,data.level_names[n],n<2?'#efc06b':n<4?'#b5a779':'#7e95ad'));
 const recent=events.filter(e=>e.i>=start),focus=selected||events.slice().reverse().find(e=>e.kind==='entry')||events.at(-1);
 if($('risk').checked&&focus){const related=events.filter(e=>e.id===focus.id);for(const e of related){if(e.kind==='sweep'){level(e.price,'Sweep',colors.sweep,e.i);level(e.anchor,'Anchor','#b18d54',e.i)}if(e.kind==='structure')level(e.mid,'Retest',colors.structure,e.i);if(e.kind==='entry'){level(e.price,'Entry','#45d5a3',e.i);level(e.stop,'SL','#f17e83',e.i);level(e.tp1,'TP1','#45d5a3',e.i);level(e.tp2,'TP2','#45d5a3',e.i)}if(e.kind==='tp1')level(e.ctc,'CTC','#6fb1fd',e.i)}}
 if($('markers').checked){for(const e of recent){if(!['sweep','structure','confirm','entry','tp1','exit'].includes(e.kind)||!Number.isFinite(e.price))continue;const x=px(e.i),y=py(e.price);ctx.fillStyle=colors[e.kind];ctx.beginPath();ctx.arc(x,y,4,0,Math.PI*2);ctx.fill();if(e.kind==='entry'||e.kind==='exit'||e===selected)text(e.kind==='exit'?e.reason.toUpperCase():e.kind.toUpperCase(),x+6,y-7,colors[e.kind])}}
 for(const m of marks){if(m.created>at)continue;if(m.kind==='level')level(m.price,'Manual','#c7a0f9',m.i);else if(m.kind==='trend'&&m.i2<=at){line(px(m.i),py(m.price),px(m.i2),py(m.price2),'#c7a0f9',2)}}
 if(firstPoint&&mode==='trend'){ctx.fillStyle='#c7a0f9';ctx.beginPath();ctx.arc(px(firstPoint.i),py(firstPoint.price),4,0,7);ctx.fill()}
 if(hover&&hover.x>=L&&hover.x<=R&&hover.y>=T&&hover.y<=B){line(L,hover.y,R,hover.y,'#91a2b9',1,[2,4]);line(hover.x,T,hover.x,B,'#91a2b9',1,[2,4])}
 ctx.restore();
 for(let j=0;j<=6;j++){const p=hi-(hi-lo)*j/6;text(fmt(p),R+8,T+(B-T)*j/6+4)}
 // Avoid stacked labels: resolve visual collisions without changing actual line positions.
 let lastY=-Infinity;for(const a of labels.sort((a,b)=>py(a.p)-py(b.p))){const y=Math.min(B,Math.max(py(a.p),lastY+12));text(a.label+' '+fmt(a.p),R-5,y-2,a.col,'right');lastY=y}
 const vmax=Math.max(1,...groups.map(g=>g.vol));for(const g of groups){const v=30*g.vol/vmax;ctx.fillStyle=g.c>=g.o?'#296c60':'#7b4551';ctx.fillRect(px(g.a)-step*.29,volBase-v,Math.max(1,step*.58),v)}
 for(let n=0;n<groups.length;n+=Math.max(1,Math.floor(span/7))){const g=groups[n];text(stamp(g.a).slice(5),px(g.a),H-7,'#91a2b9','center')}
 text('VOL',L,volBase-35);const current=data.candles[at][3];line(L,py(current),R,py(current),'#91a2b9',1,[2,4]);text(fmt(current),R+8,py(current)+4,'#e7edf5');
}
canvas.addEventListener('pointermove',e=>{const r=canvas.getBoundingClientRect();hover={x:e.clientX-r.left,y:e.clientY-r.top};paint(revealed())});canvas.addEventListener('pointerleave',()=>{hover=null;paint(revealed())});
canvas.addEventListener('click',e=>{if(!data||!geom)return;const r=canvas.getBoundingClientRect(),x=e.clientX-r.left,y=e.clientY-r.top,g=geom;if(x<g.L||x>g.R||y<g.T||y>g.B)return;const i=Math.min(at,Math.max(g.start,(g.firstGroup+Math.floor((x-g.L)/g.step))*g.tf)),price=Math.round((g.hi-(y-g.T)*(g.hi-g.lo)/(g.B-g.T))*100)/100;if(mode==='level'){marks.push({kind:'level',i,price,created:at});saveMarks();setMode('level')}else if(mode==='trend'){if(!firstPoint){firstPoint={i,price};$('drawhint').textContent='Click the trendline endpoint.'}else{marks.push({kind:'trend',i:firstPoint.i,price:firstPoint.price,i2:i,price2:price,created:at});saveMarks();setMode('trend')}}else{const near=revealed().filter(v=>Number.isFinite(v.price)&&Math.abs(g.px(v.i)-x)<10&&Math.abs(g.py(v.price)-y)<14).at(-1);if(near)selected=near}render()});
window.addEventListener('keydown',e=>{if(e.target.matches('input,select,button'))return;if(e.code==='Space'){e.preventDefault();play()}if(e.key==='ArrowRight'){stop();setAt(at+Number($('tf').value))}if(e.key==='ArrowLeft'){stop();setAt(at-Number($('tf').value))}if(e.key==='Escape'&&mode)setMode(mode)});
new ResizeObserver(()=>paint(revealed())).observe(canvas);
async function loadMonth(month){stop();try{const r=await fetch('../results/'+month+'.json');if(!r.ok)throw Error('Month not generated');load(await r.json())}catch(e){$('status').textContent=e.message+' — generate the month or open a replay JSON manually.'}}
$('month').onchange=()=>loadMonth($('month').value);
const query=new URLSearchParams(location.search).get('data');if(query&&/^\.\.\/results\/2026-(0[7-9]|1[01])\.json$/.test(query))fetch(query).then(r=>{if(!r.ok)throw Error('Replay file not found');return r.json()}).then(load).catch(e=>$('status').textContent=e.message+' — open a replay file manually.');else render();
