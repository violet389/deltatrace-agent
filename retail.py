"""Transform the public UCI dataset into an invoice ledger and independent line totals."""

import hashlib
import io
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile

import openpyxl

SHA = "f5385cbb54bbebf7196389109c6b0621faab0c304e3702548165e71c84aede8b"


def extract(path=Path("local/retail.zip")):
    if hashlib.sha256(path.read_bytes()).hexdigest() != SHA:
        raise ValueError("Unexpected UCI artifact")
    with ZipFile(path) as z:
        book = openpyxl.load_workbook(
            io.BytesIO(z.read("Online Retail.xlsx")), read_only=True, data_only=True
        )
    invoices = {}
    reference = defaultdict(int)
    counts = defaultdict(int)
    regional = {
        r: {"gross": defaultdict(int), "counts": defaultdict(int)}
        for r in ("英国", "海外")
    }
    num = 0
    for invoice, sku, _, qty, date, price, _, country in book.active.iter_rows(
        min_row=2, values_only=True
    ):
        num += 1
        if (
            not invoice
            or not str(invoice).isdigit()
            or not qty
            or qty <= 0
            or not price
            or price <= 0
        ):
            continue
        period = date.strftime("%Y-%m")
        if not "2011-01" <= period <= "2011-11":
            continue
        pence = int((Decimal(str(price)) * qty * 100).quantize(Decimal(1)))
        region = "英国" if country == "United Kingdom" else "海外"
        key = (period, str(invoice), region)
        if key not in invoices:
            invoices[key] = [set(), 0]
            counts[period] += 1
            regional[region]["counts"][period] += 1
        invoices[key][0].add(str(sku))
        invoices[key][1] += pence
        reference[period] += pence
        regional[region]["gross"][period] += pence
    orders = [
        (i, period, region, "多品订单" if len(products) > 1 else "单品订单", gross)
        for i, ((period, _, region), (products, gross)) in enumerate(
            invoices.items(), 1
        )
    ]
    book.close()
    result = {
        "lines": num,
        "orders": orders,
        "gross": reference,
        "counts": counts,
        "regional": regional,
    }
    Path("local/retail.json").write_text(
        json.dumps(result, ensure_ascii=False), encoding="utf8"
    )
    print(num, len(orders), sorted(reference))


if __name__ == "__main__":
    extract()
