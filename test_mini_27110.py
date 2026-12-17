from unittest.mock import Mock
import pytest
import bot, mini_app, google_menu as gm
from test_mini_2782 import local,U,G,DAY
from test_mini_2787 import api

@pytest.mark.parametrize('kind,day,extra,expected',[
    ('week','2026-12-17',{},('2026-12-14','2026-12-20')),
    ('thu','2026-12-17',{},('2026-12-17','2026-12-23')),
    ('weekday','2026-12-17',{'week_start':0,'week_end':1},('2026-12-14','2026-12-15')),
    ('weekday','2027-01-01',{'week_start':3,'week_end':2},('2026-12-31','2027-01-06')),
    ('weekday','2026-12-17',{'week_start':3,'week_end':3},('2026-12-17','2026-12-17')),
    ('prev_month','2027-01-01',{},('2026-12-01','2026-12-31')),
    ('month','2028-02-17',{},('2028-02-01','2028-02-29')),
    ('yesterday','2027-01-01',{},('2026-12-31','2026-12-31')),
    ('custom','2026-12-17',{'start':'2026-11-30','end':'2026-12-02'},('2026-11-30','2026-12-02')),
    ('all','2026-12-17',{},('0001-01-01','9999-12-31')),
])
def test_period(kind,day,extra,expected):
    assert mini_app.google_report_period(gm,{'kind':kind,'report_day':day,**extra},DAY)[2:]==expected

@pytest.mark.parametrize('bad',[{'kind':'weekday','week_start':7,'week_end':1},{'kind':'weekday','week_start':False,'week_end':1},{'kind':'custom','start':'2026-12-05','end':'2026-12-04'},{'kind':'other'}])
def test_bad_period(bad):
    with pytest.raises(ValueError):mini_app.google_report_period(gm,bad,DAY)

def test_both_lanes_use_selected_period(local,monkeypatch):
    bot.system_routes().remember(U,'Owner','private')
    monkeypatch.setattr(gm,'target',lambda *args:'sheet')
    monkeypatch.setattr(gm,'mode_guard',lambda *args:None)
    client=Mock();client.publish.return_value='https://docs.google.com/spreadsheets/d/example';monkeypatch.setattr(gm.gs,'Client',lambda:client)
    rows=Mock(return_value=[]);monkeypatch.setattr(gm.gs,'report_rows',rows)
    monkeypatch.setattr(gm,'_run',lambda bot,cid,job,*args,**kwargs:job())
    from google_weekly import sync_period
    import google_weekly
    sync=Mock(return_value=['https://docs.google.com/spreadsheets/d/example']);monkeypatch.setattr(google_weekly,'sync_period',sync)
    p={'kind':'weekday','report_day':'2026-12-17','week_start':0,'week_end':1}
    api(U,'google_report',U,**p);assert rows.call_args.args[-2:]==('2026-12-14','2026-12-15')
    api(U,'google_period',U,style=0,**p);assert sync.call_args.args[4:6]==('2026-12-14','2026-12-15');assert not sync.call_args.kwargs['weekly']
    api(U,'google_period',U,style=0,kind='thu',report_day='2026-12-17');assert sync.call_args.kwargs['weekly']
    with pytest.raises(PermissionError):api(U,'google_report',G,**p)
