"""Offline report checks based on the observed local drill sequences."""
import unittest
from traffic_report import summarize


def event(name, **fields):
    return dict(event=name, **fields)


def fixture(label):
    rows = [event("starting", cases=[label]), event("lab schema initialized"),
            event("app database check passed")]
    if label == "blue-green":
        rows += [event("route verified", backend="blue"),
                 event("route verified", backend="green"),
                 event("three consecutive readiness failures", injected=True),
                 event("route verified", backend="blue"),
                 event("traffic restored", seconds=1.483),
                 event("proxy health samples", blue=23, green=15, errors=0)]
    else:
        for phase, targets in [("initial baseline", [0]), ("healthy", [10, 25, 50, 100]),
                               ("reset after healthy rollout", [0]), ("failure", [10, 25]),
                               ("rollback", [0])]:
            for target in targets:
                rows.append(event("traffic measured", phase=phase, target=target,
                                  blue=100-target, green=target))
                if target == 0:
                    rows.append(event("blue restored", reason=phase,
                                      seconds=1.358 if phase == "rollback" else 1.487))
                elif phase == "failure" and target == 25:
                    rows.extend([event("green fault injected", target=25),
                                 event("canary rejected", target=25)])
                else:
                    rows.append(event("stage accepted", phase=phase, target=target))
    return rows + [event("disposable stack removed"), event("all requested checks passed")]


class Checks(unittest.TestCase):
    def test_bluegreen(self):
        self.assertIn("1.483 s", summarize("bluegreen", fixture("blue-green")))

    def test_canary_uses_rollback_time(self):
        self.assertIn("1.358 s", summarize("canary", fixture("canary")))

    def test_invalid_evidence(self):
        for name, index, changes in [
            ("blue-green", 4, dict(backend="blue")), ("blue-green", 5, dict(injected=False)),
            ("blue-green", 7, dict(seconds=float("nan"))), ("blue-green", 8, dict(errors=1)),
            ("canary", 5, dict(blue=93, green=7)), ("canary", -4, dict(blue=99, green=1)),
            ("canary", -5, dict(target=50)), ("canary", -2, dict(event="cleanup failed")),
        ]:
            with self.subTest(name=name, changes=changes):
                rows = fixture(name)
                rows[index].update(changes)
                with self.assertRaises(ValueError):
                    summarize(name.replace("-", ""), rows)

    def test_tolerance(self):
        rows = fixture("canary")
        rows[5].update(blue=92, green=8)
        self.assertIn("92 | 8", summarize("canary", rows))

    def test_missing_stage(self):
        rows = fixture("canary")
        del rows[7:9]
        with self.assertRaises(ValueError):
            summarize("canary", rows)


if __name__ == "__main__":
    unittest.main()
