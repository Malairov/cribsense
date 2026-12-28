"""Create a compact, reproducible synthetic vending dataset."""

import csv
from datetime import timedelta
from pathlib import Path

import numpy as np

from core.constants import AS_OF_DATE

SEED = 42
ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
DAY_COUNT = 365
ITEMS_PER_MACHINE = 36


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


def generate_dataset(output_dir: Path = DATA_DIR) -> None:
    """Overwrite the four CSVs with identical bytes on every run."""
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

    stock_rows: list[tuple[object, ...]] = []
    with (output_dir / "usage_daily.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["date", "machine_id", "item_id", "qty"])
        for machine_index, (machine_id, _) in enumerate(machines):
            for item_index in stocked_items(machine_index, rng):
                item_id = f"I{item_index + 1:03d}"
                qty = usage_for_pair(item_index, machine_index, dates, rng)
                recent_rate = float(np.mean(qty[-56:]))
                stock = max(0, round(recent_rate * lead_times[item_index] * float(rng.uniform(0.25, 2.2))))
                stock_rows.append((machine_id, item_id, stock))
                writer.writerows((day.isoformat(), machine_id, item_id, int(value)) for day, value in zip(dates, qty))
    write_csv(output_dir / "stock.csv", ["machine_id", "item_id", "stock_qty"], stock_rows)


if __name__ == "__main__":
    generate_dataset()
