# Changelog

## 0.4.5 (2026-12-25)

- `history`, `verify`: when the node refused application logs of an update's block, the output said "no matching event in the
  block's application logs" or "tx not found in the block's logs". It now says how many logs could not be read and the
  node's reason. The versions found and the exit codes are unchanged.

## 0.4.4 (2026-12-24)

- `history`, `verify`, `diff` and `probe` no longer ask a node for the block before a hardfork. NeoGo 0.123 answers 502
  to every historic call at 7,299,999, and each run sent that request to every endpoint in turn. The update is found from
  the application log of the hardfork block, as before.
- `probe` says when a value changed at a hardfork block, because the change may be in the block before it.
- README samples after the Huyao hardfork (mainnet block 15,990,000, 2026-12-24).

## 0.4.3 (2026-12-24)

Answers with data missing or cut off, found by removing one item at a time from recorded mainnet answers:

- `history` and `diff` stop (exit 2) when a counted version has no state, when the node's oldest state is not the
  deploy, or when its old state ends before the current version. They printed a shorter or wrong history, exit 0.
- `history` says when an update's transaction was not found and when the counter jumps by more than the block's Update
  events; `verify` says how many updates it could not place; `--until` names the later updates it leaves out.
- `check`, `diff`, `status`, `lock` and `verify` stop when the current NEF does not match its own checksum.
- `probe` no longer reads an empty result as the value None, and no longer prints "no deploy/update/destroy" when an
  application log is missing or when its own bisection found an update in that block.
- `probe` crashed on text values and text event arguments (`'bytes' object has no attribute 'isprintable'`).

## 0.4.2 (2026-12-24)

- C# nodes on neo-cli 3.11.6 refuse JSON-RPC batches of more than 10 requests, so commands that send larger batches
  stop with "batch refused" there. The batch is now sent again in the size the node names. NeoGo nodes are not
  affected.

## 0.4.1 (2026-12-22)

- Knows `TemporaryStorage`, the native contract the Huyao hardfork adds: its upgrade path prints "native (hardforks)"
  instead of "none". A new test derives every native contract's hash from its name.

## 0.4.0 (2026-12-21)

- New `lock` and `verify`: pin the contracts your dApp calls (full manifest + NEF in `n3-lineage.lock`, or the
  state after any block with `--at`); `verify` exits 3 when one was updated or destroyed and prints, per contract,
  the update blocks and txs (NeoGo) and the graded diff against the pinned version (any node). `lock` with no
  contracts re-pins the file.
- `action.yml`: the same check as a GitHub Action (`uses: apeirs/n3-lineage@v0.4.0`), report in the run summary.
- `verify` vouches for the node before it says "unchanged": exit 5 when the node is behind the pin block, its newest
  block is older than `--max-head-age` (default 600 s), or it trails `--second-rpc` by more than 20 blocks; checked
  before and after the contract reads (failover may switch nodes).
- A missing, malformed or empty lock file exits 4 with one line naming the problem (no traceback, never exit 1).
- Destroyed contracts no longer print "(no manifest or code change)"; a destroy that cannot be found after the pin
  block is reported as such. The Action has an `exit-code` output and a `second-rpc` input; CI asserts exit 3.

## 0.3.1 (2026-12-12)

- On a C# neo-cli node, `history`, on-chain `diff` and `probe` exit 2 with "this node has no invokescripthistoric,
  which only NeoGo serves …" and name the commands that work on any node, instead of "node cannot answer historic
  calls at 0 or …".
- `probe` says when both ends of the range are equal: bisection does not look inside such a range, so a value that
  changed and changed back there is not seen. README states this limit and has a node table from real runs.

## 0.3.0 (2026-12-12)

- New `probe` command: pins, by bisection, the blocks where a no-argument read method (default `totalSupply`) changed its answer,
  shows the transactions and contract notifications in that block, the contract's updates in the range, and whether
  that block deployed, updated or destroyed it. Answers the kind of question in neo-project/neo#4749 ("supply of FLM
  increased 10,000-fold, what caused this?"): block 12,782,705, one transfer, no contract update.
- `find_changes` takes a `read` function and a `limit`, so the same bisection works on any value, not only the
  updatecounter. New `probe_at`, `explain_block`, `invoke_script_call`, `address_of`.

## 0.2.1

- README diff example shows the per-method code line; tests replay the README output blocks.

## 0.2.0

- `history`/`diff` name the methods whose code changed and flag updates back to earlier code.

## 0.1.0

- `history`, `diff`, `check`, `status` for Neo N3 contracts from public RPC.
