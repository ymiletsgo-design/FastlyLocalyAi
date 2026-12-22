"""Opt-in offline integration and mutation checks. The supplied engine checkout is never modified."""
import hashlib, os, stat, subprocess, tempfile, unittest
from unittest import mock
from pathlib import Path
import combined_host_fixtures as c

class Format(unittest.TestCase):
    def test_driver_bytes_are_pinned_and_substitutions_unique(self):
        for k in c.SCRIPTS:
            with self.assertRaises(c.Refused): c.adapter(k,b'# substituted fixture')
        for s in ('','xx'):
            with self.assertRaises(c.Refused): c.one(s,'x','y')
        self.assertEqual(c.one('zxyz','x','q'),'zqyz')

@unittest.skipUnless(os.name=='posix' and os.environ.get('FASTLY_COMBINED_ENGINE'),'needs explicitly supplied exact local engine checkout')
class Integrated(unittest.TestCase):
    def test_all_snapshot_bytes_modes_and_unchanged_input(self):
        src=Path(os.environ['FASTLY_COMBINED_ENGINE']).resolve()
        env={**os.environ,'GIT_OPTIONAL_LOCKS':'0','GIT_NO_REPLACE_OBJECTS':'1','GIT_NO_LAZY_FETCH':'1'}
        def g(*a):return subprocess.check_output(['git','-C',str(src),*a],env=env)
        rows=[r.split(b'\t',1) for r in g('ls-tree','-rz','--full-tree',c.TREE).split(b'\0') if r]
        self.assertEqual(len(rows),500)
        modes={os.fsdecode(n):(0o755 if h.split()[0]==b'100755' else 0o644) for h,n in rows}
        self.assertEqual(sum(m==0o755 for m in modes.values()),12)
        index=Path(os.fsdecode(g('rev-parse','--path-format=absolute','--git-path','index')).strip())
        def digest(folder):return {n:(hashlib.sha256((folder/n).read_bytes()).digest(),stat.S_IMODE((folder/n).lstat().st_mode)) for n in modes}
        before=digest(src);index_before=index.read_bytes()
        with tempfile.TemporaryDirectory() as t:
            out=Path(t)/'snapshot';out.mkdir();mask=os.umask(0o077)
            try:c.stage(src,out,env)
            finally:os.umask(mask)
            actual=digest(out)
            self.assertEqual({n:v[1] for n,v in actual.items()},modes)
            self.assertEqual({n:v[0] for n,v in actual.items()},{n:v[0] for n,v in before.items()})
            failed=Path(t)/'bad';failed.mkdir();mask=os.umask(0o077)
            try:
                with mock.patch.object(Path,'chmod',lambda self,mode: None), self.assertRaisesRegex(c.Refused,'temporary snapshot mode'):
                    c.stage(src,failed,env)
            finally:os.umask(mask)
        self.assertEqual(digest(src),before);self.assertEqual(index.read_bytes(),index_before)
    def test_unchanged_sources_and_outside_mutation(self):
        inp=Path(os.environ['FASTLY_COMBINED_ENGINE']).resolve();self.assertEqual(c.invoke(inp,None,None,True)['host_traces'],'not_run')
        def git(path,*args):return subprocess.check_output(['git','-C',str(path),*args],stderr=subprocess.DEVNULL)
        gd=git(inp,'rev-parse','--path-format=absolute','--git-path','objects').decode().strip()
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'fixture';p.mkdir();git(p,'init','-q');(p/'.git/objects/info/alternates').write_text(gd+'\n');git(p,'read-tree',c.TREE);git(p,'checkout-index','-a','-u')
            index=p/'.git/index';start=index.read_bytes();self.assertEqual(c.invoke(p,None,None,True)['manifest_sha256'],c.MANIFEST);self.assertEqual(index.read_bytes(),start)
            f=p/'README.md';data=f.read_bytes();f.write_bytes(bytes([data[0]^1])+data[1:]);git(p,'update-index','--assume-unchanged','README.md')
            with self.assertRaisesRegex(c.Refused,'tracked input differs'):c.invoke(p,None,None,True)
            f.write_bytes(data);extra=p/'untracked-fixture.py';extra.write_text('# synthetic')
            with self.assertRaisesRegex(c.Refused,'untracked'):c.invoke(p,None,None,True)
    @unittest.skipUnless(os.environ.get('FASTLY_COMBINED_RUSTC') and os.environ.get('FASTLY_CUDARC_CORE'),'needs installed compiler and pinned local driver source')
    def test_original_failures_and_disjoint_combined_positive_traces(self):
        row=c.invoke(Path(os.environ['FASTLY_COMBINED_ENGINE']),Path(os.environ['FASTLY_COMBINED_RUSTC']),Path(os.environ['FASTLY_CUDARC_CORE']));self.assertEqual(row['tree'],c.TREE)
        for tag in ('moe','argmax'):
            self.assertEqual(row['host_traces'][tag]['standalone'],'expected_pin_rejection');self.assertEqual(row['host_traces'][tag]['integrated'],'passed')

if __name__=='__main__':unittest.main()
