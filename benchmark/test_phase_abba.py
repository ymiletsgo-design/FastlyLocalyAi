"""Only in-memory synthetic data. Zero native/model, external command, file or network use."""
import copy
import unittest

from bench import Invalid, canonical, sha
import phase_abba as a


def digest(s):
    return sha(s.encode())


def phase(i, cap, wall, graph):
    return dict(schema='strata.bench.decode_phase.v1', scope='single_cuda_part_bench_caller_thread',
                prompt_tokens=300, rep_zero_based=i, returned_output_tokens=cap, decode_wall_ns=wall,
                cuda_wait_completed_calls=1, cuda_wait_host_inclusive_ns=2,
                graph_captures_started=0, cached_graph_launch_submissions=int(graph),
                eager_host_submissions=None if graph else dict.fromkeys(a.SUBS, 2),
                gpu_phase_durations_ns=None, all_host_wait_ns=None)


def s(stat):
    return dict(min=stat[0], mean=stat[1], max=stat[2])


def fixture():
    # 7-second and 1.75-second returned intervals for 7 tokens: rates 1 and 4, not 2.5 by time weighting.
    # B is 2x faster, but the analyzer must NOT infer real performance from this fixture.
    cfg = {k: digest('predeclared:' + k) for k in a.PINS}
    plan = dict(cfg, pp=300, tg=7, reps=2, no_graph_value=None)
    m = dict(schema='fastly.phase-capture-map.v1', candidate_flag=a.FLAG, plan=plan, runs=[])
    samples = []
    for i, flag in enumerate(a.ORDER):
        q = int(flag is not None) + 1
        config = dict(cfg, probe_value='1', cuda_sync_value=None, no_graph_value=None, candidate_value=flag)
        rec = dict(schema='strata.bench.v1', unix_time=410 + 100*i, backend='cuda', backend_arg='cuda',
                   device=[0], model=dict(name='tiny.gguf', path='tiny.gguf'), ctx=1024, chunk=128, kv='f16',
                   mtp=0, tg=7, reps=2, drafts=dict(made=0, accepted=0),
                   results=[dict(pp=300, prefill_tok_s=s((10,20,30)), decode_tok_s=s((q,2.5*q,4*q)))])
        stderr = [phase(0,7,7_000_000_000//q,False),phase(1,7,1_750_000_000//q,True)]
        m['runs'].append(dict(owner_instance_sha256=digest('proc'+str(i)),
             start_mono_ns=(i+1)*20_000_000_000, end_mono_ns=(i+1)*20_000_000_000+12_000_000_000,
             start_unix_s=400+i*100, end_unix_s=415+i*100, exit_code=0, configuration=config))
        samples.append((rec,stderr))
    return m, samples


def wire(m, samples):
    raw = []
    for run, (r,ps) in zip(m['runs'], samples):
        f = canonical(r)+b'\n'
        e = b'ordinary line\n'+b''.join(a.PREFIX+canonical(p)+b'\n' for p in ps)
        raw.append((f,e)); run.update(json_sha256=sha(f),stderr_sha256=sha(e))
    return raw


def run(m, raw, plan=..., capture=...):
    j=canonical(m)
    return a.analyze(j, raw, trusted_plan_sha256=sha(canonical(m['plan'])) if plan is ... else plan,
                     trusted_manifest_sha256=sha(j) if capture is ... else capture)


class PhaseTest(unittest.TestCase):
    def test_synthetic_labels_rates_and_nulls(self):
        m, samples=fixture(); result=run(m,wire(m,samples))
        self.assertEqual(4,len(result['runs']))
        self.assertEqual(['A','B','B','A'],[r['arm'] for r in result['runs']])
        self.assertAlmostEqual(result['stock_returned_tokens_per_decode_second'],1.6)
        self.assertAlmostEqual(result['candidate_returned_tokens_per_decode_second'],3.2)
        self.assertAlmostEqual(result['candidate_over_stock_instrumented'],2.)
        for k in ('gpu_phase_durations_ns','all_host_wait_ns','instrumentation_overhead_ns'):
            self.assertIsNone(result[k])
        for k in ('native_verified_here','candidate_branch_verified','token_identity_or_quality_verified'):
            self.assertIs(result[k],False)
        for r in result['runs']:
            self.assertIsNone(r['repetitions'][1]['eager_host_submissions'])
            self.assertEqual(2,r['repetitions'][0]['eager_host_submissions']['attn_merge'])
        self.assertNotIn(b'tiny',canonical(result)); self.assertNotIn(m['plan']['binary_sha256'].encode(),canonical(result))

    def test_eager_single_repeat_decimal_tie_and_crlf(self):
        m,samples=fixture();m['plan'].update(reps=1,no_graph_value='1')
        for i,(r,ps) in enumerate(samples):
            m['runs'][i]['configuration']['no_graph_value']='1'
            del ps[1:]
            # 7 / 5.6 = 1.25; the Rust formatter ties to even (1.2, not 1.3).
            ps[0]['decode_wall_ns']=5_600_000_000
            r.update(reps=1,mtp=2,drafts=dict(made=3,accepted=1))
            r['results'][0].update(prefill_tok_s=s((10,10,10)),decode_tok_s=s((1.2,1.2,1.2)),
                expert=dict(bytes_per_token=8192,mb_per_token=0.,gb_per_s=0.,at_decode_tok_s=1.2))
            r['expert']=dict(hit_rate_pct=87.5,misses=2,swaps=1,resident=8,total=16,bytes_per_token=8192,mb_per_token=0.)
        raw=wire(m,samples)
        for i,(f,stderr) in enumerate(raw):
            crlf=stderr.replace(b'\n',b'\r\n');raw[i]=(f,crlf);m['runs'][i]['stderr_sha256']=sha(crlf)
        self.assertAlmostEqual(run(m,raw)['stock_returned_tokens_per_decode_second'],1.25)
        samples[0][0]['results'][0]['decode_tok_s']=s((1.3,1.3,1.3))
        with self.assertRaises(Invalid): run(m,wire(m,samples))
        samples[0][0]['results'][0]['decode_tok_s']=s((1.2,1.2,1.2))
        samples[0][1][0].update(graph_captures_started=1,eager_host_submissions=None)
        with self.assertRaises(Invalid): run(m,wire(m,samples))

    def test_capture_boundary_and_external_plan(self):
        m,samples=fixture(); raw=wire(m,samples)
        for bad in (None,'',sha(b'other')):
            with self.assertRaises((Invalid,TypeError)): run(m,raw,capture=bad)
            with self.assertRaises((Invalid,TypeError)): run(m,raw,plan=bad)
        # Missing pins cannot be filled from the files. Self-consistent but different input/fingerprint
        # across EVERY run must still disagree with the independently approved plan.
        original_plan=sha(canonical(m['plan']))
        for runrow in m['runs']: runrow['configuration']['weights_set_sha256']=digest('other')
        m['plan']['weights_set_sha256']=digest('other')
        with self.assertRaises(Invalid): run(m,raw,plan=original_plan)
        raw[0]=(raw[0][0],raw[1][1])
        with self.assertRaises(Invalid): run(m,raw)
        with self.assertRaises(TypeError): a.analyze(canonical(m),raw)

    def test_manifest_corruption(self):
        changes=[
            lambda m:m.update(candidate_flag='UNREVIEWED'),
            lambda m:m['runs'].pop(),
            lambda m:m['runs'][1].update(owner_instance_sha256=m['runs'][0]['owner_instance_sha256']),
            lambda m:m['runs'][1].update(start_mono_ns=m['runs'][0]['end_mono_ns']-1),
            lambda m:m['runs'][3].update(end_mono_ns=m['runs'][3]['start_mono_ns']+10),
            lambda m:m['runs'][1].update(start_unix_s=599),
            lambda m:m['runs'][0].update(exit_code=False),
            lambda m:m['runs'][0].update(exit_code=1),
            lambda m:m['runs'][0]['configuration'].update(candidate_value='0'),
            lambda m:m['runs'][1]['configuration'].update(candidate_value=None),
            lambda m:m['runs'][0]['configuration'].update(cuda_sync_value='0'),
            lambda m:m['runs'][1]['configuration'].update(probe_value=None),
            lambda m:m['runs'][1]['configuration'].update(no_graph_value='1'),
            lambda m:m['plan'].update(reps=1),
        ]
        for k in a.PINS: changes.append(lambda m,k=k:m['runs'][2]['configuration'].update({k:digest('different')}))
        for change in changes:
            m,samples=fixture();raw=wire(m,samples);change(m)
            with self.subTest(change=change), self.assertRaises(Invalid): run(m,raw)

    def test_stale_join_and_rounding_is_not_a_witness(self):
        m,samples=fixture();raw=wire(m,samples)
        # Same count and a different underlying wall still round to exactly the same engine rate.
        # Swapping in those bytes without the owner's corresponding capture digest is refused.
        fake=list(raw);ps=copy.deepcopy(samples);ps[0][1][0]['decode_wall_ns']+=10
        fake[0]=wire(copy.deepcopy(m),ps)[0]
        with self.assertRaises(Invalid): run(m,fake)
        # Two alleged processes, same results AND same stderr under self-consistent header.
        m,samples=fixture();samples[3]=samples[0]
        m['runs'][3].update(start_unix_s=400,end_unix_s=415)
        with self.assertRaises(Invalid): run(m,wire(m,samples))

    def test_malformed_or_wrong_native_phase(self):
        changes=[
            lambda p:p.pop(), lambda p:p.reverse(), lambda p:p.append(copy.deepcopy(p[1])),
            lambda p:p[0].pop('decode_wall_ns'), lambda p:p[0].update(rep_zero_based=False),
            lambda p:p[1].update(prompt_tokens=299),lambda p:p[1].update(returned_output_tokens=6),
            lambda p:p[0].update(decode_wall_ns=0),lambda p:p[0].update(decode_wall_ns=3_000_000_000),
            lambda p:p[0].update(scope='gpu'),lambda p:p[0].update(schema='v2'),
            lambda p:p[0].update(cuda_wait_completed_calls=0),lambda p:p[0].update(cuda_wait_host_inclusive_ns=9_000_000_000),
            lambda p:p[0].update(cuda_wait_host_inclusive_ns=0.1),lambda p:p[0].update(gpu_phase_durations_ns=0),
            lambda p:p[0].update(all_host_wait_ns=0),lambda p:p[1].update(eager_host_submissions={}),
            lambda p:p[0].update(eager_host_submissions=None),lambda p:p[0]['eager_host_submissions'].pop('qsa_select'),
            lambda p:p[0]['eager_host_submissions'].update(qsa_select=True),
            lambda p:p[1].update(cached_graph_launch_submissions=0,eager_host_submissions=dict.fromkeys(a.SUBS,0)),
        ]
        for change in changes:
            m,samples=fixture();change(samples[2][1])
            with self.subTest(change=change), self.assertRaises(Invalid): run(m,wire(m,samples))

    def test_wrong_native_record_or_reused_config(self):
        changes=[
            lambda r:r.update(schema='fastly.synthetic.fixture'),lambda r:r.pop('backend_arg'),
            lambda r:r.update(backend='cpu'),lambda r:r.update(device=[0,1]),lambda r:r.update(device=[False]),
            lambda r:r.update(tg=8),lambda r:r.update(reps=3),lambda r:r.update(ctx=306),lambda r:r.update(chunk=64),
            lambda r:r.update(unix_time=1),lambda r:r.update(kv='q8'),lambda r:r.update(mtp=1),
            lambda r:r['model'].update(name='other'),lambda r:r['model'].update(name='other',path='other'),
            lambda r:r.update(drafts=dict(made=0,accepted=1)),lambda r:r['results'].append(r['results'][0]),
            lambda r:r['results'][0].update(pp=600),lambda r:r['results'][0].update(decode_tok_s=s((2,2,2))),
            lambda r:r['results'][0]['prefill_tok_s'].update(min=30),lambda r:r['results'][0]['prefill_tok_s'].update(max=30.01),
            lambda r:r['results'][0]['decode_tok_s'].update(mean=False),
        ]
        for change in changes:
            m,samples=fixture();change(samples[2][0])
            with self.subTest(change=change), self.assertRaises(Invalid): run(m,wire(m,samples))

    def test_raw_json_parser_and_stderr_bounds(self):
        for field in ('record','stderr'):
            for transform in (lambda b:b.replace(b'"schema":',b'"schema":"x","schema":',1),
                              lambda b:b[:-1], lambda b:b[:40], lambda b:b + b' ' * (1024*1024+1),
                              lambda b:b.replace(b'"tg":7',b'"tg":NaN') if field=='record' else b.replace(b'"decode_wall_ns":',b'"decode_wall_ns":1e999,"old":',1)):
                m,samples=fixture();raw=wire(m,samples);i=int(field=='stderr')
                pair=list(raw[0]);pair[i]=transform(pair[i]);raw[0]=tuple(pair)
                m['runs'][0][('json_sha256','stderr_sha256')[i]]=sha(pair[i])
                with self.subTest(field=field,transform=transform), self.assertRaises(Invalid): run(m,raw)
        m,samples=fixture();raw=wire(m,samples);raw[0]=(raw[0][0],b'x decode_phase_receipt {}\n'+raw[0][1])
        m['runs'][0]['stderr_sha256']=sha(raw[0][1])
        with self.assertRaises(Invalid): run(m,raw)

    def test_graph_counts_each_component_and_repetition_condition_the_ratio(self):
        for cap_count, replay_count in ((4,0),(1,1),(0,2),(4,7)):
            m,samples=fixture()
            for i in (1,2):
                samples[i][1][1].update(graph_captures_started=cap_count,cached_graph_launch_submissions=replay_count)
            with self.subTest(counts=(cap_count,replay_count)), self.assertRaises(Invalid):
                run(m,wire(m,samples))
        # Equal aggregates are not enough either. Capture/replay must match at the same ordinal.
        m,samples=fixture()
        for i,(_,ps) in enumerate(samples):
            for j in (0,1):
                c=int((j==0) != (i in (1,2)))
                ps[j].update(graph_captures_started=c,cached_graph_launch_submissions=1-c,eager_host_submissions=None)
        with self.assertRaises(Invalid): run(m,wire(m,samples))
        # A true mixed capture+replay on every corresponding arm still yields a diagnostic.
        for _,ps in samples:
            for j in (0,1):
                ps[j].update(graph_captures_started=j+2,cached_graph_launch_submissions=4-j)
        result=run(m,wire(m,samples))
        self.assertEqual(2.0,result['candidate_over_stock_instrumented'])
        self.assertIsNone(result['runs'][2]['repetitions'][1]['eager_host_submissions'])

    def test_zero_rounding_is_not_zero_wall_or_zero_output(self):
        m,samples=fixture();m['plan'].update(tg=1,reps=1)
        for i,(r,ps) in enumerate(samples):
            del ps[1:];ps[0].update(returned_output_tokens=1,decode_wall_ns=25_000_000_000)
            r.update(tg=1,reps=1)
            r['results'][0].update(decode_tok_s=s((0.0,0.0,0.0)),prefill_tok_s=s((0.0,0.0,0.0)))
            m['runs'][i].update(start_mono_ns=(i+1)*40_000_000_000,end_mono_ns=(i+1)*40_000_000_000+30_000_000_000,
                                end_unix_s=430+i*100)
        result=run(m,wire(m,samples))
        self.assertEqual(0.04,result['stock_returned_tokens_per_decode_second'])
        self.assertEqual(1.0,result['candidate_over_stock_instrumented'])
        for bad in (-0.0, -0.1, 0.1, False):
            with self.subTest(bad=bad), self.assertRaises(Invalid):
                wrong=copy.deepcopy(samples);wrong[0][0]['results'][0]['decode_tok_s']=s((bad,bad,bad));run(m,wire(m,wrong))
        for field,value in (('decode_wall_ns',0),('decode_wall_ns',5_000_000_000),('returned_output_tokens',0)):
            with self.subTest(field=field,value=value), self.assertRaises(Invalid):
                wrong=copy.deepcopy(samples);wrong[0][1][0][field]=value;run(m,wire(m,wrong))
