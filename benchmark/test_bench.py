"""Standard library tests. The HTTP fixture listens on 127.0.0.1 only; no model, GPU, downloads, or installations."""
import copy
import io
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import bench

HERE=Path(__file__).resolve().parent
MODEL='Qwen4-fixture' # Fake model, no real benchmark.
PROVENANCE={
    'profile_name':'FIXTURE-ONLY','source_commit':bench.AUDITED_COMMIT,'binary_sha256':'1'*64,
    'weights_sha256':['2'*64,'3'*64],'cpu_name':'CPU fixture','gpu_name':'RTX fixture',
    'driver':'fixture-driver','ssd_name':'SSD fixture','affinity':'0x3f','model_quant':'fixture-quant',
    'launch_flags':{'ctx':8192,'parallel':1,'kv':'q4','threads':6,'gpu':True},
}

def data(m):
    return b'data: '+json.dumps(m).encode()+b'\n\n'

def events(cn=512,pn=320,cc=8,dec=4096,pre=1000,reasoning='',done=True,text='Fixture output.',early=False):
    base={'id':'chatcmpl-fixture','model':MODEL,'object':'chat.completion.chunk'}
    finish='stop' if early else 'length'
    start=base|{'choices':[{'index':0,'delta':{'role':'assistant','content':''},'finish_reason':None}]}
    ans=base|{'choices':[{'index':0,'delta':{'content':text},'finish_reason':None}]}
    thought=base|{'choices':[{'index':0,'delta':{'reasoning_content':reasoning},'finish_reason':None}]}
    terminal=base|{'choices':[{'index':0,'delta':{},'finish_reason':finish}],
        'usage':{'prompt_tokens':pn,'completion_tokens':cn,'total_tokens':pn+cn,'prompt_tokens_details':{'cached_tokens':cc}},
        'timings':{'prompt_n':pn-cc,'cache_n':cc,'prompt_ms':pre,'prompt_per_second':1000*(pn-cc)/pre if pre else 0,
            'predicted_n':cn,'predicted_ms':dec,'predicted_per_second':1000*cn/dec if dec else 0}}
    return b': keepalive\r\n\r\n'+data(start)+(data(thought) if reasoning else b'')+data(ans)+data(terminal)+(b'data: [DONE]\n\n' if done else b'')

def read_event(raw):
    counter=itertools.count(100,0.07)
    return bench.parse_stream(io.BytesIO(raw),MODEL,512,100,lambda:next(counter),60)

class NativeTests(unittest.TestCase):
    def test_native_time_differs_from_wall_and_prefill(self):
        m,text=read_event(events())
        self.assertAlmostEqual(m['decode_tps'],125)
        self.assertAlmostEqual(m['prefill_uncached_tps'],312)
        self.assertLess(m['client_wall_s'],m['server_decode_ms']/1000)
        self.assertEqual(text,'Fixture output.')
        self.assertEqual(m['cached_tokens'],8)
    def test_reasoning_is_not_text_nor_counted_as_char_tokens(self):
        m,_=read_event(events(reasoning='ABC'))
        self.assertEqual(m['reasoning_chars_not_tokens'],3)
        self.assertEqual(m['completion_tokens'],512)
        self.assertLess(m['client_ttft_output_s'],m['client_ttft_answer_s'])
    def test_reject_missing_done_or_native_timing(self):
        for v in [events(done=False),events().replace(b'"timings"',b'"not-timings"')]:
            with self.subTest(v=v[-30:]),self.assertRaises(bench.Invalid):read_event(v)
    def test_reject_inconsistent_rates_and_one_choice(self):
        reps=[(b'"prompt_n": 312',b'"prompt_n": 313'),(b'"predicted_n": 512',b'"predicted_n": 511'),
              (b'"predicted_per_second": 125.0',b'"predicted_per_second": 300.0'),
              (b'"predicted_ms": 4096',b'"predicted_ms": 0'),
              (b'"predicted_ms": 4096',b'"predicted_ms": NaN'),(b'"index": 0',b'"index": 1'),
              (b'"completion_tokens": 512',b'"completion_tokens": true')]
        for old,new in reps:
            with self.subTest(new=new),self.assertRaises(bench.Invalid):read_event(events().replace(old,new))
    def test_reject_stream_mix_and_wrong_server_model(self):
        v=events()
        candidates=[v.replace(b'chatcmpl-fixture',b'chatcmpl-other',1),v.replace(MODEL.encode(),b'Mismatch',1)]
        for x in candidates:
            with self.subTest(x=x[:160]),self.assertRaises(bench.Invalid):read_event(x)
    def test_positive_source_workload_math_and_retrieval(self):
        x=list('ABCD');x[0],x[2]=x[2],x[0];x=x[1:]+x[:1];x[2:]=reversed(x[2:])
        self.assertEqual(bench.PROMPTS['ordering'][2],''.join(x))
        self.assertEqual(bench.needle(3000,716),bench.needle(3000,716))
        self.assertNotEqual(bench.needle(3000,716)[1],bench.needle(3000,717)[1])
    def test_no_non_loopback_or_proxy_destination(self):
        for host in ('localhost','128.0.0.1','0.0.0.0','::ffff:127.0.0.1','127.0.0.1:8080','127.0.0.1@host','169.254.169.254'):
            with self.subTest(host=host),self.assertRaises(bench.Invalid):bench.Local(host,80,5)
        local=bench.Local('127.0.0.1',1,5)
        with self.assertRaises(bench.Invalid):local.request('POST','/api/load',{})
    def test_zero_prefill_time_not_faked_as_a_rate(self):
        m,_=read_event(events(pre=0))
        self.assertIsNone(m['prefill_uncached_tps'])
    def test_very_fast_early_eos_is_not_proof(self):
        m,_=read_event(events(cn=8,dec=4,early=True))
        self.assertEqual(m['decode_tps'],2000)
        m.update(warmup=False,case='design',cache_regime_met=True,input_floor_met=True,
            single_request_evidence=True,effective_loop_passes=1,server_after={'backend':'cuda','device':'RTX fixture'})
        m2=dict(m,case='code')
        r={'config':{'cases':['design','code'],'lane':'speed','reps':5,'cache':'fresh','min_output_tokens':256,'requested_loop_passes':1},
           'server':{'effective_options':{}},'rows':[m]*5+[m2]*5,'operator_identities_unverified':PROVENANCE}
        s=bench.summary(r)
        self.assertFalse(s['target_100_protocol_met'])
        self.assertEqual(s['cases']['design']['verified_speed_samples'],0)

class Mock(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def output(self,status,raw,ctype='application/json',headers=()):
        self.send_response(status);self.send_header('Content-Type',ctype)
        self.send_header('Content-Length',str(len(raw)))
        for k,v in headers:self.send_header(k,v)
        self.end_headers();self.wfile.write(raw)
    def j(self,obj): self.output(200,json.dumps(obj).encode())
    def do_GET(self):
        s=self.server
        if s.redirect:
            s.queries.append(self.path)
            self.output(302,b'',headers=[('Location',f'http://127.0.0.1:{s.server_port}/wrong')]);return
        if self.path=='/v1/models':
            self.j({'data':[{'id':MODEL,'owned_by':'strata','meta':{'n_ctx':s.ctx}}, {'id':'offered-unloaded','owned_by':'strata'}]})
        elif self.path=='/api/models':
            self.j({'dir':'local_path_never_copy','options':{'ctx':s.ctx,'threads':6,'gpu':True,'kv':'q4','parallel':s.slots,'mtp':2}})
        elif self.path=='/api/stats':
            if s.skip_stats: self.output(403,b'{}');return
            self.j({'requests':s.n,'model':MODEL,'ctx':s.ctx,'backend':s.backend,'device':'RTX fixture','slots':s.slots,
                    'experts':[80*s.n,20*s.n],'drafts':[120*s.n,80*s.n],'busy':0,'loading':False,'unloaded':False,
                    'vram':[6*2**30,8*2**30],'recent':[{'do_not_write':'never include'}]})
        else: self.output(404,b'{}')
    def do_POST(self):
        s=self.server
        s.n+=1
        post=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path!='/v1/chat/completions' or post['model']!=MODEL or not post['stream_options']['include_usage']:
            self.output(400,b'{}');return
        s.sent.append(post)
        cap=post['max_tokens']
        early=s.early or post['reasoning_effort']!='none'
        cn=min(8 if early else 512,cap)
        txt=s.response
        if s.log is not None:
            with s.log.open('a',encoding='utf-8') as f:
                f.write(f'request: POST /v1/chat/completions key=fixture model={MODEL} prompt={s.pn} tok stream=true tools=0 loop_T={s.effective_t}\n')
                f.write(f'done: key=fixture model={MODEL} prompt={s.pn} tok ({s.cc} cached) -> {cn} tok in 4.10 s, decode 125.0 tok/s, prefill 312.0 tok/s, finish={"stop" if early else "length"}\n')
        self.output(200,events(cn=cn,pn=s.pn,cc=s.cc,early=early,done=not s.truncated,text=txt).replace(b'chatcmpl-fixture',f'chatcmpl-fixture-{s.n}'.encode()),'text/event-stream')

class CliTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        loc=Path(self.temp.name);self.output=loc/'report.json';self.prof=loc/'profile.json'
        self.prof.write_text(json.dumps(PROVENANCE));self.log=loc/'fork.log';self.log.write_text('')
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Mock)
        s=self.server;s.n=0;s.queries=[];s.sent=[];s.response='Fixture output.';s.log=self.log;s.effective_t=1
        s.truncated=False;s.redirect=False;s.skip_stats=False;s.backend='cuda';s.ctx=8192;s.slots=1;s.pn=320;s.cc=8;s.early=False
        thread=threading.Thread(target=s.serve_forever,args=(.01,),daemon=True);thread.start()
        self.addCleanup(s.server_close);self.addCleanup(thread.join,2);self.addCleanup(s.shutdown)

    def cli(self,*args,log=True):
        cmd=[sys.executable,'-B',str(HERE/'bench.py'),'run','--port',str(self.server.server_port),
             '--out',str(self.output),'--timeout','3','--warmups','0','--profile',str(self.prof)]
        if log: cmd+=['--server-log',str(self.log)]
        env=os.environ.copy();env['HTTP_PROXY']='http://127.0.0.1:1';env['http_proxy']=env['HTTP_PROXY'];env.pop('FASTLY_BENCH_API_KEY',None)
        proc=subprocess.run(cmd+list(args),capture_output=True,timeout=12,env=env)
        return proc, json.loads(self.output.read_text()) if self.output.exists() else None
    def test_end_to_end_and_honest_target_protocol_on_fixture(self):
        p,r=self.cli()
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertEqual(len(self.server.sent),10)
        self.assertTrue(r['summary']['target_100_protocol_met'])
        self.assertEqual(r['rows'][0]['draft_proposed_accepted_delta'],[120,80])
        self.assertEqual(r['rows'][0]['expert_hit_miss_delta'],[80,20])
        self.assertEqual(r['rows'][0]['effective_loop_passes'],1)
        self.assertEqual(r['rows'][0]['decode_tps'],125)
        self.assertEqual(r['rows'][0]['prefill_uncached_tps'],312)
        self.assertNotIn('never include',json.dumps(r,ensure_ascii=False))
        self.assertNotIn('local_path_never_copy',json.dumps(r,ensure_ascii=False))
        self.assertNotIn('Fixture output.',json.dumps(r,ensure_ascii=False))
        candidate=copy.deepcopy(r)
        for row in candidate['rows']: row['decode_tps']*=1.1
        c=bench.compare(r,candidate)
        self.assertEqual(c['matched_count'],10)
        self.assertAlmostEqual(c['paired_speed_ratios_median'],1.1)
        candidate['rows'][0]['completion_tokens']=15
        c=bench.compare(r,candidate)
        self.assertFalse(next(x for x in c['paired_rows'] if x['case']=='design' and not x['repeat'])['exact_emitted_transcript_and_count_parity'])
        candidate['operator_identities_unverified']['weights_sha256']=['8'*64]
        with self.assertRaises(bench.Invalid):bench.compare(r,candidate)
    def test_repeated_id_is_rejected(self):
        # A replaying local fixture repeats the prior response via its status counter only.
        original=Mock.do_POST
        def replay(handler):
            handler.server.n=0
            return original(handler)
        Mock.do_POST=replay
        try:
            p,r=self.cli('--case','design','--reps','2')
            self.assertEqual(p.returncode,2)
            self.assertIn('request ID repeated',r['rows'][-1]['rejected'])
        finally:
            Mock.do_POST=original
    def test_refuse_redirect(self):
        self.server.redirect=True
        p,_=self.cli()
        self.assertEqual(p.returncode,2)
        self.assertEqual(self.server.queries,['/v1/models'])
    def test_incomplete_stream_only_one_attempt(self):
        self.server.truncated=True
        p,r=self.cli()
        self.assertEqual(p.returncode,2)
        self.assertEqual(self.server.n,1)
        self.assertIn('incomplete stream',r['rows'][0]['rejected'])
    def test_no_log_or_wrong_loop_yields_measurement_not_target(self):
        p,r=self.cli('--case','design','--reps','1','--loop-passes','3',log=False)
        self.assertEqual(p.returncode,0)
        self.assertFalse(r['summary']['target_100_protocol_met'])
        self.assertIsNone(r['rows'][0]['effective_loop_passes'])
        self.assertEqual(r['rows'][0]['decode_tps'],125)
    def test_fails_to_substitute_configured_1m_for_real_tokens(self):
        self.server.ctx=1_048_576;self.server.response=bench.needle(6,713)[1]
        q=json.loads(self.prof.read_text());q['launch_flags']['ctx']=self.server.ctx;self.prof.write_text(json.dumps(q))
        p,r=self.cli('--lane','long','--reps','1','--min-prompt-tokens','1000000','--filler-words','6')
        self.assertEqual(p.returncode,3)
        self.assertEqual(r['server']['declared_server_ctx'],1_048_576)
        self.assertEqual(r['rows'][0]['prompt_tokens'],320)
        self.assertFalse(r['rows'][0]['input_floor_met'])
        self.assertTrue(r['rows'][0]['quality_pass'])
    def test_run_does_not_overwrite_evidence_or_submit_a_request(self):
        self.output.write_text('{"keep": 42}')
        p,r=self.cli('--case','design','--reps','1')
        self.assertEqual(p.returncode,2)
        self.assertEqual(r,{'keep':42})
        self.assertEqual(self.server.n,0)
    def test_separate_scope_if_cache_is_warm(self):
        self.server.cc=312
        p,r=self.cli('--case','design','--reps','1')
        self.assertEqual(p.returncode,0)
        self.assertEqual(r['rows'][0]['decode_tps'],125)
        self.assertFalse(r['rows'][0]['cache_regime_met'])
        self.assertIsNone(r['summary']['cases']['design']['decode_tps_desc_median'])

if __name__=='__main__': unittest.main()
