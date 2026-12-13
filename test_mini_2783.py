from unittest.mock import Mock
import pytest
import bot, mini_app, ui
from finance_business import parse_financial_message
from test_mini_2782 import local, message, send, U,G,D,DAY
from forwarding_sql import ForwardEngine


def api(action,**p):
    cid=p.get('chat',U)
    if action in mini_app.FORM_KINDS:
        f=mini_app.form_begin(bot,U,cid,mini_app.FORM_KINDS[action]);p.update(form_ticket=f['form_ticket'],form_expires=f['expires'])
    return mini_app.data(bot,U,{'action':action,'day':DAY,'currency':'ARS',**p})

def edit(msg):bot._handle_update({'edited_message':msg})

def test_source_parsing_matches_app(local):
    s,_,_=local
    for i,raw in enumerate(['продукты 1.234,56 потом 7','+20 USD','возврат 15', 'чек:($1.234,56)', '0', 'текст без цифр','1:566'],1):
        expected=parse_financial_message(raw)
        if not expected:
            with pytest.raises(ValueError):api('parse_text',text=raw)
            continue
        t=expected[0];p=api('parse_text',text=raw)
        assert p==dict(amount=str(t.amount_minor),currency=t.currency,note=t.note,ambiguous=t.ambiguous)
        api('create',text=raw,request_id=f'{i:032x}')
        rec=s.transaction_by_key(U,f'web:{U}:{i:032x}')
        assert (rec['amount_minor'],rec['currency'],rec['note'],bool(rec['ambiguous']))==(t.amount_minor,t.currency,t.note,t.ambiguous)

def test_native_edit_uid_and_revision_currency(local,monkeypatch):
    s,receipt,_=local;monkeypatch.setattr(bot,'_schedule_link_change',Mock())
    send(message('-100 USD обед',11));old=s.transaction_by_key(U,f'tg:{U}:11')
    edit(message('-125 обед 2',11));new=s.transaction_by_key(U,f'tg:{U}:11')
    assert (new['uid'],new['revision'],new['currency'],new['amount_minor'],new['note'])==(old['uid'],old['revision']+1,'USD',-12500,'обед 2')
    edit(message('-125 обед 2',11));assert s.transaction_by_key(U,f'tg:{U}:11')['revision']==new['revision']
    assert s.verify_finance(U)['ok']
    edit(message('суммы больше нет',11));assert not s.transaction_by_key(U,f'tg:{U}:11');assert s.verify_finance(U)['ok']

def test_native_edit_forwarded_copy(local,monkeypatch):
    s,_,_=local;rules=bot.tenant_rules(U);rules.remember(U,'private','private');rules.remember(D,'dest','supergroup');rules.set_route(U,D,'finance',True)
    tg=Mock();tg.call.return_value={'message_id':88};engine=ForwardEngine(rules,s,tg)
    monkeypatch.setattr(engine,'schedule',lambda msg,tx,day,*,routes:[engine.deliver(msg,r,tx,day) for r in routes]);monkeypatch.setattr(bot,'chat_engine',lambda cid:engine)
    monkeypatch.setattr(bot,'_schedule_link_change',lambda src,mid,tx,day,delete=False,**kw:engine.propagate_finance_change(src,mid,tx,day,delete,source_backed=kw.get('source_backed',False)))
    send(message('100 ARS продукты',12,forward_origin={'type':'user'}));old=s.transaction_by_key(D,f'fwd:{U}:12:{D}')
    edit(message('120 ARS продукты',12,forward_origin={'type':'user'}));new=s.transaction_by_key(D,f'fwd:{U}:12:{D}')
    assert new['uid']==old['uid'] and new['amount_minor']==-12000 and new['revision']>old['revision']

def test_draft_roundtrip_and_stale(local,monkeypatch):
    s,receipt,_=local;send(message('100 ARS еда',13));r=s.transaction_by_key(U,f'tg:{U}:13')
    tg=Mock(return_value={'message_id':90});monkeypatch.setattr(bot,'safe_call',tg);monkeypatch.setattr(bot,'_schedule_link_change',Mock())
    api('telegram_edit',uid=r['uid'],revision=r['revision']);draft=tg.call_args.args[1]['reply_markup']['inline_keyboard'][0][0]['copy_text']['text'];assert draft==ui.record_edit_draft(r)
    corrected=draft.replace('-100 ','+120 ',1);send(message(corrected,14));new=s.transaction_by_key(U,f'tg:{U}:13')
    assert new['uid']==r['uid'] and new['amount_minor']==12000 and new['revision']==r['revision']+1
    assert not s.transaction_by_key(U,f'tg:{U}:14')
    send(message(corrected,14));edit(message('999',14));assert not s.transaction_by_key(U,f'tg:{U}:14')
    with pytest.raises(ValueError):api('telegram_edit',uid=r['uid'],revision=r['revision'])
    assert s.verify_finance(U)['ok']

def test_text_edit_preserves_note_and_revision(local,monkeypatch):
    s,_,_=local;send(message('100 ARS еда 2',15));r=s.transaction_by_key(U,f'tg:{U}:15');monkeypatch.setattr(bot,'_schedule_link_change',Mock())
    assert api('parse_text',uid=r['uid'],revision=r['revision'],text='-120 ARS магазин 2')['note']=='магазин 2'
    api('edit',uid=r['uid'],revision=r['revision'],text='-120 ARS магазин 2');assert s.transaction_by_key(U,f'tg:{U}:15')['note']=='магазин 2'
    with pytest.raises(ValueError):api('edit',uid=r['uid'],revision=r['revision'],text='-300 ARS')

def test_group_draft_target_and_access(local,monkeypatch):
    s,_,_=local;rules=bot.tenant_rules(U);rules.remember(U,'private','private');bot.tenant_directory().claim(G,U,rules);rules.remember(G,'group','supergroup');send(message('50 ARS',16,G,U));r=s.transaction_by_key(G,f'tg:{G}:16')
    tg=Mock(return_value={'message_id':90});monkeypatch.setattr(bot,'safe_call',tg);monkeypatch.setattr(bot,'_schedule_link_change',Mock())
    api('telegram_edit',chat=G,uid=r['uid'],revision=r['revision']);draft=tg.call_args.args[1]['reply_markup']['inline_keyboard'][0][0]['copy_text']['text'];assert f':{G}\n' in draft
    send(message(draft.replace(str(G),str(D)),17));assert s.transaction_by_key(G,f'tg:{G}:16')['amount_minor']==-5000
    send(message(draft.replace('-50 ','-60 ',1),18));assert s.transaction_by_key(G,f'tg:{G}:16')['amount_minor']==-6000
    assert not s.transaction_by_key(U,f'tg:{U}:18')
    edit(message('80 ARS',16,G,999));assert s.transaction_by_key(G,f'tg:{G}:16')['amount_minor']==-6000

def test_forwarded_draft_and_expiry(local,monkeypatch):
    s,_,_=local;send(message('90 ARS',19));r=s.transaction_by_key(U,f'tg:{U}:19');monkeypatch.setattr(bot,'safe_call',Mock(return_value={'message_id':90}))
    api('telegram_edit',uid=r['uid'],revision=r['revision']);draft=ui.record_edit_draft(r)
    send(message(draft,20,forward_origin={'type':'user'}));assert not s.transaction_by_key(U,f'tg:{U}:20')
    s.set_state(U,U,'mini_record_change',catid=U,record_uid=r['uid'],record_revision=r['revision'],state_currency='ARS',deadline=1)
    send(message(draft.replace('-90 ','-99 ',1),21));assert s.transaction_by_key(U,f'tg:{U}:19')['amount_minor']==-9000
    assert not s.transaction_by_key(U,f'tg:{U}:21')
