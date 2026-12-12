#!/usr/bin/env python3
"""OFFLINE-only Finance 2.6.5 recovery of MEGA full SQLite snapshots + critical tail.

Never touches working DATA_DIR or contacts MEGA. Choose ONE consistent snapshot
stamp directory and download the entire /critical tree locally beforehand.
Writes to a NEW output directory and refuses missing sequences or damaged files.

python critical_recovery.py --snapshot-dir .../finance_2_6/STAMP \\
    --critical-dir .../finance_2_6/critical --output-dir .../recovered
"""
import argparse
from contextlib import closing
import gzip
import json
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
from critical_sql import BUSINESS_TABLES, install, prepare_history, apply_ui_preferences

MAX_GZ_BYTES = 32_000_000
MAX_DB_BYTES = 300_000_000


class CriticalReplayError(ValueError):
    """Safe diagnostics: no financial values, notes, paths or credentials."""
    def __init__(self, code, *, seq=None, expected=None, table=None):
        self.code=code
        detail=[code]
        if type(seq) is int:detail.append(f'seq={seq}')
        if type(expected) is int:detail.append(f'expected={expected}')
        if isinstance(table,str) and table in {t for tables in BUSINESS_TABLES.values() for t in tables}:detail.append(f'table={table}')
        super().__init__(' '.join(detail))


def read_envelope(path):
    if path.stat().st_size > MAX_GZ_BYTES:
        raise ValueError('Oversized critical journal file')
    with gzip.open(path,'rb') as inp:
        data=inp.read(MAX_GZ_BYTES+1)
    if len(data)>MAX_GZ_BYTES:
        raise ValueError('Oversized expanded critical journal')
    obj=json.loads(data)
    if obj.get('kind') not in ('pereprava_critical_rows_v1','pereprava_critical_cumulative_v2'):
        raise ValueError('Unrecognized critical journal format')
    if not isinstance(obj.get('events'),list) or len(obj['events'])>100000:
        raise ValueError('Malformed critical journal batch')
    return obj


def seq_checkpoint(db):
    # Older snapshot version didn't have critical_events.
    db.execute('''CREATE TABLE IF NOT EXISTS critical_events(
        id INTEGER PRIMARY KEY AUTOINCREMENT, table_name TEXT NOT NULL,
        action TEXT NOT NULL, key_json TEXT NOT NULL, row_json TEXT NOT NULL,
        recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    row=db.execute("SELECT COALESCE(MAX(seq),0) FROM sqlite_sequence WHERE name='critical_events'").fetchone()
    highest=db.execute('SELECT COALESCE(MAX(id),0) FROM critical_events').fetchone()[0]
    return max(int(row[0]) if row else 0,int(highest))


def rebuild_finance(db):
    db.execute('DELETE FROM daily_totals')
    db.execute('''INSERT INTO daily_totals(day_key,currency,income_minor,expense_minor,net_minor)
        SELECT day_key,currency,
          SUM(CASE WHEN amount_minor>0 THEN amount_minor ELSE 0 END),
          SUM(CASE WHEN amount_minor<0 THEN -amount_minor ELSE 0 END),
          SUM(amount_minor) FROM ledger GROUP BY day_key,currency''')
    db.execute('DELETE FROM currency_balances')
    db.execute('''INSERT INTO currency_balances(currency,balance_minor)
        SELECT h.currency,COALESCE(SUM(l.amount_minor),0) FROM currency_history h LEFT JOIN ledger l ON l.currency=h.currency GROUP BY h.currency''')

def replay_one(path, module, batches):
    """Run only on staged, offline SQLite. Returns applied event count."""
    with closing(sqlite3.connect(str(path),timeout=10,isolation_level=None)) as db:
        if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':
            raise ValueError('Corrupt snapshot SQLite')
        checkpoint=seq_checkpoint(db)
        def drop_critical_triggers():
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'crit_%'").fetchall():
                if not re.fullmatch(r'crit_[a-z_]+_[a-z]+',name):
                    raise ValueError('Unexpected trigger name')
                db.execute(f'DROP TRIGGER "{name}"')
        # A staged additive migration must not generate synthetic sequence IDs.
        drop_critical_triggers()
        if module=='ui':
            from storage import Storage
            Storage(path.parent)._bootstrap(db,'ui')
            drop_critical_triggers()  # bootstrap reinstalls them
        db.execute('PRAGMA foreign_keys=OFF')
        # 2.6.5 added two durable chat-discovery tables. Accept an older
        # pre-upgrade snapshot plus post-upgrade critical event tail; all edits
        # are confined to the staged offline recovery copy.
        if module=='forwarding':
            db.execute('''CREATE TABLE IF NOT EXISTS observed_chats(
                chat_id INTEGER PRIMARY KEY,title TEXT NOT NULL,chat_type TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'seen',source TEXT NOT NULL DEFAULT 'message',
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP)''')
            db.execute('''CREATE TABLE IF NOT EXISTS disabled_chats(
                chat_id INTEGER PRIMARY KEY,reason TEXT NOT NULL DEFAULT 'bot_left')''')
            db.execute('''CREATE TABLE IF NOT EXISTS catalog_chats(
                chat_id INTEGER PRIMARY KEY,title TEXT NOT NULL,chat_type TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'seen',
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP)''')
        # A pre-2.6.7 snapshot may be followed by post-2.6.7 UID events.
        # Upgrade only the STAGED copy before strict event schema validation.
        if module=='finance':
            # Older 2.7.6 snapshots don't have this new table yet; create it
            # only in the staged recovery copy before validating critical tails.
            db.execute('''CREATE TABLE IF NOT EXISTS forward_local_overrides(
                event_key TEXT PRIMARY KEY,
                action TEXT NOT NULL CHECK(action IN ('edit','delete'))
                ) WITHOUT ROWID''')
            cols={r[1] for r in db.execute('PRAGMA table_info(ledger)')}
            if 'origin_chat_id' not in cols:
                db.execute('ALTER TABLE ledger ADD COLUMN origin_chat_id INTEGER')
            if 'origin_uid' not in cols:
                db.execute("ALTER TABLE ledger ADD COLUMN origin_uid TEXT NOT NULL DEFAULT ''")
        elif module=='forwarding':
            cols={r[1] for r in db.execute('PRAGMA table_info(deliveries)')}
            if 'delivery_uid' not in cols:
                db.execute("ALTER TABLE deliveries ADD COLUMN delivery_uid TEXT NOT NULL DEFAULT ''")
        if module=='finance':prepare_history(db)
        allowed=BUSINESS_TABLES[module]
        schemas={}
        for table in allowed:
            columns=[(r[1],r[5]) for r in db.execute(f'PRAGMA table_info("{table}")')]
            if not columns:
                raise CriticalReplayError('SNAPSHOT_MISSING_TABLE',table=table)
            schemas[table]={'columns':set(c for c,_ in columns),
                            'pk':[c for c,n in sorted(columns,key=lambda x:x[1]) if n]}
        # Compare only events still needed by this snapshot. Older journals
        # carried optional utc metadata, cumulative v2 journals omit it. UTC
        # metadata is not part of the row mutation; do not manufacture a conflict.
        # A real divergence of action/key/row remains fatal.
        def mutation(ev):
            content={k:ev.get(k) for k in ('table','action','key','row')}
            # Normalize only fields explicitly introduced with stable defaults.
            row=content['row']
            if isinstance(row,dict):
                row=dict(row);content['row']=row
                if module=='finance' and content['table']=='ledger':
                    row.setdefault('origin_chat_id',None);row.setdefault('origin_uid','')
                elif module=='forwarding' and content['table']=='deliveries':
                    row.setdefault('delivery_uid','')
            return content
        unique={}
        # Some snapshots still hold their own journal rows (others have pruned
        # them). Check available overlap as proof against cross-history mixing;
        # never replay mutations already covered by the checkpoint.
        first_retained=db.execute('SELECT MIN(id) FROM critical_events').fetchone()[0]
        for journal in sorted(batches):
            obj=read_envelope(journal)
            if obj.get('module')!=module or type(obj.get('chat_id')) is not int:
                raise CriticalReplayError('JOURNAL_IDENTITY_MISMATCH')
            for ev in obj['events']:
                if not isinstance(ev,dict) or type(ev.get('seq')) is not int or ev['seq']<=0:
                    raise CriticalReplayError('BAD_SEQUENCE')
                seq=ev['seq']
                if seq<=checkpoint:
                    if first_retained is not None and seq>=first_retained:
                        content=mutation(ev)
                        stored=db.execute('SELECT table_name,action,key_json,row_json FROM critical_events WHERE id=?',(seq,)).fetchone()
                        if stored:
                            table,action,key,row=stored
                            original=mutation(dict(table=table,action=action,key=json.loads(key),row=json.loads(row)))
                            if original!=content:
                                raise CriticalReplayError('SNAPSHOT_OVERLAP_CONFLICT',seq=seq,table=content['table'])
                    continue
                content=mutation(ev)
                if seq in unique:
                    if unique[seq][0]!=content:
                        raise CriticalReplayError('CONFLICTING_EVENT',seq=seq,table=content['table'])
                    if not unique[seq][1] and isinstance(ev.get('utc'),str):
                        unique[seq]=(content,ev['utc'])
                else:
                    unique[seq]=(content,ev.get('utc') if isinstance(ev.get('utc'),str) else None)
        events=[dict(content,seq=seq,utc=utc) for seq,(content,utc) in sorted(unique.items())]
        applied=0
        next_seq=checkpoint+1
        db.execute('BEGIN IMMEDIATE')
        current_seq=None;current_table=None
        try:
            for ev in events:
                seq=ev['seq']
                if seq<=checkpoint:continue
                if seq!=next_seq:
                    raise CriticalReplayError('MISSING_SEQUENCE',seq=seq,expected=next_seq)
                table=ev.get('table');action=ev.get('action')
                current_seq=seq;current_table=table
                if not isinstance(table,str) or table not in schemas or action not in ('INSERT','UPDATE','DELETE'):
                    raise CriticalReplayError('UNKNOWN_TABLE_OR_ACTION',seq=seq,table=table)
                key=ev.get('key');row=ev.get('row')
                schema=schemas[table]
                if not isinstance(key,dict) or not isinstance(row,dict):
                    raise CriticalReplayError('MALFORMED_ROW',seq=seq,table=table)
                if set(key)!=set(schema['pk']):
                    raise CriticalReplayError('UNEXPECTED_KEY',seq=seq,table=table)
                # Old-version tail events cannot contain fields added in 2.6.7.
                # Accept only these exactly known additive fields, not arbitrary
                # missing/extra data. The old semantic row is unchanged.
                optional=({'origin_chat_id':None,'origin_uid':''} if module=='finance' and table=='ledger'
                    else {'delivery_uid':''} if module=='forwarding' and table=='deliveries' else {})
                missing=schema['columns']-set(row)
                if not missing.issubset(optional) or (set(row)-schema['columns']):
                    raise CriticalReplayError('UNEXPECTED_COLUMNS',seq=seq,table=table)
                for field in missing:row[field]=optional[field]
                if any(row[k]!=key[k] for k in key):
                    raise CriticalReplayError('ROW_KEY_MISMATCH',seq=seq,table=table)
                where=' AND '.join(f'"{name}"=?' for name in schema['pk'])
                if action=='DELETE':
                    db.execute(f'DELETE FROM "{table}" WHERE {where}',tuple(key[k] for k in schema['pk']))
                else:
                    names=list(row)
                    cols=','.join(f'"{x}"' for x in names)
                    marks=','.join('?' for _ in names)
                    updates=','.join(f'"{x}"=excluded."{x}"' for x in names if x not in schema['pk'])
                    conflict=','.join(f'"{x}"' for x in schema['pk'])
                    db.execute(f'INSERT INTO "{table}" ({cols}) VALUES ({marks}) '
                               f'ON CONFLICT ({conflict}) DO UPDATE SET {updates}',tuple(row[k] for k in names))
                db.execute('''INSERT OR IGNORE INTO critical_events
                    (id,table_name,action,key_json,row_json,recorded_at)
                    VALUES(?,?,?,?,?,?)''', (seq,table,action,
                    json.dumps(key,ensure_ascii=False,separators=(',',':')),
                    json.dumps(row,ensure_ascii=False,separators=(',',':')),
                    ev.get('utc') or '2000-01-01 00:00:00'))
                applied+=1
                next_seq+=1
            current_seq=None;current_table=None
            if module=='finance':
                # Aggregates are derived, not sent as critical network events.
                rebuild_finance(db)
            if module=='ui':apply_ui_preferences(db)
            if db.execute('PRAGMA foreign_key_check').fetchone():
                raise CriticalReplayError('FOREIGN_KEY_CONFLICT')
            if applied:
                db.execute("DELETE FROM sqlite_sequence WHERE name='critical_events'")
                db.execute("INSERT INTO sqlite_sequence(name,seq) VALUES('critical_events',?)",(next_seq-1,))
            db.execute('COMMIT')
        except sqlite3.Error as exc:
            if db.in_transaction:db.execute('ROLLBACK')
            # Keep the SQLite error code, plus the event/table (no row values).
            raise CriticalReplayError(getattr(exc,'sqlite_errorname',type(exc).__name__),seq=current_seq,table=current_table) from exc
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        install(db,module)
        if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
            raise ValueError('SQLite integrity error after replay')
        return applied


def recover(snapshot_dir, critical_dir, output_dir):
    snap=Path(snapshot_dir).resolve();critical=Path(critical_dir).resolve();out=Path(output_dir).resolve()
    if out.exists():raise FileExistsError('Recovery output already exists, refusing overwrite')
    if not snap.is_dir() or not critical.is_dir():raise ValueError('Snapshot and critical directories required')
    items=list(snap.glob('chat_*/*.sqlite3.gz'))
    if not items:raise ValueError('No SQLite snapshots in selected timestamp directory')
    out.parent.mkdir(parents=True,exist_ok=True)
    tmp=Path(tempfile.mkdtemp(prefix='critical_recovery_',dir=str(out.parent)))
    try:
        count={}
        for src in sorted(items):
            if src.stem not in ('finance.sqlite3','forwarding.sqlite3','ui.sqlite3'):
                continue
            chat=src.parent.name
            if not re.fullmatch(r'chat_-?\d+',chat):continue
            module=src.name.removesuffix('.sqlite3.gz')
            if module not in ('finance','forwarding','ui'):continue
            dest=tmp/chat/(module+'.sqlite3')
            dest.parent.mkdir(parents=True,exist_ok=True)
            written=0
            with gzip.open(src,'rb') as inp,open(dest,'wb') as target:
                while True:
                    chunk=inp.read(1024*1024)
                    if not chunk:break
                    written+=len(chunk)
                    if written>MAX_DB_BYTES:raise ValueError('Oversized snapshot SQLite')
                    target.write(chunk)
            tail=list((critical/chat/module).glob('*.json.gz'))
            if module in BUSINESS_TABLES:
                # Envelope chat id is also checked here, before applying.
                for f in tail:
                    if read_envelope(f)['chat_id']!=int(chat[5:]):
                        raise ValueError('Critical journal chat mismatch')
                count[(chat,module)]=replay_one(dest,module,tail)
        # Ensure nothing unbacked is silently dropped.
        for folder in critical.glob('chat_*'):
            for module_dir in folder.iterdir():
                if module_dir.is_dir() and list(module_dir.glob('*.json.gz')) and not (tmp/folder.name/(module_dir.name+'.sqlite3')).exists():
                    raise ValueError('Critical events without base snapshot: '+folder.name+'/'+module_dir.name)
        tmp.rename(out)
        return count
    except Exception:
        shutil.rmtree(tmp,ignore_errors=True)
        raise


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--snapshot-dir',required=True)
    p.add_argument('--critical-dir',required=True)
    p.add_argument('--output-dir',required=True)
    a=p.parse_args()
    result=recover(a.snapshot_dir,a.critical_dir,a.output_dir)
    for (chat,mod),n in sorted(result.items()):print(chat,mod,'replayed',n)
    print('RECOVERY_COMPLETED_TO_NEW_DIRECTORY_ONLY')
