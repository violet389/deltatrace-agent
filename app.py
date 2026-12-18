"""Run with python app.py. Web requests never trigger cloud calls."""

import argparse
import json
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from agent import analyse
from importer import load
from planner import configured_model

app = FastAPI(title="DeltaTrace", version="1.0")
HERE = Path(__file__).parent
QUESTIONS = [
    "净销售额为什么下降？",
    "按品类拆解退款金额",
    "直播间订单量怎么变化？",
    "耳机支付金额按渠道分析",
    "直播间耳机净销售额",
    "销售额怎么样？",
]


class Ask(BaseModel):
    question: str = Field(min_length=1, max_length=160)


@app.post("/analyse")
def ask(req: Ask):
    return analyse(req.question)


def render(bundle=None):
    template = (HERE / "index.html").read_text(encoding="utf-8")
    payload = json.dumps([QUESTIONS, bundle], ensure_ascii=False).replace(
        "<", "\\u003c"
    )
    return template.replace("/*DEMO_DATA*/", payload)


@app.get("/", response_class=HTMLResponse)
def home():
    return render()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--ask")
    group.add_argument("--export", action="store_true")
    parser.add_argument(
        "--model",
        action="store_true",
        help="Opt in to sending the question to DELTA_ENDPOINT once",
    )
    parser.add_argument(
        "--data", help="Local directory containing orders.csv and refunds.csv"
    )
    opt = parser.parse_args()
    if opt.data and not opt.ask:
        parser.error("--data requires --ask")
    if opt.model and not opt.ask:
        parser.error("--model requires --ask")
    if opt.ask:
        print(
            json.dumps(
                analyse(
                    opt.ask,
                    data=load(opt.data) if opt.data else None,
                    remote=configured_model if opt.model else None,
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
    elif opt.export:
        reports = {q: analyse(q) for q in QUESTIONS}
        (HERE / "demo.html").write_text(render(reports), encoding="utf-8")
    else:
        uvicorn.run(app, host="127.0.0.1", port=8717)
