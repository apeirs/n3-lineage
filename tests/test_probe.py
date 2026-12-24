import contextlib
import io
import json
import os
import tempfile
import unittest

from helpers import FIX, FLM, CounterRpc, replay
from n3lineage.cli import main
from n3lineage.lineage import TooManyChanges, explain_block, find_changes, probe_at
from n3lineage.model import address_of, invoke_script_call, hex_to_hash

# FLM's total supply jumped over x61,000 in one transaction at this block (neo-project/neo#4749 asked why)
JUMP = 12782705
TX = "0x5e310782aac17676a80572e073ba0d70a7d533caff60b38a4e23740ddec22030"
SENDER = "NWuHQdxabXPdC6vVwJhxjYELDQPqc1d4TG"


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


class ProbeTests(unittest.TestCase):
    def test_script_layout(self):
        import base64
        s = base64.b64decode(invoke_script_call(FLM, "totalSupply"))
        self.assertEqual(s[:3], b"\x10\xc0\x1f")
        self.assertIn(b"\x0b" + b"totalSupply", s)
        self.assertIn(hex_to_hash(FLM), s)
        self.assertEqual(s[-5:], bytes.fromhex("41627d5b52"))

    def test_address_roundtrip_with_a_sender_the_node_reported(self):
        ev = explain_block(replay("flm-probe.json"), FLM, JUMP)["txs"][0]["events"][0]
        self.assertIn(SENDER, ev)  # Transfer(.., to=<tx sender>, ..) decoded from a 20-byte hash
        self.assertEqual(len(address_of(bytes(20))), 34)

    def test_bisects_a_value_not_the_counter(self):
        steps = [(100, 5), (101, 9), (70_000, 2)]
        val = lambda h: 1 + sum(v - 1 for at, v in steps if h >= at) if h < 70_000 else 2  # noqa: E731
        rpc = CounterRpc(val)
        read = lambda r, c, hs: probe_at(r, c, "totalSupply", hs)  # noqa: E731
        ch = find_changes(rpc, FLM, 0, 100_000, read=read)
        self.assertEqual([h for h, _b, _a in ch], [100, 101, 70_000])
        with self.assertRaises(TooManyChanges):
            find_changes(CounterRpc(lambda h: h // 10), FLM, 0, 100_000, read=read, limit=20)

    def test_bisection_misses_a_change_that_reverts(self):
        # Documented limit: only intervals whose ends differ are split, so 5 -> 9 -> 5 inside (0, 100000] is not seen,
        # and a reverted pair inside a changing interval is not either.
        read = lambda r, c, hs: probe_at(r, c, "totalSupply", hs)  # noqa: E731
        self.assertEqual(find_changes(CounterRpc(lambda h: 9 if 400 <= h < 500 else 5), FLM, 0, 100_000, read=read), [])
        ch = find_changes(CounterRpc(lambda h: 9 if 400 <= h < 500 else (7 if h >= 90_000 else 5)), FLM, 0, 100_000, read=read)
        self.assertEqual([h for h, _b, _a in ch], [90_000])

    def test_neocli_node_gets_a_clear_error(self):
        # C# neo-cli 3.10.2 (seed1.neo.org) answers invokescripthistoric with -32601 Method not found
        code, out, err = run("history", "PolicyContract", "-q", "--replay", os.path.join(FIX, "neocli-history.json"))
        self.assertEqual(code, 2)
        self.assertIn("this node has no invokescripthistoric, which only NeoGo serves", err)
        self.assertIn("status, check and diff of local files work on any node", err)

    def test_flm_supply_jump_recorded(self):
        args = ("probe", FLM, "--from", "12782000", "--until", "12783000", "-q", "--replay", os.path.join(FIX, "flm-probe.json"))
        code, out, _ = run(*args)
        self.assertEqual(code, 0)
        self.assertIn("1 change(s); 57,470,878,533,054,587 -> 3,549,189,268,605,295,808,159  (decimals 8)", out)
        self.assertIn("contract updates in this range: none", out)
        self.assertIn(f"block {JUMP:>11,}  2026-08-29 16:47Z  57,470,878,533,054,587 -> 3,549,189,268,605,295,808,159", out)
        self.assertIn(f"tx 0x5e310782..2030  by {SENDER}", out)
        self.assertIn("3,549,131,797,726,762,753,572)", out)
        self.assertIn("no deploy/update/destroy of the contract in this block", out)
        code, out, _ = run(*args, "--json")
        j = json.loads(out)
        self.assertEqual((j["changes"][0]["block"], j["changes"][0]["txs"][0]["txid"]), (JUMP, TX))
        self.assertEqual(j["updates"], [])

    def test_change_at_a_hardfork_block_names_the_unasked_block(self):
        # the recorded supply jump, on a node that lists a hardfork at that block
        with open(os.path.join(FIX, "flm-probe.json"), encoding="utf-8") as fh:
            tape = json.load(fh)
        tape['["getversion",[]]']["protocol"]["hardforks"] = [{"name": "Test", "blockheight": JUMP}]
        gone = [k for k in tape if k.startswith(f'["invokescripthistoric",[{JUMP - 1},')]
        for k in gone:
            del tape[k]  # asking for it would fail the replay
        near = next(k for k in tape if k.startswith('["invokescripthistoric",[12782702,'))
        for h in range(JUMP - 4, JUMP - 1):
            tape.setdefault(near.replace("12782702", str(h)), tape[near])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "tape.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(tape, fh)
            code, out, _ = run("probe", FLM, "--from", "12782000", "--until", "12783000", "-q", "--replay", path)
        self.assertTrue(gone)
        self.assertEqual(code, 0)
        self.assertIn(f"a hardfork block; the state at block {JUMP - 1:,} was not asked for", out)

    def test_too_many_changes_shows_samples(self):
        code, out, err = run("probe", FLM, "--from", "12532215", "--until", "13032215", "--limit", "5", "-q",
                             "--replay", os.path.join(FIX, "flm-probe-sampled.json"))
        self.assertEqual(code, 2)
        self.assertIn("changes in more than 5 blocks", err)
        self.assertIn("57,470,878,533,054,587", out)
        self.assertIn("3,768,760,587,510,623,198,142", out)


if __name__ == "__main__":
    unittest.main()
