#!/usr/bin/env python3
"""Offline integration-only host tracers for one exact Fastly engine tree; no model, Cargo, GPU or network."""
from __future__ import annotations
import argparse, hashlib, json, os, stat, subprocess, sys, tempfile
from pathlib import Path

TREE='9caeeaa6a0f40df853d7923c9dd92586b348c640'
MANIFEST='8c22ffc2603a170f4b55ece34378d6b57156d196aa05e23ae9a77721cc7dc324'
BASE='aaa67e59aa4df87792b5448706e6a38388b7c9de'
M='8968bd805da66d682bb16aac898de149d1b2e6b4'; A='e8e9df89d3cfc6236ba7a3a9f09dd1f4f0dff593'
INPUTS={BASE:'85cea02b6f28cea4eb53816194ca070ac4aef4d9','e74666d175bdeef7970bc888aa82c700d378f85b':'f871a4b4a2e803afc12a3de9d3a9aa10b640aafc',M:'24f5583cc0ef649a3d01d2ff672af4a04865bd89','0ea24c51df38d777fbfef349d18cebc23dfb5a26':'882c82c4ad1861080a6cd3e890a76e85d0c067b7',A:'bfbde51bb65dd9ba8b81235e867f138523a406bf','a63ce4f7e18b5f58d7df77e06b321d2a332af461':'9d0f3f7fb47d93d3ac32329bf69839b02422b062'}
SCRIPTS={'moe':('check_cuda_moe_down_host.py','1c5459788c62d2b7f6e4ee0adcb3c90abcdcde9667393b30ad16297c1403f6e9'), 'argmax':('check_spec_argmax_staging.py','dcd630e72f387df795d63c8637bc0b98e0e048deb2673a8ff9f310833ec11964')}
CORE='f04355eb2d7884c54ff99bf560920af610a4fd27b87c437d0032541aa215106b'
class Refused(Exception):pass
def need(ok,why):
    if not ok: raise Refused(why)
def hb(b):return hashlib.sha256(b).hexdigest()
def git(repo,*args,env):
    q=subprocess.run(['git','-C',str(repo),*args],capture_output=True,env=env,timeout=25)
    need(q.returncode==0,'required local Git objects/index not available');return q.stdout

def local_file(path,size):
    try:
        a=path.lstat();need(stat.S_ISREG(a.st_mode) and a.st_size==size,'tracked input is missing, replaced, or has different bytes')
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW);f=os.fdopen(fd,'rb')
        with f:
            b=os.fstat(f.fileno());need((a.st_dev,a.st_ino,a.st_size)==(b.st_dev,b.st_ino,b.st_size),'tracked input changed during snapshot')
            v=f.read(size+1);c=os.fstat(f.fileno());need(len(v)==size and b.st_mtime_ns==c.st_mtime_ns,'tracked input changed during snapshot')
        return v,a.st_mode
    except OSError as exc:raise Refused('could not read exact local source') from exc

def stage(src,dst,env):
    """No write-tree, checkout, hooks, downloads, index refresh, or source changes in the supplied repo."""
    need(os.name=='posix' and hasattr(os,'O_NOFOLLOW'),'this offline verifier is for POSIX hosts')
    need(src.is_absolute() and src==Path(os.fsdecode(git(src,'rev-parse','--show-toplevel',env=env)).strip()).resolve(),'pass the explicit engine checkout root')
    for head,t in INPUTS.items():need(git(src,'rev-parse','--verify',head+'^{tree}',env=env).strip()==t.encode(),'published source history mismatch')
    need(not git(src,'diff-index','--cached','--name-only','--no-renames',TREE,'--',env=env),'index differs from fixed integration tree')
    need(not git(src,'ls-files','--others','--exclude-standard','-z','--',env=env),'untracked inputs present; use a clean checkout')
    entries=git(src,'ls-tree','-r','--full-tree','-l','-z',TREE,env=env).split(b'\0');need(entries[-1]==b'' and len(entries)==501,'unexpected committed manifest')
    digest=hashlib.sha256();amount=0;seen=set()
    for entry in entries[:-1]:
        hdr,name=entry.split(b'\t',1);mode,kind,oid,sz=hdr.split();size=int(sz);amount+=size
        need(mode in (b'100644',b'100755') and kind==b'blob' and 0<=size<=14612623 and amount<=14612623,'unexpected Git entry')
        rel=Path(os.fsdecode(name));need(not rel.is_absolute() and not {'.','..','.git'}.intersection(rel.parts),'unsafe source entry');path=src/rel
        for par in rel.parents:
            if par not in seen:
                need(stat.S_ISDIR((src/par).lstat().st_mode),'non-directory source ancestor');seen.add(par)
        content,attr=local_file(path,size);need(bool(attr & stat.S_IXUSR)==(mode==b'100755'),'tracked mode differs from the fixed tree')
        # Git-format blob identity plus an independently frozen aggregate SHA-256 manifest.
        need(hashlib.sha1(b'blob '+str(size).encode()+b'\0'+content).hexdigest()==oid.decode(),'tracked input differs from fixed tree')
        p=dst/rel;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(content)
        # Git stores only two ordinary-file modes. Never copy other source permission bits.
        perm=0o755 if mode==b'100755' else 0o644;p.chmod(perm)
        copied,cattr=local_file(p,size)
        need(stat.S_IMODE(cattr)==perm and copied==content,'temporary snapshot mode or bytes differ from fixed tree')
        digest.update(mode+b'\0'+name+b'\0'+hashlib.sha256(copied).digest())
    need(digest.hexdigest()==MANIFEST and amount==14612623,'whole-source manifest differs');return os.fsdecode(git(src,'rev-parse','--absolute-git-dir',env=env)).strip()

def one(s,x,y):need(s.count(x)==1,'published fixture shape differs');return s.replace(x,y)
def adapter(tag,body):
    """Only input identification changes in a temporary copy. Trace, generators, and runtime assertions stay original."""
    need(hb(body)==SCRIPTS[tag][1],'unrecognized standalone driver');s=body.decode()
    root='root=Path(__file__).resolve().parents[1]';s=one(s,root,root+'\ndef merged(path): return subprocess.check_output(["git","-C",str(root),"show","'+TREE+':"+path])')
    if tag=='moe':
        old='for name in pins:\n    if name!="src/gpu_model.rs":\n        assert (root/name).read_bytes()==raw[name], "backend/driver pins changed"'
        s=one(s,old,'live={n:(root/n).read_bytes() for n in pins}\nassert all(live[n]==merged(n) for n in pins)\nassert {n for n in pins if raw[n]!=live[n]}=={"src/gpu_model.rs","src/backend.rs","src/cuda/kernels.cu"}')
        for path in ('src/cuda/mod.rs','src/backend.rs','src/cuda/kernels.cu','src/quant/mod.rs'):
            s=one(s,'raw["'+path+'"].decode()','live["'+path+'"].decode()')
    else:
        s=one(s,"assert mask(base['src/gpu_model.rs'],orig[:2])==mask(post['src/gpu_model.rs'],new[:2]),'unexpected changes outside these two consumers'",'''assert all((root/n).read_bytes()==merged(n) for n in post)
six=subprocess.check_output(['git','-C',root,'show','''+repr(M+':src/gpu_model.rs')+''']).decode()
seven={n:subprocess.check_output(['git','-C',root,'show','''+repr(A+':')+'''+n]).decode() for n in post}
assert new==blocks(seven)
assert mask(six,orig[:2])==mask(post['src/gpu_model.rs'],new[:2]), 'unexpected changes outside these two consumers' ''')
    return s.encode()

def invoke(repo,rustc,core,check_only=False):
    if not __debug__:raise Refused('do not use Python optimization for assertion-based fixtures')
    repo=repo.resolve(); out={'scope':'synthetic_integration_only','tree':TREE,'manifest_sha256':MANIFEST,'tracked_files':500,'tracked_bytes':14612623,'used_model_gpu_or_windows':False}
    with tempfile.TemporaryDirectory(prefix='fastly-fixed-stack-') as td:
        top=Path(td);snap=top/'source';snap.mkdir();home=top/'home';home.mkdir();tmp=top/'tmp';tmp.mkdir();env={'PATH':os.defpath,'HOME':str(home),'TMPDIR':str(tmp),'LANG':'C','LC_ALL':'C','GIT_OPTIONAL_LOCKS':'0','GIT_NO_REPLACE_OBJECTS':'1','GIT_NO_LAZY_FETCH':'1','GIT_TERMINAL_PROMPT':'0','GIT_CONFIG_GLOBAL':os.devnull,'GIT_CONFIG_NOSYSTEM':'1','GIT_ALLOW_PROTOCOL':'','PYTHONDONTWRITEBYTECODE':'1'}
        gd=stage(repo,snap,env);env.update(GIT_DIR=gd,GIT_WORK_TREE=str(snap));drivers={}
        for tag,(fn,_) in SCRIPTS.items():
            orig=snap/'tools'/fn;ad=snap/'tools'/('integration_'+fn);ad.write_bytes(adapter(tag,orig.read_bytes()));drivers[tag]=(orig,ad)
        out['adapter_driver_sha256']={k:hb(v[1].read_bytes()) for k,v in drivers.items()}
        if check_only:out['host_traces']='not_run';return out
        need(rustc is not None and core is not None,'provide an already-installed rustc and exact locked cudarc core source')
        comp=rustc.resolve();need(comp.is_file() and os.access(comp,os.X_OK),'installed rustc unavailable')
        # No discovery or reads beyond the designated existing dependency file.
        cs=core.lstat();need(stat.S_ISREG(cs.st_mode) and cs.st_size<=1500000,'expected a local cudarc core source');b,_=local_file(core,cs.st_size);need(hb(b)==CORE,'locked cudarc source does not match');cp=top/'core.rs';cp.write_bytes(b)
        golden={'moe':'59e19713d720d94319edeea530fba25e9248fa534f6e19e700ca85eb76dd2b91','argmax':'0d7a74348fb33f6afb5ea1a995dcdc57ef4c58554f0a79ef80bdc7bcbe7cf33b'}
        data={};red={'moe':b'backend/driver pins changed','argmax':b'unexpected changes outside these two consumers'}
        for tag,(orig,ad) in drivers.items():
            args=['--rustc',str(comp)]+(['--cudarc-core',str(cp)] if tag=='moe' else [])
            def run(d):return subprocess.run([sys.executable,'-I','-S','-B',str(d),*args],cwd=snap,env=env,capture_output=True,timeout=120)
            before=run(orig);need(before.returncode==1 and before.stderr.rstrip().endswith(b'AssertionError: '+red[tag]),'original standalone gate did not remain red for the expected reason')
            now=run(ad);need(now.returncode==0,'adapted host trace did not pass')
            lines=now.stdout.decode('utf-8').splitlines();need(len(lines)==(7 if tag=='moe' else 2),'incomplete host trace measurements');need(hb(now.stdout)==golden[tag],'trace did not match previous exact integration run')
            data[tag]={'standalone':'expected_pin_rejection','integrated':'passed','stdout_sha256':hb(now.stdout),'lines':len(lines)}
        out['host_traces']=data;return out

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--repo',required=True,type=Path);p.add_argument('--rustc',type=Path);p.add_argument('--cudarc-core',type=Path);p.add_argument('--check-only',action='store_true');a=p.parse_args()
    try:out=invoke(a.repo,a.rustc,a.cudarc_core,a.check_only)
    except (Refused,OSError,ValueError,subprocess.TimeoutExpired) as exc:
        print('combined host fixture refused: '+(str(exc) if isinstance(exc,Refused) else 'local input/tool unavailable'),file=sys.stderr);return 2
    print(json.dumps(out,sort_keys=True));return 0
if __name__=='__main__':raise SystemExit(main())
