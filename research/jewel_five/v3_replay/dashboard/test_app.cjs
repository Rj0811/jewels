// Deterministic UI model test, no browser dependency; actual smoke test separate.
const fs=require('fs'),vm=require('vm'),assert=require('node:assert/strict'),path=require('path');
const nodes=new Map(),storage=new Map(),handlers={};
const context2d=new Proxy({}, {get:(t,k)=>t[k]||(()=>{}),set:(t,k,v)=>(t[k]=v,true)});
function element(id){return {id,value:({variant:'confirmed_flow',tf:'1',speed:'5',eventFilter:'all'})[id]||'',checked:true,textContent:'',style:{},classList:{toggle(){}},children:[],getContext:()=>context2d,getBoundingClientRect:()=>({width:1000,height:540,left:0,top:0}),addEventListener(k,fn){handlers[id+':'+k]=fn},append(...a){this.children.push(...a)},replaceChildren(){this.children=[]}}}
const sandbox={document:{getElementById:id=>{if(!nodes.has(id))nodes.set(id,element(id));return nodes.get(id)},createElement:tag=>element(tag)},window:{devicePixelRatio:1,addEventListener(){}},ResizeObserver:class{observe(){}},localStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v)},location:{search:''},URLSearchParams,setInterval:()=>1,clearInterval(){},console};
vm.createContext(sandbox);vm.runInContext(fs.readFileSync(path.join(__dirname,'app.js'),'utf8'),sandbox);
const bundle={schema:1,symbol:'XAUUSDT',month:'2026-11',start:1793491200,interval:60,candles:Array.from({length:180},()=>[100,103,97,101,10,0]),levels:Array.from({length:180},()=>[105,95,104,96,103,97]),level_names:['PDH','PDL','AH','AL','HH','HL'],variants:{confirmed_flow:{events:[{i:70,kind:'sweep',side:1,id:'one',price:98},{i:75,kind:'entry',side:1,id:'one',price:100,stop:95,tp1:105,tp2:110},{i:80,kind:'tp1',side:1,id:'one',price:105,ctc:100.1},{i:90,kind:'exit',side:1,id:'one',price:110,net:5,reason:'tp2'}]},confirmed_no_flow:{events:[]}}};
sandbox.bundle=bundle;
const run=s=>vm.runInContext(s,sandbox);
run('load(bundle)');assert.equal(run('revealed().length'),0);assert.equal(nodes.get('count').textContent,0);
run('setAt(75)');assert.equal(run('revealed().length'),2);assert.equal(nodes.get('position').textContent,'Long');assert.equal(nodes.get('count').textContent,0);
run('setAt(90)');assert.equal(nodes.get('count').textContent,1);assert.equal(nodes.get('pnl').textContent,'5.00');
run("setMode('level')");handlers['chart:click']({clientX:200,clientY:200});assert.equal(run('marks.length'),1);assert.equal(run('marks[0].created'),90);
run('setAt(0)');assert.equal(run('revealed().length'),0);assert.equal(nodes.get('count').textContent,0);assert.equal(nodes.get('events').children.length,0);
console.log('Dashboard state and no-future-event checks passed');
