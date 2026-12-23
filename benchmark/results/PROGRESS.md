# Fastly Progress & Session State (Neon)

**Updated:** 2026-12-23
**Hardware:** RTX 4060 Ti 8 GB (`sm_89`, 288 GB/s GDDR6, PCIe 4.0 x8) | Ryzen 5 7500F (6C/12T Zen 4 AVX-512) | 31.62 GiB DDR5-5200 | Kingston SNV2S1000G (Phison E21 QLC NVMe, ~125 GB free) | Windows 11 build 26300 | CUDA 13.4 + VS 2022

## Goals
1. **Engine:** Sustained >= 50 accepted tokens/s at an actually filled 1,000,000 active-token context on `Qwen4-35B-A3B-Uncensored-Heretic-v2-UD-IQ4_XS` (read-only shards).
2. **Agent:** Complete local self-learning Windows computer agent (`agent/`) using the local Fastly 1M engine.

## Branches
- `engine/` -> `neon/fastly-1m-50tps` (based on `origin/main` `aaa67e5`)
- `FastlyLocalyAi/` -> `neon/master-agent-bench` (based on `origin/main` `206b2a8`)

## Read-Only Assets
- Shard 1: `C:\Users\Yrik2\Documents\Codex\2026-12-06\04-12-2026-8-56-qwen4\outputs\Qwen4-Heretic\weights\Qwen4-35B-A3B-Uncensored-Heretic-v2-UD-IQ4_XS-00001-of-00002.gguf` (20,516,282,464 B)
- Shard 2: `C:\Users\Yrik2\Documents\Codex\2026-12-06\04-12-2026-8-56-qwen4\outputs\Qwen4-Heretic\weights\Qwen4-35B-A3B-Uncensored-Heretic-v2-UD-IQ4_XS-00002-of-00002.gguf` (11,520,258,240 B)
- Looped v2.2: `C:\Users\Yrik2\Documents\Codex\2026-12-06\04-12-2026-8-56-qwen4\outputs\Qwen4-Heretic\adapters\Looped-Qwen4-35B-A3B\ckpt_best.safetensors`
- Routing seed: `C:\Users\Yrik2\AppData\Local\rusting_strata\profile-qwen4exp-40x256-912.f32`
- NVRTC: `C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v13.4\bin\x64\nvrtc64_130_0.dll`

## Milestones
- [x] Repos cloned & branches initialized
- [x] Baseline WinCUDA DLL + NVMe microbench (`BIT-EXACT OK`, seq write `484.1 -> 739.0 MB/s`, rand read 16/64: `0.395/0.811 ms`, `failures=0`)
- [x] Baseline Rust release build + unit tests (`FastlyLocalyAi` 17/17 OK; PR #11 `bcfc63b` `kernel_names*` 3/3 OK; PLE + Win IOCP 2/2 OK)
- [x] Phase 1 opt-in profiler & real baseline ladder (4K / 32K / 128K at `ctx=1048576`)
- [x] Batch 1 measured: **32K WARM hit `54.72 tok/s` (+30.6%!)**, **4K WARM `48.76 tok/s` (+26.0%!)**, `ple_ms` cut **10–11×** (`1245 -> 121 ms`), `flush` cut **44×** (`132 -> 3 syncs`), `pp` jumped **+73.6%** (`277 -> 481 tok/s`)!
- [x] Batch 2: flip defaults (`unified_pool=0`, `ple_io=prefetch`), fix `dirty_count()` pre-check, MTP Layer-40 resident ring window (`-33 MiB` VRAM), multi-CTA parallel exact `qsa_select`, INT4 QSA pool (`-180 MiB` VRAM, 2× less index scan)
- [ ] Phase 3 Verification: 128K -> 512K -> >= 1,000,000 active tokens on real NVMe (512K verified; Batch 5 `b5_512k_fast` next)
- [x] Phase 4.1: Local self-learning Windows agent (`agent/fastly_agent/`) built + 30/30 unit tests OK
- [x] Phase 4.2: Live Cold vs Warm self-learning evals (`WORKSPACE_EVAL` 10/10 -> 10/10 with 7/7 SWM hits; `PC_GUI_EVAL` 5/6 -> 6/6 on native WPF/UIA)

## Batch 6 CUDA Microbenchmark (`QSA_Q4_1M_MICRO`, `nb=262,144`, `rows=3`, `top=512`)
- Dedicated 4-threads/block `uint4` SWAR `qsa_score_q4_dec` (`512` threads/CTA, 8 blocks/warp, 3-op exact nibble sign extension, bit-exact `shfl_xor(2)` -> `shfl_xor(1)` reduction, fused `sh_hist`) + stripped `sh_hist` from prefill `qsa_score_q4` + reverted `RamL2Cache` default `2048 -> 1024 MiB` + prefill `write_pages_async_no_insert`.
- **Exactness & speed:** `classic (qsa_score_q4_dec + qsa_select) = 447.9 us/call` -> **`fused_fast = 133.8 us/call` (`3.35×` faster!)** — **`7.86×` faster** than original Batch 4 classic `1,051.5 us/call`, and **`5.80×` faster** than Batch 5 `776.7 us/call`! (`1.34 ms/round` across 10 layers instead of `10.5 ms/round`!)
- **100% bit-exact** vs prefill `qsa_score_q4` and `qsa_select_q4` across all `262,144 × 3` entries (`qsa_q4_tracks_q8_topk`: `95.3% / 94.5%` recall PASS; `qsa_select_fast_bit_exact_on_1m_shape`: PASS; `ram_l2_cache`: PASS).

## Batch 5 CUDA Microbenchmark (`QSA_Q4_1M_MICRO`, `nb=262,144`, `rows=3`, `top=512`)
- Fused `qsa_score_q4` (shared-mem histogram, register-preloaded queries, 2-shuffle group reduction) + barrier-free `uint4` vectorized `qsa_compact_cand` + default `RamL2Cache` `2048 MiB` + prefill L2 warm-up.
- **Exactness & speed:** `classic=1051.5 us/call` -> **`fused_fast=776.7 us/call` (`1.35×` faster, 100% bit-exact!)**, targeted Rust suite **7/7 PASSED (0.39 s)**, release build 0 warnings.

## Agent + SWM v3 Live Benchmarks (local Fastly 1M server `127.0.0.1:18241`)
| Suite | Cold | Warm | Steps (Cold -> Warm) | SWM Hits | Notes |
|---|---:|---:|---:|---:|---|
| `WORKSPACE_EVAL` (`state/agent_eval.json`) | `10/10` (`100%`, `27.61 s`) | **`10/10` (`100%`)** | `25 -> 23` (`-8.0%`) | **`0/1 -> 7/7` (`100%`)** | Unseen values (`78.5`, `2097152`, `STRATA-9920`, `E88`, `544`, `4/q4`), `55.0–69.3 tok/s`; 20 verified episodes exported to `state/agent_verified_sft.jsonl` |
| `PC_GUI_EVAL` (`state/pc_control_eval.json`) | `5/6` (`83.3%`, `130.77 s`) | **`6/6` (`100%`)** | `48 -> 44` (`-8.3%`) | `0/0` (prior run hit `1/1`) | Real native Windows 11 WPF multi-tab ERP app (zero mouse movement); `gui_end_to_end_order_and_export` `FAIL -> PASS`, `env_transitions=30`, `rules_verified=10`, `exec_skills_verified=13`, 30/30 unit tests PASS |

## Batch 1 A/B Results (`ctx=1048576`, `kv=q4`, `STRATA_UNIFIED_EXPERT_POOL=0`)
| Run | `pp t/s` | COLD `tg` | WARM `tg` | `ple_ms` (W) | `nvme_cb` (W) | `exp_hit` (W) | `draft%` (`E`) | `flush` (W) | Note |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `base_4k` | 183.3 | 33.62 | 38.70 | 1,915.3 | 0.2 | 73.4% | 68.7% (1.61) | 16 (132 syncs) | baseline |
| `b1_4k_unified` | 243.2 | 32.79 | 38.72 | 810.4 | 0.2 | **61.2% (-12.2%)** | 69.7% (1.77) | 3 (3 syncs) | REJECTED (`unified_pool=1`) |
| `b1_4k_splitpool` | **302.5** | **42.35** | **48.76** | 954.8 | 0.1 | 73.4% (exact!) | 68.7% (1.61) | 3 (3 syncs) | RU `46.71`, CODE `45.18` |
| `base_32k` | 277.0 | 34.40 | 41.90 | 1,245.3 | 601.9 | 73.5% | 73.4% (1.78) | 14 (132 syncs) | baseline |
| `b1_32k_iocp` | 361.9 | 41.70 | 51.50 | 590.5 | 523.9 | 73.5% (exact!) | 73.4% (1.78) | 3 (3 syncs) | `PLE_IO=iocp` |
| **`b1_32k_prefetch`** | **480.9** | **44.52** | **54.72** | **121.2** | 541.9 | 73.5% (exact!) | 73.4% (1.78) | **3 (3 syncs)** | **CHAMPION (`PLE_IO=prefetch`)** |
| `b1_32k_pin5` | 471.0 | 40.78 | 52.60 | 125.0 | 517.6 | 73.5% | 73.4% (1.78) | 3 (3 syncs) | `--threads 5 --pin` slower |
| `b1_32k_mtp3_noadapt` | 473.0 | 35.33 | 39.93 | 165.1 | 869.2 | 73.0% | 39.4% (2.17) | 6 (3 syncs) | `mtp_ms` 1,820 ms |
| `b1_32k_m384` | 293.5 | 29.59 | 32.22 | 130.8 | 586.1 | 75.8% | 70.1% (1.74) | 3 (3 syncs) | WDDM spill! |
| `b1_32k_m256` | 294.2 | 24.06 | 22.62 | 120.4 | 601.5 | 73.8% | 70.6% (1.88) | 4 (3 syncs) | Heavy WDDM spill! |
| `b1_128k_c512_s4096` | 312.9 | 31.56 | 36.80 | **106.0** | **1,723.7** | 73.7% | 68.7% (1.68) | **3 (3 syncs)** | `ple_ms` **12.4× faster**; bottleneck is `nvme_cb` (158k misses) + `cpu_busy` (2.89 s) |
| `b2_32k_q8_s4096` | 480.3 | 40.02 | 50.10 | 137.8 | 521.0 | 74.6% | 71.1% (1.73) | 3 (3 syncs) | `2039` exp (+20), `mtp_ms` 707.6, `fast_sel=1`, `needle=PASS` |
| `b2_32k_q8_nofast` | 462.8 | 39.25 | 47.59 | 132.2 | 531.1 | 74.6% | 71.1% (1.73) | 3 (3 syncs) | `2039` exp, `fast_sel=0`, `needle=PASS` |
| `b2_32k_q8_nomtp_nofast` | 451.2 | 42.24 | 53.36 | 120.3 | 533.1 | 73.5% | 73.4% (1.78) | 3 (3 syncs) | `2019` exp, `mtp_ring=0`, `fast_sel=0`, `needle=PASS` |
| `b2_32k_q4_s4096` | 470.2 | 37.39 | 46.48 | 117.9 | 535.0 | **75.1%** | 70.2% (1.66) | 5 (3 syncs) | **`2132` exp (+113!)**, `QSA_Q4=1`, `fast_sel=1`, `needle=PASS` |
| **`b2_32k_q4_nofast`** | 470.0 | **43.59** | **55.98** | **106.6** | **435.3** | **75.1%** | 70.2% (1.66) | 5 (3 syncs) | **32K CHAMPION!** `2132` exp (+113), `mtp_ms` **627.9**, `24.2 ms/round`, `needle=PASS` |
| `b2_128k_q4_s4096_nofast` | 340.2 | 36.60 | 44.68 | **108.5** | 1,539.0 | 74.3% | 68.2% (1.70) | 3 (3 syncs) | `2132` exp, `mtp_ms` **688.7 (-33%)**, `disk=1261.9 MiB`, `needle=PASS` |
| **`b2_128k_q4_s8192_nofast`** | **352.4** | **39.22** | **47.48** | 132.9 | **910.4** | 72.6% | 65.2% (1.73) | 4 (3 syncs) | **`2080` exp**, `mf_miss` **72,419 (-54%)**, `disk=1261.9 MiB`, `needle=PASS` |
| `b3_128k_q4_s4096_l2` | **407.7** | 39.82 | 48.60 | 148.1 | **74.7** | **75.4%** | 68.9% (1.69) | 4 (3 syncs) | `l2_hit=144,333/0` (100%!), `cpu_busy` **2,466.8 ms (L3 pollution!)**, `needle=PASS` |
| **`b3_128k_q4_s8192_l2`** | **406.0** | **42.65** | **52.80** | 150.5 | **39.2** | 74.9% | 69.9% (1.65) | 4 (3 syncs) | **128K CHAMPION!** `l2_hit=73,042/0`, `nvme_cb` **43.9× faster!**, `mtp_ms` **660.6**, `needle=PASS` |
| `b35_128k_nt_l3` | 393.9 | 34.86 | 43.37 | 125.7 | 45.1 | 75.1% | 70.4% (1.71) | 5 (3 syncs) | **REJECTED** (`_mm512_stream_si512` + `sfence` starved DDR5 -> `cpu_busy` **3,113 ms**) |
| `b35_128k_nt_avx512_gpref` | 376.5 | 38.76 | 43.77 | 117.8 | 41.3 | 73.1% | 68.6% (1.68) | 3 (3 syncs) | **REJECTED** (`nt` copy hurt; reverted) |
| `b35_128k_clean_avx512_gpref` | 391.9 | 38.57 | 42.22 | 147.4 | 40.2 | 72.7% | 66.4% (1.57) | 3 (3 syncs) | `AVX512=1`+`gpref=1` slower than default (`cpu_busy` 3,075 ms, `draft` 66.4%) |
| `b35_32k_clean_s8192` | **502.8** | **39.79** | **51.58** | 158.3 | **0.17** | 73.8% | 68.1% (1.84) | 3 (3 syncs) | `slots=8192` -> **0 NVMe misses at 32K!** (bg desktop GPU 57% idle) |
| `b35_32k_avx512_s8192` | **524.5** | 39.18 | 50.62 | 146.4 | **0.15** | 73.0% | 66.1% (1.63) | 3 (3 syncs) | `AVX512=1` slightly faster pp, slightly slower decode -> keep default AVX2 |
| `b3_512k_1mctx` | 215.0 | 32.15 | 39.61 | 143.9 | 598.9 | **75.7%** | 68.0% (1.66) | 5 (2 syncs) | **`523,615` tok**, `l2_hit=153,519/13,435`, `cpu_busy=2,700.6`, `disk=5,116.9 MiB`, `RAM free=1.26 GiB`, `needle=PASS` |
| `b4_512k_1mctx` | 168.6 | **33.32** | **42.32** | **117.0** | 1,109.3 | 73.0% | **71.6% (1.82)** | 4 (2 syncs) | **`523,615` tok**, `RAM_MB=1024`, `qsa_fast>=131K`, `cpu_busy=2,237.8 (-463 ms!)`, `RAM free=5.71 GiB`, `non-NVMe=7.96 s!`, `needle=PASS` |
| `b4_512k_buffered` | 183.7 | 27.58 | 30.67 | 135.2 | 3,278.4 | 71.5% | 70.1% (1.74) | 4 (2 syncs) | **REJECTED** (`STRATA_MFLASHKV_BUFFERED=1`): `ssd_r_ms=3,162.5 ms` (**3.2× slower** than `NO_BUFFERING` `993.2 ms`!), `cpu_busy=3,156 ms`, `disk=5,116.2 MiB`, `needle=PASS`, `errors=0` — Windows buffered I/O serializes random 4 KiB reads and evicts GGUF weights from Standby Cache |
| `b5_512k_fast` | **206.8** | 32.43 | 39.55 | **104.0** | **781.0** | **74.7%** | 70.0% (1.71) | 4 (2 syncs) | **`523,615` tok**, `RAM_MB=2048` + prefill L2 insert, `l2_hit=140,043/18,868`, `ssd_r_ms=684.8 ms`, `cpu_busy=2,715.4 (+478 ms vs b4!)`, `gpu_wait=8,245.0`, `needle=PASS` — `2048 MiB` private L2 evicted hot CPU experts from Windows Standby Cache; Batch 6 reverts `RAM_MB=1024` + `no_insert` and adds 4-threads/block `uint4` SWAR `qsa_score_q4_dec` |

## Apples-to-Apples vs Stock `llama.cpp` (`b12977-cuda12.4`, `state/llamacpp_compare.json`)
Same `Qwen4-35B-A3B IQ4_XS` shards, exact same prompts (`5,255` and `30,788` tokens), `max_tokens=384`, `kv=q4_0`, `MTP=2`, `temp=0`, `-t 6`, all `needle=PASS`:
| Suite | Metric | `llama.cpp` | **Fastly (1M ctx)** | Speedup |
|---|---|---:|---:|---:|
| 4K (`5,255` tok) | Prefill `pp` | `127.24 t/s` | **`302.50 t/s`** | **`2.38×`** |
| 4K (`5,255` tok) | COLD `tg` | `31.86 t/s` | **`42.35 t/s`** | **`+32.9%`** |
| 4K (`5,255` tok) | WARM `tg` | `38.17 t/s` | **`48.76 t/s`** | **`+27.7%`** |
| 32K (`30,788` tok) | Prefill `pp` | `282.76 t/s` | **`470.00 t/s`** *(up to `524.5`)* | **`1.66×`** |
| 32K (`30,788` tok) | COLD `tg` | `36.24 t/s` | **`43.59 t/s`** *(up to `44.52`)* | **`+20.3%`** |
| 32K (`30,788` tok) | WARM `tg` | `36.74 t/s` | **`55.98 t/s`** | **`+52.4%` (`1.52×`)** |
| 1M startup probe | `-c 1048576` | Started in `15.6 s` (unfilled) | Filled `523,615` tok (`42.32 t/s`, `needle=PASS`) | Real NVMe-backed |

## Baseline Table (`ctx=1048576`, `kv=q4`, `mtp=2`, `threads=6`, `vram-margin=640`, `slots=4096`)
| Run | `pt` | `cached` | `pp t/s` | `tg t/s` | `ple_ms` | `nvme_cb_ms` | `mf_miss` | `exp_hit` | `cpu_busy_ms` | `draft%` (`E`) | `flush` | `needle` | `disk MiB` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 4K COLD | 5,255 | 0 | 183.3 | **33.62** | 2,149.7 (18.8%) | 0.2 | 0 | 60.4% | 3,444.3 | 68.1% (1.61) | 14 (132 syncs) | PASS | 60.5 |
| 4K WARM | 5,255 | 5,250 | — | **38.70** | 1,915.3 (19.3%) | 0.2 | 0 | 73.4% | 2,364.3 | 68.7% (1.61) | 16 (132 syncs) | — | — |
| 4K RU_DIALOGUE | 5,758 | 5,250 | 272.0 | **43.15** | 1,608.0 (18.1%) | 0.1 | 0 | 70.1% | 2,336.6 | 68.9% (1.84) | 13 (121 syncs) | — | — |
| 4K PYTHON_CODE* | 5,705 | 13 | 557.5 | **39.28** | 1,994.9 (20.4%) | 0.1 | 0 | 61.7% | 2,853.5 | 67.9% (1.92) | 13 (132 syncs) | — | — |
| 32K COLD | 30,788 | 0 | 277.0 | **34.40** | 1,893.7 (17.0%) | 626.6 | 41,114 (1.59%) | 56.7% | 3,351.6 | 69.4% (1.73) | 13 (132 syncs) | PASS | 335.4 |
| 32K WARM | 30,788 | 30,783 | — | **41.90** | 1,245.3 (13.6%) | 601.9 | 36,309 (1.45%) | 73.5% | 2,086.0 | 73.4% (1.78) | 14 (132 syncs) | — | — |
| 128K COLD (`chunk=1024`) | 128,790 | 0 | 289.8 | **30.96** | 1,697.6 (13.7%) | 1,752.8 | 176,779 (6.91%) | 52.6% | 3,380.1 | 70.1% (1.75) | 14 (132 syncs) | PASS | 1,387.4 |
| 128K WARM (`chunk=1024`) | 128,790 | 128,785 | — | **38.68** | 1,316.1 (13.3%) | 1,529.1 | 154,694 (6.03%) | 72.3% | 1,956.6 | 69.4% (1.74) | 14 (132 syncs) | — | — |

*\*Note: `PYTHON_CODE` hit `cached=13` because `RU_DIALOGUE` overwrote the 1-slot server KV cache; fixing `fastly_bench.py` genre harness next.*

## Key Bottlenecks Found
1. **`Model::ple_embed`** burns **13.3–20.4%** of total decode time (1.25–2.15 s / 384 tokens) due to synchronous uncached random `mmap` page faults on Shard 2 (10.73 GiB).
2. **`mflashkv_flush_dirty`** issues **11 × `g.sync()`** per flush (121–132 syncs per 384 tokens).
3. **`nvme_cb_ms`** is **1.53–1.75 s** at 128K (`slots=4096`, 6.0–6.9% miss rate) and runs sequentially after `q/k/v` norm+RoPE with a shared R/W mutex and unsorted reads.
4. **`qsa_select`** launches only 3 CTAs on 34 SMs (91% idle); `qsa_pool_q8` consumes 363 MiB VRAM at 1M ctx.
5. **`ExpertCache`** splits layers into 2 GiB pools; **`--pin`** is Linux-only.
