"""Decision checks for supplier orders and machine transfers."""

from collections import Counter
from dataclasses import asdict
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from core.constants import AS_OF_DATE
from core.orders import ItemDetails, OpenOrder, load_inputs, recommend, write_plan
from core.replenishment import ItemResult, PairResult, calculate_from_csv, calculate_metrics
from data_gen.generate import generate_dataset


def scenario(
    item_id: str,
    machines: list[tuple[str, int, list[int]]],
    supplier: str = "Supplier A",
    lot: int = 10,
) -> tuple[list[PairResult], ItemResult, ItemDetails]:
    pairs = [
        PairResult(**asdict(calculate_metrics(usage, stock, 10)), item_id=item_id, machine_id=machine_id)
        for machine_id, stock, usage in machines
    ]
    summed_history = [sum(machine[2][day] for machine in machines) for day in range(56)]
    item_metrics = calculate_metrics(summed_history, sum(machine[1] for machine in machines), 10)
    worst = max(pairs, key=lambda pair: pair.risk_score)
    item = ItemResult(
        **{
            **asdict(item_metrics),
            "risk_score": worst.risk_score,
            "risk_level": worst.risk_level,
        },
        item_id=item_id,
        total_usage=sum(summed_history),
        high_risk_machine_count=sum(pair.risk_level == "high" for pair in pairs),
    )
    details = ItemDetails(supplier, Decimal("2.50"), 10, lot)
    return pairs, item, details


def test_no_order_for_well_stocked_item() -> None:
    pairs, item, details = scenario("I001", [("M01", 100, [1] * 56)])
    plan = recommend(pairs, [item], {item.item_id: details}, [])
    assert plan.order_lines == []
    assert plan.rebalance_lines == []


def test_order_rounds_up_to_minimum_lot() -> None:
    pairs, item, details = scenario("I001", [("M01", 0, [1] * 56)])
    plan = recommend(pairs, [item], {item.item_id: details}, [])
    assert len(plan.order_lines) == 1
    assert plan.order_lines[0].qty == 30  # 10 lead-time units + 14 review units, rounded to 10


def test_open_orders_can_remove_supplier_order() -> None:
    usage = [0] * 49 + [8] * 7
    pairs, item, details = scenario("I001", [("M01", 20, usage)])
    assert recommend(pairs, [item], {item.item_id: details}, []).order_lines
    due = [OpenOrder("I001", 10, AS_OF_DATE + timedelta(days=5))]
    plan = recommend(pairs, [item], {item.item_id: details}, due)
    assert plan.order_lines == []
    late = [OpenOrder("I001", 10, AS_OF_DATE + timedelta(days=11))]
    assert recommend(pairs, [item], {item.item_id: details}, late).order_lines


def test_rebalance_instead_of_supplier_order() -> None:
    pairs, item, details = scenario(
        "I001", [("M07", 1, [2] * 56), ("M12", 100, [1] * 56)]
    )
    plan = recommend(pairs, [item], {item.item_id: details}, [])
    assert plan.order_lines == []
    assert len(plan.rebalance_lines) == 1
    transfer = plan.rebalance_lines[0]
    assert (transfer.from_machine, transfer.to_machine, transfer.qty) == ("M12", "M07", 47)
    assert transfer.reason.strip()


def test_fallback_order_when_no_machine_has_excess() -> None:
    pairs, item, details = scenario(
        "I001", [("M07", 1, [2] * 56), ("M12", 20, [1] * 56)]
    )
    due = [OpenOrder("I001", 100, AS_OF_DATE + timedelta(days=5))]
    plan = recommend(pairs, [item], {item.item_id: details}, due)
    assert plan.rebalance_lines == []
    assert len(plan.order_lines) == 1
    assert plan.order_lines[0].qty == details.min_order_qty
    assert "No other machine has spare stock to transfer" in plan.order_lines[0].reason


def test_rebalance_preserves_source_reorder_point() -> None:
    pairs, item, details = scenario(
        "I001", [("M07", 1, [2] * 56), ("M12", 27, [1] * 56)]
    )
    due = [OpenOrder("I001", 100, AS_OF_DATE + timedelta(days=5))]
    plan = recommend(pairs, [item], {item.item_id: details}, due)
    moved = sum(line.qty for line in plan.rebalance_lines if line.from_machine == "M12")
    source = next(pair for pair in pairs if pair.machine_id == "M12")
    assert moved == 3
    assert source.stock - moved >= source.reorder_point
    assert source.stock - moved >= source.reorder_point + 14 * source.average_daily_usage


def test_reasons_and_supplier_totals() -> None:
    first_pairs, first_item, first_details = scenario("I001", [("M01", 0, [1] * 56)])
    second_pairs, second_item, second_details = scenario("I002", [("M02", 0, [2] * 56)])
    plan = recommend(
        first_pairs + second_pairs,
        [first_item, second_item],
        {"I001": first_details, "I002": second_details},
        [],
    )
    assert all(line.reason.strip() for line in [*plan.order_lines, *plan.rebalance_lines])
    assert len(plan.supplier_totals) == 1
    assert plan.supplier_totals[0].total_cost == sum(line.line_cost for line in plan.order_lines)


def test_generated_plan_has_separate_rebalance_output(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    generate_dataset(data_dir)
    pairs, items = calculate_from_csv(data_dir)
    details, open_orders = load_inputs(data_dir)
    plan = recommend(pairs, items, details, open_orders)
    risk_counts = Counter(item.risk_level for item in items)
    assert 23 <= len(plan.order_lines) <= 37  # 15-25% of 150 items
    assert 8 <= risk_counts["high"] <= 15
    assert 15 <= risk_counts["medium"] <= 30
    assert 3 <= len(plan.rebalance_lines) <= 6
    assert 15 <= len({order.item_id for order in open_orders}) <= 22
    no_open_orders = recommend(pairs, items, details, [])
    ordered_now = {line.item_id for line in plan.order_lines}
    ordered_without_open_orders = {line.item_id for line in no_open_orders.order_lines}
    assert len(ordered_without_open_orders - ordered_now) >= 2
    assert all(line.reason.strip() for line in plan.rebalance_lines)
    output_dir = tmp_path / "output"
    write_plan(plan, output_dir)
    assert (output_dir / "supplier_orders.csv").is_file()
    assert (output_dir / "supplier_totals.csv").is_file()
    assert (output_dir / "rebalances.csv").is_file()
