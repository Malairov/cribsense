# CribSense

CribSense is a public portfolio demo of consignment replenishment decisions. All items, suppliers, machines, buildings, and usage data are synthetic. The local read-only API and web page show shortage risk and recommended actions.

Requires Python 3.11+. From the repository root:

```sh
python -m pip install -r requirements.txt
python -m data_gen.generate
python -m core.replenishment
python -m core.orders
python -m pytest -q
```

The generator uses seed 42 and a fixed **as-of date of 2026-12-28**. It writes `data/items.csv`, `machines.csv`, `stock.csv`, `usage_daily.csv`, and `open_orders.csv`. Each of 20 machines carries 36 of the 150 generic items. `usage_daily.csv` has one row per day, machine, and stocked item, including zero-usage days. Open orders have a quantity and expected arrival date. Repeated runs produce identical files.

## Seeded demo scenarios

`DEMO_SCENARIOS` in `data_gen/generate.py` sets cohort sizes. A separate seed-42 random draw chooses eligible items from their generated 56-day usage histories; no item or machine ID is hand-picked.

- Healthy items hold at least their machine reorder point plus 14 days of average usage. Their initial stock draw can raise that amount.
- For 22 medium-risk items, each machine holds the smallest whole-unit stock that is no longer high risk. The selected items also have pooled stock at or below their reorder point.
- For 12 high-risk items, the machine with the highest zero-stock shortage chance becomes the weak machine. A separate seed-42 draw chooses six eligible weak machines to hold 1–3 units; each chosen quantity is checked to remain high risk. The other six hold zero. Four high-risk items get a donor machine with enough usage-derived excess stock for a rebalance; the other eight demonstrate supplier orders.
- Eighteen seeded items have open orders. Three are selected from medium-risk items, with quantities due within lead time that move inventory position above the pooled reorder point and remove a supplier recommendation. The other 15 have routine lot-sized quantities and seeded arrival dates.

## Run the tests

In PowerShell, from the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q
```

## Run the local API and web page

In PowerShell, from the repository root, install dependencies and generate the fixed demo data if it is not already present:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m data_gen.generate
```

Start the API in one PowerShell window from the repository root:

```powershell
.\.venv\Scripts\python.exe -m uvicorn api.main:app --host localhost --port 8000
```

Start the static page in another PowerShell window from the repository root:

```powershell
.\.venv\Scripts\python.exe -m http.server 5500 --directory web --bind localhost
```

Open `http://localhost:5500` in a browser. The default allowed CORS origin is that address. To use a different local page origin, set `CORS_ORIGINS` before starting the API, for example `$env:CORS_ORIGINS = 'http://localhost:5500,http://localhost:5501'`. The browser API URL is the single `API_BASE_URL` value in `web/app.js`.

The API reads the generated CSVs and calculates results once at startup. Restart it after regenerating data. Endpoints are `GET /api/health`, `/api/summary`, `/api/risk`, `/api/items/{item_id}`, `/api/orders`, and `/api/rebalance`. `/api/risk` accepts `level`, `category`, and `limit` (default 50, maximum 200). Invalid input returns 400; an unknown well-formed item ID returns 404.

`api/function_app.py` and `api/host.json` provide the Azure Functions Python v2 entry point for later packaging with `core/` and `data/`. For Static Web Apps deployment, set `API_BASE_URL` and the API origin in `web/staticwebapp.config.json` to the deployed API address. The local `http.server` serves files without applying Static Web Apps security headers.

## Replenishment logic

For each stocked item at each machine, and for each item summed across its machines:

- Average daily usage is the mean of the last 56 days. New items use only their available history; zero-usage days count.
- `SERVICE_LEVEL = 0.95`; the exact normal z-score is `NormalDist().inv_cdf(SERVICE_LEVEL)` (about 1.64485). Safety stock is `z × daily usage standard deviation × √(supplier lead time in days)`.
- Reorder point is expected usage during lead time plus safety stock. Stock below this point is flagged.
- Days of cover is current stock divided by average daily usage. It is undefined when usage is zero.
- The numeric risk score is the estimated percentage chance that demand exceeds stock **before a new delivery could arrive within the next 30 days**. The horizon is the smaller of lead time and 30 days. Daily demand is approximated as independent normal values using the same 56-day mean and standard deviation. With zero variation, the score is 100 if expected demand exceeds stock and 0 otherwise.
- Named thresholds: **low** is below 20%, **medium** is 20% to below 60%, and **high** is 60% or more (`LOW_RISK_MAX` and `MEDIUM_RISK_MAX` in `core/replenishment.py`).

Every result includes a plain-English reason. Item rollups sum stock and daily usage across machines for order sizing, while their risk score and label come from the worst machine. They also count machines at high risk. `total_usage` is the item's total observed usage through the as-of date.

## Recommended supplier orders

`python -m core.orders` prints supplier totals and machine transfers, then writes `output/supplier_orders.csv`, `output/supplier_totals.csv`, and `output/rebalances.csv`. Git ignores `output/`.

- Inventory position is total on-hand stock plus open orders due from the as-of date through the item's supplier lead time. Later arrivals do not count.
- An item needs action if inventory position is at or below its pooled reorder point, or any machine is high risk. The order-up-to level is the pooled reorder point plus `REVIEW_DAYS = 14` days of average usage. Supplier quantity is the positive gap to that level, rounded up to the item's minimum order quantity. Line cost is quantity times unit cost; supplier totals sum line costs.
- If a machine is high risk while pooled inventory position already meets the order-up-to level, the system recommends moving on-hand stock from another machine only if it holds more than its own reorder point plus 14 days of usage. A transfer never lowers the source below that target. If none is available, it recommends one minimum supplier lot; a partial transfer can be paired with a supplier order for the remainder.

These are decision-support estimates. They do not model demand correlations or the exact destination of an open supplier order, and a normal approximation can be rough for very intermittent items.
