import unittest

from helpers import b64
from n3lineage.code import CodeError, changed_methods, disassemble, fingerprint, method_fingerprints
from n3lineage.diff import diff_states
from n3lineage.model import ContractState

TOKEN = {"hash": "0xacce6fd80d44e1796aa0c2c625e9e4e0ce39efc0", "method": "itoa", "paramcount": 1,
         "hasreturnvalue": True, "callflags": "All"}
OTHER = dict(TOKEN, method="atoi")


def nef(script: bytes, tokens=()):
    return {"script": b64(script), "tokens": list(tokens)}


def manifest(**offsets):
    return {"abi": {"methods": [{"name": n, "parameters": [], "offset": o} for n, o in offsets.items()]}}


# f calls a helper; g stands alone. Layout 1: f, g, helper.  Layout 2: helper, f, g.
LAYOUT1 = bytes([0x34, 5, 0x40, 0x11, 0x40, 0x12, 0x40])  # f: CALL +5; RET | g: PUSH1 RET | helper: PUSH2 RET
LAYOUT2 = bytes([0x12, 0x40, 0x34, 0xFE, 0x40, 0x11, 0x40])  # helper | f: CALL -2; RET | g
HELPER3 = bytes([0x34, 5, 0x40, 0x11, 0x40, 0x13, 0x40])  # layout 1, helper pushes 3


class CodeTests(unittest.TestCase):
    def test_layout_does_not_matter(self):
        a = method_fingerprints(nef(LAYOUT1), manifest(f=0, g=3))
        b = method_fingerprints(nef(LAYOUT2), manifest(f=2, g=5))
        self.assertEqual(a, b)

    def test_change_in_a_helper_shows_in_its_callers_only(self):
        changed, kept = changed_methods(nef(LAYOUT1), manifest(f=0, g=3), nef(HELPER3), manifest(f=0, g=3))
        self.assertEqual((changed, kept), (["f/0"], 2))

    def test_callt_is_compared_by_token_not_index(self):
        one = nef(bytes([0x37, 0, 0, 0x40]), [TOKEN])
        two = nef(bytes([0x37, 1, 0, 0x40]), [OTHER, TOKEN])
        other = nef(bytes([0x37, 0, 0, 0x40]), [OTHER, TOKEN])
        m = manifest(f=0)
        self.assertEqual(method_fingerprints(one, m), method_fingerprints(two, m))
        self.assertNotEqual(method_fingerprints(one, m), method_fingerprints(other, m))

    def test_call_flags_spelling_does_not_matter(self):
        a = nef(bytes([0x37, 0, 0, 0x40]), [dict(TOKEN, callflags="States, AllowCall")])
        b = nef(bytes([0x37, 0, 0, 0x40]), [dict(TOKEN, callflags="ReadStates, WriteStates, AllowCall")])
        c = nef(bytes([0x37, 0, 0, 0x40]), [dict(TOKEN, callflags="ReadStates, AllowCall")])
        m = manifest(f=0)
        self.assertEqual(method_fingerprints(a, m), method_fingerprints(b, m))
        self.assertNotEqual(method_fingerprints(a, m), method_fingerprints(c, m))

    def test_loops_and_try_terminate(self):
        code = disassemble(bytes([0x11, 0x24, 0xFF, 0x40]))  # PUSH1; JMPIF -1 (back to 0); RET
        self.assertEqual(len(fingerprint(code, [], 0)), 64)
        code = disassemble(bytes([0x3B, 4, 0, 0x40, 0x40]))  # TRY catch +4, no finally; RET; catch: RET
        self.assertEqual(len(fingerprint(code, [], 0)), 64)

    def test_bad_code_raises(self):
        with self.assertRaises(CodeError):
            disassemble(bytes([0x42]))  # not an opcode
        with self.assertRaises(CodeError):
            disassemble(bytes([0x0C, 5, 1]))  # PUSHDATA1 longer than the script
        with self.assertRaises(CodeError):
            fingerprint(disassemble(bytes([0x22, 9])), [], 0)  # JMP outside the script

    def test_diff_states_reports_methods(self):
        old = ContractState(1, 0, "0x" + "11" * 20, nef(LAYOUT1), manifest(f=0, g=3))
        moved = ContractState(1, 1, "0x" + "11" * 20, nef(LAYOUT2), manifest(f=2, g=5))
        edited = ContractState(1, 1, "0x" + "11" * 20, nef(HELPER3), manifest(f=0, g=3))
        broken = ContractState(1, 1, "0x" + "11" * 20, nef(bytes([0x42])), manifest(f=0, g=0))
        code = lambda a, b: [c.message for c in diff_states(a, b) if c.area == "code"]  # noqa: E731
        self.assertEqual(code(old, old), [])
        self.assertEqual(code(old, moved), ["same code in all 2 kept methods"])
        self.assertEqual(code(old, edited), ["code changed in 1 of 2 kept methods: f/0"])
        self.assertIn("comparison skipped: unknown opcode 0x42", code(old, broken)[0])


if __name__ == "__main__":
    unittest.main()
