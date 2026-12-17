"""Durable, per-chat tenant ownership; never a global user-data database.

Each Telegram private chat owns its own finance/ui/forwarding SQLite files.
A group may be assigned to exactly one controlling account after verifying
Telegram admin membership. Group binding is a single indexed settings row in
that group's forwarding.sqlite3. Telegram delivery never waits on this check
once the group identity has been cached for the process.
"""
from pathlib import Path
import sqlite3
from contextlib import closing


class TenantDirectory:
    def __init__(self, store_root, legacy_owner, legacy_rules):
        self.root=Path(store_root)
        self.legacy_owner=int(legacy_owner)
        self.legacy_rules=legacy_rules
        from render_memory import Cache
        self._cached=Cache(512)

    def _file(self, chat_id):
        return self.root / f'chat_{int(chat_id)}' / 'forwarding.sqlite3'

    def owner(self, chat_id):
        cid=int(chat_id)
        if cid>0:
            # Real group IDs are negative. Keep compatibility with legacy
            # synthetic/older registrations explicitly typed as a group.
            known=self.legacy_rules.known_cache.get(cid)
            if known and known[1] in ('group','supergroup'):
                return self.legacy_owner
            return cid  # Private chats are their own identity, never OWNER_ID.
        absent=object();cached=self._cached.get(cid,absent)
        if cached is not absent:return cached
        path=self._file(cid)
        binding=None
        if path.is_file():
            try:
                with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=0.25)) as db:
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='settings'").fetchone():
                        row=db.execute("SELECT value FROM settings WHERE key='tenant_owner_id'").fetchone()
                        if row:
                            binding=int(row[0])
            except (OSError, sqlite3.Error, ValueError):
                # A failed read must not grant access or poison the negative cache.
                return None
        if binding is None and self.legacy_owner and self.legacy_rules.legacy_registered(cid):
            # Preserve original, already registered single-owner groups.
            binding=self.legacy_owner
        self._cached[cid]=binding
        return binding

    def claim(self, chat_id, account_id, rules):
        """Use only after an explicit Telegram admin+bot-membership check."""
        cid,uid=int(chat_id),int(account_id)
        if cid>=0 or uid<=0:
            raise ValueError('Only groups can be assigned')
        previous=self.owner(cid)
        if previous is not None and previous!=uid:
            raise ValueError('Group already belongs to another account')
        # The rules connection creates its tables, but only during registration.
        with rules.connection(cid) as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("SELECT value FROM settings WHERE key='tenant_owner_id'").fetchone()
            if row and int(row[0])!=uid:
                raise ValueError('Group already belongs to another account')
            if not row:
                db.execute("INSERT INTO settings(key,value) VALUES('tenant_owner_id',?)",(str(uid),))
        self._cached[cid]=uid
        return previous is None

# Mini App access grants live in the same per-group journalled settings module.
# No grants for private chats, no implicit grant to Telegram group administrators.
GROUP_ROLES=frozenset(('admin','accountant','operator','viewer','blocked'))
ROLE_PREFIX='mini_role:'

def group_roles(directory,cid):
    cid=int(cid)
    if cid>=0:return {}
    path=directory._file(cid)
    if not path.is_file():return {}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
            return {int(k[len(ROLE_PREFIX):]):v for k,v in db.execute("SELECT key,value FROM settings WHERE key GLOB 'mini_role:*'") if k[len(ROLE_PREFIX):].isdigit() and v in GROUP_ROLES}
    except sqlite3.Error:return {}

def group_role(directory,cid,uid):
    if int(cid)>=0:return None
    path=directory._file(cid)
    if not path.is_file():return None
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
            row=db.execute('SELECT value FROM settings WHERE key=?',(ROLE_PREFIX+str(int(uid)),)).fetchone()
            return row[0] if row and row[0] in GROUP_ROLES else None
    except sqlite3.Error:return None

def known_group_member(directory,cid,uid):
    path=directory._file(cid)
    if not path.is_file():return False
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
            return bool(db.execute('SELECT 1 FROM settings WHERE key=?',('mini_member:'+str(int(uid)),)).fetchone())
    except sqlite3.Error:return False


def set_group_role(rules,cid,uid,role,*,expected=None,actor=None):
    if int(cid)>=0 or not 0<int(uid)<2**52 or role not in GROUP_ROLES|{''}:raise ValueError('Некорректная роль или ID')
    with rules.connection(cid) as db:
        db.execute('BEGIN IMMEDIATE')
        key=ROLE_PREFIX+str(int(uid))
        if actor is not None:
            row=db.execute('SELECT value FROM settings WHERE key=?',(ROLE_PREFIX+str(int(actor)),)).fetchone()
            if not row or row[0]!='admin':raise PermissionError('Права администратора отозваны.')
        if expected is not None:
            row=db.execute('SELECT value FROM settings WHERE key=?',(key,)).fetchone()
            if (row[0] if row else '')!=expected:raise ValueError('Права изменились. Обновите список.')
        if role:db.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(key,role))
        else:db.execute('DELETE FROM settings WHERE key=?',(key,))


# Member discovery is local to a group. Cache unchanged names on the FAST path.
from render_memory import Cache
_MEMBER_CACHE=Cache(2048)
MEMBER_PREFIX='mini_member:'


def remember_group_member(rules,cid,user,*,active=True):
    uid=user.get('id') if isinstance(user,dict) else None
    if int(cid)>=0 or type(uid) is not int or not 0<uid<2**52 or user.get('is_bot'):return False
    name=' '.join(str(user.get(k) or '') for k in ('first_name','last_name')).strip()
    username=str(user.get('username') or '')
    title=(name+(' · @'+username if username else '')).strip(' ·') or str(uid)
    value=title[:160] if active else ''
    key=(str(rules.root),int(cid),uid)
    if _MEMBER_CACHE.get(key)==value:return False
    try:
        with rules.connection(cid) as db:
            if active:
                changed=db.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE value!=excluded.value",(MEMBER_PREFIX+str(uid),value)).rowcount
            else:
                changed=db.execute('DELETE FROM settings WHERE key=?',(MEMBER_PREFIX+str(uid),)).rowcount
    except (OSError,sqlite3.Error):
        # Optional contact metadata must never reject a finance/forwarding input.
        return False
    _MEMBER_CACHE[key]=value
    return bool(changed)


def group_members(directory,cid):
    path=directory._file(cid)
    if not path.is_file():return {}
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
        return {int(k[len(MEMBER_PREFIX):]):v for k,v in db.execute("SELECT key,value FROM settings WHERE key GLOB 'mini_member:*' ORDER BY value COLLATE NOCASE,key LIMIT 1000") if k[len(MEMBER_PREFIX):].isdigit()}
