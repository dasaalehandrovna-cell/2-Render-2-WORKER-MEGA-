from pathlib import Path
from playwright.sync_api import sync_playwright
p=Path(__file__).resolve().parent/'mini_assets'
html=p.joinpath('index.html').read_text().replace('{{MINI_CSS}}',p.joinpath('style.css').read_text()).replace('<script src="https://telegram.org/js/telegram-web-app.js"></script>','').replace('<script src="/mini/app.js" defer></script>','')
with sync_playwright() as pw:
    b=pw.chromium.launch(executable_path='/usr/bin/chromium',headless=True,args=['--no-sandbox']);page=b.new_page(viewport={'width':390,'height':844});errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
    page.set_content(html);page.evaluate("window.Telegram={WebApp:{initData:'',ready(){},expand(){},sendData(v){window.sent=v;}}}");page.add_script_tag(content=p.joinpath('app.js').read_text())
    page.get_by_role('button',name='Получить кнопку полного приложения').click();assert page.evaluate('window.sent')=='mini_open'
    page.evaluate('''() => {ready=true;today='2026-12-17';options('chat',[['123','Личный']],'123');options('currency',[['ARS','ARS'],['USD','USD']],'ARS');$('day').value='2026-12-16';api=async (body)=>({month:body.month,currency_days:body.currency==='ARS'?['2026-12-16','2026-12-17','2026-12-18']:['2026-12-16'],activity:body.currency==='ARS'?{'2026-12-16':'both','2026-12-17':'income','2026-12-18':'expense'}:{'2026-12-16':'income'}});openCalendar();}''')
    page.locator('.calendar-day.activity-both.current').wait_for();assert page.locator('.calendar-day.activity-income.is-today').count()==1
    assert page.locator('.calendar-day.activity-expense').count()==1
    assert 'conic-gradient' in page.locator('.calendar-day.activity-both').evaluate("e=>getComputedStyle(e,'::after').backgroundImage")
    box=page.locator('.calendar-day.activity-both').bounding_box();assert abs(box['width']-box['height'])<1
    page.screenshot(path='/tmp/mini109_calendar.png')
    page.get_by_role('button',name='Закрыть').click();page.evaluate("$('currency').value='USD';openCalendar()")
    page.locator('.calendar-day.activity-income.current').wait_for();assert page.locator('.calendar-day.activity-both').count()==0
    assert page.locator('.calendar-day.activity-expense').count()==0
    assert not errors,errors
    b.close()
    print('Browser: old-keyboard fallback, current/today, expense/income/both, currency switch — PASS')
