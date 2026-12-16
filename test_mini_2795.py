import bot, mini_app
from finance_parser import Transaction
from test_mini_2782 import local,U,G,D,DAY
from test_mini_2787 import api
from test_mini_2785 import archive

def test_group_restore_only_fo(local,tmp_path):
    s,_,_=local;rules=bot.tenant_rules(U);rules.remember(U,'owner','private');bot.tenant_directory().claim(G,U,rules);rules.remember(G,'FO','supergroup')
    s.add_transaction(G,'old',DAY,Transaction(20,'ARS','old',False),0)
    s.add_transaction(U,'keep',DAY,Transaction(20,'ARS','keep',False),0)
    stage,f=archive(tmp_path,s);target=stage.parent/f'{U}_{G}_{"d"*32}';stage.rename(target)
    p=mini_app.restore_preview(bot,U,G,'d'*32,target/'upload.zip')
    assert p['selected_allowed'] and p['selected_records']==1
    r=api(U,'restore_direct_selected',G,**p)
    assert r['chat_count']==1 and r['records']==1 and r['restored_chat_rows']=={str(G):1}
    assert s.transaction_by_key(G,'restored') and not s.transaction_by_key(G,'old')
    assert s.transaction_by_key(U,'keep') and not s.transaction_by_key(U,'new')
