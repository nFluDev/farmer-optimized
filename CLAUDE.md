# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A self-hosted private server plus patched web client for **Farmer Reborn** (a Unity WebGL game whose backend is SpacetimeDB at `farmerreborn.de`). The unmodified upstream Unity client is served from `game/`. The Python server speaks the SpacetimeDB v2 websocket protocol closely enough that the client runs against it. It is meant for a handful of players (the owner and family), so everything lives in one process. Log messages and UI strings are Turkish; match that.

## Commands

There is no build step or linter.

```bash
pip install -r requirements.txt   # brotli is mandatory; psycopg2-binary and redis are optional
./start.sh                        # same as: python3 server.py [port]   (default PORT=5555)
docker compose up -d              # Dockerfile runs `python3 server.py`, mounts ./offline_data
python3 tests/test_e2e.py         # ~3.5 min, 200+ checks: real server + fake clients over real HTTP/WebSocket
REDUCER_DEBUG=1 ./start.sh        # logs every reducer call the client sends with its raw args (hex), to see what the client really asks for
```

`tests/e2e_harness.py` models the client's table cache the way the SpacetimeDB SDK bundled in `offline_data/server_module.js` does (rows keyed by primary key with a reference count) and `assert_synced` proves the client cache equals what the server believes it sent. Storage is in memory, so tests never touch `offline_data/` or a database. Add a scenario there for every rule you add or change. The Unity client itself cannot be driven from tests, so confirm visual changes in the browser.

## Architecture

`server.py` is only the HTTP/WebSocket entry point. Everything else is in `farmer/`:

| module | role |
| --- | --- |
| `wire.py` | websocket frames, BSATN row lists, SpacetimeDB v2 server/client messages (pure functions) |
| `auth.py` | PBKDF2 passwords, HS256 id tokens, persistent refresh tokens, in-memory websocket tokens, login throttling |
| `saves.py` | starter farm, load-time repairs, persistence through `db_manager` |
| `data.py` | static game data and pure rules: XP/levels, daily rewards, wheel, farmer pass, shop, object configs, the parsed world template |
| `rows.py` | row serializers (game state -> the bytes the client's table definitions expect) |
| `world.py` | `World` / `Session` / `Connection`: shared state, SQL subscription engine, sync, presence, chat, friends |
| `reducers.py` | the game rules, one function per upstream reducer |
| `progress.py` | achievements and the money/XP/dust their rungs pay |
| `village.py` | the shared village: tiles, hands, farmhand NPCs, crates, the project (ticks every 2 s) |

### The one idea that keeps clients correct: sync, don't patch

A client keeps a ref-counted cache of every row it was sent, so it only stays right if the server never lets it drift. Reducers therefore **never build table rows or deltas**. They validate, change `ctx.save` / world state, or raise `Reject` (nothing changes; `dispatch` rolls back a snapshot). After the reducer, `World.flush` re-evaluates every connection's subscriptions and sends exactly the difference against what that connection already holds (`Connection.mir`). The caller gets it inside its ReducerResult, everyone else (other devices of the same account, other players who can see the change) gets a TransactionUpdate. To expose a new table, add a provider to `World.providers` that returns `(pk, row, columns)` tuples. Do not send rows by hand.

- Subscriptions are real: `handle_subscribe` parses the client's `SELECT * FROM ... WHERE ...` (subset in `world.parse_query`) and answers whatever query set id it uses. The client sends its own Subscribe/Unsubscribe when it enters the marketplace, visits a farm or returns home (`SubscribeToMarketplace`, `SubscribeToLocation`, `UnsubscribeFromPlayerContext` in its code); answering `Unsubscribe` with `UnsubscribeApplied` (plus dropped rows when `SendDroppedRows`) is required or its cache keeps stale rows.
- The first big subscription (the one containing `achievement` and `gold_wheel_reward`) is served from the world template (`offline_data/official_world_template_modded.bin`, parsed by `data.template_tables()`), with player-specific and live tables replaced by provider output, other players' leaderboard/badge/claim rows stripped, and wheel tables rewritten with the configured weights.
- Each account has its own 32-byte identity (`users` record `identity`, printed big-endian in queries, little-endian on the wire: `auth.identity_bytes`) and `player_id` (from 1,000,001). Several devices can share one `Session` (one authoritative `save`, one presence).
- `build_*` helpers must split multi-row blobs by the fixed row length; `wire.encode_row_list` picks FixedSize or RowOffsets for you.
- **Reducer wire names are not always the module's names**: the SDK snake-cases `queueFarmActionV2` to `queue_farm_action_v_2` (extra underscore) and likewise `queue_machine_work_v_2`. `tests/fixtures/client_reducers.json` lists every name the Unity client can send (taken from its own data); the test suite fails if one is neither implemented nor skipped on purpose.
- Load-time repairs in `saves.load_user_save` run on every server start and login and persist what they change, so they must be exactly right: an object's `object_type` follows `data.kind_of_object(object_id)` (trees 1xxx, animals 2xxx, buildings 3xxx, decorations 4xxx, machines 5xxx); a blanket "everything above 3000 is a decoration" once made the client lose tractors, harvesters and buildings (blank sprite, no menu) after every restart. Machines cannot be stored upstream, so `repair_warehouse` puts any found in the warehouse back on the farm.
- Ids that other players can see (`farm_tile.id`, `stall_animal.id`) are unique across players: each player owns a block of `saves.ID_BLOCK` ids (`saves.renumber_ids`). Reusing small shared ids makes the client overwrite one farm with another as soon as two farms are visible.
- Hired work: a worker is a visitor whose presence has `job` plow/harvest on someone else's farm. `reducers.farm_for` resolves whose farm an action touches, `Ctx.touch` snapshots/persists every save a reducer changes, and rewards follow upstream `harvestReward` (worker gets half scaled by level for one job energy, owner gets the full harvest +10%). Passive job energy / fuel regeneration is `data.apply_regen`, run before every reducer.

### Game rules come from the upstream module

`offline_data/server_module.js` is the upstream compiled SpacetimeDB module (about 4 MB, minified; do not edit). Before changing a rule, read the matching reducer there and port it faithfully: XP/level goes through `data.add_xp_and_level` (level-up gold and dust), the daily reward uses `offline_data/daily_reward_config.json` and the `last_login_date`/`login_streak` fields (the client re-offers the reward whenever `my_resources.lastLoginDate` is not today), shop prices and amounts come from the template's `shop_offer` table, farm expansions from its `expansion_config` table (all 16 steps up to 24x24; never retype such a table by hand, a truncated copy makes the server reject what the client still draws), object costs from the template/config tables (`data.object_config`), fertilizer/feed speed-ups are a share of the TOTAL grow time, harvest requires ripeness, special (gold) seeds are consumed from `save['special_crops']`. Wheel and Farmer Pass amounts are read from the same template tables the client displays; **only the wheel weights are ours**, in `offline_data/wheel_odds.json` (gold and gold ticket are favoured so spinning pays for itself; `/game/api/wheel/odds` feeds the page's odds dialog).

Implemented beyond solo farming: hiring a worker for plowing or harvesting (`invite_job`/`accept_job`/...), barn animals (stalls), machines (tractor, harvester, seeder, fertilizer machine; a queued batch is carried out at once instead of one tile per 500 ms), the village, gifts, layout boosters with timed boosts, starter goals and the beginner grow-time boost, crop drying, work-faster batch harvest, building expansion, passive energy/fuel regeneration.

Deliberately not implemented (the client gets an empty result and the server logs `uygulanmamış`): the job board listings (`post_job_listing`, `take_job_listing`, `cancel_job_listing`), polls, announcements, admin/chat commands and payments. `offline_data/features.json` switches the four features that the public game ships disabled (gifts, villageFarm, earlyGame, layoutBoosts) on; set one to `disabled` to hide it. Placement overlap/bounds is not validated server-side (upstream's hitbox rules are not ported; the client prevents invalid placement), and the quest board uses invented quest templates, not upstream's `quest_template` rules.

### Persistence (`db_manager.py`)

Read path Redis -> PostgreSQL -> local JSON, with dual writes, and it degrades gracefully when infrastructure is missing. Farm saves: `player_saves`; accounts: `users`; small shared documents (friend links, chat and whisper history, refresh tokens, the signing key): `world_state` / `offline_data/world_<key>.json` (gitignored). `DATABASE_URL`/`REDIS_URL` override the defaults, which are hardcoded Dokploy-internal hosts with credentials; do not copy them elsewhere. `server.py` calls `db_manager.init_db()` **at import time**: it creates the tables and copies the local JSON mirrors into PostgreSQL only where PostgreSQL has no row yet (never overwriting). **Nothing wipes accounts or saves automatically.** An old one-time reset (`prod_release_clean_v7`) TRUNCATEd both tables on deploy and the JSON mirrors then brought the saves back but not the accounts; it is gone and `tests/test_e2e.py` (H14) guards against its return. A deliberate reset is manual: empty `users` and `player_saves`, flush Redis, delete `offline_data/saves/` and `users.json` (or the mirrors refill the tables). `World.account` falls back to storage when an account is missing from memory, and `db_manager.db_create_user` never overwrites an existing account. `SERVER_SECRET` (env) overrides the generated signing key.

### Client (`game/`)

`game/index.html` is the upstream page (`real_remote_index.html` is the untouched snapshot for diffing) with injected JS: a `window.WebSocket` wrapper that rewrites `farmerreborn.de` to the current origin, the QoL overlays (crop calculator fed by `crops_data.json`, account manager, notepad, drag-assist, login/register modal) and the wheel odds dialog. Authentication is only the websocket token; never put a user name in the URL. The upstream build version `20261020102358` is pinned in `game/Build/*`, the Addressables catalog, `index.html` and `clean_corrupted_cache`; a client update means changing all of them.

## Conventions

Commit messages use conventional prefixes (`fix:`, `feat:`, `perf:`). `README.md` is in Turkish and covers Dokploy deployment (port 5555, domain via the `DOMAIN` env var).
