// Test the actual forwardView JS in a minimal DOM harness, with delayed and
// deliberately stale API responses (including one that ignores abort).
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const source=fs.readFileSync(__dirname+'/mini_assets/app.js','utf8');
class Element {
 constructor(tag,text='',cls=''){this.tag=tag;this.textContent=text;this.className=cls;this.children=[];this.style={};this.attrs={};this.value='';this.isConnected=true;}
 append(...children){this.children.push(...children);}
 replaceChildren(...children){for(const c of this.children)c.isConnected=false;this.children=children;}
 setAttribute(k,v){this.attrs[k]=v;}
 removeAttribute(k){delete this.attrs[k];}
}
const extra=new Element('div'),calls=[],pending=[],mutations=[];
const node=(tag,text,cls)=>new Element(tag,text,cls),btn=(text,fn,cls)=>Object.assign(node('button',text,cls),{onclick:fn}),field=(name,x)=>{const l=node('label',name);l.append(x);return l;},line=(...e)=>{const n=node('div');n.append(...e);return n;},choose=(opts,val)=>Object.assign(node('select'),{value:val??opts[0]?.[0]??''}),input=type=>Object.assign(node('input'),{type});
const sc={chat:'1',currency:'ARS',day:'2026-12-19'},ctx={extra,node,btn,field,line,choose,input,scopeSeq:1,section:'forward',forwardPair:null,sameScope:x=>x===sc,AbortController,status:()=>{},mutate:async p=>mutations.push(p),showSection:()=>{},dialog:()=>{},api:(p,signal)=>{calls.push(p);if(!p.source)return Promise.resolve({chats:[{id:'1',title:'A'},{id:'2',title:'B'},{id:'3',title:'C'}],primary:false});return new Promise(resolve=>pending.push({p,signal,resolve}));}};
vm.createContext(ctx);vm.runInContext(source.slice(source.indexOf('async function forwardView('),source.indexOf('async function showSection(')),ctx);
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function answer(item,status){item.resolve({route:{normal_enabled:status==='normal',finance_enabled:status==='finance'},effective:status==='none'?null:{normal_enabled:status==='normal',finance_enabled:status==='finance'},history:[],bot_messages:false});}
function find(n,p){if(p(n))return n;for(const c of n.children){const result=find(c,p);if(result)return result;}return null;}
const get=(n)=>find(extra,x=>x.textContent===n);
const info=()=>find(extra,x=>x.textContent.startsWith('Фактическая связь:'));
(async()=>{
 const opening=ctx.forwardView(sc,1);await tick();assert.equal(pending.length,1);
 assert.deepStrictEqual([pending[0].p.source,pending[0].p.target],['1','2']);answer(pending[0],'normal');await opening;assert(info().textContent.includes('сообщения ВКЛ'));
 const src=find(extra,x=>x.attrs['aria-label']==='Источник'),dst=find(extra,x=>x.attrs['aria-label']==='Получатель'),swap=get('🔄'),manual=get('Показать связь');
 assert(src&&dst&&swap&&manual);
 dst.value='3';const one=dst.onchange();await tick();assert.equal(pending[1].p.target,'3');
 src.value='2';const two=src.onchange();await tick();assert(pending[1].signal.aborted);
 answer(pending[2],'finance');await two;assert(info().textContent.includes('финансы ВКЛ'));
 answer(pending[1],'normal');await one;assert(info().textContent.includes('финансы ВКЛ'));
 swap.onclick();await tick();assert.deepStrictEqual([src.value,dst.value],['3','2']);assert.deepStrictEqual([pending[3].p.source,pending[3].p.target],['3','2']);answer(pending[3],'none');await tick();assert(get('Нет действующего маршрута для этой пары'));
 const refreshed=manual.onclick();await tick();answer(pending[4],'normal');await refreshed;assert(info().textContent.includes('сообщения ВКЛ'));
 src.value='2';await src.onchange();assert(swap.disabled&&manual.disabled);assert(get('Выберите разные чаты.'));assert.equal(pending.length,5);
 assert.deepStrictEqual(mutations,[],'Viewing, changing or swapping must never mutate routing');
 console.log('Forwarding auto preview, immediate change, stale response, swap, manual refresh, same-chat safety: PASS');
})().catch(e=>{console.error(e);process.exit(1)});
