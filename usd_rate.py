"""DolarAPI blue sell quote, cached by a single independent daemon.
No caller (including Google workers) ever performs an HTTP request here.
"""
import json, logging, math, threading, time, urllib.request
from datetime import datetime, timezone
URL='https://dolarapi.com/v1/dolares/blue'
INTERVAL=1800
_quote=None
_started=False

def parse(payload):
    rate=float(payload['venta'])
    if not math.isfinite(rate) or rate<=0:raise ValueError('Invalid venta')
    stamp=str(payload.get('fechaActualizacion') or '')[:64]
    return (rate,stamp, time.time())

def cached():
    return _quote

def label(quote):
    return 'Курс USD/ARS · blue venta'+(' · '+quote[1] if quote[1] else '')+(' · кэш' if time.time()-quote[2]>INTERVAL*2 else '')

def refresh():
    global _quote
    with urllib.request.urlopen(urllib.request.Request(URL,headers={'Accept':'application/json','User-Agent':'Pereprava/2.7.37'}),timeout=8) as r:
        old=_quote
        _quote=parse(json.loads(r.read(65537)))
    if old is None or old[0]!=_quote[0]:
        from google_auto import wake
        wake()

def start():
    global _started
    if _started:return
    _started=True
    def loop():
        while True:
            try:refresh();delay=INTERVAL
            except Exception as exc:
                logging.getLogger(__name__).warning('USD blue refresh: %s',type(exc).__name__);delay=300
            time.sleep(delay)
    threading.Thread(target=loop,daemon=True,name='usd-blue-rate').start()
