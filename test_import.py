from pathlib import Path

import pytest

from agent import analyse
from importer import load

HERE = Path(__file__).parent / "example"


def test_csv():
    r = analyse("净销售额", load(HERE))
    assert r["total"]["delta"] == -2500 and r["detail"]["refund"] == 3000


@pytest.mark.parametrize("row", ["102,2,10", "103,5,1", "104,2,10000", "105,1,-1"])
def test_invalid_refund(tmp_path, row):
    for name in ("orders.csv", "refunds.csv"):
        (tmp_path / name).write_bytes((HERE / name).read_bytes())
    with (tmp_path / "refunds.csv").open("a", encoding="utf8") as f:
        f.write(row + "\n")
    with pytest.raises(ValueError):
        load(tmp_path)
