"""Reconstruct the deploy/update history of a Neo N3 contract from public RPC.

Technique: `updatecounter` only ever goes up. Ask a NeoGo node for the counter
at historical heights (`invokescripthistoric`), bisect every interval where it
changed, and you get the exact block of each update, using about 25 batched
round trips no matter how many updates there were. Then read that block's
application logs to find the transaction (or the OnPersist step, for native
contracts that change at a hardfork) and its sender.
"""

from __future__ import annotations

import base64
import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .model import (
    CONTRACT_MANAGEMENT,
    ContractState,
    decode_stack,
    hash_to_hex,
    address_of,
    invoke_script_call,
    invoke_script_get_contract,
    normalize_hash,
    serialize_nef,
)
from .rpc import RpcError

LIFECYCLE_EVENTS = ("Deploy", "Update", "Destroy")


@dataclass
class Version:
    """A contract version: the state that became live at `height`."""

    counter: int
    height: int
    kind: str  # "deploy", "update" or "genesis"
    state: ContractState | None = None
    time_ms: int | None = None
    txid: str | None = None  # None for native updates applied in OnPersist
    sender: str | None = None
    trigger: str | None = None  # "Application" or "OnPersist"
    hardfork: str | None = None
    steps: int = 1  # >1 if several updates landed in one block
    note: str | None = None  # what the node's answers leave open about this version

    def as_dict(self) -> dict[str, Any]:
        d = {k: v for k, v in self.__dict__.items() if k != "state"}
        if self.state is not None:
            d["state"] = {
                "id": self.state.id,
                "updatecounter": self.state.updatecounter,
                "hash": self.state.hash,
                "nef": {k: v for k, v in self.state.nef.items() if k != "script"},
                "manifest": self.state.manifest,
            }
        return d


@dataclass
class History:
    contract: str
    name: str
    tip: int
    versions: list[Version] = field(default_factory=list)
    rpc_calls: int = 0
    live_counter: int | None = None  # updatecounter of the current state


Progress = Callable[[str], None]


def _quiet(_msg: str) -> None:
    pass


def stderr_progress(msg: str) -> None:
    print(f"  .. {msg}", file=sys.stderr, flush=True)


def _top(r: Any, height: int, what: str) -> dict[str, Any]:
    """The stack item a historic call returned; RpcError if it faulted or the node sent no result."""
    if not isinstance(r, dict) or r.get("state") != "HALT":
        raise RpcError(f"{what} at {height} faulted: {r.get('exception') if isinstance(r, dict) else r}")
    if not r.get("stack"):
        raise RpcError(f"{what} at {height}: the node sent an empty result stack")
    return r["stack"][0]


def live_state(rpc: Any, contract: str) -> ContractState:
    """Current state from getcontractstate; the NEF must match its own checksum, so a cut script is not used."""
    res = rpc.call("getcontractstate", [contract])
    missing = [k for k in ("id", "updatecounter", "hash", "nef", "manifest") if not isinstance(res, dict) or res.get(k) is None]
    if missing:
        raise RpcError(f"getcontractstate {contract}: the answer lacks {', '.join(missing)}")
    st = ContractState.from_rpc(res)
    try:
        intact = int.from_bytes(serialize_nef(st.nef)[-4:], "little") == st.nef["checksum"]
    except (KeyError, TypeError, ValueError):
        intact = False
    if not intact:
        raise RpcError(f"getcontractstate {contract}: the NEF does not match its checksum, so part of it is missing or "
                       "altered; use another --rpc")
    return st


def counters_at(rpc: Any, contract: str, heights: list[int]) -> dict[int, int | None]:
    """updatecounter of `contract` at each height (None = not deployed yet / destroyed)."""
    script = invoke_script_get_contract(contract, counter_only=True)
    res = rpc.batch([("invokescripthistoric", [h, script]) for h in heights])
    out: dict[int, int | None] = {}
    for h, r in zip(heights, res):
        if isinstance(r, RpcError):
            raise _historic(r)
        out[h] = decode_stack(_top(r, h, "historic call"))
    return out


def state_at(rpc: Any, contract: str, height: int) -> ContractState | None:
    try:
        r = rpc.call("invokescripthistoric", [height, invoke_script_get_contract(contract)])
    except RpcError as exc:
        raise _historic(exc) from exc
    return ContractState.from_stack(_top(r, height, "historic getContract"), height)


def states_at(rpc: Any, contract: str, heights: list[int]) -> dict[int, ContractState | None]:
    script = invoke_script_get_contract(contract)
    out = {}
    # full states can be tens of KB each; keep batches small
    for i in range(0, len(heights), 8):
        chunk = heights[i : i + 8]
        for h, r in zip(chunk, rpc.batch([("invokescripthistoric", [h, script]) for h in chunk])):
            if isinstance(r, RpcError):
                raise _historic(r)
            out[h] = ContractState.from_stack(_top(r, h, "historic getContract"), h)
    return out


_UNKNOWN = object()


class NoHistoricCalls(RpcError):
    """The node has no invokescripthistoric (C# neo-cli nodes)."""


NO_HISTORIC = ("this node has no invokescripthistoric, which only NeoGo serves (C# neo-cli nodes do not); history, "
               "diff of on-chain versions and probe need a NeoGo node that keeps old state, such as the default COZ "
               "nodes (leave out --rpc). status, check and diff of local files work on any node.")


def _historic(err: RpcError) -> RpcError:
    return NoHistoricCalls(NO_HISTORIC, err.code) if err.code == -32601 else err


def probe_at(rpc: Any, contract: str, method: str, heights: list[int]) -> dict[int, Any]:
    """Result of `contract.method()` (no arguments) after each height.

    A call that FAULTs (contract not deployed yet, method missing) reads as None. A call that HALTs always leaves a
    value (Null for a void method), so an empty stack there is a missing answer, not a value: RpcError.
    """
    script = invoke_script_call(contract, method)
    res = rpc.batch([("invokescripthistoric", [h, script]) for h in heights])
    out: dict[int, Any] = {}
    for h, r in zip(heights, res):
        if isinstance(r, RpcError):
            raise _historic(r)
        out[h] = None if isinstance(r, dict) and r.get("state") == "FAULT" else decode_stack(_top(r, h, f"{method}()"))
    return out


def _safe_counters(rpc: Any, contract: str, heights: list[int], read: Callable = None) -> dict[int, Any]:
    """Like counters_at, but a height the node cannot answer maps to _UNKNOWN instead of failing.

    (Seen on NeoGo 0.123: a historic call at mainnet block 7,299,999, the block
    before the Echidna hardfork, answers 502 for every contract.)
    """
    read = read or counters_at
    if not heights:
        return {}
    try:
        return dict(read(rpc, contract, heights))
    except NoHistoricCalls:
        raise
    except RpcError:
        out: dict[int, Any] = {}
        for h in heights:
            try:
                out.update(read(rpc, contract, [h]))
            except NoHistoricCalls:
                raise
            except RpcError:
                out[h] = _UNKNOWN
        return out


class TooManyChanges(RpcError):
    """A probed value changes too often to pin every change down."""


def find_changes(
    rpc: Any,
    contract: str,
    lo: int,
    hi: int,
    progress: Progress = _quiet,
    pinpoint: Callable[[int, int], int] | None = None,
    read: Callable | None = None,
    limit: int | None = None,
    skip: Iterable[int] = (),
) -> list[tuple[int, Any, Any]]:
    """Every height h in (lo, hi] where the counter differs from h-1, as (h, before, after).

    Batched bisection: each round queries the midpoints of all open intervals
    in one JSON-RPC batch, so the round count is ~log2(hi - lo). If the node
    cannot answer for any height inside an interval, `pinpoint(a, b)` decides
    which block in (a, b] holds the change (default: b). `read(rpc, contract,
    heights)` replaces the updatecounter reader (see `probe_at`); `limit` raises
    TooManyChanges when more intervals than that are open at once. Heights in `skip`
    are treated as unanswerable without asking (see `before_hardforks`).
    """
    c = _safe_counters(rpc, contract, sorted({lo, hi}), read)
    if c[lo] is _UNKNOWN or c[hi] is _UNKNOWN:
        raise RpcError(f"node cannot answer historic calls at {lo} or {hi}")
    work = [(lo, hi)] if c[lo] != c[hi] else []
    bad: set[int] = set(skip)
    changes: list[tuple[int, int | None, int | None]] = []
    rounds = 0
    while work:
        rounds += 1
        open_, picks = [], []
        for a, b in work:
            mid = (a + b) // 2
            interior = sorted(range(a + 1, b), key=lambda x: abs(x - mid)) if b - a < 64 else [
                x for d in range(0, 32) for x in (mid - d, mid + d) if a < x < b
            ]
            m = next((x for x in interior if x not in bad), None)
            if m is None:  # b == a + 1, or nothing answerable in between
                h = b if b - a == 1 or pinpoint is None else pinpoint(a, b)
                changes.append((h, c[a], c[b]))
            else:
                open_.append((a, b))
                picks.append(m)
        if not open_:
            break
        if limit is not None and len(open_) + len(changes) > limit:
            raise TooManyChanges(f"the value changes in more than {limit} places")
        c.update(_safe_counters(rpc, contract, sorted({m for m in picks if m not in c}), read))
        nxt = []
        for (a, b), m in zip(open_, picks):
            if c[m] is _UNKNOWN:
                bad.add(m)
                nxt.append((a, b))
                continue
            if c[a] != c[m]:
                nxt.append((a, m))
            if c[m] != c[b]:
                nxt.append((m, b))
        work = nxt
        progress(f"bisect round {rounds}: {len(work)} open interval(s), {len(changes)} change(s) pinned")
    return sorted(changes)


def before_hardforks(rpc: Any) -> set[int]:
    """The block before each hardfork the node lists.

    NeoGo can answer 502 to every historic call there (7,299,999 on mainnet), so bisection does not ask:
    the application log of the hardfork block says whether an update is there, and else the log of the block before.
    """
    try:
        hardforks = rpc.call("getversion").get("protocol", {}).get("hardforks") or []
    except RpcError:
        return set()
    return {hf["blockheight"] - 1 for hf in hardforks if hf.get("blockheight")}


def update_changes(rpc: Any, contract: str, lo: int, hi: int, progress: Progress = _quiet) -> list[tuple[int, Any, Any]]:
    """`find_changes` for the update counter, without asking for the block before a hardfork."""

    def pinpoint(a: int, b: int) -> int:
        # b first: a hardfork's own update is in the hardfork block, so the blocks before it need not be read
        for h in (b, *range(a + 1, b)):
            if locate(rpc, contract, h).get("trigger"):
                return h
        return b

    return find_changes(rpc, contract, lo, hi, progress, pinpoint, skip=before_hardforks(rpc))


def _hardfork_at(hardforks: list[dict[str, Any]], height: int) -> str | None:
    for hf in hardforks:
        if hf.get("blockheight") == height:
            return hf.get("name")
    return None


def _executions(log: Any) -> list[dict[str, Any]]:
    """The executions of an application log; empty when the node sent none (every real log has at least one)."""
    return (log.get("executions") or []) if isinstance(log, dict) else []


def _block(rpc: Any, height: int) -> dict[str, Any]:
    block = rpc.call("getblock", [height, 1])
    if not isinstance(block, dict) or "tx" not in block or "hash" not in block:
        raise RpcError(f"getblock {height}: the node sent no block with a transaction list")
    return block


def _lifecycle_hits(log: dict[str, Any], contract_le: bytes) -> list[tuple[str, str]]:
    """(eventname, trigger) for ContractManagement Deploy/Update/Destroy notifications about the contract."""
    hits = []
    for ex in _executions(log):
        for n in ex.get("notifications") or []:
            if n.get("contract") != CONTRACT_MANAGEMENT or n.get("eventname") not in LIFECYCLE_EVENTS:
                continue
            try:
                arg = n["state"]["value"][0]
                if base64.b64decode(arg["value"]) == contract_le:
                    hits.append((n["eventname"], ex.get("trigger", "")))
            except (KeyError, IndexError, TypeError, ValueError):
                continue
    return hits


def locate(rpc: Any, contract: str, height: int) -> dict[str, Any]:
    """Find the tx (or OnPersist step) in `height` that emitted the contract's Deploy/Update event.

    "unread" in the result: it was not found, and the node refused this many of the block's application logs (and why).
    """
    contract_le = bytes.fromhex(contract[2:])[::-1]
    block = _block(rpc, height)
    info: dict[str, Any] = {"time_ms": block.get("time")}
    txs = block["tx"]
    # Transactions whose script mentions the contract hash are the likely ones; check them first.
    ordered = sorted(txs, key=lambda t: contract_le not in base64.b64decode(t.get("script", "")))
    refused: list[RpcError] = []
    for tx in ordered:
        try:
            log = rpc.call("getapplicationlog", [tx["hash"]])
        except RpcError as exc:
            refused.append(exc)
            continue
        if _lifecycle_hits(log, contract_le):
            info.update(txid=tx["hash"], sender=tx.get("sender"), trigger="Application")
            return info
    try:
        blog = rpc.call("getapplicationlog", [block["hash"]])
    except RpcError as exc:
        refused.append(exc)
        blog = {}
    hits = _lifecycle_hits(blog, contract_le)
    if hits:
        info.update(trigger=hits[0][1] or "OnPersist")
    elif refused:
        info["unread"] = f"{len(refused)} of the block's {len(txs) + 1} application log(s) could not be read ({refused[0]})"
    return info


def build_history(
    rpc: Any,
    contract: str,
    tip: int | None = None,
    with_states: bool = True,
    progress: Progress = _quiet,
) -> History:
    """Full lineage of a contract: one Version per deploy/update, oldest first.

    Raises RpcError when the node's old state is visibly incomplete: the oldest state it shows is not the deploy, its
    newest counter is behind the current contract state, or a version it counts has no state.
    """
    live = live_state(rpc, contract)  # before the tip, so the counter at the tip cannot be older
    to_tip = tip is None
    if tip is None:
        tip = rpc.call("getblockcount") - 1
    contract = normalize_hash(live.hash)
    hist = History(contract=contract, name=live.manifest["name"], tip=tip, live_counter=live.updatecounter)
    hardforks = rpc.call("getversion").get("protocol", {}).get("hardforks", [])

    changes = update_changes(rpc, contract, 0, tip, progress)
    genesis = counters_at(rpc, contract, [0])[0]
    last = changes[-1][2] if changes else genesis
    if to_tip and (last is None or last < live.updatecounter):
        shown = "no such contract" if last is None else f"v{last}"
        raise RpcError(f"the node's old state shows {shown} at block {tip:,}, but the contract is at "
                       f"v{live.updatecounter} now: updates would be missing (try again or use another --rpc)")
    if genesis is not None:  # native contract present since genesis
        hist.versions.append(Version(counter=genesis, height=0, kind="genesis", trigger="OnPersist"))
    for h, before, after in changes:
        if after is None:
            kind = "destroy"
        elif before is None:
            kind = "deploy"
        else:
            kind = "update"
        steps = 1 if before is None or after is None else after - before
        hist.versions.append(
            Version(counter=after if after is not None else -1, height=h, kind=kind, steps=steps)
        )

    progress(f"{len(hist.versions)} version(s); locating transactions")
    for v in hist.versions:
        v.hardfork = _hardfork_at(hardforks, v.height)
        if v.kind == "genesis":
            continue
        info = locate(rpc, contract, v.height)
        v.time_ms = info.get("time_ms")
        v.txid = info.get("txid")
        v.sender = info.get("sender")
        v.trigger = info.get("trigger")
        if v.kind == "deploy" and v.counter > 0 or v.steps > 1:
            # Several steps in one block are possible; the block's events tell them from missing old state.
            block = explain_block(rpc, contract, v.height)
            names = [e for t in block["txs"] for e in t["lifecycle"]] + block["persist"]
            if v.kind == "deploy" and "Deploy" not in names:
                raise RpcError(f"the node's oldest state of the contract is v{v.counter} at block {v.height:,}, and that "
                               "block has no Deploy event: the node has no older state, so the deploy and earlier "
                               "updates would be missing (use a --rpc that keeps all old state)")
            want = v.counter if v.kind == "deploy" else v.steps
            if names.count("Update") != want:
                v.note = (f"the counter went up by {want} here, but the block's logs show {names.count('Update')} Update "
                          "event(s): a version may be missing")
        elif v.trigger is None:
            v.note = (info.get("unread") or "no matching event in the block's application logs") + ", so its transaction is unknown"

    if with_states:
        progress("reading the contract state of every version")
        heights = [v.height for v in hist.versions if v.kind != "destroy"]
        states = states_at(rpc, contract, heights)
        for v in hist.versions:
            v.state = states.get(v.height)
            if v.kind != "destroy" and (v.state is None or v.state.updatecounter != v.counter):
                got = "no contract" if v.state is None else f"v{v.state.updatecounter}"
                raise RpcError(f"the node counts v{v.counter} at block {v.height:,} but its state there shows {got}: "
                               "what changed cannot be shown (use another --rpc)")
    hist.rpc_calls = getattr(rpc, "calls", 0)
    return hist


def resolve(rpc: Any, ref: str) -> str:
    """Script hash for a hash, a contract id or a native contract name."""
    try:
        return normalize_hash(ref)
    except ValueError:
        pass
    param: Any = int(ref) if ref.lstrip("-").isdigit() else ref
    return normalize_hash(rpc.call("getcontractstate", [param])["hash"])


__all__ = [
    "History",
    "Version",
    "build_history",
    "counters_at",
    "find_changes",
    "update_changes",
    "before_hardforks",
    "hash_to_hex",
    "live_state",
    "bytes_text",
    "locate",
    "explain_block",
    "probe_at",
    "TooManyChanges",
    "resolve",
    "state_at",
    "states_at",
]


def explain_block(rpc: Any, contract: str, height: int) -> dict[str, Any]:
    """What the contract did in block `height`: per transaction, its notifications and any lifecycle event."""
    contract_le = bytes.fromhex(contract[2:])[::-1]
    block = _block(rpc, height)
    txs = block["tx"]
    logs = rpc.batch([("getapplicationlog", [t["hash"]]) for t in txs]) if txs else []
    # "unread" counts the application logs the node did not give: what they hold is unknown.
    out: dict[str, Any] = {"time_ms": block.get("time"), "txs": [], "persist": [], "unread": 0, "logs": len(txs) + 1}
    for tx, log in zip(txs, logs):
        if not _executions(log):
            out["unread"] += 1
            continue
        events = []
        for ex in _executions(log):
            for n in ex.get("notifications") or []:
                if n.get("contract") == contract:
                    events.append(_event_text(n))
        life = [name for name, _t in _lifecycle_hits(log, contract_le)]
        if events or life:
            out["txs"].append({"txid": tx["hash"], "sender": tx.get("sender"), "events": events, "lifecycle": life})
    try:
        blog = rpc.call("getapplicationlog", [block["hash"]])
    except RpcError:
        blog = {}
    out["persist"] = [name for name, _t in _lifecycle_hits(blog, contract_le)]
    out["unread"] += not _executions(blog)
    return out


def bytes_text(v: bytes) -> str:
    """Printable ASCII as text, anything else as hex."""
    text = v.decode("ascii", "replace")
    return text if v.isascii() and text.isprintable() else v.hex()


def _event_text(n: dict[str, Any]) -> str:
    def show(item: dict[str, Any]) -> str:
        try:
            v = decode_stack(item)
        except ValueError:
            return "?"
        if v is None:
            return "null"
        if isinstance(v, bytes):
            return address_of(v) if len(v) == 20 else bytes_text(v)
        return f"{v:,}" if isinstance(v, int) and not isinstance(v, bool) else str(v)

    try:
        args = ", ".join(show(i) for i in n["state"]["value"])
    except (KeyError, TypeError):
        args = "?"
    return f"{n.get('eventname')}({args})"
