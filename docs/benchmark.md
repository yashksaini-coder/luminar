# Benchmark: Sybil then eclipse, model and real nodes

The `sybil_eclipse` scenario, run once on each engine with the same topology, attack times and seed.
Five Sybils flood the mesh at T+10 s, `peer-10` is eclipsed at T+25 s, and the faults clear at T+40 s.

| metric | model | real py-libp2p hosts |
|---|---|---|
| Time to prune a Sybil, median | 1.8 s | 0.303 s |
| Sybils pruned | 5 of 5 | 5 of 5 |
| Delivery ratio before the attack | 1.0 | 1.0 |
| Delivery ratio under attack | 0.978 | 0.964 |
| Propagation p50 | 53.7 ms | 13.4 ms |
| Propagation p95 | 103.0 ms | 42.2 ms |
| Duplicates per message | 31.32 | 29.16 |
| Messages measured | 110 | 113 |

- **Setup:** 20 honest peers, 38 links, seed 1, 60 s, commit `65885b734c1c`.
- **Machine:** 13th Gen Intel(R) Core(TM) i7-13620H, 16 threads, 23.1 GB RAM, Linux x86_64, Python 3.12.14, libp2p 0.8.3.

## Reproduce it

```bash
make install
uv run luminar run --scenario sybil_eclipse --engine model --seed 1 --out report/   # under a second
uv run luminar run --scenario sybil_eclipse --engine real --seed 1 --out report/    # 60 s, real time
```

The model gives exactly these numbers on any machine. Real hosts exchange real packets, so their
timings move from run to run: earlier runs of the same command gave a median prune time of about 0.5 s.

## What the numbers mean

- **Time to prune** runs from a Sybil's first GRAFT until the last honest peer has pruned it. Both
  engines prune on a one-second heartbeat, so where the attack lands inside that second matters.
- **Delivery under attack** falls because `peer-10` is cut off during the eclipse. In the model it still
  gets messages through IHAVE/IWANT; the real eclipse closes its honest connections, so it gets nothing.
- **Propagation** is publish to receipt over mesh hops. The model draws 5–50 ms per hop. The real hosts
  here use plain loopback links, so theirs is protocol and CPU time, not network distance. Add
  `--regions` to give each link the latency between two virtual regions.
- **Not a statistical study:** each column is one run with one seed.

## How many real hosts fit on a laptop

All hosts share one Python process, so one CPU core is the limit. Measured on the machine above with
about eight links per host and up to five messages a second:

| hosts | CPU (of one core) | memory | delivery | propagation p50 |
|---|---|---|---|---|
| 20 | 13 % | 119 MB | 100 % | 33 ms |
| 50 | 75 % | 156 MB | 100 % | 405 ms |
| 100 | 98 % | 207 MB | 39 % | 8.2 s |

`ENGINE=real` therefore runs at most 50 hosts, plus up to 14 attackers. Twenty is comfortable; at 50,
messages already queue for the CPU.
