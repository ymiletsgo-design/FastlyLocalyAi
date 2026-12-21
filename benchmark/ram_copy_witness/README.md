# Portable RAM copy witness · benchmark support

This header is a small offline primitive for a future NVMe-versus-RAM comparison. It is **not** a performance optimization, a Windows adapter, an ETW collector, or a result on a filled 1M-token context. It does not change the engine or produce a claim about disk I/O or tokens per second.

The C++17 primitive owns one backend for one short, single-writer request. It validates the 4/8 KiB block plan and bound of 256 MiB, loads and seals a source buffer, surveys its logical span before and after the interval, and delivers exact blocks to pre-sized caller-owned staging. It counts a copy only after the backend reports success and checks that every unique block was visited. The backend must actually own the source, perform the copy, provide reliable monotonic ticks and report per-page observations. A fake backend is not evidence about hardware.

The result **observed_at_both_surveys_only** means just that. A survey may be batched and is not atomic, and snapshots on either side do not establish continuous residency. A missing page or omitted flag leaves **State::hold**, retaining the already counted copies. There is no implicit proof of zero disk reads, unchanged replay payload/committed IDs, or GPU consumption.

## Offline smoke

Run from the repository root with an existing C++17 compiler:

~~~sh
out=$(mktemp -d)
c++ -std=c++17 -O2 -Wall -Wextra -Wpedantic -Werror \
    benchmark/ram_copy_witness/smoke.cpp -o "$out/ram-copy-witness-smoke"
"$out/ram-copy-witness-smoke"
~~~

The fixture actually copies patterned bytes into a private staging vector and checks its sentinels. It covers a complete two-survey result, a nonresident post page, an omitted post flag, an overflowing destination offset, and a replay that copies the right total bytes but misses distinct blocks. Time and page flags are simulated. No Windows components, capture files, networking, engine, or GPU are needed.

This is deliberately the first narrow change. A native backend, independent closed trace / provider coverage, matching digests across arms, and a separate benchmark run must be reviewed and verified independently before using this primitive for any hardware claim.
