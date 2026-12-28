"""Offline checks for switching, failure detection and traffic verification."""
import unittest
from unittest.mock import Mock, patch
import bluegreen as bg

FAULT = (503, "green", "green-drill")
GOOD = (200, "green", "ready")


class Tests(unittest.TestCase):
    def setUp(self):
        self.lab = bg.BlueGreen()
        self.lab.proxy = "proxy"
        self.lab.app = "app"
        self.lab.app_id = "app"
        self.lab.db_id = "db"
        self.lab.event = Mock()

    def test_targets(self):
        self.assertIn("http://app:5000", bg.route_config("blue"))
        self.assertIn("http://green:5000", bg.route_config("green"))
        with self.assertRaises(KeyError):
            bg.route_config("other")

    def test_transient_failure_resets_count(self):
        with patch("bluegreen.sample", side_effect=[FAULT, FAULT, GOOD, FAULT, FAULT, FAULT]) as probe, patch("bluegreen.time.sleep"):
            self.assertTrue(self.lab.monitor())
            self.assertEqual(probe.call_count, 6)

    def test_unexpected_failure(self):
        with patch("bluegreen.sample", return_value=(0, None, None)), patch("bluegreen.time.sleep"):
            self.assertFalse(self.lab.monitor())

    def test_no_fault(self):
        with patch("bluegreen.sample", return_value=GOOD), patch("bluegreen.time.sleep"):
            with self.assertRaises(RuntimeError):
                self.lab.monitor()

    def test_wrong_backend(self):
        with patch("bluegreen.sample", side_effect=[(200,"green","healthy"), GOOD]):
            self.assertFalse(bg.ready("proxy", "blue"))

    def exercise(self, standby=True, errors=0):
        self.lab.address = Mock(side_effect=["proxy", "green"])
        self.lab.compose = Mock(side_effect=["", "db", "app"])
        self.lab.switch = Mock()
        self.lab.monitor = Mock(return_value=True)
        self.lab.baseline = Mock(return_value=True)
        self.started = bg.threading.Event()
        def traffic(stop, counts):
            counts.update(blue=3, green=3, errors=errors)
            self.counts = counts
            self.started.set()
            stop.wait(5)
        self.lab.observe = traffic
        def checks(label, test, timeout):
            if label == "blue traffic":
                self.assertTrue(self.started.wait(2))
            if label == "blue traffic resumed":
                self.counts["blue"] += 3
            self.assertTrue(test())
        with patch("bluegreen.ready", side_effect=[True, standby]), patch("bluegreen.wait", side_effect=checks):
            self.lab.exercise("blue-green")

    def test_switch_and_revert(self):
        self.exercise()
        self.assertEqual([c.args[0] for c in self.lab.switch.call_args_list], ["blue","green","blue"])

    def test_unsafe_standby(self):
        with self.assertRaisesRegex(RuntimeError, "rollback unsafe"):
            self.exercise(standby=False)
        self.assertEqual(self.lab.switch.call_count, 2)

    def test_dropped_samples(self):
        with self.assertRaisesRegex(RuntimeError, "sampling failed"):
            self.exercise(errors=1)


if __name__ == "__main__":
    unittest.main()
