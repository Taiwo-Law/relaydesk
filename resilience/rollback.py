"""Exercise release promotion and rollback in a disposable Compose project."""
import os
from pathlib import Path
import subprocess
import tempfile
import time

from run import HERE, Lab, docker, get, wait

# Only the test image imports this wrapper. Keep the normal health route live.
FIXTURE = """
from app import app
from flask import request

@app.before_request
def reject_readiness():
    if request.path == "/ready":
        return {"status": "rollback-drill"}, 503
"""


class Rejected(RuntimeError):
    pass


class Releases(Lab):
    def compose(self, *args, **kwargs):
        return docker("compose", "-p", self.project, "-f", "compose.yaml",
                      "-f", "rollback.yaml", *args, **kwargs)

    def build(self):
        root = HERE.parent
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
        self.tags = [f"relaydesk-lab:{sha[:12]}-{self.project}-{name}"
                     for name in ("base", "candidate", "fault")]
        with tempfile.TemporaryDirectory() as folder:
            context = Path(folder)
            # A small committed build context excludes credentials and local data.
            for name in ("Dockerfile", "app.py", "postgres_db.py", "requirements.txt"):
                data = subprocess.check_output(["git", "show", f"{sha}:{name}"], cwd=root)
                (context / name).write_bytes(data)
            original = (context / "Dockerfile").read_text(encoding="utf-8-sig")
            (context / "rollback_fixture.py").write_text(FIXTURE, encoding="ascii")
            for index, tag in enumerate(self.tags):
                recipe = original + f'\nLABEL org.opencontainers.image.revision="{sha}"\n'
                recipe += f'LABEL relaydesk.lab.release="{index}"\n'
                if index == 2:
                    recipe += 'COPY rollback_fixture.py /app/rollback_fixture.py\n'
                    recipe += 'CMD ["gunicorn", "--bind", "0.0.0.0:5000", "rollback_fixture:app"]\n'
                (context / "Dockerfile").write_text(recipe, encoding="utf-8")
                print("Building", tag, flush=True)
                docker("build", "-t", tag, str(context), timeout=600)
                self.built.append(tag)
        os.environ["RD_LAB_BASE"] = os.environ["RD_LAB_RELEASE"] = self.tags[0]

    def identity(self):
        return docker("inspect", "-f", "{{.Image}}", self.app_id)

    def replace(self, tag):
        os.environ["RD_LAB_RELEASE"] = tag
        self.compose("up", "-d", "--no-deps", "--force-recreate", "app")
        self.app_id = self.compose("ps", "-q", "app")
        if not self.app_id or docker("inspect", "-f", "{{.Config.Image}}", self.app_id) != tag:
            raise RuntimeError("Requested release did not start")
        if self.compose("ps", "-q", "db") != self.db_id:
            raise RuntimeError("Database container changed")

    def verify(self):
        consecutive = 0
        unavailable = 0
        for _ in range(30):
            if self.recovered():
                unavailable = 0
                consecutive += 1
                if consecutive == 3:
                    return
            else:
                consecutive = 0
                live = self.last_http.get("health", {}).get("code") == 200
                down = self.last_http.get("ready", {}).get("code") == 503
                unavailable = unavailable + 1 if live and down else 0
                if unavailable >= 3:
                    raise Rejected("Three readiness 503s with healthy process", get(self.app, "/ready"))
            time.sleep(1)
        raise RuntimeError(f"Release failed HTTP validation: {self.last_http}")

    def deploy(self, tag):
        previous = os.environ["RD_LAB_RELEASE"]
        previous_id = self.identity()
        self.event("deploying", release=tag, previous=previous, previous_id=previous_id)
        try:
            self.replace(tag)
            current_id = self.identity()
            if current_id == previous_id:
                raise RuntimeError("Image did not change")
            self.verify()
        except Exception as error:
            start = time.monotonic()
            self.event("release rejected", release=tag, reason=str(error))
            self.replace(previous)
            if self.identity() != previous_id:
                raise RuntimeError("Rollback image ID mismatch") from error
            try:
                self.verify()
            except Exception as failure:
                raise RuntimeError("Restored release failed HTTP verification") from failure
            self.event("rollback verified", release=previous, image_id=previous_id,
                       seconds=round(time.monotonic() - start, 3))
            raise
        self.event("release accepted", release=tag, image_id=current_id)

    def exercise(self, case):
        self.deploy(self.tags[1])
        try:
            self.deploy(self.tags[2])
        except Rejected as rejection:
            if rejection.args[1] != (503, {"status": "rollback-drill"}):
                raise RuntimeError("Unexpected readiness failure") from rejection
            wait("monitoring recovered", self.baseline, 90)
            self.event("expected rejection and recovery confirmed")
        else:
            raise RuntimeError("Faulty release unexpectedly passed")


def main():
    endpoint = os.environ.get("DOCKER_HOST") or docker(
        "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if not endpoint.startswith(("npipe://", "unix://")) or os.environ.get("DOCKER_CONTEXT"):
        raise SystemExit("Use the local Docker Desktop context without a DOCKER_CONTEXT override.")
    lab = Releases()
    lab.built = []
    try:
        lab.build()
        lab.run(("rollback",))
    finally:
        for tag in reversed(lab.built):
            try:
                docker("image", "rm", tag)
            except Exception as error:
                print("Cleanup warning:", error)


if __name__ == "__main__":
    main()
