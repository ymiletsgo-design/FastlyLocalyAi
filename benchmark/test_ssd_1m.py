"""CPU/unit and localhost HTTP fixtures: no model, device I/O, or real context."""
import http.server
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import bench
import ssd_1m as ssd
from test_bench import HERE, MODEL, Mock, PROVENANCE, events


NONCE = '9a2c6e4f9a2c6e4f9a2c6e4f9a2c6e4f'
KEY = 'local-fixture-key-never-report'


def capture(row, plan, n=1):
    base = (0,0) if n==1 else (1,1)
    def snap(read,write):
        return {'read_pages':read,'write_pages':write,'errors':0}
    p = row['prompt_tokens']
    return {'schema':ssd.TRACE_SCHEMA,'source':ssd.TEST_SOURCE,'session':NONCE,'request_id':row['request_id'],
            'input_sha256':row['input_sha256'], **plan, 'rendered_tokens':p, 'runner_tokens':p,
            'identical_prompt_ids':True,'prefill_done':True,'prefill_uncached_tokens':p-row['cached_tokens'],
            'canary_token_offsets':[1000,p//2,p-1000], 'medium':'nvme','unbuffered':True,'page_bytes':4096,
            'start':snap(*base), 'after_prefill':snap(base[0],1),'after_decode':snap(1,1),
            'working_set_peak_bytes':10*2**30,'device_vram_peak_bytes':6*2**30,'device_vram_total_bytes':8*2**30}


def engine_proof(row, capture_record, nonce=NONCE, pages_per_block=1):
    # Synthetic Rust log-shaped sample, not a hardware capture.
    proof = {'schema':ssd.ENGINE_SCHEMA,'run_nonce':nonce,'request_id':row['request_id'],'loop_passes':1,
             'rendered_tokens':row['prompt_tokens'],'runner_tokens':row['prompt_tokens'],
             'cached_tokens':row['cached_tokens'],'identical_prompt_ids':True,'prefill_done':True,
             'decode_returned':True,'ordered':True,'page_bytes':4096}
    for phase in ('start','after_prefill','after_decode'):
        snap = capture_record[phase]
        proof[phase] = {'completed_read_bytes':snap['read_pages']*4096,
                        'completed_write_bytes':snap['write_pages']*4096,
                        'unbuffered':True,'logical_misses':snap['read_pages']//pages_per_block, **dict.fromkeys(ssd.ENGINE_TAINT,0)}
    return proof


class TestEvidenceContract(unittest.TestCase):
    def setUp(self):
        self.row = {'request_id':'c1','input_sha256':'5'*64,'prompt_tokens':1_000_000,'cached_tokens':0}
        self.plan = {'cache_path_sha256':'3'*64,'binary_sha256':'4'*64}

    def test_sse_bound_includes_empty_fragments_and_framing(self):
        with patch.object(bench,'MAX_LINE',20):
            with self.assertRaisesRegex(bench.Invalid,'SSE event too large'):
                list(bench.iter_sse(io.BytesIO(b'data:a\ndata:\ndata:\ndata:\n\n'),0,lambda:0,1))
        with patch.object(bench,'MAX_SSE_FRAGMENTS',2):
            with self.assertRaisesRegex(bench.Invalid,'SSE event too large'):
                list(bench.iter_sse(io.BytesIO(b'data:\ndata:\ndata:\n\n'),0,lambda:0,1))

    def test_seed_layout_uniqueness(self):
        prompt, want = ssd.payload_text(2000,713,bench.sha)
        self.assertEqual(ssd.payload_text(2000,713,bench.sha),(prompt,want))
        self.assertNotEqual(ssd.payload_text(2000,714,bench.sha)[1],want)
        starts = [prompt.index(f'CANARY {label}: {code}') / len(prompt) for label,code in zip(ssd.LABELS,want.split())]
        self.assertLess(starts[0],.02)
        self.assertTrue(.45 < starts[1] < .55)
        self.assertGreater(starts[2],.98)
        self.assertTrue(all(prompt.count(code)==1 for code in want.split()))

    def test_completed_io_not_logical_hits(self):
        v = ssd.check_trace(capture(self.row,self.plan),self.row,self.plan)
        self.assertEqual(v['prefill_io'],{'read_bytes':0,'write_bytes':4096})
        self.assertEqual(v['decode_io'],{'read_bytes':4096,'write_bytes':0})

    def test_missing_truth_or_tampered_measurements(self):
        for key,bad in {'request_id':'wrong','input_sha256':'old','binary_sha256':'bad','cache_path_sha256':'other',
            'identical_prompt_ids':False,'runner_tokens':999_999,'prefill_uncached_tokens':999_999,
            'prefill_done':False,'canary_token_offsets':[1,40_000,900_000],'unbuffered':False,
            'medium':'ram','page_bytes':8192,'source':'operator','device_vram_peak_bytes':9*2**30}.items():
            with self.subTest(key=key):
                with self.assertRaises(ssd.EvidenceError):
                    ssd.check_trace(capture(self.row,self.plan)|{key:bad}, self.row,self.plan)
        for key in ('canary_token_offsets','working_set_peak_bytes','device_vram_peak_bytes','device_vram_total_bytes'):
            v=capture(self.row,self.plan);del v[key]
            with self.subTest(missing=key),self.assertRaisesRegex(ssd.EvidenceError,'incomplete'):
                ssd.check_trace(v,self.row,self.plan)
        for key,count in [('read_pages',-1),('write_pages',0),('errors',1)]:
            v=capture(self.row,self.plan);v['after_decode'][key]=count
            with self.subTest(key=key),self.assertRaises(ssd.EvidenceError):
                ssd.check_trace(v,self.row,self.plan)

    def test_engine_join_requires_strict_counters_and_completion_flags(self):
        row = dict(self.row,request_id='chatcmpl-19')
        record = capture(row,self.plan)
        ready = {'session':NONCE}
        valid = engine_proof(row,record)
        self.assertEqual(ssd.check_engine_join(valid,record,ready,row,1),(valid['start'],valid['after_decode'],1))
        for key,bad in {'run_nonce':'a'*32,'request_id':'chatcmpl-20','runner_tokens':999_999,
                        'rendered_tokens':999_999,'cached_tokens':1,'loop_passes':True,
                        'decode_returned':False,'prefill_done':False,'identical_prompt_ids':False,
                        'ordered':False,'page_bytes':8192,'after_prefill':None}.items():
            with self.subTest(key=key),self.assertRaises(ssd.EvidenceError):
                ssd.check_engine_join(valid|{key:bad},record,ready,row,1)
        for key,bad in [(x,1) for x in ssd.ENGINE_TAINT] + [('completed_read_bytes',1),
                       ('completed_write_bytes',8192),('logical_misses',True),('unbuffered',1)]:
            proof = engine_proof(row,record)
            proof['after_decode'][key]=bad
            with self.subTest(key=key),self.assertRaises(ssd.EvidenceError):
                ssd.check_engine_join(proof,record,ready,row,1)
        proof = engine_proof(row,record)
        proof['start']['logical_misses']=1
        with self.assertRaisesRegex(ssd.EvidenceError,'reset'):
            ssd.check_engine_join(proof,record,ready,row,1)
        for phase in ssd.ENGINE_PHASES: record[phase]['errors']=1
        with self.assertRaisesRegex(ssd.EvidenceError,'tainted'):
            ssd.check_engine_join(engine_proof(row,record),record,ready,row,1)

    def test_missing_logical_blocks_and_inconsistent_read_width_fail(self):
        row = dict(self.row,request_id='chatcmpl-19')
        record = capture(row,self.plan)
        ready = {'session':NONCE}
        proof = engine_proof(row,record)
        proof['after_decode']['logical_misses']=0
        with self.assertRaisesRegex(ssd.EvidenceError,'no matching logical blocks'):
            ssd.check_engine_join(proof,record,ready,row,1)
        record['after_decode']['read_pages']=2
        proof = engine_proof(row,record,pages_per_block=2)
        self.assertEqual(ssd.check_engine_join(proof,record,ready,row,1)[2],2)
        with self.assertRaisesRegex(ssd.EvidenceError,'one fixed MFlashKV block width'):
            ssd.check_engine_join(proof,record,ready,row,1,pages_per_block=1)
        record['after_prefill']['read_pages']=1
        record['after_decode']['read_pages']=3
        proof = engine_proof(row,record)
        proof['after_decode']['logical_misses']=2
        with self.assertRaisesRegex(ssd.EvidenceError,'one fixed MFlashKV block width'):
            ssd.check_engine_join(proof,record,ready,row,1)

    def test_proof_log_requires_one_complete_ordered_bounded_strict_record(self):
        frame = '[11:59:31] mflashkv-io-proof-v1: {"fixture":true}'
        self.assertEqual(ssd.read_engine_proof(['request',frame,'done'],0,2),{'fixture':True})
        for lines,start,end in [
            (['request','done'],0,1), ([frame,'request','done'],1,2), (['request','done',frame],0,1),
            (['request',frame,frame,'done'],0,3),
            (['request',frame.replace('true','true,"fixture":true'),'done'],0,2),
            (['request',frame+' '*ssd.TRACE_LIMIT,'done'],0,2),
        ]:
            with self.subTest(size=len(lines),start=start,end=end),self.assertRaises(ssd.EvidenceError):
                ssd.read_engine_proof(lines,start,end)

    def test_disk_headroom_and_no_file_writes(self):
        path = Path('/fixture/cache.bin')
        with patch.object(shutil,'disk_usage',return_value=shutil._ntuple_diskusage(20,19,1)):
            with self.assertRaisesRegex(ssd.EvidenceError,'insufficient'):
                ssd.free_space(path,2)
            self.assertEqual(ssd.free_space(path,1),1)


class SSDMock(Mock):
    def snapshot_headers(self):
        self.server.headers_seen.append((self.command,self.path,self.headers.get_all('X-Fastly-Bench-Nonce'),
                                         self.headers.get('Authorization'),self.headers.get('Host')))

    def do_GET(self):
        self.snapshot_headers()
        super().do_GET()

    def do_POST(self):
        self.snapshot_headers()
        s=self.server
        post=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        s.n+=1;s.sent.append(post)
        cache = 0 if s.n==1 else s.warm_cached
        prompt_tokens=s.pn
        if s.chat_redirect:
            self.output(307,b'',headers=[('Location',f'http://127.0.0.1:{s.server_port}/LEAK-IF-FOLLOWED')])
            return
        request_id=f'chatcmpl-{1 if s.replay else s.n}'
        output = ssd.payload_text(1000,713,bench.sha)[1] if not s.bad_text else 'bad canary'
        cn=25
        row={'request_id':request_id,'input_sha256':bench.sha(post['messages'][0]['content'].encode()),
             'prompt_tokens':prompt_tokens,'cached_tokens':cache}
        req=f'request: POST /v1/chat/completions key=fixture model={MODEL} prompt={prompt_tokens} tok stream=true tools=0 loop_T=1\n'
        done=f'done: key=fixture model={MODEL} prompt={prompt_tokens} tok ({cache} cached) -> {cn} tok in 4 s, decode 20 tok/s, finish=stop\n'
        if s.log_case=='warn':
            req+='MFlashKV WARNING: fixture\n'
        armed = self.headers.get_all('X-Fastly-Bench-Nonce') == [s.engine_nonce]
        x = capture(row,s.plan,s.n)
        x['source'] = s.ready['source']
        if s.change_trace is not None:
            s.change_trace(x,s.n)
        line = ''
        if armed and not s.no_engine_proof:
            proof = engine_proof(row,x,s.engine_nonce)
            if s.change_proof is not None:
                s.change_proof(proof,s.n)
            line = '[11:59:31] mflashkv-io-proof-v1: ' + json.dumps(proof) + '\n'
            if s.double_proof: line += line
        with s.log.open('a',encoding='utf-8') as f:
            f.write(done+req+line if s.log_case=='reversed'
                    else req+line+(done.rstrip() if s.log_case=='partial' else done))
        if armed and not s.no_trace:
            with s.trace.open('a',encoding='utf-8') as f:
                f.write(json.dumps(x)+'\n')
                if s.double_trace:
                    f.write(json.dumps(x)+'\n')
        raw=events(cn=cn,pn=prompt_tokens,cc=cache,pre=1000,dec=4000,early=True,done=not s.truncated,text=output)
        self.output(200,raw.replace(b'chatcmpl-fixture',request_id.encode()),'text/event-stream')


class TestLoopback(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        loc=Path(tmp.name)
        s=self.s=http.server.ThreadingHTTPServer(('127.0.0.1',0),SSDMock)
        s.n=0;s.sent=[];s.ctx=1_048_576;s.backend='cuda';s.slots=1;s.redirect=False;s.skip_stats=False
        s.pn=1_000_000;s.warm_cached=999_950;s.truncated=s.bad_text=s.replay=False
        s.change_trace=s.change_proof=None;s.log_case='normal';s.no_trace=s.double_trace=False
        s.engine_nonce=NONCE;s.headers_seen=[];s.no_engine_proof=s.double_proof=s.chat_redirect=False;s.queries=[]
        self.cache=loc/'cache.bin';self.cache.write_bytes(b'fixture only')
        self.profile=loc/'profile.json'
        self.profile.write_text(json.dumps(PROVENANCE|{'adapter_sha256':'9'*64,'ssd_name':'Private source filename D:/sensitive.csv'}))
        s.log=loc/'bench.log';s.log.touch()
        s.trace=loc/'trace.ndjson'
        s.plan={'cache_path_sha256':bench.sha(os.path.normcase(str(self.cache.resolve())).encode()), 'binary_sha256':'1'*64}
        s.ready={'schema':'fastlylocalyai.ssd1m.ready.v1','source':ssd.TEST_SOURCE,'session':NONCE,'page_count':256,**s.plan}
        s.trace.write_text(json.dumps(s.ready)+'\n')
        self.output=loc/'report.json'
        t=threading.Thread(target=s.serve_forever,args=(.01,),daemon=True);t.start()
        self.addCleanup(s.server_close);self.addCleanup(t.join,2);self.addCleanup(s.shutdown)

    def invoke(self,*args,trace=True,budget=1,nonce=NONCE):
        before = self.cache.read_bytes()
        p=subprocess.run([sys.executable,'-B',str(HERE/'bench.py'),'ssd-1m','--filler-words','1000',
                          '--port',str(self.s.server_port),'--timeout','3','--server-log',str(self.s.log),
                          '--profile',str(self.profile),'--nvme-path',str(self.cache),
                          '--ssd-budget-mib',str(budget),'--out',str(self.output),
                          *(['--native-trace',str(self.s.trace)] if trace else ['--http-only']),
                          *(['--proof-nonce',nonce] if trace and nonce is not None else []),*args],
                         capture_output=True,timeout=10,env=os.environ|{'FASTLY_BENCH_API_KEY':KEY})
        value=json.loads(self.output.read_text()) if self.output.is_file() else None
        self.assertEqual(self.cache.read_bytes(),before,'probe never writes engine cache')
        return p,value

    def reject(self,want,passes=1,**kwargs):
        p,r=self.invoke(**kwargs)
        self.assertEqual(p.returncode,3,p.stderr)
        self.assertEqual(r['status'],'rejected')
        self.assertFalse(r['hardware_independently_verified'])
        self.assertEqual(self.s.n,passes)
        self.assertIn(want,r['passes'][-1]['rejected'])

    def test_exact_loopback_proof_joins_offline_plateau_fixture(self):
        from test_plateau import capture,h
        self.s.change_trace=lambda x,n: x.update(plateau_prefix={'tokens':1_000_000,'ids_sha256':h('token ids fixture'),
                                                                 'qsa_active':[3,7],'qsa_layout':[3,7,11]})
        p,proof=self.invoke()
        self.assertEqual(p.returncode,4,p.stderr)
        c=capture(proof,self.output.read_bytes())
        timing=self.output.with_name('offline-capture.json')
        timing.write_bytes(bench.canonical(c))
        calls=self.s.n
        r=subprocess.run([sys.executable,'-B',str(HERE/'bench.py'),'ssd-plateau','--proof',str(self.output),
                          '--capture',str(timing)],capture_output=True,timeout=10)
        self.assertEqual(r.returncode,4,r.stderr)
        report=json.loads(r.stdout)
        self.assertEqual(report['status'],'synthetic_only')
        self.assertTrue(report['all_windows_arithmetic_at_target'])
        self.assertFalse(report['target_verified'])
        self.assertEqual(self.s.n,calls,'offline plateau must not send requests')

    def test_two_full_fixture_passes_no_hardware_claim(self):
        p,r=self.invoke()
        self.assertEqual(p.returncode,4,p.stderr)
        self.assertEqual(r['status'],'synthetic_only')
        self.assertFalse(r['hardware_independently_verified'])
        self.assertEqual(self.s.sent[0],self.s.sent[1])
        self.assertEqual(r['passes'][0]['prompt_tokens'],1_000_000)
        self.assertEqual(r['passes'][1]['cached_tokens'],999_950)
        blob=json.dumps(r)
        self.assertNotIn(str(self.cache),blob)
        self.assertNotIn('chatcmpl-',blob)
        self.assertNotIn(KEY,blob)
        self.assertNotIn(NONCE,blob)
        self.assertTrue(all(row['engine_proof_correlated'] for row in r['passes']))
        posts = [h for h in self.s.headers_seen if h[0]=='POST']
        self.assertEqual(posts,[('POST','/v1/chat/completions',[NONCE],'Bearer '+KEY,
                                f'127.0.0.1:{self.s.server_port}')]*2)
        self.assertTrue(all(h[2] is None for h in self.s.headers_seen if h[0]=='GET'))
        self.assertNotIn('D:/sensitive.csv',blob)
        self.assertNotIn(MODEL,blob)
        self.assertEqual(len(r['passes'][0]['request_id_sha256']),64)
        self.assertNotIn(ssd.payload_text(1000,713,bench.sha)[1],blob)

    def test_explicit_http_mode_never_claims_ssd(self):
        self.s.no_trace=True
        p,r=self.invoke(trace=False)
        self.assertEqual(p.returncode,4,p.stderr)
        self.assertEqual(r['status'],'http_1m_pair_only_no_ssd_proof')
        self.assertEqual(self.s.n,2)
        self.assertTrue(all(h[2] is None for h in self.s.headers_seen))

    def test_missing_invalid_or_mismatched_ready_nonce_fails_before_network(self):
        for nonce,want in [(None,b'requires --proof-nonce'),('x'*32,b'requires --proof-nonce'),
                           ('a'*32,b'does not match the ready capture session')]:
            with self.subTest(nonce=nonce):
                p,r=self.invoke(nonce=nonce)
                self.assertEqual(p.returncode,2)
                self.assertIsNone(r)
                self.assertIn(want,p.stderr)
                self.assertFalse(self.s.headers_seen)
                self.assertNotIn(KEY.encode(),p.stderr)
                if nonce: self.assertNotIn(nonce.encode(),p.stderr)

    def test_explicit_nonce_is_not_allowed_in_http_only_mode(self):
        p,r=self.invoke('--proof-nonce',NONCE,trace=False)
        self.assertEqual(p.returncode,2,p.stderr)
        self.assertIsNone(r)
        self.assertFalse(self.s.headers_seen)

    def test_wrong_server_nonce_does_not_arm_capture_and_never_tries_warm(self):
        self.s.engine_nonce='b'*32
        self.reject('need one newly appended MFlashKV engine proof')
        self.assertEqual(self.s.trace.read_text().count('\n'),1)

    def test_redirect_is_not_followed_and_never_reveals_transport_values(self):
        self.s.chat_redirect=True
        self.reject('HTTP 307 (not followed)')
        self.assertFalse(any('LEAK-IF-FOLLOWED' in h[1] for h in self.s.headers_seen))
        raw=self.output.read_text()
        self.assertNotIn(KEY,raw)
        self.assertNotIn(NONCE,raw)
        self.assertNotIn('LEAK-IF-FOLLOWED',raw)
        self.assertNotIn(str(self.cache),raw)

    def test_changed_destination_and_absolute_route_rejected_before_connection(self):
        c=bench.Local('127.0.0.1',self.s.server_port,5,KEY,proof_nonce=NONCE)
        with patch.object(bench.http.client,'HTTPConnection') as conn:
            with self.assertRaisesRegex(bench.Invalid,'route'):
                c.request('POST','http://127.0.0.1/v1/chat/completions',{})
            c.host='192.0.2.1'
            with self.assertRaisesRegex(bench.Invalid,'destination'):
                c.request('POST','/v1/chat/completions',{})
            conn.assert_not_called()

    def test_upstream_non_proof_build_fails_even_with_a_supplied_capture(self):
        self.s.no_engine_proof=True
        self.reject('need one newly appended MFlashKV engine proof')
        self.assertEqual(self.s.trace.read_text().count('\n'),2)

    def test_two_proofs_are_not_one_request(self):
        self.s.double_proof=True
        self.reject('need one newly appended MFlashKV engine proof')

    def test_proof_request_id_mismatch_rejected(self):
        self.s.change_proof=lambda x,n: x.update(request_id='chatcmpl-333')
        self.reject('does not match the run nonce and request ID')

    def test_fake_native_label_does_not_emit_native_pass(self):
        self.s.ready['source']=ssd.NATIVE_SOURCE
        self.s.trace.write_text(json.dumps(self.s.ready)+'\n')
        with self.cache.open('r+b') as f: f.truncate(256*4096)
        p,r=self.invoke()
        self.assertEqual(p.returncode,4,p.stderr)
        self.assertEqual(r['status'],'capture_join_consistent_native_unverified')
        self.assertFalse(r['hardware_independently_verified'])
        self.assertTrue(all(row['engine_proof_correlated'] for row in r['passes']))

    def test_warm_proof_cannot_jump_counter_even_if_the_pages_match(self):
        def drift(x,n):
            if n==2:
                for phase in ('start','after_prefill','after_decode'): x[phase]['logical_misses']+=1
        self.s.change_proof=drift
        self.reject('engine snapshot changed between cold and warm',2)

    def test_read_width_cannot_change_from_cold_to_warm(self):
        def warm_pages(x,n):
            if n==2: x['after_decode']['read_pages']+=2
        def warm_misses(x,n):
            if n==2: x['after_decode']['logical_misses']-=1
        self.s.change_trace=warm_pages
        self.s.change_proof=warm_misses
        self.reject('one fixed MFlashKV block width',2)

    def test_999999_is_not_one_million(self):
        self.s.pn=999_999
        self.reject('below 1,000,000')

    def test_incomplete_stream_no_warm_retry(self):
        self.s.truncated=True
        self.reject('incomplete stream')

    def test_wrong_canaries_no_warm_retry(self):
        self.s.bad_text=True
        self.reject('canary retrieval')

    def test_cache_warm_phase_requires_at_least_90_percent(self):
        self.s.warm_cached=899_999
        self.reject('less than 90%',2)

    def test_repeated_id_rejected(self):
        self.s.replay=True
        self.reject('replayed',2)

    def test_spill_from_prefill_required_not_merely_writes_later(self):
        self.s.change_trace=lambda x,n: x['after_prefill'].update(write_pages=0)
        self.reject('no completed NVMe spill')

    def test_spill_only_is_not_readback(self):
        def no_read(x,n):
            for k in ('start','after_prefill','after_decode'):
                x[k]['read_pages']=0
        self.s.change_trace=no_read
        self.reject('no completed NVMe readback',2)

    def test_mixed_session_rejected(self):
        self.s.change_trace=lambda x,n: x.update(session=NONCE if n==1 else 'a'*32)
        self.reject('does not match the preflight session',2)

    def test_log_cannot_be_reordered(self):
        self.s.log_case='reversed'
        self.reject('missing matched request/done')

    def test_partial_log_line_rejected(self):
        self.s.log_case='partial'
        self.reject('missing matched request/done')

    def test_real_log_warning_rejects(self):
        self.s.log_case='warn'
        self.reject('MFlashKV warning')

    def test_old_trace_is_not_measurement(self):
        with self.s.trace.open('a') as f: f.write('{"ignored":"stale"}\n')
        self.s.no_trace=True
        self.reject('exactly one newly appended')

    def test_two_trace_records_are_not_one_request(self):
        self.s.double_trace=True
        self.reject('exactly one newly appended')

    def test_unarmed_capture_does_not_post(self):
        self.s.trace.write_text('')
        p,r=self.invoke()
        self.assertEqual(p.returncode,2)
        self.assertIsNone(r)
        self.assertIn(b'missing bounded native capture ready',p.stderr)
        self.assertEqual(self.s.n,0)

    def test_trace_required_allocation_exceeds_budget_before_post(self):
        self.s.ready['page_count']=257
        self.s.trace.write_text(json.dumps(self.s.ready)+'\n')
        p,r=self.invoke()
        self.assertEqual(p.returncode,2)
        self.assertIsNone(r)
        self.assertIn(b'smaller than the full native backing allocation',p.stderr)
        self.assertEqual(self.s.n,0)

    def test_non_cuda_is_rejected_before_chat(self):
        self.s.backend='cpu'
        self.reject('no idle single-slot CUDA',passes=0)

    def test_not_enough_disk_before_network(self):
        p,r=self.invoke(budget=2**29)
        self.assertEqual(p.returncode,2)
        self.assertIsNone(r)
        self.assertIn(b'insufficient backing-volume free space',p.stderr)
        self.assertEqual(self.s.n,0)

    def test_output_is_create_only(self):
        self.output.write_text('{"existing":true}\n')
        p,r=self.invoke()
        self.assertEqual(p.returncode,2)
        self.assertEqual(r,{'existing':True})
        self.assertEqual(self.s.n,0)
