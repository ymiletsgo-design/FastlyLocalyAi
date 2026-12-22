"""Independent, read-only Windows observer for an explicitly owned Pair-02 process.

No process creation, termination, OS stop emitter, tracing, DLL downloads, filesystem logs
or extra HTTP requests. Native stop finalization is deliberately unavailable in this revision.
"""
import contextlib
import ctypes
from dataclasses import dataclass
import math
import os
import struct
import subprocess
import sys
import threading
import time

from private_accepted import Session

class Refused(ValueError):
    """The observation is unusable; exception text contains no private data."""

def _require(ok):
    if not ok:
        raise Refused("owned Pair-02 observation refused")

def _duration(value):
    _require(type(value) in (int,float) and math.isfinite(value) and 0 < value <= 21600)
    return value

def _left(clock, end):
    remaining = end - clock()
    _require(math.isfinite(remaining) and remaining > 0)
    return remaining

_U32 = ctypes.c_uint32
_HANDLE = ctypes.c_void_p
_BOOL = ctypes.c_int32
_P32 = ctypes.POINTER(_U32)
_AF_INET, _CONNECTIONS, _ESTAB, _MORE, _MAX_TABLE = 2, 4, 5, 122, 4<<20
_ROW = struct.Struct("<6I")
_LOOP = int.from_bytes(b"\x7f\0\0\1", "little")

class _FT(ctypes.Structure):
    _fields_ = [("low", _U32), ("high", _U32)]
    def number(self):
        return (int(self.high)<<32)|int(self.low)

def _endpoint(x):
    return type(x) is tuple and len(x)==2 and x[0]=="127.0.0.1" and type(x[1]) is int and 0<x[1]<65536

def _port(raw):
    # The low 16 bits are in network byte order; the upper half is not part of the port.
    return int.from_bytes((raw & 0xffff).to_bytes(2,"little"),"big")

def _unique_peer(raw, local, peer):
    """IPv4 OWNER_PID_CONNECTIONS buffer. Never return or log unrelated rows."""
    _require(_endpoint(local) and _endpoint(peer) and local!=peer and 4<=len(raw)<=_MAX_TABLE)
    count,=struct.unpack_from("<I",raw)
    _require(count <= (len(raw)-4)//_ROW.size)
    found=None
    for i in range(count):
        state,la,lp,ra,rp,pid = _ROW.unpack_from(raw,4+i*_ROW.size)
        if state==_ESTAB and la==ra==_LOOP and _port(lp)==peer[1] and _port(rp)==local[1]:
            _require(found is None and pid>0)
            found=pid
    _require(found is not None)
    return found

def _query_owner(call, local, peer, clock, end):
    # call is the documented GetExtendedTcpTable ABI. Size can grow across the two reads.
    size=_U32()
    _left(clock,end)
    rc=call(None,ctypes.byref(size),0,_AF_INET,_CONNECTIONS,0)
    _require(rc in (0,_MORE))
    for _ in range(3):
        _left(clock,end)
        capacity=int(size.value)
        _require(4<=capacity<=_MAX_TABLE)
        buf=(ctypes.c_ubyte*capacity)()
        rc=call(buf,ctypes.byref(size),0,_AF_INET,_CONNECTIONS,0)
        _left(clock,end)
        if rc==_MORE:
            _require(size.value>capacity)
            continue
        _require(rc==0 and 4<=size.value<=capacity)
        found=_unique_peer(memoryview(buf).cast("B")[:size.value],local,peer)
        _left(clock,end)
        return found
    raise Refused("owned endpoint snapshot unavailable")

class _Windows:
    """Only these read-only system APIs are bound; PIDs are never reopened as process handles."""
    def __init__(self):
        _require(os.name=="nt" and sys.implementation.name=="cpython" and sys.byteorder=="little")
        kernel=ctypes.WinDLL("kernel32.dll",use_last_error=True,winmode=0x800)
        ip=ctypes.WinDLL("iphlpapi.dll",use_last_error=True,winmode=0x800)
        def fn(dll,name,restype,*args):
            f=getattr(dll,name);f.restype=restype;f.argtypes=list(args);return f
        self.current=fn(kernel,"GetCurrentProcess",_HANDLE)
        self.dup=fn(kernel,"DuplicateHandle",_BOOL,_HANDLE,_HANDLE,_HANDLE,ctypes.POINTER(_HANDLE),_U32,_BOOL,_U32)
        self.close_handle=fn(kernel,"CloseHandle",_BOOL,_HANDLE)
        self.pid=fn(kernel,"GetProcessId",_U32,_HANDLE)
        self.wait=fn(kernel,"WaitForSingleObject",_U32,_HANDLE,_U32)
        ptr=ctypes.POINTER(_FT)
        self.times=fn(kernel,"GetProcessTimes",_BOOL,_HANDLE,ptr,ptr,ptr,ptr)
        self.table=fn(ip,"GetExtendedTcpTable",_U32,_HANDLE,_P32,_BOOL,_U32,ctypes.c_int32,_U32)
    def retain(self,proc):
        _require(isinstance(proc,subprocess.Popen) and proc.poll() is None)
        original=int(proc._handle)  # CPython Windows Popen's initially owned process handle.
        duplicate=_HANDLE()
        me=self.current()
        # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION. No terminate/write/inherit rights.
        _require(original not in (0,-1,ctypes.c_void_p(-1).value) and self.dup(me,original,me,ctypes.byref(duplicate),0x101000,0,0))
        return duplicate.value
    def release(self,h):
        _require(bool(self.close_handle(h)))
    def snapshot(self,h):
        pid=int(self.pid(h));_require(pid>0)
        for _ in range(2):
            first=self.wait(h,0);_require(first in (0,258))
            created,exited,kernel,user=(_FT() for _ in range(4))
            _require(self.times(h,*(ctypes.byref(x) for x in (created,exited,kernel,user))))
            last=self.wait(h,0);_require(last in (0,258))
            if first==last:
                birth=created.number();exit_at=exited.number() if last==0 else None
                _require(birth>0 and (exit_at is None or exit_at>=birth))
                return pid,birth,exit_at
        raise Refused("process changed state during observation")
    def owner(self,local,peer,clock,end):
        return _query_owner(self.table,local,peer,clock,end)

@dataclass(frozen=True, repr=False)
class _StopMark:
    # Fixture-only upper FILETIME bound sampled AFTER issue, not the pre-call timestamp.
    ticket:object; handle:object; authority:object; route:str; issued_by_filetime:int

@dataclass(frozen=True, repr=False)
class _PipeEnd:
    ticket:object; reader:object; actual_eof:bool; pending_bytes:int; late_warnings:int

_EXPECTED={"accepted_tokens_a":467,"accepted_tokens_b":467,"accepted_order_equal":True,
           "expected_visible_bytes_match":True,"scope":"pair02_observation_only",
           "native_stop_verified":False,"input_provenance_verified":False}

class _Guard:
    def __init__(self,proc,backend,timeout,clock,*,fixture_driver=None):
        self._op=threading.Lock();self._busy=False;self._closing=False
        self._p,self._b,self._clock=proc,backend,clock
        self._end=clock()+_duration(timeout)
        self._h=None;self._state="new";self._d=fixture_driver
        try:
            self._remaining()
            # Record the acquired handle before a late return can fail, so cleanup never loses it.
            self._h=backend.retain(proc)
            self._remaining()
            self._pid,self._birth,exit_at=self._checked(backend.snapshot,self._h)
            _require(type(self._pid) is int and 0<self._pid<2**32 and self._pid==proc.pid and
                     type(self._birth) is int and 0<self._birth<2**64 and exit_at is None and self._checked(proc.poll) is None)
            self._readers=(proc.stdout,proc.stderr)
            # Fake drivers are available only to cloud contract tests. Real Windows has no stop entry point.
            _require(fixture_driver is None or not isinstance(backend,_Windows))
        except BaseException:
            self.close()
            raise
    def __reduce__(self):
        raise TypeError("private process lease")
    def _detach(self):
        # Caller holds _op and no native operation can still use this handle.
        self._state="closed"
        h,self._h=self._h,None
        return h
    def close(self):
        with self._op:
            self._closing=True
            h=self._detach() if not self._busy else None
        if h is not None:self._b.release(h)
    @contextlib.contextmanager
    def _operation(self):
        with self._op:
            _require(not self._busy and not self._closing and self._h is not None)
            self._busy=True
        try:yield
        finally:
            with self._op:
                self._busy=False
                h=self._detach() if self._closing else None
            if h is not None:self._b.release(h)
    def _clock_open(self):
        now=self._clock()
        with self._op:_require(not self._closing)
        return now
    def _remaining(self,limit=None):
        return _left(self._clock_open,self._end if limit is None else min(self._end,limit))
    def _checked(self,call,*args,limit=None,**kwargs):
        # A synchronous OS or fixture call can return late or request close. Do not advance on its result.
        self._remaining(limit)
        result=call(*args,**kwargs)
        self._remaining(limit)
        return result
    def _live(self,limit=None):
        _require(self._h is not None and self._checked(self._p.poll,limit=limit) is None and
                 self._checked(self._b.snapshot,self._h,limit=limit)==(self._pid,self._birth,None))
    def _commit(self,state):
        self._remaining()
        with self._op:
            _require(not self._closing)
            self._state=state
    def observe(self,session,port,request_bytes,expected_ledger,*,api_key=""):
        """No externally supplied result or PID. Nothing is released before finalization."""
        with self._operation():
            return self._observe(session,port,request_bytes,expected_ledger,api_key)
    def _observe(self,session,port,request_bytes,expected_ledger,api_key):
        _require(self._state=="new")
        self._state="observing";probe_count=0
        try:
            self._live()
            _require(type(session) is Session and session._proc is self._p and session._listener is not None and
                     session._tried==0 and type(port) is int and 0<port<65536)
            receiver=self._checked(session._listener.getsockname)
            _require(_endpoint(receiver) and receiver[1]!=port)
            def resolve(local,peer):
                nonlocal probe_count
                # This same absolute limit covers both liveness samples and the TCP table.
                bound=min(self._end,self._clock_open()+1.0)
                self._live(bound)
                _require(self._state=="observing" and probe_count<4 and _endpoint(local) and _endpoint(peer)
                         and local!=peer and (local==receiver if probe_count%2 else peer==("127.0.0.1",port)))
                owner=self._checked(self._b.owner,local,peer,self._clock_open,bound,limit=bound)
                self._live(bound)
                _require(type(owner) is int and owner==self._pid)
                self._remaining(bound)
                probe_count+=1
                return owner
            observed=self._checked(Session.observe_pair02,session,port,request_bytes,expected_ledger,resolve,
                             timeout=self._remaining(),api_key=api_key)
            self._live()
            _require(probe_count==4 and session._tried==2 and session._listener is None and
                     observed==_EXPECTED and all(type(observed[k]) is type(v) for k,v in _EXPECTED.items()))
            self._commit("observed")
        except BaseException:
            self._state="failed"
            raise
    def finalize(self):
        """Refuses on Windows: no audited stop driver or trusted original pipe reader binding here."""
        with self._operation():
            return self._finalize()
    def _finalize(self):
        _require(self._state=="observed")
        self._state="stopping"
        try:
            d=self._d
            _require(d is not None and not isinstance(self._b,_Windows))
            out,err=self._readers
            _require(out is not None and err is not None and out is not err and
                     self._p.stdout is out and self._p.stderr is err)
            self._live();ticket=object()
            before=self._checked(d.filetime)
            _require(type(before) is int and self._birth<=before<2**64)
            # Fake dispatch has to recheck this specific live lease synchronously, once, at issue.
            issuer=threading.get_ident();opened=True;used=False;granted=False
            def before_issue():
                nonlocal used,granted
                _require(opened and not used and threading.get_ident()==issuer)
                used=True
                self._live()
                self._remaining()
                granted=True
            try:
                mark=self._checked(d.owned_stop,self._h,ticket,self._end,before_issue)
            finally:
                opened=False
            _require(granted and type(mark) is _StopMark and mark.ticket is ticket and
                     type(mark.handle) is type(self._h) and mark.handle==self._h and mark.authority is not None and
                     type(mark.issued_by_filetime) is int and before<=mark.issued_by_filetime<2**64 and
                     ((mark.route=="owned_break" and mark.authority is d.group_lease) or
                      (mark.route=="held_marker" and mark.authority is d.handle_lease)))
            # Conservative external upper bound after the driver's synchronous return. An exit inside
            # that uncertainty window is inconclusive, even if a real stop might have caused it.
            after=self._checked(d.filetime)
            _require(type(after) is int and mark.issued_by_filetime<=after<2**64)
            self._checked(d.await_owned_exit,self._h,self._end)
            pid,birth,exit_at=self._checked(self._b.snapshot,self._h)
            _require(type(pid) is int and type(birth) is int and pid==self._pid and birth==self._birth and
                     type(exit_at) is int and after<exit_at<2**64)
            endings=self._checked(d.both_pipe_ends,self._h,ticket,self._readers,self._end)
            _require(type(endings) is tuple and len(endings)==2)
            for x,reader in zip(endings,self._readers):
                _require(type(x) is _PipeEnd and x.reader is reader and x.ticket is ticket and x.actual_eof is True and
                         type(x.pending_bytes) is int and x.pending_bytes==0 and
                         type(x.late_warnings) is int and x.late_warnings==0)
            self._commit("finished")
            return {"scope":"synthetic_stop_contract_only","accepted_tokens_a":467,"accepted_tokens_b":467,
                    "accepted_order_equal":True,"native_stop_verified":False,"input_provenance_verified":False}
        except BaseException:
            self._state="failed"
            raise

@contextlib.contextmanager
def windows_pair02_guard(proc, *, timeout=120):
    """Observe only a caller-owned CPython Popen. No executable selection or native release path."""
    g=_Guard(proc,_Windows(),timeout,time.monotonic)
    try:yield g
    finally:g.close()
