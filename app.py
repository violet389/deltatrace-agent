"""Run with python app.py. External models are opt-in."""

import argparse
import json
import os
from pathlib import Path

import uvicorn
from fastapi.responses import HTMLResponse

from agent import analyse
from importer import load
from planner import configured_model
from reasoner import DeepSeek
from service import create

app = create()
HERE = Path(__file__).parent
QUESTIONS = [
    "净销售额为什么下降？",
    "按品类拆解退款金额",
    "直播间订单量怎么变化？",
    "耳机支付金额按渠道分析",
    "直播间耳机净销售额",
    "销售额怎么样？",
    "哪个渠道净销售额增长最多？",
    "哪个渠道净销售额下降最大？",
    "11月净销售额比10月下降了多少？",
]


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
    parser.add_argument(
        "--deepseek",
        action="store_true",
        help="Explicit consent to send public questions to DeepSeek",
    )
    parser.add_argument(
        "--council",
        action="store_true",
        help="Two loopback model servers, synthetic CLI only",
    )
    group.add_argument("--publish-tenant")
    group.add_argument("--rollback-tenant")
    parser.add_argument("--expected", help="guard the update with the current revision")
    parser.add_argument("--warehouse", help="JSON contract for DELTA_SOURCE_URL")
    parser.add_argument("--checks", help="independent control totals for publication")
    opt = parser.parse_args()
    council = None
    if opt.council:
        if (
            not opt.ask
            or opt.data
            or opt.model
            or opt.deepseek
            or os.getenv("DELTA_MODE") == "private"
        ):
            parser.error("--council only supports synthetic questions")
        from council import Council

        try:
            council = Council.configured()
        except (KeyError, ValueError):
            parser.error("configure distinct local planner and critic endpoints")
    if opt.publish_tenant or opt.rollback_tenant:
        if os.getenv("DELTA_MODE") != "private" or opt.deepseek or opt.model:
            parser.error("requires private mode without models")
        from acceptance import Mismatch, reconcile
        from storage import Conflict
        from warehouse import load_contract

        try:
            if opt.rollback_tenant:
                if opt.data or opt.warehouse or opt.checks or not opt.expected:
                    parser.error("rollback requires --expected and no data")
                rev = app.state.store.rollback(opt.rollback_tenant, opt.expected)
            else:
                if bool(opt.warehouse) == bool(opt.data):
                    parser.error("publish requires --data or --warehouse")
                ledger = (
                    load_contract(opt.warehouse) if opt.warehouse else load(opt.data)
                )
                if len(ledger.periods) < 2:
                    parser.error("need two periods")
                if not opt.checks:
                    parser.error("publication requires --checks")
                n = reconcile(opt.publish_tenant, ledger, opt.checks)
                print("matched controls", n)
                rev = app.state.store.publish(opt.publish_tenant, ledger, opt.expected)
        except Mismatch as exc:
            parser.error(str(exc))
        except Conflict:
            parser.error("version conflict or missing previous snapshot")
        except Exception:  # noqa: BLE001 - avoid logging source details or credentials
            parser.error("snapshot not published; check source, contract and storage")
        print("revision", rev)
        raise SystemExit(0)
    if opt.warehouse or opt.expected or opt.checks:
        parser.error("snapshot options require publication or rollback")
    if opt.deepseek and (
        not opt.ask
        or opt.model
        or opt.data
        or os.getenv("DELTA_MODE") == "private"
        or not os.getenv("DEEPSEEK_API_KEY")
    ):
        parser.error("--deepseek requires a demo question and DEEPSEEK_API_KEY")
    if opt.data and not opt.ask:
        parser.error("--data requires --ask")
    if opt.model and (not opt.ask or opt.data or os.getenv("DELTA_MODE") == "private"):
        parser.error("--model only supports demo questions")
    if opt.ask:
        print(
            json.dumps(
                analyse(
                    opt.ask,
                    data=load(opt.data) if opt.data else None,
                    remote=DeepSeek(os.environ["DEEPSEEK_API_KEY"])
                    if opt.deepseek
                    else configured_model
                    if opt.model
                    else council,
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
