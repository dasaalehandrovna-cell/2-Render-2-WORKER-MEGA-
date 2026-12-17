from pathlib import Path
from playwright.sync_api import sync_playwright
p=Path(__file__).resolve().parent/'mini_assets'
html=p.joinpath('index.html').read_text().replace('{{MINI_CSS}}',p.joinpath('style.css').read_text()).replace('<script src="https://telegram.org/js/telegram-web-app.js"></script>','').replace('<script src="/mini/app.js" defer></script>','')
with sync_playwright() as pw:
    b=pw.chromium.launch(executable_path='/usr/bin/chromium',headless=True,args=['--no-sandbox']);page=b.new_page(viewport={'width':390,'height':844});errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
    page.set_default_timeout(2500);page.set_content(html);page.add_script_tag(content=p.joinpath('app.js').read_text());page.evaluate('''() => {ready=true;today='2026-12-17';options('chat',[['123','Личный']],'123');options('currency',[['ARS','ARS'],['USD','USD']],'ARS');$('day').value='2026-12-17';syncDatePicker();for(const id of controls)$(id).disabled=false;window.calls=[];api=async body=>{calls.push(body);if(body.action==='calendar_days')return {currency_days:['2026-12-17'],activity:{'2026-12-17':body.currency==='ARS'?'both':'income'}};if(body.action==='google')return {modes:[{id:1,enabled:true},{id:2,enabled:true},{id:3,enabled:false}],links:[],display:{people:1,thousands:false},visual_styles:['Стиль'],visual_style:0,status:{},owner:true,text:'Google'};if(body.action==='form_begin')return {form_ticket:'test',form_expires:0};return {notice:'OK'};};}''')
    page.locator('#day-picker').click();page.locator('.calendar-day.activity-both.current').wait_for();assert page.get_by_label('Месяц и год').count()==1
    page.get_by_role('button',name='Закрыть').click();page.locator('#calendar').click();page.locator('.calendar-day.activity-both.current').wait_for();assert page.get_by_label('Месяц и год').count()==0
    page.get_by_role('button',name='Закрыть').click();page.evaluate("$('currency').value='USD'");page.locator('#day-picker').click();page.locator('.calendar-day.activity-income.current').wait_for();page.get_by_role('button',name='Закрыть').click()
    page.evaluate("showSection('google')");page.get_by_role('button',name='2 · По статьям',exact=True).click();assert page.locator('.google-period').count()==1
    page.locator('.google-period select').first.select_option('weekday');page.locator('.google-period select').nth(1).select_option('0');page.locator('.google-period select').nth(2).select_option('1');assert page.locator('.google-period .hint').first.inner_text()=='2026-12-14 — 2026-12-15'
    page.get_by_role('button',name='‹ Предыдущий').click();assert page.locator('.google-period .hint').first.inner_text()=='2026-12-07 — 2026-12-08'
    page.get_by_role('button',name='Сформировать / обновить отчёт').click();page.get_by_role('button',name='Сформировать',exact=True).click();page.wait_for_function("calls.some(x=>x.action==='google_period'&&x.week_start===0&&x.week_end===1&&x.report_day==='2026-12-10')")
    page.get_by_role('button',name='1 · Обычные отчёты',exact=True).click();page.locator('.google-period select').first.select_option('custom');page.locator('.google-period input[type=date]').nth(1).fill('2026-12-01');page.locator('.google-period input[type=date]').nth(2).fill('2026-12-03');page.get_by_role('button',name='Сформировать отчёт').click();page.get_by_role('button',name='Сформировать',exact=True).click();page.wait_for_function("calls.some(x=>x.action==='google_report'&&x.start==='2026-12-01'&&x.end==='2026-12-03')")
    assert page.evaluate("$('day').value")=='2026-12-17'
    for label in ['3 · TECH','Автоматизация','Оформление','Подключение и диагностика','Обзор']:
        page.get_by_role('button',name=label,exact=True).click();assert page.locator('.google-content h2').inner_text()==label
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth');assert not errors,errors
    b.close();print('Browser: two calendars, currency, seven Google screens, weekday/custom periods, original date unchanged — PASS')
