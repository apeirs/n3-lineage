"""Node answers with data missing or cut off must end in an error or a visible note, not in a shorter history.

Every case takes answers recorded from mainnet and removes one thing.
"""
import base64
import contextlib
import copy
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from helpers import FIX, FLM, ROUTER, TIP, build, load_json
from n3lineage import cli
from n3lineage.lineage import build_history, explain_block, live_state, probe_at
from n3lineage.rpc import ReplayRpc, RpcError

BNEO = "0x48c40d4666f93408be1bef038b6722404d9a4c2a"
PINS = os.path.join(FIX, "pins-5500000.lock")
JUMP = 12782705
NULL = [{"type": "Any"}]


def counter_only(params):
    return base64.b64decode(params[1]).endswith(b"\x11\xce@")


def is_probe(params):
    return b"getContract" not in base64.b64decode(params[1])


class GapTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def tape(self, name, edit):
        """The fixture with edit(method, params, answer) applied to every answer (edit returns the new answer)."""
        tape = {}
        for key, val in load_json(os.path.join(FIX, name)).items():
            method, params = json.loads(key)
            tape[key] = val if "__error__" in (val if isinstance(val, dict) else {}) else edit(method, params, copy.deepcopy(val))
        for val in list(tape.values()):  # the fixture has only the logs the full answers need: the rest are empty
            if isinstance(val, dict) and "tx" in val:
                for h in [val["hash"], *(t["hash"] for t in val["tx"])]:
                    key = json.dumps(["getapplicationlog", [h]], separators=(",", ":"))
                    tape.setdefault(key, {"executions": [{"trigger": "OnPersist", "notifications": []}]})
        path = os.path.join(self.dir, "tape.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(tape, fh)
        return path

    def run_cli(self, name, edit, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main([*argv, "-q", "--replay", self.tape(name, edit)])
        return code, out.getvalue(), err.getvalue()

    def history(self, edit, *argv):
        return self.run_cli("router-history.json", edit, "history", ROUTER, "--until", str(TIP), *argv)

    # -- history and diff
    def test_version_without_state_is_an_error(self):
        # was: v7 printed as "(no manifest or code change)" and its changes credited to v8, exit 0
        def edit(m, p, r):
            return {**r, "stack": NULL} if m == "invokescripthistoric" and p[0] == 2064598 and not counter_only(p) else r
        code, out, err = self.history(edit)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("the node counts v7 at block 2,064,598 but its state there shows no contract", err)

    def test_diff_of_last_two_versions_needs_both_states(self):
        # was: compared v9 with v11, or printed "has never been updated", exit 0
        for gone in ({2642827}, {2642845}, None):
            def edit(m, p, r):
                hit = m == "invokescripthistoric" and not counter_only(p) and (p[0] != 2642845 if gone is None else p[0] in gone)
                return {**r, "stack": NULL} if hit else r
            code, out, err = self.run_cli("router-history.json", edit, "diff", ROUTER, "--until", str(TIP), "--strict")
            self.assertEqual((code, out), (2, ""), gone)
            self.assertIn("its state there shows no contract", err)

    def test_node_without_the_oldest_state(self):
        # was: "8 update(s) since deploy at block 1,400,000"; the contract was deployed at block 596,838
        rpc = ReplayRpc.load(os.path.join(FIX, "router-history.json"))
        real = rpc.batch

        def batch(reqs):
            out = []
            for m, p in reqs:
                if m == "invokescripthistoric" and counter_only(p):
                    n = sum(p[0] >= h for h in self.heights)
                    r = {"state": "HALT", "stack": NULL if p[0] < 1_400_000 else [{"type": "Integer", "value": str(n - 1)}]}
                elif m == "getapplicationlog":
                    r = {"executions": [{"trigger": "Application", "notifications": []}]}
                elif m == "invokescripthistoric":
                    r = real([(m, [max([h for h in self.heights if h <= p[0]]), *p[1:]])])[0]
                else:
                    r = real([(m, p)])[0]
                out.append(r)
            return out

        self.heights = [v.height for v in build_history(ReplayRpc.load(os.path.join(FIX, "router-history.json")),
                                                        ROUTER, TIP).versions]
        rpc.batch, rpc.call = batch, lambda m, p=(): self.synthetic_call(rpc, m, p)
        with self.assertRaisesRegex(RpcError, "oldest state of the contract is v[1-9].* at block 1,400,000, and that block has no Deploy"):
            build_history(rpc, ROUTER, TIP)

    @staticmethod
    def synthetic_call(rpc, m, p):
        if m == "getblock":
            return {"hash": "0x" + "33" * 32, "time": 1, "tx": []}
        if m == "getapplicationlog":
            return {"executions": [{"trigger": "OnPersist", "notifications": []}]}
        return ReplayRpc(rpc.tape).call(m, p)

    def test_old_state_behind_the_current_contract(self):
        # was: "10 update(s)", v11 missing, although getcontractstate said v11
        def edit(m, p, r):
            if m == "invokescripthistoric" and counter_only(p) and r["stack"][0].get("value") == "11":
                r["stack"][0]["value"] = "10"
            return r
        code, out, _ = self.history(edit)
        self.assertEqual(code, 0)  # with --until the node may be right: later updates are possible, and are named
        self.assertIn("the contract is at v11 now: 1 later update(s) not listed (--until)", out)
        path = self.tape("router-history.json", edit)
        tape = load_json(path)
        tape[json.dumps(["getblockcount", []], separators=(",", ":"))] = TIP + 1
        with self.assertRaisesRegex(RpcError, "shows v10 at block 14,829,383, but the contract is at v11 now"):
            build_history(ReplayRpc(tape), ROUTER)

    def test_skipped_version_is_named(self):
        def edit(m, p, r):
            if m == "invokescripthistoric" and counter_only(p) and r["stack"][0].get("value") == "10":
                r["stack"][0]["value"] = "9"
            return r
        code, out, _ = self.history(edit)
        self.assertEqual(code, 0)
        self.assertIn("note: the counter went up by 2 here, but the block's logs show 1 Update event(s): a version may be missing", out)

    def test_missing_logs_are_named(self):
        def edit(m, p, r):
            return {k: v for k, v in r.items() if k != "executions"} if m == "getapplicationlog" else r
        code, out, _ = self.history(edit)
        self.assertEqual(code, 0)
        self.assertEqual(out.count("note: no matching event in the block's application logs, so its transaction is unknown"), 12)
        code, out, _ = self.history(lambda m, p, r: r)
        self.assertNotIn("note:", out)
        self.assertNotIn("later update(s)", out)

    def test_refused_logs_are_not_searched_logs(self):
        # was: "no matching event in the block's application logs" and "tx not found in the block's logs", for logs the
        # node did not give. Codes: C# neo-node 3.11.6, C# neo-node 3.11.3, a node without application logs.
        real = ReplayRpc.call
        lock = os.path.join(self.dir, "x.lock")
        pins = load_json(PINS)
        pins["contracts"] = [c for c in pins["contracts"] if c["hash"] == BNEO]
        with open(lock, "w", encoding="utf-8") as fh:
            json.dump(pins, fh)
        for text, number in (("Unknown script container", -105), ("Invalid params - Unknown transaction/blockhash", -32602),
                             ("Method not found - getapplicationlog", -32601)):
            def call(rpc, m, p=()):
                if m == "getapplicationlog":
                    raise RpcError(text, number)
                return real(rpc, m, p)
            with self.subTest(code=number), mock.patch.object(ReplayRpc, "call", call), mock.patch.object(cli, "_now", lambda: 0):
                code, out, _ = self.history(lambda m, p, r: r)
                self.assertEqual(code, 0)
                self.assertEqual(out.count(f"application log(s) could not be read ({text}), so its transaction is unknown"), 12)
                self.assertNotIn("no matching event", out)
                code, out, _ = self.run_cli("verify-5500000.json", lambda m, p, r: r, "verify", lock)
                self.assertEqual(code, 3)
                self.assertRegex(out, rf"v2 at block 9,444,580 .*  tx unknown: \d+ of the block's \d+ .* could not be read \({text}\)")

    # -- current state: diff, check, status, lock, verify
    def test_cut_script_fails_the_nef_checksum(self):
        # was: check printed "passes the on-chain checks", status and lock a wrong script hash, exit 0
        def edit(m, p, r):
            if m == "getcontractstate":
                r["nef"]["script"] = base64.b64encode(base64.b64decode(r["nef"]["script"])[:-300]).decode()
            return r
        for argv in (["check", ROUTER, build("v3", "manifest.json")], ["status", ROUTER],
                     ["lock", ROUTER, "-o", os.path.join(self.dir, "x.lock")]):
            tape = "verify-5500000.json" if argv[0] == "lock" else "router-check.json"
            code, out, err = self.run_cli(tape, edit, *argv)
            self.assertEqual((code, out), (2, ""), argv)
            self.assertIn("the NEF does not match its checksum", err)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "x.lock")))

    def test_call_token_dropped_or_no_answer(self):
        def token(m, p, r):
            r["nef"]["tokens"].pop()
            return r
        self.assertEqual(self.run_cli("router-check.json", token, "status", ROUTER)[0], 2)
        code, _, err = self.run_cli("router-check.json", lambda m, p, r: None, "status", ROUTER)
        self.assertEqual(code, 2)  # was a traceback, exit 1 (= findings)
        self.assertIn("the answer lacks id, updatecounter", err)

    def test_every_recorded_nef_matches_its_checksum(self):
        for name in ("status.json", "verify-5500000.json", "verify-5500000-neocli.json", "router-check.json"):
            tape = load_json(os.path.join(FIX, name))
            for key in tape:
                m, p = json.loads(key)
                if m == "getcontractstate" and "nef" in tape[key]:
                    self.assertTrue(live_state(ReplayRpc(tape), p[0]).hash.startswith("0x"))

    def test_verify_says_which_updates_it_cannot_place(self):
        now = cli._now
        cli._now = lambda: 0
        self.addCleanup(setattr, cli, "_now", now)

        def edit(m, p, r):
            return {**r, "stack": NULL} if m == "invokescripthistoric" else r
        code, out, _ = self.run_cli("verify-5500000.json", edit, "verify", PINS)
        self.assertEqual(code, 3)
        self.assertIn("(1 more update(s) after the pin block, which this node's old state does not show)", out)
        self.assertIn("(2 more update(s) after the pin block", out)
        _, out, _ = self.run_cli("verify-5500000.json", lambda m, p, r: r, "verify", PINS)
        self.assertNotIn("more update(s)", out)

    # -- probe
    def probe(self, edit):
        return self.run_cli("flm-probe.json", edit, "probe", FLM, "--from", "12782000", "--until", "12783000")

    def test_empty_result_stack_is_not_a_value(self):
        # was: "0 change(s); None -> None ... no change found", exit 0
        def edit(m, p, r):
            return {**r, "stack": []} if m == "invokescripthistoric" and is_probe(p) else r
        code, out, err = self.probe(edit)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("totalSupply() at 12782000: the node sent an empty result stack", err)

    def test_fault_still_reads_as_none(self):
        class Faulting:
            def batch(self, reqs):
                return [{"state": "FAULT", "stack": [], "exception": "method not found"} for _ in reqs]
        self.assertEqual(probe_at(Faulting(), FLM, "x", [5]), {5: None})

    def test_unread_logs_do_not_rule_out_an_update(self):
        def edit(m, p, r):
            return {k: v for k, v in r.items() if k != "executions"} if m == "getapplicationlog" else r
        code, out, _ = self.probe(edit)
        self.assertEqual(code, 0)
        self.assertNotIn("no deploy/update/destroy", out)
        self.assertIn("2 of the block's 2 application log(s) could not be read", out)
        _, out, _ = self.probe(lambda m, p, r: r)
        self.assertIn("no deploy/update/destroy of the contract in this block", out)
        self.assertNotIn("could not be read", out)

    def test_probe_needs_the_contract_state_too(self):
        def edit(m, p, r):
            return {**r, "stack": NULL} if m == "invokescripthistoric" and not is_probe(p) else r
        code, _, err = self.probe(edit)
        self.assertEqual(code, 2)
        self.assertIn("answers at block 12,782,000 but the node shows no contract there", err)

    def test_printable_bytes(self):
        # was: AttributeError: 'bytes' object has no attribute 'isprintable' (probe C symbol, or any text in an event)
        self.assertEqual(cli._fmt(b"FLM"), "FLM")
        self.assertEqual(cli._fmt(b"\x01\xff"), "01ff")

        def edit(m, p, r):
            for e in r.get("executions", []) if m == "getapplicationlog" else []:
                for n in e["notifications"]:
                    n["state"]["value"].append({"type": "ByteString", "value": base64.b64encode(b"memo").decode()})
            return r
        ev = explain_block(ReplayRpc.load(self.tape("flm-probe.json", edit)), FLM, JUMP)["txs"][0]["events"][0]
        self.assertTrue(ev.endswith(", memo)"), ev)


if __name__ == "__main__":
    unittest.main()
