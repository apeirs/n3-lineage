"""JSON-RPC batches against a node that limits their size, as neo-cli 3.11.6 does."""

import unittest

from n3lineage.rpc import Rpc, RpcError


class LimitedNode(Rpc):
    """Answers like neo-cli 3.11.6 (read on seed1.neo.org, 2026-12-24): one error object above `limit` requests."""

    def __init__(self, limit):
        super().__init__(["http://node.invalid"])
        self.limit = limit
        self.sizes = []

    def _post(self, body, lane=0):
        self.sizes.append(len(body))
        if len(body) > self.limit:
            text = f"Batch size exceeds the maximum of {self.limit}."
            return {"jsonrpc": "2.0", "id": None,
                    "error": {"code": -32600, "message": f"Invalid request - {text}", "data": text}}
        return [{"jsonrpc": "2.0", "id": r["id"], "result": r["params"][0]} for r in body]


class BatchLimit(unittest.TestCase):
    def test_smaller_batches_in_order(self):
        node = LimitedNode(10)
        self.assertEqual(node.batch([("m", [i]) for i in range(45)]), list(range(45)))
        self.assertEqual(node.sizes, [40, 10, 10, 10, 10, 5])

    def test_no_limit_no_change(self):
        node = LimitedNode(40)
        self.assertEqual(node.batch([("m", [i]) for i in range(45)]), list(range(45)))
        self.assertEqual(node.sizes, [40, 5])

    def test_a_node_that_refuses_batches_is_an_error(self):
        with self.assertRaises(RpcError):
            LimitedNode(0).batch([("m", [1]), ("m", [2])])


if __name__ == "__main__":
    unittest.main()
