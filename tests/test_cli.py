import contextlib
import io
import json
import os
import unittest

from helpers import FIX, ORBIT, POLICY, ROUTER, TIP, build
from n3lineage.cli import main


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


def fx(name):
    return os.path.join(FIX, name)


class CliTests(unittest.TestCase):
    def test_history_text(self):
        code, out, _ = run("history", ROUTER, "--until", str(TIP), "-q", "--replay", fx("router-history.json"))
        self.assertEqual(code, 0)
        self.assertIn("11 update(s) since deploy at block 596,838 (2021-11-18)", out)
        self.assertIn("v4    update   block   1,492,580  2022-05-04 13:55Z  tx 0xa4fe7574..cf4f", out)
        self.assertIn("breaking  methods       signature update(ByteArray nefFile, String manifest, Any data)", out)
        self.assertIn("(no manifest or code change)", out)  # v10 re-sent the same code
        # v11 (-5 bytes, same ABI): only the swap paths changed (a reworked "Invalid Path" check)
        v11 = out[out.index("v11   update"):]
        self.assertIn("code changed in 4 of 21 kept methods: swapTokenInForTokenOut/4, swapTokenInForTokenOut/5, "
                      "swapTokenOutForTokenIn/4, swapTokenOutForTokenIn/5", v11)

    def test_history_names_changed_methods_and_rollbacks(self):
        # orbit (NeoGo): short-lived versions that added a storage-reset method, then went back to the old code
        code, out, _ = run("history", ORBIT, "--until", "13500000", "-q", "--replay", fx("orbit-history.json"))
        self.assertEqual(code, 0)
        self.assertIn("11 update(s) since deploy at block 9,113,089 (2026-03-30)", out)
        ver = {b.split()[0]: b for b in out.split("\nv")[1:]}
        self.assertIn("same script as v1: back to earlier code", ver["3"])
        self.assertIn("same script as v8: back to earlier code", ver["10"])
        self.assertIn("same code in all 42 kept methods", ver["4"])  # added removeStorage, nothing else
        self.assertIn("code changed in 1 of 41 kept methods: addProject/5", ver["9"])
        self.assertNotIn("back to earlier code", ver["8"])

    def test_history_native_has_no_code_line(self):
        code, out, _ = run("history", POLICY, "--until", str(TIP), "-q", "--replay", fx("policy-history.json"))
        self.assertEqual(code, 0)
        self.assertNotIn(" code ", out)  # native scripts are stubs; their code is in the node

    def test_history_json(self):
        code, out, _ = run("history", POLICY, "--until", str(TIP), "--json", "--replay", fx("policy-history.json"))
        self.assertEqual(code, 0)
        doc = json.loads(out)
        self.assertEqual(doc["name"], "PolicyContract")
        self.assertEqual([v["hardfork"] for v in doc["versions"]], [None, "Echidna", "Faun"])
        self.assertEqual(doc["versions"][2]["summary"], {"breaking": 0, "risk": 0, "info": 9})
        self.assertNotIn("state", doc["versions"][0])

    def test_diff_versions_and_files(self):
        code, out, _ = run("diff", f"{ROUTER}@v4", f"{ROUTER}@v5", "--until", str(TIP), "-q",
                           "--replay", fx("router-history.json"))
        self.assertEqual(code, 0)
        self.assertIn("FlamingoSwapRouter v4 @1,492,580  ->  FlamingoSwapRouter v5 @1,495,220", out)
        self.assertIn("removed startUpdate(Integer blockHeight) -> Boolean", out)
        self.assertIn("3 breaking, 0 risk, 4 info", out)
        code, out, _ = run("diff", build("v3", "manifest.json"), build("v11", "manifest.json"), "--strict")
        self.assertEqual(code, 1)
        self.assertIn("4 breaking, 1 risk", out)

    def test_diff_last_update(self):
        code, out, _ = run("diff", ROUTER, "--until", str(TIP), "-q", "--replay", fx("router-history.json"))
        self.assertEqual(code, 0)
        self.assertIn("v10 @2,642,827  ->  FlamingoSwapRouter v11 @2,642,845", out)

    def test_check(self):
        code, out, _ = run("check", ROUTER, build("v3", "manifest.json"), "--replay", fx("router-check.json"))
        self.assertEqual(code, 0)
        self.assertIn("passes the on-chain checks; 6 breaking, 1 risk, 7 info change(s)", out)
        code, _, _ = run("check", ROUTER, build("v3", "manifest.json"), "--strict", "--replay",
                         fx("router-check.json"))
        self.assertEqual(code, 1)
        code, out, _ = run("check", ROUTER, build("v11", "manifest.json"), "--json", "--replay",
                           fx("router-check.json"))
        self.assertEqual((code, json.loads(out)["ok"]), (0, True))

    def test_status_guard(self):
        args = ["status", ROUTER, "--replay", fx("status.json")]
        self.assertEqual(run(*args, "--expect", "11")[0], 0)
        code, out, _ = run(*args, "--expect", "10")
        self.assertEqual(code, 3)
        self.assertIn("CHANGED", out)
        code, out, _ = run(*args, "--expect-sha", "bbaf8ef2", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)[0]["upgrade_path"], "token")
        code, out, _ = run("status", POLICY, "--replay", fx("status.json"))
        self.assertIn("native (hardforks)", out)

    def test_rpc_errors_exit_2(self):
        code, _, err = run("status", "0x" + "00" * 20, "--replay", fx("status-missing.json"))
        self.assertEqual(code, 2)
        self.assertIn("Unknown contract", err)


class ReadmeOutput(unittest.TestCase):
    """The README's output blocks, replayed from the fixtures: every line it shows must still be printed."""

    def block(self, command):
        with open(os.path.join(os.path.dirname(FIX), "..", "README.md"), encoding="utf-8") as fh:
            text = fh.read()
        start = text.index("$ " + command + "\n") + len(command) + 3
        lines = text[start : text.index("```", start)].splitlines()
        # "..." elides versions; the header's "read at block" and the check's build path depend on the run
        return [ln for ln in lines if ln.strip() not in ("", "...") and "read at block" not in ln
                and not ln.startswith("update check:")]

    def assert_shown(self, command, *argv):
        _code, out, _ = run(*argv)
        for line in self.block(command):
            self.assertIn(line, out.splitlines(), f"README line not in the output of: {command}")

    def test_history(self):
        self.assert_shown(f"n3-lineage history {ROUTER}",
                          "history", ROUTER, "--until", str(TIP), "-q", "--replay", fx("router-history.json"))

    def test_diff(self):
        self.assert_shown(f"n3-lineage diff {ROUTER}@v4 {ROUTER}@v5 -q",
                          "diff", f"{ROUTER}@v4", f"{ROUTER}@v5", "--until", str(TIP), "-q",
                          "--replay", fx("router-history.json"))

    def test_check(self):
        self.assert_shown(f"n3-lineage check {ROUTER} build/FlamingoSwapRouter.manifest.json",
                          "check", ROUTER, build("v3", "manifest.json"), "--replay", fx("router-check.json"))


if __name__ == "__main__":
    unittest.main()
