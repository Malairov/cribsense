"""HTTP contract for the cached synthetic snapshot."""

from fastapi.testclient import TestClient

from api.main import app


def test_read_only_endpoints_return_expected_shapes() -> None:
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}

        summary = client.get("/api/summary")
        assert summary.status_code == 200
        assert set(summary.json()) == {
            "as_of_date", "risk_counts", "order_line_count", "total_order_cost", "rebalance_move_count"
        }
        assert summary.json()["as_of_date"] == "2026-12-28"
        assert set(summary.json()["risk_counts"]) == {"low", "medium", "high"}

        risk = client.get("/api/risk")
        assert risk.status_code == 200
        assert risk.json()["total"] >= len(risk.json()["items"]) > 0
        assert len(risk.json()["items"]) <= 50
        first = risk.json()["items"][0]
        assert {"item_id", "name", "category", "risk_level", "risk_score", "days_of_cover", "high_risk_machine_count", "reason"} <= set(first)

        item = client.get(f"/api/items/{first['item_id']}")
        assert item.status_code == 200
        assert item.json()["item_id"] == first["item_id"]
        assert item.json()["machines"]
        assert {"machine_id", "risk_level", "reason"} <= set(item.json()["machines"][0])

        orders = client.get("/api/orders")
        assert orders.status_code == 200
        assert isinstance(orders.json()["suppliers"], list)
        assert all({"supplier", "line_count", "total_cost", "lines"} <= set(group) for group in orders.json()["suppliers"])
        assert all("reason" in line for group in orders.json()["suppliers"] for line in group["lines"])

        rebalance = client.get("/api/rebalance")
        assert rebalance.status_code == 200
        assert isinstance(rebalance.json()["moves"], list)
        assert all({"item_id", "from_machine", "to_machine", "qty", "reason"} <= set(move) for move in rebalance.json()["moves"])


def test_filters_and_limits_are_validated() -> None:
    with TestClient(app) as client:
        first = client.get("/api/risk").json()["items"][0]
        filtered = client.get("/api/risk", params={"level": first["risk_level"], "category": first["category"], "limit": 1})
        assert filtered.status_code == 200
        assert len(filtered.json()["items"]) == 1
        assert filtered.json()["items"][0]["risk_level"] == first["risk_level"]
        assert filtered.json()["items"][0]["category"] == first["category"]

        for params in ({"level": "urgent"}, {"category": "unknown"}, {"limit": 0}, {"limit": "abc"}, {"limit": 201}):
            response = client.get("/api/risk", params=params)
            assert response.status_code == 400
            assert response.json()["detail"]
        assert client.get("/api/items/not-an-id").status_code == 400
        assert client.get("/api/items/I999").status_code == 404
