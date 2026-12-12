"""Finance 2.4.5: validated, additive, idempotent restore with source autodetection.

All parsing of old JSON books is strictly confined to manual restoration.
Never executes SQL from an uploaded database or replaces a live database file.
"""
import csv
import gzip
import hashlib
import io
import json
import os
import re
import sqlite3
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
MAX_UNPACKED_BYTES = 128 * 1024 * 1024
MAX_RECORDS = 150_000
CURRENCY = re.compile(r'^[A-ZА-ЯЁ]{3,8}$')
SINGLE_GZIP_PART = re.compile(r'(?i)\.(?:sqlite3|sqlite|db)\.gz\.part(\d{3})of(\d{3})$')

class RestoreError(ValueError):
    pass


def file_format(filename):
    """Only the extension matters, not the prefix. Multi-part must be assembled."""
    name = Path(filename).name.lower()
    match = SINGLE_GZIP_PART.search(name)
    if match:
        if match.group(1) == match.group(2) == '001':
            return 'sqlite_gz'
        raise RestoreError('Это часть многотомного архива. Соберите все части в один .sqlite3.gz.')
    if re.search(r'\.part\d{3}of\d{3}$', name):
        raise RestoreError('Неподдерживаемая часть архива: требуется целый .sqlite3.gz.')
    if name.endswith(('.sqlite3.gz','.sqlite.gz','.db.gz')):
        return 'sqlite_gz'
    if name.endswith(('.sqlite3','.sqlite','.db')):
        return 'sqlite'
    if name.endswith('.csv.gz'):
        return 'csv_gz'
    # A generic .gz can contain either a real SQLite database or a Finance
    # CSV. The type is decided by checking DECOMPRESSED contents, not the name.
    if name.endswith('.gz'):
        return 'gzip_auto'
    raise RestoreError('Неизвестное расширение. Допустимы .gz (SQLite/финансовый CSV), .sqlite3.gz, .sqlite3.gz.part001of001, .sqlite3, .db, .csv.gz.')


def unpack(source, filename, temp_dir):
    """Decompress to an ephemeral bounded staging file, never into the live database."""
    kind = file_format(filename)
    src = Path(source)
    if not src.is_file() or not 0 < src.stat().st_size <= MAX_ARCHIVE_BYTES:
        raise RestoreError('Размер файла не подходит (допустимо до 50 МБ).')
    dest = Path(temp_dir) / ('restore_' + os.urandom(10).hex() + ('.csv' if kind == 'csv_gz' else '.sqlite3'))
    try:
        with open(dest,'xb') as dst:
            if kind.endswith('_gz') or kind == 'gzip_auto':
                with gzip.open(src,'rb') as input_file:
                    n = 0
                    while True:
                        block = input_file.read(1024 * 1024)
                        if not block:break
                        n += len(block)
                        if n > MAX_UNPACKED_BYTES:
                            raise RestoreError('Несжатый архив больше безопасного лимита 128 МБ.')
                        dst.write(block)
            else:
                with open(src,'rb') as input_file:
                    n = 0
                    while True:
                        block = input_file.read(1024*1024)
                        if not block:break
                        n += len(block)
                        if n>MAX_UNPACKED_BYTES:
                            raise RestoreError('Файл больше безопасного лимита 128 МБ.')
                        dst.write(block)
        if kind == 'gzip_auto':
            # Both allowed payloads are recognized by *content*, with strict
            # financial CSV headers. No arbitrary compressed files accepted.
            with open(dest,'rb') as f:
                prefix = f.read(65536)
            if prefix.startswith(b'SQLite format 3\0'):
                return dest, 'sqlite'
            # Avoid decoding giant/invalid/binary CSV headers. The full CSV
            # parser will revalidate each row before any destination is written.
            first = prefix.splitlines()[0] if prefix else b''
            if first and len(first) <= 16384 and b'\0' not in prefix:
                try:
                    header = next(csv.reader([first.decode('utf-8-sig')]))
                    if {'uid','event_key','day_key','currency','amount_minor','note'} <= set(header):
                        return dest, 'csv'
                except (UnicodeError,csv.Error,StopIteration):
                    pass
            raise RestoreError('Файл .gz распакован, но внутри нет SQLite или финансового CSV. Импорт запрещён.')
        if kind != 'csv_gz':
            with open(dest,'rb') as f:
                if f.read(16) != b'SQLite format 3\0':
                    raise RestoreError('Расширение SQLite есть, но внутри не SQLite.')
        else:
            with open(dest,'rb') as f:
                if not f.read(50):raise RestoreError('Пустой CSV.')
        return dest, ('csv' if kind == 'csv_gz' else 'sqlite')
    except (OSError,EOFError,gzip.BadGzipFile) as ex:
        dest.unlink(missing_ok=True)
        raise RestoreError('Повреждённый архив или ошибка чтения: '+str(ex)[:130]) from ex
    except Exception:
        dest.unlink(missing_ok=True)
        raise


# Older SQLite releases (notably 3.40) reject a legacy expression index using
# the BUILT-IN json_extract() when trusted_schema=OFF. On newer SQLite versions
# the same index can be regarded as innocuous. The archive itself is not broken.
# Compatibility is limited to one verified expression index, in a read-only,
# immutable, query-only connection with NO custom functions/extensions loaded.
_JSON_INDEX_UNSAFE = re.compile(
    r'^malformed database schema \(([^()]{1,150})\) - unsafe use of json_extract\(\)$', re.I
)
_INDEX_DDL = re.compile(r'^\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+', re.I)


def _permit_legacy_json_index(db, error):
    """Narrow SQLite 3.40 compatibility, never a general trusted-schema bypass.

    Returns True only for an existing JSON-expression INDEX; views, triggers,
    generated columns and other functions remain unsupported in this fallback.
    The legacy snapshot is read only with SQL supplied exclusively by this app.
    """
    found = _JSON_INDEX_UNSAFE.fullmatch(str(error))
    if not found:
        return False
    db.execute('PRAGMA trusted_schema=ON')
    index = db.execute('SELECT type,sql FROM sqlite_master WHERE name=?', (found.group(1),)).fetchone()
    if (not index or index['type'] != 'index' or not index['sql']
            or len(index['sql']) > 10000 or not _INDEX_DDL.match(index['sql'])
            or not re.search(r'\bjson_extract\s*\(', index['sql'], re.I)):
        # Do not proceed with trusted schema enabled if the complaint was not
        # exactly an index using the standard SQLite JSON extraction function.
        db.execute('PRAGMA trusted_schema=OFF')
        return False
    # Keep trusted_schema=ON for this one isolated reader: flipping it back
    # makes old SQLite reject the index again on the next SELECT.
    return True


def ro_sqlite(path):
    # Never open a Telegram-supplied database for write; never load extensions,
    # attach other databases, run schema SQL or register application UDFs.
    # immutable=1 deliberately ignores WAL files from the source archive.
    db = sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro&immutable=1', uri=True)
    try:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA trusted_schema=OFF')
        try:
            result = db.execute('PRAGMA quick_check').fetchall()
        except sqlite3.DatabaseError as exc:
            if not _permit_legacy_json_index(db, exc):
                raise
            # Still require the FULL quick_check to pass. Compatibility is NOT
            # permission to import a corrupt or unknown database.
            result = db.execute('PRAGMA quick_check').fetchall()
        if len(result) != 1 or result[0][0] != 'ok':
            raise RestoreError('SQLite не прошла проверку целостности.')
        return db
    except Exception:
        db.close()
        raise


def _safe_date(value):
    if not isinstance(value,str):raise RestoreError('Неизвестная дата финансовой записи.')
    try:
        raw = value.strip()
        if re.fullmatch(r'\d{4}-\d\d-\d\d',raw):day=raw
        elif re.match(r'^\d{4}-\d\d-\d\d',raw):day=raw[:10]
        else:raise ValueError('date')
        date.fromisoformat(day)
        return day
    except ValueError as exc:raise RestoreError('Неверная дата в архиве.') from exc


def _amount_minor(raw, already_minor):
    if isinstance(raw,bool) or raw is None:raise RestoreError('Неверная сумма финансовой записи.')
    try:
        value = Decimal(str(raw)) * (1 if already_minor else 100)
        if not value.is_finite():raise ValueError('not finite')
        result = int(value.quantize(Decimal('1'),rounding=ROUND_HALF_UP))
    except (ValueError, InvalidOperation, TypeError) as exc:
        raise RestoreError('Неверная сумма в архиве.') from exc
    if abs(result) > 10**15:
        raise RestoreError('Слишком большая сумма в архиве.')
    return result


def _validated(cid, uid, key, day, amount, currency, note, ambiguous=0, source_msg=0, created='', category='', origin_chat_id=None, origin_uid=''):
    try:cid = int(cid)
    except (ValueError,TypeError):raise RestoreError('Неверный идентификатор чата в архиве.')
    if cid == 0:raise RestoreError('Неверный идентификатор чата.')
    currency = str(currency).upper().strip()
    if not CURRENCY.fullmatch(currency):raise RestoreError('Неверный код валюты в архиве.')
    if not isinstance(note,str):note = str(note or '')
    if len(note)>4000:raise RestoreError('Слишком длинное описание операции.')
    if not uid or not key:raise RestoreError('Нет идентификатора финансовой записи.')
    uid = str(uid);key=str(key)
    if len(uid)>350 or len(key)>350:raise RestoreError('Слишком длинный идентификатор операции.')
    try:source_msg = int(source_msg or 0)
    except (ValueError,TypeError):source_msg=0
    if origin_chat_id in ('',None):origin_chat_id=None
    else:
        try:origin_chat_id=int(origin_chat_id)
        except (ValueError,TypeError):raise RestoreError('Некорректный исходный чат копии')
    origin_uid=str(origin_uid or '')
    if len(origin_uid)>350 or (origin_chat_id is None and origin_uid):
        raise RestoreError('Некорректная ссылка UID финансовой копии')
    return {'cid':cid,'uid':uid,'event_key':key,'day_key':_safe_date(day),
       'amount_minor':_amount_minor(amount,True),'currency':currency,
       'note':note,'ambiguous':int(bool(ambiguous)),'source_message_id':source_msg,
       'created_at':str(created or '')[:40] or _safe_date(day)+' 00:00:00',
       'category':str(category or '')[:55],
       'origin_chat_id':origin_chat_id,'origin_uid':origin_uid}


def _legacy_row(cid, record, index, inferred_currency, seen):
    if not isinstance(record,dict):raise RestoreError('В старом архиве обнаружена неверная строка операции.')
    legacy_uid = str(record.get('record_uid') or record.get('operation_key') or record.get('id') or '')
    if not legacy_uid:raise RestoreError('В старой записи отсутствует идентификатор.')
    date_key=record.get('day_key') or record.get('timestamp')
    usd_only=bool(record.get('usd_only'))
    # Old bot could store USD-only entries in 'records' with amount=0 ARS,
    # usd_amount != 0 and usd_only=True. Never silently drop that money.
    val = record.get('usd_amount') if usd_only else record.get('amount')
    amount_minor=_amount_minor(val if val is not None else 0,False)
    currency='USD' if usd_only else (record.get('currency') or inferred_currency)
    note=record.get('usd_note') if usd_only and record.get('usd_note') else record.get('note')
    # These two real-life snapshot formats regenerate record_uid on rebuild.
    # Stable semantic identity prevents doubling the same 1700+ records when
    # files from different dates are restored one after another. A per-chat
    # occurrence counter preserves legitimate identical records.
    sig=(int(cid),_safe_date(date_key),str(record.get('timestamp') or ''),
         str(currency).upper(),amount_minor,str(note or ''))
    ordinal=seen[sig]
    seen[sig]+=1
    keyhash=hashlib.sha256(json.dumps((*sig,ordinal),ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    uid='legacy:'+keyhash
    row=_validated(cid,uid,'import:legacy:'+keyhash,date_key,amount_minor,
                   currency,note or '',
                   record.get('ambiguous') or 0,
                   record.get('source_msg_id') or record.get('msg_id') or 0,
                   record.get('timestamp') or date_key,record.get('category') or '')
    return row


def _source_tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _colnames(db, table):
    if table not in {'ledger','categories','category_keywords','cold_fields','chats','restore_zero_entries'}:raise RestoreError('Unknown table')
    return {r[1] for r in db.execute('PRAGMA table_info("'+table+'")')}


def sqlite_rows(path, context_cid, private_owner=False, source_cid=None):
    """Return (rows, category keyword map, source label, found chat ids).

    Legacy multi-chat in owner's private chat: restore original chat IDs.
    A group normally restores only its own chat. If owner explicitly chooses
    source_cid in a group, map ONLY the chosen archive chat into current chat;
    use original source ID in stable per-row UID to avoid false duplicates.
    """
    if source_cid is not None and private_owner:
        raise RestoreError('Нельзя одновременно выбрать исходный чат и весь архив.')
    db=ro_sqlite(path)
    try:
        tables=_source_tables(db)
        # Legacy finances have appeared in three valid snapshot layouts:
        # cold_fields + chats; cold_fields alone; and chats.v alone. 2.4.3
        # incorrectly required BOTH tables, then treated a missing legacy
        # record list as conclusive even when a current ledger was present.
        cold = 'cold_fields' in tables and {'chat_id','k','v'} <= _colnames(db,'cold_fields')
        chatdata = 'chats' in tables and {'chat_id','v'} <= _colnames(db,'chats')
        if cold or chatdata:
            requested_source = int(source_cid) if source_cid is not None else int(context_cid)
            fields = {}
            if cold:
                for row in db.execute("SELECT chat_id,k,v FROM cold_fields WHERE k IN ('records','ars_records','usd_records')"):
                    chat_id = int(row['chat_id'])
                    if not private_owner and chat_id != requested_source:
                        continue
                    try:
                        data=json.loads(row['v'])
                    except (ValueError,TypeError) as ex:
                        raise RestoreError('В старом архиве повреждены финансовые JSON-данные.') from ex
                    if not isinstance(data,list):
                        raise RestoreError('Некорректный финансовый список старого бота.')
                    fields.setdefault(chat_id,{})[row['k']] = data
            if chatdata:
                for row in db.execute('SELECT chat_id,v FROM chats'):
                    cid=int(row['chat_id'])
                    if not private_owner and cid != requested_source:
                        continue
                    # An empty cold_fields mirror must not hide populated
                    # records in chats.v (older interrupted migrations).
                    try:state=json.loads(row['v'])
                    except (ValueError,TypeError):continue
                    if isinstance(state,dict):
                        current=fields.setdefault(cid,{})
                        has_main=bool(current.get('records') or current.get('ars_records'))
                        for name in ('records','ars_records','usd_records'):
                            if name not in state or current.get(name):
                                continue
                            if not isinstance(state[name],list):
                                raise RestoreError('Неизвестная структура записей в chats.v.')
                            # Prefer a nonempty cold_fields finance source over
                            # possibly stale alternate mirrors in chats.v.
                            if name in ('records','ars_records') and has_main:
                                continue
                            current[name]=state[name]
            result=[];seen=Counter()
            for cid, group in fields.items():
                # 'records' and 'ars_records' are mirrored in old snapshots.
                main=group.get('records') or group.get('ars_records') or []
                for index,rec in enumerate(main):
                    result.append(_legacy_row(cid,rec,index,'ARS',seen))
                    if rec.get('usd_only') and rec.get('amount'):
                        ars=dict(rec,usd_only=False,currency='ARS')
                        result.append(_legacy_row(cid,ars,index,'ARS',seen))
                for index,rec in enumerate(group.get('usd_records',[])):
                    result.append(_legacy_row(cid,rec,index,'USD',seen))
                if len(result)>MAX_RECORDS:raise RestoreError('Слишком много операций в архиве.')
            if result:
                origin_ids=sorted({x['cid'] for x in result})
                if source_cid is not None:
                    for item in result:
                        # Retain the immutable source ID in UID for deduplication.
                        item['cid']=int(context_cid)
                return result, {}, 'старый архив bot_state (финансы)', origin_ids
            # If the selected group is absent, report actual finance-bearing
            # chat IDs rather than incorrectly claiming the whole DB is empty.
            if source_cid is not None or not private_owner:
                all_available = set()
                if cold:
                    for r in db.execute("SELECT chat_id,v FROM cold_fields WHERE k IN ('records','ars_records','usd_records')"):
                        try:
                            saved=json.loads(r['v'])
                            if isinstance(saved,list) and saved:
                                all_available.add(int(r['chat_id']))
                        except (ValueError,TypeError):pass
                if chatdata:
                    for r in db.execute('SELECT chat_id,v FROM chats'):
                        try:
                            state=json.loads(r['v'])
                            if isinstance(state,dict) and any(isinstance(state.get(k),list) and state[k]
                                                              for k in ('records','ars_records','usd_records')):
                                all_available.add(int(r['chat_id']))
                        except (ValueError,TypeError):pass
                if all_available:
                    shown=', '.join(str(x) for x in sorted(all_available)[:12])
                    raise RestoreError('Для выбранного источника нет операций. '
                        f'В архиве есть финансовые чаты: {shown}. '
                        'Выберите этот чат или «Весь архив».')
            # A hybrid database may include old, EMPTY cold_fields/chats but
            # contain real finances in ledger. Never let stale tables hide it.
            if 'ledger' not in tables:
                if private_owner:
                    keys=[]
                    if cold:
                        keys=[str(r[0]) for r in db.execute('SELECT DISTINCT k FROM cold_fields ORDER BY k LIMIT 20')]
                    if keys:
                        raise RestoreError('В SQLite не обнаружены непустые списки records/ars_records/usd_records. '
                            'Доступные поля: '+', '.join(keys)+'. '
                            'Архив может содержать только агрегаты, а не отдельные операции.')
                    raise RestoreError('В SQLite нет операций в известных финансовых полях '
                        '(cold_fields.records, chats.v.records, ledger). '
                        'Проверьте, что отправлен именно архив финансов.')
        if source_cid is not None:
            raise RestoreError('Выбор исходного чата поддерживается только для старого многoчатового архива.')
        if 'ledger' not in tables:
            raise RestoreError('В SQLite нет известной финансовой таблицы ledger или архивных полей records.')
        cols=_colnames(db,'ledger')
        have = {'uid','event_key','day_key','amount_minor','currency','note'} <= cols
        older = {'update_id','amount','currency','note'} <= cols
        if not have and not older:
            raise RestoreError('Неизвестная структура ledger; восстановление остановлено.')
        result=[]; keymap={}
        if have:
            selected=['uid','event_key','day_key','amount_minor','currency','note']
            extras = ['ambiguous','source_message_id','created_at','category_id','origin_chat_id','origin_uid']
            projection=','.join('l.'+x for x in selected + [x for x in extras if x in cols])
            if 'category_id' in cols and 'categories' in tables and {'id','name'} <= _colnames(db,'categories'):
                q=f'SELECT {projection},c.name AS category_name FROM ledger l LEFT JOIN categories c ON l.category_id=c.id ORDER BY l.id'
            else:
                q=f'SELECT {projection} FROM ledger l ORDER BY l.id'
            for r in db.execute(q):
                d=dict(r)
                result.append(_validated(context_cid,d['uid'],d['event_key'],d['day_key'],d['amount_minor'],
                    d['currency'],d['note'],d.get('ambiguous'),d.get('source_message_id'),
                    d.get('created_at'),d.get('category_name'),
                    d.get('origin_chat_id'),d.get('origin_uid')))
                if len(result)>MAX_RECORDS:raise RestoreError('Слишком много операций в архиве.')
            if 'categories' in tables and 'category_keywords' in tables:
                if {'id','name'}<=_colnames(db,'categories') and {'category_id','keyword'}<=_colnames(db,'category_keywords'):
                    has_currency='currency' in _colnames(db,'categories')
                    projection='id,name,currency' if has_currency else 'id,name'
                    for cat in db.execute('SELECT '+projection+' FROM categories'):
                        name_key=(cat['currency'],cat['name']) if has_currency else cat['name']
                        keymap[name_key]=[]
                        for x in db.execute('SELECT keyword FROM category_keywords WHERE category_id=?',(cat['id'],)):
                            keymap[name_key].append(x[0])
        else:
            for r in db.execute('SELECT * FROM ledger'):
                d=dict(r)
                item_id=str(d['update_id'])
                uid='import:v2:'+hashlib.sha256((str(context_cid)+':'+item_id).encode()).hexdigest()
                day=d.get('day_key') or str(d.get('created_at') or '')[:10]
                if not day:raise RestoreError('Старая запись без даты.')
                result.append(_validated(context_cid,uid,'import:v2:'+uid,day,
                    d['amount'],d['currency'],d.get('note') or '',d.get('ambiguous'),0,d.get('created_at')))
                if len(result)>MAX_RECORDS:raise RestoreError('Слишком много операций в архиве.')
        # Finance 2.7.2 placed imported zero amounts in a separate table.
        # Older MEGA files still containing it must restore those records too.
        if 'restore_zero_entries' in tables:
            required={'uid','event_key','day_key','currency','note','source_message_id','created_at'}
            if required <= _colnames(db,'restore_zero_entries'):
                for r in db.execute("""SELECT uid,event_key,day_key,currency,note,source_message_id,created_at
                                    FROM restore_zero_entries ORDER BY rowid"""):
                    result.append(_validated(context_cid,r['uid'],r['event_key'],r['day_key'],0,
                         r['currency'],r['note'],0,r['source_message_id'],r['created_at']))
                    if len(result)>MAX_RECORDS:raise RestoreError('Слишком много операций в архиве.')
        if not result and not keymap:
            raise RestoreError('Финансовых данных для восстановления не найдено.')
        return result,keymap,'построчная SQLite',sorted({x['cid'] for x in result} or [int(context_cid)])
    except (sqlite3.DatabaseError,OverflowError,UnicodeError) as exc:
        raise RestoreError('Не удалось безопасно прочитать SQLite: '+str(exc)[:120]) from exc
    finally:
        db.close()


def csv_rows(path, context_cid):
    records=[]; cats={}
    try:
        with open(path,encoding='utf-8-sig',newline='') as f:
            reader=csv.DictReader(f)
            if not reader.fieldnames or not {'uid','event_key','day_key','currency','amount_minor','note'} <= set(reader.fieldnames):
                raise RestoreError('Это не финансовый CSV версии 2.1/2.2.')
            for item in reader:
                records.append(_validated(context_cid,item['uid'],item['event_key'],item['day_key'],item['amount_minor'],
                    item['currency'],item['note'],item.get('ambiguous'),item.get('source_message_id'),
                    item.get('created_at'),item.get('category'),
                    item.get('origin_chat_id'),item.get('origin_uid')))
                if item.get('category'):cats.setdefault(item['category'],[])
                if len(records)>MAX_RECORDS:raise RestoreError('Слишком много операций в архиве.')
    except (csv.Error,UnicodeError) as ex:raise RestoreError('Неверная кодировка или структура CSV.') from ex
    if not records:raise RestoreError('CSV не содержит финансовых операций.')
    return records,cats,'экспорт CSV.GZ', [int(context_cid)]


def inspect(path, kind, cid, private_owner, source_cid=None):
    if source_cid is not None and kind=='csv':
        raise RestoreError('CSV не содержит идентификаторов исходных чатов.')
    records,cats,label,chats = (csv_rows(path,cid) if kind=='csv' else sqlite_rows(path,cid,private_owner,source_cid))
    counts=Counter(r['cid'] for r in records)
    zero_counts=Counter(r['cid'] for r in records if r['amount_minor']==0)
    return {'kind':label,'records':len(records),'chats':chats,'categories':len(cats),
            'zero_records':sum(zero_counts.values()),'chat_counts':dict(counts),
            'chat_zero_counts':dict(zero_counts)}


def _merge_chat(store, cid, rows, cats):
    """One short atomic SQL commit per chat. No replacement of current data."""
    db=store.connect(cid,'finance')
    inserted=0;zero_inserted=0;already_assigned=0
    try:
        db.execute('BEGIN IMMEDIATE')
        cat_ids={(r['currency'],r['name'].casefold()):r['id']
                 for r in db.execute('SELECT id,name,currency FROM categories')}
        restored_currencies={r['currency'] for r in rows}
        # Old keyword maps have no currency. Only install keywords into the
        # currencies actually present in this source; never borrow ARS IDs for USD.

        for category_key,words in cats.items():
            if isinstance(category_key,tuple) and len(category_key)==2:
                source_currency,name=category_key
                source_currencies={source_currency} & restored_currencies
            else:
                name=category_key
                source_currencies=restored_currencies
            if not isinstance(name,str) or not name.strip() or len(name)>55:continue
            for currency in source_currencies:
                key=(currency,name.casefold())
                if key not in cat_ids:
                    db.execute('INSERT OR IGNORE INTO categories(name,currency) VALUES(?,?)',
                               (name,currency))
                    got=db.execute('SELECT id FROM categories WHERE name=? AND currency=?',
                                   (name,currency)).fetchone()
                    if got:cat_ids[key]=got[0]
                catid=cat_ids.get(key)
                if catid:
                    for word in words:
                        if isinstance(word,str) and 0<len(word)<=70:
                            db.execute('INSERT OR IGNORE INTO category_keywords(category_id,keyword) VALUES(?,?)',
                                       (catid,word.casefold()))
        totals=defaultdict(lambda:[0,0,0]);balances=Counter()
        for r in rows:
            category_id=cat_ids.get((r['currency'],r['category'].casefold())) if r['category'] else None
            if category_id is None and r['amount_minor']<0:
                category_id=store.match_category(db,r['note'],r['currency'])
            cur=db.execute('''INSERT OR IGNORE INTO ledger
                (uid,event_key,day_key,amount_minor,currency,note,category_id,ambiguous,source_message_id,created_at,origin_chat_id,origin_uid)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',(
                r['uid'],r['event_key'],r['day_key'],r['amount_minor'],r['currency'],r['note'],
                category_id,r['ambiguous'],r['source_message_id'],r['created_at'],
                r['origin_chat_id'],r['origin_uid']))
            if cur.rowcount != 1:continue
            if r['amount_minor']==0:
                zero_inserted+=1
            else:
                inserted+=1
            if category_id is not None:already_assigned+=1
            amount=r['amount_minor'];day=r['day_key'];currency=r['currency']
            x=totals[(day,currency)]
            x[0]+=max(0,amount);x[1]+=max(0,-amount);x[2]+=amount
            balances[currency]+=amount
        for (day,currency),(income,expense,net) in totals.items():
            db.execute('''INSERT INTO daily_totals(day_key,currency,income_minor,expense_minor,net_minor)
                VALUES(?,?,?,?,?) ON CONFLICT(day_key,currency) DO UPDATE SET
                income_minor=income_minor+excluded.income_minor,
                expense_minor=expense_minor+excluded.expense_minor,
                net_minor=net_minor+excluded.net_minor''',(day,currency,income,expense,net))
        for currency,balance in balances.items():
            db.execute('''INSERT INTO currency_balances(currency,balance_minor) VALUES(?,?)
                ON CONFLICT(currency) DO UPDATE SET balance_minor=balance_minor+excluded.balance_minor''',
                (currency,balance))
        # Backfill old *unassigned* restored expenses, plus any previously
        # imported expenses left without a category. Explicit assignments survive.
        # This only runs during manual restore, never on the UI hot path.
        recategorized=store.backfill_categories_sql(db,restored_currencies)
        db.execute('COMMIT')
        return inserted,zero_inserted,already_assigned+recategorized
    except Exception:
        if db.in_transaction:db.execute('ROLLBACK')
        raise
    finally:
        db.close()


def perform(store, path, kind, context_cid, private_owner, source_cid=None):
    # Parse/validate ALL records before the first chat commit.
    if source_cid is not None and kind=='csv':
        raise RestoreError('CSV не содержит идентификаторов исходных чатов.')
    records,cats,label,chats = (csv_rows(path,context_cid) if kind=='csv' else sqlite_rows(path,context_cid,private_owner,source_cid))
    by_chat=defaultdict(list)
    for row in records:by_chat[row['cid']].append(row)
    outcomes={}
    for cid in sorted(by_chat):
        outcomes[cid]=_merge_chat(store,cid,by_chat[cid],cats if len(by_chat)==1 else {})
    inserted=sum(x[0] for x in outcomes.values());zero=sum(x[1] for x in outcomes.values())
    assigned=sum(x[2] for x in outcomes.values())
    return {'kind':label,'total':len(records),'inserted':inserted,'zero':zero,
            'skipped':len(records)-inserted-zero,'categorized':assigned,'chats':outcomes}


# Full local backup/import is deliberately offline and distinct from additive CSV
# import in Telegram. It preserves settings and module SQLite files losslessly.
def export_full(data_dir, archive_path):
    import zipfile
    from contextlib import closing
    from critical_recovery import MAX_DB_BYTES
    source=Path(data_dir).resolve();out=Path(archive_path).resolve()
    if out.exists():raise FileExistsError('Full backup output already exists')
    items=[p for p in sorted(source.glob('chat_*/*.sqlite3')) if re.fullmatch(r'chat_-?\d+/(finance|forwarding|ui)\.sqlite3',p.relative_to(source).as_posix())]
    if not items or len(items)>1500:raise RestoreError('Нет модулей для полного экспорта или превышен лимит.')
    out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.full_export_',dir=out.parent) as temp:
        root=Path(temp);manifest=[];archive=root/'backup.zip'
        with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED,compresslevel=3) as z:
            for i,p in enumerate(items):
                dest=root/f'{i}.sqlite3'
                with closing(sqlite3.connect(f'file:{p}?mode=ro',uri=True,timeout=3)) as src,closing(sqlite3.connect(dest)) as db:
                    src.backup(db,pages=100,sleep=.01)
                    if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise RestoreError('Повреждена база полного экспорта.')
                size=dest.stat().st_size
                if not 0<size<=MAX_DB_BYTES:raise RestoreError('Модуль слишком большой.')
                h=hashlib.sha256()
                with dest.open('rb') as f:
                    for block in iter(lambda:f.read(256*1024),b''):h.update(block)
                rel=p.relative_to(source).as_posix();manifest.append({'path':rel,'size':size,'sha256':h.hexdigest()})
                z.write(dest,rel);dest.unlink()
            z.writestr('manifest.json',json.dumps({'kind':'pereprava_full_local_v1','files':manifest},separators=(',',':')))
        os.link(archive,out)
    return len(items)



def _business_snapshot(source, dest, module):
    """Only the export copy is compacted. Live SQLite and journal stay intact."""
    from contextlib import closing
    from critical_sql import BUSINESS_TABLES, apply_ui_preferences, _ident
    with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True,timeout=3)) as src, closing(sqlite3.connect(dest)) as db:
        src.backup(db,pages=100,sleep=.01)
        if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise RestoreError('Повреждён модуль экспорта.')
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        keep=set(BUSINESS_TABLES[module])
        if not keep<=tables:raise RestoreError('Модуль требует миграции перед экспортом: '+module)
        # Retain exact schema, indexes and sequence high-water marks, but never
        # fire live journal or Google triggers while cleaning the staged copy.
        triggers=db.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger'").fetchall()
        for name,_ in triggers:db.execute('DROP TRIGGER '+_ident(name))
        if module=='ui':
            keep.add('panel')
            keep.add('currency_panels')
            db.execute("DELETE FROM ui_preferences WHERE scope='edit-prompt'")
            db.execute('DELETE FROM panel');db.execute('INSERT INTO panel(singleton) VALUES(1)')
            db.execute('DELETE FROM currency_panels')
            apply_ui_preferences(db)
        for table in sorted(tables-keep):db.execute('DELETE FROM '+_ident(table))
        for _,sql in triggers:db.execute(sql)
        db.commit();db.execute('PRAGMA journal_mode=DELETE');db.execute('VACUUM')
        if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise RestoreError('Проверка компактной копии не пройдена.')


def export_business(data_dir, archive_path, chat_ids, *, reminder_rows=(), reminder_status='not_configured'):
    """Minimal business/settings backup. Future modules register in BUSINESS_TABLES.

    Caller supplies authorized chat IDs and verified remote reminder rows only.
    No automatic discovery of unregistered module types or arbitrary paths.
    """
    import zipfile
    from critical_sql import BUSINESS_TABLES
    from critical_recovery import MAX_DB_BYTES
    from reminder_backup import normal_event, SNAP_BYTES
    source=Path(data_dir).resolve();out=Path(archive_path).resolve()
    ids={int(cid) for cid in chat_ids}
    if out.exists():raise FileExistsError('Backup output already exists')
    items=[]
    for cid in sorted(ids):
        for p in sorted((source/f'chat_{cid}').glob('*.sqlite3')):
            if p.stem not in BUSINESS_TABLES:raise RestoreError('Незарегистрированный бизнес-модуль: '+p.stem)
            if p.is_symlink():raise RestoreError('Недопустимый путь модуля.')
            items.append(p)
    if len(items)>1500:raise RestoreError('Слишком много модулей для одного экспорта.')
    if reminder_status not in ('not_configured','verified_mega'):raise ValueError('Invalid reminder status')
    out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.business_export_',dir=out.parent) as temp:
        root=Path(temp);manifest=[];archive=root/'backup.zip';seen=set()
        def add(z,p,rel,kind):
            size=p.stat().st_size
            if not 0<size<=MAX_DB_BYTES:raise RestoreError('Модуль слишком большой.')
            h=hashlib.sha256()
            with p.open('rb') as f:
                for block in iter(lambda:f.read(256*1024),b''):h.update(block)
            manifest.append({'path':rel,'size':size,'sha256':h.hexdigest(),'kind':kind})
            z.write(p,rel);p.unlink()
        with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED,compresslevel=6) as z:
            for p in items:
                dest=root/'module.sqlite3';_business_snapshot(p,dest,p.stem)
                add(z,dest,p.relative_to(source).as_posix(),'sqlite')
            for cid,events in reminder_rows:
                cid=int(cid)
                if reminder_status!='verified_mega' or cid not in ids or cid in seen:raise RestoreError('Недопустимая область напоминаний.')
                seen.add(cid)
                normalized=[normal_event(e,cid) for e in events]
                dest=root/'reminders.json'
                with dest.open('w',encoding='utf8') as f:json.dump({'chat_id':cid,'events':normalized},f,ensure_ascii=False,separators=(',',':'))
                if dest.stat().st_size>SNAP_BYTES:raise RestoreError('Слишком большой снимок напоминаний.')
                add(z,dest,f'reminders/chat_{cid}.json','reminders')
            if not manifest:raise RestoreError('Нет бизнес-данных для экспорта.')
            if len(manifest)>1500:raise RestoreError('Слишком много файлов для одного экспорта.')
            z.writestr('manifest.json',json.dumps({'kind':'pereprava_business_v2','files':manifest,'reminders':reminder_status,'chat_ids':sorted(ids)},separators=(',',':')))
        if archive.stat().st_size>40*1024*1024:raise RestoreError('Архив превышает 40 МиБ; требуется раздельный экспорт.')
        os.link(archive,out)
    return len(manifest)

def import_full(archive_path,output_dir):
    import zipfile
    import shutil
    from contextlib import closing
    from critical_recovery import MAX_DB_BYTES,replay_one,rebuild_finance
    from critical_sql import BUSINESS_TABLES
    from reminder_backup import normal_event, SNAP_BYTES
    out=Path(output_dir).resolve()
    if out.exists():raise FileExistsError('Full restore must use a NEW directory')
    out.parent.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix='.full_import_',dir=out.parent))
    try:
        with zipfile.ZipFile(archive_path) as z:
            names=z.namelist()
            if len(names)!=len(set(names)) or len(names)>1501 or 'manifest.json' not in names:raise RestoreError('Некорректный архив полного восстановления.')
            if z.getinfo('manifest.json').file_size>2*1024*1024:raise RestoreError('Слишком большой манифест.')
            obj=json.loads(z.read('manifest.json'));items=obj.get('files',[])
            if obj.get('kind') not in ('pereprava_full_local_v1','pereprava_business_v2') or not items or not isinstance(items,list):raise RestoreError('Неверный формат полного архива.')
            if obj['kind']=='pereprava_business_v2':
                ids=obj.get('chat_ids')
                if not isinstance(ids,list) or any(type(cid) is not int for cid in ids) or len(ids)!=len(set(ids)) or obj.get('reminders') not in ('verified_mega','not_configured'):raise RestoreError('Неверная область архива.')
                allowed_ids=set(ids)
            expected={item['path'] for item in items}
            if len(expected)!=len(items) or set(names)!=expected|{'manifest.json'}:raise RestoreError('Неполный архив.')
            for item in items:
                rel=item['path'];size=item['size'];digest=item['sha256']
                module_match=re.fullmatch(r'chat_-?\d+/([a-z_][a-z_0-9]*)\.sqlite3',rel)
                reminder_match=re.fullmatch(r'reminders/chat_(-?\d+)\.json',rel) if obj['kind']=='pereprava_business_v2' else None
                valid_module=module_match and module_match.group(1) in BUSINESS_TABLES
                if not (valid_module or reminder_match) or type(size) is not int or not 0<size<=(SNAP_BYTES if reminder_match else MAX_DB_BYTES) or not re.fullmatch('[0-9a-f]{64}',digest) or z.getinfo(rel).file_size!=size:raise RestoreError('Неверное имя или размер модуля.')
                if obj['kind']=='pereprava_business_v2':
                    actual_cid=int(re.search(r'chat_(-?\d+)',rel).group(1))
                    if actual_cid not in allowed_ids or item.get('kind')!=('reminders' if reminder_match else 'sqlite') or (reminder_match and obj['reminders']!='verified_mega'):raise RestoreError('Неверная область модуля.')
                dest=stage/rel;dest.parent.mkdir(parents=True,exist_ok=True);h=hashlib.sha256();total=0
                with z.open(rel) as f,dest.open('xb') as target:
                    for block in iter(lambda:f.read(256*1024),b''):
                        total+=len(block)
                        if total>size:raise RestoreError('Превышен размер модуля.')
                        h.update(block);target.write(block)
                if total!=size or h.hexdigest()!=digest:raise RestoreError('Контрольная сумма не совпадает.')
                if reminder_match:
                    cid=int(reminder_match.group(1));data=json.loads(dest.read_text(encoding='utf8'))
                    if data['chat_id']!=cid:raise RestoreError('Неверный чат напоминаний.')
                    for e in data['events']:normal_event(e,cid)
                else:
                    with closing(sqlite3.connect(f'file:{dest}?mode=ro',uri=True)) as db:
                        if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise RestoreError('Повреждён модуль SQLite.')
                    if dest.stem=='ui':replay_one(dest,'ui',[])
                    if dest.stem=='finance' and obj['kind']=='pereprava_business_v2':
                        with closing(sqlite3.connect(dest)) as db:
                            rebuild_finance(db);db.commit()
        if out.exists():raise FileExistsError('Output appeared during restore')
        stage.rename(out)
        return len(items)
    finally:
        if stage.exists():shutil.rmtree(stage,ignore_errors=True)


def prepare_install(archive_path, output_dir):
    """Prepare an offline, scoped replacement, NEVER touch a running service.

    Reminder rows are materialized in a clean schema matching Napominalka 2.7.62.
    This does not claim a tenant export contains all accounts on the server.
    """
    import shutil, zipfile
    from contextlib import closing
    from reminder_backup import normal_event
    from critical_sql import _ident
    out=Path(output_dir).resolve()
    if out.exists():raise FileExistsError('Recovery output must be a new directory')
    out.parent.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix='.install_prepare_',dir=out.parent))
    try:
        with zipfile.ZipFile(archive_path) as z:
            if sum(i.file_size for i in z.infolist())>MAX_UNPACKED_BYTES:raise RestoreError('Архив слишком большой.')
            if z.getinfo('manifest.json').file_size>2*1024*1024:raise RestoreError('Слишком большой манифест.')
            manifest=json.loads(z.read('manifest.json'))
            if manifest.get('kind')!='pereprava_business_v2':raise RestoreError('Нужен бизнес-ZIP v2.')
        main=stage/'main';count=import_full(archive_path,main)
        reminder_dir=stage/'reminder-data';reminder_dir.mkdir()
        ids=set(manifest['chat_ids']);external=set();rem_count=0
        for file in sorted(main.glob('reminders/chat_*.json')):
            data=json.loads(file.read_text('utf8'));cid=data['chat_id']
            rows={}
            for event in data['events']:
                event=normal_event(event,cid);key=(event['entity'],event['row_id'])
                if key in rows:raise RestoreError('Дублирующая строка напоминалки.')
                rows[key]=json.loads(event['payload'])
            with closing(sqlite3.connect(reminder_dir/f'chat_{cid}.sqlite3')) as db:
                db.executescript("""CREATE TABLE reminders(id TEXT PRIMARY KEY,text TEXT NOT NULL,interval INTEGER NOT NULL DEFAULT 120,start_date TEXT NOT NULL,end_date TEXT NOT NULL DEFAULT '',start_hour INTEGER NOT NULL DEFAULT 8,end_hour INTEGER NOT NULL DEFAULT 22,next_at TEXT NOT NULL,enabled INTEGER NOT NULL DEFAULT 0,completed INTEGER NOT NULL DEFAULT 0,revision INTEGER NOT NULL DEFAULT 1,delivery_route TEXT NOT NULL DEFAULT 'auto');
                CREATE TABLE targets(id TEXT PRIMARY KEY,reminder_id TEXT NOT NULL,chat_id INTEGER NOT NULL,enabled INTEGER NOT NULL DEFAULT 1,revision INTEGER NOT NULL DEFAULT 1,UNIQUE(reminder_id,chat_id));
                CREATE TABLE deliveries(id TEXT PRIMARY KEY,reminder_id TEXT NOT NULL,target INTEGER NOT NULL,cycle TEXT NOT NULL,state TEXT NOT NULL,message_id INTEGER,revision INTEGER NOT NULL DEFAULT 1,UNIQUE(reminder_id,target,cycle));""")
                for table in ('reminders','targets','deliveries'):
                    cols={r[1] for r in db.execute('PRAGMA table_info('+table+')')}
                    for (entity,key),row in rows.items():
                        if entity!=table:continue
                        if set(row)-cols:raise RestoreError('Неизвестное поле напоминалки.')
                        if table!='reminders' and ('reminders',row.get('reminder_id')) not in rows:raise RestoreError('Нет исходной напоминалки.')
                        if table=='targets' and row.get('enabled') and row.get('chat_id') not in ids:external.add(int(row['chat_id']))
                        names=sorted(row);db.execute('INSERT INTO '+_ident(table)+'('+','.join(_ident(n) for n in names)+') VALUES('+','.join('?' for n in names)+')',[row[n] for n in names]);rem_count+=1
                if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise RestoreError('Повреждение базы напоминалки.')
                db.commit()
        for file in main.glob('chat_*/forwarding.sqlite3'):
            with closing(ro_sqlite(file)) as db:
                external.update(int(r[0]) for r in db.execute('SELECT dest_chat FROM routes WHERE normal_enabled=1 OR finance_enabled=1') if int(r[0]) not in ids)
                external.update(int(r[0]) for r in db.execute('SELECT DISTINCT dest_chat FROM deliveries') if int(r[0]) not in ids)
        for file in main.glob('chat_*/finance.sqlite3'):
            with closing(ro_sqlite(file)) as db:
                external.update(int(r[0]) for r in db.execute('SELECT DISTINCT origin_chat_id FROM ledger WHERE origin_chat_id IS NOT NULL') if int(r[0]) not in ids)
        report={'kind':'pereprava_offline_install_v1','chat_ids':sorted(ids),'modules':count,'reminder_rows':rem_count,'reminders':manifest['reminders'],'external_links':sorted(external),'scope':'archive_only','install_automatically':False}
        (stage/'RECOVERY.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),'utf8')
        (stage/'README_RESTORE_RU.txt').write_text(
            'Подготовленный комплект строгого восстановления. Ничего на действующих серверах не изменено.\n'
            'main/ — базы MINI из архива; reminder-data/ — построчные базы Napominalka. JSON напоминаний сохранён в main/reminders.\n'
            'Архив содержит только перечисленные chat_ids; НЕ заменяйте им целый многопользовательский сервер без проверки полного состава.\n'
            'Остановите оба сервера и сохраните прежние каталоги и удалённые архивы. Не смешивайте старые и новые файлы.\n'
            'Проверьте внешние связи в RECOVERY.json. Используйте отдельные проверенные каталоги DATA_DIR и новый пустой namespace MEGA; старый namespace при старте может восстановить более свежие данные.\n'
            'Проверьте условия запуска, доступ к Telegram, Google и напоминалке, затем вручную подтвердите первые резервные снимки.\n'
            'Не запускайте планировщики на старом и восстановленном сервере одновременно. Настройки окружения и токены не входят в комплект.\n',encoding='utf8')
        if out.exists():raise FileExistsError('Recovery output appeared')
        stage.rename(out);return report
    finally:
        if stage.exists():shutil.rmtree(stage,ignore_errors=True)


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description='Trusted local full backup/restore; stop the bot first.')
    sub=parser.add_subparsers(dest='action',required=True)
    exp=sub.add_parser('export-full');exp.add_argument('--data-dir',required=True);exp.add_argument('--archive',required=True)
    imp=sub.add_parser('import-full');imp.add_argument('--archive',required=True);imp.add_argument('--output-dir',required=True)
    prep=sub.add_parser('prepare-install');prep.add_argument('--archive',required=True);prep.add_argument('--output-dir',required=True)
    args=parser.parse_args()
    if args.action=='prepare-install':print(json.dumps(prepare_install(args.archive,args.output_dir),ensure_ascii=False))
    else:print('MODULES',export_full(args.data_dir,args.archive) if args.action=='export-full' else import_full(args.archive,args.output_dir))
