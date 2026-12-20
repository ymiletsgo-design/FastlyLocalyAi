"""Offline-only million-token NVMe plateau evidence gate; not a native collector."""
from bisect import bisect_right
from pathlib import Path
from statistics import median

import ssd_1m as ssd

SCHEMA = 'fastlylocalyai.ssd1m.plateau.capture.v1'
REPORT = 'fastlylocalyai.ssd1m.plateau.v1'
NATIVE = 'windows-nvme-plateau-v1'
PAIR_COUNT = 5
TARGET = 50
NS = 10**9
WINDOW = 10 * NS
MIN_DURATION = 60 * NS
MAX_GAP = 2 * NS
MAX_CAPTURE = 8 * 1024**2
REPS = ('cold_prefix', 'warm_prefix')
FIELDS = ('ns', 'tokens', 'completed_read_bytes', 'nvme_read_bytes', 'logical_misses',
          'vram_hits', 'host_kv_hits', 'kv_explicit_h2d_bytes', 'kv_mapped_stage_bytes',
          'expert_host_fetch_bytes')
TAINT = ssd.ENGINE_TAINT + ('counter_dropped_samples', 'device_trace_lost_events')


def configure(p):
    p.add_argument('--proof', type=Path, required=True, help='Existing exact #7-style corroboration report')
    p.add_argument('--capture', type=Path, required=True, help='Existing separate plateau capture; no native collector supplied')


def shape(x, keys, message):
    ssd.need(type(x) is dict and set(x) == set(keys), message)
    return x


def digest(core, value):
    ssd.need(type(value) is str and core.HEX.fullmatch(value) is not None, 'expected a SHA-256 evidence identifier')
    return value


def positive(v, lo, hi, name):
    ssd.need(type(v) is int and lo <= v <= hi, f'invalid {name}')
    return v


def milliseconds(v, name):
    ssd.need(type(v) in (float,int) and 0 <= v <= 24*60*60*1000, f'invalid {name}')
    return float(v)


def file_json(path, limit):
    with path.open('rb') as f:
        blob = f.read(limit+1)
    ssd.need(0 < len(blob) <= limit, 'missing or oversized plateau evidence file')
    return blob, ssd.strict_trace_json(blob)


def check_proof(p, join, core, source):
    shape(join, ('cold_request_sha256','warm_request_sha256','prefix_tokens','prefix_ids_sha256'), 'incomplete qualification join')
    expected = 'synthetic_only' if source == ssd.TEST_SOURCE else 'capture_join_consistent_native_unverified'
    ssd.need(type(p) is dict and p.get('schema') == 'fastlylocalyai.ssd1m.v1' and p.get('status') == expected
             and p.get('hardware_independently_verified') is False, 'need a separate complete #7 capture, not HTTP-only')
    prefix = positive(join['prefix_tokens'],ssd.FLOOR,2**30,'active prefix length')
    ssd.need(prefix % 4 == 0, 'active prefix must end at a complete four-token block')
    digest(core,join['prefix_ids_sha256'])
    rows = p.get('passes')
    ssd.need(type(rows) is list and len(rows) == 2, 'missing #7 cold/warm proof pair')
    input_hash = digest(core,p['input_sha256'])
    ids, sessions = set(), set()
    pages = positive(p.get('plateau_page_width'),1,2,'qualification block page width')
    proof_read = 0
    previous = None
    for regime,row,key in zip(REPS,rows,('cold_request_sha256','warm_request_sha256')):
        ssd.need(type(row) is dict and row.get('regime') == regime and row.get('canaries_exact') is True
                 and 'rejected' not in row and row.get('engine_proof_correlated') is True
                 and row.get('finish') == 'stop' and row.get('input_sha256') == input_hash,
                 'unqualified #7 proof pass')
        prompt = positive(row['prompt_tokens'],prefix,2**30,'qualification prompt length')
        cached = positive(row['cached_tokens'],0,prompt,'qualification cached tokens')
        ssd.need((previous is None and cached == 0) or (previous is not None and
                 cached*10 >= prompt*9 and rows[0]['prompt_tokens'] == prompt
                 and rows[0]['effective_loop_passes'] == row['effective_loop_passes']),
                 'qualification replay, changed prefix count/loop, or invalid cold/warm reuse')
        positive(row['effective_loop_passes'],1,3,'qualification loop passes')
        req = digest(core,join[key])
        ssd.need(req == row['request_id_sha256'], 'qualification request does not match #7 proof')
        ids.add(req)
        trace = row['trace']
        sessions.add(digest(core, trace['session_sha256']))
        ssd.need(trace['source'] == (ssd.TEST_SOURCE if source == ssd.TEST_SOURCE else ssd.NATIVE_SOURCE),
                 'qualification and timed capture origin disagree')
        actual = ssd.plateau_prefix(trace.get('plateau_prefix'),prompt)
        ssd.need(actual['tokens'] == prefix and actual['ids_sha256'] == join['prefix_ids_sha256']
                 and (previous is None or actual == actual_first),
                 'timed prefix or layer inventory does not match observed #7 captures')
        if previous is None:
            actual_first = actual
        memory = ssd.ints(trace['memory'],('working_set_peak_bytes','device_vram_peak_bytes','device_vram_total_bytes'),
                          'missing qualification memory measurements')
        ssd.need(memory['working_set_peak_bytes'] > 0 and
                 0 < memory['device_vram_peak_bytes'] <= memory['device_vram_total_bytes'],
                 'invalid qualification RAM/VRAM')
        offsets = trace['token_offsets']
        ssd.need(type(offsets) is list and len(offsets) == 3 and all(type(i) is int for i in offsets)
                 and 0 <= offsets[0]*100 <= prompt*2 and prompt*45 <= offsets[1]*100 <= prompt*55
                 and prompt*98 <= offsets[2]*100 < prompt*100
                 and (previous is None or offsets == rows[0]['trace']['token_offsets']),
                 'missing or inconsistent qualification token offsets')
        start = ssd.ints(trace['start'],ssd.SNAPSHOT,'missing qualification start snapshot')
        end = ssd.ints(trace['end'],ssd.SNAPSHOT,'missing qualification end snapshot')
        pf = ssd.ints(trace['prefill_io'],('read_bytes','write_bytes'),'missing qualification prefill I/O')
        dec = ssd.ints(trace['decode_io'],('read_bytes','write_bytes'),'missing qualification decode I/O')
        ssd.need(start['errors'] == end['errors'] == 0 and (previous is None or start == previous)
                 and (previous is not None or pf['write_bytes'] > 0)
                 and all(pf[k]%(ssd.PAGE*pages) == dec[k]%(ssd.PAGE*pages) == 0 and
                         pf[k]+dec[k] == (end[f'{op}_pages']-start[f'{op}_pages'])*ssd.PAGE
                         for op,k in [('read','read_bytes'),('write','write_bytes')]),
                 'missing or inconsistent qualification completed I/O')
        proof_read += pf['read_bytes']+dec['read_bytes']
        previous = end
    ssd.need(proof_read > 0, 'qualification only shows writes, not readback')
    ssd.need(len(ids) == 2 and len(sessions) == 1, 'duplicated proof request or separate proof sessions')
    return prefix,ids,sessions,actual_first


def extent_manifest(core, r, context):
    return core.sha(core.canonical({
        'backing_sha256':r['backing_sha256'], 'prefix_ids_sha256':r['prefix_ids_sha256'],
        'prefix_extents':r['prefix_extents'],
        'ctx':context['ctx'], 'pages_per_block':context['pages_per_block'],
    }))


def check_run(r, context, core):
    shape(r, ('regime','request_sha256','session_sha256','subject_sha256','workload_sha256','output_ids_sha256',
              'prefix_ids_sha256','backing_sha256','prefill_ms','prompt_tokens','cached_tokens',
              'finish','done','isolated','no_proof_fences','clock','decode_boundary','start_barrier_outside_decode',
              'terminal_completion_tokens','terminal_decode_ms','unbuffered','device_read_source',
              'allocated_bytes','prefix_extent_sha256','prefix_extents','taint','samples'), 'incomplete timed plateau run')
    for k in ('request_sha256','session_sha256','backing_sha256','subject_sha256','workload_sha256',
              'output_ids_sha256','prefix_ids_sha256','prefix_extent_sha256'):
        digest(core,r[k])
    for key in ('subject_sha256','workload_sha256'):
        ssd.need(r[key] == context[key], 'timed build/settings or workload differs')
    n = context['planned_tokens']
    prefix = context['qualification']['prefix_tokens']
    ssd.need(r['prefix_ids_sha256'] == context['qualification']['prefix_ids_sha256'], 'timed active prefix IDs differ')
    p = positive(r['prompt_tokens'],prefix,context['ctx']-n,'timed prompt token count')
    cache = positive(r['cached_tokens'],0,p,'timed cached token count')
    pf = milliseconds(r['prefill_ms'],'prefill_ms')
    if r['regime'] == 'cold_prefix':
        ssd.need(cache == 0 and pf > 0, 'cold does not mean a fresh full prefill')
    else:
        ssd.need(cache >= prefix, 'warm pass did not reuse the complete active prefix')
    ssd.need(r['finish'] == 'length' and all(r[k] is True for k in
             ('done','isolated','no_proof_fences','start_barrier_outside_decode','unbuffered'))
             and r['device_read_source'] == 'nvme_file_correlated_device_completion'
             and r['clock'] == 'server_monotonic'
             and r['decode_boundary'] == 'prefill-ended-to-clean-decode-return',
             'timed run needs clean terminal usage, dedicated slot and no diagnostic fences')
    pages = context['pages_per_block']
    pages_per_layer = ((context['ctx']+3)//4)*pages
    prefix_pages = (prefix//4)*pages
    expected_extents = [[layer,ordinal*pages_per_layer,prefix_pages]
                        for ordinal,layer in enumerate(context['layout_layers']) if layer in context['layers']]
    extents = r['prefix_extents']
    ssd.need(type(extents) is list and all(type(x) is list and len(x) == 3 and
             all(type(n) is int for n in x) for x in extents)
             and extents == expected_extents and extent_manifest(core,r,context) == r['prefix_extent_sha256']
             and type(r['allocated_bytes']) is int
             and len(extents)*prefix_pages*ssd.PAGE <= r['allocated_bytes'] < 2**63,
             'missing current, allocated backing for full prefix on every qualified QSA layer')
    ssd.need(not any(ssd.ints(r['taint'],TAINT,'invalid timed I/O or capture taint').values()),
             'timed decode shows errored, unsettled or incomplete capture')
    v = r['samples']
    ssd.need(type(v) is list and 31 <= len(v) <= 8192, 'missing bounded decode samples')
    prev = None
    for s in v:
        ssd.ints(s,FIELDS,'invalid cumulative decode sample')
        if prev is None:
            ssd.need(not any(s.values()), 'decode start must be rebased to zero')
        else:
            ssd.need(0 < s['ns']-prev['ns'] <= MAX_GAP
                     and all(s[k] >= prev[k] for k in FIELDS), 'counter reset or >2 s decode sample gap')
        ssd.need(s['nvme_read_bytes'] % context['nvme_sector_bytes'] == 0, 'NVMe bytes are not complete measured LBA sectors')
        ssd.need(s['completed_read_bytes'] == s['logical_misses']*pages*ssd.PAGE,
                 'completed decode reads do not match page width and logical misses')
        ssd.need(s['kv_mapped_stage_bytes'] <= s['logical_misses']*context['block_payload_bytes'],
                 'mapped staging payload exceeds matching SSD blocks')
        prev = s
    ssd.need(v[-1]['tokens'] == n and MIN_DURATION <= v[-1]['ns'] <= 2*60*60*NS,
             'too short, overlong, or missing real terminal output token total')
    terminal_ms = milliseconds(r['terminal_decode_ms'],'terminal_decode_ms')
    ssd.need(type(r['terminal_completion_tokens']) is int and r['terminal_completion_tokens'] == n
             and abs(terminal_ms - v[-1]['ns']/10**6) <= 100, 'decode trace disagrees with terminal usage or timings')
    out = {'prefill_ms':pf, 'prompt_tokens':p, 'cached_tokens':cache, 'completion_tokens':n,
           'decode_seconds':v[-1]['ns']/NS,'total_decode_tps':n*NS/v[-1]['ns']}
    clocks = [s['ns'] for s in v]
    windows = []
    def add_window(start, a, b):
        windows.append([start/NS, b['tokens']-a['tokens'],
                        b['completed_read_bytes']-a['completed_read_bytes'], b['nvme_read_bytes']-a['nvme_read_bytes']])

    for a in v:
        if a['ns']+WINDOW > clocks[-1]:
            break
        # The last observed sample at or before the right edge gives a lower
        # bound. Never interpolate tokens/bytes across an unsampled stall.
        b = v[bisect_right(clocks,a['ns']+WINDOW)-1]
        add_window(a['ns'],a,b)
    # Include the last full 10 s ending exactly at decode return. It can
    # begin between samples, so use the next checkpoint for a lower bound.
    tail_start = clocks[-1]-WINDOW
    if tail_start not in clocks:
        add_window(tail_start, v[bisect_right(clocks,tail_start)], v[-1])
    rates = [row[1]*NS/WINDOW for row in windows]
    device_live = all(row[2] >= ssd.PAGE and row[3] >= ssd.PAGE for row in windows)
    b = v[-1]
    out.update(window_count=len(rates), lower_bound_10s_tps=summary(rates),
               nvme_and_iocp_reads_in_every_sampled_window=device_live,
               windows=windows,
               total_counters={k:b[k] for k in FIELDS[2:]},
               per_output_token={k:b[k]/n for k in FIELDS[2:] if k.endswith('_bytes')})
    useful = b['logical_misses'] * context['block_payload_bytes']
    out['read_amplification'] = {
        'file_bytes_over_requested_kv_payload_including_rereads':b['completed_read_bytes']/useful if useful else None,
        'traced_device_bytes_over_file_completed_bytes':b['nvme_read_bytes']/b['completed_read_bytes'] if b['completed_read_bytes'] else None,
    }
    out['window_arithmetic_at_target'] = device_live and out['total_decode_tps'] >= TARGET and min(rates) >= TARGET
    return out


def summary(seq):
    return {'min':min(seq),'median':median(seq),'max':max(seq)}


def run(a,core):
    p_raw,proof = file_json(a.proof,ssd.TRACE_LIMIT*4)
    _,c = file_json(a.capture,MAX_CAPTURE)
    shape(c, ('schema','source','proof_report_sha256','qualification','subject_sha256','workload_sha256',
              'ctx','layers','layout_layers','pages_per_block','nvme_sector_bytes','block_payload_bytes','planned_tokens','runs'), 'unknown or incomplete plateau capture')
    ssd.need(c['schema'] == SCHEMA and c['source'] in (NATIVE,ssd.TEST_SOURCE), 'unknown plateau source')
    ssd.need(c['proof_report_sha256'] == core.sha(p_raw), 'timed capture is not pinned to these exact #7 report bytes')
    prefix,proof_ids,proof_sessions,observed = check_proof(proof,c['qualification'],core,c['source'])
    ssd.need(digest(core,c['subject_sha256']) == proof.get('plateau_subject_sha256'), 'timed build/settings do not match qualification')
    ctx = positive(c['ctx'],prefix+4096,2**30,'declared context')
    ssd.need(ctx == proof['server']['declared_server_ctx'], 'timed context differs from qualification')
    digest(core,c['workload_sha256'])
    ssd.need(ssd.qsa_layer_order(c['layers']) and ssd.qsa_layer_order(c['layout_layers'])
             and c['layers'] == observed['qsa_active'] and c['layout_layers'] == observed['qsa_layout'],
             'timed QSA layers do not match qualified active and backing-layout inventory')
    ssd.need(type(c['nvme_sector_bytes']) is int and c['nvme_sector_bytes'] in (512,4096),
             'missing measured NVMe logical sector size')
    pages = positive(c['pages_per_block'],1,2,'block page width')
    ssd.need(pages == proof.get('plateau_page_width'), 'timed page width differs from qualification')
    positive(c['block_payload_bytes'],1 if pages == 1 else ssd.PAGE+1,ssd.PAGE*pages,'useful block size')
    positive(c['planned_tokens'],4096,min(8192,ctx-prefix),'fixed completion length')
    runs = c['runs']
    ssd.need(type(runs) is list and len(runs) == 2*PAIR_COUNT, 'need five complete cold/warm plateau pairs')
    rows,backing,seen_timed_sessions = [],set(),set()
    request_ids = set(proof_ids)
    first = None
    for i,r in enumerate(runs):
        row = check_run(r,c,core)
        key = (r['session_sha256'],r['backing_sha256'])
        regime = REPS[i%2]
        ssd.need(r['regime'] == regime and r['request_sha256'] not in request_ids and key[0] not in proof_sessions,
                 'timed order or request replay, or proof/timed session collision')
        request_ids.add(r['request_sha256'])
        if i%2 == 0:
            ssd.need(key[0] not in seen_timed_sessions and key[1] not in backing, 'cold pair needs a new session and fresh backing')
            seen_timed_sessions.add(key[0]); backing.add(key[1])
            pair_key = key
        else:
            ssd.need(key == pair_key, 'warm run must keep the cold pair session and backing')
        parity = (r['prompt_tokens'],r['output_ids_sha256'])
        if first is None:
            first = parity
        ssd.need(parity == first, 'greedy completion IDs or prompt count changed across repeats')
        rows.append({'pair':i//2+1,'regime':regime,**row})
    return {'schema':REPORT, 'status':'synthetic_only' if c['source'] == ssd.TEST_SOURCE else 'plateau_capture_native_unverified',
            'hardware_independently_verified':False,'target_verified':False,'target_tps':TARGET,'window_seconds':WINDOW/NS,
            'window_method':'checkpoint-start and terminal lower bounds; not exhaustive continuous intervals',
            'window_columns':['start_seconds','committed_tokens_lower_bound','file_read_bytes_lower_bound','device_read_bytes_lower_bound'],
            'active_prefix_tokens_declared':prefix,'all_windows_arithmetic_at_target':all(r['window_arithmetic_at_target'] for r in rows),
            'theoretical_sequential_nvme_bytes_per_token_at_target':3_500_000_000/TARGET,
            'by_regime':{reg:{'total_decode_tps':summary([r['total_decode_tps'] for r in rows if r['regime']==reg]),
                             'minimum_window_tps':summary([r['lower_bound_10s_tps']['min'] for r in rows if r['regime']==reg]),
                             'prefill_ms':summary([r['prefill_ms'] for r in rows if r['regime']==reg])} for reg in REPS},
            'runs':rows}, 4
