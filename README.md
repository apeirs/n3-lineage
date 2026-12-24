# n3-lineage

Every deploy and update of a Neo N3 contract, with what each one changed, from public RPC only. History, on-chain
diffs and `probe` need a NeoGo node (the default public COZ nodes are); see
[Requirements and limitations](#requirements-and-limitations).

```
pip install git+https://github.com/apeirs/n3-lineage
n3-lineage history 0xf970f4ccecd765b63732b821775dc38c25d74f23
```

No keys, no indexer, no database, no dependencies beyond the Python standard library (3.10+).

## Know when a contract you call is replaced

Your dApp, wallet or bot calls other teams' contracts (a DEX router, a token, a marketplace, a native contract).
Any of them can be replaced in place, same hash, at any time. Pin them once and let CI tell you, in plain words,
when one changes:

```
$ n3-lineage lock 0x48c40d4666f93408be1bef038b6722404d9a4c2a 0xf970f4ccecd765b63732b821775dc38c25d74f23 PolicyContract
n3-lineage.lock: 3 contract(s) pinned at block 15,733,927 (mainnet)
$ n3-lineage verify        # in CI, daily: exit 0 while nothing changed, 3 when a pinned contract was updated or destroyed
```

The lock file keeps each contract's full manifest and NEF, so `verify` diffs the pinned version against the live
one on any node, C# or NeoGo. A real run, with the same three contracts pinned at block 5,500,000 (June 2024)
(`n3-lineage lock ... --at 5500000`), read on 2026-12-15:

```
$ n3-lineage verify
n3-lineage.lock: 3 contract(s) pinned at block 5,500,000, read at block 15,733,935 (mainnet)
BurgerNEO                0x48c40d4666f93408be1bef038b6722404d9a4c2a  v1 -> v2  UPDATED
      v2 at block 9,444,580  2026-04-30 11:50Z  tx 0x26f1c0b5..bea3  by NfgJDvxqwQ4GmJkBcSVhH77dY7B4pSjQim
      info      methods       added rewardEnabled() -> Boolean
      info      methods       added switchRewardEnabled() -> Void
      info      nef           script changed: 2284 -> 2357 bytes (+73), sha256 f0fa3f6cf9e9.. -> 621366841226..
      info      code          code changed in 1 of 23 kept methods: onNEP17Payment/3
      since the pinned version: 0 breaking, 0 risk, 4 info
FlamingoSwapRouter       0xf970f4ccecd765b63732b821775dc38c25d74f23  v11  unchanged
PolicyContract           0xcc5e4edd9f5f8dba8bb65734541df7a1c081c67b  v0 -> v2  UPDATED
      v1 at block 7,300,000  2025-05-15 16:59Z  OnPersist (hardfork Echidna)
      v2 at block 8,800,000  2026-02-03 17:07Z  OnPersist (hardfork Faun)
      info      methods       added getBlockedAccounts() -> InteropInterface [safe]
...
      info      events        added event WhitelistFeeChanged(Hash160 contract, String method, Integer argCount, Any fee)
      info      nef           script changed: 77 -> 161 bytes (+84), sha256 4adc3083aae3.. -> 097eb920d8e9..
      since the pinned version: 0 breaking, 0 risk, 16 info

2 of 3 pinned contract(s) changed; review the changes above, then `n3-lineage lock -o n3-lineage.lock` to accept them
$ echo $?
3
```

Since the Huyao hardfork (block 15,990,000) the same command shows PolicyContract at `v0 -> v3`: on 2026-12-24 it added
the line `v3 at block 15,990,000  2026-12-24 17:50Z  OnPersist (hardfork Huyao)` and counted 21 info changes instead
of 16. A lock file that pinned a native contract before that block reports it as updated until you re-pin.

BurgerNEO's update changed the code of `onNEP17Payment` (what runs when tokens are sent to it) and added two
methods; the router runs the same code as in December 2022. Each change line is graded `breaking` (callers can FAULT: a removed or
re-typed method, a lost `safe` flag), `risk` (new call permissions or trusts, new external calls) or `info`; see
[Severity](#severity). The block, tx and sender of each update need a NeoGo node (the default COZ nodes); on a C#
node `verify` says so and still prints the diff. `n3-lineage lock` with no contracts re-pins the ones in the file.

`verify` only says "unchanged" for a node it can vouch for: its tip must be at or past the pin block, its newest
block at most `--max-head-age` seconds old (default 600), and, with `--second-rpc URL`, it must not trail that
node by more than 20 blocks. Otherwise it exits 5 and names the reason. A missing, malformed or empty lock file
exits 4. See [exit codes](#exit-codes).

As a GitHub Action, with the lock file committed next to your code:

```yaml
on:
  schedule: [{cron: "0 6 * * *"}]   # daily
  pull_request:
jobs:
  neo-dependencies:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: apeirs/n3-lineage@v0.4.4
        with:
          lockfile: n3-lineage.lock     # default; `rpc:` takes your own node URLs
          second-rpc: https://rpc10.n3.nspcc.ru:10331   # optional: fail (exit 5) if the node lags behind this one
```

The job fails on a change and the report goes to the run's summary page. The step's `exit-code` output holds the
code below, so a later step can tell a changed contract (3) from a node or lock-file problem.

## Why

A Neo N3 contract can be replaced in place with `ContractManagement.update`. Its hash stays the same, but its
methods, events, permissions and code can all change. Today the chain only tells you the current state and an
`updatecounter`:

- Explorers show the current manifest, not the history. Dora has open requests for exactly this:
  [CityOfZion/dora#690](https://github.com/CityOfZion/dora/issues/690) ("amount of times it was updated, who
  updated, transaction ids of each update") and [#706](https://github.com/CityOfZion/dora/issues/706) (updates of
  native contracts at hardforks are not shown).
- The node has no "list the updates of contract X" RPC either
  ([neo-project/neo#2788](https://github.com/neo-project/neo/issues/2788) has been open since 2022).
- Deployment tools compare builds inside their own workspace, not against what is live on chain.

So if you integrate with someone else's contract, you cannot easily see when its interface changed under you. And
if you maintain one, nothing warns you before you push an update that drops a method your users call.

`n3-lineage` answers five questions:

| command   | question                                                                 |
|-----------|--------------------------------------------------------------------------|
| `history` | When was this contract deployed and updated, by which tx, and what changed each time? |
| `diff`    | What is different between two versions (on chain or local build files)?  |
| `check`   | Will `update` accept my new build, and what will it break for existing callers? |
| `status`  | Is the contract still the version I audited or integrated? (for CI / cron) |
| `probe`   | A read value (say `totalSupply`) changed: in which block, by which transaction, and was it an update? |
| `lock` / `verify` | Was any contract I depend on updated or destroyed since I pinned it, and what changed? (for CI) |

## Output (real, mainnet, 2026-11-12)

### `history`

```
$ n3-lineage history 0xf970f4ccecd765b63732b821775dc38c25d74f23
FlamingoSwapRouter  0xf970f4ccecd765b63732b821775dc38c25d74f23  (mainnet, read at block 14,829,531)
11 update(s) since deploy at block 596,838 (2021-11-18)

v0    deploy   block     596,838  2021-11-18 09:27Z  tx 0x044ddb63..92e3  by NXpYrXFRFc9P1gB2jY43erQDUSKd2cV4jr
      compiler 'Neo.Compiler.CSharp 3.0.3', script sha256 5c88a65ff1ec8f8a.., 16 methods, upgrade path: token
v1    update   block     661,945  2021-11-30 03:23Z  tx 0xd2b63042..17a7  by NdDvLrbtqeCVQkaLstAwh3md8SYYwqWRaE
      info      nef           compiler 'Neo.Compiler.CSharp 3.0.3' -> 'Neo.Compiler.CSharp 3.1.0'
      info      nef           script changed: 1992 -> 2060 bytes (+68), sha256 5c88a65ff1ec.. -> 3b319fa7fb45..
...
v4    update   block   1,492,580  2022-05-04 13:55Z  tx 0xa4fe7574..cf4f  by NdDvLrbtqeCVQkaLstAwh3md8SYYwqWRaE
      breaking  methods       signature update(ByteArray nefFile, String manifest, Any data) -> Void  =>  update(ByteArray nefFile, String manifest) -> Void
      info      nef           script changed: 2567 -> 2631 bytes (+64), sha256 c88bfd035ce7.. -> dafff59f5855..
      info      code          code changed in 4 of 18 kept methods: addLiquidity/8, removeLiquidity/7, swapTokenInForTokenOut/5, swapTokenOutForTokenIn/5
v5    update   block   1,495,220  2022-05-05 02:10Z  tx 0xf237b339..14eb  by NdDvLrbtqeCVQkaLstAwh3md8SYYwqWRaE
      breaking  methods       removed addAmount(Hash160 address) -> Boolean
      breaking  methods       removed removeAmount(Hash160 address) -> Boolean
      breaking  methods       removed startUpdate(Integer blockHeight) -> Boolean
      info      methods       added onNEP17Payment(Hash160 sender, Integer amountIn, Any data) -> Void
      info      nef           script changed: 2631 -> 2335 bytes (-296), sha256 dafff59f5855.. -> 778a43914115..
      info      nef           dropped method token LedgerContract.currentIndex/0
      info      code          code changed in 6 of 16 kept methods: _initialize/0, addLiquidity/8, removeLiquidity/7, swapTokenInForTokenOut/5, swapTokenOutForTokenIn/5, update/2
...
v7    update   block   2,064,598  2022-08-22 10:13Z  tx 0x93aa2fb5..73d1  by NdDvLrbtqeCVQkaLstAwh3md8SYYwqWRaE
      breaking  methods       removed addAmount(Hash160 address) -> Boolean
      breaking  methods       removed removeAmount(Hash160 address) -> Boolean
      breaking  methods       removed startUpdate(Integer blockHeight) -> Boolean
      risk      nef           new external call (method token): ContractManagement.getContract/1
      info      methods       added addLiquidity(Hash160 tokenA, Hash160 tokenB, Integer amountADesired, Integer amountBDesired, Integer amountAMin, Integer amountBMin, Integer deadLine) -> Array
      info      methods       added onNEP17Payment(Hash160 sender, Integer amountIn, Any data) -> Void
      info      methods       added removeLiquidity(Hash160 tokenA, Hash160 tokenB, Integer liquidity, Integer amountAMin, Integer amountBMin, Integer deadLine) -> Array
      info      methods       added swapTokenInForTokenOut(Integer amountIn, Integer amountOutMin, Array paths, Integer deadLine) -> Boolean
      info      methods       added swapTokenOutForTokenIn(Integer amountOut, Integer amountInMax, Array paths, Integer deadLine) -> Boolean
      info      nef           compiler 'Neo.Compiler.CSharp 3.1.0' -> 'Neo.Compiler.CSharp 3.3.0'
      info      nef           script changed: 2644 -> 4415 bytes (+1771), sha256 f623e011f671.. -> a9434ab27388..
      info      nef           dropped method token LedgerContract.currentIndex/0
      info      code          code changed in 14 of 16 kept methods: _initialize/0, addLiquidity/8, getAmountIn/3, getAmountOut/3, getAmountsIn/2, getAmountsOut/2, getExchangePairWithAssert/2, getReserves/2, quote/3, removeLiquidity/7, setAdmin/1, swapTokenInForTokenOut/5, swapTokenOutForTokenIn/5, update/2
...
v10   update   block   2,642,827  2022-12-14 06:43Z  tx 0xceb45d36..42ec  by NdDvLrbtqeCVQkaLstAwh3md8SYYwqWRaE
      (no manifest or code change)
v11   update   block   2,642,845  2022-12-14 06:47Z  tx 0xbda85061..b1fe  by NdDvLrbtqeCVQkaLstAwh3md8SYYwqWRaE
      info      nef           script changed: 4420 -> 4415 bytes (-5), sha256 3ae6d7b55581.. -> bbaf8ef20a79..
      info      code          code changed in 4 of 21 kept methods: swapTokenInForTokenOut/4, swapTokenInForTokenOut/5, swapTokenOutForTokenIn/4, swapTokenOutForTokenIn/5
```

The `code` line names the methods whose code changed, even when the ABI did not. v11 above changed 5 bytes and no
signature; the line shows it was the four swap overloads (a reworked "Invalid Path" check) and nothing else. A
build that only adds a method or moves code around says `same code in all N kept methods`, and a version that
re-deploys an earlier script says so. From a NeoGo contract, `orbit` (0xa5148c1a919dde8f79787effdab928a069bf1b89),
where a storage-reset method was deployed for two minutes and then taken out again:

```
v8    update   block  13,415,551  2026-09-21 13:52Z  tx 0x098d2764..61a9  by NQFS975PXcnjmZP7xt6wDREhLdgyJvDhkG
      info      methods       added resetStorage() -> Integer
      info      events        added event StorageReset(Integer deletedKeys)
      info      nef           script changed: 11438 -> 11669 bytes (+231), sha256 401fb083d822.. -> c086cbb181ea..
      info      code          same code in all 42 kept methods
v9    update   block  13,415,579  2026-09-21 13:54Z  tx 0x0d950256..d8de  by NQFS975PXcnjmZP7xt6wDREhLdgyJvDhkG
      breaking  methods       removed refundContract(Hash160 to) -> Boolean
      breaking  methods       removed resetStorage() -> Integer
...
      info      code          code changed in 1 of 41 kept methods: addProject/5
v10   update   block  13,472,537  2026-09-23 15:22Z  tx 0x33bda9cd..6440  by NQFS975PXcnjmZP7xt6wDREhLdgyJvDhkG
...
      info      code          code changed in 1 of 41 kept methods: addProject/5
      info      nef           same script as v8: back to earlier code
```

The router's `history` takes 56 HTTP round trips against `mainnet1-5.neo.coz.io`, 22 to 35 seconds depending on node load (orbit: about a minute). Add `--json` for machine
output (`--json --full` adds every manifest and NEF header), `-v` to print the build line for every version.

Native contracts work too (they change at hardforks, in the block's OnPersist step, not in a transaction). This one
was read on 2026-12-24:

```
$ n3-lineage history PolicyContract
PolicyContract  0xcc5e4edd9f5f8dba8bb65734541df7a1c081c67b  (mainnet, read at block 15,993,929)
3 update(s) since genesis

v0    genesis  block           0  -  OnPersist
      compiler 'neo-core-v3.0', script sha256 4adc3083aae379c4.., 11 methods, upgrade path: native (hardforks)
v1    update   block   7,300,000  2025-05-15 16:59Z  OnPersist (hardfork Echidna)
      info      methods       added getMaxTraceableBlocks() -> Integer [safe]
      info      methods       added getMaxValidUntilBlockIncrement() -> Integer [safe]
      info      methods       added getMillisecondsPerBlock() -> Integer [safe]
      info      methods       added setMaxTraceableBlocks(Integer value) -> Void
      info      methods       added setMaxValidUntilBlockIncrement(Integer value) -> Void
      info      methods       added setMillisecondsPerBlock(Integer value) -> Void
      info      events        added event MillisecondsPerBlockChanged(Integer old, Integer new)
      info      nef           script changed: 77 -> 119 bytes (+42), sha256 4adc3083aae3.. -> 289601f31a12..
v2    update   block   8,800,000  2026-02-03 17:07Z  OnPersist (hardfork Faun)
      info      methods       added getBlockedAccounts() -> InteropInterface [safe]
      info      methods       added getExecPicoFeeFactor() -> Integer [safe]
      info      methods       added getWhitelistFeeContracts() -> InteropInterface [safe]
      info      methods       added recoverFund(Hash160 account, Hash160 token) -> Boolean
      info      methods       added removeWhitelistFeeContract(Hash160 contractHash, String method, Integer argCount) -> Void
      info      methods       added setWhitelistFeeContract(Hash160 contractHash, String method, Integer argCount, Integer fixedFee) -> Void
      info      events        added event RecoveredFund(Hash160 account)
      info      events        added event WhitelistFeeChanged(Hash160 contract, String method, Integer argCount, Any fee)
      info      nef           script changed: 119 -> 161 bytes (+42), sha256 289601f31a12.. -> 097eb920d8e9..
v3    update   block  15,990,000  2026-12-24 17:50Z  OnPersist (hardfork Huyao)
      info      methods       added activateHardfork(String hardfork, Integer activationDelay) -> Void
      info      methods       added getHardforkActivationHeight(String hardfork) -> Integer [safe]
      info      methods       added getTemporaryStorageMaxTTL() -> Integer [safe]
      info      methods       added setTemporaryStorageMaxTTL(Integer value) -> Void
      info      events        added event HardforkActivationScheduled(String hardfork, Integer activationHeight)
      info      nef           script changed: 161 -> 189 bytes (+28), sha256 097eb920d8e9.. -> 9666d8b1d01b..
```

A contract can be named by hash, by id (`n3-lineage history 29`) or, for native contracts, by name.

### `diff`

Any two versions, by counter (`@v4`) or block height (`@1500000`), or a local build:

```
$ n3-lineage diff 0xf970f4ccecd765b63732b821775dc38c25d74f23@v4 0xf970f4ccecd765b63732b821775dc38c25d74f23@v5 -q
FlamingoSwapRouter v4 @1,492,580  ->  FlamingoSwapRouter v5 @1,495,220
  breaking  methods       removed addAmount(Hash160 address) -> Boolean
  breaking  methods       removed removeAmount(Hash160 address) -> Boolean
  breaking  methods       removed startUpdate(Integer blockHeight) -> Boolean
  info      methods       added onNEP17Payment(Hash160 sender, Integer amountIn, Any data) -> Void
  info      nef           script changed: 2631 -> 2335 bytes (-296), sha256 dafff59f5855.. -> 778a43914115..
  info      nef           dropped method token LedgerContract.currentIndex/0
  info      code          code changed in 6 of 16 kept methods: _initialize/0, addLiquidity/8, removeLiquidity/7, swapTokenInForTokenOut/5, swapTokenOutForTokenIn/5, update/2

3 breaking, 0 risk, 4 info
```

`n3-lineage diff <contract>` alone compares the last update with the one before it. `--strict` exits 1 when
anything is breaking or risky.

### `check`: before you sign an update

Point it at the deployed contract and your new `.manifest.json` (the `.nef` next to it is picked up). Here, a
deliberately wrong build, the router's v3 from 2022, checked against the live v11:

```
$ n3-lineage check 0xf970f4ccecd765b63732b821775dc38c25d74f23 build/FlamingoSwapRouter.manifest.json
update check: FlamingoSwapRouter 0xf970f4ccecd765b63732b821775dc38c25d74f23 v11 (mainnet)  <-  build/FlamingoSwapRouter.manifest.json + build/FlamingoSwapRouter.nef
  changes:
    breaking  methods       signature update(ByteArray nefFile, String manifest) -> Void  =>  update(ByteArray nefFile, String manifest, Any data) -> Void
    breaking  methods       removed addLiquidity(Hash160 tokenA, Hash160 tokenB, Integer amountADesired, Integer amountBDesired, Integer amountAMin, Integer amountBMin, Integer deadLine) -> Array
    breaking  methods       removed onNEP17Payment(Hash160 sender, Integer amountIn, Any data) -> Void
    breaking  methods       removed removeLiquidity(Hash160 tokenA, Hash160 tokenB, Integer liquidity, Integer amountAMin, Integer amountBMin, Integer deadLine) -> Array
    breaking  methods       removed swapTokenInForTokenOut(Integer amountIn, Integer amountOutMin, Array paths, Integer deadLine) -> Boolean
    breaking  methods       removed swapTokenOutForTokenIn(Integer amountOut, Integer amountInMax, Array paths, Integer deadLine) -> Boolean
    risk      nef           new external call (method token): LedgerContract.currentIndex/0
    info      methods       added addAmount(Hash160 address) -> Boolean
    info      methods       added removeAmount(Hash160 address) -> Boolean
    info      methods       added startUpdate(Integer blockHeight) -> Boolean
    info      nef           compiler 'Neo.Compiler.CSharp 3.3.0' -> 'Neo.Compiler.CSharp 3.1.0'
    info      nef           script changed: 4415 -> 2567 bytes (-1848), sha256 bbaf8ef20a79.. -> c88bfd035ce7..
    info      nef           dropped method token ContractManagement.getContract/1
    info      code          code changed in 13 of 15 kept methods: _initialize/0, addLiquidity/8, getAmountIn/3, getAmountOut/3, getAmountsIn/2, getAmountsOut/2, getExchangePairWithAssert/2, getReserves/2, quote/3, removeLiquidity/7, setAdmin/1, swapTokenInForTokenOut/5, swapTokenOutForTokenIn/5

passes the on-chain checks; 6 breaking, 1 risk, 7 info change(s)
```

Errors are things `ContractManagement.update` would reject or that make the update impossible: a name change, a
manifest over 65,535 bytes, non-empty `features`, duplicate methods/events/permissions/trusts/groups/standards,
duplicate parameter names, a bad NEF checksum, a method offset outside the script, or a deployed contract with no
path to `update` at all. Warnings cover a new build that can never be upgraded again, an identical build, NEP-17
and NEP-11 shape mistakes, and a `_deploy` with the wrong signature. With `--strict`, breaking or risky changes
also fail the run, which makes it a CI step for contract repos.

### `status`: pin what you integrate with

```
$ n3-lineage status 0xf970f4ccecd765b63732b821775dc38c25d74f23 0xf0151f528127558851b39c2cd8aa47da7418ab28 --expect 11
FlamingoSwapRouter       0xf970f4ccecd765b63732b821775dc38c25d74f23  v11  sha256 bbaf8ef20a79c8dd..  upgrade path: token
FLM                      0xf0151f528127558851b39c2cd8aa47da7418ab28  v2  sha256 33be1a46327c321c..  upgrade path: token  CHANGED
$ echo $?
3
$ n3-lineage status 0xf970f4ccecd765b63732b821775dc38c25d74f23 --expect 11 --expect-sha bbaf8ef2
FlamingoSwapRouter       0xf970f4ccecd765b63732b821775dc38c25d74f23  v11  sha256 bbaf8ef20a79c8dd..  upgrade path: token
$ echo $?
0
```

Put that in a cron job or a scheduled CI workflow next to your dApp, and you hear about an upstream update the day
it lands instead of when a call starts to FAULT. `lock` / `verify` (above) do the same and also print what changed.

### `probe`: when did a value change, and was it an upgrade?

[neo-project/neo#4749](https://github.com/neo-project/neo/issues/4749) asked "The supply of FLM has increased
10,000-fold abruptly. What caused this?" and was closed as not a node question. `probe` bisects a no-argument
read method (default `totalSupply`) over history with the same batched `invokescripthistoric` technique, then
reads that block's application logs:

```
$ n3-lineage probe 0xf0151f528127558851b39c2cd8aa47da7418ab28 --from 12782000 --until 12783000
FLM  0xf0151f528127558851b39c2cd8aa47da7418ab28  totalSupply() between blocks 12,782,000 and 12,783,000 (mainnet)
1 change(s); 57,470,878,533,054,587 -> 3,549,189,268,605,295,808,159  (decimals 8)
contract updates in this range: none

block  12,782,705  2026-08-29 16:47Z  57,470,878,533,054,587 -> 3,549,189,268,605,295,808,159  (+3,549,131,797,726,762,753,572)
      tx 0x5e310782..2030  by NWuHQdxabXPdC6vVwJhxjYELDQPqc1d4TG
        Transfer(NKuyBkoGdZZSLyPbJEetheRhMjeznFZszf, NWuHQdxabXPdC6vVwJhxjYELDQPqc1d4TG, 3,549,131,797,726,762,753,572)
      no deploy/update/destroy of the contract in this block
```

So FLM's supply went from 574,708,785.33 to 35,491,892,686,052.96 tokens (8 decimals, x61,756) in one transfer in
block 12,782,705, and the contract had not been updated (its last update, v2, was in March 2025; `history` shows
it). Over the whole chain, with no `--from`, `probe` gives up above `--limit` (40) changes and prints a coarse
series instead, so you can narrow the range; `--json` has the same data. It takes any
no-argument method that returns a value (`totalSupply`, `owner`, `getVersion`, ...), on a NeoGo node with
historic calls. Bisection splits only ranges whose two ends differ, so it pins every change of a value that never
returns to an earlier one (the update counter, a supply that only grows). A value that changes and changes back
inside a range with equal ends is not seen; when both ends of the whole range are equal, `probe` says so instead of
reporting no change. Method and range are your input; it reports what the logs show and does not judge intent.

## Severity

| severity   | meaning                                                                                     |
|------------|---------------------------------------------------------------------------------------------|
| `breaking` | existing callers, indexers or wallets can stop working: removed or re-typed methods and events, a method that lost `safe` (read-only callers FAULT), a dropped standard |
| `risk`     | the contract gained power or lost a safety property: new call permissions, wider `trusts`, new external calls (method tokens), group changes, gaining or losing the path to `update` |
| `info`     | everything else: added methods and events, compiler and script changes, which methods' code changed, `extra` fields |

"Upgrade path" is read from the NEF: `token` means a `CALLT` method token for `ContractManagement.update` (what
the C# and NeoGo compilers emit), `dynamic` means the script embeds the ContractManagement hash and the string
`update`, and none means the contract has no visible way to replace itself.

## How it works

1. `updatecounter` only ever goes up. A NeoGo node's `invokescripthistoric` runs a script against the state
   after any past block, so a 72-byte script that calls `ContractManagement.getContract` and returns only the
   counter tells you the version at that height.
2. Batched bisection: every round asks for the midpoints of all open intervals in one JSON-RPC batch. Each update
   is pinned to its exact block in about 24 rounds, however many updates there were.
3. For each of those blocks, `getapplicationlog` finds the transaction that emitted ContractManagement's
   `Deploy`/`Update` notification for this contract, and its sender. Native contracts are matched in the block's
   own log (OnPersist) and labelled with the hardfork from `getversion`.
4. The full `ContractState` (NEF and manifest) is read at each of those heights and decoded from the VM stack, and
   consecutive versions are diffed.
5. Per-method code: for each ABI method, the code reachable from its entry point (fall-through, jumps, `CALL`s
   into helpers, `PUSHA` pointers, `TRY` handlers) is fingerprinted with every jump target replaced by its
   position in that walk and every `CALLT` replaced by the method token it names. Same fingerprint = the method
   and everything it calls is the same instruction sequence, wherever the compiler put it in the script. So a
   build that only added a method, or moved code around, reports `same code in all N kept methods`.

[TUTORIAL.md](TUTORIAL.md) walks through the same technique with `curl` and a few lines of Python.

## Options

```
-n, --network mainnet|testnet   default mainnet (COZ public nodes, with failover)
--rpc URL                       use your own node(s); repeatable. history, on-chain diff and probe need NeoGo
--until HEIGHT                  read history up to this block instead of the tip
--json                          machine-readable output
-q / -v                         no progress on stderr / more detail
--from HEIGHT, --limit N        probe only: first block, and how many changes before it shows samples instead
-o FILE, --at HEIGHT            lock only: lock file (default n3-lineage.lock), pin the state after this block
--second-rpc URL                verify only: another node; exit 5 if --rpc trails it by more than 20 blocks
--max-head-age SECONDS          verify only: exit 5 if the node's newest block is older (default 600, 0 = off)
```

### Exit codes

| code | meaning |
|------|---------|
| `0` | ok; for `verify`: every pinned contract unchanged, read from a node at or past the pin block and in sync |
| `1` | findings: `check` errors, or a `breaking`/`risk` change with `--strict` (`diff`, `check`) |
| `2` | usage or RPC error: no node answered, the node cannot serve the call, bad argument |
| `3` | changed: `status --expect`/`--expect-sha` mismatch, or `verify` found a pinned contract updated or destroyed |
| `4` | `verify` / re-pin `lock`: the lock file is missing, not JSON, not an n3-lineage lock, malformed or empty |
| `5` | `verify`: cannot vouch for the node: it is behind the pin block, its newest block is older than `--max-head-age`, or it trails `--second-rpc` (or that node did not answer) |

## Requirements and limitations

Run on mainnet on 2026-12-12 against NeoGo 0.124.0 (`mainnet1.neo.coz.io`, `rpc10.n3.nspcc.ru`) and C# neo-cli
3.10.2 (`seed1.neo.org:10332`), same contracts on both:

| Command | RPC methods | NeoGo 0.124.0 | neo-cli 3.10.2 |
|---|---|---|---|
| `history` | `getcontractstate`, `getblockcount`, `invokescripthistoric`, `getblock`, `getapplicationlog`, `getversion` | works | exit 2: `this node has no invokescripthistoric, which only NeoGo serves …` (0.3.0 said `node cannot answer historic calls at 0 or …`) |
| `diff C` (last two versions), `diff C@v4 C@v5` | as `history` | works | exit 2, same message |
| `diff C build.manifest.json` (live against a build) | `getcontractstate` | works | works (FlamingoSwapRouter against its v11 build: `0 breaking, 0 risk, 0 info`) |
| `diff a.manifest.json b.manifest.json` | none | works | works (offline) |
| `check C build.manifest.json` | `getcontractstate` | works | works (router v3 build: `6 breaking, 1 risk, 7 info`, as on NeoGo) |
| `status C --expect N` | `getcontractstate` | works | works (`v11`, exit 0) |
| `probe C` | `invokescripthistoric`, `getblock`, `getapplicationlog` | works | exit 2, same message |
| `lock C` / `lock C --at H` | `getcontractstate` / `invokescripthistoric` | works | works / exit 2, same message |
| `verify` | `getcontractstate`, `getblockcount`, `getblockheader`; update blocks: as `probe` | works | works without the update blocks (run 2026-12-15, `tests/fixtures/verify-5500000-neocli.json`) |

`tests/fixtures/neocli-history.json` holds the recorded neo-cli answer, so the message stays under test.

## Limits

- History needs a node that serves `invokescripthistoric`, a NeoGo extension that needs the node to keep old
  state (`KeepOnlyLatestState: false`, the default). The COZ public mainnet and testnet nodes do. C# neo-cli
  nodes do not have this method; see the table above.
- `probe` finds changes by bisection; see above for the change-and-change-back case it cannot see.
- The answers come from the node you ask and carry no proof. Gaps that contradict something else the node says stop
  the command with exit 2 (a version without its state, an oldest state that is not the deploy, a newest counter behind
  the current contract, a NEF that does not match its checksum) or are named in the output (a transaction, an event or
  an application log that was not found, a counter that jumps by more than the block's Update events). A manifest has no
  checksum: if a node leaves out a method, an event or a permission, no command here can see it. Compare with a second
  node (`--rpc`) when that matters. The same holds for a node that serves an old counter consistently up to `--until`.
- NeoGo 0.123 returns HTTP 502 for every historic call at mainnet block 7,299,999 (the block before the Echidna
  hardfork). The bisection therefore never asks for the block before a hardfork, routes around other heights a node
  cannot answer, and finds the block from the application logs instead. `probe` says so when a value changed at a
  hardfork block, because the change may then be in the block before it.
- A contract that was deployed and destroyed between two probes, or destroyed and redeployed (which changes the
  hash anyway), cannot be seen by counter bisection. Destroyed contracts have no `getcontractstate` to start from.
- The code comparison is per ABI method, not per instruction: it tells you that `transfer` runs different code,
  not which line. A change in a shared helper shows up in every method that calls it. Code that runs before every
  method (`_initialize`, static fields) shows up as `_initialize/0`, not in the methods that read those fields.
  A function pointer that the method loads from somewhere else (say, a static field set in `_initialize`) is
  not followed; one it pushes itself with `PUSHA` is. Native
  contracts are skipped: their scripts are stubs and their code lives in the node.

## Development

```
PYTHONPATH=src:tests python -m unittest discover -s tests -t .           # offline, under a second
N3_LIVE=1 PYTHONPATH=src:tests python -m unittest tests.test_live        # against public mainnet
```

The offline tests replay RPC answers recorded from mainnet (see [tests/fixtures](tests/fixtures/README.md)). Any
command can record or replay its RPC traffic with the hidden `--record FILE` / `--replay FILE` options, so a
fixture is one command away.

## License

Apache-2.0. See [LICENSE](LICENSE).
