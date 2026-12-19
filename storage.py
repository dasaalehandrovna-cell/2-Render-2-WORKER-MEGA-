"""Per-chat SQLite storage. Ledger and category keywords are strictly row-based.

Daily aggregates avoid rescanning all transactions for day views.
"""
import re
import logging
import sqlite3
import uuid
import threading
import time
from contextvars import ContextVar
from contextlib import contextmanager, closing
from critical_sql import install as install_critical, prepare_ui, prepare_history, BUSINESS_TABLES
from google_live import install as install_google_live
from google_technical import install as install_google_technical
from datetime import date
from fast_engine import TIMER_SPECS, timer_kind, request_timeout, normalize_timer
from pathlib import Path

SQL_TRACE=ContextVar('sql_trace',default=None)
BUSINESS_SCOPE=ContextVar('business_scope',default=None)
SHARED_DISPLAY_FIELDS=frozenset(('operation_style','operation_single_line','operation_line_width','operation_bold','operation_ascending','summary_after','peer_unit'))

from mini_diag import MeasuredConnection, sample

_FINANCE_DML=re.compile(r'(?:INSERT(?: OR \w+)? INTO|REPLACE INTO|UPDATE(?: OR \w+)?|DELETE FROM)\s+(?:'+ '|'.join(t.upper() for t in BUSINESS_TABLES['finance'])+r')\b')

class ScopedConnection(MeasuredConnection):
    critical_notify=None
    _critical_pending=False
    google_wake=False
    _google_pending=False
    def _wake_committed(self):
        if self.critical_notify and self._critical_pending and not self.in_transaction:
            self._critical_pending=False
            try:self.critical_notify()
            except Exception as exc:
                # Commit already succeeded; the idle SQL recovery scan still sees the rows.
                logging.getLogger('finance26.mega').warning('MEGA commit signal failed type=%s',type(exc).__name__)
        if self.google_wake and self._google_pending and not self.in_transaction:
            self._google_pending=False
            from google_auto import wake
            wake()
    def _after(self,sql,cur):
        cmd=sql.lstrip().upper()
        if self.critical_notify:
            if cmd.startswith('ROLLBACK') and not cmd.startswith('ROLLBACK TO'):self._critical_pending=False
            elif cur.rowcount>0 and _FINANCE_DML.match(cmd):self._critical_pending=True
            self._wake_committed()
        if self.google_wake:
            if cmd.startswith(('SELECT','PRAGMA','EXPLAIN')):return cur
            if cmd.startswith('ROLLBACK'):self._google_pending=False
            elif cur.rowcount>0 and re.match(r'(?:INSERT(?: OR \w+)? INTO|REPLACE INTO|UPDATE(?: OR \w+)?|DELETE FROM)\s+(?:LEDGER|CATEGORIES|RESERVE_ENTRIES|RESERVE_MODES|FINANCE_CURRENCIES)\b',cmd):self._google_pending=True
            self._wake_committed()
        return cur
    def execute(self,sql,parameters=(),/):return self._after(sql,super().execute(sql,parameters))
    def executemany(self,sql,parameters,/):return self._after(sql,super().executemany(sql,parameters))
    def commit(self):super().commit();self._wake_committed()
    def rollback(self):super().rollback();self._google_pending=False;self._critical_pending=False
    def __exit__(self,*args):
        result=super().__exit__(*args)
        if args[0] is not None:self._google_pending=False;self._critical_pending=False
        else:self._wake_committed()
        return result

class Storage:
    def __init__(self, data_dir):
        self.root = Path(data_dir)
        self.scope_resolver=None
        self.primary_resolver=None
        self._physical=None
        self.on_critical_commit=None
        self._ready = set()
        self._boot_locks = {}  # Per-file bootstrap only; never used by normal SQL requests.

    def finance_id(self,cid):
        cid=int(cid)
        scope=BUSINESS_SCOPE.get()
        if scope and scope[0] is self and cid==scope[1]:return scope[2]
        return int(self.scope_resolver(cid)) if self.scope_resolver else cid

    def physical_storage(self):
        if not self.scope_resolver:return self
        if self._physical is None:
            raw=Storage(self.root)
            raw._ready=self._ready;raw._boot_locks=self._boot_locks
            raw.on_critical_commit=lambda cid,module:self.on_critical_commit(cid,module) if self.on_critical_commit else None
            self._physical=raw
        return self._physical

    def source_event_rows(self,cid,key):
        # A delivery already admitted must survive switching off the shared mode.
        # Read at most the source and system-primary DB, by exact event keys.
        raw=self.physical_storage();cid=int(cid)
        primary=int(self.primary_resolver() or 0) if self.primary_resolver else 0
        for target in dict.fromkeys((self.finance_id(cid),cid,primary if cid>0 else cid)):
            if target and raw._file(target).is_file():
                rows=raw.message_transactions(target,key)
                if rows:return rows
        return []

    def preference_id(self,cid):return self.finance_id(cid)

    def _file(self, cid, module='finance'):
        if module not in {'finance','ui'}: raise ValueError('Invalid module')
        return self.root / f'chat_{int(cid)}' / f'{module}.sqlite3'

    def connect(self, cid, module='finance'):
        trace=SQL_TRACE.get()
        started=time.perf_counter()
        cid=int(cid);physical_chat=cid
        if module=='finance':cid=self.finance_id(cid)
        filename = self._file(cid,module)
        filename.parent.mkdir(parents=True,exist_ok=True)
        busy=request_timeout('sqlite',physical_chat,1)
        db = sqlite3.connect(str(filename),timeout=busy, isolation_level=None,factory=ScopedConnection,uri=True)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        key=(int(cid),module)
        try:
            if key not in self._ready:
                bootstrap_lock=self._boot_locks.setdefault(key,threading.Lock())
                with bootstrap_lock:
                    if key not in self._ready:
                        self._bootstrap(db,module)
                        self._ready.add(key)
            if module=='ui':
                pref=self.preference_id(cid)
                if pref!=cid:
                    # Only the preference reads use the canonical file. Telegram
                    # message IDs, selections and temporary states stay physical.
                    if (pref,'ui') not in self._ready:
                        with closing(self.physical_storage().connect(pref,'ui')):pass
                    db.execute('ATTACH DATABASE ? AS sharedprefs',(self._file(pref,'ui').resolve().as_uri()+'?mode=ro',))
                    db.shared_preferences=True
            db.google_wake=module=='finance'
            if module=='finance' and self.on_critical_commit:
                db.critical_notify=lambda:self.on_critical_commit(cid,module)
            return db
        except Exception:
            db.close()
            raise
        finally:
            elapsed=(time.perf_counter()-started)*1000
            sample('connect',elapsed)
            if trace is not None:
                trace['opens']+=1;trace['connect_ms']+=elapsed

    def _bootstrap(self,db,module):
        db.execute('PRAGMA journal_mode=WAL')
        if module=='finance':
            old=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ledger'").fetchone()
            if old:
                columns={r[1] for r in db.execute('PRAGMA table_info(ledger)')}
                if 'amount_minor' not in columns:
                    if {'update_id','amount','currency','note'}.issubset(columns):
                        self._migrate_v2(db,columns)
                        # Continue additive schema setup for modules introduced later.
                    else:
                        raise RuntimeError('Незнакомая старая схема ledger: миграция остановлена без изменений')
            db.executescript('''
            CREATE TABLE IF NOT EXISTS ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uid TEXT NOT NULL UNIQUE,
                event_key TEXT NOT NULL UNIQUE,
                day_key TEXT NOT NULL,
                amount_minor INTEGER NOT NULL,
                currency TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
                ambiguous INTEGER NOT NULL DEFAULT 0,
                source_message_id INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                origin_chat_id INTEGER,
                origin_uid TEXT NOT NULL DEFAULT '',
                revision INTEGER NOT NULL DEFAULT 1,
                category_manual INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS ledger_day_curr_id ON ledger(day_key,currency,id);
            CREATE INDEX IF NOT EXISTS ledger_curr_day_id ON ledger(currency,day_key,id);
            CREATE INDEX IF NOT EXISTS ledger_cat_day_curr ON ledger(category_id,day_key,currency);
            -- A local edit/delete of forwarded finance belongs to THIS chat only.
            -- Tombstones survive deletion, snapshots and cumulative critical replay.
            CREATE TABLE IF NOT EXISTS forward_local_overrides (
                event_key TEXT PRIMARY KEY,
                action TEXT NOT NULL CHECK(action IN ('edit','delete'))
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL COLLATE NOCASE,
                currency TEXT NOT NULL DEFAULT 'ARS',
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                ,UNIQUE(currency,name)
            );
            CREATE TABLE IF NOT EXISTS category_keywords (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
                keyword TEXT NOT NULL COLLATE NOCASE,
                UNIQUE(category_id,keyword)
            );
            CREATE INDEX IF NOT EXISTS category_kw_cat ON category_keywords(category_id);
            CREATE TABLE IF NOT EXISTS daily_totals (
                day_key TEXT NOT NULL,
                currency TEXT NOT NULL,
                income_minor INTEGER NOT NULL DEFAULT 0,
                expense_minor INTEGER NOT NULL DEFAULT 0,
                net_minor INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(day_key,currency)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS currency_balances (
                currency TEXT PRIMARY KEY,
                balance_minor INTEGER NOT NULL DEFAULT 0
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS reserve_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                currency TEXT NOT NULL,
                label TEXT NOT NULL DEFAULT '',
                amount_minor INTEGER NOT NULL CHECK(amount_minor>0)
            );
            CREATE INDEX IF NOT EXISTS reserve_entries_currency ON reserve_entries(currency,id);
            CREATE TABLE IF NOT EXISTS finance_currencies (
                currency TEXT PRIMARY KEY,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS finance_currency_modes (
                currency TEXT PRIMARY KEY,
                view_mode TEXT NOT NULL DEFAULT 'inherit'
                CHECK(view_mode IN ('inherit','visible','compact','silent'))
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS reserve_modes (
                currency TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0,1))
            ) WITHOUT ROWID;
            ''')
        else:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS panel (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                message_id INTEGER,
                view_date TEXT NOT NULL DEFAULT '',
                currency TEXT NOT NULL DEFAULT '',
                page INTEGER NOT NULL DEFAULT 0,
                currency_page INTEGER NOT NULL DEFAULT 0,
                view_screen TEXT NOT NULL DEFAULT 'day',
                menu_month TEXT NOT NULL DEFAULT '',
                category_id INTEGER,
                category_page INTEGER NOT NULL DEFAULT 0,
                category_list_page INTEGER NOT NULL DEFAULT 0,
                fwd_source INTEGER,
                fwd_target INTEGER,
                fwd_page INTEGER NOT NULL DEFAULT 0,
                report_start TEXT NOT NULL DEFAULT '',
                report_end TEXT NOT NULL DEFAULT '',
                report_kind TEXT NOT NULL DEFAULT 'mon',
                report_category INTEGER,
                report_page INTEGER NOT NULL DEFAULT 0,
                report_min INTEGER,
                report_max INTEGER,
                running_page INTEGER NOT NULL DEFAULT 0,
                running_reserve INTEGER NOT NULL DEFAULT 0,
                peer_digits TEXT NOT NULL DEFAULT '',
                peer_unit TEXT NOT NULL DEFAULT 'сек',
                operation_page INTEGER NOT NULL DEFAULT 0,
                reserve_page INTEGER NOT NULL DEFAULT 0,
                inline_message_id INTEGER,
                operation_style INTEGER NOT NULL DEFAULT 4,
                operation_single_line INTEGER NOT NULL DEFAULT 0,
                operation_line_width INTEGER NOT NULL DEFAULT 28,
                operation_bold INTEGER NOT NULL DEFAULT -1,
                operation_ascending INTEGER NOT NULL DEFAULT 0,
                summary_after INTEGER NOT NULL DEFAULT 0
            );
            INSERT OR IGNORE INTO panel(singleton,view_date,currency,page) VALUES (1,'','',0);
            CREATE TABLE IF NOT EXISTS hybrid_actions (name TEXT PRIMARY KEY,value TEXT NOT NULL) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS report_selection (
                user_id INTEGER NOT NULL,
                ledger_id INTEGER NOT NULL,
                PRIMARY KEY(user_id,ledger_id)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS bulk_selection (
                user_id INTEGER NOT NULL,
                ledger_id INTEGER NOT NULL,
                record_uid TEXT NOT NULL DEFAULT '',
                amount_minor INTEGER NOT NULL DEFAULT 0,
                currency TEXT NOT NULL DEFAULT '',
                record_revision INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(user_id,ledger_id)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS states (
                user_id INTEGER PRIMARY KEY,
                action TEXT NOT NULL,
                category_id INTEGER,
                modified_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                record_uid TEXT NOT NULL DEFAULT '',
                record_revision INTEGER NOT NULL DEFAULT 0,
                state_currency TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS currency_panels (
                currency TEXT PRIMARY KEY,
                view_date TEXT NOT NULL DEFAULT '',
                page INTEGER NOT NULL DEFAULT 0,
                view_screen TEXT NOT NULL DEFAULT 'day',
                menu_month TEXT NOT NULL DEFAULT '',
                category_id INTEGER,
                category_page INTEGER NOT NULL DEFAULT 0,
                category_list_page INTEGER NOT NULL DEFAULT 0,
                report_start TEXT NOT NULL DEFAULT '',
                report_end TEXT NOT NULL DEFAULT '',
                report_kind TEXT NOT NULL DEFAULT 'mon',
                report_category INTEGER,
                report_page INTEGER NOT NULL DEFAULT 0,
                report_min INTEGER,
                report_max INTEGER,
                running_page INTEGER NOT NULL DEFAULT 0,
                running_reserve INTEGER NOT NULL DEFAULT 0,
                operation_page INTEGER NOT NULL DEFAULT 0,
                reserve_page INTEGER NOT NULL DEFAULT 0
            );
            ''')
            bulk_columns={r[1] for r in db.execute('PRAGMA table_info(bulk_selection)')}
            for col,ddl in {'record_uid': "TEXT NOT NULL DEFAULT ''",
                            'amount_minor': 'INTEGER NOT NULL DEFAULT 0',
                            'currency': "TEXT NOT NULL DEFAULT ''",
                            'record_revision': 'INTEGER NOT NULL DEFAULT 0'}.items():
                if col not in bulk_columns:
                    db.execute(f'ALTER TABLE bulk_selection ADD COLUMN {col} {ddl}')
            panel_columns={r[1] for r in db.execute('PRAGMA table_info(panel)')}
            # Only a few single-column, one-time UI migrations; no finance rescan.
            new_columns={
                'mega_page': 'INTEGER NOT NULL DEFAULT 0',
                'currency_page': 'INTEGER NOT NULL DEFAULT 0',
                'view_screen': "TEXT NOT NULL DEFAULT 'day'",
                'menu_month': "TEXT NOT NULL DEFAULT ''",
                'category_id': 'INTEGER',
                'category_page': 'INTEGER NOT NULL DEFAULT 0',
                'category_list_page': 'INTEGER NOT NULL DEFAULT 0',
                'fwd_source': 'INTEGER',
                'fwd_target': 'INTEGER',
                'fwd_page': 'INTEGER NOT NULL DEFAULT 0',
                'report_start': "TEXT NOT NULL DEFAULT ''",
                'report_end': "TEXT NOT NULL DEFAULT ''",
                'report_kind': "TEXT NOT NULL DEFAULT 'mon'",
                'report_category': 'INTEGER',
                'report_page': 'INTEGER NOT NULL DEFAULT 0',
                'report_min':'INTEGER',
                'report_max':'INTEGER',
                'running_page': 'INTEGER NOT NULL DEFAULT 0',
                'running_reserve': 'INTEGER NOT NULL DEFAULT 0',
                'peer_digits': "TEXT NOT NULL DEFAULT ''",
                'peer_unit': "TEXT NOT NULL DEFAULT 'сек'",
                'operation_page': 'INTEGER NOT NULL DEFAULT 0',
                'reserve_page': 'INTEGER NOT NULL DEFAULT 0',
                'inline_message_id': 'INTEGER',
                'operation_style': 'INTEGER NOT NULL DEFAULT 4',
                'operation_single_line': 'INTEGER NOT NULL DEFAULT 0',
                'operation_line_width': 'INTEGER NOT NULL DEFAULT 28',
                'operation_bold': 'INTEGER NOT NULL DEFAULT -1',
                'operation_ascending': 'INTEGER NOT NULL DEFAULT 0',
                'summary_after': 'INTEGER NOT NULL DEFAULT 0',
                'google_period_kind': "TEXT NOT NULL DEFAULT ''",
                'google_period_start': "TEXT NOT NULL DEFAULT ''",
                'google_period_end': "TEXT NOT NULL DEFAULT ''",
                'web_menu_active': 'INTEGER NOT NULL DEFAULT 0',
                'web_menu_nonce': "TEXT NOT NULL DEFAULT ''",
            }
            for col,ddl in new_columns.items():
                if col not in panel_columns:
                    db.execute(f'ALTER TABLE panel ADD COLUMN {col} {ddl}')
            currency_columns={r[1] for r in db.execute('PRAGMA table_info(currency_panels)')}
            for col in ('report_min','report_max'):
                if col not in currency_columns:db.execute(f'ALTER TABLE currency_panels ADD COLUMN {col} INTEGER')
            state_columns={r[1] for r in db.execute('PRAGMA table_info(states)')}
            for col,ddl in {'record_uid': "TEXT NOT NULL DEFAULT ''",
                            'record_revision': 'INTEGER NOT NULL DEFAULT 0',
                            'state_currency': "TEXT NOT NULL DEFAULT ''"}.items():
                if col not in state_columns:
                    db.execute(f'ALTER TABLE states ADD COLUMN {col} {ddl}')
        # Additive 2.6.7 provenance migration, once per SQLite file.
        # Source UID is the durable cross-chat identity; numerical id is UI-only.
        if module == 'finance':
            ledger_cols={r[1] for r in db.execute('PRAGMA table_info(ledger)')}
            migrated=False
            if 'origin_chat_id' not in ledger_cols:
                db.execute('ALTER TABLE ledger ADD COLUMN origin_chat_id INTEGER')
                migrated=True
            if 'origin_uid' not in ledger_cols:
                db.execute("ALTER TABLE ledger ADD COLUMN origin_uid TEXT NOT NULL DEFAULT ''")
                migrated=True
            for col,ddl in {'revision':'INTEGER NOT NULL DEFAULT 1',
                            'category_manual':'INTEGER NOT NULL DEFAULT 0'}.items():
                if col not in ledger_cols:
                    db.execute(f'ALTER TABLE ledger ADD COLUMN {col} {ddl}')
                    migrated=True
            if migrated:
                # Regenerate column-aware critical triggers only on schema upgrade.
                for suffix in ('ai','au','ad'):
                    db.execute(f'DROP TRIGGER IF EXISTS crit_ledger_{suffix}')
            db.execute("CREATE INDEX IF NOT EXISTS ledger_restore_unassigned ON ledger(currency,category_manual,category_id) WHERE amount_minor<0")
            self._migrate_currency_categories(db)
            db.execute('''CREATE UNIQUE INDEX IF NOT EXISTS ledger_origin_uid
                ON ledger(origin_chat_id,origin_uid)
                WHERE origin_chat_id IS NOT NULL AND origin_uid!='' ''')
        # v2.7.3: permit zero-valued finance records in an EXISTING database.
        # This is a single on-disk schema migration at first open, not a scan
        # or rewrite during Telegram button handling.
        if module == 'finance':
            self._migrate_zero_ledger(db)
        # The business journal belongs to finance only. Navigation never emits events.
        if module == 'finance':
            prepare_history(db)
            install_critical(db, 'finance')
            install_google_live(db)
            install_google_technical(db)
        else:
            prepare_ui(db)
            if 'expires_at' not in {r[1] for r in db.execute('PRAGMA table_info(states)')}:
                db.execute('ALTER TABLE states ADD COLUMN expires_at REAL NOT NULL DEFAULT 0')
            if 'operation_anchor' not in {r[1] for r in db.execute('PRAGMA table_info(panel)')}:
                db.execute('ALTER TABLE panel ADD COLUMN operation_anchor INTEGER')
            db.execute('CREATE TABLE IF NOT EXISTS ui_deadlines(user_id INTEGER NOT NULL,kind TEXT NOT NULL,expires_at REAL NOT NULL,PRIMARY KEY(user_id,kind)) WITHOUT ROWID')
            install_critical(db, 'ui')
            install_google_technical(db)

    @staticmethod
    def _migrate_zero_ledger(db):
        """Replace legacy `amount_minor != 0` safely, preserving rows and IDs.

        SQLite cannot DROP a CHECK constraint in place. Clone the schema with
        the sole restriction removed; copy using SQL INSERT..SELECT (no giant
        Python JSON/list), re-create indexes, and COMMIT only after verification.
        Existing critical journal rows remain intact; triggers are regenerated
        by install_critical after this one-time migration.
        """
        ddl_row=db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='ledger'").fetchone()
        if not ddl_row:raise RuntimeError('Missing finance ledger')
        ddl=ddl_row[0] or ''
        amount_check=r'CHECK\s*\(\s*amount_minor\s*(?:!=|<>)\s*0\s*\)'
        if re.search(amount_check,ddl,re.I):
            migrated_ddl=re.sub(amount_check,'',ddl,count=1,flags=re.I)
            migrated_ddl,count=re.subn(
                r'^\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:"ledger"|`ledger`|\[ledger\]|ledger)\s*\(',
                'CREATE TABLE ledger_zero_273 (',migrated_ddl,count=1,flags=re.I)
            if count!=1:raise RuntimeError('Unrecognized ledger schema for zero migration')
            colnames=[r[1] for r in db.execute('PRAGMA table_info(ledger)')]
            if not colnames or any(not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*',x) for x in colnames):
                raise RuntimeError('Unrecognized ledger fields')
            quoted=','.join('"'+x+'"' for x in colnames)
            indexes=[r[0] for r in db.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='ledger' AND sql IS NOT NULL")]
            triggers=[r for r in db.execute(
                "SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name='ledger'")]
            if db.in_transaction:raise RuntimeError('Ledger zero migration must be standalone')
            db.execute('BEGIN IMMEDIATE')
            try:
                original=db.execute('SELECT COUNT(*),COALESCE(SUM(amount_minor),0) FROM ledger').fetchone()
                seqrow=db.execute("SELECT seq FROM sqlite_sequence WHERE name='ledger'").fetchone()
                old_sequence=int(seqrow[0]) if seqrow else 0
                db.execute(migrated_ddl)
                db.execute(f'INSERT INTO ledger_zero_273 ({quoted}) SELECT {quoted} FROM ledger')
                db.execute('DROP TABLE ledger')
                db.execute('ALTER TABLE ledger_zero_273 RENAME TO ledger')
                for index_sql in indexes:db.execute(index_sql)
                for name,trigger_sql in triggers:
                    if not name.startswith('crit_ledger_'):
                        db.execute(trigger_sql)
                db.execute("UPDATE sqlite_sequence SET seq=MAX(seq,?) WHERE name='ledger'",(old_sequence,))
                current=db.execute('SELECT COUNT(*),COALESCE(SUM(amount_minor),0) FROM ledger').fetchone()
                if tuple(current)!=tuple(original) or db.execute('PRAGMA foreign_key_check').fetchone():
                    raise RuntimeError('Ledger zero migration validation failed')
                db.execute('COMMIT')
            except Exception:
                if db.in_transaction:db.execute('ROLLBACK')
                raise

        # Older versions stored zero-value restore rows separately, invisible
        # to the ledger UI. Move them into the standard row-based ledger once.
        has_legacy=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                              "AND name='restore_zero_entries'").fetchone()
        if not has_legacy:return
        if db.in_transaction:raise RuntimeError('Zero restore migration must be standalone')
        db.execute('BEGIN IMMEDIATE')
        try:
            db.execute("""INSERT OR IGNORE INTO ledger
                (uid,event_key,day_key,amount_minor,currency,note,source_message_id,created_at)
                SELECT uid,event_key,day_key,0,currency,note,source_message_id,created_at
                FROM restore_zero_entries""")
            unresolved=db.execute("""SELECT COUNT(*) FROM restore_zero_entries z
                WHERE NOT EXISTS (SELECT 1 FROM ledger l
                    WHERE l.uid=z.uid AND l.event_key=z.event_key AND l.amount_minor=0)""").fetchone()[0]
            if unresolved:raise RuntimeError('Zero-value legacy restore UID/key conflict')
            db.execute('DROP TABLE restore_zero_entries')
            db.execute('COMMIT')
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise

    def _migrate_currency_categories(self,db):
        """One-time currency isolation of legacy categories; NEVER on hot paths.

        Old category IDs belong to ARS. Existing USD/EUR ledger rows get new
        category IDs while immutable finance UIDs, balances and event keys stay.
        FK checks are mandatory before allowing the file to become ready.
        """
        columns={r[1] for r in db.execute('PRAGMA table_info(categories)')}
        if 'currency' in columns:
            return
        if db.in_transaction:raise RuntimeError('Currency migration must be standalone')
        db.execute('PRAGMA foreign_keys=OFF')
        try:
            db.execute('BEGIN IMMEDIATE')
            cats=[dict(r) for r in db.execute('SELECT id,name,created_at FROM categories ORDER BY id')]
            words={c['id']:[x[0] for x in db.execute(
                'SELECT keyword FROM category_keywords WHERE category_id=? ORDER BY id',(c['id'],))]
                for c in cats}
            codes=[r[0] for r in db.execute('''SELECT currency FROM (
                SELECT currency FROM ledger
                UNION SELECT currency FROM reserve_entries
                UNION SELECT currency FROM finance_currencies
            ) WHERE currency!='ARS' ''')]
            db.execute('''CREATE TABLE categories_269 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL COLLATE NOCASE,
                currency TEXT NOT NULL DEFAULT 'ARS',
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(currency,name))''')
            db.execute('''CREATE TABLE category_keywords_269 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category_id INTEGER NOT NULL REFERENCES categories_269(id) ON DELETE CASCADE,
                keyword TEXT NOT NULL COLLATE NOCASE,
                UNIQUE(category_id,keyword))''')
            for index,cat in enumerate(cats,1):
                db.execute('INSERT INTO categories_269(id,name,currency,sort_order,created_at) VALUES(?,?,?,?,?)',
                           (cat['id'],cat['name'],'ARS',index,cat['created_at']))
                for word in words[cat['id']]:
                    db.execute('INSERT INTO category_keywords_269(category_id,keyword) VALUES(?,?)',(cat['id'],word))
            for currency in codes:
                for index,cat in enumerate(cats,1):
                    new_id=db.execute('INSERT INTO categories_269(name,currency,sort_order,created_at) VALUES(?,?,?,?)',
                        (cat['name'],currency,index,cat['created_at'])).lastrowid
                    for word in words[cat['id']]:
                        db.execute('INSERT INTO category_keywords_269(category_id,keyword) VALUES(?,?)',(new_id,word))
                    db.execute('UPDATE ledger SET category_id=? WHERE category_id=? AND currency=?',
                               (new_id,cat['id'],currency))
            db.execute('DROP TABLE category_keywords')
            db.execute('DROP TABLE categories')
            db.execute('ALTER TABLE categories_269 RENAME TO categories')
            db.execute('ALTER TABLE category_keywords_269 RENAME TO category_keywords')
            db.execute('CREATE INDEX category_kw_cat ON category_keywords(category_id)')
            db.execute('COMMIT')
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        finally:db.execute('PRAGMA foreign_keys=ON')
        if db.execute('PRAGMA foreign_key_check').fetchone():
            raise RuntimeError('Currency category migration failed FK validation')
        for table in ('categories','category_keywords'):
            for suffix in ('ai','au','ad'):
                db.execute(f'DROP TRIGGER IF EXISTS crit_{table}_{suffix}')
    def _migrate_v2(self,db,columns):
        # Legacy 2.0: update_id, amount (signed integer minor units), currency, note.
        # Runs only when requested data has an old SQL schema, under one transaction.
        # Never migrates an unknown format or a large JSON record.
        has_date='created_at' in columns
        has_amb='ambiguous' in columns
        old_date='substr(created_at,1,10)' if has_date else "date('now')"
        old_time='created_at' if has_date else 'CURRENT_TIMESTAMP'
        old_amb='ambiguous' if has_amb else '0'
        script='''
          CREATE TABLE ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT NOT NULL UNIQUE,
            event_key TEXT NOT NULL UNIQUE, day_key TEXT NOT NULL,
            amount_minor INTEGER NOT NULL,
            currency TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
            category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
            ambiguous INTEGER NOT NULL DEFAULT 0, source_message_id INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
          );
          CREATE INDEX ledger_day_curr_id ON ledger(day_key,currency,id);
          CREATE INDEX ledger_cat_day_curr ON ledger(category_id,day_key,currency);
          CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
          CREATE TABLE IF NOT EXISTS category_keywords (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
            keyword TEXT NOT NULL COLLATE NOCASE UNIQUE);
          CREATE INDEX IF NOT EXISTS category_kw_cat ON category_keywords(category_id);
          CREATE TABLE IF NOT EXISTS daily_totals (
            day_key TEXT NOT NULL, currency TEXT NOT NULL,
            income_minor INTEGER NOT NULL DEFAULT 0,
            expense_minor INTEGER NOT NULL DEFAULT 0,
            net_minor INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(day_key,currency)) WITHOUT ROWID;
          CREATE TABLE IF NOT EXISTS currency_balances (
            currency TEXT PRIMARY KEY,
            balance_minor INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID;
        '''
        db.execute('BEGIN IMMEDIATE')
        try:
            db.execute('ALTER TABLE ledger RENAME TO ledger_v2_legacy')
            for item in script.split(';'):
                if item.strip():db.execute(item)
            db.execute(f'''INSERT INTO ledger(id,uid,event_key,day_key,amount_minor,currency,note,ambiguous,source_message_id,created_at)
                SELECT id,'v2_'||update_id,'v2upd:'||update_id,{old_date},amount,
                UPPER(currency),COALESCE(note,''),{old_amb},0,{old_time}
                FROM ledger_v2_legacy''')
            db.execute('''INSERT INTO daily_totals(day_key,currency,income_minor,expense_minor,net_minor)
                SELECT day_key,currency,
                SUM(CASE WHEN amount_minor>0 THEN amount_minor ELSE 0 END),
                SUM(CASE WHEN amount_minor<0 THEN -amount_minor ELSE 0 END),
                SUM(amount_minor) FROM ledger GROUP BY day_key,currency''')
            db.execute('''INSERT INTO currency_balances(currency,balance_minor)
                SELECT currency,SUM(amount_minor) FROM ledger GROUP BY currency''')
            db.execute('DROP TABLE ledger_v2_legacy')
            db.execute('COMMIT')
        except Exception:
            db.execute('ROLLBACK')
            raise

    @staticmethod
    def clean_keywords(raw):
        vals = [p.strip().casefold() for p in re.split(r'[,;\n]+',raw)]
        vals = list(dict.fromkeys(x for x in vals if x))
        if len(vals)>25 or any(len(x)>70 for x in vals):
            raise ValueError('Не более 25 ключевых фраз, длина каждой до 70 символов')
        return vals

    @staticmethod
    def match_category(db,note,currency='ARS'):
        if not note: return None
        word = note.casefold()
        rows = db.execute('''SELECT k.category_id,k.keyword FROM category_keywords k
            JOIN categories c ON c.id=k.category_id WHERE c.currency=?
            ORDER BY length(k.keyword) DESC,k.id''',(currency,)).fetchall()
        for row in rows:
            key=row['keyword']
            # Literal substring with word-ish boundaries (also works for multiword phrases).
            pattern = r'(?<!\w)'+re.escape(key)+r'(?!\w)'
            if re.search(pattern,word,re.UNICODE):
                return row['category_id']
        return None

    def backfill_categories_sql(self,db,currencies):
        """Manual restore only: tag unmatched expense rows by current keywords.

        Called in the restore transaction. No large JSON and no full DB rewrite.
        Uses only the selected currencies, unassigned expense rows and the
        already indexed category tables. Manually unassigned rows are excluded.
        """
        currencies=sorted({str(c).upper() for c in currencies})
        if not currencies:return 0
        filled=0
        for currency in currencies:
            keys=db.execute("""SELECT k.category_id,k.keyword FROM category_keywords k
                JOIN categories c ON c.id=k.category_id WHERE c.currency=?
                ORDER BY length(k.keyword) DESC,k.id""",(currency,)).fetchall()
            if not keys:continue
            patterns=[(r['category_id'],re.compile(r'(?<!\w)'+re.escape(r['keyword'])+r'(?!\w)',re.I))
                      for r in keys if r['keyword']]
            if not patterns:continue
            # Only unassigned non-manual expenses. Existing categorizations
            # and daily/overall balances are untouched.
            cursor=db.execute("""SELECT uid,note FROM ledger
                WHERE currency=? AND amount_minor<0 AND category_id IS NULL
                  AND category_manual=0""",(currency,)).fetchall()
            for row in cursor:
                for category_id,pattern in patterns:
                    if pattern.search(row['note']):
                        filled+=db.execute('UPDATE ledger SET category_id=? WHERE uid=? AND category_id IS NULL',
                                           (category_id,row['uid'])).rowcount
                        break
        return filled

    def _reapply_categories_sql(self,db,currency):
        """Re-evaluate automatic expense categories only when rules change.

        Keep manual assignments (including deliberate 'no category'), amounts,
        UIDs and balances. Journal only changed rows through existing triggers.
        """
        rules=db.execute("""SELECT k.category_id,k.keyword FROM category_keywords k
            JOIN categories c ON c.id=k.category_id WHERE c.currency=?
            ORDER BY length(k.keyword) DESC,k.id""",(currency,)).fetchall()
        patterns=[(r['category_id'],re.compile(r'(?<!\w)'+re.escape(r['keyword'])+r'(?!\w)'))
                  for r in rules if r['keyword']]
        changed=0
        # Keyset batches: no materialization of the whole ledger; no re-scan
        # of updated rows. A single existing category-edit transaction is atomic.
        last=0
        while True:
            rows=db.execute("""SELECT id,note,category_id FROM ledger
                WHERE id>? AND currency=? AND amount_minor<0 AND category_manual=0
                ORDER BY id LIMIT 256""",(last,currency)).fetchall()
            if not rows:break
            updates=[]
            for row in rows:
                note=(row['note'] or '').casefold()
                target=next((cat for cat,pattern in patterns if pattern.search(note)),None)
                if target!=row['category_id']:updates.append((target,row['id']))
            if updates:
                db.executemany('UPDATE ledger SET category_id=?,revision=revision+1 WHERE id=?',updates)
                changed+=len(updates)
            last=rows[-1]['id']
        return changed

    def reapply_categories(self,cid,currency):
        currency=self.validate_currency(currency)
        db=self.connect(cid)
        try:
            db.execute('BEGIN IMMEDIATE')
            changed=self._reapply_categories_sql(db,currency)
            db.execute('COMMIT')
            return changed
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        finally:db.close()

    def add_transaction(self,cid,event_key,day_key,tx,message_id,
                        origin_chat_id=None,origin_uid=''):
        db=self.connect(cid)
        try:
            db.execute('BEGIN IMMEDIATE')
            exists=db.execute('SELECT id FROM ledger WHERE event_key=?',(event_key,)).fetchone()
            if exists:
                db.execute('ROLLBACK')
                return False,int(exists['id'])
            if str(event_key).startswith('fwd:') and db.execute(
                'SELECT 1 FROM forward_local_overrides WHERE event_key=?',(event_key,)).fetchone():
                db.execute('ROLLBACK')
                return False,0  # Locally deleted copy cannot be resurrected by a retry.
            cat=self.match_category(db,tx.note,tx.currency) if tx.amount_minor<0 else None
            uid=uuid.uuid4().hex
            cursor=db.execute('''INSERT INTO ledger(uid,event_key,day_key,amount_minor,currency,note,category_id,ambiguous,source_message_id,origin_chat_id,origin_uid)
                          VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                        (uid,event_key,day_key,tx.amount_minor,tx.currency,tx.note,cat,
                         int(tx.ambiguous),message_id,origin_chat_id,str(origin_uid or '')))
            txid=cursor.lastrowid
            income=max(0,tx.amount_minor); expense=max(0,-tx.amount_minor)
            db.execute('''INSERT INTO daily_totals(day_key,currency,income_minor,expense_minor,net_minor)
                          VALUES(?,?,?,?,?) ON CONFLICT(day_key,currency) DO UPDATE SET
                          income_minor=income_minor+excluded.income_minor,
                          expense_minor=expense_minor+excluded.expense_minor,
                          net_minor=net_minor+excluded.net_minor''',
                        (day_key,tx.currency,income,expense,tx.amount_minor))
            db.execute('''INSERT INTO currency_balances(currency,balance_minor) VALUES(?,?)
                          ON CONFLICT(currency) DO UPDATE SET balance_minor=balance_minor+excluded.balance_minor''',
                       (tx.currency,tx.amount_minor))
            db.execute('COMMIT')
            return True,int(txid)
        except Exception:
            if db.in_transaction: db.execute('ROLLBACK')
            raise
        finally: db.close()

    @staticmethod
    def _part_key(base,index):
        if not 1 <= index <= 4:raise ValueError('Допускается 1–4 операции на сообщение')
        return base if index==1 else f'{base}:p{index}'

    def message_transactions(self,cid,base):
        """One indexed lookup per source event, not a whole-ledger scan."""
        db=self.connect(cid)
        try:
            keys=[self._part_key(base,i) for i in range(1,5)]
            query='SELECT * FROM ledger WHERE event_key IN (?,?,?,?) ORDER BY id'
            return [dict(r) for r in db.execute(query,keys)]
        finally:db.close()

    @staticmethod
    def _apply_part(db,key,day,tx,message_id,origin_chat_id=None,origin_uid=''):
        """SQL-only idempotency. Journal deltas and ledger insert share the COMMIT."""
        if str(key).startswith('fwd:') and db.execute(
            'SELECT 1 FROM forward_local_overrides WHERE event_key=?',(key,)).fetchone():
            return False,0
        category=Storage.match_category(db,tx.note,tx.currency) if tx.amount_minor<0 else None
        cur=db.execute("""INSERT OR IGNORE INTO ledger
            (uid,event_key,day_key,amount_minor,currency,note,category_id,ambiguous,source_message_id,origin_chat_id,origin_uid)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (uuid.uuid4().hex,key,day,tx.amount_minor,tx.currency,tx.note,category,int(tx.ambiguous),
             message_id,origin_chat_id,str(origin_uid or '')))
        if not cur.rowcount:
            row=db.execute('SELECT id FROM ledger WHERE event_key=?',(key,)).fetchone()
            return False,int(row[0])
        recid=cur.lastrowid
        Storage._balance_delta(db,day,tx.currency,tx.amount_minor,+1)
        return True,int(recid)

    def add_transactions(self,cid,event_key,day,transactions,message_id,
                         origin_chat_id=None,origin_uids=()):
        """Atomic per-message write: 1 to 4 row-based transactions, one DB connection."""
        transactions=tuple(transactions)
        if not 1<=len(transactions)<=4:
            raise ValueError('Требуется от 1 до 4 финансовых операций')
        db=self.connect(cid)
        try:
            db.execute('BEGIN IMMEDIATE')
            origin_uids=tuple(origin_uids)
            results=[self._apply_part(db,self._part_key(event_key,i),day,tx,message_id,
                    origin_chat_id,origin_uids[i-1] if i<=len(origin_uids) else '')
                     for i,tx in enumerate(transactions,1)]
            db.execute('COMMIT')
            return sum(inserted for inserted,_ in results),[rowid for _,rowid in results]
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        finally:db.close()

    def replace_message_transactions(self,cid,event_key,transactions,day=None,message_id=0,
                                     origin_chat_id=None,origin_uids=()):
        """Edited/deleted source message: update its part rows in one short SQL tx.

        No global record renumber, no JSON books, no unrelated chat updates.
        Original event keys remain stable, even when number of parts changes.
        Optional origin UID uses the index for cross-chat linkage, avoiding
        reliance on Telegram message numbers after a copied message is moved.
        """
        transactions=tuple(transactions or ())
        if len(transactions)>4:raise ValueError('Слишком много операций')
        keys=[self._part_key(event_key,i) for i in range(1,5)]
        db=self.connect(cid)
        try:
            db.execute('BEGIN IMMEDIATE')
            old={r['event_key']:dict(r) for r in db.execute(
                'SELECT * FROM ledger WHERE event_key IN (?,?,?,?)',keys)}
            overrides={r[0] for r in db.execute(
                'SELECT event_key FROM forward_local_overrides WHERE event_key IN (?,?,?,?)',keys)
                } if str(event_key).startswith('fwd:') else set()
            # For cross-chat links UID wins over Telegram message number.
            # Old 2.6.6 copies without UID references fall back to their event key.
            linked={}
            if origin_chat_id is not None:
                for index,src_uid in enumerate(tuple(origin_uids),1):
                    if not src_uid:continue
                    item=db.execute('''SELECT * FROM ledger
                        WHERE origin_chat_id=? AND origin_uid=?''',
                        (int(origin_chat_id),str(src_uid))).fetchone()
                    if item:linked[index]=dict(item)
            changed=0
            for i,key in enumerate(keys):
                row=linked.get(i+1) or old.get(key)
                # A user action on a forwarded row is independent of source edits.
                # A delete tombstone also prevents source updates from re-adding it.
                if key in overrides or (row and row['event_key'] in overrides):
                    continue
                tx=transactions[i] if i<len(transactions) else None
                if row and tx and (row['amount_minor'],row['currency'],row['note'],row['ambiguous'],row['day_key']) == (tx.amount_minor,tx.currency,tx.note,int(tx.ambiguous),day or row['day_key']):
                    continue
                if row:
                    self._balance_delta(db,row['day_key'],row['currency'],row['amount_minor'],-1)
                    if tx is None:
                        db.execute('DELETE FROM ledger WHERE uid=?',(row['uid'],))
                    else:
                        new_day=day or row['day_key']
                        manual=int(bool(row.get('category_manual') and row['currency']==tx.currency and tx.amount_minor<0))
                        category=(row['category_id'] if manual else self.match_category(db,tx.note,tx.currency)) if tx.amount_minor<0 else None
                        db.execute("""UPDATE ledger SET day_key=?,amount_minor=?,currency=?,note=?,
                            ambiguous=?,category_id=?,category_manual=?,revision=revision+1 WHERE uid=?""",
                            (new_day,tx.amount_minor,tx.currency,tx.note,int(tx.ambiguous),category,manual,row['uid']))
                        self._balance_delta(db,new_day,tx.currency,tx.amount_minor,+1)
                    changed+=1
                elif tx is not None:
                    if not day:raise ValueError('New part requires day')
                    self._apply_part(db,key,day,tx,message_id,origin_chat_id,
                                     origin_uids[i] if i<len(origin_uids) else '')
                    changed+=1
            db.execute('COMMIT')
            return changed
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        finally:db.close()

    def verify_finance(self,cid):
        """Explicit diagnostics ONLY. Never called from a normal operation/button."""
        db=self.connect(cid)
        try:
            real={r[0]:r[1] for r in db.execute('SELECT currency,SUM(amount_minor) FROM ledger GROUP BY currency')}
            agg={r[0]:r[1] for r in db.execute('SELECT currency,SUM(net_minor) FROM daily_totals GROUP BY currency')}
            total={r[0]:r[1] for r in db.execute('SELECT currency,balance_minor FROM currency_balances')}
            mismatch={c:(real.get(c,0),agg.get(c,0),total.get(c,0))
                      for c in real.keys()|agg.keys()|total.keys()
                      if len({real.get(c,0),agg.get(c,0),total.get(c,0)})>1}
            return {'ok':not mismatch,'mismatches':mismatch,'currencies':len(real)}
        finally:db.close()

    def currencies(self,cid,*,_db=None):
        db=_db if _db is not None else self.connect(cid)
        try:
            return [x[0] for x in db.execute('''SELECT currency FROM finance_currencies
                UNION SELECT currency FROM currency_balances
                ORDER BY currency''').fetchall()]
        finally:
            if _db is None:db.close()

    @staticmethod
    def validate_currency(currency):
        value=str(currency or '').strip().upper()
        if not re.fullmatch(r'[A-Z]{3,10}',value):
            raise ValueError('Код валюты: 3–10 латинских букв')
        return value

    def ensure_currency(self,cid,currency):
        currency=self.validate_currency(currency)
        db=self.connect(cid)
        try:
            db.execute('INSERT OR IGNORE INTO finance_currencies(currency) VALUES(?)',(currency,))
        finally:db.close()
        return currency

    def remove_unused_currency(self,cid,currency):
        currency=self.validate_currency(currency)
        if currency=='ARS':raise ValueError('ARS — основная валюта, убрать нельзя')
        db=self.connect(cid)
        try:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM currency_history WHERE currency=?',(currency,)).fetchone():
                raise ValueError('В этой валюте уже были операции; убрать нельзя')
            changed=db.execute('DELETE FROM finance_currencies WHERE currency=?',(currency,)).rowcount
            db.execute('COMMIT')
            return bool(changed)
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        finally:db.close()

    def unused_currencies(self,cid):
        db=self.connect(cid)
        try:return [r[0] for r in db.execute("SELECT currency FROM finance_currencies WHERE currency!='ARS' AND currency NOT IN (SELECT currency FROM currency_history) ORDER BY currency")]
        finally:db.close()

    def reserve_summary(self,cid,currency,balance,*,_db=None):
        db=_db if _db is not None else self.connect(cid)
        try:
            row=db.execute('SELECT enabled, CASE WHEN enabled=1 THEN (SELECT COALESCE(SUM(amount_minor),0) FROM reserve_entries WHERE currency=?) ELSE 0 END FROM reserve_modes WHERE currency=?',(currency,currency)).fetchone()
            enabled=bool(row and row[0])
            target=row[1] if enabled else 0
            effective=min(max(int(balance),0),target) if enabled else 0
            return dict(enabled=enabled,target=target,effective=effective,available=int(balance)-effective)
        finally:
            if _db is None:db.close()

    def reserve_config(self,cid,_db=None):
        # One grouped indexed local query; no ledger scan. None means never configured.
        db=_db if _db is not None else self.connect(cid)
        try:return {r[0]:int(r[1]) if r[2] else 0 for r in db.execute('''SELECT c.currency,COALESCE(SUM(e.amount_minor),0),COALESCE(m.enabled,0)
          FROM (SELECT currency FROM reserve_entries UNION SELECT currency FROM reserve_modes) c
          LEFT JOIN reserve_modes m ON m.currency=c.currency LEFT JOIN reserve_entries e ON e.currency=c.currency GROUP BY c.currency''')}
        finally:
            if _db is None:db.close()

    def reserve_replace(self,cid,currency,entries):
        # Explicit user edit of a small list (max 30), retaining IDs for unchanged entries.
        entries=[(str(label).strip()[:80],int(amount)) for label,amount in entries]
        if not 1<=len(entries)<=30 or any(a<=0 for _,a in entries):raise ValueError('Нужно 1–30 положительных сумм')
        db=self.connect(cid)
        try:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT id,label,amount_minor FROM reserve_entries WHERE currency=? ORDER BY id',(currency,)).fetchall()
            for i,(label,amount) in enumerate(entries):
                if i>=len(old):db.execute('INSERT INTO reserve_entries(currency,label,amount_minor) VALUES(?,?,?)',(currency,label,amount))
                elif (old[i][1],old[i][2])!=(label,amount):db.execute('UPDATE reserve_entries SET label=?,amount_minor=? WHERE id=?',(label,amount,old[i][0]))
            for row in old[len(entries):]:db.execute('DELETE FROM reserve_entries WHERE id=?',(row[0],))
            db.execute('INSERT INTO reserve_modes(currency,enabled) VALUES(?,1) ON CONFLICT(currency) DO UPDATE SET enabled=1 WHERE enabled!=1',(currency,))
            db.execute('COMMIT')
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        finally:db.close()

    def currency_view_mode(self,cid,currency,default='visible'):
        db=self.connect(cid)
        try:
            row=db.execute('SELECT view_mode FROM finance_currency_modes WHERE currency=?',
                           (currency,)).fetchone()
            mode=row[0] if row else 'inherit'
            return default if mode=='inherit' else mode
        finally:db.close()

    def set_currency_view_mode(self,cid,currency,mode):
        currency=self.validate_currency(currency)
        if mode not in ('inherit','visible','compact','silent'):
            raise ValueError('Неизвестный режим окна')
        db=self.connect(cid)
        try:db.execute('''INSERT INTO finance_currency_modes(currency,view_mode) VALUES(?,?)
                 ON CONFLICT(currency) DO UPDATE SET view_mode=excluded.view_mode''',(currency,mode))
        finally:db.close()

    def summary(self,cid,day,currency,*,_db=None):
        db=_db if _db is not None else self.connect(cid)
        try:
            # Sum daily aggregates, not ledger rows.
            opening,income,expense,balance=db.execute("""SELECT
                COALESCE((SELECT SUM(net_minor) FROM daily_totals WHERE currency=? AND day_key<?),0),
                COALESCE(d.income_minor,0),COALESCE(d.expense_minor,0),
                COALESCE((SELECT balance_minor FROM currency_balances WHERE currency=?),0)
                FROM (SELECT 1) LEFT JOIN daily_totals d ON d.day_key=? AND d.currency=?""",
                (currency,day,currency,day,currency)).fetchone()
            return dict(opening=opening,income=income,expense=expense,closing=opening+income-expense,chat_balance=balance)
        finally:
            if _db is None:db.close()

    def month_summary(self,cid,month,currency):
        """Monthly finance view from daily totals; category breakdown on demand.

        Called only when the month screen is open. Not an inbound hot-path scan.
        """
        year,mo=map(int,month.split('-'))
        if not (2000<=year<=2100 and 1<=mo<=12):raise ValueError('Invalid month')
        end=self._next_month(month)+'-01'
        start=month+'-01'
        db=self.connect(cid)
        try:
            row=db.execute("""SELECT
                 COALESCE(SUM(CASE WHEN day_key<? THEN net_minor ELSE 0 END),0),
                 COALESCE(SUM(CASE WHEN day_key>=? THEN income_minor ELSE 0 END),0),
                 COALESCE(SUM(CASE WHEN day_key>=? THEN expense_minor ELSE 0 END),0)
                 FROM daily_totals WHERE currency=? AND day_key<?""",
                 (start,start,start,currency,end)).fetchone()
            opening,income,expense=(int(v or 0) for v in row)
            cats=[dict(r) for r in db.execute("""SELECT COALESCE(c.name,'Без статьи') AS name,
                SUM(-l.amount_minor) AS expense_minor, COUNT(*) AS record_count
                FROM ledger l LEFT JOIN categories c ON l.category_id=c.id
                WHERE l.currency=? AND l.day_key>=? AND l.day_key<? AND l.amount_minor<0
                GROUP BY l.category_id ORDER BY expense_minor DESC LIMIT 8""",
                (currency,start,end))]
            movements={str(r[0]):int(r[1]) for r in db.execute(
                "SELECT day_key,net_minor FROM daily_totals WHERE currency=? AND day_key>=? AND day_key<? ORDER BY day_key",
                (currency,start,end))}
            # At most 31 indexed daily aggregates. Carry forward balances on inactive days.
            from datetime import date as _date, timedelta as _timedelta
            cursor=_date.fromisoformat(start); last=max(movements,default=''); balance=opening; series=[]
            while cursor.isoformat()<=last:
                key=cursor.isoformat();balance+=movements.get(key,0);series.append({'day':key,'balance':balance});cursor+=_timedelta(days=1)
            return dict(opening=opening,income=income,expense=expense,
                        closing=opening+income-expense,articles=cats,series=series)
        finally:db.close()

    def month_movements(self,cid,month,currency,offset=0,limit=120,ascending=False):
        start=month+'-01';end=self._next_month(month)+'-01'
        direction='ASC' if ascending else 'DESC'
        with closing(self.connect(cid)) as db:
            return [dict(r) for r in db.execute(f"SELECT id,day_key,amount_minor,note FROM ledger WHERE currency=? AND day_key>=? AND day_key<? ORDER BY day_key {direction},id {direction} LIMIT ? OFFSET ?",(currency,start,end,limit,max(0,offset)))]

    def calendar_transaction_days(self,cid,month,currency):
        """One indexed month-range query; never one query per calendar day."""
        if not re.fullmatch(r'\d{4}-(?:0[1-9]|1[0-2])',str(month)):
            return set()
        start=month+'-01'
        year,mo=map(int,month.split('-'))
        end=f'{year+1:04d}-01-01' if mo==12 else f'{year:04d}-{mo+1:02d}-01'
        db=self.connect(cid)
        try:
            return {row[0] for row in db.execute(
                'SELECT DISTINCT day_key FROM ledger WHERE day_key>=? AND day_key<?'+(' AND currency=?' if currency is not None else ''),
                (start,end,currency) if currency is not None else (start,end))}
        finally:db.close()

    def calendar_activity(self,cid,month,currency):
        year,mo=map(int,month.split('-'))
        start=month+'-01';end=f'{year+1:04d}-01-01' if mo==12 else f'{year:04d}-{mo+1:02d}-01'
        with closing(self.connect(cid)) as db:
            rows=list(db.execute("SELECT day_key, MAX(currency=?), MAX(currency=? AND amount_minor<0), MAX(currency=? AND amount_minor>0) FROM ledger WHERE day_key>=? AND day_key<? GROUP BY day_key ORDER BY day_key",(currency,currency,currency,start,end)))
        return {'days':[r[0] for r in rows],'currency_days':[r[0] for r in rows if r[1]],'activity':{r[0]:('both' if r[2] and r[3] else 'expense' if r[2] else 'income' if r[3] else 'zero') for r in rows if r[1]}}

    def entries(self,cid,day,currency,page=0,category_id=None,limit=7,ascending=False,*,anchor=None):
        with closing(self.connect(cid)) as db:
            clauses=['l.day_key=?','l.currency=?']; args=[day,currency]
            if category_id == 0:clauses.extend(['l.category_id IS NULL','l.amount_minor<0'])
            elif category_id is not None:clauses.append('l.category_id=?');args.append(category_id)
            if anchor is not None:clauses.append('l.id'+('>?' if ascending else '<?'));args.append(int(anchor))
            direction='ASC' if ascending else 'DESC'
            fields='l.id,l.uid,l.revision,l.amount_minor,l.note,l.ambiguous,l.category_id,c.name category_name'
            base=' FROM ledger l LEFT JOIN categories c ON c.id=l.category_id WHERE '+' AND '.join(clauses)+' ORDER BY l.id '+direction+' LIMIT ? OFFSET ?'
            args.extend([limit+1,0 if anchor is not None else max(0,page)*limit])
            if category_id is None:
                # Page materialized once; prefix count once in the same SQL snapshot.
                sql='WITH p AS MATERIALIZED (SELECT '+fields+base+'), prefix AS MATERIALIZED (SELECT COUNT(*) AS n FROM ledger WHERE currency=? AND day_key>=? AND (day_key,id)<=(?,(SELECT id FROM p ORDER BY id '+direction+' LIMIT 1))) SELECT p.*,prefix.n '+('+' if ascending else '-')+' (ROW_NUMBER() OVER (ORDER BY p.id '+direction+')-1) AS month_number FROM p CROSS JOIN prefix ORDER BY p.id '+direction
                rows=[dict(r) for r in db.execute(sql,args+[currency,day[:7]+'-01',day])]
            else:
                sql='SELECT '+fields+", (SELECT COUNT(*) FROM ledger seq WHERE seq.currency=l.currency AND seq.day_key>=substr(l.day_key,1,7)||'-01' AND (seq.day_key<l.day_key OR (seq.day_key=l.day_key AND seq.id<=l.id))) AS month_number"+base
                rows=[dict(r) for r in db.execute(sql,args)]
            return rows[:limit],len(rows)>limit

    def mini_day(self,cid,day,currency='',page=0,limit=30,ascending=False,*,journal=False):
        """One read snapshot for Mini App: exact totals and bounded ledger page."""
        with closing(self.connect(cid)) as db:
            db.execute('BEGIN')
            codes=[r[0] for r in db.execute('SELECT currency FROM finance_currencies UNION SELECT currency FROM currency_balances ORDER BY currency')] or ['ARS']
            currency=currency or ('ARS' if 'ARS' in codes else codes[0])
            if currency not in codes:raise ValueError('Unknown currency')
            opening,income,expense,balance,count=db.execute("""SELECT
                COALESCE((SELECT SUM(net_minor) FROM daily_totals WHERE currency=? AND day_key<?),0),
                COALESCE(d.income_minor,0),COALESCE(d.expense_minor,0),
                COALESCE((SELECT balance_minor FROM currency_balances WHERE currency=?),0),
                (SELECT COUNT(*) FROM ledger WHERE day_key=? AND currency=?)
                FROM (SELECT 1) LEFT JOIN daily_totals d ON d.day_key=? AND d.currency=?""",
                (currency,day,currency,day,currency,day,currency)).fetchone()
            order='ASC' if ascending else 'DESC'
            sign='+' if ascending else '-'
            rows=[dict(r) for r in db.execute(f"""WITH p AS MATERIALIZED (
                SELECT l.id,l.uid,l.revision,l.amount_minor,l.note,l.created_at,c.name category_name
                FROM ledger l LEFT JOIN categories c ON c.id=l.category_id
                WHERE l.day_key=? AND l.currency=? ORDER BY l.id {order} LIMIT ? OFFSET ?),
                prefix AS MATERIALIZED (SELECT COUNT(*) n FROM ledger WHERE currency=? AND day_key>=?
                    AND (day_key,id)<=(?,(SELECT id FROM p ORDER BY id {order} LIMIT 1)))
                SELECT p.*,prefix.n{sign}(ROW_NUMBER() OVER (ORDER BY p.id {order})-1) month_number
                FROM p CROSS JOIN prefix ORDER BY p.id {order}""",(day,currency,limit+1,page*limit,currency,day[:7]+'-01',day))]
            summary=dict(opening=opening,income=income,expense=expense,closing=opening+income-expense,chat_balance=balance)
            if journal:
                # Same reserve semantics as 2.7.70.20, read in the ledger snapshot.
                summary['_reserve']=self.reserve_summary(cid,currency,balance,_db=db)
                if rows:
                    cmp='<' if ascending else '<='
                    prefix=db.execute('SELECT COALESCE(SUM(amount_minor),0) FROM ledger WHERE day_key=? AND currency=? AND id'+cmp+'?',(day,currency,rows[0]['id'])).fetchone()[0]
                    value=opening+prefix
                    for row in rows:
                        if ascending:value+=row['amount_minor']
                        row['after']=value
                        if not ascending:value-=row['amount_minor']
            db.execute('COMMIT')
        return currency,codes,summary,count,rows[:limit],len(rows)>limit

    def previous_operation_anchor(self,cid,day,currency,first_id,limit,ascending=False):
        # Seek in the opposite direction. One extra ID marks the previous page's anchor.
        with closing(self.connect(cid)) as db:
            rows=db.execute('SELECT id FROM ledger WHERE day_key=? AND currency=? AND id'+('<' if ascending else '>')+'? ORDER BY id '+('DESC' if ascending else 'ASC')+' LIMIT ?', (day,currency,first_id,limit+1)).fetchall()
            return rows[-1][0] if len(rows)>limit else None

    def dashboard_data(self,cid,day,currency,ascending=False):
        """One short, consistent SQLite read transaction; no pooled connections."""
        with closing(self.connect(cid)) as db:
            db.execute('BEGIN')
            codes=self.currencies(cid,_db=db)
            if not codes:codes=[currency or 'ARS']
            currency=currency if currency in codes else codes[0]
            summary=self.summary(cid,day,currency,_db=db)
            entries,more,count=self.day_movements(cid,day,currency,ascending=ascending,_db=db,_with_count=True)
            reserve=self.reserve_summary(cid,currency,summary['chat_balance'],_db=db)
            db.execute('COMMIT')
        return currency,codes,summary,entries,more,reserve,count

    def day_operation_count(self,cid,day,currency):
        with closing(self.connect(cid)) as db:
            return int(db.execute('SELECT COUNT(*) FROM ledger WHERE day_key=? AND currency=?',(day,currency)).fetchone()[0])

    def day_movements(self,cid,day,currency,limit=600,ascending=False,*,_db=None,_with_count=False):
        """Single-day indexed rows and a single month-prefix count (no N² scans)."""
        db=_db if _db is not None else self.connect(cid)
        try:
            month=day[:7]+'-01'
            before=db.execute("""SELECT COUNT(*) FROM ledger
                WHERE currency=? AND day_key>=? AND day_key<?""",
                (currency,month,day)).fetchone()[0]
            rows=db.execute("""SELECT l.id,l.uid,l.amount_minor,l.note,l.ambiguous,
                l.category_id,c.name AS category_name
                FROM ledger l LEFT JOIN categories c ON c.id=l.category_id
                WHERE l.day_key=? AND l.currency=? ORDER BY l.id """+("ASC" if ascending else "DESC")+" LIMIT ?",
                (day,currency,int(limit)+1)).fetchall()
            has_more=len(rows)>limit
            result=[]
            total=before
            count=db.execute('SELECT COUNT(*) FROM ledger WHERE currency=? AND day_key=?',(currency,day)).fetchone()[0] if has_more and (not ascending or _with_count) else len(rows)
            if not ascending:total+=count
            for i,r in enumerate(rows[:limit],1):
                entry=dict(r);entry['month_number']=before+i if ascending else total-i+1;result.append(entry)
            return (result,has_more,count) if _with_count else (result,has_more)
        finally:
            if _db is None:db.close()

    def categories(self,cid,currency='ARS'):
        db=self.connect(cid)
        try:
            return [dict(r) for r in db.execute('''SELECT c.id,c.name,c.currency,c.sort_order,
                COUNT(k.id) keywords FROM categories c LEFT JOIN category_keywords k ON c.id=k.category_id
                WHERE c.currency=? GROUP BY c.id ORDER BY c.sort_order,c.id''',(currency,)).fetchall()]
        finally:db.close()

    def category(self,cid,catid,currency=None):
        if catid == 0:
            return dict(id=0,name='Без статьи',currency=currency,sort_order=0,keywords=[],system=True)
        db=self.connect(cid)
        try:
            row=db.execute('SELECT id,name,currency,sort_order FROM categories WHERE id=?'+
                           (' AND currency=?' if currency is not None else ''),
                           (catid,currency) if currency is not None else (catid,)).fetchone()
            if not row:return None
            words=[r[0] for r in db.execute('SELECT keyword FROM category_keywords WHERE category_id=? ORDER BY keyword',(catid,))]
            return dict(id=row['id'],name=row['name'],currency=row['currency'],
                        sort_order=row['sort_order'],keywords=words)
        finally:db.close()

    def add_category(self,cid,name,currency='ARS'):
        name=name.strip()
        if not name or len(name)>55:raise ValueError('Название от 1 до 55 символов')
        currency=self.validate_currency(currency)
        db=self.connect(cid)
        try:
            db.execute('BEGIN IMMEDIATE')
            next_order=db.execute('SELECT COALESCE(MAX(sort_order),0)+1 FROM categories WHERE currency=?',
                                  (currency,)).fetchone()[0]
            db.execute('INSERT INTO categories(name,currency,sort_order) VALUES(?,?,?)',
                       (name,currency,next_order))
            catid=db.execute('SELECT last_insert_rowid()').fetchone()[0]
            db.execute('COMMIT')
            return catid
        except Exception as exc:
            if db.in_transaction:db.execute('ROLLBACK')
            if isinstance(exc,sqlite3.IntegrityError) and 'UNIQUE constraint failed: categories.currency, categories.name' in str(exc):raise ValueError(f'Статья «{name}» уже существует в валюте {currency}. Выберите другое название.') from None
            raise
        finally: db.close()

    def update_category(self,cid,catid,name,currency=None):
        name=name.strip()
        if not name or len(name)>55:raise ValueError('Название от 1 до 55 символов')
        db=self.connect(cid)
        try:
            return db.execute('UPDATE categories SET name=? WHERE id=?'+
                              (' AND currency=?' if currency is not None else ''),
                              (name,catid,currency) if currency is not None else (name,catid)).rowcount==1
        except sqlite3.IntegrityError as exc:
            if 'UNIQUE constraint failed: categories.currency, categories.name' in str(exc):raise ValueError(f'Статья «{name}» уже существует. Выберите другое название.') from None
            raise
        finally:db.close()

    def set_keywords(self,cid,catid,raw,currency=None):
        words=self.clean_keywords(raw)
        db=self.connect(cid)
        try:
            db.execute('BEGIN IMMEDIATE')
            category=db.execute('SELECT currency FROM categories WHERE id=?'+
                              (' AND currency=?' if currency is not None else ''),
                              (catid,currency) if currency is not None else (catid,)).fetchone()
            if not category:
                raise ValueError('Статья выбранной валюты не найдена')
            self._assert_keywords_free(db,category['currency'],catid,words)
            db.execute('DELETE FROM category_keywords WHERE category_id=?',(catid,))
            db.executemany('INSERT INTO category_keywords(category_id,keyword) VALUES(?,?)',[(catid,w) for w in words])
            self._reapply_categories_sql(db,category['currency'])
            db.execute('COMMIT')
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        finally:db.close()

    def delete_category(self,cid,catid,currency=None):
        db=self.connect(cid)
        try:
            db.execute('BEGIN IMMEDIATE')
            # A deleted manual category must not leave its transactions frozen
            # as 'manually uncategorized'. Reset only its referenced ledger rows.
            db.execute('UPDATE ledger SET category_manual=0,revision=revision+1 '
                       'WHERE category_id=?'+(' AND currency=?' if currency is not None else ''),
                       (catid,currency) if currency is not None else (catid,))
            # Category FK SET NULL retains ALL financial ledger entries.
            count=db.execute('DELETE FROM categories WHERE id=?'+
                             (' AND currency=?' if currency is not None else ''),
                             (catid,currency) if currency is not None else (catid,)).rowcount
            db.execute('COMMIT')
            return count>0
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        finally:db.close()

    def save_category_details(self,cid,currency,name,keywords,catid=None):
        """One short transaction for category name + keywords; indexed and scoped."""
        currency=self.validate_currency(currency)
        name=str(name).strip()
        if not 1<=len(name)<=55:raise ValueError('Название статьи: 1–55 символов')
        words=self.clean_keywords(keywords)
        db=self.connect(cid)
        try:
            db.execute('BEGIN IMMEDIATE')
            if catid is None:
                order=db.execute('SELECT COALESCE(MAX(sort_order),0)+1 FROM categories WHERE currency=?',
                                 (currency,)).fetchone()[0]
                catid=db.execute('INSERT INTO categories(currency,name,sort_order) VALUES(?,?,?)',
                                 (currency,name,order)).lastrowid
            else:
                if not db.execute('UPDATE categories SET name=? WHERE id=? AND currency=?',
                        (name,int(catid),currency)).rowcount:
                    raise ValueError('Статья этой валюты не найдена')
                db.execute('DELETE FROM category_keywords WHERE category_id=?',(catid,))
            self._assert_keywords_free(db,currency,catid,words)
            db.executemany('INSERT INTO category_keywords(category_id,keyword) VALUES(?,?)',
                           [(catid,word) for word in words])
            self._reapply_categories_sql(db,currency)
            db.execute('COMMIT')
            return int(catid)
        except Exception as exc:
            if db.in_transaction:db.execute('ROLLBACK')
            if isinstance(exc,sqlite3.IntegrityError) and 'UNIQUE constraint failed: categories.currency, categories.name' in str(exc):raise ValueError(f'Статья «{name}» уже существует в валюте {currency}. Выберите другое название.') from None
            raise
        finally:db.close()

    @staticmethod
    def _assert_keywords_free(db,currency,catid,words):
        if not words:return
        row=db.execute('''SELECT 1 FROM category_keywords k JOIN categories c
                ON c.id=k.category_id WHERE c.currency=? AND c.id!=? AND k.keyword IN ('''+
                ','.join('?' for _ in words)+''') LIMIT 1''',
                [currency,catid]+words).fetchone()
        if row:raise sqlite3.IntegrityError('Ключевые слова не должны повторяться внутри одной валюты')

    def reorder_category(self,cid,currency,catid,new_position):
        """Change only rows between the old and new positions, not the ledger."""
        currency=self.validate_currency(currency)
        db=self.connect(cid)
        try:
            db.execute('BEGIN IMMEDIATE')
            ordered=[r[0] for r in db.execute('SELECT id FROM categories WHERE currency=? ORDER BY sort_order,id',
                                              (currency,))]
            if catid not in ordered:raise ValueError('Статья не принадлежит валюте')
            new_position=int(new_position)
            if not 1<=new_position<=len(ordered):raise ValueError('Неверная позиция')
            previous=ordered.index(catid)
            ordered.pop(previous)
            ordered.insert(new_position-1,catid)
            low=min(previous,new_position-1);high=max(previous,new_position-1)
            db.executemany('UPDATE categories SET sort_order=? WHERE id=?',
                           [(i+1,ordered[i]) for i in range(low,high+1)])
            db.execute('COMMIT')
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        finally:db.close()

    def category_month_totals(self,cid,currency,month):
        """Only on categories screen, not during receipt of finance messages."""
        db=self.connect(cid)
        try:
            return {r[0] or 0:int(r[1] or 0) for r in db.execute('''SELECT category_id,SUM(-amount_minor)
                 FROM ledger WHERE currency=? AND day_key>=? AND day_key<?
                 AND amount_minor<0 GROUP BY category_id''',
                 (currency,month+'-01',self._next_month(month)+'-01'))}
        finally:db.close()

    def assign_category(self,cid,record_uid,currency,category_id,expected_revision=None):
        """Manual per-currency category assignment never touches money aggregates."""
        db=self.connect(cid)
        try:
            db.execute('BEGIN IMMEDIATE')
            if category_id is not None:
                if not db.execute('SELECT 1 FROM categories WHERE id=? AND currency=?',
                                  (int(category_id),currency)).fetchone():
                    raise ValueError('Статья чужой валюты недоступна')
            row=db.execute('SELECT uid,amount_minor,currency,event_key,revision FROM ledger WHERE uid=?',
                           (record_uid,)).fetchone()
            if not row or row['currency']!=currency or row['amount_minor']>=0:
                raise ValueError('Недоступная расходная операция')
            if expected_revision is not None and row['revision']!=expected_revision:raise ValueError('Запись изменилась. Обновите экран.')
            if row['event_key'].startswith('fwd:'):
                db.execute('''INSERT INTO forward_local_overrides(event_key,action) VALUES(?,'edit')
                    ON CONFLICT(event_key) DO UPDATE SET action='edit' ''',(row['event_key'],))
            count=db.execute('UPDATE ledger SET category_id=?,category_manual=1,revision=revision+1 WHERE uid=?',
                             (category_id,record_uid)).rowcount
            db.execute('COMMIT')
            return count==1
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        finally:db.close()

    def category_stat(self,cid,catid,day,currency):
        db=self.connect(cid)
        try:
            x=db.execute('''SELECT COALESCE(SUM(CASE WHEN amount_minor < 0 THEN -amount_minor ELSE 0 END),0),
                COALESCE(SUM(CASE WHEN amount_minor > 0 THEN amount_minor ELSE 0 END),0),COUNT(*)
                FROM ledger WHERE '''+('category_id IS NULL AND amount_minor<0' if catid==0 else 'category_id=?')+' AND day_key=? AND currency=?',((day,currency) if catid==0 else (catid,day,currency))).fetchone()
            return dict(expense=x[0],income=x[1],count=x[2])
        finally:db.close()

    def category_month_stat(self,cid,catid,month,currency):
        db=self.connect(cid)
        try:
            row=db.execute('SELECT COALESCE(SUM(CASE WHEN amount_minor<0 THEN -amount_minor ELSE 0 END),0), '
                   'COALESCE(SUM(CASE WHEN amount_minor>0 THEN amount_minor ELSE 0 END),0),COUNT(*) '
                   'FROM ledger WHERE '+('category_id IS NULL AND amount_minor<0' if catid==0 else 'category_id=?')+' AND currency=? AND day_key>=? AND day_key<?',
                   (() if catid==0 else (catid,))+(currency,month+'-01',self._next_month(month)+'-01')).fetchone()
            return dict(expense=row[0],income=row[1],count=row[2])
        finally:db.close()

    @staticmethod
    def _next_month(month):
        y,m=map(int,month.split('-'))
        return f'{y+1:04d}-01' if m==12 else f'{y:04d}-{m+1:02d}'

    # --- Finance 2.6.2: fixed per-currency reserves (Гомонок), row-based ---
    def reserve(self,cid,currency,balance=None):
        db=self.connect(cid)
        try:
            rows=[dict(r) for r in db.execute(
                'SELECT id,label,amount_minor FROM reserve_entries WHERE currency=? ORDER BY id',(currency,))]
            mode=db.execute('SELECT enabled FROM reserve_modes WHERE currency=?',(currency,)).fetchone()
            if balance is None:
                x=db.execute('SELECT balance_minor FROM currency_balances WHERE currency=?',(currency,)).fetchone()
                balance=int(x[0]) if x else 0
            target=sum(r['amount_minor'] for r in rows)
            enabled=bool(mode[0]) if mode else False
            effective=min(max(int(balance),0),target) if enabled else 0
            return dict(entries=rows,enabled=enabled,target=target,effective=effective,
                        available=int(balance)-effective,balance=int(balance))
        finally:db.close()

    def set_reserve_enabled(self,cid,currency,enabled):
        db=self.connect(cid)
        try:
            db.execute('INSERT INTO reserve_modes(currency,enabled) VALUES(?,?) ON CONFLICT(currency) '
                       'DO UPDATE SET enabled=excluded.enabled',(currency,int(bool(enabled))))
        finally:db.close()

    def reserve_add(self,cid,currency,label,amount_minor):
        label=str(label).strip()[:80]
        amount_minor=int(amount_minor)
        if amount_minor<=0:raise ValueError('Сумма резерва должна быть больше нуля')
        db=self.connect(cid)
        try:
            return db.execute('INSERT INTO reserve_entries(currency,label,amount_minor) VALUES(?,?,?)',
                              (currency,label,amount_minor)).lastrowid
        finally:db.close()

    def reserve_change(self,cid,currency,record_id,label,amount_minor):
        if int(amount_minor)<=0:raise ValueError('Сумма должна быть больше нуля')
        db=self.connect(cid)
        try:
            return db.execute('UPDATE reserve_entries SET label=COALESCE(?,label),amount_minor=? '
                'WHERE id=? AND currency=?',(str(label).strip()[:80] if label is not None and str(label).strip() else None,int(amount_minor),int(record_id),currency)).rowcount==1
        finally:db.close()

    def reserve_remove(self,cid,currency,record_id):
        db=self.connect(cid)
        try:return db.execute('DELETE FROM reserve_entries WHERE id=? AND currency=?',
                              (int(record_id),currency)).rowcount==1
        finally:db.close()

    def reserve_one(self,cid,currency,record_id):
        db=self.connect(cid)
        try:
            row=db.execute('SELECT id,currency,label,amount_minor FROM reserve_entries '
                           'WHERE id=? AND currency=?',(int(record_id),currency)).fetchone()
            return dict(row) if row else None
        finally:db.close()

    @staticmethod
    def validated_period(start,end):
        lo=date.fromisoformat(start);hi=date.fromisoformat(end)
        if lo>hi or (hi-lo).days>366:raise ValueError('Период должен быть не более 367 дней')
        return lo.isoformat(),hi.isoformat()

    def article_report(self,cid,start,end,currency,category_id=None,record_ids=None,page=0,limit=9,min_minor=None,max_minor=None,ascending=False):
        '''Only on user report screen, indexed bounded date query. No hot-path aggregation.'''
        start,end=self.validated_period(start,end)
        db=self.connect(cid)
        try:
            where=['l.day_key>=?','l.day_key<=?','l.currency=?','l.amount_minor<0']
            params=[start,end,currency]
            if min_minor is not None:where.append('l.amount_minor<=?');params.append(-int(min_minor))
            if max_minor is not None:where.append('l.amount_minor>=?');params.append(-int(max_minor))
            if category_id == 0:
                where.append('l.category_id IS NULL')
            elif category_id is not None:
                where.append('l.category_id=?');params.append(int(category_id))
            if record_ids is not None:
                ids=[int(x) for x in record_ids]
                if not ids:return dict(articles=[],total=0,entries=[],more=False)
                if len(ids)>100:raise ValueError('Максимум 100 выбранных ID')
                where.append('l.id IN ('+','.join('?' for _ in ids)+')');params.extend(ids)
            clause=' AND '.join(where)
            articles=[dict(x) for x in db.execute('''SELECT COALESCE(l.category_id,0) category_id,COALESCE(c.name,'Без статьи') name,
                COUNT(*) record_count,SUM(-l.amount_minor) expense_minor FROM ledger l
                LEFT JOIN categories c ON c.id=l.category_id WHERE '''+clause+
                ''' GROUP BY l.category_id ORDER BY expense_minor DESC LIMIT 30''',params)]
            total=int(db.execute('SELECT COALESCE(SUM(-l.amount_minor),0) FROM ledger l WHERE '+clause,params).fetchone()[0])
            page=max(0,int(page))
            rows=list(db.execute('''SELECT l.id,l.day_key,l.amount_minor,l.note,
                (SELECT COUNT(*) FROM ledger seq WHERE seq.currency=l.currency
                 AND seq.day_key>=substr(l.day_key,1,7)||'-01'
                 AND (seq.day_key<l.day_key OR (seq.day_key=l.day_key AND seq.id<=l.id))) month_number,
                COALESCE(c.name,'Без статьи') category_name FROM ledger l
                LEFT JOIN categories c ON c.id=l.category_id WHERE '''+clause+
                ' ORDER BY l.day_key '+('ASC,l.id ASC' if ascending else 'DESC,l.id DESC')+' LIMIT ? OFFSET ?',params+[limit+1,page*limit]))
            return dict(articles=articles,total=total,entries=[dict(x) for x in rows[:limit]],
                        more=len(rows)>limit)
        finally:db.close()

    def running_day(self,cid,day,currency,page=0,limit=10,ascending=True):
        '''Opening comes from compact daily aggregates; rows from indexed day range.
        One indexed prefix SUM establishes the page's initial running balance.
        '''
        page=max(0,int(page))
        db=self.connect(cid)
        try:
            db.execute('BEGIN')
            opening=int(db.execute('SELECT COALESCE(SUM(net_minor),0) FROM daily_totals '
                'WHERE currency=? AND day_key<?',(currency,day)).fetchone()[0])
            rows=[dict(r) for r in db.execute('SELECT id,amount_minor,note,category_id FROM ledger WHERE day_key=? AND currency=? ORDER BY id '+('ASC' if ascending else 'DESC')+' LIMIT ? OFFSET ?', (day,currency,limit+1,page*limit))]
            if rows:
                first=db.execute('SELECT COUNT(*) FROM ledger WHERE currency=? AND day_key>=? AND (day_key,id)<=(?,?)',(currency,day[:7]+'-01',day,rows[0]['id'])).fetchone()[0]
                for i,row in enumerate(rows):row['month_number']=first+(i if ascending else -i)
            if rows:
                first_id=int(rows[0]['id'])
                prefix=int(db.execute('''SELECT COALESCE(SUM(amount_minor),0) FROM ledger
                    WHERE day_key=? AND currency=? AND id'''+('<' if ascending else '<=')+'?',(day,currency,first_id)).fetchone()[0])
            else:prefix=0
            value=opening+prefix;result=[]
            for row in rows[:limit]:
                if ascending:value+=row['amount_minor']
                result.append(dict(id=row['id'],amount_minor=row['amount_minor'],
                    note=row['note'],month_number=row['month_number'],after=value))
                if not ascending:value-=row['amount_minor']
            return dict(opening=opening,rows=result,more=len(rows)>limit)
        finally:db.close()

    def report_ids(self,cid,user_id,ids=None):
        db=self.connect(cid,'ui')
        try:
            if ids is None:
                return [r[0] for r in db.execute(
                    'SELECT ledger_id FROM report_selection WHERE user_id=? ORDER BY ledger_id',
                    (int(user_id),))]
            selected=list(dict.fromkeys(int(x) for x in ids))
            if len(selected)>100:raise ValueError('Максимум 100 ID')
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM report_selection WHERE user_id=?',(int(user_id),))
            db.executemany('INSERT INTO report_selection(user_id,ledger_id) VALUES(?,?)',
                [(int(user_id),x) for x in selected])
            db.execute('COMMIT')
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        finally:db.close()

    def bulk_select(self,cid,user_id,ids):
        '''Select local ledger rows, including copies received by forwarding.'''
        ids=list(dict.fromkeys(int(x) for x in ids))
        if not ids or len(ids)>40:raise ValueError('Выберите от 1 до 40 ID')
        db=self.connect(cid)
        try:
            records=[dict(r) for r in db.execute('SELECT * FROM ledger WHERE id IN ('+
                    ','.join('?' for _ in ids)+')',ids)]
            if len(records)!=len(ids):raise ValueError('Один или несколько ID не найдены')
        finally:db.close()
        db=self.connect(cid,'ui')
        try:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM bulk_selection WHERE user_id=?',(int(user_id),))
            by_id={int(r['id']):r for r in records}
            db.executemany('INSERT INTO bulk_selection(user_id,ledger_id,record_uid,amount_minor,currency,record_revision) VALUES(?,?,?,?,?,?)',
                [(int(user_id),x,by_id[x]['uid'],by_id[x]['amount_minor'],by_id[x]['currency'],by_id[x]['revision']) for x in ids])
            self._touch_deadline_db(db,int(user_id),'bulk')
            db.execute('COMMIT')
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        finally:db.close()
        return records

    def bulk_candidates(self,cid,user_id):
        db=self.connect(cid,'ui')
        try:return [r[0] for r in db.execute('SELECT ledger_id FROM bulk_selection WHERE user_id=? ORDER BY ledger_id',(int(user_id),))]
        finally:db.close()

    def toggle_bulk_uid(self,cid,user_id,record_uid,currency,*,expected_revision=None,day=None):
        """Select one immutable UID; only UI rows change, never finance ledger."""
        rec=self.transaction_by_uid(cid,record_uid,numbered=False)
        if not rec or rec['currency']!=currency or (expected_revision is not None and rec['revision']!=expected_revision) or (day is not None and rec['day_key']!=day):
            raise ValueError('Запись выбранной валюты недоступна')
        db=self.connect(cid,'ui')
        try:
            db.execute('BEGIN IMMEDIATE')
            existed=db.execute('SELECT 1 FROM bulk_selection WHERE user_id=? AND record_uid=?',
                               (int(user_id),record_uid)).fetchone()
            if existed:
                db.execute('DELETE FROM bulk_selection WHERE user_id=? AND record_uid=?',
                           (int(user_id),record_uid))
            else:
                count=db.execute('SELECT COUNT(*) FROM bulk_selection WHERE user_id=?',
                                 (int(user_id),)).fetchone()[0]
                if count>=40:raise ValueError('Максимум 40 операций')
                db.execute('''INSERT INTO bulk_selection(user_id,ledger_id,record_uid,amount_minor,currency,record_revision)
                    VALUES(?,?,?,?,?,?)''',(int(user_id),rec['id'],rec['uid'],rec['amount_minor'],currency,rec['revision']))
            if db.execute('SELECT 1 FROM bulk_selection WHERE user_id=? LIMIT 1',(int(user_id),)).fetchone():self._touch_deadline_db(db,int(user_id),'bulk')
            else:db.execute("DELETE FROM ui_deadlines WHERE user_id=? AND kind='bulk'",(int(user_id),))
            db.execute('COMMIT')
            return not bool(existed)
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        finally:db.close()

    def bulk_snapshot(self,cid,user_id):
        db=self.connect(cid,'ui')
        try:
            sql='SELECT ledger_id,record_uid,amount_minor,currency,record_revision FROM bulk_selection WHERE user_id=?'
            return {int(r['ledger_id']):(r['record_uid'],r['amount_minor'],r['currency'],r['record_revision'])
                for r in db.execute(sql,(int(user_id),))}
        finally:db.close()

    def bulk_preview(self,cid,ids):
        ids=list(dict.fromkeys(int(x) for x in ids))
        if not ids:return []
        db=self.connect(cid)
        try:return [dict(r) for r in db.execute(
            '''SELECT l.id,l.currency,l.amount_minor,l.note,l.day_key,
             (SELECT COUNT(*) FROM ledger seq WHERE seq.currency=l.currency
              AND seq.day_key>=substr(l.day_key,1,7)||'-01'
              AND (seq.day_key<l.day_key OR (seq.day_key=l.day_key AND seq.id<=l.id))) month_number
             FROM ledger l WHERE l.id IN ('''+
            ','.join('?' for _ in ids)+') ORDER BY l.day_key,l.id',ids)]
        finally:db.close()

    def clear_bulk(self,cid,user_id):
        db=self.connect(cid,'ui')
        try:
            db.execute('DELETE FROM bulk_selection WHERE user_id=?',(int(user_id),))
            db.execute("DELETE FROM ui_deadlines WHERE user_id=? AND kind='bulk'",(int(user_id),))
        finally:db.close()

    @staticmethod
    def _cancel_bulk_db(db,user):
        if not db.execute("SELECT 1 FROM bulk_selection WHERE user_id=? UNION ALL SELECT 1 FROM states WHERE user_id=? AND action='bulk_confirm' LIMIT 1",(user,user)).fetchone():return False
        db.execute('BEGIN IMMEDIATE')
        try:
            removed=db.execute('DELETE FROM bulk_selection WHERE user_id=?',(user,)).rowcount
            db.execute("DELETE FROM ui_deadlines WHERE user_id=? AND kind='bulk'",(user,))
            confirmed=db.execute("DELETE FROM states WHERE user_id=? AND action='bulk_confirm'",(user,)).rowcount
            if confirmed:db.execute("UPDATE panel SET view_screen='operations' WHERE singleton=1 AND view_screen='bulk_confirm'")
            db.execute('COMMIT')
            return bool(removed or confirmed)
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise

    def cancel_bulk(self,cid,user_id):
        """Discard only UI selection and its confirmation; never touch ledger."""
        with closing(self.connect(cid,'ui')) as db:
            return self._cancel_bulk_db(db,int(user_id))

    def state_for_action(self,cid,user_id,*,discard_bulk):
        with closing(self.connect(cid,'ui')) as db:
            canceled=self._cancel_bulk_db(db,int(user_id)) if discard_bulk else False
            row=db.execute('SELECT action,category_id,record_uid,record_revision,state_currency FROM states WHERE user_id=?',(user_id,)).fetchone()
            return (dict(row) if row else None),canceled

    def bulk_delete(self,cid,ids,expected=None):
        ids=list(dict.fromkeys(int(x) for x in ids))
        if not ids or len(ids)>40:raise ValueError('Invalid ID selection')
        db=self.connect(cid)
        try:
            db.execute('BEGIN IMMEDIATE')
            rows=[dict(r) for r in db.execute('SELECT * FROM ledger WHERE id IN ('+
                    ','.join('?' for _ in ids)+')',ids)]
            if len(rows)!=len(ids):
                raise ValueError('Записи изменились или не найдены')
            if expected is not None and (len(expected)!=len(ids) or any(
                expected.get(int(r['id']))!=(r['uid'],r['amount_minor'],r['currency'],r['revision'])
                for r in rows)):
                raise ValueError('Операции были изменены после выбора. Выберите ID заново')
            for r in rows:
                self._balance_delta(db,r['day_key'],r['currency'],r['amount_minor'],-1)
            db.executemany('''INSERT INTO forward_local_overrides(event_key,action) VALUES(?,'delete')
                ON CONFLICT(event_key) DO UPDATE SET action='delete' ''',
                [(r['event_key'],) for r in rows if r['event_key'].startswith('fwd:')])
            db.executemany('DELETE FROM ledger WHERE uid=?',[(r['uid'],) for r in rows])
            db.execute('COMMIT')
            return rows
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        finally:db.close()

    def panel(self,cid):
        db=self.connect(cid,'ui')
        try:
            result=dict(db.execute("""WITH p AS (
            SELECT panel.*,COALESCE((SELECT value FROM ui_preferences WHERE scope='panel' AND name='interface_target'),'finance') AS interface_target FROM panel WHERE singleton=1
        ), selected AS (
            SELECT p.*,CASE WHEN view_screen IN ('interface_module','keyboard_mode') THEN interface_target
                WHEN view_screen='reminder' THEN 'reminder'
                WHEN view_screen LIKE 'forward_%' OR view_screen IN ('finance_chats','finance_chat') THEN 'forward'
                ELSE 'finance' END AS interface_module FROM p
        ) SELECT selected.*,
            COALESCE((SELECT value FROM ui_preferences WHERE scope='interface:'||interface_module AND name='keyboard_mode'),'manual') AS keyboard_mode,
            COALESCE((SELECT value FROM ui_preferences WHERE scope='panel' AND name='operations_one_window'),0) AS operations_one_window,
            COALESCE((SELECT value FROM ui_preferences WHERE scope='panel' AND name='running_inline_balance'),0) AS running_inline_balance,
            COALESCE((SELECT value FROM ui_preferences WHERE scope='panel' AND name='running_single_line'),0) AS running_single_line,
            COALESCE((SELECT value FROM ui_preferences WHERE scope='panel' AND name='show_ars'),0) AS show_ars,
            COALESCE((SELECT value FROM ui_preferences WHERE scope='panel' AND name='spiritual_words'),1) AS spiritual_words,
            COALESCE((SELECT value FROM ui_preferences WHERE scope='interface:'||interface_module AND name='inline_days'),0) AS inline_days,
            COALESCE((SELECT value FROM ui_preferences WHERE scope='interface:'||interface_module AND name='interface_mode'),'lower') AS interface_mode,
            COALESCE((SELECT value FROM ui_preferences WHERE scope='interface:'||interface_module AND name='window_mode'),'new') AS window_mode FROM selected""").fetchone())
            if getattr(db,'shared_preferences',False):
                scope='interface:'+result['interface_module']
                prefs=dict(db.execute("SELECT name,value FROM sharedprefs.ui_preferences WHERE scope=?",(scope,)))
                result.update({k:prefs.get(k,v) for k,v in {'keyboard_mode':'manual','inline_days':0,'interface_mode':'lower','window_mode':'new'}.items()})
                prefs=dict(db.execute("SELECT name,value FROM sharedprefs.ui_preferences WHERE scope='panel'"))
                defaults={'operations_one_window':0,'running_inline_balance':0,'running_single_line':0,'show_ars':0,'spiritual_words':1,'operation_style':4,'operation_single_line':0,'operation_line_width':28,'operation_bold':-1,'operation_ascending':0,'summary_after':0,'peer_unit':'сек'}
                result.update({k:prefs.get(k,v) for k,v in defaults.items()})
            return result
        finally:db.close()

    def set_interface_target(self,cid,module):
        if module not in ('finance','forward','reminder'):raise ValueError('Invalid interface module')
        with closing(self.connect(cid,'ui')) as db:
            db.execute("INSERT INTO ui_preferences(scope,name,value) VALUES('panel','interface_target',?) ON CONFLICT(scope,name) DO UPDATE SET value=excluded.value WHERE value IS NOT excluded.value",(module,))

    def set_interface(self,cid,name,value,module=None):
        if value not in {'interface_mode':('lower','hybrid','inline','mini'),'window_mode':('same','new'),'keyboard_mode':('persistent','manual','auto'),'inline_days':(0,1)}.get(name,()):raise ValueError('Invalid interface preference')
        module=module or self.panel(cid)['interface_module']
        if module not in ('finance','forward','reminder') or (value=='mini' and (module!='finance' or int(cid)<=0)):raise ValueError('Invalid interface module')
        with closing(self.physical_storage().connect(self.preference_id(cid),'ui')) as db:
            db.execute("INSERT INTO ui_preferences(scope,name,value) VALUES(?,?,?) ON CONFLICT(scope,name) DO UPDATE SET value=excluded.value WHERE value IS NOT excluded.value",('interface:'+module,name,value))

    def interface_register(self,cid,actions):
        with closing(self.connect(cid,'ui')) as db:
            db.execute('BEGIN IMMEDIATE')
            old=dict(db.execute("SELECT name,value FROM hybrid_actions"))
            db.executemany("DELETE FROM hybrid_actions WHERE name=?",[(k,) for k in old.keys()-actions.keys()])
            db.executemany("INSERT INTO hybrid_actions VALUES(?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value WHERE value IS NOT excluded.value",[(k,v) for k,v in actions.items() if old.get(k)!=v])
            db.commit()

    def interface_action(self,cid,key):
        with closing(self.connect(cid,'ui')) as db:
            row=db.execute("SELECT value FROM hybrid_actions WHERE name=?",(key,)).fetchone()
            return row[0] if row else None

    def set_keyboard_mode(self,cid,mode):
        self.set_interface(cid,'keyboard_mode',mode)

    def set_operation_display(self,cid,name,value):
        if name not in ('operations_one_window','running_inline_balance','running_single_line','show_ars','spiritual_words') or type(value) is not int or value not in (0,1):
            raise ValueError('Invalid operation display preference')
        with closing(self.physical_storage().connect(self.preference_id(cid),'ui')) as db:
            db.execute("INSERT INTO ui_preferences(scope,name,value) VALUES('panel',?,?) ON CONFLICT(scope,name) DO UPDATE SET value=excluded.value WHERE value IS NOT excluded.value",(name,value))

    def edit_prompt_id(self,cid,uid):
        with closing(self.connect(cid,'ui')) as db:
            row=db.execute("SELECT value FROM ui_preferences WHERE scope='edit-prompt' AND name=?",(str(uid),)).fetchone()
            return int(row[0]) if row else None

    def set_edit_prompt_id(self,cid,uid,mid):
        with closing(self.connect(cid,'ui')) as db:
            if mid is None:db.execute("DELETE FROM ui_preferences WHERE scope='edit-prompt' AND name=?",(str(uid),))
            else:db.execute("INSERT INTO ui_preferences(scope,name,value) VALUES('edit-prompt',?,?) ON CONFLICT(scope,name) DO UPDATE SET value=excluded.value",(str(uid),int(mid)))

    def mark_control_input(self,cid,mid):
        with closing(self.connect(cid,'ui')) as db:
            db.execute("INSERT INTO ui_preferences(scope,name,value) VALUES('control-input',?,1) ON CONFLICT(scope,name) DO NOTHING",(str(mid),))

    def is_control_input(self,cid,mid):
        with closing(self.connect(cid,'ui')) as db:
            return db.execute("SELECT 1 FROM ui_preferences WHERE scope='control-input' AND name=?",(str(mid),)).fetchone() is not None

    def mark_reminder_input(self,cid,mid):
        with closing(self.connect(cid,'ui')) as db:
            db.execute("INSERT INTO ui_preferences(scope,name,value) VALUES('reminder-input',?,1) ON CONFLICT(scope,name) DO NOTHING",(str(mid),))

    def is_reminder_input(self,cid,mid):
        with closing(self.connect(cid,'ui')) as db:
            return db.execute("SELECT 1 FROM ui_preferences WHERE scope='reminder-input' AND name=?",(str(mid),)).fetchone() is not None

    def google_display(self,cid,week=None):
        # Mode 2 scale applies globally; old per-week overrides are ignored.
        with closing(self.physical_storage().connect(self.preference_id(cid),'ui')) as db:
            data=dict(db.execute("SELECT name,value FROM ui_preferences WHERE scope='panel' AND name IN ('google_thousands','google_people')"))
        return bool(data.get('google_thousands',0)), int(data.get('google_people',0) or 0)

    def set_google_display(self,cid,name,value,week=None):
        if name not in ('google_thousands','google_people') or type(value) is not int or not 0<=value<=(1 if name=='google_thousands' else 10000):
            raise ValueError('Invalid Google display preference')
        with closing(self.physical_storage().connect(self.preference_id(cid),'ui')) as db:
            db.execute("INSERT INTO ui_preferences(scope,name,value) VALUES('panel',?,?) ON CONFLICT(scope,name) DO UPDATE SET value=excluded.value WHERE value IS NOT excluded.value",(name,value))

        from google_auto import wake
        wake()

    def mode2_style(self,cid):
        with closing(self.physical_storage().connect(self.preference_id(cid),'ui')) as db:
            row=db.execute("SELECT value FROM ui_preferences WHERE scope='google-mode2' AND name='style'").fetchone()
        return int(row[0]) if row and str(row[0]) in {str(i) for i in range(21)} else 0

    def set_mode2_display(self,cid,name,value):
        if name!='style':return self.set_google_display(cid,name,value)
        if type(value) is not int or not 0<=value<=20:raise ValueError('Invalid Google layout')
        with closing(self.physical_storage().connect(self.preference_id(cid),'ui')) as db:
            db.execute("INSERT INTO ui_preferences(scope,name,value) VALUES('google-mode2','style',?) ON CONFLICT(scope,name) DO UPDATE SET value=excluded.value WHERE value IS NOT excluded.value",(value,))

    _CURRENCY_PANEL_FIELDS=('view_date','page','view_screen','menu_month','category_id',
        'category_page','category_list_page','report_start','report_end','report_kind',
        'report_category','report_page','report_min','report_max','running_page','running_reserve','operation_page','reserve_page')
    _FINANCE_SCREENS=frozenset(('day','day_full','month','reserve','articles_report',
        'running','operations','categories','category','currency_mode'))
    _SCREEN_PARENT={'record_edit':'operations','record_delete_confirm':'operations',
        'assign_category':'operations','reserve_item':'reserve',
        'reserve_delete_confirm':'reserve','category_sort':'articles_report',
        'report_category_picker':'articles_report','report_filter':'articles_report', 'categories':'articles_report',
        'confirm':'category'}

    def remember_currency_panel(self,cid):
        """Save financial screen before entering the global currency picker."""
        db=self.connect(cid,'ui')
        try:
            db.execute('BEGIN IMMEDIATE')
            panel=dict(db.execute('SELECT * FROM panel WHERE singleton=1').fetchone())
            currency=panel.get('currency')
            if currency:
                screen=self._SCREEN_PARENT.get(panel['view_screen'],panel['view_screen'])
                if screen in self._FINANCE_SCREENS:
                    names=self._CURRENCY_PANEL_FIELDS
                    values=[screen if field=='view_screen' else panel[field] for field in names]
                    db.execute('''INSERT INTO currency_panels(currency,'''+','.join(names)+''') VALUES('''+
                               ','.join('?' for _ in range(len(names)+1))+''') ON CONFLICT(currency) DO UPDATE SET '''+
                               ','.join(field+'=excluded.'+field for field in names),[currency]+values)
            db.execute('COMMIT')
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        finally:db.close()

    def switch_currency_panel(self,cid,currency):
        """One local UI transaction preserves each currency's financial navigation.

        No finance ledger mutation. Temporary editing states are cleared by
        caller. Telegram/MEGA are never invoked here.
        """
        currency=self.validate_currency(currency)
        db=self.connect(cid,'ui')
        try:
            db.execute('BEGIN IMMEDIATE')
            current=dict(db.execute('SELECT * FROM panel WHERE singleton=1').fetchone())
            if current.get('currency')==currency:
                db.execute('COMMIT');return current
            previous=str(current.get('currency') or '').upper()
            if previous and current['view_screen']!='currencies':
                previous_view=self._SCREEN_PARENT.get(current['view_screen'],current['view_screen'])
                if previous_view not in self._FINANCE_SCREENS:previous_view='day'
                names=self._CURRENCY_PANEL_FIELDS
                vals=[previous_view if x=='view_screen' else current[x] for x in names]
                db.execute('''INSERT INTO currency_panels(currency,'''+','.join(names)+''') VALUES('''+
                           ','.join('?' for _ in range(len(names)+1))+''') ON CONFLICT(currency) DO UPDATE SET '''+
                           ','.join(x+'=excluded.'+x for x in names),[previous]+vals)
            target=db.execute('SELECT * FROM currency_panels WHERE currency=?',(currency,)).fetchone()
            names=self._CURRENCY_PANEL_FIELDS
            if target:
                values=[target[x] for x in names]
            else:
                from datetime import date
                seed=dict(current)
                seed.update(view_screen='day',page=0,category_id=None,category_page=0,
                            category_list_page=0,report_start='',report_end='',report_kind='mon',
                            report_category=None,report_page=0,report_min=None,report_max=None,running_page=0,running_reserve=0,
                            operation_page=0,reserve_page=0)
                values=[seed.get(x,'') for x in names]
            db.execute('UPDATE panel SET operation_anchor=NULL,currency=?,'+','.join(x+'=?' for x in names)+' WHERE singleton=1',
                       [currency]+values)
            db.execute('COMMIT')
            return self.panel(cid)
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        finally:db.close()

    def update_panel(self,cid,**changes):
        allowed={'message_id','view_date','currency','page','currency_page','mega_page','view_screen','menu_month','category_id','category_page','category_list_page','fwd_source','fwd_target','fwd_page','report_start','report_end','report_kind','report_category','report_page','report_min','report_max','running_page','running_reserve','peer_digits','peer_unit','operation_page','reserve_page','inline_message_id','operation_style','operation_single_line','operation_line_width','operation_bold','operation_ascending','summary_after','google_period_kind','google_period_start','google_period_end','operation_anchor','web_menu_active','web_menu_nonce'}
        if not changes.keys()<=allowed:raise ValueError('Invalid panel fields')
        if not changes:return
        if {'operation_page','view_date','currency','operation_ascending','view_screen'} & changes.keys():changes.setdefault('operation_anchor',None)
        pref=self.preference_id(cid)
        if pref!=int(cid):
            shared={k:changes.pop(k) for k in list(changes) if k in SHARED_DISPLAY_FIELDS}
            if shared:self.physical_storage().update_panel(pref,**shared)
            if not changes:return
        db=self.connect(cid,'ui')
        try:
            cols=','.join(f'{k}=?' for k in changes)
            db.execute(f'UPDATE panel SET {cols} WHERE singleton=1',[*changes.values()])
        finally:db.close()

    def claim_web_menu(self,cid,old,new):
        with closing(self.connect(cid,'ui')) as db:
            return db.execute('UPDATE panel SET web_menu_nonce=? WHERE singleton=1 AND web_menu_active=1 AND web_menu_nonce=?',(new,old)).rowcount==1

    def leave_web_menu(self,cid,uid,nonce):
        # CAS and draft cleanup are one local UI transaction, not a business lock.
        with closing(self.connect(cid,'ui')) as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                row=db.execute('SELECT web_menu_active,web_menu_nonce FROM panel WHERE singleton=1').fetchone()
                if not row[0]:db.commit();return True
                if row[1]!=nonce:db.rollback();return False
                db.execute("UPDATE panel SET web_menu_active=0,web_menu_nonce='',view_screen='day' WHERE singleton=1")
                for table in ('states','bulk_selection','ui_deadlines'):
                    db.execute('DELETE FROM '+table+' WHERE user_id=?',(uid,))
                db.commit();return True
            except BaseException:db.rollback();raise

    def shift_panel_day(self,cid,fallback,delta):
        # Atomic relative navigation: concurrent taps never overwrite a read/modify/write date.
        if delta not in (-1,1):raise ValueError('Invalid day shift')
        with closing(self.connect(cid,'ui')) as db:
            db.execute("""UPDATE panel SET view_date=COALESCE(date(COALESCE(NULLIF(view_date,''),?),?),view_date,?),
                view_screen=CASE WHEN view_screen IN ('operations','running') THEN view_screen ELSE 'day' END,
                page=0,operation_page=0,operation_anchor=NULL,running_page=0 WHERE singleton=1 AND view_screen IN ('day','day_full','operations','running')""",
                (fallback,('%+d days'%delta),fallback))

    def swap_keyboard_message(self,cid,expected_id,new_id):
        with closing(self.connect(cid,'ui')) as db:
            return db.execute('UPDATE panel SET inline_message_id=? WHERE singleton=1 AND inline_message_id IS ?',(new_id,expected_id)).rowcount==1

    def swap_panel_message(self,cid,expected_id,new_id,*,keyboard_id=...):
        """Atomic compare-and-swap for Telegram panel message ID, no Python lock."""
        db=self.connect(cid,'ui')
        try:
            if keyboard_id is not ...:
                return db.execute('''UPDATE panel SET message_id=?,inline_message_id=?
                    WHERE singleton=1 AND message_id IS ?''',
                    (new_id,keyboard_id,expected_id)).rowcount==1
            return db.execute('''UPDATE panel SET message_id=?
                WHERE singleton=1 AND message_id IS ?''',(new_id,expected_id)).rowcount==1
        finally:db.close()

    @staticmethod
    def _timer_db(db,key):
        table="sharedprefs.ui_preferences" if getattr(db,"shared_preferences",False) else "ui_preferences"
        row=db.execute(f"SELECT value FROM {table} WHERE scope='timeouts' AND name=?",(key,)).fetchone()
        return normalize_timer(key,row[0]) if row else TIMER_SPECS[key][1]

    def timers(self,cid):
        with closing(self.physical_storage().connect(self.preference_id(cid),'ui')) as db:
            saved=dict(db.execute("SELECT name,value FROM ui_preferences WHERE scope='timeouts'"))
        return {k:normalize_timer(k,saved.get(k,v[1])) for k,v in TIMER_SPECS.items()}

    def set_timer(self,cid,key,seconds):
        if key not in TIMER_SPECS or type(seconds) is not int:raise ValueError('Неизвестный таймер')
        _,_,lo,hi=TIMER_SPECS[key]
        if not lo<=seconds<=hi:raise ValueError(f'Допустимо {lo}–{hi} сек')
        with closing(self.physical_storage().connect(self.preference_id(cid),'ui')) as db:
            db.execute("INSERT INTO ui_preferences VALUES('timeouts',?,?) ON CONFLICT(scope,name) DO UPDATE SET value=excluded.value",(key,seconds))

    def set_state(self,cid,user_id,action,catid=None,record_uid='',record_revision=0,state_currency='',*,timer_key=None,deadline=None):
        db=self.connect(cid,'ui')
        try:
            kind=timer_key or timer_kind(action)
            seconds=self._timer_db(db,kind) if kind else 0
            expires=(time.time()+seconds if seconds else 0) if deadline is None else deadline
            if action=='bulk_confirm':db.execute("DELETE FROM ui_deadlines WHERE user_id=? AND kind='bulk'",(user_id,))
            db.execute("""INSERT INTO states(user_id,action,category_id,record_uid,record_revision,state_currency,expires_at)
                VALUES(?,?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET
                action=excluded.action,category_id=excluded.category_id,record_uid=excluded.record_uid,
                record_revision=excluded.record_revision,state_currency=excluded.state_currency,
                expires_at=excluded.expires_at,modified_at=CURRENT_TIMESTAMP""",(user_id,action,catid,record_uid,int(record_revision),state_currency,expires))
        finally:db.close()

    def state(self,cid,user_id):
        with closing(self.connect(cid,'ui')) as db:
            x=db.execute('SELECT action,category_id,record_uid,record_revision,state_currency FROM states WHERE user_id=?',(user_id,)).fetchone()
            return dict(x) if x else None

    def state_deadline(self,cid,user_id):
        with closing(self.connect(cid,'ui')) as db:
            row=db.execute('SELECT expires_at FROM states WHERE user_id=?',(user_id,)).fetchone()
            return float(row[0]) if row else 0

    def claim_expired_prompt(self,cid,uid,mid,deadline):
        # Only the old visual prompt is removed; durable expired state remains
        # so the next late input is rejected before it can become new finance.
        with closing(self.connect(cid,'ui')) as db:
            return db.execute("""DELETE FROM ui_preferences WHERE scope='edit-prompt' AND name=? AND value=?
                AND EXISTS(SELECT 1 FROM states WHERE user_id=? AND action='record_change'
                AND expires_at=? AND expires_at>0 AND expires_at<=?)""",(str(uid),int(mid),uid,deadline,time.time())).rowcount==1

    def clear_owner_navigation(self,cid,uid):
        # No durable settings or physical financial rows are copied or erased.
        with closing(self.connect(cid,'ui')) as db:
            db.execute('BEGIN IMMEDIATE')
            for table in ('states','bulk_selection','report_selection','ui_deadlines'):
                db.execute(f'DELETE FROM {table} WHERE user_id=?',(uid,))
            db.execute('DELETE FROM hybrid_actions')
            db.execute("UPDATE panel SET view_screen='business_modes',page=0,operation_page=0,operation_anchor=NULL,category_id=NULL,report_category=NULL,fwd_source=NULL,fwd_target=NULL,web_menu_active=0,web_menu_nonce='' WHERE singleton=1")
            db.execute("UPDATE currency_panels SET view_screen='day',page=0,operation_page=0,category_id=NULL,report_category=NULL,category_page=0,report_page=0")
            db.commit()

    def clear_state(self,cid,user_id):
        with closing(self.connect(cid,'ui')) as db:db.execute('DELETE FROM states WHERE user_id=?',(user_id,))

    def _touch_deadline_db(self,db,uid,kind):
        seconds=self._timer_db(db,kind)
        if seconds:db.execute('INSERT INTO ui_deadlines VALUES(?,?,?) ON CONFLICT(user_id,kind) DO UPDATE SET expires_at=excluded.expires_at',(uid,kind,time.time()+seconds))
        else:db.execute('DELETE FROM ui_deadlines WHERE user_id=? AND kind=?',(uid,kind))

    def touch_deadline(self,cid,uid,kind):
        with closing(self.connect(cid,'ui')) as db:self._touch_deadline_db(db,uid,kind)

    def expire_ui(self,cid,uid,now=None):
        # At admission, never from a worker that could interrupt an accepted financial transaction.
        now=time.time() if now is None else now
        with closing(self.connect(cid,'ui')) as db:
            pending=db.execute('SELECT 1 FROM states WHERE user_id=? AND expires_at>0 AND expires_at<=? UNION ALL SELECT 1 FROM ui_deadlines WHERE user_id=? AND expires_at<=? LIMIT 1',(uid,now,uid,now)).fetchone()
            if not pending:return None,[]
            db.execute('BEGIN IMMEDIATE')
            try:
                row=db.execute('SELECT action,category_id,record_uid,record_revision,state_currency,expires_at FROM states WHERE user_id=? AND expires_at>0 AND expires_at<=?',(uid,now)).fetchone()
                due=[r[0] for r in db.execute('SELECT kind FROM ui_deadlines WHERE user_id=? AND expires_at<=?',(uid,now))]
                if row:db.execute('DELETE FROM states WHERE user_id=? AND expires_at>0 AND expires_at<=?',(uid,now))
                if 'bulk' in due or row and row['action']=='bulk_confirm':
                    db.execute('DELETE FROM bulk_selection WHERE user_id=?',(uid,))
                    db.execute("DELETE FROM states WHERE user_id=? AND action='bulk_confirm'",(uid,))
                db.execute('DELETE FROM ui_deadlines WHERE user_id=? AND expires_at<=?',(uid,now))
                screen=db.execute('SELECT view_screen FROM panel WHERE singleton=1').fetchone()[0]
                due=[k for k in due if (k=='bulk' and screen in ('operations','bulk_confirm')) or (k=='forward' and screen in ('forward_sources','forward_targets','forward_confirm','forward_register','forward_owner')) or (k=='reminder' and screen=='reminder')]
                db.commit()
            except BaseException:db.rollback();raise
            return (dict(row) if row else None),due

    @staticmethod
    def _balance_delta(db,day,currency,amount,sign=1):
        amount=int(amount)*int(sign)
        db.execute('''INSERT INTO daily_totals(day_key,currency,income_minor,expense_minor,net_minor)
            VALUES(?,?,?,?,?) ON CONFLICT(day_key,currency) DO UPDATE SET
            income_minor=income_minor+excluded.income_minor,
            expense_minor=expense_minor+excluded.expense_minor,
            net_minor=net_minor+excluded.net_minor''',
            (day,currency,sign*max(0,amount*sign),
             sign*max(0,-amount*sign),amount))
        db.execute('''INSERT INTO currency_balances(currency,balance_minor) VALUES(?,?)
            ON CONFLICT(currency) DO UPDATE SET balance_minor=balance_minor+excluded.balance_minor''',
            (currency,amount))

    def transaction_by_id(self,cid,record_id):
        db=self.connect(cid)
        try:
            r=db.execute('''SELECT l.*, (SELECT COUNT(*) FROM ledger seq
                WHERE seq.currency=l.currency AND seq.day_key>=substr(l.day_key,1,7)||'-01'
                AND (seq.day_key<l.day_key OR (seq.day_key=l.day_key AND seq.id<=l.id))) AS month_number
                FROM ledger l WHERE l.id=?''',(int(record_id),)).fetchone()
            return dict(r) if r else None
        finally:db.close()

    def transaction_by_key(self,cid,event_key):
        db=self.connect(cid)
        try:
            r=db.execute('SELECT * FROM ledger WHERE event_key=?',(str(event_key),)).fetchone()
            return dict(r) if r else None
        finally:db.close()

    def transaction_by_uid(self,cid,record_uid,*,numbered=True):
        db=self.connect(cid)
        try:
            if not numbered:
                row=db.execute('SELECT * FROM ledger WHERE uid=?',(str(record_uid),)).fetchone()
                return dict(row) if row else None
            row=db.execute('''SELECT l.*, (SELECT COUNT(*) FROM ledger seq
                WHERE seq.currency=l.currency AND seq.day_key>=substr(l.day_key,1,7)||'-01'
                AND (seq.day_key<l.day_key OR (seq.day_key=l.day_key AND seq.id<=l.id))) AS month_number
                FROM ledger l WHERE l.uid=?''',(str(record_uid),)).fetchone()
            return dict(row) if row else None
        finally:db.close()

    def has_forward_overrides(self,cid,base):
        """Indexed check used only for linked propagation, not for normal buttons."""
        keys=[self._part_key(base,i) for i in range(1,5)]
        db=self.connect(cid)
        try:
            return bool(db.execute(
                'SELECT 1 FROM forward_local_overrides WHERE event_key IN (?,?,?,?) LIMIT 1',keys
            ).fetchone())
        finally:db.close()

    def source_uids(self,cid,base,count):
        '''Read a maximum of four indexed records; never scan a full ledger.'''
        if not 0 <= int(count) <= 4:raise ValueError('1-4 parts only')
        if not count:return ()
        keys=[self._part_key(base,i) for i in range(1,int(count)+1)]
        with self.connect_ctx(cid) as db:
            found={r['event_key']:r['uid'] for r in db.execute(
                'SELECT event_key,uid FROM ledger WHERE event_key IN ('+
                ','.join('?' for _ in keys)+')',keys)}
        return tuple(found.get(key,'') for key in keys)

    @contextmanager
    def connect_ctx(self,cid):
        db=self.connect(cid)
        try:yield db
        finally:db.close()

    def attach_origin_uids(self,cid,base,origin_chat_id,origin_uids):
        '''One short SQL transaction binds copied parts to source UIDs.

        Existing copies are migrated lazily, only when they are actually sent
        or edited; no full-ledger rewrite on every deploy.
        '''
        uids=tuple(origin_uids)
        if not 0<len(uids)<=4 or any(not x for x in uids):return 0
        with self.connect_ctx(cid) as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                changed=0
                for i,src_uid in enumerate(uids,1):
                    key=self._part_key(base,i)
                    row=db.execute('SELECT uid,origin_chat_id,origin_uid FROM ledger WHERE event_key=?',(key,)).fetchone()
                    if not row:continue
                    if row['origin_chat_id']==int(origin_chat_id) and row['origin_uid']==src_uid:continue
                    # A previously synthetic UID may have been recorded before the
                    # source finance row existed. Only repair the exact event.
                    if row['origin_uid'] and row['origin_uid']!=src_uid:
                        if row['origin_chat_id']!=int(origin_chat_id) or not str(base).startswith(f'fwd:{int(origin_chat_id)}:'):
                            raise ValueError('Conflicting linked finance UID')
                    changed+=db.execute('''UPDATE ledger SET origin_chat_id=?,origin_uid=?,revision=revision+1
                        WHERE uid=?''',(int(origin_chat_id),str(src_uid),row['uid'])).rowcount
                db.execute('COMMIT')
                return changed
            except Exception:
                if db.in_transaction:db.execute('ROLLBACK')
                raise

    def sync_linked_parts(self,cid,base,source,parts,message_id):
        """Authoritative source edit, restricted to four exact delivery keys.

        A fallback UID may predate the source ledger; rebind within this
        delivery only, atomically with amounts. Never move unrelated rows.
        An explicit destination delete is a tombstone; local edits are
        superseded by a later source edit (manual category remains local).
        """
        keys=[self._part_key(base,i) for i in range(1,5)]
        with self.connect_ctx(cid) as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                old={r['event_key']:dict(r) for r in db.execute('SELECT * FROM ledger WHERE event_key IN (?,?,?,?)',keys)}
                overrides=dict(db.execute('SELECT event_key,action FROM forward_local_overrides WHERE event_key IN (?,?,?,?)',keys))
                # Preflight: a UID from a different delivery must never be stolen.
                for slot,(tx,day,origin) in parts.items():
                    linked=db.execute('SELECT event_key FROM ledger WHERE origin_chat_id=? AND origin_uid=?',(source,origin)).fetchone()
                    if linked and linked[0] not in keys:raise ValueError('Origin UID belongs to another delivery')
                changed=0
                # Release old bindings in this event before a slot can acquire them.
                for i,key in enumerate(keys,1):
                    row=old.get(key);part=parts.get(i)
                    if row and part and overrides.get(key)!='delete' and (row['origin_chat_id'],row['origin_uid'])!=(source,part[2]):
                        db.execute("UPDATE ledger SET origin_uid='' WHERE uid=?",(row['uid'],))
                    elif row and not part and overrides.get(key)!='delete':
                        self._balance_delta(db,row['day_key'],row['currency'],row['amount_minor'],-1)
                        db.execute('DELETE FROM ledger WHERE uid=?',(row['uid'],));changed+=1
                for i,key in enumerate(keys,1):
                    row=old.get(key);part=parts.get(i)
                    if overrides.get(key)=='delete':continue
                    if overrides.get(key)=='edit':
                        db.execute('DELETE FROM forward_local_overrides WHERE event_key=?',(key,));changed+=1
                    if not part:continue
                    tx,day,origin=part
                    if not row:
                        inserted,_=self._apply_part(db,key,day,tx,message_id,source,origin)
                        changed+=int(inserted);continue
                    prev=(row['amount_minor'],row['currency'],row['note'],row['ambiguous'],row['day_key'])
                    value=(tx.amount_minor,tx.currency,tx.note,int(tx.ambiguous),day)
                    if prev==value and (row['origin_chat_id'],row['origin_uid'])==(source,origin):continue
                    manual=int(bool(row['category_manual'] and row['currency']==tx.currency and tx.amount_minor<0))
                    cat=(row['category_id'] if manual else self.match_category(db,tx.note,tx.currency)) if tx.amount_minor<0 else None
                    if (row['day_key'],row['currency'],row['amount_minor'])!=(day,tx.currency,tx.amount_minor):
                        self._balance_delta(db,row['day_key'],row['currency'],row['amount_minor'],-1)
                        self._balance_delta(db,day,tx.currency,tx.amount_minor,+1)
                    db.execute("""UPDATE ledger SET amount_minor=?,currency=?,note=?,ambiguous=?,day_key=?,
                        category_id=?,category_manual=?,origin_chat_id=?,origin_uid=?,revision=revision+1 WHERE uid=?""",
                        (*value,cat,manual,source,origin,row['uid']))
                    changed+=1
                db.execute('COMMIT');return changed
            except BaseException:
                if db.in_transaction:db.execute('ROLLBACK')
                raise

    def _change_transaction(self,cid,locator,value,tx=None,day=None,delete=False,expected_revision=None):
        if locator not in ('id','event_key','uid'):raise ValueError('Bad locator')
        db=self.connect(cid)
        try:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute(f'SELECT * FROM ledger WHERE {locator}=?',(value,)).fetchone()
            if not old:
                db.execute('ROLLBACK')
                return None
            old=dict(old)
            if expected_revision is not None and old['revision']!=int(expected_revision):
                raise ValueError('Запись была изменена. Откройте её заново.')
            if old['event_key'].startswith('fwd:'):
                action='delete' if delete else 'edit'
                db.execute('''INSERT INTO forward_local_overrides(event_key,action) VALUES(?,?)
                    ON CONFLICT(event_key) DO UPDATE SET action=excluded.action''',
                    (old['event_key'],action))
            self._balance_delta(db,old['day_key'],old['currency'],old['amount_minor'],-1)
            if delete:
                db.execute('DELETE FROM ledger WHERE id=?',(old['id'],))
            else:
                if tx is None:raise ValueError('Требуется сумма')
                actual_day=day or old['day_key']
                cat=(old['category_id'] if old.get('category_manual') and old['currency']==tx.currency
                     else self.match_category(db,tx.note,tx.currency)) if tx.amount_minor<0 else None
                manual=int(bool(old.get('category_manual') and old['currency']==tx.currency and tx.amount_minor<0))
                db.execute('''UPDATE ledger SET amount_minor=?,currency=?,note=?,ambiguous=?,
                    category_id=?,day_key=?,category_manual=?,revision=revision+1 WHERE uid=?''',
                    (tx.amount_minor,tx.currency,tx.note,int(tx.ambiguous),cat,actual_day,manual,old['uid']))
                self._balance_delta(db,actual_day,tx.currency,tx.amount_minor,+1)
            db.execute('COMMIT')
            return old
        except Exception:
            if db.in_transaction:db.execute('ROLLBACK')
            raise
        finally:db.close()

    def edit_transaction_by_key(self,cid,event_key,tx,day=None):
        return self._change_transaction(cid,'event_key',event_key,tx,day)

    def edit_transaction_by_uid(self,cid,record_uid,tx,day=None,expected_revision=None):
        return self._change_transaction(cid,'uid',str(record_uid),tx,day,
                                        expected_revision=expected_revision)

    def delete_transaction_by_uid(self,cid,record_uid,expected_revision=None):
        return self._change_transaction(cid,'uid',str(record_uid),delete=True,
                                        expected_revision=expected_revision)

    def delete_transaction_by_key(self,cid,event_key):
        return self._change_transaction(cid,'event_key',event_key,delete=True)

    def export_ledger(self,cid):
        """Called only on explicit /export, not normal UI paths."""
        db=self.connect(cid)
        try:
            return [dict(r) for r in db.execute('''SELECT l.uid,l.event_key,l.day_key,l.currency,l.amount_minor,
                l.note,l.ambiguous,l.source_message_id,l.created_at,
                l.origin_chat_id,l.origin_uid,c.name category
                FROM ledger l LEFT JOIN categories c ON c.id=l.category_id ORDER BY l.id''')]
        finally:db.close()
