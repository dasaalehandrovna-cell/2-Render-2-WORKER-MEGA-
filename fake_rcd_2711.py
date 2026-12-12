#!/usr/bin/env python3
"""Offline HTTP emulator, not installed in production Docker image."""
import base64,json,os,shutil,sys,threading,time
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer

if sys.argv[1:3]==['config','providers']:
    print(json.dumps([{'Name':'mega'}]));sys.exit(0)
if sys.argv[1:2]==['obscure']:
    sys.stdin.readline();print('fake-obscured');sys.exit(0)
if sys.argv[1:2]!=['rcd']:sys.exit(1)
port=int(sys.argv[sys.argv.index('--rc-addr')+1].split(':')[-1])
root=Path(os.environ['HOME'])/'fake_cloud';root.mkdir(parents=True,exist_ok=True)
expected='Basic '+base64.b64encode((os.environ['RCLONE_RC_USER']+':'+os.environ['RCLONE_RC_PASS']).encode()).decode()
jobs={};lock=threading.Lock();execution=str(os.getpid())
def location(fs,remote=''):
    if fs.startswith('finance24:'):
        return root/fs.split(':',1)[1].lstrip('/')/remote
    return Path(fs)/remote

def operation(method,p):
    if method=='core/version':return {'version':'v1.75.2-fake'}
    if method=='operations/list':
        directory=location(p['fs'],p['remote']);opt=p.get('opt',{})
        if not directory.is_dir():raise FileNotFoundError('directory not found')
        listing=[]
        for f in (directory.rglob('*') if opt.get('recurse') else directory.iterdir()):
            if opt.get('dirsOnly') and not f.is_dir():continue
            if opt.get('filesOnly') and not f.is_file():continue
            listing.append({'Path':f.relative_to(location(p['fs'])).as_posix(),'Name':f.name,'Size':f.stat().st_size if f.is_file() else 0,'IsDir':f.is_dir()})
        return {'list':listing}
    if method=='operations/mkdir':
        location(p['fs'],p['remote']).mkdir(parents=True,exist_ok=True);return {}
    if method=='operations/deletefile':
        location(p['fs'],p['remote']).unlink();return {}
    if method in ('operations/copyfile','operations/movefile','sync/copy','sync/move'):
        src=location(p['srcFs'],p.get('srcRemote',''));dst=location(p['dstFs'],p.get('dstRemote',''))
        if not src.exists():raise FileNotFoundError('object not found')
        if 'fail-upload' in str(dst):raise RuntimeError('quota exceeded')
        if 'slow-upload' in str(dst):time.sleep(2)
        dst.parent.mkdir(parents=True,exist_ok=True)
        if method=='operations/copyfile':shutil.copyfile(src,dst)
        elif method=='sync/copy':shutil.copytree(src,dst,dirs_exist_ok=True)
        else:shutil.move(str(src),str(dst))
        return {}
    raise ValueError('unknown operation '+method)

def execute(i,method,p):
    try:out=operation(method,p);status={'success':True,'output':out,'error':''}
    except Exception as e:status={'success':False,'output':{},'error':str(e)}
    jobs[i].update(status,finished=True)

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_POST(self):
        if self.headers.get('Authorization')!=expected:self.send_error(401);return
        try:
            p=json.loads(self.rfile.read(int(self.headers.get('Content-Length','0'))));method=self.path[1:]
            if method=='job/status':out=dict(jobs[p['jobid']])
            elif method=='job/stop':out={}
            elif p.get('_async'):
                with lock:
                    i=len(jobs)+1;jobs[i]={'finished':False,'executeId':execution}
                threading.Thread(target=execute,args=(i,method,p),daemon=True).start()
                out={'jobid':i,'executeId':execution}
            else:out=operation(method,p)
            status=200
        except Exception as e:status=500;out={'error':str(e)}
        body=json.dumps(out).encode();self.send_response(status);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)

ThreadingHTTPServer(('127.0.0.1',port),Handler).serve_forever()
