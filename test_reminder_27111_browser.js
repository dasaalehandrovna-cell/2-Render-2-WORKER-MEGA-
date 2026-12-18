const {chromium}=require('playwright'),fs=require('fs'),path=require('path'),assert=require('assert');
(async()=>{
 const dir=path.join(__dirname,'mini_assets');
 const html=fs.readFileSync(path.join(dir,'index.html'),'utf8').replace('{{MINI_CSS}}',fs.readFileSync(path.join(dir,'style.css'),'utf8')).replace('<script src="https://telegram.org/js/telegram-web-app.js"></script>','').replace('<script src="/mini/app.js" defer></script>','');
 const browser=await chromium.launch({executablePath:'/usr/bin/chromium',headless:true,args:['--no-sandbox']});
 try {
 const p=await browser.newPage({viewport:{width:390,height:844}}),errors=[];p.on('pageerror',e=>errors.push(String(e)));p.setDefaultTimeout(3500);
 await p.setContent(html);await p.addScriptTag({content:fs.readFileSync(path.join(dir,'app.js'),'utf8')});
 await p.evaluate(()=>{ready=true;today='2026-12-17';options('chat',[['123','Личный']],'123');options('currency',[['ARS','ARS']],'ARS');$('day').value=today;syncDatePicker();for(const id of controls)$(id).disabled=false;
 window.calls=[];window.rows=[{id:'a'.repeat(24),text:'Проверить насос',enabled:1,completed:0,interval:30,start_date:today,end_date:'',start_hour:8,end_hour:22,next_at:'2026-12-17T20:00:00-03:00',revision:7,settings_revision:'test',targets:['123'],recipient_count:1}];
 api=async body=>{calls.push(body);if(body.action==='form_begin')return {kind:'reminder',form_ticket:'mock',form_expires:0};if(body.action==='reminder_state'){const r=rows[0];if(body.state==='done'){r.completed=1;r.enabled=0;r.next_at='';}else if(body.state==='on'){r.completed=0;r.enabled=1;}else if(body.state==='snooze')r.next_at='2026-12-17T20:30:00-03:00';return {notice:'OK'};}
 if(body.action==='reminder_list'){const r=rows[0],kind=r.completed?'done':r.enabled?'active':'paused',counts={all:1,active:0,paused:0,done:0};counts[kind]=1;return {rows:body.status==='all'||body.status===kind?rows:[],counts,targets_allowed:['123'],page:0,more:false};}return {notice:'OK'};};});
 await p.evaluate(()=>showSection('reminder'));await p.getByRole('button',{name:'Активные · 1',exact:true}).click();
 await p.getByRole('button',{name:'◷ Отложить',exact:true}).click();await p.locator('dialog select').selectOption('30');await p.getByRole('button',{name:'Отложить',exact:true}).click();
 await p.waitForFunction(()=>calls.some(x=>x.action==='reminder_state'&&x.state==='snooze'&&x.minutes===30));
 await p.getByRole('button',{name:'✓ Выполнить',exact:true}).click();await p.getByRole('button',{name:'✓ Выполнить',exact:true}).last().click();
 await p.getByRole('button',{name:'Выполненные · 1',exact:true}).click();await p.locator('.reminder-status.done').waitFor();
 assert(await p.evaluate(()=>calls.some(x=>x.state==='done'&&x.form_ticket==='mock'&&x.settings_revision==='test')));assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));assert.deepStrictEqual(errors,[]);
 console.log('Chromium 390px: status filter, snooze, completion, form ticket, no horizontal overflow — PASS');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1)});
