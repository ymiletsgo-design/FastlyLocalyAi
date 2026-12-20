"""Small offline/loopback fixtures, never native throughput measurements."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import bench
import plateau
import ssd_1m as ssd


def h(s):
    return bench.sha(s.encode())


def capture(proof, proof_bytes):
    q = {'cold_request_sha256':proof['passes'][0]['request_id_sha256'],
         'warm_request_sha256':proof['passes'][1]['request_id_sha256'],
         'prefix_tokens':1_000_000, 'prefix_ids_sha256':h('token ids fixture')}
    c = {'schema':plateau.SCHEMA, 'source':ssd.TEST_SOURCE, 'proof_report_sha256':bench.sha(proof_bytes),
         'qualification':q, 'subject_sha256':proof['plateau_subject_sha256'], 'workload_sha256':h('workload'),
         'ctx':proof['server']['declared_server_ctx'],'layers':[3,7],'layout_layers':[3,7,11],
         'nvme_sector_bytes':512,'pages_per_block':proof['plateau_page_width'],
         'block_payload_bytes':3080 if proof['plateau_page_width']==1 else 6000,'planned_tokens':4096,'runs':[]}
    for i in range(10):
        c['runs'].append({
            'regime':plateau.REPS[i%2],'request_sha256':h(f'timed request {i}'),
            'session_sha256':h(f'timed session {i//2}'),'backing_sha256':h(f'file ID {i//2}'),
            'subject_sha256':c['subject_sha256'],'workload_sha256':c['workload_sha256'],'output_ids_sha256':h('output'),
            'prefix_ids_sha256':q['prefix_ids_sha256'],'prefill_ms':0.5 if i%2 else 1_000,
            'prompt_tokens':1_000_010,'cached_tokens':1_000_000 if i%2 else 0,'finish':'length',
            'done':True,'isolated':True,'no_proof_fences':True,'clock':'server_monotonic',
            'decode_boundary':'prefill-ended-to-clean-decode-return','start_barrier_outside_decode':True,
            'terminal_completion_tokens':4096,'terminal_decode_ms':64_000,'unbuffered':True,
            'device_read_source':'nvme_file_correlated_device_completion',
            'allocated_bytes':500_000*4096*c['pages_per_block'],
            'prefix_extents':[[3,0,250_000*c['pages_per_block']],
                              [7,((c['ctx']+3)//4)*c['pages_per_block'],250_000*c['pages_per_block']]],
            'taint':dict.fromkeys(plateau.TAINT,0),
            'samples':[{'ns':s*10**9,'tokens':s*64,'completed_read_bytes':s*80*c['pages_per_block']*ssd.PAGE,
                        'nvme_read_bytes':s*80*c['pages_per_block']*ssd.PAGE,'logical_misses':s*80,'vram_hits':s*1000,
                        'host_kv_hits':0,'kv_explicit_h2d_bytes':0,'kv_mapped_stage_bytes':s*80*c['block_payload_bytes'],
                        'expert_host_fetch_bytes':s*1024} for s in range(65)],
        })
        c['runs'][-1]['prefix_extent_sha256']=plateau.extent_manifest(bench,c['runs'][-1],c)
    return c


def proof_fixture():
    p = {'schema':'fastlylocalyai.ssd1m.v1','status':'synthetic_only','hardware_independently_verified':False,
         'plateau_subject_sha256':h('model/executable/settings'),'plateau_page_width':1,
         'server':{'declared_server_ctx':1_048_576},'input_sha256':h('qualification prompt'),'passes':[]}
    for i,r in enumerate(plateau.REPS):
        p['passes'].append({'regime':r,'canaries_exact':True,'engine_proof_correlated':True,'finish':'stop',
                            'input_sha256':p['input_sha256'],'prompt_tokens':1_000_004,'cached_tokens':999_950 if i else 0,
                            'request_id_sha256':h('proof:'+r),'effective_loop_passes':1,
                            'trace':{'source':ssd.TEST_SOURCE,'session_sha256':h('proof session'),
                                     'plateau_prefix':{'tokens':1_000_000,'ids_sha256':h('token ids fixture'),
                                                       'qsa_active':[3,7],'qsa_layout':[3,7,11]},
                                     'token_offsets':[100,500_000,999_005],
                                     'memory':{'working_set_peak_bytes':16,'device_vram_peak_bytes':4,'device_vram_total_bytes':8},
                                     'start':{'read_pages':i,'write_pages':i,'errors':0},
                                     'end':{'read_pages':i+1,'write_pages':i+1,'errors':0},
                                     'prefill_io':{'read_bytes':0,'write_bytes':4096},
                                     'decode_io':{'read_bytes':4096,'write_bytes':0}}})

    return p


class PlateauTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        loc = Path(tmp.name)
        self.proof_path, self.capture_path = loc/'report.json',loc/'timed.json'
        self.p = proof_fixture()

    def save(self):
        p_raw = bench.canonical(self.p)
        self.proof_path.write_bytes(p_raw)
        return capture(self.p,p_raw)

    def verify(self,c):
        self.capture_path.write_bytes(bench.canonical(c))
        a = type('Args',(),{'proof':self.proof_path,'capture':self.capture_path})
        return plateau.run(a,bench)

    def test_cli_and_synthetic_never_pass(self):
        c = self.save()
        self.capture_path.write_bytes(bench.canonical(c))
        r = subprocess.run([sys.executable,'-B',str(Path(__file__).with_name('bench.py')),'ssd-plateau',
                            '--proof',str(self.proof_path),'--capture',str(self.capture_path)],
                           capture_output=True,text=True,timeout=10)
        self.assertEqual(r.returncode,4,r.stderr)
        out = json.loads(r.stdout)
        self.assertFalse(out['target_verified'])
        self.assertEqual(out['status'],'synthetic_only')
        self.assertTrue(out['all_windows_arithmetic_at_target'])
        self.assertEqual(out['by_regime']['warm_prefix']['minimum_window_tps']['min'],64)
        self.assertEqual(out['runs'][0]['per_output_token']['completed_read_bytes'],5120)
        self.assertEqual(out['runs'][0]['read_amplification']['file_bytes_over_requested_kv_payload_including_rereads'],4096/3080)
        self.assertNotIn(c['workload_sha256'],r.stdout)
        self.assertNotIn(str(self.proof_path),r.stdout)

    def test_native_shaped_never_passes_and_uses_two_page_width(self):
        self.p['status']='capture_join_consistent_native_unverified'
        self.p['plateau_page_width']=2
        for i,r in enumerate(self.p['passes']):
            r['trace']['source']=ssd.NATIVE_SOURCE
            r['trace']['start'].update(read_pages=2*i,write_pages=2*i)
            r['trace']['end'].update(read_pages=2*(i+1),write_pages=2*(i+1))
            r['trace']['prefill_io']['write_bytes']=8192
            r['trace']['decode_io']['read_bytes']=8192
        c=self.save()
        c['source']=plateau.NATIVE
        out,rc=self.verify(c)
        self.assertEqual((out['status'],rc),('plateau_capture_native_unverified',4))
        self.assertFalse(out['hardware_independently_verified'])
        self.assertFalse(out['target_verified'])

    def test_bursts_or_cache_only_do_not_count(self):
        for bad in ('stall','tail_stall','cache_only','file_only'):
            with self.subTest(bad=bad):
                c=self.save(); v=c['runs'][0]['samples']
                for s in v:
                    sec=s['ns']//plateau.NS
                    if bad=='stall' and 20<=sec<30: s['tokens']=20*64
                    if bad=='tail_stall' and sec>=54: s['tokens']=4096
                    if bad in ('cache_only','file_only') and sec>=24: s['nvme_read_bytes']=24*80*4096
                    if bad=='cache_only' and sec>=24:
                        s['completed_read_bytes']=s['nvme_read_bytes'];s['logical_misses']=24*80
                        s['kv_mapped_stage_bytes']=24*80*c['block_payload_bytes']
                out,_=self.verify(c)
                self.assertEqual(out['runs'][0]['total_decode_tps'],64)
                self.assertFalse(out['all_windows_arithmetic_at_target'])

    def test_irregular_clock_uses_lower_bounds_not_interpolation(self):
        c=self.save()
        for row in c['runs']:
            row['samples'][10]['ns']+=500_000_000
        out,_=self.verify(c)
        self.assertEqual(out['runs'][0]['lower_bound_10s_tps']['min'],57.6)

    def test_missing_or_inconsistent_evidence(self):
        baseline=self.save()
        for target,key,value in (
            ('all','proof_report_sha256',h('wrong')),('all','subject_sha256',h('wrong')),('all','layers',[3,3]),
            ('all','source',plateau.NATIVE),('all','pages_per_block',2),('all','runs',[]),('all','nvme_sector_bytes',True),
            ('all','layers',[3]),('all','layout_layers',[3,7]),
            ('join','cold_request_sha256',h('wrong')),('join','prefix_tokens',999_996),
            ('run','prefix_extents',[[3,0,250_000],[7,262_144,249_999]]),('run','allocated_bytes',10),
            ('run','prefix_extent_sha256',h('wrong extent digest')),
            ('run','cached_tokens',999_999),('run','clock','client_sse'),('run','no_proof_fences',False),
            ('run','done',False),('run','unbuffered',False),('run','output_ids_sha256',h('different output')),
            ('run','terminal_decode_ms',4),('run','terminal_completion_tokens',False),
            ('run','backing_sha256',h('different file')),('run','request_sha256',baseline['runs'][0]['request_sha256']),
            ('run','taint',dict.fromkeys(plateau.TAINT,1)),('sample','completed_read_bytes',1),
            ('sample','tokens',True),('sample','ns',0),('sample','kv_mapped_stage_bytes',10**9)
        ):
            with self.subTest(key=key):
                c=copy.deepcopy(baseline)
                objs={'all':c,'join':c['qualification'],'run':c['runs'][1],'sample':c['runs'][1]['samples'][5]}
                objs[target][key]=value
                with self.assertRaises((ssd.EvidenceError,bench.Invalid)):
                    self.verify(c)

    def test_independent_lba_alignment_and_one_page_window_floor(self):
        c=self.save()
        for row in c['runs']:
            for sec,s in enumerate(row['samples']):
                s['nvme_read_bytes']=sec
        with self.assertRaisesRegex(ssd.EvidenceError,'LBA sectors'):
            self.verify(c)
        for row in c['runs']:
            for sec,s in enumerate(row['samples']):
                s['nvme_read_bytes']=(sec//4)*512
        out,_=self.verify(c)
        self.assertFalse(out['all_windows_arithmetic_at_target'])

    def test_qualification_read_page_width_rejects_odd_phases(self):
        self.p['plateau_page_width']=2
        c=self.save()
        with self.assertRaisesRegex(ssd.EvidenceError,'qualification completed I/O'):
            self.verify(c)

    def test_incomplete_qualification_no_prefix_or_memory_or_io(self):
        for key in ('plateau_prefix','memory','decode_io','token_offsets'):
            with self.subTest(key=key):
                self.p=proof_fixture()
                del self.p['passes'][1]['trace'][key]
                c=self.save()
                # Public CLI handles malformed proof files without assertions.
                self.capture_path.write_bytes(bench.canonical(c))
                r=subprocess.run([sys.executable,'-B',str(Path(__file__).with_name('bench.py')),'ssd-plateau',
                                  '--proof',str(self.proof_path),'--capture',str(self.capture_path)],
                                 capture_output=True,text=True,timeout=10)
                self.assertEqual(r.returncode,2,r.stderr)
                self.assertNotIn('Traceback',r.stderr)
        self.p=proof_fixture();self.p['passes'][1]['trace']['plateau_prefix']['ids_sha256']=h('mismatched ids')
        c=self.save()
        with self.assertRaisesRegex(ssd.EvidenceError,'observed #7'):
            self.verify(c)

    def test_no_proof_session_or_cold_file_reuse(self):
        c=self.save()
        for row in c['runs'][2:4]:
            row['backing_sha256']=c['runs'][0]['backing_sha256']
            row["prefix_extent_sha256"]=plateau.extent_manifest(bench,row,c)
        with self.assertRaisesRegex(ssd.EvidenceError,'fresh backing'):
            self.verify(c)
        c=self.save()
        for row in c['runs'][:2]:
            row['session_sha256']=self.p['passes'][0]['trace']['session_sha256']
        with self.assertRaisesRegex(ssd.EvidenceError,'session collision'):
            self.verify(c)
