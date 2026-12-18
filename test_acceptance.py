import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from acceptance import Mismatch, reconcile
from importer import load
from storage import Store


def test_control_set():
    assert reconcile("sample", load("example"), "example/controls.json") == 5


@pytest.mark.parametrize("field", ["tenant", "periods", "metric", "filters", "amount"])
def test_mismatch(tmp_path, field):
    spec = json.loads(Path("example/controls.json").read_text(encoding="utf8"))
    if field == "tenant":
        spec["tenant"] = "other"
    elif field == "periods":
        spec["periods"].reverse()
    elif field == "metric":
        spec["controls"].pop(0)
    elif field == "filters":
        spec["controls"][-1]["filters"] = {"channel": "平台店"}
    else:
        spec["controls"][1]["before"] += 1
    path = tmp_path / "control.json"
    path.write_text(json.dumps(spec))
    with pytest.raises(Mismatch):
        reconcile("sample", load("example"), path)


def test_denied_publication_preserves_data(tmp_path):
    url = "sqlite:///" + (tmp_path / "app.db").as_posix()
    env = {
        **os.environ,
        "DELTA_DB": url,
        "DELTA_MODE": "private",
        "DELTA_USERS": json.dumps(
            {"z" * 32: {"role": "viewer", "tenant": "sample", "user": "x"}}
        ),
    }
    publish = [
        sys.executable,
        "app.py",
        "--publish-tenant",
        "sample",
        "--data",
        "example",
        "--checks",
    ]
    ok = subprocess.run(
        [*publish, "example/controls.json"],
        env=env,
        capture_output=True,
        timeout=30,
        check=True,
    )
    rev = ok.stdout.decode().split()[-1]
    candidate = tmp_path / "bad.json"
    spec = json.loads(Path("example/controls.json").read_text(encoding="utf8"))
    spec["controls"][1]["after"] -= 1
    candidate.write_text(json.dumps(spec))
    result = subprocess.run(
        [*publish, str(candidate)],
        env=env,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 2 and b"control 2 did not reconcile" in result.stderr
    store = Store(url)
    assert store.snapshot("sample")[1] == rev
    store.db.dispose()
