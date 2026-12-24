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


def capture(row, plan, n=1):
    base = (0,0) if n==1 else (1,1)
    def snap(read,write):
        return {'read_pages':read,'write_pages':write,'errors':0}
    p = row['prompt_tokens']
    return {'schema':ssd.TRACE_SCHEMA,'source':ssd.TEST_SOURCE,'session':'1'*32,'request_id':row['request_id'],
            'input_sha256':row['input_sha256'], **plan, 'rendered_tokens':p, 'runner_tokens':p,
            'identical_prompt_ids':True,'prefill_done':True,'prefill_uncached_tokens':p-row['cached_tokens'],
            'canary_token_offsets':[1000,p//2,p-1000], 'medium':'nvme','unbuffered':True,'page_bytes':4096,
            'start':snap(*base), 'after_prefill':snap(base[0],1),'after_decode':snap(1,1),
            'working_set_peak_bytes':10*2**30,'device_vram_peak_bytes':6*2**30,'device_vram_total_bytes':8*2**30}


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
        for key,count in [('read_pages',-1),('write_pages',0),('errors',1)]:
            v=capture(self.row,self.plan);v['after_decode'][key]=count
            with self.subTest(key=key),self.assertRaises(ssd.EvidenceError):
                ssd.check_trace(v,self.row,self.plan)

    def test_disk_headroom_and_no_file_writes(self):
        path = Path('/fixture/cache.bin')
        with patch.object(shutil,'disk_usage',return_value=shutil._ntuple_diskusage(20,19,1)):
            with self.assertRaisesRegex(ssd.EvidenceError,'insufficient'):
                ssd.free_space(path,2)
            self.assertEqual(ssd.free_space(path,1),1)


class SSDMock(Mock):
    def do_POST(self):
        s=self.server
        post=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        s.n+=1;s.sent.append(post)
        cache = 0 if s.n==1 else s.warm_cached
        prompt_tokens=s.pn
        request_id=f'chatcmpl-fixture-{1 if s.replay else s.n}'
        output = ssd.payload_text(1000,713,bench.sha)[1] if not s.bad_text else 'bad canary'
        cn=25
        row={'request_id':request_id,'input_sha256':bench.sha(post['messages'][0]['content'].encode()),
             'prompt_tokens':prompt_tokens,'cached_tokens':cache}
        req=f'request: POST /v1/chat/completions key=fixture model={MODEL} prompt={prompt_tokens} tok stream=true tools=0 loop_T=1\n'
        done=f'done: key=fixture model={MODEL} prompt={prompt_tokens} tok ({cache} cached) -> {cn} tok in 4 s, decode 20 tok/s, finish=stop\n'
        if s.log_case=='warn':
            req+='MFlashKV WARNING: fixture\n'
        with s.log.open('a',encoding='utf-8') as f:
            f.write((done+req) if s.log_case=='reversed' else (req+done if s.log_case!='partial' else req+done.rstrip()))
        x = capture(row,s.plan,s.n)
        if s.change_trace is not None:
            s.change_trace(x,s.n)
        with s.trace.open('a',encoding='utf-8') as f:
            if not s.no_trace:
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
        s.change_trace=None;s.log_case='normal';s.no_trace=s.double_trace=False
        self.cache=loc/'cache.bin';self.cache.write_bytes(b'fixture only')
        self.profile=loc/'profile.json'
        self.profile.write_text(json.dumps(PROVENANCE|{'adapter_sha256':'9'*64,'ssd_name':'Private source filename D:/sensitive.csv'}))
        s.log=loc/'bench.log';s.log.touch()
        s.trace=loc/'trace.ndjson'
        s.plan={'cache_path_sha256':bench.sha(os.path.normcase(str(self.cache.resolve())).encode()), 'binary_sha256':'1'*64}
        s.ready={'schema':'fastlylocalyai.ssd1m.ready.v1','source':ssd.TEST_SOURCE,'session':'1'*32,'page_count':256,**s.plan}
        s.trace.write_text(json.dumps(s.ready)+'\n')
        self.output=loc/'report.json'
        t=threading.Thread(target=s.serve_forever,args=(.01,),daemon=True);t.start()
        self.addCleanup(s.server_close);self.addCleanup(t.join,2);self.addCleanup(s.shutdown)

    def invoke(self,*args,trace=True,budget=1):
        p=subprocess.run([sys.executable,'-B',str(HERE/'bench.py'),'ssd-1m','--filler-words','1000',
                          '--port',str(self.s.server_port),'--timeout','3','--server-log',str(self.s.log),
                          '--profile',str(self.profile),'--nvme-path',str(self.cache),
                          '--ssd-budget-mib',str(budget),'--out',str(self.output),
                          *(['--native-trace',str(self.s.trace)] if trace else ['--http-only']),*args],
                         capture_output=True,timeout=10)
        value=json.loads(self.output.read_text()) if self.output.is_file() else None
        self.assertEqual(self.cache.read_bytes(),b'fixture only','probe never writes engine cache')
        return p,value

    def reject(self,want,passes=1,**kwargs):
        p,r=self.invoke(**kwargs)
        self.assertEqual(p.returncode,3,p.stderr)
        self.assertEqual(r['status'],'rejected')
        self.assertFalse(r['hardware_independently_verified'])
        self.assertEqual(self.s.n,passes)
        self.assertIn(want,r['passes'][-1]['rejected'])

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
        self.assertNotIn('chatcmpl-fixture',blob)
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
        self.s.change_trace=lambda x,n: x.update(session=str(n)*32)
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
