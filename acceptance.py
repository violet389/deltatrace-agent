"""Pre-publication reconciliation against independently supplied business controls."""

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agent import analyse
from ledger import METRICS


class Control(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    question: str = Field(min_length=1, max_length=160)
    metric: Literal["net", "orders", "gross", "refund"]
    filters: dict[Literal["channel", "category"], str]
    before: int = Field(ge=0)
    after: int = Field(ge=0)


class Signoff(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tenant: str
    periods: list[str] = Field(min_length=2, max_length=2)
    controls: list[Control] = Field(min_length=4, max_length=50)


class Mismatch(ValueError):
    pass


def reconcile(tenant, data, filename):
    path = Path(filename)
    if path.stat().st_size > 64000:
        raise Mismatch("control file too large")
    spec = Signoff.model_validate(json.loads(path.read_text(encoding="utf8")))
    if spec.tenant != tenant or spec.periods != data.periods[-2:]:
        raise Mismatch("wrong tenant or month pair")
    if {r.metric for r in spec.controls if not r.filters} != set(METRICS):
        raise Mismatch("all four unfiltered metrics required")
    for index, item in enumerate(spec.controls, 1):
        report = analyse(item.question, data)
        if (
            report["status"] != "ok"
            or report["periods"] != spec.periods
            or report["metric"] != item.metric
            or report["initial"] != item.filters
            or report["total"]["before"] != item.before
            or report["total"]["after"] != item.after
        ):
            raise Mismatch(f"control {index} did not reconcile")
    return len(spec.controls)
