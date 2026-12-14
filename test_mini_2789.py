import pytest
import mini_app
from test_mini_2787 import shared,api,ACC,VIEW,OTHER,U,G,DAY
from test_mini_2782 import local


def test_seven_presets_persist_without_ledger_changes(shared):
    before=api(ACC,'day')
    for preset,layout in mini_app.PRESET_LAYOUT.items():
        saved=api(ACC,'mini_view_set',key='preset',value=preset)['appearance']
        assert saved['preset']==preset and saved['layout']==layout
        day=api(ACC,'day')
        assert day['appearance']==saved
        assert day['rows']==before['rows'] and day['summary']==before['summary']
        assert api(VIEW,'day')['appearance']['preset']=='minimal'
        assert api(ACC,'day',ACC)['appearance']['preset']=='minimal'
    for key,value in [('theme','dark'),('button_size','small'),('button_shape','oval'),('layout','compact')]:
        assert api(ACC,'mini_view_set',key=key,value=value)['appearance'][key]==value
    assert api(ACC,'settings')['appearance']['preset']=='hybrid'
    assert api(ACC,'settings')['appearance']['layout']=='compact'
    assert api(VIEW,'mini_view_set',key='preset',value='enterprise')['appearance']['preset']=='enterprise'
    with pytest.raises(PermissionError):api(VIEW,'create',text='150',request_id='c'*32)
    with pytest.raises(PermissionError):api(OTHER,'mini_view_set',key='preset',value='hybrid')

@pytest.mark.parametrize('key,value',[('preset','invalid'),('theme','blue'),('button_size',True),('button_shape','custom'),('preset',None)])
def test_invalid_appearance(shared,key,value):
    with pytest.raises(ValueError):api(ACC,'mini_view_set',key=key,value=value)


def test_month_balance_series(shared):
    from finance_parser import Transaction
    s,_,_=shared
    s.add_transaction(G,'prev','2026-01-01',Transaction(1000,'ARS','income',False),0)
    s.add_transaction(G,'later','2026-01-03',Transaction(-100,'ARS','expense',False),0)
    result=api(ACC,'month',day='2026-01-03')
    assert [r['balance'] for r in result['series']][:3]==['1000','1000','900']
    assert result['series'][-1]['balance']==result['summary']['closing']
