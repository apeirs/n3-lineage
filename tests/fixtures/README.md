# Test fixtures

RPC answers recorded from Neo N3 mainnet (COZ public NeoGo nodes) on 2026-11-12, with the chain read up to block
14,829,383 (`--until 14829383`). The offline tests replay them, so they need no network and always see the same
chain.

| file                   | recorded with                                                                 |
|------------------------|-------------------------------------------------------------------------------|
| `router-history.json`  | `history 0xf970f4ccecd765b63732b821775dc38c25d74f23 --until 14829383` (FlamingoSwapRouter, 11 updates) |
| `policy-history.json`  | `history 0xcc5e4edd9f5f8dba8bb65734541df7a1c081c67b --until 14829383` (PolicyContract, 2 hardfork updates; includes the 502 at block 7,299,999) |
| `orbit-history.json`   | `history 0xa5148c1a919dde8f79787effdab928a069bf1b89 --until 13500000`, recorded 2026-12-03 (orbit, a NeoGo contract: 11 updates, 4 of them back to earlier code) |
| `flm-probe.json`       | `probe 0xf0151f528127558851b39c2cd8aa47da7418ab28 --from 12782000 --until 12783000`, recorded 2026-12-12 (FLM totalSupply jump at block 12,782,705) |
| `flm-probe-sampled.json` | `probe <FLM> --from 12532215 --until 13032215 --limit 5`, recorded 2026-12-12 (too many changes: sample series) |
| `lock-5500000.json`    | `lock <BurgerNEO> <FlamingoSwapRouter> PolicyContract --at 5500000 -o pins-5500000.lock`, recorded 2026-12-15 |
| `pins-5500000.lock`    | the lock file that command wrote                                              |
| `verify-5500000.json`  | `verify pins-5500000.lock`, recorded 2026-12-15 at block 15,733,935 (BurgerNEO v1 -> v2, PolicyContract v0 -> v2) |
| `verify-5500000-neocli.json` | the same `verify` against C# neo-cli 3.10.2 (`seed1.neo.org:10332`): no historic calls |

Since 0.4.4 the tool asks for block 8,799,998 where it asked for 8,799,999: that answer was added to `policy-history.json`
and `verify-5500000.json` on 2026-12-24, and the recorded `getversion` was copied into the tapes that had none
(from `policy-history.json`; for `verify-5500000-neocli.json` from `neocli-history.json`).

Both `verify` tapes also hold `getblockheader` of their tip (fetched 2026-12-15 from `mainnet1.neo.coz.io`, minus
`confirmations`/`nextblockhash`), for the head-age check; tests replay them as if run one minute after that block.
| `router-check.json`    | `check 0xf970f4ccecd765b63732b821775dc38c25d74f23 builds/router-v3/...`        |
| `status.json`          | `status` on the router, PolicyContract and FLM                                 |
| `status-missing.json`  | `status` on a hash that is not deployed (`Unknown contract`)                   |
| `builds/router-v3`, `builds/router-v11` | the router's manifest and NEF at v3 and v11, rebuilt byte-exact from the on-chain `ContractState` |

To re-record, add `--record tests/fixtures/<file>.json` to the same command. Keys are
`[method, params]`; values are the node's `result`, or `{"__error__": ..., "code": ...}` for an error.
