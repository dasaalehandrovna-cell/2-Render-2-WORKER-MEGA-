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
