"""Which methods' code changed between two builds of a contract.

A NEF script changes for many reasons: new logic, a new compiler, or just a
method added in front of the others, which moves every offset. Comparing raw
bytes says "something changed". This module says where.

For each ABI method it walks the code reachable from the method's entry point
(fall-through, jumps, CALLs into helper functions, PUSHA function pointers,
TRY/ENDTRY targets) and fingerprints it with every relative target replaced by
its position in the walk and every CALLT replaced by the method token it uses.
Two builds give the same fingerprint for a method exactly when the method and
everything it calls is the same instruction sequence, wherever it sits in the
script.
"""

from __future__ import annotations

import hashlib
from typing import Any

from .model import CALL_FLAG_NAMES, CALL_FLAGS, script_bytes

# opcode -> (fixed operand size, operand length-prefix size); mirrors neo-vm OpCode.cs
_OPERANDS: dict[int, tuple[int, int]] = {op: (0, 0) for op in (
    *range(0x08, 0x0A), 0x0B, *range(0x0F, 0x22), 0x36, *range(0x38, 0x3B), 0x3F, 0x40, 0x43, 0x45, 0x46,
    *range(0x48, 0x4C), 0x4D, 0x4E, *range(0x50, 0x56), *range(0x58, 0x5F), *range(0x60, 0x67),
    *range(0x68, 0x6F), *range(0x70, 0x77), *range(0x78, 0x7F), *range(0x80, 0x87), 0x88, 0x89,
    *range(0x8B, 0x8F), *range(0x90, 0x94), *range(0x97, 0xA7), 0xA8, 0xA9, *range(0xAA, 0xAD), 0xB1,
    *range(0xB3, 0xBC), *range(0xBE, 0xC4), 0xC5, 0xC6, 0xC8, *range(0xCA, 0xD5), 0xD8, 0xE0, 0xE1,
)}
_OPERANDS.update({
    0x00: (1, 0), 0x01: (2, 0), 0x02: (4, 0), 0x03: (8, 0), 0x04: (16, 0), 0x05: (32, 0),  # PUSHINT*
    0x0A: (4, 0),  # PUSHA
    0x0C: (0, 1), 0x0D: (0, 2), 0x0E: (0, 4),  # PUSHDATA1/2/4
    0x37: (2, 0),  # CALLT
    0x3B: (2, 0), 0x3C: (8, 0),  # TRY, TRY_L
    0x41: (4, 0),  # SYSCALL
    0x56: (1, 0), 0x57: (2, 0),  # INITSSLOT, INITSLOT
    0x5F: (1, 0), 0x67: (1, 0), 0x6F: (1, 0), 0x77: (1, 0), 0x7F: (1, 0), 0x87: (1, 0),  # LD/ST with index
    0xC4: (1, 0), 0xD9: (1, 0), 0xDB: (1, 0),  # NEWARRAY_T, ISTYPE, CONVERT
})
# JMP .. JMPLE_L (0x22-0x33), CALL, CALL_L, ENDTRY, ENDTRY_L: one relative target
_BRANCH = {op: (1 if op % 2 == 0 else 4) for op in range(0x22, 0x36)}
_BRANCH.update({0x3D: 1, 0x3E: 4})
for _op, _n in _BRANCH.items():
    _OPERANDS[_op] = (_n, 0)
_STOP = {0x22, 0x23, 0x38, 0x3A, 0x3D, 0x3E, 0x3F, 0x40, 0xE0}  # no fall-through: JMP, ABORT, THROW, ENDTRY,
# ENDFINALLY, RET, ABORTMSG
PUSHA, CALLT, TRY, TRY_L = 0x0A, 0x37, 0x3B, 0x3C


class CodeError(ValueError):
    """The script cannot be decoded (unknown opcode, truncated operand, target outside the script)."""


def disassemble(script: bytes) -> dict[int, tuple[int, bytes, int]]:
    """offset -> (opcode, operand, offset of the next instruction)."""
    out, i = {}, 0
    while i < len(script):
        op = script[i]
        if op not in _OPERANDS:
            raise CodeError(f"unknown opcode 0x{op:02x} at offset {i}")
        fixed, prefix = _OPERANDS[op]
        start = i + 1 + prefix
        n = int.from_bytes(script[i + 1 : start], "little") if prefix else fixed
        if start + n > len(script):
            raise CodeError(f"truncated operand at offset {i}")
        out[i] = (op, script[start : start + n], start + n)
        i = start + n
    return out


def _targets(off: int, op: int, operand: bytes) -> list[int]:
    if op in _BRANCH or op == PUSHA:
        return [off + int.from_bytes(operand, "little", signed=True)]
    if op in (TRY, TRY_L):
        half = len(operand) // 2
        rel = [int.from_bytes(operand[:half], "little", signed=True),
               int.from_bytes(operand[half:], "little", signed=True)]
        return [off + r for r in rel if r]  # 0 = no catch / no finally block
    return []


def fingerprint(code: dict[int, tuple[int, bytes, int]], tokens: list[Any], entry: int) -> str:
    """sha256 of the code reachable from `entry`, independent of where it sits in the script."""
    label: dict[int, int] = {}
    order: list[int] = []
    todo = [entry]
    while todo:
        off = todo.pop()
        # follow one straight line of instructions; branch targets go on the stack
        branches: list[int] = []
        while off not in label:
            if off not in code:
                raise CodeError(f"jump into the middle of an instruction or outside the script at {off}")
            label[off] = len(order)
            order.append(off)
            op, operand, nxt = code[off]
            branches += _targets(off, op, operand)
            if op in _STOP:
                break
            off = nxt
        todo += reversed(branches)
    h = hashlib.sha256()
    for off in order:
        op, operand, _ = code[off]
        if op in _BRANCH or op in (PUSHA, TRY, TRY_L):
            norm = repr([label[t] for t in _targets(off, op, operand)]).encode()
            if op in (TRY, TRY_L):  # keep which of catch/finally is present
                half = len(operand) // 2
                norm += bytes([bool(int.from_bytes(operand[:half], "little")),
                               bool(int.from_bytes(operand[half:], "little"))])
        elif op == CALLT:
            i = int.from_bytes(operand, "little")
            t = tokens[i] if i < len(tokens) else {}
            norm = repr(sorted(t.items())).encode()
        else:
            norm = operand
        h.update(bytes([op]) + len(norm).to_bytes(4, "little") + norm)
    return h.hexdigest()


_FLAG_BITS = {**{v: k for k, v in CALL_FLAGS.items()}, **{v: k for k, v in CALL_FLAG_NAMES.items()}}


def _flags(v: Any) -> Any:
    """Call flags as a number: nodes and our NEF parser may spell a combination differently."""
    if isinstance(v, str):
        bits = 0
        for part in v.split(","):
            if part.strip() not in _FLAG_BITS:
                return v
            bits |= _FLAG_BITS[part.strip()]
        return bits
    return v


def method_fingerprints(nef: dict[str, Any], manifest: dict[str, Any]) -> dict[tuple[str, int], str]:
    """(name, parameter count) -> fingerprint of the method's reachable code. Raises CodeError."""
    code = disassemble(script_bytes(nef))
    tokens = [{**{k: t.get(k) for k in ("hash", "method", "paramcount", "hasreturnvalue")},
               "callflags": _flags(t.get("callflags"))} for t in nef.get("tokens", [])]
    out = {}
    for m in manifest.get("abi", {}).get("methods", []):
        key = (m["name"], len(m.get("parameters", [])))
        out[key] = fingerprint(code, tokens, m.get("offset", 0))
    return out


def changed_methods(old_nef: dict[str, Any], old_manifest: dict[str, Any],
                    new_nef: dict[str, Any], new_manifest: dict[str, Any]) -> tuple[list[str], int]:
    """Methods present in both builds whose code differs, as "name/n", and how many methods were compared."""
    a = method_fingerprints(old_nef, old_manifest)
    b = method_fingerprints(new_nef, new_manifest)
    common = sorted(a.keys() & b.keys())
    return [f"{n}/{c}" for n, c in common if a[(n, c)] != b[(n, c)]], len(common)
