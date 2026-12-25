# Local release rollback drill

From the repository root, run Python 3 with `resilience/rollback.py` using local Docker Desktop.
Use `python -B resilience/check_rollback.py` for offline controller tests.

The drill builds three temporary local image tags from the committed Dockerfile,
requirements.txt, app.py and postgres_db.py at HEAD. Each includes a commit prefix,
a random lab identifier and a release name. Base and candidate differ by a label.
The fault image imports a Flask wrapper that returns 503 only on /ready.
No Git tags, registry pushes or running production resources are involved.

The runner promotes the candidate after three consecutive successful HTTP checks.
Three consecutive readiness failures with HTTP 503 and a live process trigger
rollback, as do startup errors and exhausted retries. The runner recreates only
the app, checks the previous image ID, confirms the database container is unchanged
and repeats the HTTP checks. Only the expected injected failure followed by verified
recovery counts as a successful drill. Other failures propagate to the caller.

JSON reports under ~/RelayDesk-reports include the restored image ID and elapsed
seconds from rejection to verified recovery. Monitoring is checked separately.
The runner tears down the isolated project and removes its temporary image tags.
This exercise permits a brief interruption. It does not reverse database migrations
or provide a production deployment mechanism.
