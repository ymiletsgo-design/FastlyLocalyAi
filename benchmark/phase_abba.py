"""Offline cross-check for the single-CUDA-part engine bench diagnostic. Never launches a process."""
import math
import re

from bench import Invalid, canonical, nat, numeric, safe_json, sha

FLAG = 'STRATA_CUDA_MOE_DOWN_OVERLAP'
ORDER = (None, '1', '1', None)
SUBS = ('qsa_score_f32', 'qsa_score_q8', 'qsa_select', 'attn_merge', 'ha_wait_device', 'host_attn_callback')
PINS = ('build_manifest_sha256', 'binary_sha256', 'weights_set_sha256', 'prompt_ids_sha256', 'host_runtime_sha256', 'fixed_launch_sha256')
LIMIT = (1 << 63) - 1
PREFIX = b'decode_phase_receipt '


def need(ok, what):
    if not ok:
        raise Invalid(what)


def obj(x, required, optional=()):
    need(type(x) is dict and set(required) <= x.keys() <= set(required) | set(optional), 'unexpected fields')
    return x


def integer(x, low=0, high=LIMIT):
    v = nat(x, 'counter', low)
    need(v <= high, 'integer out of bounds')
    return v


def rounded_rate(x):
    # Ballast (e.g. enormous JSON integers) cannot overflow float conversion in numeric().
    # A positive raw rate under 0.05 tok/s can be rendered as +0.0 by Rust's one-decimal Stat.
    need(type(x) in (float, int) and 0 <= x <= (1 << 80)
         and math.copysign(1.0, x) > 0, 'invalid rounded rate')
    return numeric(x, 'rate')


def pin(x):
    need(type(x) is str and re.fullmatch(r'[0-9a-f]{64}', x), 'invalid evidence digest')
    return x


def parse(raw, cap):
    need(type(raw) is bytes and 0 < len(raw) <= cap, 'partial or oversized capture')
    try:
        return safe_json(raw, unique=True)
    except RecursionError:
        raise Invalid('excessively nested input') from None


def decimal1(x):
    # Rust round1 uses format!("{x:.1}") then parses the result as f64.
    return float(format(x, '.1f'))


def rates(stat, expect=None):
    obj(stat, ('min', 'mean', 'max'))
    vals = [rounded_rate(stat[k]) for k in ('min', 'mean', 'max')]
    need(vals == sorted(vals) and all(decimal1(x) == x for x in vals), 'invalid engine summary')
    if expect is not None:
        total = 0.0  # Rust iter().sum::<f64>() is a left fold, not Python 3.12+ compensated sum.
        for x in expect:
            total += x
        need(vals == [decimal1(x) for x in (min(expect), total / len(expect), max(expect))],
             'decode summary does not match these repetitions')
    return vals


def expert(x, per_row):
    ints = ('bytes_per_token',) if per_row else ('misses', 'swaps', 'resident', 'total', 'bytes_per_token')
    decimals = ('mb_per_token', 'gb_per_s', 'at_decode_tok_s') if per_row else ('mb_per_token', 'hit_rate_pct')
    obj(x, ints + decimals)
    for k in ints:
        integer(x[k])
    for k in decimals:
        need(type(x[k]) in (int, float) and 0 <= x[k] <= (1 << 80), 'invalid expert counter')
        numeric(x[k], 'expert value')


def phases(stderr, pp, tg, reps, graph_off):
    need(type(stderr) is bytes and 0 < len(stderr) <= 1024 * 1024 and stderr.endswith(b'\n'),
         'partial or oversized stderr')
    walls, hz, graphs, rows = [], [], [], []
    for line in stderr.split(b'\n'):
        if not line.startswith(PREFIX):
            need(b'decode_phase_receipt' not in line, 'ambiguous phase marker')
            continue
        need(len(rows) < reps, 'excess phase repetitions')
        x = obj(parse(line[len(PREFIX):], 4096), ('schema', 'scope', 'prompt_tokens', 'rep_zero_based',
            'returned_output_tokens', 'decode_wall_ns', 'cuda_wait_completed_calls', 'cuda_wait_host_inclusive_ns',
            'graph_captures_started', 'cached_graph_launch_submissions', 'eager_host_submissions',
            'gpu_phase_durations_ns', 'all_host_wait_ns'))
        need(x['schema'] == 'strata.bench.decode_phase.v1' and x['scope'] == 'single_cuda_part_bench_caller_thread',
             'wrong phase source')
        need(integer(x['rep_zero_based']) == len(rows) and integer(x['prompt_tokens']) == pp
             and integer(x['returned_output_tokens']) == tg, 'repetition, input or returned count mismatch')
        need(x['gpu_phase_durations_ns'] is None and x['all_host_wait_ns'] is None, 'unsupported duration')
        ns = integer(x['decode_wall_ns'], 1)
        calls, wait = integer(x['cuda_wait_completed_calls']), integer(x['cuda_wait_host_inclusive_ns'], 0, ns)
        need(calls != 0 or wait == 0, 'wait duration without a completed wait')
        captures, replays = integer(x['graph_captures_started']), integer(x['cached_graph_launch_submissions'])
        graph = captures > 0 or replays > 0
        subs = x['eager_host_submissions']
        if graph:
            need(not graph_off and subs is None, 'graph detail is unobservable')
        else:
            obj(subs, SUBS)
            for k in SUBS:
                integer(subs[k])
        sec, frac = divmod(ns, 1_000_000_000)
        walls.append(ns); hz.append(tg / (float(sec) + float(frac) / 1e9)); graphs.append((captures, replays))
        rows.append({'decode_wall_ns': ns, 'returned_output_tokens': tg, 'cuda_wait_completed_calls': calls,
                     'cuda_wait_host_inclusive_ns': wait, 'graph_captures_started': captures,
                     'cached_graph_launch_submissions': replays, 'eager_host_submissions': subs})
    need(len(rows) == reps, 'missing phase repetitions')
    return walls, hz, graphs, rows


def engine(raw, plan, measured, lo, hi):
    need(raw.startswith(b'{') and raw.endswith(b'}\n') and raw.count(b'\n') == 1, 'incomplete engine JSON record')
    record = obj(parse(raw, 64 * 1024), ('schema', 'unix_time', 'backend', 'backend_arg', 'device', 'model',
             'ctx', 'chunk', 'kv', 'mtp', 'tg', 'reps', 'drafts', 'results'), ('expert',))
    need(record['schema'] == 'strata.bench.v1' and record['backend'] == record['backend_arg'] == 'cuda',
         'explicit main CUDA bench required')
    integer(record['unix_time'], lo, hi)
    dev = record['device']; need(type(dev) is list and len(dev) == 1, 'one device required'); integer(dev[0])
    model = obj(record['model'], ('name', 'path'))
    need(all(type(v) is str and 0 < len(v) <= 8192 for v in model.values())
         and re.split(r'[/\\]', model['path'])[-1] == model['name'], 'invalid model reference')
    pp, tg, reps = plan
    integer(record['ctx'], pp + tg)
    need(integer(record['tg']) == tg and integer(record['reps']) == reps,
         'wrong context, requested count or repetition count')
    integer(record['chunk'], 1); mtp = integer(record['mtp'])
    need(type(record['kv']) is str and 0 < len(record['kv']) <= 32, 'invalid KV setting')
    drafts = obj(record['drafts'], ('made', 'accepted')); made = integer(drafts['made'])
    integer(drafts['accepted'], 0, made); need(mtp != 0 or made == 0, 'unexpected speculative drafts')
    rs = record['results']
    need(type(rs) is list and len(rs) == 1, 'exactly one prompt depth required')
    row = obj(rs[0], ('pp', 'prefill_tok_s', 'decode_tok_s'), ('expert',))
    need(integer(row['pp']) == pp, 'wrong prompt depth')
    pf = rates(row['prefill_tok_s'])
    need(reps != 1 or pf[0] == pf[2], 'one prefill sample cannot have a spread')
    rates(row['decode_tok_s'], measured)
    if 'expert' in row:
        expert(row['expert'], True)
    if 'expert' in record:
        expert(record['expert'], False)
    return tuple(record[k] for k in ('device', 'model', 'ctx', 'chunk', 'kv', 'mtp', 'tg', 'reps'))


def analyze(manifest, samples, *, trusted_plan_sha256, trusted_manifest_sha256):
    """Pins must come from the predeclared plan and trusted capture owner, NOT from the input directory.

    samples is a four-element sequence of (raw --json-out bytes, complete raw stderr bytes), in ABBA order.
    One depth, one reviewed candidate flag, probe enabled in all four processes. No origin attestation here.
    """
    need(type(manifest) is bytes and 0 < len(manifest) <= 32 * 1024
         and sha(manifest) == pin(trusted_manifest_sha256), 'missing or wrong out-of-band capture pin')
    m = obj(parse(manifest, 32 * 1024), ('schema', 'candidate_flag', 'plan', 'runs'))
    need(m['schema'] == 'fastly.phase-capture-map.v1' and m['candidate_flag'] == FLAG, 'unknown capture protocol')
    p = obj(m['plan'], ('pp', 'tg', 'reps', 'no_graph_value') + PINS)
    expected = tuple(pin(p[k]) for k in PINS)
    need(p['no_graph_value'] in (None, '1'), 'unknown planned graph setting')
    plan = integer(p['pp'], 1, 1 << 31), integer(p['tg'], 1, 1 << 31), integer(p['reps'], 1, 64)
    need(sha(canonical(p)) == pin(trusted_plan_sha256), 'not the predeclared plan')
    need(type(m['runs']) is list and len(m['runs']) == 4 and type(samples) in (tuple, list) and len(samples) == 4,
         'one complete ABBA block required')
    last = -1; seen = set(); raw_pairs = set(); previous = None; out = []; tokens = [0, 0]; elapsed = [0, 0]
    for slot, flag_value in enumerate(ORDER):
        run = obj(m['runs'][slot], ('owner_instance_sha256', 'json_sha256', 'stderr_sha256', 'start_mono_ns',
                  'end_mono_ns', 'start_unix_s', 'end_unix_s', 'exit_code', 'configuration'))
        integer(run['exit_code'], 0, 0)
        owner = pin(run['owner_instance_sha256']); need(owner not in seen, 'reused process instance'); seen.add(owner)
        start = integer(run['start_mono_ns'], last + 1); last = integer(run['end_mono_ns'], start + 1)
        lo = integer(run['start_unix_s'], 1); hi = integer(run['end_unix_s'], lo)
        cfg = obj(run['configuration'], PINS + ('probe_value', 'cuda_sync_value', 'no_graph_value', 'candidate_value'))
        fixed = tuple(pin(cfg[k]) for k in PINS)
        need(fixed == expected and cfg['no_graph_value'] == p['no_graph_value'], 'not the planned build, inputs or runtime')
        need(cfg['probe_value'] == '1' and cfg['cuda_sync_value'] is None and cfg['no_graph_value'] in (None, '1')
             and cfg['candidate_value'] == flag_value, 'unexpected feature flags or arm order')
        pair = samples[slot]
        need(type(pair) in (list, tuple) and len(pair) == 2, 'missing raw capture')
        raw, stderr = pair
        need(type(raw) is bytes and 0 < len(raw) <= 64 * 1024 and type(stderr) is bytes
             and 0 < len(stderr) <= 1024 * 1024 and sha(raw) == pin(run['json_sha256'])
             and sha(stderr) == pin(run['stderr_sha256']), 'bytes do not match owned process capture')
        key = (run['json_sha256'], run['stderr_sha256'])
        need(key not in raw_pairs, 'byte-identical pair reused across runs'); raw_pairs.add(key)
        walls, hz, graphs, rows = phases(stderr, *plan, graph_off=cfg['no_graph_value'] is not None)
        need(sum(walls) <= last - start, 'decode intervals exceed process lifetime')
        actual = engine(raw, plan, hz, lo, hi)
        common = (fixed, cfg['no_graph_value'], actual, graphs)
        need(previous is None or common == previous, 'uncontrolled A/B settings, inputs or graph regime')
        previous = common
        i = int(flag_value is not None)
        tokens[i] += plan[1] * plan[2]; elapsed[i] += sum(walls)
        out.append({'arm': 'B' if i else 'A', 'repetitions': rows})
    tps = [n / (ns / 1e9) for n, ns in zip(tokens, elapsed)]
    return {'scope': 'instrumented_full_decode_only; capture_owner_external',
            'native_verified_here': False, 'candidate_branch_verified': False, 'token_identity_or_quality_verified': False,
            'instrumentation_overhead_ns': None, 'gpu_phase_durations_ns': None, 'all_host_wait_ns': None,
            'stock_returned_tokens_per_decode_second': tps[0], 'candidate_returned_tokens_per_decode_second': tps[1],
            'candidate_over_stock_instrumented': tps[1] / tps[0], 'runs': out}
