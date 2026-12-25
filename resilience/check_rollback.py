"""Offline release controller tests."""
import os
import unittest
from unittest.mock import Mock, patch
import rollback as r


class Tests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, RD_LAB_RELEASE="base")
        env.start()
        self.addCleanup(env.stop)
        self.lab = r.Releases()
        self.lab.app = "http://127.0.0.1:5050"
        self.lab.tags = ["base", "good", "bad"]
        self.lab.event = Mock()
        self.lab.baseline = Mock(return_value=True)
        self.lab.identity = Mock(side_effect=lambda: os.environ["RD_LAB_RELEASE"])
        self.lab.replace = Mock(side_effect=lambda tag: os.environ.update(RD_LAB_RELEASE=tag))
        self.lab.last_http = dict(health=dict(code=200), ready=dict(code=503))
        self.lab.recovered = Mock(side_effect=lambda: os.environ["RD_LAB_RELEASE"] != "bad")
        for mock in (patch("rollback.time.sleep"), patch("rollback.get",
                     return_value=(503, {"status": "rollback-drill"}))):
            mock.start()
            self.addCleanup(mock.stop)

    def test_rolls_back_to_promoted_release(self):
        self.lab.exercise("rollback")
        self.assertEqual([c.args[0] for c in self.lab.replace.call_args_list], ["good", "bad", "good"])
        self.assertEqual(self.lab.recovered.call_count, 9)

    def test_wrong_image(self):
        self.lab.identity.side_effect = ["base", "bad", "wrong"]
        with self.assertRaisesRegex(RuntimeError, "ID mismatch"):
            self.lab.deploy("bad")

    def test_unhealthy_restore(self):
        self.lab.recovered.side_effect = lambda: False
        with self.assertRaisesRegex(RuntimeError, "Restored release"):
            self.lab.deploy("bad")

    def test_missing_fault(self):
        self.lab.recovered.side_effect = lambda: True
        with self.assertRaisesRegex(RuntimeError, "unexpectedly passed"):
            self.lab.exercise("rollback")

    def test_unrelated_failure(self):
        with patch("rollback.get", return_value=(503, {"status":"unavailable"})):
            with self.assertRaisesRegex(RuntimeError, "Unexpected readiness"):
                self.lab.exercise("rollback")

    def test_startup_error(self):
        self.lab.replace.side_effect = [RuntimeError("start failed"), None]
        with self.assertRaisesRegex(RuntimeError, "start failed"):
            self.lab.deploy("bad")
        self.lab.replace.assert_called_with("base")


if __name__ == "__main__":
    unittest.main()
