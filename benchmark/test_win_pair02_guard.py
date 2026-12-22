"""Synthetic-only Windows ABI/ownership/lifecycle examples: no real processes, sockets or OS controls."""
import ctypes
import os
import pickle
import struct
import subprocess
import unittest
from unittest import mock

import win_pair02_guard as w

LOOP=("127.0.0.1",19999)
RECV=("127.0.0.1",29999)
CLIENT=("127.0.0.1",39999)
CALLBACK=("127.0.0.1",49999)

def pword(p):
    return int.from_bytes(p.to_bytes(2,"big"),"little") | 0x56780000

def row(local=LOOP,remote=CLIENT,*,pid=811,state=5,addr=w._LOOP):
    return w._ROW.pack(state,addr,pword(local[1]),w._LOOP,pword(remote[1]),pid)

def raw(*rows):
    return struct.pack("<I",len(rows))+b"".join(rows)

class TableCall:
    def __init__(self,data,mode="ok"):
        self.data=data;self.mode=mode;self.calls=0
    def __call__(self,ptr,p_size,order,af,klass,reserved):
        assert (order,af,klass,reserved)==(0,2,4,0)
        self.calls+=1;s=ctypes.cast(p_size,ctypes.POINTER(w._U32))
        if ptr is None:
            s[0]=4 if self.mode in ("grow","loop") else len(self.data)
            if self.mode=="big":s[0]=w._MAX_TABLE+1
            return 5 if self.mode=="refuse" else 122
        if self.mode=="loop" or (self.mode=="grow" and self.calls==2):
            s[0]=len(self.data) if self.mode=="grow" else s[0]+4
            return 122
        if self.mode=="same":
            return 122
        if self.mode=="over":
            s[0]+=1;return 0
        if self.mode=="bounds":s[0]=3;return 0
        if self.mode=="unavailable":return 5
        assert s[0]>=len(self.data)
        ctypes.memmove(ptr,self.data,len(self.data));s[0]=len(self.data)
        return 0

class AbiTests(unittest.TestCase):
    def test_exact_native_mib_v4_endpoint_both_directions(self):
        for local,peer in ((CLIENT,LOOP),(RECV,CALLBACK)):
            client=row(local,peer,pid=44)
            correct=row(peer,local)
            got=w._unique_peer(raw(client,correct,row(peer,local,state=2),row(peer,local,addr=0)),local,peer)
            self.assertEqual(got,811)
            for data in (raw(client),raw(row(peer,local,state=2)),raw(correct,correct),raw(correct,row(peer,local,pid=44)),
                         raw(row(peer,local,pid=0)),raw(row(peer,local,addr=0)),raw(correct)[:-1],
                         struct.pack("<I",2)+correct,b"x",b"x"*(w._MAX_TABLE+1)):
                with self.subTest(),self.assertRaises(w.Refused):w._unique_peer(data,local,peer)
        for endpoint in (("::1",12),("127.0.0.2",12),("127.0.0.1",True),("127.0.0.1",65536),CLIENT):
            with self.assertRaises(w.Refused):w._unique_peer(raw(row()),CLIENT,endpoint)

    def test_bounded_table_query_growth_size_error_and_absolute_deadline(self):
        for mode,expected in (("ok",2),("grow",3)):
            call=TableCall(raw(row()),mode)
            self.assertEqual(w._query_owner(call,CLIENT,LOOP,lambda:0,1),811);self.assertEqual(call.calls,expected)
        for mode in ("big","loop","same","refuse","unavailable","bounds","over"):
            call=TableCall(raw(row()),mode)
            with self.assertRaises(w.Refused):w._query_owner(call,CLIENT,LOOP,lambda:0,1)
            self.assertLessEqual(call.calls,4)
        ticks=iter([0.,0.,2.])
        with self.assertRaises(w.Refused):w._query_owner(TableCall(raw(row())),CLIENT,LOOP,lambda:next(ticks),1.)

    def test_real_retain_boundary_requests_query_sync_only_and_samples_os_handle(self):
        api=object.__new__(w._Windows)
        process=object.__new__(subprocess.Popen);process._child_created=False
        process._handle=800; process.poll=lambda:None
        api.current=lambda:12
        def duplicate(*args):
            source,h,target,ptr,rights,inherit,options=args
            self.assertEqual((source,h,target,rights,inherit,options),(12,800,12,0x101000,0,0))
            ctypes.cast(ptr,ctypes.POINTER(w._HANDLE))[0]=801;return 1
        api.dup=duplicate;self.assertEqual(api.retain(process),801)
        states=[258,0,0,0]   # race observed while sampling, then one coherent exited snapshot
        api.pid=lambda h:811 if h==801 else 0
        api.wait=lambda h,ms:states.pop(0)
        def times(h,*pointers):
            self.assertEqual(h,801)
            for i,n in enumerate((20,31,9,10)):
                ctypes.cast(pointers[i],ctypes.POINTER(w._FT)).contents.high=1
                ctypes.cast(pointers[i],ctypes.POINTER(w._FT)).contents.low=n
            return 1
        api.times=times
        self.assertEqual(api.snapshot(801),(811,2**32+20,2**32+31))
        states.extend((258,258));self.assertEqual(api.snapshot(801),(811,2**32+20,None))
        states.extend((0xffffffff,))
        with self.assertRaises(w.Refused):api.snapshot(801)

    @unittest.skipIf(os.name=="nt","refusal check is only for non-Windows")
    def test_platform_refusal_creates_nothing(self):
        with self.assertRaises(w.Refused):
            with w.windows_pair02_guard(None): self.fail("unexpected native guard")

class Clock:
    def __init__(self):self.now=0.
    def __call__(self):return self.now

class Process:
    def __init__(self):self.pid=811;self.stdout=object();self.stderr=object();self.exited=False
    def poll(self):return 0 if self.exited else None

class Backend:
    def __init__(self,p,clock,mode):
        self.p=p;self.clock=clock;self.mode=mode;self.h=object();self.birth=16;self.exit=None;self.calls=0;self.releases=0
    def retain(self,p):assert p is self.p;return self.h
    def release(self,h):assert h is self.h;self.releases+=1
    def snapshot(self,h):assert h is self.h;return self.p.pid,self.birth,self.exit
    def owner(self,local,peer,clock,end):
        self.calls+=1
        if self.mode=="owner-wrong" and self.calls==2: return self.p.pid+1
        if self.mode=="owner-boolean":return True
        if self.mode=="birth-reuse" and self.calls==2:self.birth+=1
        if self.mode=="exit-lookup":self.exit=20;self.p.exited=True
        if self.mode=="lookup-over":self.clock.now=end
        return w._query_owner(TableCall(raw(row(peer,local,pid=self.p.pid))),local,peer,clock,end)

class Driver:
    def __init__(self,b,mode):
        self.b=b;self.mode=mode;self.group_lease=object();self.handle_lease=object();self.called=0
    def filetime(self):return 80
    def owned_stop(self,h,ticket,end,before_issue):
        before_issue()
        self.called+=1;route="held_marker" if self.mode in ("held","no-marker") else "owned_break"
        authority=self.handle_lease if route=="held_marker" else self.group_lease
        if self.mode=="foreign-mark":ticket=object()
        if self.mode=="wrong-handle":h=object()
        if self.mode=="no-marker":authority=None
        if self.mode=="no-group":authority=self.handle_lease
        if self.mode=="spontaneous":route="spontaneous"
        return w._StopMark(ticket,h,authority,route,80)
    def await_owned_exit(self,h,end):
        assert h is self.b.h
        if self.mode!="still-live":self.b.exit=80 if self.mode=="tie" else 81;self.b.p.exited=True
        if self.mode=="old-exit":self.b.exit=76
        if self.mode=="wrong-birth":self.b.birth+=2
        if self.mode=="exit-deadline":self.b.clock.now=end
    def both_pipe_ends(self,h,ticket,readers,end):
        assert h is self.b.h
        a,b=readers
        if self.mode=="foreign-ticket":ticket=object()
        if self.mode=="changed-reader":b=object()
        if self.mode=="late-eof":self.b.clock.now=end
        x=w._PipeEnd(ticket,a,True,0,0)
        y=w._PipeEnd(ticket,b,self.mode!="retained-writer",int(self.mode=="pending"),int(self.mode=="late-warning"))
        return (y,x) if self.mode=="swap" else (x,) if self.mode=="missing" else (x,y)

class SessListener:
    def getsockname(self):return RECV

def fake_observe(s,port,body,ledger,resolve,*,timeout,api_key):
    # A seam for the already-tested R2 parser, not a simulator of native output.
    assert type(s) is w.Session and port==LOOP[1] and body==b"synthetic request" and ledger==b"synthetic expected"
    endpoints=[(CLIENT,LOOP),(RECV,CALLBACK)]*2
    if s.fmode=="wrong-order":endpoints.reverse()
    if s.fmode=="skip-one":endpoints.pop()
    for local,peer in endpoints:resolve(local,peer)
    s._tried=2;s._listener=None
    return {**w._EXPECTED,"accepted_order_equal":not (s.fmode=="bad-aggregate")}

def fresh(mode="ok",with_driver=True):
    p=Process();clock=Clock();b=Backend(p,clock,mode);d=Driver(b,mode) if with_driver else None
    g=w._Guard(p,b,5.0,clock,fixture_driver=d)
    s=object.__new__(w.Session);s._proc=p;s._tried=0;s._listener=SessListener();s.fmode=mode
    return g,s,b,d

class GuardTests(unittest.TestCase):
    @mock.patch.object(w.Session,"observe_pair02",new=fake_observe)
    def test_contract_positives_single_use_and_no_native_claim(self):
        for mode in ("ok","held"):
            g,s,b,d=fresh(mode)
            with self.assertRaises(w.Refused):g.finalize()
            self.assertIsNone(g.observe(s,LOOP[1],b"synthetic request",b"synthetic expected"))
            self.assertEqual(b.calls,4)
            r=g.finalize();self.assertEqual(d.called,1)
            self.assertEqual(r,{"scope":"synthetic_stop_contract_only","accepted_tokens_a":467,
                "accepted_tokens_b":467,"accepted_order_equal":True,"native_stop_verified":False,
                "input_provenance_verified":False})
            with self.assertRaises(w.Refused):g.finalize()
            with self.assertRaises(w.Refused):g.observe(s,LOOP[1],b"x",b"y")
            with self.assertRaises(TypeError):pickle.dumps(g)
            g.close();g.close();self.assertEqual(b.releases,1)

    @mock.patch.object(w.Session,"observe_pair02",new=fake_observe)
    def test_observation_scope_ownership_and_clock_failures(self):
        for mode in ("owner-wrong","owner-boolean","birth-reuse","exit-lookup","lookup-over","wrong-order",
                     "skip-one","bad-aggregate","wrong-session","already-used","receiver-collision"):
            g,s,b,d=fresh(mode)
            if mode=="wrong-session":s._proc=Process()
            if mode=="already-used":s._tried=1
            port=RECV[1] if mode=="receiver-collision" else LOOP[1]
            with self.subTest(mode=mode),self.assertRaises(w.Refused):
                g.observe(s,port,b"synthetic request",b"synthetic expected")
            with self.assertRaises(w.Refused):g.finalize()
            self.assertEqual(d.called,0);g.close()

    @mock.patch.object(w.Session,"observe_pair02",new=fake_observe)
    def test_pending_close_cannot_release_an_in_use_handle_or_allow_interleaved_stop(self):
        g,s,b,d=fresh()
        actual=b.owner
        def close_during_read(*args):
            with self.assertRaises(w.Refused):g.finalize()
            g.close()
            self.assertIsNotNone(g._h);self.assertEqual(b.releases,0)
            return actual(*args)
        b.owner=close_during_read
        with self.assertRaises(w.Refused):g.observe(s,LOOP[1],b"synthetic request",b"synthetic expected")
        self.assertIsNone(g._h);self.assertEqual(b.releases,1);self.assertEqual(d.called,0)
        g.close();self.assertEqual(b.releases,1)

    @mock.patch.object(w.Session,"observe_pair02",new=fake_observe)
    def test_stop_never_happens_on_before_exit_foreign_output_or_unavailable_driver(self):
        for mode in ("absent","before-stop","foreign-mark","wrong-handle","no-marker","no-group","spontaneous",
                     "tie","old-exit","wrong-birth","exit-deadline","still-live","foreign-ticket","changed-reader",
                     "late-eof","retained-writer","pending","late-warning","swap","missing","reader-replaced","no-second-reader","empty-authority"):
            g,s,b,d=fresh(mode,with_driver=mode!="absent")
            if mode=="no-second-reader":b.p.stderr=None
            if mode=="empty-authority":d.group_lease=None
            g.observe(s,LOOP[1],b"synthetic request",b"synthetic expected")
            if mode=="before-stop":b.exit=71;b.p.exited=True
            if mode=="reader-replaced":b.p.stdout=object()
            with self.subTest(mode=mode),self.assertRaises(w.Refused):g.finalize()
            with self.assertRaises(w.Refused):g.finalize()
            if d and mode in ("before-stop","reader-replaced","no-second-reader"):self.assertEqual(d.called,0)
            g.close()


class DeadlineAndIssueTests(unittest.TestCase):
    def test_acquire_or_initial_read_finishing_late_discards_the_retained_handle(self):
        for fault in ("retain","snapshot","poll"):
            with self.subTest(fault=fault):
                p=Process();c=Clock();b=Backend(p,c,"ok");trace=[]
                def late(name,fn):
                    def check(*a):
                        trace.append(name);result=fn(*a)
                        if name==fault:c.now=5.
                        return result
                    return check
                b.retain=late("retain",b.retain);b.snapshot=late("snapshot",b.snapshot);p.poll=late("poll",p.poll)
                with self.assertRaises(w.Refused):w._Guard(p,b,5,c)
                chain=["retain","snapshot","poll"]
                self.assertEqual(trace,chain[:chain.index(fault)+1])
                self.assertEqual(b.releases,1)

    def test_deadline_and_close_during_final_or_lookup_snapshot_do_not_authorize_next_step(self):
        # A global first sample, then before/after each of four lookups, then final commit sample.
        for idx in (2,3,8,9,10):
            for fault in ("deadline","close"):
                with self.subTest(snapshot=idx,fault=fault):
                    g,s,b,d=fresh();seen=[];snap=0;original=b.snapshot
                    def sampled(h):
                        nonlocal snap
                        value=original(h);snap+=1
                        if snap==idx:
                            if fault=="deadline":b.clock.now=(5. if idx==10 else 1.)+.001
                            else:g.close()
                        return value
                    def trace(session,port,raw,ledger,resolve,**kw):
                        for pair in ((CLIENT,LOOP),(RECV,CALLBACK))*2:
                            resolve(*pair);seen.append(1)
                        session._tried=2;session._listener=None
                        return dict(w._EXPECTED)
                    b.snapshot=sampled
                    with mock.patch.object(w.Session,"observe_pair02",new=trace), self.assertRaises(w.Refused):
                        g.observe(s,LOOP[1],b"fixture",b"fixture")
                    self.assertEqual(len(seen),{2:0,3:0,8:3,9:3,10:4}[idx])
                    self.assertEqual(b.calls,{2:0,3:1,8:3,9:4,10:4}[idx])
                    self.assertEqual(d.called,0)
                    g.close();self.assertEqual(b.releases,1)

    @mock.patch.object(w.Session,"observe_pair02",new=fake_observe)
    def test_late_or_closing_driver_boundary_never_enters_next_fake_step(self):
        chain=("time-before","issue","time-after","await","exit-snapshot","eof")
        for fault in chain:
            for closing in (False,True):
                with self.subTest(fault=fault,closing=closing):
                    g,s,b,d=fresh()
                    g.observe(s,LOOP[1],b"synthetic request",b"synthetic expected");seen=[];n=0
                    def touch(name):
                        seen.append(name)
                        if fault==name:
                            if closing:g.close()
                            else:b.clock.now=5.
                    def filetime():
                        nonlocal n
                        n+=1;touch("time-before" if n==1 else "time-after");return 80
                    def after(name,fn):
                        def check(*a):
                            out=fn(*a);touch(name);return out
                        return check
                    original=b.snapshot
                    def snap(h):
                        out=original(h)
                        if out[2] is not None:touch("exit-snapshot")
                        return out
                    d.filetime=filetime;d.owned_stop=after("issue",d.owned_stop)
                    d.await_owned_exit=after("await",d.await_owned_exit)
                    d.both_pipe_ends=after("eof",d.both_pipe_ends)
                    b.snapshot=snap
                    with self.assertRaises(w.Refused):g.finalize()
                    self.assertEqual(seen,list(chain[:chain.index(fault)+1]))
                    self.assertEqual(d.called,int(fault!="time-before"))
                    g.close();self.assertEqual(b.releases,1)

    @mock.patch.object(w.Session,"observe_pair02",new=fake_observe)
    def test_stop_issue_window_and_one_shot_gate_never_promote_uncertainty(self):
        # before, driver post-issue bound, guard post-return bound, exit FILETIME.
        for name,pre,issued,post,exit_at,ok in (
                ("positive",80,90,93,94,True),("coarse-valid",80,80,80,81,True),
                ("pre-issue-exit",80,90,93,85,False),("same-as-issue",80,90,93,90,False),
                ("inside-window",80,90,93,92,False),("same-as-post",80,90,93,93,False),
                ("clock-regressed",90,85,93,94,False),("outside-post-window",80,94,93,99,False),
                ("boolean-issue",80,True,93,94,False),("missing-issue",80,None,93,94,False),
                ("skip",80,90,93,94,False),("twice",80,90,93,94,False),
                ("already-exited-at-issue",80,90,93,94,False),
                ("late-before-issue",80,90,93,94,False),("closed-before-issue",80,90,93,94,False)):
            with self.subTest(name=name):
                g,s,b,d=fresh()
                g.observe(s,LOOP[1],b"synthetic request",b"synthetic expected");samples=iter((pre,post))
                d.filetime=lambda:next(samples);callbacks=[];dispatched=[]
                def issue(h,ticket,end,before_issue):
                    callbacks.append(before_issue)
                    if name=="already-exited-at-issue":b.p.exited=True;b.exit=85
                    if name=="late-before-issue":b.clock.now=end
                    if name=="closed-before-issue":g.close()
                    if name!="skip":before_issue()
                    if name=="twice":before_issue()
                    dispatched.append(1);return w._StopMark(ticket,h,d.group_lease,"owned_break",issued)
                def wait(h,end):b.exit=exit_at;b.p.exited=True
                d.owned_stop=issue;d.await_owned_exit=wait
                if ok:
                    result=g.finalize();self.assertIs(result["native_stop_verified"],False)
                else:
                    with self.assertRaises(w.Refused):g.finalize()
                if name in ("twice","already-exited-at-issue","late-before-issue","closed-before-issue"):
                    self.assertEqual(dispatched,[])
                if callbacks:
                    with self.assertRaises(w.Refused):callbacks[0]()
                g.close();self.assertEqual(b.releases,1)

if __name__=="__main__":unittest.main()
