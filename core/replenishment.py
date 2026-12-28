"""Shortage risk calculations for stocked item-machine pairs and item totals."""

import csv
import math
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path
from statistics import NormalDist, fmean, pstdev
from typing import Sequence

from core.constants import AS_OF_DATE

HISTORY_DAYS = 56
RISK_HORIZON_DAYS = 30
SERVICE_LEVEL = 0.95
LOW_RISK_MAX = 20.0
MEDIUM_RISK_MAX = 60.0


def count_phrase(value: int, unit: str) -> str:
    """Spell a whole-number quantity with the right singular or plural noun."""
    return f"{value} {unit if value == 1 else unit + 's'}"


@dataclass(frozen=True)
class Metrics:
    stock: int
    average_daily_usage: float
    safety_stock: float
    reorder_point: float
    days_of_cover: float | None
    risk_score: float
    risk_level: str
    below_reorder_point: bool
    history_days: int
    reason: str


@dataclass(frozen=True)
class PairResult(Metrics):
    item_id: str
    machine_id: str


@dataclass(frozen=True)
class ItemResult(Metrics):
    item_id: str
    total_usage: int
    high_risk_machine_count: int


def shortage_probability(stock: int, mean_daily: float, std_daily: float, days: int) -> float:
    """P(demand exceeds stock) with independent normal daily demand."""
    mean_demand = mean_daily * days
    std_demand = std_daily * math.sqrt(days)
    if std_demand == 0:
        return float(mean_demand > stock)
    return 1.0 - NormalDist(mu=mean_demand, sigma=std_demand).cdf(stock)


def safety_z_score() -> float:
    """Return the exact normal quantile for the configured service level."""
    if not 0 < SERVICE_LEVEL < 1:
        raise ValueError("SERVICE_LEVEL must be between zero and one")
    return NormalDist().inv_cdf(SERVICE_LEVEL)


def calculate_metrics(daily_usage: Sequence[int | float], stock: int, lead_time_days: int) -> Metrics:
    """Analyze the available history, capped at its most recent eight weeks."""
    if stock < 0 or lead_time_days < 1 or any(qty < 0 for qty in daily_usage):
        raise ValueError("Stock and usage must be nonnegative; lead time must be positive")
    history = daily_usage[-HISTORY_DAYS:]
    history_days = len(history)
    mean_daily = fmean(history) if history else 0.0
    std_daily = pstdev(history) if history_days > 1 else 0.0
    safety_stock = safety_z_score() * std_daily * math.sqrt(lead_time_days)
    reorder_point = mean_daily * lead_time_days + safety_stock
    days_of_cover = stock / mean_daily if mean_daily > 0 else None
    horizon = min(lead_time_days, RISK_HORIZON_DAYS)
    risk_score = round(100 * shortage_probability(stock, mean_daily, std_daily, horizon), 1)
    if risk_score < LOW_RISK_MAX:
        risk_level = "low"
    elif risk_score < MEDIUM_RISK_MAX:
        risk_level = "medium"
    else:
        risk_level = "high"

    delivery_time = count_phrase(lead_time_days, "day")
    if stock == 0:
        reason = f"Out of stock. Delivery takes {delivery_time}."
    elif mean_daily == 0:
        reason = f"No usage was recorded over the last {count_phrase(history_days, 'day')}. Delivery takes {delivery_time}."
    else:
        reason = (
            f"Current stock may last {days_of_cover:.1f} days. Delivery takes {delivery_time}. "
            f"Estimated chance of running out before delivery: {math.floor(risk_score + 0.5)}%."
        )
    if stock < reorder_point:
        reason += f" Stock is below the restock threshold of {count_phrase(math.ceil(reorder_point), 'unit')}."
    if history_days < HISTORY_DAYS:
        reason += f" This estimate uses only {count_phrase(history_days, 'day')} of usage history."
    return Metrics(
        stock=stock,
        average_daily_usage=mean_daily,
        safety_stock=safety_stock,
        reorder_point=reorder_point,
        days_of_cover=days_of_cover,
        risk_score=risk_score,
        risk_level=risk_level,
        below_reorder_point=stock < reorder_point,
        history_days=history_days,
        reason=reason,
    )


def read_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def calculate_from_csv(data_dir: Path, as_of_date: date = AS_OF_DATE) -> tuple[list[PairResult], list[ItemResult]]:
    """Return pair decisions and supplier-facing item totals from the generated CSVs."""
    lead_times = {
        row["item_id"]: int(row["lead_time_days"])
        for row in read_rows(data_dir / "items.csv")
    }
    stock_by_pair = {
        (row["item_id"], row["machine_id"]): int(row["stock_qty"])
        for row in read_rows(data_dir / "stock.csv")
    }
    cutoff = as_of_date - timedelta(days=HISTORY_DAYS - 1)
    recent_by_pair = {pair: [0] * HISTORY_DAYS for pair in stock_by_pair}
    first_by_pair: dict[tuple[str, str], date] = {}
    total_by_item: dict[str, int] = {}

    with (data_dir / "usage_daily.csv").open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            day = date.fromisoformat(row["date"])
            if day > as_of_date:
                continue
            pair = (row["item_id"], row["machine_id"])
            if pair not in stock_by_pair:
                raise ValueError(f"Usage has no stock record: {pair}")
            qty = int(row["qty"])
            if qty < 0:
                raise ValueError("Usage must be nonnegative")
            first_by_pair[pair] = min(day, first_by_pair.get(pair, day))
            total_by_item[pair[0]] = total_by_item.get(pair[0], 0) + qty
            if day >= cutoff:
                recent_by_pair[pair][(day - cutoff).days] += qty

    pair_results: list[PairResult] = []
    pairs_by_item: dict[str, list[PairResult]] = {}
    recent_by_item: dict[str, list[int]] = {}
    first_by_item: dict[str, date] = {}
    stock_by_item: dict[str, int] = {}
    for (item_id, machine_id), stock in sorted(stock_by_pair.items()):
        first = first_by_pair.get((item_id, machine_id))
        history_days = min(HISTORY_DAYS, (as_of_date - first).days + 1) if first else 0
        recent = recent_by_pair[(item_id, machine_id)]
        metrics = calculate_metrics(recent[-history_days:] if history_days else [], stock, lead_times[item_id])
        fields = asdict(metrics)
        if stock == 0:
            fields["reason"] = fields["reason"].replace("Out of stock.", f"Machine {machine_id} is out of stock.", 1)
        pair_result = PairResult(**fields, item_id=item_id, machine_id=machine_id)
        pair_results.append(pair_result)
        pairs_by_item.setdefault(item_id, []).append(pair_result)
        stock_by_item[item_id] = stock_by_item.get(item_id, 0) + stock
        item_recent = recent_by_item.setdefault(item_id, [0] * HISTORY_DAYS)
        for index, qty in enumerate(recent):
            item_recent[index] += qty
        if first:
            first_by_item[item_id] = min(first, first_by_item.get(item_id, first))

    item_results: list[ItemResult] = []
    for item_id, stock in sorted(stock_by_item.items()):
        first = first_by_item.get(item_id)
        history_days = min(HISTORY_DAYS, (as_of_date - first).days + 1) if first else 0
        recent = recent_by_item[item_id]
        metrics = calculate_metrics(recent[-history_days:] if history_days else [], stock, lead_times[item_id])
        item_pairs = pairs_by_item[item_id]
        worst_pair = max(item_pairs, key=lambda pair: pair.risk_score)
        high_count = sum(pair.risk_level == "high" for pair in item_pairs)
        fields = asdict(metrics)
        fields["risk_score"] = worst_pair.risk_score
        fields["risk_level"] = worst_pair.risk_level
        delivery_time = count_phrase(lead_times[item_id], "day")
        high_risk_machines = f"{high_count} {'machine is' if high_count == 1 else 'machines are'} at high risk."
        machine_status = (
            f"Machine {worst_pair.machine_id} is out of stock. Next delivery takes {delivery_time}."
            if worst_pair.stock == 0 else
            f"Machine {worst_pair.machine_id} has a {math.floor(worst_pair.risk_score + 0.5)}% chance of running out "
            f"before the next delivery (lead time {delivery_time})."
        )
        fields["reason"] = (
            f"{machine_status} "
            f"Total stock across machines: {count_phrase(stock, 'unit')}. "
            f"Restock threshold across machines: {count_phrase(math.ceil(metrics.reorder_point), 'unit')}. "
            f"{high_risk_machines}"
        )
        item_results.append(ItemResult(
            **fields,
            item_id=item_id,
            total_usage=total_by_item.get(item_id, 0),
            high_risk_machine_count=high_count,
        ))
    return pair_results, item_results


if __name__ == "__main__":
    pairs, items = calculate_from_csv(Path(__file__).resolve().parents[1] / "data")
    print(f"Calculated {len(pairs)} item-machine results and {len(items)} item rollups")
