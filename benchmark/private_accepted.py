"""Private FAR1 accepted-ID witness; separate from plateau.py. Python stdlib only.

This module never launches a process, writes to disk, or publishes token IDs. The
caller owns the subprocess and must supply a live OS endpoint-owner lookup. Only
connect to the exact native loopback socket. Public comparison is counts + equality;
it is NOT a speed, GPU, residency or model-quality verdict.
"""
import contextlib
import hashlib
import hmac
import http.client
import io
import math
import re
import secrets
import socket
import struct
import subprocess
import threading
import time

import bench

_HEADER = struct.Struct("<4s32s32sIHHQI")
_ITEM = struct.Struct("<IQ")
_CAP = 4096
_ID = re.compile(r"chatcmpl-(0|[1-9][0-9]{0,19})\Z")
class Rejected(ValueError):
    pass

def _check(cond):
    if not cond:
        raise Rejected("private receipt rejected")

def _left(end):
    left = end - time.monotonic()
    _check(left > 0)
    return left

def _deadline(timeout):
    _check(type(timeout) in (float,int) and math.isfinite(timeout) and 0 < timeout <= 21600)
    return time.monotonic() + timeout

def _recv(s, n, end):
    out = bytearray(n)
    v = memoryview(out)
    while v:
        s.settimeout(_left(end))
        got = s.recv_into(v)
        _check(got > 0)
        v = v[got:]
    return out

class _DeadlineBody(io.RawIOBase):
    def __init__(self, sock, end):
        self.sock, self.end = sock, end
        self.left = 32 * 1024 * 1024  # total header + SSE including comments, not only individual lines
    def readable(self):
        return True
    def readinto(self, buf):
        self.sock.settimeout(_left(self.end))
        n = self.sock.recv_into(buf)
        self.left -= n
        _check(self.left >= 0)
        return n

class _NativeHead(io.BufferedReader):
    # HTTPResponse.version maps all HTTP/1.x except 1.0 to 11; inspect the original status bytes first.
    def __init__(self, source):
        super().__init__(source)
        self._first = True
        self._head = True
        self._bytes = 0
    def readline(self, size=-1):
        if not self._head:
            return super().readline(size)
        limit = 8193 if size < 0 else min(size,8193)
        line = super().readline(limit)
        self._bytes += len(line)
        _check(len(line)<=8192 and self._bytes<=32768 and line.endswith(b"\r\n"))
        if self._first:
            self._first = False
            _check(line==b"HTTP/1.1 200 OK\r\n")
        elif line==b"\r\n":
            self._head = False
        else:
            # No obs-fold, malformed header names or control characters that the liberal email parser could discard.
            name,sep,value=line[:-2].partition(b":")
            _check(bool(sep) and re.fullmatch(rb"[A-Za-z0-9-]+",name) is not None and
                   bool(value) and all(32<=byte<=126 for byte in value))
        return line

def _native_envelope(resp):
    _check(resp.status==200 and resp.version==11)
    fields={}
    for key,value in resp.getheaders():
        key=key.lower()
        _check(key not in fields)
        # Unlike header names/tokens below, HTTP method names are case-sensitive.
        fields[key]=value.strip() if key=="access-control-allow-methods" else value.strip().lower()
    required={"content-type":"text/event-stream","cache-control":"no-cache","connection":"close"}
    # The unqueued native writer appends only cors(w); no Origin is allowed for private Capture::new.
    # An explicitly enabled "*" can still generate the full CORS group for this CLI benchmark.
    wildcard={"access-control-allow-origin":"*","access-control-allow-methods":"GET, POST, OPTIONS",
              "access-control-allow-headers":"authorization, content-type, x-api-key",
              "access-control-max-age":"600","vary":"origin"}
    _check(fields==required or fields=={**required,**wildcard})
    # This profile rejects Content-Length, TE, trailer, upgrades, encodings and arbitrary extra framing.
    # The private path still reads after [DONE] for real close-delimited EOF.

class _HttpSource:
    def __init__(self, sock, end):
        self.sock, self.end = sock, end
    def makefile(self, mode):
        _check(mode == "rb")
        return _NativeHead(_DeadlineBody(self.sock, self.end))

class _Sample:
    __slots__ = ("_cohort", "_tag", "_digest", "_n")
    def __init__(self, cohort, tag, digest, n):
        self._cohort, self._tag, self._digest, self._n = cohort, tag, digest, n
    def __reduce__(self):
        raise TypeError("receipt is private")

class Cohort:
    def __init__(self):
        self._key = secrets.token_bytes(32)
    def compare(self, a, b):
        _check(isinstance(a, _Sample) and isinstance(b, _Sample) and
               a._cohort is self and b._cohort is self and a._tag != b._tag)
        return {"accepted_tokens_a": a._n, "accepted_tokens_b": b._n,
                "accepted_order_equal": a._n == b._n and hmac.compare_digest(a._digest, b._digest)}
    def __reduce__(self):
        raise TypeError("cohort is private")

class Session:
    """One owned process; caller starts/stops it. No reader thread and one exchange at a time."""
    def __init__(self, cohort):
        _check(isinstance(cohort, Cohort))
        self._cohort, self._proc = cohort, None
        self._tried, self._last_seq, self._gave_env = 0, -1, False
        self._active = threading.Lock()
        self._used = set()
        self._session = secrets.token_hex(16).encode("ascii")
        self._receiver = secrets.token_hex(16).encode("ascii")
        _check(self._receiver != self._session)
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            self._listener.bind(("127.0.0.1", 0))
            self._listener.listen(1)
        except BaseException:
            self.close()
            raise
    def __reduce__(self):
        raise TypeError("session is private")
    def __enter__(self):
        _check(self._listener is not None)
        return self
    def __exit__(self, *_):
        self.close()
    def close(self):
        if self._listener is not None:
            self._listener.close()
            self._listener = None
    def child_env(self):
        """Pass only to a newly launched owned child, never a CLI argument or user log."""
        _check(self._listener is not None and not self._gave_env and self._proc is None)
        self._gave_env = True
        return {"FASTLY_ACCEPT_SESSION": self._session.decode("ascii"),
                "FASTLY_ACCEPT_RECEIVER": self._receiver.decode("ascii"),
                "FASTLY_ACCEPT_PORT": str(self._listener.getsockname()[1])}
    def bind(self, proc):
        _check(self._listener is not None and self._gave_env and self._proc is None and
               isinstance(proc, subprocess.Popen) and proc.poll() is None)
        self._proc = proc
    @contextlib.contextmanager
    def _exclusive(self):
        _check(self._active.acquire(blocking=False))
        try:
            _check(self._listener is not None and self._proc is not None and self._proc.poll() is None)
            yield
        except BaseException as e:
            self.close()
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            raise Rejected("private receipt or HTTP validation failed; no measurement") from None
        finally:
            self._active.release()

    def _peer_owner(self, sock, lookup, end):
        """lookup must return the owner of the PEER's exact established row, not of a listening port."""
        local, peer = sock.getsockname(), sock.getpeername()
        _check(self._listener is not None and local[0] == peer[0] == "127.0.0.1" and self._proc.poll() is None)
        _left(end)
        pid = lookup(local, peer)
        _left(end)
        _check(type(pid) is int and self._listener is not None and pid == self._proc.pid and self._proc.poll() is None)
        return pid

    def observe(self, port, payload, owner_pid, *, timeout=60, api_key=""):
        """Both HTTP and reverse receipt require the same explicit, time-bounded peer-owner lookup."""
        with self._exclusive():
            end = _deadline(timeout)
            sample, _ = self._exchange(port, payload, None, owner_pid, end, api_key, None)
            return sample

    def observe_pair02(self, port, request_bytes, expected_ledger, owner_pid, *, timeout=120, api_key=""):
        """One fresh bound Session, two requests. Result is an observation, NOT a committed native verdict.

        The trusted caller supplies the ORIGINAL request bytes and the canonical expected answer without
        a trailing newline. This module cannot establish provenance of those inputs or prove owned stop.
        """
        with self._exclusive():
            try:
                end = _deadline(timeout)
                _check(self._tried == 0 and self._last_seq == -1)
                _check(type(request_bytes) is bytes and 0 < len(request_bytes) <= bench.MAX_BODY)
                payload = bench.safe_json(request_bytes, unique=True)
                _check(type(payload) is dict and type(payload.get("max_tokens")) is int and
                       768 <= payload["max_tokens"] <= _CAP)
                _check(type(expected_ledger) is bytes and 0 < len(expected_ledger) <= 1048576)
                expected_ledger.decode("utf-8")
                # This fixed synthetic canary is public; the 48 actual rows must come from the trusted owner.
                _check(expected_ledger.startswith(b"61482\n") and expected_ledger.count(b"\n") == 48 and
                       not expected_ledger.endswith(b"\n") and b"\n\n" not in expected_ledger and
                       b"\r" not in expected_ledger)
                # Same immutable input, callback and bound owner. One private sample from *that same*
                # HTTP exchange per row. Both ordinary observes and concurrent pair attempts are excluded.
                a, lf_a = self._exchange(port, payload, request_bytes, owner_pid, end, api_key, (expected_ledger, 0))
                b, lf_b = self._exchange(port, payload, request_bytes, owner_pid, end, api_key, (expected_ledger, 24630))
                _check(lf_a == lf_b and self._proc.poll() is None)
                pair = self._cohort.compare(a, b)
                _check(pair["accepted_order_equal"])
                _left(end)
                return {**pair, "scope":"pair02_observation_only", "expected_visible_bytes_match":True,
                        "native_stop_verified":False, "input_provenance_verified":False}
            finally:
                # Single-use even on failures. The *external owner* is responsible for stopping its process.
                self.close()

    def _exchange(self, port, payload, body, owner_pid, end, api_key, profile):
        _check(type(port) is int and 0 < port <= 65535)
        self._tried += 1
        _check(self._tried <= 256 and callable(owner_pid))
        _check(isinstance(payload,dict) and type(payload.get("max_tokens")) is int and
               1 <= payload["max_tokens"] <= _CAP and payload.get("stream") is True and
               isinstance(payload.get("model"),str) and bool(payload["model"]))
        _check(isinstance(api_key,str) and len(api_key) <= 4096 and
               all(33 <= ord(c) <= 126 for c in api_key))
        if body is None:
            body = bench.canonical(payload)
        _check(type(body) is bytes and 0 < len(body) <= bench.MAX_BODY)
        trial = secrets.token_hex(16).encode("ascii")
        _check(trial not in self._used)
        self._used.add(trial)
        start = time.monotonic()
        timeout = _left(end)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        with contextlib.closing(conn):
            conn.connect()
            peer, local = conn.sock.getpeername(), conn.sock.getsockname()
            _check(peer == ("127.0.0.1", port) and local[0] == "127.0.0.1")
            pid = self._peer_owner(conn.sock, owner_pid, end)
            conn.sock.settimeout(_left(end))
            hdr = {"Content-Type":"application/json","Accept":"text/event-stream","Connection":"close",
                   "X-Fastly-Accept-Nonce":trial.decode("ascii")}
            if api_key:
                hdr["Authorization"] = "Bearer " + api_key
            conn.request("POST","/v1/chat/completions",body=body,headers=hdr)
            with http.client.HTTPResponse(_HttpSource(conn.sock, end)) as resp:
                resp.begin()
                _native_envelope(resp)
                metric, visible = bench.parse_stream(resp,payload["model"],payload["max_tokens"],
                                               start,time.monotonic,timeout,strict_receipt=True)
        final_lf = None
        if profile is not None:
            ledger, cache = profile
            _check(metric["finish"] == "stop" and metric["reasoning_chars_not_tokens"] == 0 and
                   (metric["prompt_tokens"], metric["cached_tokens"], metric["completion_tokens"]) ==
                   (24635, cache, 467))
            text = visible.encode("utf-8")
            final_lf = text.endswith(b"\n")
            _check(hmac.compare_digest(text[:-1] if final_lf else text, ledger))
        # Never pass the decoded reply, its digest or the detailed timing record to the pair caller.
        del visible
        match = _ID.fullmatch(metric["request_id"])
        _check(match and len(match[1]) <= 20)
        request_id = int(match[1])
        _check(self._last_seq < request_id <= 2**64 - 1 and self._proc.poll() is None)
        n = metric["completion_tokens"]
        # Separate total deadline; bind before revealing receiver secret; process, both ports, stream ID and count.
        end = min(end, time.monotonic() + 8.0)
        self._listener.settimeout(_left(end))
        other, address = self._listener.accept()
        with other:
            _check(other.getsockname() == self._listener.getsockname() and other.getpeername() == address)
            _check(self._peer_owner(other, owner_pid, end) == pid)
            actual = bytes(_recv(other, _HEADER.size, end))
            expected = _HEADER.pack(b"FAR1", self._session, trial, pid, port, local[1], request_id, n)
            _check(hmac.compare_digest(actual, expected) and self._listener is not None and
                   self._proc.poll() is None)
            other.settimeout(_left(end))
            other.sendall(b"FAA1" + self._receiver + trial)
            buf = _recv(other, n * _ITEM.size, end)
            other.settimeout(_left(end))
            _check(other.recv(1) == b"")
        _check(self._proc.poll() is None)
        prev = -1
        limit = math.ceil(metric["server_decode_ms"] * 1_000_000) + 1
        tag = hmac.new(self._cohort._key, b"Fastly.accepted.IDs.u32le.v1\0", hashlib.sha256)
        try:
            for t, ns in _ITEM.iter_unpack(buf):
                _check(prev <= ns <= limit)
                prev = ns
                tag.update(struct.pack("<I", t))
        finally:
            buf[:] = b"\0" * len(buf)
        self._last_seq = request_id
        _left(end)
        return _Sample(self._cohort, (self._session,trial), tag.digest(), n), final_lf
