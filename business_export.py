"""Independent streaming business exports; bot dependencies passed explicitly."""
import csv
import gzip
import io
import re
import tempfile
from contextlib import closing
from pathlib import Path

def export_csv(bot,cid):
    # Only executed by owner explicitly; cursor streams rows (no list of all records).
    with tempfile.TemporaryDirectory(prefix='finance_export_') as tmp:
        path=Path(tmp)/'finance.csv.gz'
        with closing(bot.STORE.connect(cid)) as db,gzip.open(path,'wb',compresslevel=6) as comp:
            wrapper=io.TextIOWrapper(comp,encoding='utf-8',newline='',write_through=True)
            writer=csv.writer(wrapper)
            writer.writerow(['uid','event_key','day_key','currency','amount_minor','note','ambiguous','source_message_id','created_at','category','origin_chat_id','origin_uid'])
            cur=db.execute('''SELECT l.uid,l.event_key,l.day_key,l.currency,l.amount_minor,l.note,
                l.ambiguous,l.source_message_id,l.created_at,COALESCE(c.name,''),
                l.origin_chat_id,l.origin_uid
                FROM ledger l LEFT JOIN categories c ON l.category_id=c.id ORDER BY l.id''')
            for item in cur:
                writer.writerow(list(item))
            wrapper.flush()
            wrapper.detach()
        if path.stat().st_size>40*1024*1024:
            raise ValueError('Архив больше безопасного лимита 40 МиБ; нужен отдельный экспорт по диапазонам.')
        bot.TG.send_document_from_path(cid,f'finance_chat_{cid}_{bot.today()}.csv.gz',path,caption='Экспорт построчных финансов (CSV.GZ)')



def export_business_archive(bot,cid,uid):
    """Explicit private export; never send another tenant's data to a group."""
    if int(cid)<=0 or int(cid)!=int(uid):
        bot.safe_call('sendMessage',{'chat_id':cid,'text':'Полный экспорт доступен только в личном чате с ботом.'})
        return False
    cid=int(cid);root=Path(bot.STORE.root)
    is_system=bot.system_owner(uid)
    owners=bot.system_owner_ids() if is_system else {cid}
    owned=set(owners)
    for folder in root.glob('chat_*'):
        match=re.fullmatch(r'chat_(-?\d+)',folder.name)
        if not match or folder.is_symlink() or not folder.is_dir():continue
        other=int(match.group(1))
        if other<0 and bot.can_manage(other,cid,'group'):owned.add(other)
    status='not_configured';remote=[]
    if bot.reminders.configured() or bot.MEGA.enabled:
        from reminder_backup import operate,CHAT
        from mega_restore_v275 import _run
        if not bot.OWNER_ID or not bot.MEGA.enabled or bot.MEGA._rclone_env is None or not bot.MEGA.remote_dir:
            if bot.reminders.configured():raise bot.restore.RestoreError('Напоминалка: MEGA недоступна; полный экспорт не выполнен.')
        else:
            # Read-only discovery: no remote mkdir, upload or compaction during export.
            path=f'finance24:{bot.MEGA.remote_dir}/reminders_v1/{int(bot.OWNER_ID)}'
            raw=_run(bot.MEGA,['lsf','--dirs-only','--max-depth','1',path],missing_ok=True,limit=4*1024*1024)
            names=[x.strip().rstrip('/') for x in raw.splitlines() if x.strip()]
            if any(not CHAT.fullmatch(x) for x in names) or len(set(names))!=len(names):raise bot.restore.RestoreError('Некорректный каталог напоминаний.')
            remote=sorted(int(x) for x in names if int(x) in owned or (int(x)<0 and bot.can_manage(int(x),cid,'group')))
            owned.update(remote);status='verified_mega'
    def reminder_rows():
        for other in remote:
            result=operate(bot.MEGA,int(bot.OWNER_ID),{'action':'restore','chat_id':other})
            if result.get('failed') or not isinstance(result.get('events'),list):raise bot.restore.RestoreError('Не удалось проверить напоминания.')
            yield other,result['events']
    with tempfile.TemporaryDirectory(prefix='business_export_') as tmp:
        path=Path(tmp)/'business.zip'
        count=bot.restore.export_business(root,path,owned,reminder_rows=reminder_rows(),reminder_status=status)
        caption=f'Экспорт бизнес-данных · модулей/файлов: {count}. '+('Напоминания: последняя подтверждённая копия MEGA.' if status=='verified_mega' else 'Напоминалка не подключена; в архиве её нет.')
        if is_system and (not bot.system_private(cid,uid) or bot.system_owner_ids()!=owners):
            raise bot.restore.RestoreError('Состав владельцев изменился. Повторите экспорт.')
        bot.TG.send_document_from_path(cid,f'Pereprava_business_{bot.today()}.zip',path,caption=caption)
    return True

