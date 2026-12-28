# CribSense

CribSense is a public portfolio demo of consignment replenishment decisions. All items, suppliers, machines, buildings, and usage data are synthetic. This step covers shortage risk only; `api/` is an empty placeholder.

Requires Python 3.11+. From the repository root:

```sh
python -m pip install -r requirements.txt
python -m data_gen.generate
python -m core.replenishment
python -m pytest -q
```

The generator uses seed 42 and a fixed **as-of date of 2026-12-28**. It writes `data/items.csv`, `machines.csv`, `stock.csv`, and `usage_daily.csv`. Each of 20 machines carries 36 of the 150 generic items. `usage_daily.csv` has one row per day, machine, and stocked item, including zero-usage days. Repeated runs produce identical files.

## Run the tests

In PowerShell, from the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q
```

## Replenishment logic

For each stocked item at each machine, and for each item summed across its machines:

- Average daily usage is the mean of the last 56 days. New items use only their available history; zero-usage days count.
- Safety stock is `1.65 × daily usage standard deviation × √(supplier lead time in days)`.
- Reorder point is expected usage during lead time plus safety stock. Stock below this point is flagged.
- Days of cover is current stock divided by average daily usage. It is undefined when usage is zero.
- The numeric risk score is the estimated percentage chance that demand exceeds stock **before a new delivery could arrive within the next 30 days**. The horizon is the smaller of lead time and 30 days. Daily demand is approximated as independent normal values using the same 56-day mean and standard deviation. With zero variation, the score is 100 if expected demand exceeds stock and 0 otherwise.
- Named thresholds: **low** is below 20%, **medium** is 20% to below 60%, and **high** is 60% or more (`LOW_RISK_MAX` and `MEDIUM_RISK_MAX` in `core/replenishment.py`).

Every result includes a plain-English reason. Item rollups sum stock and daily usage across machines; `total_usage` is the item's total observed usage through the as-of date. This is a simple decision-support estimate: it does not model open orders or demand correlations, and a normal approximation can be rough for very intermittent items.
