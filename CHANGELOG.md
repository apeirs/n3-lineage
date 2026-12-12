# Changelog

## 0.3.0 (2026-12-12)

- New `probe` command: pins every block where a no-argument read method (default `totalSupply`) changed its answer,
  shows the transactions and contract notifications in that block, the contract's updates in the range, and whether
  that block deployed, updated or destroyed it. Answers the kind of question in neo-project/neo#4749 ("supply of FLM
  increased 10,000-fold, what caused this?"): block 12,782,705, one transfer, no contract update.
- `find_changes` takes a `read` function and a `limit`, so the same bisection works on any value, not only the
  updatecounter. New `probe_at`, `explain_block`, `invoke_script_call`, `address_of`.

## 0.2.1

- README diff example shows the per-method code line; tests replay the README output blocks.

## 0.2.0

- `history`/`diff` name the methods whose code changed and flag updates back to earlier code.

## 0.1.0

- `history`, `diff`, `check`, `status` for Neo N3 contracts from public RPC.
