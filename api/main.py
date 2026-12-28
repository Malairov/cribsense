"""Cached, read-only HTTP view of the replenishment snapshot."""

import os
import re
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware

from core.constants import AS_OF_DATE
from core.orders import OrderPlan, load_inputs, recommend
from core.replenishment import ItemResult, PairResult, calculate_from_csv, read_rows

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
ITEM_ID_PATTERN = re.compile(r"I\d{3}\Z")
LIMIT_PATTERN = re.compile(r"[0-9]+\Z")
RISK_LEVELS = {"low", "medium", "high"}


@dataclass(frozen=True)
class Snapshot:
    items: list[ItemResult]
    pairs_by_item: dict[str, list[PairResult]]
    catalog: dict[str, dict[str, str]]
    categories: set[str]
    plan: OrderPlan


def load_snapshot() -> Snapshot:
    """Read the generated inputs and calculate both existing scenarios once."""
    pairs, items = calculate_from_csv(DATA_DIR)
    details, open_orders = load_inputs(DATA_DIR)
    catalog = {
        row["item_id"]: {"name": row["name"], "category": row["category"]}
        for row in read_rows(DATA_DIR / "items.csv")
    }
    pairs_by_item: dict[str, list[PairResult]] = {}
    for pair in pairs:
        pairs_by_item.setdefault(pair.item_id, []).append(pair)
    return Snapshot(
        items=items,
        pairs_by_item=pairs_by_item,
        catalog=catalog,
        categories={value["category"] for value in catalog.values()},
        plan=recommend(pairs, items, details, open_orders),
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.snapshot = load_snapshot()
    yield


app = FastAPI(title="CribSense demo API", lifespan=lifespan)
origins = [value.strip() for value in os.getenv("CORS_ORIGINS", "http://localhost:5500").split(",") if value.strip()]
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET"], allow_headers=["*"])


def snapshot_for(request: Request) -> Snapshot:
    return request.app.state.snapshot


def item_view(item: ItemResult, snapshot: Snapshot) -> dict:
    worst_machine = max(snapshot.pairs_by_item[item.item_id], key=lambda pair: pair.risk_score)
    return {
        **asdict(item),
        **snapshot.catalog[item.item_id],
        "worst_machine_days_of_cover": worst_machine.days_of_cover,
    }


def money(value: Decimal) -> str:
    return f"{value:.2f}"


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/api/summary")
def summary(request: Request) -> dict:
    snapshot = snapshot_for(request)
    counts = Counter(item.risk_level for item in snapshot.items)
    action_items = {line.item_id for line in snapshot.plan.order_lines}
    action_items.update(move.item_id for move in snapshot.plan.rebalance_lines)
    return {
        "as_of_date": AS_OF_DATE.isoformat(),
        "risk_counts": {level: counts[level] for level in ("low", "medium", "high")},
        "action_item_count": len(action_items),
        "order_line_count": len(snapshot.plan.order_lines),
        "total_order_cost": money(sum((line.line_cost for line in snapshot.plan.order_lines), Decimal(0))),
        "rebalance_move_count": len(snapshot.plan.rebalance_lines),
    }


@app.get("/api/risk")
def risk(
    request: Request,
    level: str | None = None,
    category: str | None = None,
    limit: str = Query(default="50"),
) -> dict:
    snapshot = snapshot_for(request)
    if level is not None and level not in RISK_LEVELS:
        raise HTTPException(status_code=400, detail="level must be low, medium, or high")
    if category is not None and category not in snapshot.categories:
        raise HTTPException(status_code=400, detail="category must match a known category")
    if not LIMIT_PATTERN.fullmatch(limit) or not 1 <= int(limit) <= 200:
        raise HTTPException(status_code=400, detail="limit must be an integer from 1 to 200")
    matches = [
        item for item in snapshot.items
        if (level is None or item.risk_level == level)
        and (category is None or snapshot.catalog[item.item_id]["category"] == category)
    ]
    matches.sort(key=lambda item: (-item.risk_score, item.item_id))
    return {"total": len(matches), "items": [item_view(item, snapshot) for item in matches[:int(limit)]]}


@app.get("/api/items/{item_id}")
def item_detail(item_id: str, request: Request) -> dict:
    if not ITEM_ID_PATTERN.fullmatch(item_id):
        raise HTTPException(status_code=400, detail="item_id must have the form I001")
    snapshot = snapshot_for(request)
    item = next((value for value in snapshot.items if value.item_id == item_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail="item not found")
    return {**item_view(item, snapshot), "machines": [asdict(pair) for pair in snapshot.pairs_by_item[item_id]]}


@app.get("/api/orders")
def orders(request: Request) -> dict:
    plan = snapshot_for(request).plan
    return {
        "suppliers": [
            {
                "supplier": total.supplier,
                "line_count": total.line_count,
                "total_cost": money(total.total_cost),
                "lines": [
                    {**asdict(line), "unit_cost": money(line.unit_cost), "line_cost": money(line.line_cost)}
                    for line in plan.order_lines if line.supplier == total.supplier
                ],
            }
            for total in plan.supplier_totals
        ]
    }


@app.get("/api/rebalance")
def rebalance(request: Request) -> dict:
    return {"moves": [asdict(line) for line in snapshot_for(request).plan.rebalance_lines]}
