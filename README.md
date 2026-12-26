<p align="center">
  <img src="assets/readme/banner.png" alt="Luminar: watch GossipSub score, graft and prune a mesh under attack, live" width="1280">
</p>

<p align="center">
  <a href="https://github.com/yashksaini-coder/luminar/actions/workflows/ci.yml"><img src="https://github.com/yashksaini-coder/luminar/actions/workflows/ci.yml/badge.svg" alt="CI status"></a>
  <img src="https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12">
  <img src="https://img.shields.io/badge/typescript-5.9-3178C6?logo=typescript&logoColor=white" alt="TypeScript 5.9">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="License MIT"></a>
  <a href="https://github.com/sponsors/yashksaini-coder"><img src="https://img.shields.io/badge/Sponsor-%E2%9D%A4-ea4aaa?logo=githubsponsors&logoColor=white" alt="Sponsor @yashksaini-coder on GitHub"></a>
</p>

Luminar is a real-time simulator of libp2p GossipSub v1.1: 2–500 peers run mesh maintenance, flood publish, IHAVE/IWANT and P1–P4 peer scoring in a trio loop, and a deck.gl map draws every GRAFT, PRUNE and message hop as it happens. You inject the attack (Sybil, eclipse, partition, drop, latency) and watch which ones scoring catches and which it cannot see. Same mechanism as a beacon node, toy constants.

## See it

![The landing page: the headline "Watch a peer-to-peer network defend itself" on a hatched grid cell beside a rotating cyan pixel globe of the mesh with an "All peers gossiping" status chip, and a "Modelled on" row of libp2p, GossipSub v1.1, Ethereum, OpenTelemetry and Prometheus.](assets/readme/landing.png)

![Stage theme, hero layout, the sybil-eclipse recording from T+8 s: five Sybils graft in and flood, P4 scoring prunes them into hollow diamonds within two heartbeats, then four silent attackers close around peer-10 and scoring never sees them; the narrator caption names each phase and the lower-third ticker tracks delivery, mesh degree, hops, latency, attackers and invalid messages.](assets/readme/demo-sybil-eclipse.gif)

![The recorded mainnet block wave on the Geo layout: 138 real observer nodes light up across the world map in the order they first saw the block of slot 15466393, with the slot, first sighting and p50 in the ticker. Arrival at observer nodes, not mesh paths; data from ethPandaOps (CC BY 4.0).](assets/readme/mainnet-wave.gif)

Both recordings play offline with no backend: `http://localhost:3000/reels/sybil-eclipse/?theme=stage&hero=1` is the first one in stage mode.

**Demo film** (52 s, voiced, captions in [`demo-16x9.vtt`](web/public/video/demo-16x9.vtt)): [`web/public/video/demo-16x9.mp4`](web/public/video/demo-16x9.mp4). It is the real UI filmed frame by frame from a recording, scored from the same script, and rebuilds from a clean checkout: `make demo-record && make demo-render` ([demo/README.md](demo/README.md)).

## Why

Hermes, Xatu and the ProbeLab dashboards record what the real network did; a Shadow or Testground run tells you what a scripted network would do, from logs, after it finishes. Neither lets you push one peer past the prune threshold and watch the mesh react in the same second. Luminar runs the scoring loop live with the attack as a button, so the P4 penalty, the PRUNE it causes and the mesh healing around it are one visible chain of events. The eclipse case is the point: scoring prunes the loud Sybils and never sees the quiet eclipse, and the picture shows why. It teaches the rule; it does not predict your beacon node.

![Two panels, same mesh. Left, Sybil flood: five red attackers wired into the mesh, every message invalid, P4 −10 per message, score −15 in two heartbeats, PRUNE reason=score, delivery back to 100 %. Right, eclipse: four red attackers around peer-10 sending nothing, P4 stays 0, only a P3 deficit with a floor of −0.25, the mesh never reacts, peer-10 goes dark while the rest stays green.](assets/readme/loud-vs-quiet.png)

> [!NOTE]
> Same mechanism, toy constants. D=6, prune at −10, heartbeat 1 s, P1–P4 only; Lighthouse runs D=8, −8000, 0.7 s, P1–P7. Reels are reproducible recordings, not identical runs. Live data is arrival at observer nodes, ~2.5 min behind, not mesh paths. Full table under [How faithful is it](#how-faithful-is-it).

## Quick start

```bash
git clone https://github.com/yashksaini-coder/luminar && cd luminar
make install   # uv sync --all-extras + npm ci (web/), ~1 min
make dev       # backend :8000 + web :3000
```

Open http://localhost:3000/sim/ and press `Space`. For the offline demo, `make web` is enough: open `http://localhost:3000/reels/sybil-eclipse/` and the frontend replays a recorded WebSocket stream with no backend and no Wi-Fi.

<details>
<summary>Requirements</summary>

Python 3.12 with `uv`, Node 22 with `npm`. `make docker` runs both halves in one container on `:8080` and needs only Docker.

</details>

## What you can do

| control | where | what it does |
|---|---|---|
| play / pause | `Space`, command strip | runs the trio simulation; `r` resets, `f` fits the view, `Esc` deselects, `?` lists the keys |
| nodes | toolbar: 20 · 50 · 100 · 200 | rebuilds the pool; the API clamps to 2–500 |
| speed · duration | strip: 0.5 · 1 · 2 · 3 · 5 · 10× · toolbar: 1m · 2m · 5m · 10m | duration auto-pauses, default 5m; Play there extends it one step |
| layout | top centre: Force · Radial · Geo · Globe | d3-force laid out once and frozen, rings by degree, world map for observer nodes, globe with every source |
| Scenarios ▾ | 5 scripted runs | timed phases with narrator captions, table below |
| Inject fault ▾ | partition · Sybil ×1–10 (default 5) · eclipse ×4 and drop on the selected node · clear all | latency is API-only: `POST /api/fault/latency` |
| inspector | click a node or a log row | score sparkline, mesh peers vs topology peers, live events for that peer |
| Reels ▾ | `1`–`9`, `0` back to live | 5 shipped, table below |
| stage · hero | `t` · `h`, or `?theme=stage&hero=1` | projector theme for a talk; hero hides the rails, legend and tooltip and shows the lower-third ticker (the first GIF above); both persist in `localStorage` |
| share | `s` | copies the current URL with `&peer=<id>`, plus `&t=<sec>` in a paused reel, so a link opens that moment |

![The simulator on the sybil-eclipse recording at T+13.4 s, Force layout: the five Sybils sit pruned outside the mesh, peer n7 is selected and the inspector shows its score (+5.48), full mesh (6/6), mesh and topology peers and its live events; the left rail charts delivery, propagation, hops and mesh degree, the node breakdown, message counts with 40 invalid, the delivery CDF and the beats so far.](assets/readme/ui-main.png)

| scenario | topology | phases |
|---|---|---|
| `free_play` | random p=0.15 | none, 120 s |
| `gossip_benchmark` | scale-free m=2 | none, 90 s |
| `partition_test` | clustered, 2 groups | T+15 partition · T+35 clear · 60 s |
| `sybil_eclipse` | random p=0.2 | T+10 Sybil ×5 · T+25 eclipse peer-10 ×4 · T+40 clear · 60 s |
| `demo_sybil_eclipse` | random p=0.2 | T+10 Sybil ×5 · T+16 eclipse peer-10 ×4 · T+24 clear · 60 s |

| key | reel | nodes | size |
|---|---|---|---|
| `1` | `sybil-eclipse` | 50 | 3.6 MB |
| `2` | `partition-heal` | 50 | 4.3 MB |
| `3` | `healthy-publish` | 50 | 2.3 MB |
| `4` | `mainnet-block-wave` (real, slots 15466393–15466400) | 138 | 7.0 MB |
| `5` | `globe` (mainnet, real hosts and model together) | 182 | 4.2 MB |

![Radial layout of the same moment: 50 peers on rings ordered by mesh degree, the pruned Sybils on the rim, the event log streaming gossip messages on the right.](assets/readme/ui-radial.png)

<details>
<summary>Recording a reel</summary>

```bash
LUMINAR_ALLOW_RECORD=1 make backend                                                              # recording is off by default; never on a public deploy
uv run python scripts/record_reel.py record sybil-eclipse demo_sybil_eclipse --nodes 50 --duration 40 --min-score-prunes 1
uv run python scripts/record_reel.py check web/public/reels/sybil-eclipse.jsonl                  # fails on dropped events
```

A reel is the `/ws/events` frame stream written to `web/public/reels/` as `<name>.jsonl` and listed in `manifest.json`.

</details>

## Real nodes

```bash
ENGINE=real make dev                                                       # 20 real py-libp2p hosts instead of the model
uv run luminar run --scenario sybil_eclipse --engine real --out report/    # headless, writes JSON and Markdown
```

`ENGINE=real` starts actual py-libp2p GossipSub hosts on loopback TCP and feeds their traffic into the same UI. The mesh and the scores come from py-libp2p itself, and every fault does something real: a partition closes connections and refuses redials, a dropped peer's host stops, Sybils are extra hosts whose messages fail validation. It runs at wall-clock speed only.

On an i7-13620H laptop, 20 hosts use 13 % of one core and 119 MB. 50 hosts are the limit, at 75 % and 156 MB with every message still delivered; at 100, delivery collapses. Results for both engines are in the [benchmark](docs/benchmark.md).

One behaviour is ours: py-libp2p 0.8.3 only prunes when a mesh is too large, so Luminar's router adds the spec's rule that a mesh peer with a negative score is pruned at the next heartbeat.

- **Compare** (`/compare/`) plays the model, the real hosts and real mainnet arrivals side by side on one timeline.
- **Globe** (layout switch, or reel `5`) shows all three at once, each with its own source badge. Nodes on one laptop share one location, so they get labelled virtual regions; `LUMINAR_REGIONS=0` turns off the latency between them. With 142 observers, 20 real and 20 modelled peers it draws about 100 frames a second at 1440×900 on that laptop's integrated GPU.
- **Seeds:** every run has one, shown in the toolbar and written into recordings. Set it with `LUMINAR_SEED` or `--seed`. Headless model runs repeat exactly.

## Live Ethereum mainnet

Click **MAINNET** in the toolbar, start the backend with `LUMINAR_MAINNET_FEED=1`, or `POST /api/live/mainnet {"enabled":true}`. The map switches to Geo and, every 12 s, replays one slot: ~150 observer nodes (138–159 seen) light up in the order they first saw that slot's block, with first sighting and p50 in the narrator and ticker. The slot shown started 13 slots (156 s, ~2.5 min) ago, which is how long the source takes to have rows; a wave is capped at 10 s so a straggler never runs into the next slot.

What it is and is not:

- Arrival at observer nodes, not mesh paths. Nobody outside the mesh sees the path.
- ~2.5 min behind the chain, polled once per slot, degrades to "no data" when the API is slow.
- Observers are snapshot nodes with real geo coordinates; the simulated peers are hidden in the Geo layout.
- Source: ethPandaOps' Xatu arrival data (`fct_block_first_seen_by_node`), CC BY 4.0, undocumented infrastructure. Notes in [docs/research-live-network.md](docs/research-live-network.md).

```bash
uv run python scripts/mainnet_to_reel.py --slots 8 --out mainnet-block-wave   # offline twin: eight real slots as a reel
```

## Observability

Luminar exports seven of the series a beacon node exports, under the same names, so the same dashboard queries work on both (not the same numbers). `/metrics` speaks Prometheus text with Lighthouse's `gossipsub_*` names: `gossipsub_mesh_peer_counts`, `gossipsub_mesh_peer_churn_events`, `gossipsub_mesh_peer_inclusion_events`, `gossipsub_score_per_mesh`, `gossipsub_topic_iwant_msgs`, `gossipsub_topic_msg_published`, `gossipsub_topic_msg_recv_counts`. Message traces go out as OTLP/JSON to `<endpoint>/v1/traces` (scope `luminar.gossipsub 0.1.0`, `LUMINAR_OTLP_TRACE_PCT` default 5, flushed every 1 s). The model hand-rolls OTLP because its clock is simulated. Real nodes use the OpenTelemetry SDK through [`luminar-otel`](packages/luminar-otel/README.md), and their signals reach Jaeger, Prometheus and Luminar through an OpenTelemetry Collector, so a node on another machine shows up in the UI within seconds. Every series carries a `source` label, `model` or `real`.

```bash
make otel-up                                                     # Collector :4318, Jaeger 2.22 :16686, Prometheus 3.5 :9090, Grafana 12.1 :3000
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 make backend   # backend with trace export on
make otel-smoke                                                  # one message: Luminar → OTLP/JSON → Jaeger, round trip
curl localhost:8000/metrics                                      # Prometheus text, scraped every 5 s
```

![Grafana dashboard "Luminar GossipSub", simulation row: mesh peers per topic, churn by reason, score heatmap, delivery ratio and end-to-end propagation, with three orange annotation lines at the Sybil, eclipse and clear phases; two beacon-node panels with the same queries sit below the fold.](assets/readme/grafana.png)

![Jaeger, one message's trace: a gossipsub.publish root at the origin peer and one gossipsub.forward child per mesh hop, 50 spans five deep, 131 ms end to end. IHAVE/IWANT pulls are separate gossipsub.iwant spans linked to the root.](assets/readme/jaeger.png)

Prometheus, Grafana and the Collector bind to loopback; Jaeger's UI binds all interfaces. `make otel-up-remote` adds a token-protected receiver on `:4319` for nodes on other machines. Real peers can post into the same pipeline through `POST /api/telemetry/submit` or `WS /ws/telemetry`; a TELEMETRY badge appears when they do.

## How faithful is it

Short version; the full table is in [docs/protocols.md](docs/protocols.md#how-faithful-is-it).

| rule | Luminar | Lighthouse / spec | status |
|---|---|---|---|
| mesh degree D / D_low / D_high | 6 / 4 / 8 | 8 / 6 / 12 | toy constants |
| heartbeat | 1 s | 0.7 s | toy constant |
| score thresholds (graft / prune) | −5 / −10 | −4000 / −8000 / −16000 | toy constants, same decision structure |
| score components | P1–P4 | P1–P7 | P5, P6, P7 not modelled; with `ENGINE=real` they are py-libp2p's |
| eclipse visibility to scoring | P3 deficit only, floor −0.25 | same shape | faithful to the mechanism |
| flood publish, IHAVE/IWANT | first hop to all neighbours; pulls at heartbeat granularity | same; async RPC | faithful; simplified timing |
| signatures, validation, IDONTWANT | none | real | not modelled; signatures and validation are real with `ENGINE=real` |
| determinism | seeded; headless model runs repeat exactly, live ones follow the wall clock | — | reproducible recordings, not identical runs |

## Architecture

The simulation runs in a trio loop on a background thread; the API is asyncio (uvicorn). Cross-thread calls go through `trio.from_thread`, and nothing in an asyncio handler blocks the trio loop. One WebSocket carries everything to the browser.

```mermaid
flowchart LR
  subgraph backend ["backend · Python 3.12 · FastAPI"]
    trio["trio loop on a thread<br/>SimulationEngine · GossipEngine<br/>FaultInjector · Scenarios"]
    bus["EventBus<br/>ring 50 000 · 23 event types"]
    api["asyncio API<br/>46 routes · /metrics · OTLP export"]
    feed["MainnetFeed<br/>polls ethPandaOps once per slot"]
    trio --> bus
    feed --> bus
    bus --> api
    api -. "trio.from_thread" .-> trio
  end
  subgraph frontend ["web · Next.js static export · React"]
    store["lib/store.ts · zustand"]
    map["deck.gl + d3-force<br/>Force · Radial · Geo"]
    ui["rails · inspector · narrator"]
    reels["public/reels/*.jsonl"]
    store --> map
    store --> ui
    reels -- "offline replay" --> store
  end
  api -- "/ws/events · orjson · 20 Hz" --> store
  api -- "/api/* REST" --> store
  api -- "OTLP/JSON" --> jaeger["Jaeger"]
  api -- "/metrics" --> prom["Prometheus · Grafana"]
```

| path | what lives there |
|---|---|
| `backend/simulation/` | engine, clock (play / pause / seek / speed), node pool 2–500 |
| `backend/gossip/` | the model (GossipSub v1.1, P1–P4 scorer, traces) and `real.py`, the py-libp2p engine |
| `backend/cli.py`, `headless.py`, `report.py` | `luminar run`: headless runs and benchmark reports |
| `packages/luminar-otel/` | tracer adapter and OpenTelemetry instrumentation for py-libp2p GossipSub |
| `backend/fault/` | partition, Sybil, eclipse, drop, latency |
| `backend/topology/` | 8 generators: random, scale-free, clustered, small-world, complete, ring, star, tree |
| `backend/events/` | bus with a 50 000-event ring (`LUMINAR_RING_SIZE`), 23 typed events, `/ws/events` batched at 50 ms |
| `backend/concurrency/` | stream semaphore 64, DHT semaphore 8 |
| `backend/scenarios/` | 5 scripted scenarios, timed phases, narrator captions |
| `backend/live/` | mainnet feed |
| `backend/otel/` | OTLP/JSON exporter, Prometheus `/metrics` |
| `backend/telemetry/` | ingest from real peers, OTLP receiver for the Collector |
| `backend/metrics/` | collector behind the stats panel |
| `web/app/` | routes: `/` landing, `/sim/`, `/reels/[name]/` |
| `web/components/map/` | deck.gl renderer, frozen d3-force layout, icon atlas |
| `web/components/sim/` | toolbar, command strip, rails, inspector, narrator, legend |
| `web/components/dither/` | Bayer 8×8 dither, halo ring, diamond, stamp, loupe |
| `web/lib/` | zustand store, REST + WebSocket + reel player, `copy.ts` |
| `web/remotion/` | the launch video (`npm run video`, local Chrome) |
| `scripts/` | `record_reel.py`, `mainnet_to_reel.py`, `otel_smoke.py` |

Swagger at http://localhost:8000/docs: 24 GET, 20 POST, 2 WebSocket routes. Details in [docs/architecture.md](docs/architecture.md) and [docs/backend.md](docs/backend.md).

## Development

```bash
make check       # lint + test + web-check + build (ruff, pytest, tsc/eslint/unit tests, next build)
make test        # uv run pytest tests/ -v, 196 tests in 23 files, trio mode
make lint        # ruff check + ruff format --check, line length 100
make typecheck   # cd web && npx tsc --noEmit
make web-check   # tsc + eslint + unit tests
make fmt         # ruff format
```

Tests are `async def` under trio; a fixture builds `EventBus` → `SimulationClock` → engine by hand, see `tests/test_gossip_engine.py`. Commits follow `type(scope): message` with scopes `backend`, `web`, `video`, `deploy`.

## Deploy

```bash
make docker      # builds web/, serves it with the backend from one container on :8080
```

`.do/app.yaml` uses the root `Dockerfile` (one container, 50 nodes). The hosted demo is split: the site on Vercel, the backend on AWS Lightsail from `Dockerfile.backend` (`make deploy-aws`). Set `LUMINAR_ADMIN_TOKEN` on anything public: every non-GET request then needs an `X-Luminar-Token` header and visitors get a read-only viewer plus the reels.

<details>
<summary>Environment variables</summary>

| variable | default | |
|---|---|---|
| `PORT` | 8080 | container port |
| `ENGINE` | model | `real` runs py-libp2p hosts (at most 50) |
| `LUMINAR_SEED` | random | seed for every random draw |
| `LUMINAR_REGIONS` | 1 | real engine: `0` removes the virtual-region latency |
| `LUMINAR_INGEST_TOKEN` | unset | accepted only by `/api/otlp/*`, for the Collector |
| `LUMINAR_NODE_COUNT` | 20 | peers at startup |
| `LUMINAR_LOG_LEVEL` | INFO | Python and uvicorn log level |
| `LUMINAR_ADMIN_TOKEN` | unset | when set, non-GET requires `X-Luminar-Token` |
| `LUMINAR_ALLOW_RECORD` | unset | `1` enables `/ws/events?record=<name>`; never on a public deploy |
| `LUMINAR_MAINNET_FEED` | unset | `1` starts the mainnet feed at boot |
| `LUMINAR_RING_SIZE` | 50000 | event ring buffer, ~12 MB; raise it on a laptop, not on a 512 MB instance |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | enables OTLP/JSON trace export |
| `LUMINAR_OTLP_TRACE_PCT` | 5 | percentage of message traces exported |
| `NEXT_PUBLIC_API_URL` | same origin | build-time; where the frontend finds the API |

</details>

## Docs

- [docs/architecture.md](docs/architecture.md): threading model, data flow, REST and WebSocket contracts
- [docs/benchmark.md](docs/benchmark.md): model and real nodes under the same attack, with the commands to repeat it
- [docs/protocols.md](docs/protocols.md): GossipSub v1.1, P1–P4 scoring, backoff, semaphores, the faithfulness table

More in [docs/](docs/).

## License

[MIT](LICENSE).
