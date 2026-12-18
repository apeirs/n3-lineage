import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from helpers import FIX, HERE, POLICY, ROUTER, load_json
from n3lineage import cli
from n3lineage.lineage import invoke_script_get_contract
from n3lineage.rpc import _key
import test_cli
from test_cli import fx, run

BNEO = "0x48c40d4666f93408be1bef038b6722404d9a4c2a"  # BurgerNEO: v1 at block 5,500,000, v2 at 9,444,580
PINS = fx("pins-5500000.lock")  # BurgerNEO, FlamingoSwapRouter, PolicyContract pinned at block 5,500,000
RECORDED = 1797324105.258 + 60  # one minute after the newest block in verify-5500000.json was made


def at_recording(test):
    """Replay as if run when the fixtures were recorded, so the head-age check sees a fresh node."""
    return mock.patch.object(cli, "_now", lambda: RECORDED)(test)


def write(path, doc):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
    return path


class LockTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        patcher = mock.patch.object(cli, "_now", lambda: RECORDED)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_lock_at_height_matches_fixture(self):
        out_path = os.path.join(self.dir, "n3-lineage.lock")
        code, out, _ = run("lock", BNEO, ROUTER, "PolicyContract", "--at", "5500000", "-o", out_path, "-q",
                           "--replay", fx("lock-5500000.json"))
        self.assertEqual(code, 0)
        self.assertIn("3 contract(s) pinned at block 5,500,000 (mainnet)", out)
        self.assertIn("BurgerNEO                0x48c40d4666f93408be1bef038b6722404d9a4c2a  v1", out)
        self.assertEqual(load_json(out_path), load_json(PINS))

    def test_verify_names_updates_and_what_changed(self):
        code, out, _ = run("verify", PINS, "-q", "--replay", fx("verify-5500000.json"))
        self.assertEqual(code, 3)
        self.assertIn("BurgerNEO                0x48c40d4666f93408be1bef038b6722404d9a4c2a  v1 -> v2  UPDATED", out)
        self.assertIn("v2 at block 9,444,580  2026-04-30 11:50Z  tx 0x26f1c0b5..bea3  by "
                      "NfgJDvxqwQ4GmJkBcSVhH77dY7B4pSjQim", out)
        self.assertIn("info      methods       added switchRewardEnabled() -> Void", out)
        self.assertIn("code changed in 1 of 23 kept methods: onNEP17Payment/3", out)
        self.assertIn(f"FlamingoSwapRouter       {ROUTER}  v11  unchanged", out)
        self.assertIn("v1 at block 7,300,000  2025-05-15 16:59Z  OnPersist (hardfork Echidna)", out)
        self.assertIn("v2 at block 8,800,000  2026-02-03 17:07Z  OnPersist (hardfork Faun)", out)
        self.assertIn("2 of 3 pinned contract(s) changed", out)

    def test_verify_json(self):
        code, out, _ = run("verify", PINS, "--json", "--replay", fx("verify-5500000.json"))
        self.assertEqual(code, 3)
        doc = json.loads(out)
        self.assertEqual([c["status"] for c in doc["contracts"]], ["updated", "unchanged", "updated"])
        self.assertEqual(doc["contracts"][0]["summary"], {"breaking": 0, "risk": 0, "info": 4})
        self.assertEqual([u["block"] for u in doc["contracts"][2]["updates"]], [7300000, 8800000])

    def test_verify_on_neo_cli_still_diffs(self):
        # C# neo-cli has no historic calls: no update blocks, same verdict and diff
        code, out, _ = run("verify", PINS, "-q", "--replay", fx("verify-5500000-neocli.json"))
        self.assertEqual(code, 3)
        self.assertIn("(which block: needs a NeoGo node", out)
        self.assertIn("code changed in 1 of 23 kept methods: onNEP17Payment/3", out)
        self.assertIn("2 of 3 pinned contract(s) changed", out)

    def test_verify_unchanged_exits_0(self):
        pins = load_json(PINS)
        pins["contracts"] = [c for c in pins["contracts"] if c["hash"] == ROUTER]
        path = os.path.join(self.dir, "router.lock")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(pins, fh)
        code, out, _ = run("verify", path, "-q", "--replay", fx("verify-5500000.json"))
        self.assertEqual(code, 0)
        self.assertIn("all pinned contracts unchanged", out)

    def test_verify_destroyed(self):
        gone = "0x" + "11" * 20
        pins = load_json(PINS)
        pins["contracts"][1] = dict(pins["contracts"][1], hash=gone, name="Gone")
        pins["contracts"][1]["state"] = dict(pins["contracts"][1]["state"], hash=gone)
        tape = load_json(fx("verify-5500000-neocli.json"))
        tip = tape[_key("getblockcount", [])] - 1
        tape[_key("getcontractstate", [gone])] = {"__error__": "getcontractstate: Unknown contract", "code": -100}
        script = invoke_script_get_contract(gone, counter_only=True)
        for h in (5500000, tip):
            tape[_key("invokescripthistoric", [h, script])] = {"__error__": "Method not found", "code": -32601}
        lock, rec = os.path.join(self.dir, "x.lock"), os.path.join(self.dir, "tape.json")
        for p, d in ((lock, pins), (rec, tape)):
            with open(p, "w", encoding="utf-8") as fh:
                json.dump(d, fh)
        code, out, _ = run("verify", lock, "-q", "--replay", rec)
        self.assertEqual(code, 3)
        self.assertIn(f"Gone                     {gone}  v11 -> gone  DESTROYED", out)
        self.assertIn("(destroyed: none of its methods can be called any more)", out)
        self.assertNotIn("no manifest or code change", out)  # bug 4: was printed for destroyed rows

    def test_verify_hash_that_never_existed(self):
        # bug 4: a NeoGo node finds no destroy after the pin block, so do not claim one happened
        gone = "0x" + "22" * 20
        pins = load_json(PINS)
        pins["contracts"] = [dict(pins["contracts"][1], hash=gone, name="Never")]
        pins["contracts"][0]["state"] = dict(pins["contracts"][0]["state"], hash=gone)
        tape = load_json(fx("verify-5500000.json"))
        tip = tape[_key("getblockcount", [])] - 1
        tape[_key("getcontractstate", [gone])] = {"__error__": "getcontractstate: Unknown contract", "code": -100}
        script = invoke_script_get_contract(gone, counter_only=True)
        for h in (5500000, tip):
            tape[_key("invokescripthistoric", [h, script])] = {"state": "HALT", "stack": [{"type": "Any"}]}
        lock, rec = write(os.path.join(self.dir, "x.lock"), pins), write(os.path.join(self.dir, "t.json"), tape)
        code, out, _ = run("verify", lock, "-q", "--replay", rec)
        self.assertEqual(code, 3)
        self.assertIn("v11 -> gone  DESTROYED", out)
        self.assertIn("(no destroy found after the pin block: this hash may never have existed", out)
        self.assertNotIn("no manifest or code change", out)

    def test_repin_keeps_contracts_and_network(self):
        path = os.path.join(self.dir, "n3-lineage.lock")
        shutil.copy(PINS, path)
        code, out, _ = run("lock", "-o", path, "-q", "--replay", fx("verify-5500000.json"))
        self.assertEqual(code, 0)
        doc = load_json(path)
        self.assertEqual([c["updatecounter"] for c in doc["contracts"]], [2, 11, 2])
        self.assertEqual(doc["contracts"][2]["hash"], POLICY)
        code, out, _ = run("verify", path, "-q", "--replay", fx("verify-5500000.json"))
        self.assertEqual(code, 0, out)

    def test_not_a_lock_file(self):
        code, _, err = run("verify", fx("status.json"), "-q")
        self.assertEqual(code, 4)
        self.assertIn("not an n3-lineage lock file", err)

    # bug 2: a malformed lock raised a traceback and exited 1 (= findings); now a clean message and exit 4
    def test_malformed_lock_exits_4(self):
        pins = load_json(PINS)
        cases = {
            "list": [1, 2],
            "no block": {k: v for k, v in pins.items() if k != "block"},
            "no contracts": {k: v for k, v in pins.items() if k != "contracts"},
            "no state": dict(pins, contracts=[{k: v for k, v in pins["contracts"][0].items() if k != "state"}]),
            "bad network": dict(pins, network="moonnet"),
            "hash mismatch": dict(pins, contracts=[dict(pins["contracts"][0], hash=ROUTER)]),
        }
        for why, doc in cases.items():
            with self.subTest(why):
                path = write(os.path.join(self.dir, "bad.lock"), doc)
                code, out, err = run("verify", path, "-q", "--replay", fx("verify-5500000.json"))
                self.assertEqual(code, 4, err)
                self.assertNotIn("Traceback", err)
                self.assertRegex(err, r"^n3-lineage: .*bad.lock (is malformed|is not an n3-lineage lock file)")
                self.assertEqual(out, "")
        with open(os.path.join(self.dir, "cut.lock"), "w", encoding="utf-8") as fh:
            fh.write('{"n3-lineage-lock": 1, "contr')
        code, _, err = run("verify", os.path.join(self.dir, "cut.lock"), "-q")
        self.assertEqual((code, "is not readable JSON" in err), (4, True))
        code, _, err = run("verify", os.path.join(self.dir, "missing.lock"), "-q")
        self.assertEqual((code, "not found" in err), (4, True))

    # bug 3: an empty lock printed "all pinned contracts unchanged" and exited 0
    def test_empty_lock_exits_4(self):
        path = write(os.path.join(self.dir, "empty.lock"), dict(load_json(PINS), contracts=[]))
        code, out, err = run("verify", path, "-q", "--replay", fx("verify-5500000.json"))
        self.assertEqual(code, 4)
        self.assertIn("pins no contracts", err)
        self.assertNotIn("unchanged", out)


class Freshness(unittest.TestCase):
    """Bug 1: a node behind the pin block, stuck or lagging said "all pinned contracts unchanged", exit 0."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        pins = load_json(PINS)
        pins["contracts"] = [c for c in pins["contracts"] if c["hash"] == ROUTER]  # unchanged since the pin
        self.lock = write(os.path.join(self.dir, "router.lock"), pins)
        self.tape = load_json(fx("verify-5500000.json"))
        self.tip = self.tape[_key("getblockcount", [])] - 1

    def verify(self, *extra, now=RECORDED):
        rec = write(os.path.join(self.dir, "tape.json"), self.tape)
        with mock.patch.object(cli, "_now", lambda: now):
            return run("verify", self.lock, "-q", "--replay", rec, *extra)

    def test_fresh_node_passes(self):
        code, out, _ = self.verify()
        self.assertEqual(code, 0)
        self.assertIn("all pinned contracts unchanged", out)

    def test_node_behind_pin_block(self):
        self.tape[_key("getblockcount", [])] = 5_000_001
        code, out, err = self.verify()
        self.assertEqual(code, 5)
        self.assertIn("the node is at block 5,000,000, behind the pin block 5,500,000", err)
        self.assertNotIn("unchanged", out)

    def test_stuck_node(self):
        code, out, err = self.verify(now=RECORDED + 3600)
        self.assertEqual(code, 5)
        self.assertIn(f"the node's newest block {self.tip:,} is 61 min old", err)
        self.assertNotIn("unchanged", out)
        code, _, _ = self.verify("--max-head-age", "0", now=RECORDED + 3600)
        self.assertEqual(code, 0)

    def second(self, height=None, error=None):
        class Second:
            def __init__(self, urls, timeout):
                self.urls = urls

            def call(self, method, params=()):
                if error:
                    raise cli.RpcError(error)
                return height + 1

        return mock.patch.object(cli, "Rpc", Second)

    def test_lagging_behind_second_rpc(self):
        with self.second(self.tip + cli.MAX_LAG + 1):
            code, out, err = self.verify("--second-rpc", "https://other.example")
        self.assertEqual(code, 5)
        self.assertIn(f"{cli.MAX_LAG + 1} behind --second-rpc https://other.example", err)
        self.assertNotIn("unchanged", out)
        with self.second(self.tip + cli.MAX_LAG):
            code, _, _ = self.verify("--second-rpc", "https://other.example")
        self.assertEqual(code, 0)

    def test_second_rpc_down(self):
        with self.second(error="no RPC endpoint answered"):
            code, _, err = self.verify("--second-rpc", "https://other.example")
        self.assertEqual(code, 5)
        self.assertIn("did not answer", err)


class CiAssertsExitCode(unittest.TestCase):
    # bug 5: the CI step accepted any failure of the old lock, an RPC error (exit 2) too
    def test_ci_checks_exit_3(self):
        root = os.path.dirname(HERE)
        with open(os.path.join(root, ".github", "workflows", "ci.yml"), encoding="utf-8") as fh:
            ci = fh.read()
        with open(os.path.join(root, "action.yml"), encoding="utf-8") as fh:
            action = fh.read()
        self.assertIn('echo "exit-code=$code" >> "$GITHUB_OUTPUT"', action)
        self.assertIn("value: ${{ steps.verify.outputs.exit-code }}", action)
        self.assertIn('test "${{ steps.old.outputs.exit-code }}" = 3', ci)


class ReadmeVerify(unittest.TestCase):
    @at_recording
    def test_readme_verify_block(self):
        cwd, tmp = os.getcwd(), tempfile.mkdtemp()
        try:
            shutil.copy(PINS, os.path.join(tmp, "n3-lineage.lock"))
            os.chdir(tmp)
            code, out, _ = run("verify", "-q", "--replay", fx("verify-5500000.json"))
        finally:
            os.chdir(cwd)
            shutil.rmtree(tmp)
        self.assertEqual(code, 3)
        block = test_cli.ReadmeOutput.block(self, "n3-lineage verify")
        shown = [ln for ln in block if not ln.startswith("$ ") and ln != "3"]
        self.assertGreater(len(shown), 15)
        for line in shown:
            self.assertIn(line, out.splitlines())


if __name__ == "__main__":
    unittest.main()
