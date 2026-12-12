#!/usr/bin/env python3
"""Local-file rclone emulator for OFFLINE unit testing only. Not used in production."""
import json,os,shutil,sys
from pathlib import Path

def main():
    argv=[x for x in sys.argv[1:] if x!='--ask-password=false']
    root=Path(os.environ['FAKE_MEGA_ROOT'])
    def convert(p):
        return root/p.split(':',1)[1].lstrip('/') if p.startswith('finance24:') else Path(p)
    cmd=next((i for i,x in enumerate(argv) if x in ('copyto','moveto','lsf','cat','lsjson','copy','mkdir','deletefile')),None)
    if cmd is None:return 1
    action=argv[cmd]
    if action=='mkdir':convert(argv[-1]).mkdir(parents=True,exist_ok=True);return 0
    if action=='deletefile':convert(argv[-1]).unlink();return 0
    if action in ('copyto','moveto','copy'):
        src,dest=map(convert,argv[cmd+1:cmd+3])
        if action=='copy':
            if src.exists():shutil.copytree(src,dest,dirs_exist_ok=True)
            else:return 1
        else:
            dest.parent.mkdir(parents=True,exist_ok=True)
            if action=='moveto':shutil.move(str(src),str(dest))
            else:shutil.copyfile(src,dest)
        return 0
    if action=='cat':sys.stdout.buffer.write(convert(argv[cmd+1]).read_bytes());return 0
    if action=='lsf':
        path=convert(argv[-1]);dirs='--dirs-only' in argv
        if path.exists():
            for p in sorted(path.iterdir()):
                if p.is_dir()==dirs:print(p.name+'/' if dirs else p.name)
        return 0
    if action=='lsjson':
        path=convert(argv[-1]);items=[]
        if path.exists():
            for p in path.rglob('*'):
                items.append({'Path':p.relative_to(path).as_posix(),'Size':p.stat().st_size if p.is_file() else 0,'IsDir':p.is_dir()})
        print(json.dumps(items));return 0
    return 1
if __name__=='__main__':sys.exit(main())
