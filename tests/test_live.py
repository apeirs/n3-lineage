"""Live checks against public mainnet RPC. Opt in with N3_LIVE=1 (CI runs them on a schedule)."""

import os
import unittest

from helpers import FLM, POLICY, ROUTER
from n3lineage.check import check_update
from n3lineage.diff import diff_code
from n3lineage.lineage import counters_at, explain_block, find_changes, probe_at, state_at
from n3lineage.model import NATIVE_CONTRACTS, ContractState
from n3lineage.rpc import Rpc, RpcError

LIVE = os.environ.get("N3_LIVE") == "1"


@unittest.skipUnless(LIVE, "set N3_LIVE=1 to run live mainnet tests")
class LiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rpc = Rpc.for_network("mainnet")
        cls.tip = cls.rpc.call("getblockcount") - 1
        try:
            cls.rpc.call("invokescripthistoric", [1, "EA==", [], False])
            cls.historic = True
        except RpcError as exc:
            if exc.code != -32601:
                raise
            cls.historic = False

    def need_historic(self):
        if not self.historic:
            self.skipTest("needs invokescripthistoric, which only NeoGo serves (README: Requirements)")

    def test_native_contract_table_is_current(self):
        live = {c["hash"]: c["manifest"]["name"] for c in self.rpc.call("getnativecontracts")}
        self.assertEqual(live, {h: n for h, n in NATIVE_CONTRACTS.items() if h in live})
        self.assertLessEqual(set(live), set(NATIVE_CONTRACTS))

    def test_decoded_state_matches_getcontractstate_at_tip(self):
        self.need_historic()
        for h in (FLM, POLICY, ROUTER):
            live = ContractState.from_rpc(self.rpc.call("getcontractstate", [h]))
            hist = state_at(self.rpc, h, self.tip)
            nef = dict(hist.nef)
            self.assertTrue(nef.pop("checksum_ok"))
            self.assertEqual(hist.manifest, live.manifest, h)
            self.assertEqual(nef, live.nef, h)

    def test_flm_history_is_stable(self):
        self.need_historic()
        ch = find_changes(self.rpc, FLM, 0, self.tip)
        self.assertEqual(ch[:3], [(596711, None, 0), (663915, 0, 1), (7032215, 1, 2)])

    def test_counters_before_genesis_of_contract(self):
        self.need_historic()
        self.assertEqual(counters_at(self.rpc, FLM, [100])[100], None)

    def test_current_router_build_passes_check(self):
        live = ContractState.from_rpc(self.rpc.call("getcontractstate", [ROUTER]))
        self.assertTrue(check_update(live, live).ok)

    def test_router_v11_changed_only_the_swap_methods(self):
        self.need_historic()
        old, new = state_at(self.rpc, ROUTER, 2642827), state_at(self.rpc, ROUTER, 2642845)
        self.assertEqual([c.message for c in diff_code(old, new)], [
            "code changed in 4 of 21 kept methods: swapTokenInForTokenOut/4, swapTokenInForTokenOut/5, "
            "swapTokenOutForTokenIn/4, swapTokenOutForTokenIn/5"])
        live = ContractState.from_rpc(self.rpc.call("getcontractstate", [ROUTER]))
        self.assertEqual(diff_code(new, live), [])  # RPC JSON and decoded stack agree on code and tokens


    def test_flm_supply_jump_is_pinned_to_one_block(self):
        self.need_historic()
        rd = lambda r, c, hs: probe_at(r, c, "totalSupply", hs)  # noqa: E731
        ch = find_changes(self.rpc, FLM, 12782000, 12783000, read=rd)
        self.assertEqual(ch, [(12782705, 57470878533054587, 3549189268605295808159)])
        txs = explain_block(self.rpc, FLM, 12782705)["txs"]
        self.assertEqual(txs[0]["txid"], "0x5e310782aac17676a80572e073ba0d70a7d533caff60b38a4e23740ddec22030")
        self.assertEqual(txs[0]["lifecycle"], [])


if __name__ == "__main__":
    unittest.main()
