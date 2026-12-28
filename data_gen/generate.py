"""Create a compact, reproducible synthetic vending dataset."""

import csv
import math
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import numpy as np

from core.constants import AS_OF_DATE
from core.orders import REVIEW_DAYS
from core.replenishment import calculate_metrics

SEED = 42
ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
DAY_COUNT = 365
ITEMS_PER_MACHINE = 36
DEMO_SCENARIOS = {
    "high_risk_items": 12,
    "rebalance_items": 4,
    "medium_risk_items": 22,
    "open_order_clears": 3,
    "open_order_items": 18,
}

PairHistories = dict[int, list[tuple[str, list[int]]]]


@dataclass(frozen=True)
class ScenarioSelection:
    high_risk: frozenset[int]
    rebalance: frozenset[int]
    medium_risk: frozenset[int]
    open_order_clears: frozenset[int]
    routine_open_orders: frozenset[int]


def item_names() -> list[tuple[str, str]]:
    """Return 150 generic item names and categories."""
    names: list[tuple[str, str]] = []
    names.extend((f"Drill {size} mm HSS", "Drills") for size in range(1, 31))
    names.extend((f"End Mill {size} mm Carbide", "End mills") for size in range(1, 31))
    names.extend(
        (f"Insert {shape} {code}", "Inserts")
        for shape in ("CNMG", "WNMG", "TNMG", "DNMG", "VNMG")
        for code in ("120404", "120408", "120412", "160404", "160408", "160412")
    )
    names.extend(
        (f"Abrasive Disc {diameter} mm P{grit}", "Abrasives")
        for diameter in (100, 115, 125, 150, 180)
        for grit in (40, 60, 80, 120, 180, 240)
    )
    names.extend(
        (f"Coolant Filter {diameter} mm {microns} micron", "Filters")
        for diameter in (25, 40, 50, 63, 75, 100)
        for microns in (5, 10, 20, 50, 100)
    )
    return names


def write_csv(path: Path, header: list[str], rows: list[tuple[object, ...]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)


def stocked_items(machine_index: int, rng: np.random.Generator) -> list[int]:
    required = {index for index in range(150) if index % 20 == machine_index}
    available = [index for index in range(150) if index not in required]
    extra = rng.choice(available, size=ITEMS_PER_MACHINE - len(required), replace=False)
    return sorted(required | {int(index) for index in extra})


def usage_for_pair(
    item_index: int, machine_index: int, dates: list,
    rng: np.random.Generator,
) -> np.ndarray:
    base_rate = (0.18 + (item_index % 11) * 0.085) * (0.8 + (machine_index % 5) * 0.1)
    if item_index % 5 == 0:  # slow movers
        base_rate *= 0.17
    rates = np.full(DAY_COUNT, base_rate)
    rates *= np.array([0.32 if day.weekday() >= 5 else 1.0 for day in dates])
    if item_index % 13 == 0:  # seasonal items
        rates *= np.array([1.8 if day.month in (5, 6, 7, 8) else 0.65 for day in dates])
    qty = rng.poisson(rates)
    if item_index % 17 == 0:  # occasional bulk withdrawals
        spikes = rng.random(DAY_COUNT) < 0.015
        qty += spikes * rng.integers(4, 11, size=DAY_COUNT)
    return qty


def pooled_history(pairs: list[tuple[str, list[int]]]) -> list[int]:
    return [sum(history[day] for _, history in pairs) for day in range(56)]


def review_target(history: list[int], lead_time_days: int) -> int:
    metrics = calculate_metrics(history, 0, lead_time_days)
    return math.ceil(metrics.reorder_point + REVIEW_DAYS * metrics.average_daily_usage)


def minimum_non_high_stock(history: list[int], lead_time_days: int) -> int:
    """Find the smallest whole-unit stock with risk below the high threshold."""
    upper = max(1, review_target(history, lead_time_days))
    while calculate_metrics(history, upper, lead_time_days).risk_level == "high":
        upper *= 2
    lower = 0
    while lower < upper:
        midpoint = (lower + upper) // 2
        if calculate_metrics(history, midpoint, lead_time_days).risk_level == "high":
            lower = midpoint + 1
        else:
            upper = midpoint
    return lower


def select_scenarios(histories: PairHistories, lead_times: list[int]) -> ScenarioSelection:
    """Choose item cohorts from demand-derived eligible pools with seed 42."""
    scenario_rng = np.random.default_rng(SEED)

    def choose(candidates: list[int], count: int) -> frozenset[int]:
        if len(candidates) < count:
            raise ValueError(f"Only {len(candidates)} eligible items for {count} demo scenarios")
        return frozenset(int(value) for value in scenario_rng.choice(sorted(candidates), size=count, replace=False))

    minimum_stock: dict[int, dict[str, int]] = {}
    high_candidates: list[int] = []
    medium_candidates: list[int] = []
    for index, pairs in sorted(histories.items()):
        lead_time = lead_times[index]
        minimum_stock[index] = {
            machine_id: minimum_non_high_stock(history, lead_time)
            for machine_id, history in pairs
        }
        pooled = calculate_metrics(pooled_history(pairs), sum(minimum_stock[index].values()), lead_time)
        has_medium = any(
            calculate_metrics(history, minimum_stock[index][machine_id], lead_time).risk_level == "medium"
            for machine_id, history in pairs
        )
        if has_medium and pooled.stock <= pooled.reorder_point:
            medium_candidates.append(index)
        high_pairs = [
            (machine_id, history) for machine_id, history in pairs
            if calculate_metrics(history, 0, lead_time).risk_level == "high"
        ]
        if len(pairs) >= 2 and high_pairs and pooled.stock <= pooled.reorder_point:
            high_candidates.append(index)

    high_risk = choose(high_candidates, DEMO_SCENARIOS["high_risk_items"])
    rebalance = choose(sorted(high_risk), DEMO_SCENARIOS["rebalance_items"])
    medium_risk = choose(
        [index for index in medium_candidates if index not in high_risk],
        DEMO_SCENARIOS["medium_risk_items"],
    )
    open_order_clears = choose(sorted(medium_risk), DEMO_SCENARIOS["open_order_clears"])
    routine_open_orders = choose(
        [index for index in histories if index not in high_risk and index not in medium_risk],
        DEMO_SCENARIOS["open_order_items"] - DEMO_SCENARIOS["open_order_clears"],
    )
    return ScenarioSelection(high_risk, rebalance, medium_risk, open_order_clears, routine_open_orders)


def calibrated_stock(
    histories: PairHistories,
    lead_times: list[int],
    baseline_stock: dict[tuple[int, str], int],
    scenarios: ScenarioSelection,
) -> dict[tuple[int, str], int]:
    """Set healthy, medium, supplier-shortage, and rebalance stock patterns."""
    weak_pairs = {
        index: max(
            histories[index],
            key=lambda pair: calculate_metrics(pair[1], 0, lead_times[index]).risk_score,
        )
        for index in sorted(scenarios.high_risk)
    }
    positive_options = {
        index: [
            qty for qty in (1, 2, 3)
            if calculate_metrics(history, qty, lead_times[index]).risk_level == "high"
        ]
        for index, (_, history) in weak_pairs.items()
    }
    eligible = sorted(index for index, options in positive_options.items() if options)
    positive_count = len(scenarios.high_risk) // 2
    if len(eligible) < positive_count:
        raise ValueError("Not enough high-risk weak machines can hold positive stock")
    weak_stock_rng = np.random.default_rng(SEED)
    positive_items = {
        int(index) for index in weak_stock_rng.choice(eligible, size=positive_count, replace=False)
    }
    weak_stock = {
        index: int(weak_stock_rng.choice(positive_options[index])) if index in positive_items else 0
        for index in sorted(scenarios.high_risk)
    }

    result: dict[tuple[int, str], int] = {}
    for index, pairs in sorted(histories.items()):
        lead_time = lead_times[index]
        if index in scenarios.medium_risk or index in scenarios.high_risk:
            # Medium items sit just outside high risk, creating a pooled reorder need.
            stock = {
                machine_id: minimum_non_high_stock(history, lead_time)
                for machine_id, history in pairs
            }
        else:
            # Healthy items cover lead time and a complete 14-day review cycle.
            stock = {
                machine_id: max(baseline_stock[(index, machine_id)], review_target(history, lead_time))
                for machine_id, history in pairs
            }

        if index in scenarios.high_risk:
            weak_machine, weak_history = weak_pairs[index]
            stock[weak_machine] = weak_stock[index]
            if index in scenarios.rebalance:
                # Other machines are kept at target; one donor holds the needed excess.
                stock = {machine_id: review_target(history, lead_time) for machine_id, history in pairs}
                stock[weak_machine] = weak_stock[index]
                donor_machine, donor_history = max(
                    (pair for pair in pairs if pair[0] != weak_machine),
                    key=lambda pair: calculate_metrics(pair[1], 0, lead_time).average_daily_usage,
                )
                weak_target = review_target(weak_history, lead_time)
                donor_target = review_target(donor_history, lead_time)
                pooled = calculate_metrics(pooled_history(pairs), 0, lead_time)
                order_up_to = pooled.reorder_point + REVIEW_DAYS * pooled.average_daily_usage
                other_stock = sum(qty for machine_id, qty in stock.items() if machine_id != donor_machine)
                stock[donor_machine] = max(
                    math.ceil(donor_target + weak_target),
                    math.floor(order_up_to - other_stock) + 1,
                )
        result.update({(index, machine_id): qty for machine_id, qty in stock.items()})
    return result


def open_order_rows(
    histories: PairHistories,
    lead_times: list[int],
    items: list[tuple[object, ...]],
    stock: dict[tuple[int, str], int],
    scenarios: ScenarioSelection,
) -> list[tuple[object, ...]]:
    """Put three seeded medium-risk items over reorder; add routine open orders."""
    orders_rng = np.random.default_rng(SEED)
    rows: list[tuple[object, ...]] = []
    selected = scenarios.open_order_clears | scenarios.routine_open_orders
    for index in sorted(selected):
        lead_time = lead_times[index]
        lot = int(items[index][6])
        if index in scenarios.open_order_clears:
            on_hand = sum(stock[(index, machine_id)] for machine_id, _ in histories[index])
            pooled = calculate_metrics(pooled_history(histories[index]), on_hand, lead_time)
            qty = math.ceil((math.floor(pooled.reorder_point - on_hand) + 1) / lot) * lot
            arrival_days = max(1, lead_time // 2)
        else:
            qty = lot * int(orders_rng.integers(1, 3))
            arrival_days = int(orders_rng.integers(1, lead_time + 8))
        arrival = AS_OF_DATE + timedelta(days=arrival_days)
        rows.append((f"I{index + 1:03d}", qty, arrival.isoformat()))
    return rows


def generate_dataset(output_dir: Path = DATA_DIR) -> None:
    """Overwrite the five CSVs with identical bytes on every run."""
    output_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(SEED)
    dates = [AS_OF_DATE - timedelta(days=DAY_COUNT - 1 - index) for index in range(DAY_COUNT)]

    items: list[tuple[object, ...]] = []
    lead_times: list[int] = []
    for index, (name, category) in enumerate(item_names()):
        lead_time = int(rng.integers(5, 22))
        lead_times.append(lead_time)
        items.append((
            f"I{index + 1:03d}", name, category,
            f"{float(rng.uniform(2, 95)):.2f}",
            f"Supplier {chr(65 + index % 8)}", lead_time,
            int(rng.choice([5, 10, 20, 25, 50])),
        ))
    write_csv(
        output_dir / "items.csv",
        ["item_id", "name", "category", "unit_cost", "supplier", "lead_time_days", "min_order_qty"],
        items,
    )

    machines = [(f"M{index + 1:02d}", f"B{index // 4 + 1:02d}") for index in range(20)]
    write_csv(output_dir / "machines.csv", ["machine_id", "building_id"], machines)

    histories: PairHistories = {}
    baseline_stock: dict[tuple[int, str], int] = {}
    pair_order: list[tuple[int, str]] = []
    with (output_dir / "usage_daily.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["date", "machine_id", "item_id", "qty"])
        for machine_index, (machine_id, _) in enumerate(machines):
            for item_index in stocked_items(machine_index, rng):
                item_id = f"I{item_index + 1:03d}"
                qty = usage_for_pair(item_index, machine_index, dates, rng)
                recent_rate = float(np.mean(qty[-56:]))
                baseline_stock[(item_index, machine_id)] = max(
                    0, round(recent_rate * lead_times[item_index] * float(rng.uniform(0.25, 2.2)))
                )
                histories.setdefault(item_index, []).append((machine_id, [int(value) for value in qty[-56:]]))
                pair_order.append((item_index, machine_id))
                writer.writerows((day.isoformat(), machine_id, item_id, int(value)) for day, value in zip(dates, qty))
    scenarios = select_scenarios(histories, lead_times)
    stock = calibrated_stock(histories, lead_times, baseline_stock, scenarios)
    stock_rows = [
        (machine_id, f"I{index + 1:03d}", stock[(index, machine_id)])
        for index, machine_id in pair_order
    ]
    write_csv(output_dir / "stock.csv", ["machine_id", "item_id", "stock_qty"], stock_rows)

    write_csv(
        output_dir / "open_orders.csv",
        ["item_id", "qty", "expected_arrival_date"],
        open_order_rows(histories, lead_times, items, stock, scenarios),
    )


if __name__ == "__main__":
    generate_dataset()
