#!/usr/bin/env python3
"""Offline physical budgets, not a benchmark. No hardware/network IO. Values decimal unless explicitly KiB."""
from __future__ import annotations
import argparse, json, math

def budgets(rate=100., baseline=42.7, p1=.8, p2=.6, context=1_048_576):
    if not (math.isfinite(rate) and math.isfinite(baseline) and rate>0 and baseline>0 and 0<=p1<=1 and 0<=p2<=1 and context>0):
        raise ValueError("rates >0, finite; conditional probabilities in [0,1]; context >0")
    period=1000/rate
    base_ms=1000/baseline
    link=lambda gts:gts*8*(128/130)/8
    gbps={"GDDR6_128b_18Gbps":18*128/8,"DDR5_5200_two_channels_if_installed":5200*8*2/1000,"DDR4_3200_two_channels_if_installed":3200*8*2/1000,"PCIe4_x8_raw_one_way":link(16),"PCIe3_x8_raw_one_way":link(8),"NV2_reader_sequential_advertised_up_to":3.5}
    blocks=context//4
    idx_bytes=blocks*(128+4)*10 if blocks>512 else 0
    expected=1+p1+p1*p2
    return {"quantity":"theoretical budgets, not measured speeds", "assumptions":{"gpu":"RTX 4060 Ti 8 GB","rate_goal":rate,"conditional_MTP2_probabilities":[p1,p2],"context_tokens":context,"base_T1_QSA_layers":10,"baseline_reported_tps":baseline,"cache_reuse":"not modeled; index is logical bytes per base T1 traversal; outside KV/verify/reuse"}, "period_ms":period,"baseline_ms":base_ms,"required_speedup":rate/baseline,"required_savings_ms":base_ms-period,"required_fraction_removed":1-baseline/rate,"peak_MB_per_issued_token":{k:v*period for k,v in gbps.items()},"MTP2_mean_emitted_tokens_per_round_if_one_mandatory":expected,"MTP2_max_full_round_ms_at_goal":period*expected,"full_hit_prob_if_8_independent_routed_experts_p_0_8":.8**8,"QSA_q8_T1_base_logical_index_B":idx_bytes,"QSA_ms_if_all_index_bytes_hit_GDDR6_at_peak":idx_bytes/(288e9)*1000,"no_overlap_illustrative_KV_ms_10_layers_each_64_cold_pages":10*.745}

def check():
    b=budgets(); assert math.isclose(b["period_ms"],10)
    assert math.isclose(b["peak_MB_per_issued_token"]["PCIe4_x8_raw_one_way"],157.53846153846155)
    assert b["QSA_q8_T1_base_logical_index_B"]==346030080
    assert math.isclose(b["MTP2_max_full_round_ms_at_goal"],22.8)
    assert budgets(p1=0,p2=1)["MTP2_max_full_round_ms_at_goal"]==10
    assert budgets(p1=1,p2=1)["MTP2_max_full_round_ms_at_goal"]==30
    assert budgets(context=1024)["QSA_q8_T1_base_logical_index_B"]==0
    assert budgets(rate=50)["peak_MB_per_issued_token"]["NV2_reader_sequential_advertised_up_to"]==70
    for kw in [{"rate":0},{"p1":-1},{"baseline":float("inf")},{"context":0}]:
        try: budgets(**kw)
        except ValueError: continue
        raise AssertionError(kw)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--target",type=float,default=100);p.add_argument("--baseline",type=float,default=42.7)
    p.add_argument("--p1",type=float,default=.8);p.add_argument("--p2",type=float,default=.6)
    p.add_argument("--context",type=int,default=1_048_576);p.add_argument("--self-test",action="store_true")
    a=p.parse_args()
    if a.self_test: check();print("OK: offline limit/units and edge-case assertions")
    else: print(json.dumps(budgets(a.target,a.baseline,a.p1,a.p2,a.context),indent=2))
