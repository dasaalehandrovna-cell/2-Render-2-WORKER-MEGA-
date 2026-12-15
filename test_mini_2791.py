"""Journal preset independence, reserve parity, and bounded running balances."""
import pytest
import mini_app
from finance_parser import Transaction
from test_mini_2787 import shared,api,ACC,VIEW,OTHER,U,G,DAY
from test_mini_2782 import local


def test_views_and_flags_independent(shared):
    original=api(ACC,'day')
    for view in mini_app.JOURNAL_VIEWS:
        saved=api(ACC,'mini_view_set',key='journal_view',value=view)['appearance']
        assert saved['journal_view']==view
        for preset in mini_app.VIEW_PRESETS:
            data=api(ACC,'mini_view_set',key='preset',value=preset)['appearance']
            assert data['journal_view']==view
        day=api(ACC,'day');assert day['rows']==original['rows'] and day['summary']==original['summary']
        assert api(VIEW,'day')['appearance']['journal_view']=='classic'
    for key,default in mini_app.JOURNAL_FLAGS.items():
        for value in (True,False):
            assert api(ACC,'mini_view_set',key=key,value=value)['appearance'][key] is value
        with pytest.raises(ValueError):api(ACC,'mini_view_set',key=key,value='true')
    with pytest.raises(ValueError):api(ACC,'mini_view_set',key='journal_view',value='unknown')
    with pytest.raises(PermissionError):api(OTHER,'mini_view_set',key='journal_view',value='classic')
    assert api(VIEW,'mini_view_set',key='journal_view',value='running')['appearance']['journal_view']=='running'


def test_reserve_exact_and_currency_scoped(shared):
    s,_,_=shared
    s.add_transaction(G,'plus',DAY,Transaction(10200,'ARS','income',False),0)
    s.add_transaction(G,'usd',DAY,Transaction(5000,'USD','income',False),0)
    s.reserve_replace(G,'ARS',[('one',3000),('two',2000)])
    for preset in mini_app.VIEW_PRESETS:
        api(ACC,'mini_view_set',key='preset',value=preset)
        r=api(ACC,'day')['reserve'];assert r=={'enabled':True,'target':'5000','effective':'5000','available':'5000'}
    assert api(VIEW,'day',currency='USD')['reserve']['available']=='5000'
    s.reserve_replace(G,'ARS',[('large',15000)])
    assert api(ACC,'day')['reserve']=={'enabled':True,'target':'15000','effective':'10000','available':'0'}
    s.add_transaction(G,'negative',DAY,Transaction(-12000,'ARS','expense',False),0)
    assert api(ACC,'day')['reserve']=={'enabled':True,'target':'15000','effective':'0','available':'-2000'}
    s.set_reserve_enabled(G,'ARS',False)
    assert api(ACC,'day')['reserve']=={'enabled':False,'target':'0','effective':'0','available':'-2000'}


def test_running_balance_both_orders_and_pages(shared):
    s,_,_=shared
    s.add_transaction(G,'opening','2026-12-11',Transaction(10000,'ARS','opening',False),0)
    for i in range(65):s.add_transaction(G,'run'+str(i),DAY,Transaction(i-30,'ARS','row',False),0)
    by_uid={}
    for order in ('oldest','newest'):
        api(ACC,'mini_view_set',key='order',value=order)
        api(ACC,'mini_view_set',key='journal_view',value='running')
        rows=[]
        for page in range(3):rows.extend(api(ACC,'day',page=page)['rows'])
        assert len(rows)==66 and len({r['uid'] for r in rows})==66
        chronological=rows if order=='oldest' else rows[::-1]
        balance=10000
        for r in chronological:
            balance+=int(r['amount']);assert int(r['after'])==balance
            assert r['created_at']
        assert balance==int(api(ACC,'day')['summary']['closing'])
        if by_uid:assert by_uid=={r['uid']:r['after'] for r in rows}
        by_uid={r['uid']:r['after'] for r in rows}
