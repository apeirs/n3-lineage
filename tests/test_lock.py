import json
import os
import shutil
import tempfile
import unittest

from helpers import FIX, POLICY, ROUTER, load_json
from n3lineage.lineage import invoke_script_get_contract
from n3lineage.rpc import _key
import test_cli
from test_cli import fx, run

BNEO = "0x48c40d4666f93408be1bef038b6722404d9a4c2a"  # BurgerNEO: v1 at block 5,500,000, v2 at 9,444,580
PINS = fx("pins-5500000.lock")  # BurgerNEO, FlamingoSwapRouter, PolicyContract pinned at block 5,500,000


class LockTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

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
        self.assertEqual(code, 2)
        self.assertIn("not an n3-lineage lock file", err)


class ReadmeVerify(unittest.TestCase):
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
