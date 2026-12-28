"""Offline canary controller checks."""
import unittest
from unittest.mock import Mock, patch
import canary as c

BLUE = (200, "blue", "ready")
GREEN = (200, "green", "ready")
FAULT = (503, "green", "green-drill")


class Tests(unittest.TestCase):
    def setUp(self):
        self.lab = c.Canary()
        self.lab.app, self.lab.green, self.lab.proxy = "app", "green", "proxy"
        self.lab.event = Mock()
        self.lab.compose = Mock()

    def test_routes(self):
        for pct in (0, 10, 25, 50, 100):
            cfg = c.config(pct, "a123")
            self.assertEqual("server app:" in cfg, pct < 100)
            self.assertEqual("server green:" in cfg, pct > 0)
            if pct:
                self.assertIn(f"green:5000 weight={pct} ", cfg)
        with self.assertRaises(ValueError):
            c.config(110, "a123")

    def test_blue_cannot_mask_fault(self):
        with patch("canary.sample", side_effect=[FAULT, BLUE, FAULT, BLUE, FAULT]):
            with self.assertRaises(c.CanaryRejected):
                self.lab.gate()

    def test_transient_fault(self):
        with patch("canary.sample", side_effect=[FAULT, GREEN, FAULT, FAULT, GREEN, BLUE, GREEN, GREEN]):
            self.lab.gate()

    def test_missing_green(self):
        with patch("canary.sample", return_value=BLUE):
            with self.assertRaisesRegex(RuntimeError, "Insufficient"):
                self.lab.gate()

    def test_bad_split(self):
        with patch("canary.sample", return_value=(200, "blue", "healthy")):
            with self.assertRaisesRegex(RuntimeError, "outside"):
                self.lab.measure(25, "healthy")

    def test_no_green_after_rollback(self):
        with patch("canary.sample", side_effect=[(200, "blue", "healthy")]*99 + [(200, "green", "healthy")]):
            with self.assertRaisesRegex(RuntimeError, "outside"):
                self.lab.measure(0, "rollback")

    def test_block_unsafe_rollback(self):
        with patch("canary.ready", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "standby"):
                self.lab.restore("rollback")
        self.lab.compose.assert_not_called()

    def test_both_rollouts(self):
        routes = []
        def switch(pct):
            self.pct = pct
            self.index = 0
            routes.append(pct)
        def request(url, path):
            self.index += 1
            if (self.index * 37) % 100 < self.pct:
                if path == "/health":
                    return 200, "green", "healthy"
                return FAULT if self.lab.compose.called else GREEN
            return (200, "blue", "healthy") if path == "/health" else BLUE
        self.lab.route = switch
        with patch("canary.ready", return_value=True), patch("canary.sample", side_effect=request):
            self.lab.rollout()
            self.lab.rollout(inject=True)
        self.assertEqual(routes, [10, 25, 50, 100, 0, 10, 25, 0])

    def test_unexpected_error_still_fails(self):
        self.lab.route = Mock()
        self.lab.measure = Mock(side_effect=RuntimeError("bad split"))
        self.lab.restore = Mock()
        with patch("canary.ready", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "bad split"):
                self.lab.rollout(True)
        self.lab.restore.assert_called_once_with("unexpected failure")


if __name__ == "__main__":
    unittest.main()
