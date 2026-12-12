"""Read-only container diagnostics; no network, DB or Render API calls."""
import os
from pathlib import Path
from html import escape

def _read(p):
    try:return Path(p).read_text().strip()
    except (OSError,UnicodeError):return ''

def _number(p):
    s=_read(p)
    try:
        n=int(s)
        return n if 0<=n<2**60 else None
    except ValueError:return None

def _fields(p):
    out={}
    for line in _read(p).splitlines():
        parts=line.split()
        if len(parts)>=2:
            try:out[parts[0].rstrip(':')]=int(parts[1])
            except ValueError:pass
    return out

def snapshot(cgroup='/sys/fs/cgroup',proc='/proc'):
    base=Path(cgroup);p=Path(proc)
    v2=(base/'memory.current').exists()
    root=base if v2 else base/'memory'
    current=_number(root/('memory.current' if v2 else 'memory.usage_in_bytes'))
    limit=_number(root/('memory.max' if v2 else 'memory.limit_in_bytes'))
    peak=_number(root/('memory.peak' if v2 else 'memory.max_usage_in_bytes'))
    events=_fields(root/'memory.events') if v2 else {'failcnt':_number(root/'memory.failcnt')}
    memory_stat=_fields(root/'memory.stat') if v2 else {}
    status=_fields(p/'self/status')
    processes={'rclone':0,'megacmd':0};counts={'rclone':0,'megacmd':0}
    try:
        for entry in p.iterdir():
            if not entry.name.isdigit():continue
            name=_read(entry/'comm')
            kind='rclone' if name=='rclone' else ('megacmd' if name.startswith(('mega-cmd','MEGAcmd','megacmd')) else None)
            if kind:
                rss=_fields(entry/'status').get('VmRSS')
                if rss is not None:processes[kind]+=rss*1024;counts[kind]+=1
    except OSError:pass
    return {'current':current,'limit':limit,'peak':peak,'events':events,'memory_stat':{k:memory_stat[k] for k in ('anon','file','kernel','slab','sock','shmem') if k in memory_stat},'threads':status.get('Threads'),'python':status.get('VmRSS',0)*1024 if 'VmRSS' in status else None,'python_peak':status.get('VmHWM',0)*1024 if 'VmHWM' in status else None,'processes':processes,'counts':counts,'source':'cgroup v2' if v2 else 'cgroup v1'}

def view(transport,cache_counts=None):
    s=snapshot();fmt=lambda n: 'н/д' if n is None else f'{n/1048576:.1f} МиБ'
    current,limit=s['current'],s['limit'];pct=current/limit*100 if current is not None and limit else None
    bar=('█'*min(10,max(0,int(pct/10)))+'░'*(10-min(10,max(0,int(pct/10))))+f' {pct:.1f}%') if pct is not None else 'н/д'
    result=['🧠 <b>Память Render</b>','',f'Контейнер: <b>{fmt(current)} / {fmt(limit)}</b>',bar,
        f'Свободно до лимита: {fmt(max(0,limit-current) if limit is not None and current is not None else None)}',f'Пик контейнера: {fmt(s["peak"])}','',
        f'Python RSS: {fmt(s["python"])}',f'Python пик RSS: {fmt(s["python_peak"])}',
        f'rclone RSS: {fmt(s["processes"]["rclone"])} · процессов {s["counts"]["rclone"]}',
        f'MEGAcmd RSS: {fmt(s["processes"]["megacmd"])} · процессов {s["counts"]["megacmd"]}',
        f'Транспорт: {escape(str(transport))}',f'OOM: {s["events"].get("oom","н/д")} · OOM kill: {s["events"].get("oom_kill","н/д")}',
        f'Источник: {s["source"]}. RSS отдельных процессов может включать общие страницы.','Обновление только по кнопке; без запросов к Render API.']
    stats=s['memory_stat']
    if stats:
        result[7:7]=['Разбивка cgroup (не RSS):', *(f'{label}: {fmt(stats[k])}' for k,label in (('anon','Анонимная память'),('file','Файловый кэш (вкл. shmem)'),('kernel','Память ядра')) if k in stats),'']
    if s['threads'] is not None:result.insert(-2,f'Потоков Python: {s["threads"]}')
    if cache_counts:
        result[-2:-2]=['Кэши (число объектов, не МиБ):',*(f'{escape(label)}: {int(count)}' for label,count in cache_counts.items())]
    return '\n'.join(result)


def capacity_available(cgroup='/sys/fs/cgroup'):
    """Advisory check only; no semaphore or sleep on request paths."""
    root=Path(cgroup)
    for kind in ('memory','pids'):
        current=_number(root/(kind+'.current'));limit=_number(root/(kind+'.max'))
        if current is not None and limit and current>=limit*0.85:return False
    return True


from collections import OrderedDict

class Cache(OrderedDict):
    """Disposable LRU metadata. Eviction never deletes business rows."""
    def __init__(self,limit=512):super().__init__();self.limit=limit
    def _touch(self,key):
        try:self.move_to_end(key)
        except KeyError:pass
    def _trim(self):
        if len(self)>self.limit:
            try:self.popitem(last=False)
            except KeyError:pass
    def __getitem__(self,key):
        value=super().__getitem__(key);self._touch(key);return value
    def get(self,key,default=None):
        try:return self[key]
        except KeyError:return default
    def __setitem__(self,key,value):
        super().__setitem__(key,value);self._touch(key);self._trim()
    def setdefault(self,key,default=None):
        value=super().setdefault(key,default);self._touch(key);self._trim();return value


from collections.abc import MutableMapping
import sqlite3
import pickle

class SpillIndex(MutableMapping):
    """Google's disposable row-address index spills to private temp SQLite.
    One scheduler owns each index; no network or locks while accessing it.
    Values are serialized by this process, never deserialized from remote bytes.
    """
    def __init__(self,limit=256):self.limit=limit;self.memory={};self.db=None
    def _spill(self):
        self.db=sqlite3.connect('',isolation_level=None,check_same_thread=False)
        self.db.execute('PRAGMA temp_store=FILE');self.db.execute('PRAGMA cache_size=-128')
        self.db.execute('CREATE TABLE entries(k TEXT PRIMARY KEY,v BLOB NOT NULL) WITHOUT ROWID')
        self.db.execute('BEGIN')
        self.db.executemany('INSERT INTO entries VALUES(?,?)',((k,pickle.dumps(v,protocol=4)) for k,v in self.memory.items()))
        self.db.execute('COMMIT');self.memory.clear()
    def __getitem__(self,key):
        if self.db is None:return self.memory[key]
        row=self.db.execute('SELECT v FROM entries WHERE k=?',(key,)).fetchone()
        if row is None:raise KeyError(key)
        return pickle.loads(row[0])
    def __setitem__(self,key,value):
        if self.db is None:
            self.memory[key]=value
            if len(self.memory)>self.limit:self._spill()
        else:self.db.execute('INSERT OR REPLACE INTO entries VALUES(?,?)',(key,pickle.dumps(value,protocol=4)))
    def __delitem__(self,key):
        if self.db is None:del self.memory[key]
        elif not self.db.execute('DELETE FROM entries WHERE k=?',(key,)).rowcount:raise KeyError(key)
    def __iter__(self):
        if self.db is None:yield from self.memory
        else:
            after=None
            while True:
                rows=(self.db.execute('SELECT k FROM entries ORDER BY k LIMIT 500').fetchall() if after is None else
                      self.db.execute('SELECT k FROM entries WHERE k>? ORDER BY k LIMIT 500',(after,)).fetchall())
                if not rows:break
                for row in rows:yield row[0]
                after=rows[-1][0]
    def __len__(self):
        return len(self.memory) if self.db is None else self.db.execute('SELECT COUNT(*) FROM entries').fetchone()[0]
    def values(self):
        if self.db is None:yield from self.memory.values()
        else:
            for row in self.db.execute('SELECT v FROM entries'):yield pickle.loads(row[0])
    def release_memory(self):
        if self.db is not None:self.db.execute('PRAGMA shrink_memory')
    def __del__(self):
        if getattr(self,'db',None) is not None:self.db.close()
