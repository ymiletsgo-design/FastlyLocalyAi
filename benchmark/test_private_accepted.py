"""Synthetic loopback fixtures, never a native inference or on-device speed test."""
import contextlib
import io
import json
import os
from pathlib import Path
import pickle
import socket
import struct
import subprocess
import sys
import time
import unittest
from unittest import mock

import private_accepted as pa

_HDR = struct.Struct("<4s32s32sIHHQI")
_IDS = {"base": (0, 0x7fff_ffff, 0xffff_ffff), "reverse": (0xffff_ffff, 0x7fff_ffff, 0)}
class _InvalidPeer(Exception):
    pass

def _exact(s,n):
    data=b""
    while len(data)<n:
        part=s.recv(n-len(data))
        if not part: raise _InvalidPeer()
        data+=part
    return data

def fixture(mode):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0)); listener.listen(1)
        print(listener.getsockname()[1],flush=True)
        for index in range(1,5):
            http, client = listener.accept()
            with http:
                # The child has accepted this established connection before its caller sends body/auth.
                print(json.dumps([client[1],http.getsockname()[1]]),flush=True)
                with http.makefile("rb") as f:
                    if not f.readline(): continue
                    fields={}
                    while True:
                        row=f.readline(8192)
                        if row in (b"",b"\r\n"): break
                        key,val=row.split(b":",1);fields[key.lower()]=val.strip()
                    payload=json.loads(f.read(int(fields[b"content-length"])))
                trial=fields[b"x-fastly-accept-nonce"]
                order=payload.get("_order","base")
                ids=_IDS[order]
                seq=1 if mode=="repeat" else index
                name="chatcmpl-"+("0"+str(seq) if mode=="noncanon" else str(seq))
                def evt(delta, finish=None):
                    return {"id":name,"object":"chat.completion.chunk","model":payload["model"],"created":7,
                            "choices":[{"index":0,"delta":delta,"finish_reason":finish}]}
                role=evt({"role":"assistant","content":""})
                if mode=="missing-id": role.pop("id")
                final=evt({}, "length" if mode=="length" else "stop")
                final["usage"]={"prompt_tokens":12,"completion_tokens":len(ids),"total_tokens":12+len(ids),
                                "prompt_tokens_details":{"cached_tokens":0}}
                final["timings"]={"prompt_n":12,"cache_n":0,"predicted_n":len(ids),"predicted_ms":2,"prompt_ms":1}
                if mode=="early-usage": role["usage"]=final.pop("usage")
                middle=[evt({"content":"same output"})]
                invalid = {"false-content":{"content":False},"list-content":{"content":[]},"int-content":{"content":0},
                           "null-content":{"content":None},"dict-reasoning":{"reasoning_content":{}},
                           "unknown":{"reasoning":"x"},"tool":{"tool_calls":[]},"empty-content":{"content":""},
                           "multi":{"content":"x","reasoning_content":"y"},"role-mid":{"role":"assistant","content":""}}
                if mode in invalid:middle.insert(0,evt(invalid[mode]))
                if mode=="role-user":role["choices"][0]["delta"]["role"]="user"
                if mode=="terminal-content":final["choices"][0]["delta"]={"content":"extra"}
                if mode=="valid-reasoning":middle.insert(0,evt({"reasoning_content":"valid"}))
                if mode=="valid-heartbeat":middle.insert(0,None)
                if mode=="line-cap":middle.insert(0,evt({"content":"x"*65536}))
                if mode=="size-cap":middle[:0]=[evt({"content":"x"*60000})]*18
                seq_events=[role]+middle+[final]
                if mode.startswith("created-mask-"):
                    mask=int(mode.split("-")[-1])
                    for j,e in enumerate(seq_events):
                        if not ((mask>>j)&1): e.pop("created")
                if mode=="created-change":middle[0]["created"]+=1
                bad_created={"created-false":False,"created-intzero":0,"created-negative":-1,"created-float":7.0,
                             "created-string":"7","created-null":None,"created-over":2**64}
                if mode in bad_created:
                    for e in seq_events:e["created"]=bad_created[mode]
                if mode=="extra-open":seq_events.insert(0,role)
                body=b"".join(b": keep-alive\n\n" if e is None else b"data: "+json.dumps(e).encode()+b"\n\n" for e in seq_events)
                if mode=="late-heartbeat":body+=b": keep-alive\n\n"
                if mode=="late-event":body+=b"data: "+json.dumps(middle[-1]).encode()+b"\n\n"
                if mode=="frame-cap":body=b": keep-alive\n\n"*4097+body
                if mode=="dupe-member": body=body.replace(b'"id":',b'"id":"wrong","id":',1)
                if mode!="no-done": body+=b"data: [DONE]\n\n"
                if mode=="extra-sse":body+=b"extra\n"
                status=b"HTTP/1.1 200 OK"
                cloud=[b"Content-Type: text/event-stream",b"Cache-Control: no-cache",b"Connection: close"]
                if mode=="http10":status=b"HTTP/1.0 200 OK"
                if mode=="http19":status=b"HTTP/1.9 200 OK"
                if mode=="http100":status=b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK"
                if mode=="http-status":status=b"HTTP/1.1 200 Other"
                if mode=="conn-missing":cloud.pop()
                if mode=="conn-keep":cloud[-1]=b"Connection: keep-alive"
                if mode=="conn-multi":cloud[-1]=b"Connection: close, keep-alive"
                if mode=="conn-dupe":cloud.append(cloud[-1])
                if mode=="cache-store":cloud[1]=b"Cache-Control: no-store"
                if mode=="cache-missing":cloud.pop(1)
                if mode=="framing-length":cloud.append(b"Content-Length: "+str(len(body)).encode())
                if mode=="framing-te":cloud.append(b"Transfer-Encoding: chunked")
                if mode=="header-fold":cloud.append(b" leaked-fold")
                if mode=="partial-cors":cloud.append(b"Vary: Origin")
                if mode=="header-encoding":cloud.append(b"Content-Encoding: identity")
                if mode in {"wildcard-cors","cors-methods-lower","cors-methods-mixed","cors-header-names-lower"}:
                    cloud.extend([b"Access-Control-Allow-Origin: *",b"Access-Control-Allow-Methods: GET, POST, OPTIONS",
                         b"Access-Control-Allow-Headers: Authorization, Content-Type, x-api-key",b"Access-Control-Max-Age: 600",
                         b"Vary: Origin"])
                    if mode=="cors-methods-lower":cloud[-4]=b"Access-Control-Allow-Methods: get, post, options"
                    if mode=="cors-methods-mixed":cloud[-4]=b"Access-Control-Allow-Methods: GET, Post, OPTIONS"
                    if mode=="cors-header-names-lower":
                        cloud=[k.lower()+b":"+v for k,_,v in (line.partition(b":") for line in cloud)]
                head=b"\r\n".join([status]+cloud)+b"\r\n\r\n"
                if mode=="header-bare-lf":head=head.replace(b"\r\n",b"\n")
                http.sendall(head+body)
                http.shutdown(socket.SHUT_WR)
                if mode in {"no-side","no-done","extra-sse","early-usage","missing-id","noncanon"}: continue
                try:
                    with socket.create_connection(("127.0.0.1",int(os.environ["FASTLY_ACCEPT_PORT"])),timeout=3) as private:
                        session=os.environ["FASTLY_ACCEPT_SESSION"].encode()
                        receiver=os.environ["FASTLY_ACCEPT_RECEIVER"].encode()
                        args=[b"FAR1",session,trial,os.getpid(),http.getsockname()[1],client[1],seq,len(ids)]
                        if mode=="session":args[1]=b"x"*32
                        if mode=="trial":args[2]=b"x"*32
                        if mode=="pid":args[3]+=1
                        if mode=="server-port":args[4]^=1
                        if mode=="client-port":args[5]^=1
                        if mode=="seq":args[6]+=1
                        if mode=="count":args[7]+=1
                        if mode=="overcap":args[7]=pa._CAP+1
                        private.sendall(_HDR.pack(*args))
                        if mode=="no-ack":continue
                        if _exact(private,68)!=b"FAA1"+receiver+trial:continue
                        times=[100, 100, 110]  # same-ns commits valid on coarse platform clocks
                        if mode=="backtime":times[2]=99
                        if mode=="longtime":times[2]=2_000_100
                        items=b"".join(struct.pack("<IQ",tok,ns) for tok,ns in zip(ids,times))
                        if mode=="cut":items=items[:-1]
                        if mode=="extra-private":items+=b"\x00"
                        private.sendall(items)
                        if mode=="stall":time.sleep(1)
                except (OSError,_InvalidPeer):
                    pass

@contextlib.contextmanager
def process(cohort,mode="ok"):
    with pa.Session(cohort) as session:
        with subprocess.Popen([sys.executable,__file__,"--fixture",mode],stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={**os.environ,**session.child_env()}) as proc:
            try:
                port=int(proc.stdout.readline())
                session.bind(proc)
                def owner(local,peer):
                    # Only this exact fake child can write its private stdout.
                    got=json.loads(proc.stdout.readline())
                    return proc.pid if got==[local[1],peer[1]] else None
                def collect(kind="base", *, timeout=.55, check_owner=owner):
                    return session.observe(port,{"stream":True,"model":"fixture","max_tokens":3,"_order":kind},
                                           check_owner,timeout=timeout)
                yield collect,session
            finally:
                proc.terminate(); proc.wait(timeout=3)

class PrivateAcceptedTests(unittest.TestCase):
    def test_exact_parity_and_no_id_fields(self):
        c=pa.Cohort()
        with process(c) as (run,_):
            a=run(); b=run()
            self.assertEqual(c.compare(a,b),{"accepted_tokens_a":3,"accepted_tokens_b":3,"accepted_order_equal":True})
            with self.assertRaises((pa.Rejected, TypeError)): c.compare(a,a)
            with self.assertRaises(TypeError): pickle.dumps(a)
            other=run("reverse")
            self.assertFalse(c.compare(a,other)["accepted_order_equal"])
    def test_across_fresh_processes_both_finish_modes(self):
        c=pa.Cohort()
        with process(c) as (run,s): a=run()
        with process(c,"length") as (run,s): b=run()
        self.assertTrue(c.compare(a,b)["accepted_order_equal"])
        with self.assertRaises(pa.Rejected): pa.Cohort().compare(a,b)
    def test_private_sessions_are_single_use(self):
        c=pa.Cohort()
        with pa.Session(c) as s:
            s.child_env()
            with self.assertRaises(pa.Rejected):s.child_env()
        with self.assertRaises(pa.Rejected): s.child_env()
    def test_malformed_fail_closed(self):
        for mode in ("no-side","missing-id","dupe-member","early-usage","extra-sse","no-done","noncanon","session","trial",
                     "pid","server-port","client-port","seq","count","overcap","no-ack","cut",
                     "extra-private","backtime","longtime","stall"):
            with self.subTest(mode=mode),process(pa.Cohort(),mode) as (run,s):
                with self.assertRaisesRegex(pa.Rejected,"no measurement"):run()
                self.assertIsNone(s._listener)
    def test_actual_observe_rejects_noncanonical_native_events(self):
        for mode in ("false-content","list-content","int-content","null-content","dict-reasoning",
                     "unknown","tool","empty-content","multi","role-mid","role-user","terminal-content",
                     "extra-open","late-heartbeat","late-event","line-cap","frame-cap","size-cap"):
            with self.subTest(mode=mode),process(pa.Cohort(),mode) as (run,s):
                with self.assertRaises(pa.Rejected):run()
                self.assertIsNone(s._listener)
    def test_actual_observe_accepts_legitimate_reasoning_and_keepalive(self):
        for mode in ("valid-reasoning","valid-heartbeat"):
            c=pa.Cohort()
            with self.subTest(mode=mode),process(c,mode) as (run,s):
                self.assertTrue(c.compare(run(),run())["accepted_order_equal"])
    def test_created_and_close_delimited_http_through_actual_observe(self):
        bad=[f"created-mask-{i}" for i in range(7)]+[
            "created-change","created-false","created-intzero","created-negative","created-float","created-string","created-null","created-over",
            "http10","http19","http100","http-status","conn-missing","conn-keep","conn-multi","conn-dupe",
            "cache-store","cache-missing","framing-length","framing-te","header-fold","partial-cors","header-encoding","header-bare-lf"]
        for mode in bad:
            with self.subTest(mode=mode),process(pa.Cohort(),mode) as (run,s):
                with self.assertRaises(pa.Rejected):run()
                self.assertIsNone(s._listener)
        for mode in ("created-mask-7","wildcard-cors"):
            c=pa.Cohort()
            with self.subTest(mode=mode),process(c,mode) as (run,s):
                self.assertTrue(c.compare(run(),run())["accepted_order_equal"])
    def test_case_sensitive_methods_through_actual_observe(self):
        for mode in ("cors-methods-lower","cors-methods-mixed"):
            with self.subTest(mode=mode),process(pa.Cohort(),mode) as (run,s):
                with self.assertRaises(pa.Rejected):run()
                self.assertIsNone(s._listener)
        c=pa.Cohort()
        with process(c,"cors-header-names-lower") as (run,s):
            self.assertTrue(c.compare(run(),run())["accepted_order_equal"])
    def test_repeated_id(self):
        with process(pa.Cohort(),"repeat") as (run,s):
            run()
            with self.assertRaises(pa.Rejected):run()
            self.assertIsNone(s._listener)
    def test_repeated_nonce_blocked_before_body(self):
        with process(pa.Cohort()) as (run,s),mock.patch("private_accepted.secrets.token_hex",return_value="1"*32):
            run()
            with mock.patch("http.client.HTTPConnection.request",side_effect=AssertionError) as send:
                with self.assertRaises(pa.Rejected):run()
                send.assert_not_called()
    def test_false_owner_never_gets_body(self):
        with process(pa.Cohort()) as (run,s), mock.patch("http.client.HTTPConnection.request",side_effect=AssertionError) as send:
            with self.assertRaises(pa.Rejected):run(check_owner=lambda local,peer:True)
            send.assert_not_called()
            self.assertIsNone(s._listener)

if __name__=="__main__":
    if len(sys.argv)==3 and sys.argv[1]=="--fixture":
        fixture(sys.argv[2])
    else:
        unittest.main()
