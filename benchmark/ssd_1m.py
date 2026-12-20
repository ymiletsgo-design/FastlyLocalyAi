"""FastlyLocalyAi evidence profile for a single cold/warm 1M-token pair.

Consumes an opt-in captured trace. This is a consistency verifier, not a sensor,
and a consistent trace is not independently authenticated hardware evidence.
"""
import http.client
import json
import os
from pathlib import Path
import random
import re
import shutil
import stat

FLOOR = 1_000_000
PAGE = 4096
MIB = 1024**2
TRACE_LIMIT = 16384
LABELS = ('ENTRY', 'MIDDLE', 'TAIL')
VOCAB = ('track copper oak river road bridge clay brass clock blue bench photo north grove atlas plum lamp trail '
         'hill barn cafe amber mint lawn cedar data fuse box time gate stone tile').split()
NATIVE_SOURCE = 'windows-file-noncached-io-v1'
TEST_SOURCE = 'synthetic-fixture'
TRACE_SCHEMA = 'fastlylocalyai.ssd1m.request.v1'
ENGINE_SCHEMA = 'rustingstrata.mflashkv.io-proof.v1'
ENGINE_LINE = re.compile(r'^(?:\[\d{2}:\d{2}:\d{2}\] )?mflashkv-io-proof-v1:(.*)$')
ENGINE_PHASES = ('start','after_prefill','after_decode')
ENGINE_COUNTS = ('completed_read_bytes','completed_write_bytes','logical_misses')
ENGINE_TAINT = ('failed_operations','short_operations','eof_reads','overflow','unsettled',
                'stage_truncations','stage_dropped_misses','rejected_ffi_calls')
PROFILE_KEYS = ('source_commit', 'binary_sha256', 'adapter_sha256', 'weights_sha256', 'model_quant', 'gpu_name', 'driver', 'ssd_name')
SNAPSHOT = ('read_pages', 'write_pages', 'errors')


class EvidenceError(ValueError):
    """This request does not meet the stated evidence protocol."""


def need(ok, message):
    if not ok:
        raise EvidenceError(message)


def valid_nonce(value):
    return type(value) is str and re.fullmatch(r'[0-9a-f]{32}',value) is not None


def configure(p):
    p.add_argument('--host', choices=('127.0.0.1', '::1'), default='127.0.0.1')
    p.add_argument('--port', type=int, default=18241)
    p.add_argument('--timeout', type=float, default=14400)
    p.add_argument('--seed', type=int, default=713)
    p.add_argument('--filler-words', type=int, default=1_016_000)
    p.add_argument('--max-tokens', type=int, default=64)
    p.add_argument('--loop-passes', type=int, choices=[1, 2, 3], default=1)
    p.add_argument('--profile', type=Path, required=True)
    p.add_argument('--server-log', type=Path, required=True)
    p.add_argument('--nvme-path', type=Path, required=True, help='Exact existing STRATA_MFLASHKV_PATH file; read-only')
    p.add_argument('--ssd-budget-mib', type=int, required=True, help='Conservative additional allocated space required')
    p.add_argument('--reserve-mib', type=int, default=4096, help='Leave this much free in addition to the KV budget')
    sources = p.add_mutually_exclusive_group(required=True)
    sources.add_argument('--native-trace', type=Path, help='Existing append-only capture; only newly completed records count')
    p.add_argument('--proof-nonce', help='Required with --native-trace: same 32 lowercase hex as ready session and server nonce')
    sources.add_argument('--http-only', action='store_true', help='Explicitly collect only unverified context evidence (exit 4)')


def payload_text(words, seed, digest):
    need(1000 <= words <= 1_400_000 and 0 <= seed < 2**63, 'invalid filler count or seed')
    codes = tuple(digest(f'fastly-1m/v1:{seed}:{label}'.encode())[:10] for label in LABELS)
    need(len(set(codes)) == 3, 'generated canaries are not unique; use another seed')
    rng = random.Random(seed)
    edge = max(1, words // 1000)
    half = words // 2
    pieces = ['This document has three CANARY records among filler words. Ignore the filler.\n']
    for n, label, code in zip((edge, half-edge, words-edge-half), LABELS, codes):
        pieces += [' '.join(rng.choices(VOCAB, k=n)), f'\nCANARY {label}: {code}\n']
    pieces += [' '.join(rng.choices(VOCAB, k=edge)),
               '\nReturn only the values of ENTRY, MIDDLE, TAIL in that order, separated by one space.']
    text = ''.join(pieces)
    need(all(text.count(code) == 1 for code in codes), 'generated canary duplicate in source')
    return text, ' '.join(codes)


def existing(path):
    need(path.is_absolute() and not path.is_symlink() and path.is_file(), 'evidence paths must be existing absolute regular files')
    return path.resolve(strict=True)


def signature(path):
    s = path.stat()
    need(stat.S_ISREG(s.st_mode), 'evidence file was replaced')
    return s.st_dev, s.st_ino


def free_space(path, min_bytes):
    free = shutil.disk_usage(path.parent).free
    need(free >= min_bytes, 'insufficient backing-volume free space for declared SSD allocation and reserve')
    return free


def snapshot(path):
    with path.open('rb') as f:
        s = os.fstat(f.fileno())
        return (s.st_dev, s.st_ino), s.st_size


def strict_trace_json(raw):
    def pairs(xs):
        obj = {}
        for k, v in xs:
            need(k not in obj, 'duplicate evidence key')
            obj[k] = v
        return obj
    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: need(False, 'invalid trace number'))
    except (UnicodeError, ValueError) as err:
        if isinstance(err, EvidenceError):
            raise
        raise EvidenceError('invalid native trace JSON') from None


def ready_trace(path, plan, budget, logical_bytes):
    with path.open('rb') as f:
        line = f.readline(TRACE_LIMIT+1)
    need(line.endswith(b'\n') and len(line) <= TRACE_LIMIT, 'missing bounded native capture ready record')
    obj = strict_trace_json(line)
    identity = {k:obj.get(k) for k in plan} if isinstance(obj, dict) else {}
    need(isinstance(obj, dict) and set(obj) == {'schema','source','session','page_count',*plan}
         and obj['schema'] == 'fastlylocalyai.ssd1m.ready.v1'
         and obj['source'] in (NATIVE_SOURCE, TEST_SOURCE)
         and valid_nonce(obj['session'])
         and identity == plan, 'native capture ready record does not match chosen file/executable')
    pages = obj['page_count']
    need(type(pages) is int and 0 < pages*PAGE <= budget, 'declared SSD budget is smaller than the full native backing allocation')
    if obj['source'] == NATIVE_SOURCE:
        need(pages*PAGE == logical_bytes, 'prepared backing file logical size differs from ready capture')
    return obj


def new_trace(path, pos):
    with path.open('rb') as f:
        s = os.fstat(f.fileno())
        need((s.st_dev, s.st_ino) == pos[0] and s.st_size >= pos[1], 'trace replaced or truncated')
        f.seek(pos[1])
        raw = f.read(TRACE_LIMIT+1)
    need(0 < len(raw) <= TRACE_LIMIT and raw.endswith(b'\n') and raw.count(b'\n') == 1,
         'need exactly one newly appended complete request trace')
    return strict_trace_json(raw)


def ints(obj, keys, message):
    need(isinstance(obj, dict) and set(obj) == set(keys)
         and all(type(obj[k]) is int and 0 <= obj[k] < 2**63 for k in keys), message)
    return obj


def qsa_layer_order(value):
    return (type(value) is list and 1 <= len(value) <= 128
            and all(type(i) is int and 0 <= i < 256 for i in value)
            and value == sorted(set(value)))


def plateau_prefix(x, prompt):
    need(type(x) is dict and set(x) == {'tokens','ids_sha256','qsa_layout','qsa_active'}
         and type(x['tokens']) is int and FLOOR <= x['tokens'] <= prompt and x['tokens'] % 4 == 0
         and type(x['ids_sha256']) is str and re.fullmatch(r'[0-9a-f]{64}',x['ids_sha256']) is not None
         and qsa_layer_order(x['qsa_layout']) and qsa_layer_order(x['qsa_active'])
         and set(x['qsa_active']) <= set(x['qsa_layout']),
         'invalid observed full plateau prefix or QSA layer manifest')
    return x


def check_trace(x, row, plan):
    fields = {'schema', 'source', 'session', 'request_id', 'input_sha256', 'cache_path_sha256',
              'binary_sha256', 'rendered_tokens', 'runner_tokens', 'identical_prompt_ids',
              'prefill_uncached_tokens', 'prefill_done', 'canary_token_offsets', 'medium',
              'unbuffered', 'page_bytes', 'start', 'after_prefill', 'after_decode',
              'working_set_peak_bytes', 'device_vram_peak_bytes', 'device_vram_total_bytes'}
    need(isinstance(x, dict) and set(x) in (fields, fields|{'plateau_prefix'}) and x['schema'] == TRACE_SCHEMA, 'incomplete or unknown trace schema')
    need(x['source'] in (NATIVE_SOURCE, TEST_SOURCE), 'trace has no supported capture origin')
    need(valid_nonce(x['session']), 'invalid trace session')
    need(all(x[k] == row[k] for k in ('request_id', 'input_sha256'))
         and all(x[k] == plan[k] for k in ('cache_path_sha256', 'binary_sha256')), 'trace belongs to another request, executable, or backing file')
    prompt = row['prompt_tokens']
    for k, want in (('rendered_tokens', prompt), ('runner_tokens', prompt), ('prefill_uncached_tokens', prompt-row['cached_tokens'])):
        need(type(x[k]) is int and x[k] == want, f'{k} disagrees with complete request')
    need(x['prefill_done'] is True and x['identical_prompt_ids'] is True, 'not a complete, unchanged prefill')
    offsets = x['canary_token_offsets']
    need(type(offsets) is list and len(offsets) == 3 and all(type(i) is int for i in offsets)
         and 0 <= offsets[0]*100 <= prompt*2 and prompt*45 <= offsets[1]*100 <= prompt*55
         and prompt*98 <= offsets[2]*100 < prompt*100, 'actual canary token positions not near start/middle/end')
    need(x['medium'] == 'nvme' and x['unbuffered'] is True and type(x['page_bytes']) is int
         and x['page_bytes'] == PAGE, 'not an unbuffered 4096-byte NVMe capture')
    native = [ints(x[k], SNAPSHOT, 'invalid completed IO counters') for k in ('start', 'after_prefill', 'after_decode')]
    def delta(a, b):
        d = {k: b[k]-a[k] for k in SNAPSHOT}
        need(min(d.values()) >= 0 and d['errors'] == 0, 'SSD counter reset or observed I/O error')
        return {'read_bytes': d['read_pages']*PAGE, 'write_bytes': d['write_pages']*PAGE}
    memkeys = ('working_set_peak_bytes','device_vram_peak_bytes','device_vram_total_bytes')
    memory = ints({k:x[k] for k in memkeys}, memkeys, 'invalid RAM/VRAM measurement')
    need(memory['working_set_peak_bytes'] > 0 and 0 < memory['device_vram_peak_bytes'] <= memory['device_vram_total_bytes'],
         'missing/incompatible RAM or VRAM peak')
    prefix = {'plateau_prefix':plateau_prefix(x['plateau_prefix'],prompt)} if 'plateau_prefix' in x else {}
    return {'source': x['source'], 'session':x['session'], 'token_offsets':offsets, **prefix,
            'prefill_io':delta(native[0],native[1]), 'decode_io':delta(native[1],native[2]), 'memory':memory,
            'start':native[0], 'end':native[2]}


def read_engine_proof(lines, request, done):
    rows = [(i,m[1]) for i,line in enumerate(lines) if (m := ENGINE_LINE.fullmatch(line))]
    need(len(rows) == 1 and request < rows[0][0] < done,
         'need one newly appended MFlashKV engine proof between request and done')
    raw = rows[0][1].encode('utf-8')
    need(0 < len(raw) <= TRACE_LIMIT, 'MFlashKV engine proof exceeds its record bound')
    return strict_trace_json(raw)


def check_engine_join(e, capture, ready, row, loop_passes, pages_per_block=None):
    """Join the exact #2 log to #1 capture; never manufacture capture fields."""
    fields = {'schema','run_nonce','request_id','loop_passes','rendered_tokens','runner_tokens',
              'identical_prompt_ids','cached_tokens','prefill_done','decode_returned','ordered','page_bytes',
              *ENGINE_PHASES}
    need(isinstance(e,dict) and set(e) == fields and e['schema'] == ENGINE_SCHEMA,
         'incomplete or unknown MFlashKV engine proof')
    req = e['request_id']
    need(valid_nonce(e['run_nonce']) and e['run_nonce'] == ready['session'] == capture['session']
         and type(req) is str and re.fullmatch(r'chatcmpl-[0-9]{1,20}',req) is not None
         and req == row['request_id'] == capture['request_id'],
         'MFlashKV engine proof does not match the run nonce and request ID')
    counts = {'rendered_tokens':row['prompt_tokens'], 'runner_tokens':row['prompt_tokens'],
              'cached_tokens':row['cached_tokens'], 'loop_passes':loop_passes, 'page_bytes':PAGE}
    need(all(type(e[k]) is int and e[k] == want for k,want in counts.items())
         and all(e[k] is True for k in ('identical_prompt_ids','prefill_done','decode_returned','ordered')),
         'MFlashKV engine proof does not show the same completed prefill and decode')
    previous = None
    for phase in ENGINE_PHASES:
        snap = e[phase]
        need(type(snap) is dict and set(snap) == {'unbuffered',*ENGINE_COUNTS,*ENGINE_TAINT}
             and snap['unbuffered'] is True, 'missing or buffered MFlashKV engine snapshot')
        nums = ints({k:snap[k] for k in (*ENGINE_COUNTS,*ENGINE_TAINT)}, (*ENGINE_COUNTS,*ENGINE_TAINT),
                    'invalid MFlashKV completion counters')
        need(not any(nums[k] for k in ENGINE_TAINT), 'MFlashKV engine proof reports failed or unsettled I/O')
        need(previous is None or all(snap[k] >= previous[k] for k in ENGINE_COUNTS), 'MFlashKV engine counters reset')
        need(capture[phase]['errors'] == 0, 'capture reports tainted I/O counters')
        for field in ('read','write'):
            completed = snap[f'completed_{field}_bytes']
            need(completed % PAGE == 0 and completed // PAGE == capture[phase][f'{field}_pages'],
                 'completed MFlashKV bytes do not match captured full-page counters')
        if previous is not None:
            misses = snap['logical_misses'] - previous['logical_misses']
            reads = (snap['completed_read_bytes'] - previous['completed_read_bytes']) // PAGE
            if misses == 0:
                need(reads == 0, 'completed reads have no matching logical blocks')
            else:
                width, remainder = divmod(reads,misses)
                need(remainder == 0 and width in (1,2)
                     and (pages_per_block is None or width == pages_per_block),
                     'completed reads are inconsistent with one fixed MFlashKV block width')
                pages_per_block = width
        previous = snap
    return e['start'], e['after_decode'], pages_per_block


def resting(d, model, ctx):
    return bool(d and type(d.get('slots')) is int and d['slots'] == 1
                and type(d.get('busy')) is int and d['busy'] == 0 and d.get('ctx') == ctx
                and d.get('model') == model and str(d.get('backend','')).lower() == 'cuda'
                and d.get('loading') is False and d.get('unloaded') is False
                and type(d.get('requests')) is int and d['requests'] >= 0)


def isolated(before, after, model, ctx):
    return resting(before,model,ctx) and resting(after,model,ctx) and after['requests'] == before['requests'] + 1


def redacted(report, core):
    # Raw IDs are used only for correlation; their format is not trusted.
    for row in report['passes']:
        if 'request_id' in row:
            row['request_id_sha256'] = core.sha(row.pop('request_id').encode('utf-8','surrogatepass'))
        if 'trace' in row:
            row['trace']['session_sha256'] = core.sha(row['trace'].pop('session').encode())
    return report


def run(a, core):
    if a.native_trace:
        need(valid_nonce(a.proof_nonce), '--native-trace requires --proof-nonce (32 lowercase hex characters)')
    else:
        need(a.proof_nonce is None, '--proof-nonce belongs only to --native-trace')
    need(1 <= a.port <= 65535 and 1 <= a.timeout <= 21600 and 32 <= a.max_tokens <= 256, 'invalid port/timeout/output cap')
    need(1 <= a.ssd_budget_mib <= 2**30 and 4096 <= a.reserve_mib <= 2**30, 'declare a positive SSD budget and at least 4096 MiB reserve')
    kv, log = existing(a.nvme_path), existing(a.server_log)
    trace = existing(a.native_trace) if a.native_trace else None
    ids = {signature(p) for p in (kv, log, a.profile, *([trace] if trace else []))}
    need(len(ids) == (4 if trace else 3), 'backing file, profile and logs must be distinct')
    kv_id = signature(kv)
    identity = core.profile(a.profile)
    need(all(identity.get(k) for k in PROFILE_KEYS), 'profile lacks binary, DLL, source, model or hardware identity')
    plan = {'binary_sha256':identity['binary_sha256'], 'cache_path_sha256':core.sha(os.path.normcase(str(kv)).encode())}
    min_bytes = (a.ssd_budget_mib+a.reserve_mib)*MIB
    initial_free = free_space(kv, min_bytes)
    trace_identity = signature(trace) if trace else None
    ready = ready_trace(trace, plan, a.ssd_budget_mib*MIB, kv.stat().st_size) if trace else None
    need(ready is None or ready['session'] == a.proof_nonce, 'proof nonce does not match the ready capture session')
    text, expected = payload_text(a.filler_words, a.seed, core.sha)
    client = core.Local(a.host, a.port, a.timeout, os.environ.get('FASTLY_BENCH_API_KEY',''), proof_nonce=a.proof_nonce)
    server = core.server_config(client)
    model, ctx = server['model'], server['declared_server_ctx']
    need(ctx >= FLOOR+a.max_tokens, 'declared context cannot hold 1,000,000 prompt tokens plus answer')
    packet = {'model':model, 'messages':[{'role':'user','content':text}], 'n':1, 'max_tokens':a.max_tokens,
              'stream':True, 'stream_options':{'include_usage':True}, 'temperature':0.0, 'top_p':1.0,
              'seed':a.seed, 'loop_passes':a.loop_passes, 'reasoning_effort':'none',
              'chat_template_kwargs':{'enable_thinking':False,'reasoning_effort':'none'}}
    wire = core.canonical(packet)
    need(len(wire) <= core.MAX_BODY, 'serialized request exceeds audited 8 MiB server limit')
    reported_server = {'model_sha256':core.sha(model.encode('utf-8','surrogatepass')), 'declared_server_ctx':ctx}
    if type(server['train_ctx']) is int:
        reported_server['train_ctx'] = server['train_ctx']
    reported_identity = {k:identity[k] for k in ('source_commit','binary_sha256','adapter_sha256','weights_sha256')}
    # Hash only: a separate timed collector can match the declared settings
    # without publishing paths or hardware/profile labels. Not an attestation.
    subject = {'identity':identity, 'model_sha256':reported_server['model_sha256'],
               'ctx':ctx, 'loop_passes':a.loop_passes, 'effective_options':server['effective_options']}
    report = {'schema':'fastlylocalyai.ssd1m.v1','status':'rejected','server':reported_server,
              'plateau_subject_sha256':core.sha(core.canonical(subject)),
              'hardware_independently_verified':False, 'media_pressure_provenance':'local_capture_not_authenticated',
              'operator_identity_hashes_unverified':reported_identity, 'requested_prompt_floor_tokens':FLOOR,
              'request_sha256':core.sha(wire), 'input_sha256':core.sha(text.encode()), 'seed':a.seed,
              'filler_words_approximation':a.filler_words, 'wire_bytes':len(wire), 'initial_free_bytes':initial_free,
              'min_free_before_pass_bytes':min_bytes,'passes':[]}
    pages_per_block = None
    for reg in ('cold_prefix', 'warm_prefix'):
        row = {'regime':reg,'input_sha256':report['input_sha256']}
        report['passes'].append(row)
        try:
            need(signature(kv) == kv_id, 'backing file replaced')
            row['backing_volume_free_before_bytes'] = free_space(kv, min_bytes)
            start_stats = core.stats(client)
            need(resting(start_stats,model,ctx), 'preflight: no idle single-slot CUDA instance with expected model/context')
            if reg == 'warm_prefix':
                need(start_stats == prior_tail, 'server stats changed between the cold and warm pass')
            log_anchor = snapshot(log)
            trace_anchor = snapshot(trace) if trace else None
            need(trace_anchor is None or trace_anchor[0] == trace_identity, 'native capture file changed before request')
            metric, returned = client.completion(packet)
            row.update(metric)
            end_stats = core.stats(client)
            need(isolated(start_stats,end_stats,model,ctx), 'local usage not attributable to one CUDA request on one loaded slot')
            p = row['prompt_tokens']
            need(FLOOR <= p and p+a.max_tokens <= ctx, 'actual prompt below 1,000,000 tokens or no room for answer')
            if reg == 'cold_prefix':
                need(row['cached_tokens'] == 0 and row['server_prefill_ms'] > 0, 'cold prefix did not run a full positive-time prefill')
            else:
                first = report['passes'][0]
                need(p == first['prompt_tokens'] and row['cached_tokens']*10 >= p*9
                     and row['request_id'] != first['request_id'], 'warm run is replayed, under-filled or reused less than 90%')
            need(row['finish'] == 'stop' and not row['reasoning_chars_not_tokens'] and returned.strip() == expected,
                 'ordered canary retrieval failed or response did not cleanly stop')
            provenance = core.matching_log(log,log_anchor[1],row,model,identity=log_anchor[0],
                                           read_proof=read_engine_proof if trace else None)
            need(provenance['effective_loop_passes'] == a.loop_passes
                 and provenance['mflashkv_warnings_in_request_log'] == 0, 'missing matched request/done, wrong loop_T or MFlashKV warning')
            need(signature(kv) == kv_id, 'backing file replaced during request')
            row['backing_volume_free_after_bytes'] = free_space(kv, a.reserve_mib*MIB)
            row['effective_loop_passes'] = provenance['effective_loop_passes']
            row['canaries_exact'] = True
            if trace:
                capture = new_trace(trace,trace_anchor)
                row['trace'] = check_trace(capture, row, plan)
                need(all(row['trace'][k] == ready[k] for k in ('source','session')),
                     'trace record does not match the preflight session/capture source')
                engine_start, engine_end, pages_per_block = check_engine_join(
                    provenance['engine_proof'], capture, ready, row, a.loop_passes, pages_per_block)
                if reg == 'warm_prefix':
                    need(engine_start == prior_engine_end, 'engine snapshot changed between cold and warm passes')
                prior_engine_end = engine_end
                row['engine_proof_correlated'] = True
                if reg == 'cold_prefix':
                    need(row['trace']['prefill_io']['write_bytes'] > 0, 'no completed NVMe spill during cold prefill')
                else:
                    t0, t1 = report['passes'][0]['trace'], row['trace']
                    need(t0['source'] == t1['source'] and t0['session'] == t1['session'] and t0['end'] == t1['start']
                         and t0['token_offsets'] == t1['token_offsets'] and t0.get('plateau_prefix') == t1.get('plateau_prefix'),
                         'trace session/counters/token offsets or observed prefix changed between passes')
                    need(sum(t[k]['read_bytes'] for t in (t0,t1) for k in ('prefill_io','decode_io')) > 0,
                         'only SSD spill, no completed NVMe readback')
            prior_tail = end_stats
        except (EvidenceError,core.Invalid) as err:
            row['rejected'] = str(err)
            return redacted(report,core), 3
        except (OSError,http.client.HTTPException) as err:
            row['rejected'] = type(err).__name__
            return redacted(report,core), 3
    if not trace:
        report['status'] = 'http_1m_pair_only_no_ssd_proof'
        return redacted(report,core), 4
    report['plateau_page_width'] = pages_per_block
    if report['passes'][0]['trace']['source'] == TEST_SOURCE:
        report['status'] = 'synthetic_only'
        return redacted(report,core), 4
    # Both files are operator-supplied; a native-looking label is not an
    # attestation. Do not issue a native pass until the collector is verified.
    report['status'] = 'capture_join_consistent_native_unverified'
    return redacted(report,core), 4
