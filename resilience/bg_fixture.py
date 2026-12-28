"""Lab-only response identity and file-controlled fault. No HTTP control route."""
import os
from pathlib import Path
from flask import request
from app import app

COLOR = os.environ["LAB_COLOR"]


@app.before_request
def simulate_dependency_failure():
    if COLOR == "green" and request.path == "/ready" and Path("/tmp/bg-fault").exists():
        return {"status": "green-drill"}, 503


@app.after_request
def identify_backend(response):
    response.headers["X-RelayDesk-Color"] = COLOR
    return response
