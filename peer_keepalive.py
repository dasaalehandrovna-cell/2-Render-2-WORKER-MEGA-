"""Optional peer heartbeat for Finance 2.6.5.

Pinging is NOT a database backup. A separate external monitor must poll this
bot's /keepalive if it needs to receive inbound probes while sleeping.
"""
import ipaddress
import logging
import os
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

LOG = logging.getLogger('finance263.peer')


def clean_url(raw, allowed=None):
    """Allow HTTPS public Render endpoints only (or explicit operator allowlist).

    Reject local addresses, credentials, arbitrary paths and redirects.
    """
    text = str(raw or '').strip().rstrip('/')
    if not text:
        return ''
    p = urllib.parse.urlsplit(text)
    if p.scheme != 'https' or p.username or p.password or p.port not in (None, 443):
        raise ValueError('Требуется публичный HTTPS-адрес без паролей и нестандартного порта')
    host = (p.hostname or '').lower().rstrip('.')
    allowed_hosts = [v.strip().lower() for v in (allowed or os.getenv('PEER_ALLOWED_HOSTS','')).split(',') if v.strip()]
    if not (host.endswith('.onrender.com') or host in allowed_hosts):
        raise ValueError('Разрешены серверы *.onrender.com (и явно разрешённые PEER_ALLOWED_HOSTS)')
    if p.query or p.fragment or p.path not in ('','/','/keepalive','/health'):
        raise ValueError('Вставьте только адрес сервера, без пути и параметров')
    if any(x in host for x in ('%', '[', ']', '\\')):
        raise ValueError('Недопустимый адрес')
    return f'https://{host}'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class PeerKeepalive:
    def __init__(self, store, owner_id):
        self.store = store
        self.owner_id = int(owner_id)
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.stats = {'last_ok': 0, 'last_attempt': 0, 'ok': 0, 'fail': 0, 'last_error': ''}
        self._opener = urllib.request.build_opener(NoRedirect)
        self._thread = None

    def settings(self):
        # One indexed lookup per setting, only on Settings opening or peer wake.
        get=lambda k,d:self.store.get_setting(self.owner_id,k,d)
        return {
            'enabled': get('peer_enabled',os.getenv('PEER_KEEPALIVE_ENABLED','0')).lower() in ('1','true','yes','on'),
            'url': get('peer_url',os.getenv('PEER_KEEPALIVE_URL','')),
            'interval': max(1,min(86400,int(get('peer_interval_seconds',os.getenv('PEER_KEEPALIVE_INTERVAL_SECONDS','600'))))),
        }

    def configure(self, key, value):
        self.store.set_setting(self.owner_id,key,str(value))
        self.wake.set()

    def ping(self, url):
        base = clean_url(url)
        if not base:
            return False,'URL_NOT_SET'
        host = urllib.parse.urlsplit(base).hostname
        if host and not host.endswith('.onrender.com'):
            addresses=socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)
            if not addresses or any(not ipaddress.ip_address(x[4][0]).is_global for x in addresses):
                return False,'PRIVATE_ADDRESS_BLOCKED'
        req = urllib.request.Request(base+'/keepalive',method='HEAD',
            headers={'User-Agent':'Pereprava-Finance-Peer/2.6.8'})
        try:
            with self._opener.open(req, timeout=3) as response:
                status=response.status
                if 200 <= status < 300:
                    return True,'OK'
                return False,f'HTTP_{status}'
        except urllib.error.HTTPError as exc:
            return False,f'HTTP_{exc.code}'
        except Exception as exc:
            return False,type(exc).__name__

    def ping_once(self):
        cfg=self.settings()
        self.stats['last_attempt']=int(time.time())
        try:ok,reason=self.ping(cfg['url'])
        except Exception as exc:ok,reason=False,type(exc).__name__
        if ok:
            self.stats['last_ok']=int(time.time());self.stats['ok']+=1;self.stats['last_error']=''
        else:
            self.stats['fail']+=1;self.stats['last_error']=reason
        return ok,reason

    def _loop(self):
        while not self.stop.is_set():
            cfg=self.settings()
            if not (cfg['enabled'] and cfg['url']):
                self.wake.wait(60);self.wake.clear();continue
            self.ping_once()
            self.wake.wait(cfg['interval']);self.wake.clear()

    def start(self):
        if self._thread is None:
            self._thread=threading.Thread(target=self._loop,daemon=True,name='peer-keepalive')
            self._thread.start()
