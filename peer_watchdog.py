"""Minimal second Render service, started with: python peer_watchdog.py.

Deploy separately with PEER_TARGET_URL=https://main-bot.onrender.com and
PEER_INTERVAL_SECONDS=600. It has no Telegram token or finance database.
"""
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from peer_keepalive import clean_url, PeerKeepalive

logging.basicConfig(level=logging.INFO)
TARGET = os.environ.get('PEER_TARGET_URL','')
INTERVAL=max(1,min(86400,int(os.environ.get('PEER_INTERVAL_SECONDS','600'))))

class Handler(BaseHTTPRequestHandler):
    def do_HEAD(self):self.respond(False)
    def do_GET(self):self.respond(True)
    def respond(self,with_body):
        if self.path not in ('/health','/keepalive','/'):
            self.send_error(404);return
        body=b'OK' if with_body else b''
        self.send_response(200);self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        if body:self.wfile.write(body)
    def log_message(self,*args):pass

def poll():
    class Empty:
        def get_setting(self,*args):return ''
    probe=PeerKeepalive(Empty(),0)
    try:target=clean_url(TARGET)
    except ValueError as exc:
        logging.error('Invalid PEER_TARGET_URL: %s',exc);return
    while True:
        try:
            ok,reason=probe.ping(target)
            if not ok:logging.warning('Main server heartbeat: %s',reason)
        except Exception as exc:
            logging.warning('Main heartbeat error: %s',type(exc).__name__)
        time.sleep(INTERVAL)

if __name__=='__main__':
    threading.Thread(target=poll,daemon=True).start()
    port=int(os.environ.get('PORT','10000'))
    ThreadingHTTPServer(('0.0.0.0',port),Handler).serve_forever()
