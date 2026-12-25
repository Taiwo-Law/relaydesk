"""Offline checks. No Docker daemon required."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import run


class Checks(unittest.TestCase):
    def setUp(self):
        self.lab = run.Lab()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.lab.report = Path(folder.name) / "report.json"
        self.lab.app = "app"
        self.lab.prom = "prom"
        self.lab.db_id = "database-id"
        self.lab.app_id = "app-id"

    def test_schema(self):
        sql = run.baseline_sql()
        for table in ("tickets", "ticket_audit", "users", "auth_tokens"):
            self.assertIn("CREATE TABLE IF NOT EXISTS " + table + " (", sql)

    def test_diagnostics(self):
        env = self.lab.report.parent / "postgres.env"
        env.write_text("POSTGRES_PASSWORD=samplepassword")
        with patch.dict(run.os.environ, DRILL_ENV=str(env)), patch("run.subprocess.run") as proc:
            proc.return_value.returncode = 1
            proc.return_value.stdout = "setup"
            proc.return_value.stderr = "failed samplepassword"
            with self.assertRaises(RuntimeError) as error:
                run.docker("compose", "exec")
            self.assertIn("setup", str(error.exception))
            self.assertIn("failed [redacted]", str(error.exception))
            self.assertNotIn("samplepassword", str(error.exception))

    def test_dependency_contract(self):
        with patch("run.get") as get, patch.object(self.lab, "probe", return_value="0"):
            for code, expected in [(503, True), (500, False), (200, False)]:
                get.side_effect = [(200, {"status": "healthy"}), (code, {"status": "unavailable"})]
                self.assertEqual(self.lab.degraded(), expected)

    def test_interrupt_cleanup(self):
        with patch.object(self.lab, "compose") as compose, patch.object(
                self.lab, "setup", side_effect=KeyboardInterrupt), patch.dict(run.os.environ):
            with self.assertRaises(KeyboardInterrupt):
                self.lab.run(("network",))
            self.assertEqual(compose.call_args.args[:2], ("down", "--volumes"))
            events = json.loads(self.lab.report.read_text())["events"]
            self.assertEqual(events[-2]["event"], "failed")
            self.assertEqual(events[-1]["event"], "disposable stack removed")

    def test_restart_port(self):
        self.lab.app = "http://127.0.0.1:50100"
        binding = 'running [{"HostIp":"127.0.0.1","HostPort":"50101"}]'
        with patch("run.docker", side_effect=["restarting null", "running []", binding]), patch(
                "run.get", side_effect=[(200, {"status":"healthy"}), (200, {"status":"ready"})]) as get:
            self.assertFalse(self.lab.recovered())
            self.assertFalse(self.lab.recovered())
            self.assertTrue(self.lab.recovered())
            self.assertEqual(self.lab.app, "http://127.0.0.1:50101")
            self.assertEqual([c.args[0] for c in get.call_args_list], [self.lab.app] * 2)

    def test_still_unready(self):
        with patch("run.docker", return_value='running [{"HostIp":"127.0.0.1","HostPort":"50102"}]'), patch(
                "run.get", side_effect=[(200, {"status":"healthy"}), (503, {"status":"unavailable"})]):
            self.assertFalse(self.lab.recovered())
            self.assertEqual(self.lab.last_http["ready"]["code"], 503)

    def test_external_binding(self):
        with patch("run.docker", return_value='running [{"HostIp":"0.0.0.0","HostPort":"50103"}]'):
            with self.assertRaisesRegex(RuntimeError, "loopback"):
                self.lab.recovered()

    def test_restart_failure(self):
        with patch.object(self.lab, "baseline", return_value=True), patch.object(
                self.lab, "compose"), patch.object(self.lab, "restarts", return_value=0), patch(
                "run.time.monotonic", side_effect=[0, 0, 0, 0, 0, 61]), patch("run.time.sleep"):
            with self.assertRaisesRegex(RuntimeError, "Docker restarted"):
                self.lab.exercise("restart")

    def test_scenarios(self):
        with patch.object(self.lab, "compose") as compose, patch("run.docker") as docker, patch.object(
                self.lab, "baseline", return_value=True), patch.object(self.lab, "degraded", return_value=True), patch.object(
                self.lab, "restarts", side_effect=[0, 1, 1]), patch.object(self.lab, "recovered", return_value=True), patch.object(
                self.lab, "probe", return_value="0"), patch.object(self.lab, "alert", return_value="firing"):
            for case in run.CASES:
                self.lab.exercise(case)
            compile(compose.call_args_list[0].args[-1], "signal", "exec")
            self.assertEqual([c.args[1] for c in docker.call_args_list], ["disconnect", "connect"])
            self.assertEqual(docker.call_args.args[2:4], ("--alias", "db"))
            self.assertEqual([e["case"] for e in self.lab.events if e["event"] == "passed"], list(run.CASES))


if __name__ == "__main__":
    unittest.main()
