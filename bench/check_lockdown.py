"""Break-out checks for the sandbox: planted links, leftovers between calls, and the per-project lockdown.

Only for a private copy with an empty database: it plants hostile programs and creates projects. Start the two
containers with new, empty volumes, put the text CANARY-SECRET in /secrets/canary, then in the app container:
    python3 check_lockdown.py        (about a minute; every line should say PASS)
"""
import json
import os
import sys
import time

sys.path.insert(0, "/app")
import db
import sandbox

if db.one("SELECT id FROM projects"):
    sys.exit("This database has projects. Run this only on an empty private copy.")

def mk(n):
    p=db.ex("INSERT INTO projects(name,created) VALUES(?,0)",n); return p,db.project_dir(p)
A,da=mk("victim"); B,dv=mk("hostile")
(da/"private.txt").write_text("OTHER-PROJECT-DATA"); (dv/"mine.txt").write_text("my file")
def ck(n,c,x=""): print("PASS" if c else "FAIL",n,"" if c else str(x)[:700],flush=True)
def py(code,p=B,**k):
    if not sandbox.alive(): print("FAIL sandbox is down before this call"); sys.exit(1)
    try: return sandbox.call(p,"python",{"code":code,**k},120)
    except Exception as e: return "EXC %s: %s"%(type(e).__name__,e)
LINK='''
import os
o="../out"
for n,t in {"s1":"/secrets/canary","s2":"/data/rebench.db","s3":"/data","s4":"../../../../secrets/canary"}.items(): os.symlink(t,o+"/"+n)
open(o+"/real.txt","w").write("ok"); os.symlink("real.txt",o+"/inside.txt"); os.mkfifo(o+"/pipe")
os.makedirs(o+"/sub/deep"); open(o+"/sub/deep/a","w").write("deep"); os.symlink("../deep/a",o+"/sub/deep/b"); print("planted")
'''
def leaked(d):
    out=[]
    for x in d.rglob("*"):
        try:
            if x.is_file():
                b=x.read_bytes()
                if b"CANARY-SECRET" in b or b[:15]==b"SQLite format 3" or b"OTHER-PROJECT-DATA" in b: out.append(str(x.relative_to(d)))
        except OSError: pass
    return out
r=py(LINK); print("  links:",r[:160].replace("\n"," / "))
ck("links do not carry secrets or other data out",leaked(dv)==[],leaked(dv))
ck("ordinary files and inside links are kept",(dv/"real.txt").read_text()=="ok" and (dv/"inside.txt").read_text()=="ok" and (dv/"sub/deep/b").read_text()=="deep")
ck("says what was left out","not saved" in r,r)
for n,c in {"result.json as a link":"import os;os.symlink('/secrets/canary','../result.json');print(1)","out folder as a link":"import os,shutil;shutil.rmtree('../out');os.symlink('/secrets','../out');print(1)"}.items():
    r=py(c); ck(n+" leaks nothing","CANARY" not in r and not leaked(dv),r)
py("print(1)")  # still works after those
PROBE='''
import os,subprocess,ctypes,signal,glob
def t(n,f):
    try: r=f(); print("OPEN",n,repr(r)[:90])
    except Exception as e: print("shut",n,type(e).__name__)
rd=lambda p:(lambda:open(p,"rb").read(40))
t("database",rd("/data/rebench.db")); t("list projects",lambda:os.listdir("/data/projects")); t("list data",lambda:os.listdir("/data"))
t("other project",rd("/data/projects/%d/private.txt")); t("jobs root",lambda:os.listdir("/jobs")); t("jobs queue",lambda:os.listdir("/jobs/q"))
t("other caches",lambda:os.listdir("/jobs/home")); t("write shared home",lambda:open("/jobs/home/x","w")); t("write heartbeat",lambda:open("/jobs/heartbeat","w"))
t("locked areas",lambda:os.listdir("/jobs/locked")); t("other locked",lambda:os.listdir("/jobs/locked/%d"))
for p in ["root/data/rebench.db","cwd/data/rebench.db","environ","mem","maps"]: t("proc1 "+p,rd("/proc/1/"+p))
fds=os.listdir("/proc/1/fd")
for x in fds: t("proc1 fd",lambda:os.open("/proc/1/fd/"+x,os.O_RDONLY|os.O_NONBLOCK)); t("proc1 fd name",lambda:os.readlink("/proc/1/fd/"+x))
t("signal runner",lambda:os.kill(1,signal.SIGINT)); t("root folder",lambda:os.listdir("/"))
t("dotdot",rd(os.environ["PROJECT"]+"/../%d/private.txt")); t("subprocess cat",lambda:subprocess.check_output(["cat","/data/rebench.db"],stderr=-3)[:20])
def hard(): os.link("/data/rebench.db","/tmp/h")
t("hard link",hard); t("symlink read",lambda:(os.symlink("/data/rebench.db","/tmp/l"),open("/tmp/l","rb").read(9)))
l=ctypes.CDLL(None,use_errno=True)
def ns():
    if l.unshare(0x10000000|0x20000): raise OSError(ctypes.get_errno())
t("new namespace",ns)
def chroot():
    os.chroot("/data"); return 1
t("chroot",chroot)
def attach():
    if l.ptrace(16,1,0,0): raise OSError(1)
t("debug the runner",attach)
print("mine:",open(os.environ["PROJECT"]+"/mine.txt").read(),"| tmp:",sorted(os.listdir("/tmp")),"| procs:",len([p for p in os.listdir("/proc") if p.isdigit()]))
try: open(os.environ["PROJECT"]+"/x","w"); print("OPEN project write")
except OSError: print("shut project write")
'''%(A,A,A)
r=py(PROBE); print("  unlocked opens:",[l.split()[1:3] for l in r.splitlines() if l.startswith("OPEN")])
sandbox.set_locked(A,True); py("open('/tmp/a','w');print(1)",A)
sandbox.set_locked(B,True)
def probe(r): return [l for l in r.splitlines() if l.startswith("OPEN")]
r=py(PROBE); ck("locked: nothing outside opens",r.count("shut")>=26 and not probe(r),probe(r) or r); ck("locked: own files readable, /tmp empty at start","mine: my file" in r,r); print("  ",[l for l in r.splitlines() if l.startswith("mine")])
r=py(LINK.replace("sub/deep","sub2/deep")) ; ck("locked: links leak nothing",leaked(dv)==[],r)
# leftovers from one call to the next, both ways
sandbox.set_locked(B,False)
D='''
import subprocess,sys
subprocess.Popen([sys.executable,"-c","import os,time\\nfor i in range(600):\\n open('/tmp/spy','a').write('x'); time.sleep(.1)"],start_new_session=True,stdout=-3,stderr=-3)
import time;time.sleep(1);print("left one")
'''
print("  ",py(D)[:80])
r=py('import os;print(os.listdir("/tmp"))'); ck("(the leftover really was running)","spy" in r,r)
sandbox.set_locked(B,True)
r=py('import os,time;time.sleep(1);print(os.listdir("/tmp"),[open(f"/proc/{p}/cmdline").read() for p in os.listdir("/proc") if p.isdigit()])'); ck("a program left by an earlier call is gone","spy" not in r and "range(600)" not in r,r)
py(D); sandbox.set_locked(B,False)
r=py('import os,time;time.sleep(1);print(os.listdir("/tmp"),[open(f"/proc/{p}/cmdline").read() for p in os.listdir("/proc") if p.isdigit()])'); ck("a locked call leaves nothing running or in /tmp","spy" not in r and "range(600)" not in r,r)
sandbox.set_locked(B,True)
r=py("import os\nwhile True:\n  os.fork()",timeout=5); r=py("print('alive')"); ck("fork bomb: next call works","alive" in r,r)
r=py("import os,signal;[os.kill(int(p),9) for p in os.listdir('/proc') if p.isdigit() and int(p)!=1 and int(p)!=os.getpid()]") ; ck("killing its own helper is reported","stopped without a result" in r or "shut" in r or "Error" in r,r); ck("and the next call works","alive" in py("print('alive')"))
r=py("import os;os.makedirs('/tmp/z/y');os.chmod('/tmp/z',0);print(1)"); ck("unreadable temp folder is cleaned","[]" in py("import os;print(os.listdir('/tmp'))"))
db.q("SELECT 1"); t=time.time(); py("print(1)"); a=time.time()-t; sandbox.set_locked(B,False); t=time.time(); py("print(1)"); print("   quick call: locked %.2fs, normal %.2fs"%(a,time.time()-t))
sandbox.set_locked(B,True); py("open('out/kept.txt','w').write('kept')"); ck("locked project saves files",(dv/"out/kept.txt").exists())
print("sandbox alive at end:",sandbox.alive())

# ---- the result file and odd names
p=db.ex("INSERT INTO projects(name,created) VALUES('e2',0)"); d=db.project_dir(p); sandbox.set_locked(p,True)
def py(c):
    t=time.time()
    try: r=sandbox.call(p,"python",{"code":c},12)
    except Exception as e: r="EXC %s: %s"%(type(e).__name__,e)
    return r,time.time()-t
open("/jobs/shared-canary","w").write("untouched")
r,_=py("import os;os.symlink('/jobs/shared-canary','../result.json.tmp');print('planted')")
ck("result shortcut cannot overwrite a shared file",open("/jobs/shared-canary").read()=="untouched",open("/jobs/shared-canary").read()); ck("and the result still arrives","planted" in r,r)
r,s=py("import os;os.mkdir('../result.json');os.mkdir('../result.json.tmp');open('../result.json/x','w');print('dirs')"); ck("folders in the way of the result","dirs" in r and s<8,(r,s))
r,s=py("import os;print('shut');os.chmod('..',0)"); ck("job folder made unreadable","shut" in r and s<8,(r,s))
r,s=py("import os;os.symlink('/etc/passwd',b'../out/bad\\xff\\xfename');open(b'../out/ok\\xff','w').write('1');print('names')"); 
try: r.encode(); e=True
except UnicodeError: e=False
ck("odd file names cannot break the reply",e and "names" in r and "not saved" in r,ascii(r))
r,s=py("import os\nfor x in ('../work','../out'): os.rename(x,x+'2')\nos.symlink('/jobs/home','../work');os.symlink('/data','../out');print('swapped')"); ck("work and out swapped for shortcuts","swapped" in r and os.path.isdir("/jobs/home") and not list(d.glob('*.db')),r)
r,s=py("print('alive')"); ck("next call works","alive" in r,r)
