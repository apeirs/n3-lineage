"""Command line interface: n3-lineage history | diff | check | status | probe | lock | verify."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from typing import Any

from . import __version__
from .check import check_update
from .diff import Change, diff_states, summarize, upgrade_path
from .lineage import (History, NoHistoricCalls, TooManyChanges, build_history, bytes_text, counters_at, explain_block,
                      find_changes, live_state, locate, probe_at, resolve, state_at, stderr_progress, _hardfork_at,
                      before_hardforks, update_changes)
from .model import NATIVE_CONTRACTS, ContractState, script_sha256


def _upgradable(st: ContractState) -> str:
    if st.hash in NATIVE_CONTRACTS:
        return "native (hardforks)"
    return upgrade_path(st.nef) or "none"
from .rpc import RecordingRpc, ReplayRpc, Rpc, RpcError

EXIT_OK, EXIT_FINDINGS, EXIT_ERROR, EXIT_CHANGED, EXIT_BAD_LOCK, EXIT_NOT_FRESH = 0, 1, 2, 3, 4, 5
MAX_LAG = 20  # blocks a node may trail --second-rpc before verify refuses to vouch for it (about a minute)


class LockError(ValueError):
    """The lock file is missing, unreadable, malformed or empty (exit 4)."""


class NotFresh(Exception):
    """The node cannot be shown to be at or past the pin block and in sync (exit 5)."""


_now = time.time  # tests replace this to replay recorded tips


def _when(ms: int | None) -> str:
    if not ms:
        return "-"
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%MZ")


def _short(x: str | None, n: int = 10) -> str:
    if not x:
        return "-"
    return x if len(x) <= n + 4 else f"{x[:n]}..{x[-4:]}"


def _print_changes(changes: list[Change], indent: str = "      ") -> None:
    if not changes:
        print(f"{indent}(no manifest or code change)")
    for c in changes:
        print(f"{indent}{c.severity:<9} {c.area:<13} {c.message}")


class Ctx:
    """RPC per network, with optional recording/replay for reproducible runs."""

    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.rpcs: dict[str, Any] = {}
        self.changes: dict[tuple[str, str], list[tuple[int, Any, Any]]] = {}  # (network, contract) -> bisection
        self.replay = ReplayRpc.load(args.replay) if getattr(args, "replay", None) else None

    def rpc(self, network: str | None = None) -> Any:
        network = network or self.args.network
        if self.replay is not None:
            return self.replay
        if network not in self.rpcs:
            urls = self.args.rpc if network == self.args.network else []
            inner = Rpc.for_network(network, urls, timeout=self.args.timeout)
            self.rpcs[network] = RecordingRpc(inner) if self.args.record else inner
        return self.rpcs[network]

    def save(self) -> None:
        if self.args.record:
            tape: dict[str, Any] = {}
            for r in self.rpcs.values():
                tape.update(r.tape)
            with open(self.args.record, "w", encoding="utf-8") as fh:
                json.dump(tape, fh, sort_keys=True, indent=0)
                fh.write("\n")


def _progress(args: argparse.Namespace):
    return (lambda _m: None) if args.quiet or args.json else stderr_progress


def _history(ctx: Ctx, ref: str, with_states: bool = True, network: str | None = None) -> History:
    rpc = ctx.rpc(network)
    contract = resolve(rpc, ref)
    return build_history(rpc, contract, ctx.args.until, with_states, _progress(ctx.args))


def cmd_history(ctx: Ctx) -> int:
    a = ctx.args
    hist = _history(ctx, a.contract, with_states=not a.no_diff)
    rows = []
    prev: ContractState | None = None
    seen: dict[str, int] = {}  # script sha256 -> first version that had it
    for v in hist.versions:
        changes = diff_states(prev, v.state) if prev and v.state and not a.no_diff else []
        if v.state is not None and v.state.nef.get("script"):
            sha = script_sha256(v.state.nef)
            if prev and sha in seen and sha != script_sha256(prev.nef) and not a.no_diff:
                changes.append(Change("info", "nef", f"same script as v{seen[sha]}: back to earlier code"))
            seen.setdefault(sha, v.counter)
        rows.append((v, changes))
        prev = v.state or prev
    if a.json:
        print(
            json.dumps(
                {
                    "contract": hist.contract,
                    "name": hist.name,
                    "network": a.network,
                    "tip": hist.tip,
                    "versions": [
                        dict(v.as_dict() if a.full else {k: x for k, x in v.as_dict().items() if k != "state"},
                             changes=[c.as_dict() for c in ch], summary=summarize(ch))
                        for v, ch in rows
                    ],
                },
                indent=2,
            )
        )
        return EXIT_OK
    updates = sum(v.steps for v in hist.versions if v.kind == "update")
    print(f"{hist.name}  {hist.contract}  ({a.network}, read at block {hist.tip:,})")
    first = hist.versions[0] if hist.versions else None
    origin = "genesis" if first and first.kind == "genesis" else (
        f"deploy at block {first.height:,} ({_when(first.time_ms)[:10]})" if first else "?")
    print(f"{updates} update(s) since {origin}")
    later = (hist.live_counter or 0) - (hist.versions[-1].counter if hist.versions else 0)
    if a.until is not None and later > 0:
        print(f"the contract is at v{hist.live_counter} now: {later} later update(s) not listed (--until)")
    print()
    for v, changes in rows:
        who = (
            f"tx {_short(v.txid)}  by {v.sender}" if v.txid
            else f"{v.trigger or 'block'}" + (f" (hardfork {v.hardfork})" if v.hardfork else "")
        )
        tag = f"v{v.counter}" if v.kind != "destroy" else "--"
        jump = f" x{v.steps}" if v.steps > 1 else ""
        print(f"{tag:<5} {v.kind:<8}{jump} block {v.height:>11,}  {_when(v.time_ms)}  {who}")
        if v.note:
            print(f"      note: {v.note}")
        if v.state is not None and (a.verbose or v.kind in ("deploy", "genesis")):
            nef = v.state.nef
            print(f"      compiler {nef.get('compiler')!r}, script sha256 {script_sha256(nef)[:16]}.., "
                  f"{len(v.state.manifest['abi']['methods'])} methods, upgrade path: {_upgradable(v.state)}")
        if v.kind not in ("deploy", "genesis") and not a.no_diff:
            _print_changes(changes)
    if a.verbose:
        print(f"\n{hist.rpc_calls} RPC round trips", file=sys.stderr)
    return EXIT_OK


def _fmt(v: Any) -> str:
    if isinstance(v, bool) or v is None:
        return str(v)
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, bytes):
        return bytes_text(v)
    return str(v)


def cmd_probe(ctx: Ctx) -> int:
    """Pin the blocks where a no-argument read method (default totalSupply) changed its answer, by bisection."""
    a = ctx.args
    rpc = ctx.rpc()
    contract = resolve(rpc, a.contract)
    name = rpc.call("getcontractstate", [contract])["manifest"]["name"]
    tip = a.until if a.until is not None else rpc.call("getblockcount") - 1
    lo = a.start
    read = lambda r, c, hs: probe_at(r, c, a.method, hs)  # noqa: E731
    ends = read(rpc, contract, sorted({lo, tip}))
    dec = probe_at(rpc, contract, "decimals", [tip])[tip] if a.method == "totalSupply" else None
    skipped = before_hardforks(rpc)
    try:
        changes = find_changes(rpc, contract, lo, tip, _progress(ctx.args), read=read, limit=a.limit, skip=skipped)
    except TooManyChanges:
        step = max((tip - lo) // 12, 1)
        hs = sorted({*range(lo, tip, step), tip})
        print(f"{name}.{a.method}() changes in more than {a.limit} blocks between {lo:,} and {tip:,}; "
              f"sampled every {step:,} blocks, narrow with --from/--until:", file=sys.stderr)
        for h, v in read(rpc, contract, hs).items():
            print(f"  block {h:>11,}  {_fmt(v)}")
        return EXIT_ERROR
    updates = update_changes(rpc, contract, lo, tip, _progress(ctx.args))
    counters = counters_at(rpc, contract, sorted({lo, tip}))
    for h, value in ends.items():
        if value is not None and counters[h] is None:
            raise RpcError(f"{a.method}() answers at block {h:,} but the node shows no contract there: its old state is "
                           "incomplete (use another --rpc)")
    updated = {h for h, _b, _c in updates}
    rows = []
    for h, before, after in changes:
        info = explain_block(rpc, contract, h)
        rows.append({"block": h, "time_ms": info["time_ms"], "before": before, "after": after, "txs": info["txs"],
                     "unread_logs": info["unread"], "logs": info["logs"],
                     "block_before_not_asked": h - 1 in skipped and h - 1 > lo,
                     "lifecycle": sorted({e for t in info["txs"] for e in t["lifecycle"]} | set(info["persist"]))})
    if a.json:
        print(json.dumps({"contract": contract, "name": name, "method": a.method, "from": lo, "until": tip,
                          "decimals": dec, "start": ends[lo], "end": ends[tip], "updates": [
                              {"block": h, "before": b, "after": c} for h, b, c in updates],
                          "changes": [{**r, "before": _jsonable(r["before"]), "after": _jsonable(r["after"])}
                                      for r in rows]}, indent=2, default=str))
        return EXIT_OK
    print(f"{name}  {contract}  {a.method}() between blocks {lo:,} and {tip:,} ({a.network})")
    print(f"{len(rows)} change(s); {_fmt(ends[lo])} -> {_fmt(ends[tip])}"
          + (f"  (decimals {dec})" if isinstance(dec, int) else ""))
    print("contract updates in this range: " + (", ".join(f"v{c} at block {h:,}" for h, _b, c in updates) or "none")
          + "\n")
    if not rows:
        print("no change found: the value is the same at both ends, and bisection does not look inside such a range "
              "(a value that changed and changed back there is not seen)")
    for r in rows:
        b, c = r["before"], r["after"]
        delta = f"  ({c - b:+,})" if isinstance(b, int) and isinstance(c, int) else ""
        print(f"block {r['block']:>11,}  {_when(r['time_ms'])}  {_fmt(b)} -> {_fmt(c)}{delta}")
        if r["block_before_not_asked"]:
            print(f"      a hardfork block; the state at block {r['block'] - 1:,} was not asked for, so the change may be "
                  "in either of the two")
        for t in r["txs"]:
            print(f"      tx {_short(t['txid'])}  by {t['sender']}")
            for e in t["events"]:
                print(f"        {e}")
        if not r["txs"] and not r["unread_logs"]:
            print("      the block's application logs show no transaction with an event of this contract")
        if r["lifecycle"]:
            print(f"      contract lifecycle event in this block: {', '.join(r['lifecycle'])}")
        elif r["block"] in updated:
            print("      the contract's update counter changed in this block, but the application logs show no event for it")
        elif not r["unread_logs"]:
            print("      no deploy/update/destroy of the contract in this block")
        if r["unread_logs"]:
            print(f"      {r['unread_logs']} of the block's {r['logs']} application log(s) could not be read: transactions "
                  "or events may be missing here")
    return EXIT_OK


def _jsonable(v: Any) -> Any:
    return v.hex() if isinstance(v, bytes) else v


def _parse_spec(ctx: Ctx, spec: str) -> ContractState:
    """[network:]<contract>[@vN|@height] or a path to a .manifest.json (with a .nef next to it)."""
    if spec.endswith(".json") or os.path.exists(spec):
        nef = spec.replace(".manifest.json", ".nef")
        return ContractState.from_files(spec, nef if nef != spec and os.path.exists(nef) else None)
    network = None
    if ":" in spec and spec.split(":", 1)[0] in ("mainnet", "testnet"):
        network, spec = spec.split(":", 1)
    ref, _, at = spec.partition("@")
    rpc = ctx.rpc(network)
    contract = resolve(rpc, ref)
    if not at:
        return live_state(rpc, contract)
    if at.startswith("v"):
        # Only the block heights are needed here: bisect once per contract, skip the tx lookups.
        key = (network or ctx.args.network, contract)
        if key not in ctx.changes:
            tip = ctx.args.until if ctx.args.until is not None else rpc.call("getblockcount") - 1
            found = update_changes(rpc, contract, 0, tip, _progress(ctx.args))
            ctx.changes[key] = [(0, None, c) for c in [counters_at(rpc, contract, [0])[0]] if c is not None] + found
        want = int(at[1:])
        for h, _before, after in ctx.changes[key]:
            if after == want:
                st = state_at(rpc, contract, h)
                if st is None or st.updatecounter != want:
                    raise RpcError(f"the node counts v{want} at block {h:,} but has no such state there; use another --rpc")
                return st
        raise SystemExit(f"{contract} has no version v{want}")
    st = state_at(rpc, contract, int(at.replace(",", "").replace("_", "")))
    if st is None:
        raise SystemExit(f"{contract} did not exist at block {at}")
    return st


def cmd_diff(ctx: Ctx) -> int:
    a = ctx.args
    if a.new is None:  # previous version vs current
        hist = _history(ctx, a.old)
        live = [v for v in hist.versions if v.state is not None]
        if len(live) < 2:
            print(f"{hist.name} {hist.contract} has never been updated")
            return EXIT_OK
        old, new = live[-2].state, live[-1].state
    else:
        old, new = _parse_spec(ctx, a.old), _parse_spec(ctx, a.new)
    changes = diff_states(old, new)
    if a.json:
        print(json.dumps({"changes": [c.as_dict() for c in changes], "summary": summarize(changes)}, indent=2))
    else:
        label = lambda s: s.extra.get("path") or f"{s.manifest['name']} v{s.updatecounter}" + (  # noqa: E731
            f" @{s.height:,}" if s.height is not None else " (current)")
        print(f"{label(old)}  ->  {label(new)}")
        _print_changes(changes, indent="  ")
        s = summarize(changes)
        print(f"\n{s['breaking']} breaking, {s['risk']} risk, {s['info']} info")
    return EXIT_FINDINGS if a.strict and any(c.severity != "info" for c in changes) else EXIT_OK


def cmd_check(ctx: Ctx) -> int:
    a = ctx.args
    rpc = ctx.rpc()
    contract = resolve(rpc, a.contract)
    deployed = live_state(rpc, contract)
    nef = a.nef
    if nef is None:
        guess = a.manifest.replace(".manifest.json", ".nef")
        nef = guess if guess != a.manifest and os.path.exists(guess) else None
    new = ContractState.from_files(a.manifest, nef)
    rep = check_update(deployed, new)
    if a.json:
        print(json.dumps({"ok": rep.ok, "errors": rep.errors, "warnings": rep.warnings,
                          "changes": [c.as_dict() for c in rep.changes], "summary": summarize(rep.changes)}, indent=2))
    else:
        print(f"update check: {deployed.manifest['name']} {deployed.hash} v{deployed.updatecounter} "
              f"({a.network})  <-  {a.manifest}" + (f" + {nef}" if nef else ""))
        for e in rep.errors:
            print(f"  ERROR    {e}")
        for w in rep.warnings:
            print(f"  warning  {w}")
        print("  changes:")
        _print_changes(rep.changes, indent="    ")
        s = summarize(rep.changes)
        verdict = "would be REJECTED or impossible" if rep.errors else "passes the on-chain checks"
        print(f"\n{verdict}; {s['breaking']} breaking, {s['risk']} risk, {s['info']} info change(s)")
    if rep.errors:
        return EXIT_FINDINGS
    if a.strict and any(c.severity != "info" for c in rep.changes):
        return EXIT_FINDINGS
    return EXIT_OK


def cmd_status(ctx: Ctx) -> int:
    a = ctx.args
    rpc = ctx.rpc()
    out, code = [], EXIT_OK
    for ref in a.contracts:
        contract = resolve(rpc, ref)
        st = live_state(rpc, contract)
        row = {
            "contract": st.hash,
            "name": st.manifest["name"],
            "updatecounter": st.updatecounter,
            "nef_checksum": st.nef.get("checksum"),
            "script_sha256": script_sha256(st.nef),
            "upgrade_path": _upgradable(st),
        }
        if a.expect is not None and st.updatecounter != a.expect:
            row["changed"] = True
            code = EXIT_CHANGED
        if a.expect_sha and not row["script_sha256"].startswith(a.expect_sha.lower()):
            row["changed"] = True
            code = EXIT_CHANGED
        out.append(row)
    if a.json:
        print(json.dumps(out, indent=2))
    else:
        for r in out:
            flag = "  CHANGED" if r.get("changed") else ""
            print(f"{r['name']:<24} {r['contract']}  v{r['updatecounter']}  sha256 {r['script_sha256'][:16]}..  "
                  f"upgrade path: {r['upgrade_path']}{flag}")
    return code


LOCK_FORMAT = 1


def _read_lock(path: str) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except FileNotFoundError:
        raise LockError(f"{path} not found; write it with `n3-lineage lock <contracts>`") from None
    except (OSError, ValueError) as exc:
        raise LockError(f"{path} is not readable JSON: {exc}") from None
    if not isinstance(doc, dict) or doc.get("n3-lineage-lock") != LOCK_FORMAT:
        raise LockError(f"{path} is not an n3-lineage lock file (format {LOCK_FORMAT})")
    bad = lambda why: LockError(f"{path} is malformed: {why}; write it again with `n3-lineage lock`")  # noqa: E731
    if doc.get("network") not in ("mainnet", "testnet"):
        raise bad(f"network {doc.get('network')!r}")
    if not isinstance(doc.get("block"), int) or isinstance(doc["block"], bool) or doc["block"] < 0:
        raise bad(f"block {doc.get('block')!r}")
    pins = doc.get("contracts")
    if not isinstance(pins, list):
        raise bad("no contracts list")
    if not pins:
        raise LockError(f"{path} pins no contracts, so it would vouch for nothing; "
                        "write it with `n3-lineage lock <contracts>`")
    for i, pin in enumerate(pins):
        try:
            st = ContractState.from_rpc(pin["state"])
            ok = (isinstance(pin["name"], str) and isinstance(pin["script_sha256"], str)
                  and pin["hash"] == st.hash and pin["updatecounter"] == st.updatecounter
                  and isinstance(st.nef, dict) and isinstance(st.manifest.get("abi"), dict))
        except (KeyError, TypeError, AttributeError) as exc:
            raise bad(f"contracts[{i}] lacks {exc}") from None
        if not ok:
            raise bad(f"contracts[{i}] ({pin.get('name')!r}) has wrong or inconsistent fields")
    return doc


def cmd_lock(ctx: Ctx) -> int:
    """Pin contracts: write their full current (or --at HEIGHT) state to a lock file that `verify` checks."""
    a = ctx.args
    refs = a.contracts
    if not refs:
        if not os.path.exists(a.output):
            raise ValueError(f"name the contracts to pin, or keep an existing {a.output} to re-pin its contracts")
        doc = _read_lock(a.output)
        a.network = doc["network"]
        refs = [c["hash"] for c in doc["contracts"]]
    rpc = ctx.rpc()
    block = a.at if a.at is not None else rpc.call("getblockcount") - 1
    rows = []
    for ref in refs:
        contract = resolve(rpc, ref)
        if a.at is None:
            st = live_state(rpc, contract)
        else:
            st = state_at(rpc, contract, a.at)
            if st is None:
                raise ValueError(f"{contract} did not exist at block {a.at:,}")
        rows.append({"name": st.manifest["name"], "hash": st.hash, "updatecounter": st.updatecounter,
                     "script_sha256": script_sha256(st.nef),
                     "state": {"id": st.id, "updatecounter": st.updatecounter, "hash": st.hash,
                               "nef": {k: v for k, v in st.nef.items() if k != "checksum_ok"},
                               "manifest": st.manifest}})
    doc = {"n3-lineage-lock": LOCK_FORMAT, "network": a.network, "block": block, "contracts": rows}
    with open(a.output, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, sort_keys=True)
        fh.write("\n")
    if a.json:
        print(json.dumps({k: v for k, v in doc.items() if k != "contracts"} | {"contracts": [
            {k: v for k, v in r.items() if k != "state"} for r in rows]}, indent=2))
        return EXIT_OK
    print(f"{a.output}: {len(rows)} contract(s) pinned at block {block:,} ({a.network})")
    for r in rows:
        print(f"  {r['name']:<24} {r['hash']}  v{r['updatecounter']}  sha256 {r['script_sha256'][:16]}..")
    return EXIT_OK


def _update_blocks(rpc: Any, contract: str, lo: int, hi: int) -> list[dict[str, Any]] | None:
    """Blocks in (lo, hi] where the contract was updated, with tx and sender; None if the node cannot tell."""
    try:
        found = update_changes(rpc, contract, lo, hi)
    except NoHistoricCalls:
        return None
    hardforks = rpc.call("getversion").get("protocol", {}).get("hardforks", []) if found else []
    out = []
    for h, before, after in found:
        info = locate(rpc, contract, h)
        out.append({"block": h, "before": before, "after": after, "time_ms": info.get("time_ms"),
                    "txid": info.get("txid"), "sender": info.get("sender"), "trigger": info.get("trigger"),
                    "unread": info.get("unread"),
                    "hardfork": _hardfork_at(hardforks, h)})
    return out


def _fresh_tip(ctx: Ctx, rpc: Any, pinned: int) -> int:
    """The node's tip, if it is past the pin block, its head is recent and it keeps up with --second-rpc."""
    a = ctx.args
    tip = rpc.call("getblockcount") - 1
    if tip < pinned:
        raise NotFresh(f"the node is at block {tip:,}, behind the pin block {pinned:,}: it cannot vouch for the "
                       "pinned contracts (use another --rpc)")
    head_ms = rpc.call("getblockheader", [tip, 1])["time"]
    age = _now() - head_ms / 1000
    if a.max_head_age and age > a.max_head_age:
        old = f"{age / 60:,.0f} min" if age >= 120 else f"{age:.0f} s"
        raise NotFresh(f"the node's newest block {tip:,} is {old} old ({_when(head_ms)}), more than "
                       f"--max-head-age {a.max_head_age:g} s: it looks stuck (use another --rpc)")
    for url in a.second_rpc:
        try:
            other = Rpc([url], timeout=a.timeout).call("getblockcount") - 1
        except RpcError as exc:
            raise NotFresh(f"--second-rpc {url} did not answer, so the node's height is unconfirmed: {exc}") from None
        if tip < other - MAX_LAG:
            raise NotFresh(f"the node is at block {tip:,}, {other - tip:,} behind --second-rpc {url} "
                           f"(block {other:,}; up to {MAX_LAG} allowed): it is lagging (use another --rpc)")
    return tip


def cmd_verify(ctx: Ctx) -> int:
    """Exit 3 if any contract in the lock file was updated or destroyed since it was pinned, and say what changed."""
    a = ctx.args
    doc = _read_lock(a.lockfile)
    a.network = doc["network"]
    rpc = ctx.rpc()
    tip = _fresh_tip(ctx, rpc, doc["block"])
    results, code = [], EXIT_OK
    for pin in doc["contracts"]:
        old = ContractState.from_rpc(pin["state"])
        r: dict[str, Any] = {"name": pin["name"], "contract": pin["hash"], "pinned": pin["updatecounter"]}
        try:
            live = live_state(rpc, pin["hash"])
        except RpcError as exc:
            if "unknown contract" not in str(exc).lower():
                raise
            r.update(status="destroyed", now=None, changes=[])
        else:
            same = live.updatecounter == old.updatecounter and script_sha256(live.nef) == pin["script_sha256"]
            r.update(status="unchanged" if same else "updated", now=live.updatecounter,
                     changes=[] if same else diff_states(old, live))
        if r["status"] != "unchanged":
            code = EXIT_CHANGED
            r["updates"] = _update_blocks(rpc, pin["hash"], doc["block"], tip)
        results.append(r)
    # Failover may have moved the reads to another endpoint: that one must be fresh too.
    _fresh_tip(ctx, rpc, doc["block"])
    if a.json:
        print(json.dumps({"lockfile": a.lockfile, "network": doc["network"], "pinned_at": doc["block"], "tip": tip,
                          "contracts": [dict(r, changes=[c.as_dict() for c in r["changes"]],
                                             summary=summarize(r["changes"])) for r in results]}, indent=2))
        return code
    print(f"{a.lockfile}: {len(results)} contract(s) pinned at block {doc['block']:,}, read at block {tip:,} "
          f"({doc['network']})")
    for r in results:
        now = f"v{r['pinned']}" if r["status"] == "unchanged" else (
            f"v{r['pinned']} -> v{r['now']}" if r["now"] is not None else f"v{r['pinned']} -> gone")
        flag = "unchanged" if r["status"] == "unchanged" else r["status"].upper()
        print(f"{r['name']:<24} {r['contract']}  {now}  {flag}")
        if r["status"] == "unchanged":
            continue
        ups = r["updates"]
        if ups is None:
            print("      (which block: needs a NeoGo node; `n3-lineage history` shows it)")
        for u in ups or []:
            who = f"tx {_short(u['txid'])}  by {u['sender']}" if u["txid"] else (
                u["trigger"] or (f"tx unknown: {u['unread']}" if u["unread"] else "tx not found in the block's logs")) + (
                f" (hardfork {u['hardfork']})" if u["hardfork"] else "")
            tag = f"v{u['after']}" if u["after"] is not None else "destroyed"
            print(f"      {tag} at block {u['block']:,}  {_when(u['time_ms'])}  {who}")
        steps = sum((u["after"] or 0) - (u["before"] or 0) for u in ups or [] if u["after"] is not None)
        if ups is not None and r["now"] is not None and steps < r["now"] - r["pinned"]:
            print(f"      ({r['now'] - r['pinned'] - steps} more update(s) after the pin block, which this node's old state "
                  "does not show)")
        if r["status"] == "destroyed":
            print("      (destroyed: none of its methods can be called any more)" if ups or ups is None else
                  "      (no destroy found after the pin block: this hash may never have existed on this network)")
            continue
        _print_changes(r["changes"])
        s = summarize(r["changes"])
        if r["status"] == "updated":
            print(f"      since the pinned version: {s['breaking']} breaking, {s['risk']} risk, {s['info']} info")
    n = sum(r["status"] != "unchanged" for r in results)
    print("\nall pinned contracts unchanged" if not n else
          f"\n{n} of {len(results)} pinned contract(s) changed; review the changes above, then "
          f"`n3-lineage lock -o {a.lockfile}` to accept them")
    return code


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="n3-lineage",
        description="Upgrade history and manifest/NEF diffs for Neo N3 contracts, from public RPC only.",
    )
    p.add_argument("--version", action="version", version=f"n3-lineage {__version__}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-n", "--network", default="mainnet", choices=["mainnet", "testnet"])
    common.add_argument("--rpc", action="append", default=[], metavar="URL",
                        help="RPC endpoint (repeatable; history needs a NeoGo node with historic calls)")
    common.add_argument("--timeout", type=float, default=30.0)
    common.add_argument("--json", action="store_true", help="machine-readable output")
    common.add_argument("-q", "--quiet", action="store_true", help="no progress on stderr")
    common.add_argument("-v", "--verbose", action="store_true")
    common.add_argument("--until", type=int, metavar="HEIGHT", help="read history up to this block (default: tip)")
    common.add_argument("--record", metavar="FILE", help=argparse.SUPPRESS)
    common.add_argument("--replay", metavar="FILE", help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="cmd", required=True)

    h = sub.add_parser("history", parents=[common], help="every deploy/update of a contract, with what changed")
    h.add_argument("contract", help="script hash, contract id or native name (e.g. PolicyContract)")
    h.add_argument("--no-diff", action="store_true", help="timeline only (faster)")
    h.add_argument("--full", action="store_true", help="with --json: include each version's manifest")
    h.set_defaults(func=cmd_history)

    d = sub.add_parser("diff", parents=[common], help="compare two versions (default: previous vs current)")
    d.add_argument("old", help="[mainnet:|testnet:]<contract>[@vN|@HEIGHT] or path/to/X.manifest.json")
    d.add_argument("new", nargs="?", help="same forms; omit to diff the last update")
    d.add_argument("--strict", action="store_true", help="exit 1 on any breaking or risk change")
    d.set_defaults(func=cmd_diff)

    c = sub.add_parser("check", parents=[common], help="lint a new build against the deployed contract")
    c.add_argument("contract")
    c.add_argument("manifest", help="path/to/Contract.manifest.json of the new build")
    c.add_argument("--nef", help="path/to/Contract.nef (default: next to the manifest)")
    c.add_argument("--strict", action="store_true", help="exit 1 on any breaking or risk change too")
    c.set_defaults(func=cmd_check)

    s = sub.add_parser("status", parents=[common], help="current version of contracts; guard for CI/cron")
    s.add_argument("contracts", nargs="+")
    s.add_argument("--expect", type=int, metavar="N", help="exit 3 unless every contract's updatecounter == N")
    s.add_argument("--expect-sha", metavar="HEX", help="exit 3 unless the script sha256 starts with HEX")
    s.set_defaults(func=cmd_status)

    pr = sub.add_parser("probe", parents=[common],
                        help="pin the blocks where a read method (default totalSupply) changed, and what caused each")
    pr.add_argument("contract")
    pr.add_argument("method", nargs="?", default="totalSupply", help="no-argument method (default: totalSupply)")
    pr.add_argument("--from", dest="start", type=int, default=0, metavar="HEIGHT", help="first block (default: 0)")
    pr.add_argument("--limit", type=int, default=40, help="give up (and show samples) above this many changes")
    pr.set_defaults(func=cmd_probe)

    lk = sub.add_parser("lock", parents=[common],
                        help="pin contracts your dApp calls: write their state to a lock file for `verify`")
    lk.add_argument("contracts", nargs="*", help="contracts to pin (default: re-pin those in the existing lock file)")
    lk.add_argument("-o", "--output", default="n3-lineage.lock", help="lock file (default: n3-lineage.lock)")
    lk.add_argument("--at", type=int, metavar="HEIGHT", help="pin the state after this block (needs NeoGo)")
    lk.set_defaults(func=cmd_lock)

    vf = sub.add_parser("verify", parents=[common],
                        help="exit 3 if a pinned contract was updated or destroyed, and print what changed")
    vf.add_argument("lockfile", nargs="?", default="n3-lineage.lock")
    vf.add_argument("--second-rpc", action="append", default=[], metavar="URL",
                    help=f"another node; exit 5 if --rpc trails it by more than {MAX_LAG} blocks (repeatable)")
    vf.add_argument("--max-head-age", type=float, default=600, metavar="SECONDS",
                    help="exit 5 if the node's newest block is older than this (default 600; 0 = off)")
    vf.set_defaults(func=cmd_verify)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ctx = Ctx(args)
    try:
        return args.func(ctx)
    except RpcError as exc:
        print(f"n3-lineage: RPC error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except LockError as exc:
        print(f"n3-lineage: {exc}", file=sys.stderr)
        return EXIT_BAD_LOCK
    except NotFresh as exc:
        print(f"n3-lineage: {exc}", file=sys.stderr)
        return EXIT_NOT_FRESH
    except (OSError, ValueError) as exc:
        print(f"n3-lineage: {exc}", file=sys.stderr)
        return EXIT_ERROR
    finally:
        ctx.save()


if __name__ == "__main__":
    sys.exit(main())
