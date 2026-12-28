"""Focused checks for shortage calculations and generated data."""

import hashlib
import math
from pathlib import Path
from statistics import NormalDist, pstdev

import pytest

from core.replenishment import HISTORY_DAYS, calculate_from_csv, calculate_metrics
from data_gen.generate import generate_dataset


def test_constant_usage() -> None:
    result = calculate_metrics([2] * HISTORY_DAYS, stock=12, lead_time_days=10)
    assert result.average_daily_usage == 2
    assert result.safety_stock == 0
    assert result.reorder_point == 20
    assert result.days_of_cover == 6
    assert result.risk_score == 100
    assert result.risk_level == "high"
    assert result.below_reorder_point


def test_zero_usage() -> None:
    result = calculate_metrics([0] * HISTORY_DAYS, stock=5, lead_time_days=10)
    assert result.average_daily_usage == 0
    assert result.safety_stock == 0
    assert result.reorder_point == 0
    assert result.days_of_cover is None
    assert result.risk_score == 0
    assert result.risk_level == "low"


def test_new_item_uses_available_history() -> None:
    result = calculate_metrics([1, 2, 3], stock=8, lead_time_days=7)
    assert result.history_days == 3
    assert result.average_daily_usage == 2
    assert "only 3 days" in result.reason


def test_stock_below_reorder_point() -> None:
    result = calculate_metrics([1] * HISTORY_DAYS, stock=4, lead_time_days=10)
    assert result.below_reorder_point
    assert result.reorder_point == 10
    assert "below the restock threshold" in result.reason


def test_reason_rounds_display_without_rounding_calculation() -> None:
    result = calculate_metrics([0] * 55 + [4], stock=1, lead_time_days=9)
    assert result.reorder_point == pytest.approx(3.2568344956481394)
    assert result.risk_score == 41.1
    assert "restock threshold of 4 units" in result.reason
    assert "41%" in result.reason
    assert "41.1%" not in result.reason


def test_spiky_usage_adds_safety_stock() -> None:
    steady = calculate_metrics([1] * HISTORY_DAYS, stock=20, lead_time_days=10)
    spiky = calculate_metrics([0] * 49 + [8] * 7, stock=20, lead_time_days=10)
    assert spiky.average_daily_usage == steady.average_daily_usage
    assert spiky.safety_stock > steady.safety_stock
    assert spiky.reorder_point > steady.reorder_point
    assert spiky.risk_score > steady.risk_score


def test_service_level_sets_exact_safety_stock(monkeypatch: pytest.MonkeyPatch) -> None:
    history = [0] * 49 + [8] * 7
    baseline = calculate_metrics(history, stock=20, lead_time_days=10)
    daily_std = pstdev(history)
    assert baseline.safety_stock == pytest.approx(NormalDist().inv_cdf(0.95) * daily_std * math.sqrt(10))
    monkeypatch.setattr("core.replenishment.SERVICE_LEVEL", 0.99)
    higher_service = calculate_metrics(history, stock=20, lead_time_days=10)
    assert higher_service.safety_stock > baseline.safety_stock
    assert higher_service.safety_stock == pytest.approx(NormalDist().inv_cdf(0.99) * daily_std * math.sqrt(10))


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


@pytest.fixture(scope="module")
def generated_data(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("synthetic_data")
    generate_dataset(folder)
    return folder


def test_generator_is_deterministic_and_small(generated_data: Path) -> None:
    names = ("items.csv", "machines.csv", "stock.csv", "usage_daily.csv", "open_orders.csv")
    before = {name: file_hash(generated_data / name) for name in names}
    total_size = sum((generated_data / name).stat().st_size for name in names)
    assert total_size < 10_000_000
    generate_dataset(generated_data)
    assert {name: file_hash(generated_data / name) for name in names} == before


def test_rollups_and_every_reason(generated_data: Path) -> None:
    pairs, items = calculate_from_csv(generated_data)
    assert len(pairs) == 20 * 36
    assert len(items) == 150
    high_pairs = [pair for pair in pairs if pair.risk_level == "high"]
    assert len(high_pairs) == 12
    assert sum(pair.stock == 0 for pair in high_pairs) == 6
    assert sum(1 <= pair.stock <= 3 for pair in high_pairs) == 6
    assert all(
        pair.reason.startswith(f"Machine {pair.machine_id} is out of stock.")
        and "chance of running out" not in pair.reason
        for pair in high_pairs if pair.stock == 0
    )
    items_by_id = {item.item_id: item for item in items}
    for pair in high_pairs:
        if pair.stock == 0:
            assert items_by_id[pair.item_id].reason.startswith(f"Machine {pair.machine_id} is out of stock.")
    assert all(result.reason.strip() for result in [*pairs, *items])
    assert all(result.history_days == HISTORY_DAYS for result in [*pairs, *items])
    for item in items:
        matching_pairs = [pair for pair in pairs if pair.item_id == item.item_id]
        assert item.stock == sum(pair.stock for pair in matching_pairs)
        assert item.total_usage >= 0
        assert item.risk_score == max(pair.risk_score for pair in matching_pairs)
        assert item.risk_level == max(matching_pairs, key=lambda pair: pair.risk_score).risk_level
        assert item.high_risk_machine_count == sum(pair.risk_level == "high" for pair in matching_pairs)
        assert math.isfinite(item.reorder_point)
