"""Supplier order and machine rebalance recommendations."""

import csv
import math
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from core.constants import AS_OF_DATE
from core.replenishment import ItemResult, PairResult, calculate_from_csv, count_phrase, read_rows

REVIEW_DAYS = 14
ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = ROOT / "output"


@dataclass(frozen=True)
class ItemDetails:
    supplier: str
    unit_cost: Decimal
    lead_time_days: int
    min_order_qty: int


@dataclass(frozen=True)
class OpenOrder:
    item_id: str
    qty: int
    expected_arrival_date: date


@dataclass(frozen=True)
class OrderLine:
    supplier: str
    item_id: str
    qty: int
    unit_cost: Decimal
    line_cost: Decimal
    inventory_position: int
    on_order_due: int
    reorder_point: float
    reason: str


@dataclass(frozen=True)
class SupplierTotal:
    supplier: str
    line_count: int
    total_cost: Decimal


@dataclass(frozen=True)
class RebalanceLine:
    item_id: str
    from_machine: str
    to_machine: str
    qty: int
    reason: str


@dataclass(frozen=True)
class OrderPlan:
    order_lines: list[OrderLine]
    supplier_totals: list[SupplierTotal]
    rebalance_lines: list[RebalanceLine]


def round_to_lot(qty: float, min_order_qty: int) -> int:
    """Round a positive requirement up to a whole supplier lot."""
    if min_order_qty < 1:
        raise ValueError("Minimum order quantity must be positive")
    return max(0, math.ceil(qty / min_order_qty)) * min_order_qty


def arriving_within_lead_time(
    item_id: str,
    lead_time_days: int,
    open_orders: list[OpenOrder],
    as_of_date: date,
) -> int:
    last_day = as_of_date + timedelta(days=lead_time_days)
    return sum(
        order.qty for order in open_orders
        if order.item_id == item_id and as_of_date <= order.expected_arrival_date <= last_day
    )


def rebalance_item(item: ItemResult, pairs: list[PairResult]) -> tuple[list[RebalanceLine], int]:
    """Move only stock above a source machine's review-period target."""
    donors = {
        pair.machine_id: math.floor(pair.stock - pair.reorder_point - REVIEW_DAYS * pair.average_daily_usage)
        for pair in pairs
        if pair.risk_level != "high"
    }
    donors = {machine_id: qty for machine_id, qty in donors.items() if qty > 0}
    destinations = sorted(
        (pair for pair in pairs if pair.risk_level == "high"),
        key=lambda pair: (-pair.risk_score, pair.machine_id),
    )
    lines: list[RebalanceLine] = []
    unmet = 0
    for destination in destinations:
        target = destination.reorder_point + REVIEW_DAYS * destination.average_daily_usage
        needed = max(1, math.ceil(target - destination.stock))
        for machine_id in sorted(donors, key=lambda key: (-donors[key], key)):
            available = donors[machine_id]
            if available <= 0 or needed <= 0:
                continue
            moved = min(available, needed)
            donors[machine_id] -= moved
            needed -= moved
            lines.append(RebalanceLine(
                item_id=item.item_id,
                from_machine=machine_id,
                to_machine=destination.machine_id,
                qty=moved,
                reason=(
                    f"Move {count_phrase(moved, 'unit')} from machine {machine_id} to machine {destination.machine_id}. "
                    f"Machine {destination.machine_id} is at high risk; machine {machine_id} has "
                    f"{count_phrase(available, 'unit')} available to transfer while keeping its target stock."
                ),
            ))
        unmet += needed
    return lines, unmet


def make_order_line(
    item: ItemResult,
    details: ItemDetails,
    qty: int,
    inventory_position: int,
    on_order_due: int,
    extra_reason: str = "",
) -> OrderLine:
    relation = "at or below" if inventory_position <= item.reorder_point else "above"
    machine_count = f"{item.high_risk_machine_count} {'machine is' if item.high_risk_machine_count == 1 else 'machines are'}"
    due_count = f"{count_phrase(on_order_due, 'unit')} {'is' if on_order_due == 1 else 'are'}"
    reason = (
        f"Stock plus orders due soon: {count_phrase(inventory_position, 'unit')}, {relation} the restock threshold "
        f"of {count_phrase(math.ceil(item.reorder_point), 'unit')}. {machine_count} at high risk. "
        f"{due_count} due from existing orders."
    )
    if extra_reason:
        reason += f" {extra_reason}"
    return OrderLine(
        supplier=details.supplier,
        item_id=item.item_id,
        qty=qty,
        unit_cost=details.unit_cost,
        line_cost=qty * details.unit_cost,
        inventory_position=inventory_position,
        on_order_due=on_order_due,
        reorder_point=item.reorder_point,
        reason=reason,
    )


def recommend(
    pairs: list[PairResult],
    items: list[ItemResult],
    details_by_item: dict[str, ItemDetails],
    open_orders: list[OpenOrder],
    as_of_date: date = AS_OF_DATE,
) -> OrderPlan:
    """Build supplier orders and local transfers from one as-of snapshot."""
    pairs_by_item: dict[str, list[PairResult]] = {}
    for pair in pairs:
        pairs_by_item.setdefault(pair.item_id, []).append(pair)

    lines: list[OrderLine] = []
    rebalances: list[RebalanceLine] = []
    for item in sorted(items, key=lambda value: value.item_id):
        details = details_by_item[item.item_id]
        due = arriving_within_lead_time(item.item_id, details.lead_time_days, open_orders, as_of_date)
        position = item.stock + due
        if position > item.reorder_point and item.high_risk_machine_count == 0:
            continue
        order_up_to = item.reorder_point + REVIEW_DAYS * item.average_daily_usage
        if item.high_risk_machine_count and position >= order_up_to:
            moves, unmet = rebalance_item(item, pairs_by_item.get(item.item_id, []))
            rebalances.extend(moves)
            if unmet == 0:
                continue
            if not moves:
                qty = details.min_order_qty
                extra = "No other machine has spare stock to transfer; order the supplier's minimum quantity."
            else:
                qty = round_to_lot(unmet, details.min_order_qty)
                extra = f"Transfers cover only part of the need; order {count_phrase(qty, 'unit')} for the remaining demand."
        else:
            qty = round_to_lot(order_up_to - position, details.min_order_qty)
            extra = ""
        if qty > 0:
            lines.append(make_order_line(item, details, qty, position, due, extra))

    by_supplier: dict[str, list[OrderLine]] = {}
    for line in lines:
        by_supplier.setdefault(line.supplier, []).append(line)
    totals = [
        SupplierTotal(supplier, len(supplier_lines), sum((line.line_cost for line in supplier_lines), Decimal(0)))
        for supplier, supplier_lines in sorted(by_supplier.items())
    ]
    return OrderPlan(lines, totals, rebalances)


def load_inputs(data_dir: Path) -> tuple[dict[str, ItemDetails], list[OpenOrder]]:
    details = {
        row["item_id"]: ItemDetails(
            supplier=row["supplier"],
            unit_cost=Decimal(row["unit_cost"]),
            lead_time_days=int(row["lead_time_days"]),
            min_order_qty=int(row["min_order_qty"]),
        )
        for row in read_rows(data_dir / "items.csv")
    }
    open_orders = [
        OpenOrder(row["item_id"], int(row["qty"]), date.fromisoformat(row["expected_arrival_date"]))
        for row in read_rows(data_dir / "open_orders.csv")
    ]
    return details, open_orders


def write_csv(path: Path, header: list[str], rows: list[tuple[object, ...]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)


def write_plan(plan: OrderPlan, output_dir: Path = OUTPUT_DIR) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    write_csv(
        output_dir / "supplier_orders.csv",
        ["supplier", "item_id", "qty", "unit_cost", "line_cost", "inventory_position", "on_order_due", "reorder_point", "reason"],
        [
            (line.supplier, line.item_id, line.qty, line.unit_cost, line.line_cost,
             line.inventory_position, line.on_order_due, f"{line.reorder_point:.2f}", line.reason)
            for line in plan.order_lines
        ],
    )
    write_csv(
        output_dir / "supplier_totals.csv",
        ["supplier", "line_count", "total_cost"],
        [(total.supplier, total.line_count, total.total_cost) for total in plan.supplier_totals],
    )
    write_csv(
        output_dir / "rebalances.csv",
        ["item_id", "from_machine", "to_machine", "qty", "reason"],
        [(line.item_id, line.from_machine, line.to_machine, line.qty, line.reason) for line in plan.rebalance_lines],
    )


def main() -> None:
    data_dir = ROOT / "data"
    pairs, items = calculate_from_csv(data_dir)
    details, open_orders = load_inputs(data_dir)
    plan = recommend(pairs, items, details, open_orders)
    write_plan(plan)
    print(f"Supplier orders: {len(plan.order_lines)} lines")
    for total in plan.supplier_totals:
        print(f"  {total.supplier}: {total.line_count} lines, {total.total_cost:.2f}")
    print(f"Rebalances: {len(plan.rebalance_lines)} moves")
    for line in plan.rebalance_lines:
        print(f"  {line.item_id}: {line.from_machine} -> {line.to_machine}, {line.qty} units; {line.reason}")
    print(f"Wrote summaries to {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
