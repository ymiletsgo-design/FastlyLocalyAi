# Combined Fastly host fixtures (separate integration check)

Offline POSIX/CPU tool. It addresses one specific integration problem: the two **original** standalone checks from engine PRs #6/#7 correctly reject the reviewed combined source from #4/#6/#7/#8/#9 because their outside-region inputs differ. Do not edit those tests or use this script on a different revision. The script belongs **outside** the engine checkout; adding it there would (correctly) change the candidate. It neither creates nor checks out the engine combination.

Requirements: Python 3.10+ without `-O`, a local Git checkout with the shipped source history and staged or committed tree `9caeeaa6a0f40df853d7923c9dd92586b348c640`. Use the clean exact checkout, not a dirty development tree. The check compares all 500 tracked files including modes and verifies the whole snapshot SHA-256, including files irrelevant to either trace. Nonignored additions, tracked modifications or missing objects cause a refusal. The private snapshot restores each Git file mode (488 regular 0644 files and 12 executable 0755 files); every copy is reopened and its bytes and final mode must match before a fixture can run. Ignored build products are not copied or used. The input index, branches and working files are read-only; tests run from a private temporary snapshot. The receipt is about **that snapshot**, not later changes.

```sh
python3 -I -S combined_host_fixtures.py --repo /path/to/engine --check-only
python3 -I -S combined_host_fixtures.py --repo /path/to/engine \
  --rustc /path/to/installed/rustc --cudarc-core /path/to/cudarc-0.19.10/src/driver/safe/core.rs
```

`--check-only` verifies sources but does not run the host fixtures. Full mode first confirms each unmodified standalone driver still refuses with its specific original explanation. It then generates separate temporary drivers: only whole-file attribution changes for the pinned combined inputs; original region checks, assertions, generated Rust and expected traces are retained. For argmax the consumer bodies must equal the published #7 bodies, and the remainder must match #6. Both host programs compile sequentially with the supplied local `rustc`, the locked cudarc source is pinned by digest, and trace output must match the independent combined run. No Cargo, package installation, CUDA/HIP, Windows execution, model weights, performance or acceptance evidence is involved.

Tests: `python3 -m unittest discover -s benchmark -p test_combined_host_fixtures.py -v`. Supply `FASTLY_COMBINED_ENGINE` to enable the exact-checkout and unrelated-change tests, and `FASTLY_COMBINED_RUSTC` / `FASTLY_CUDARC_CORE` to enable the end-to-end host test. Without those explicit paths the integration tests are reported as skipped, not passed.
