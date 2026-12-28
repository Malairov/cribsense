"use strict";

const API_BASE_URL = "http://localhost:8000/api";
const state = { items: [], sortKey: "risk_score", descending: true };
const byId = (id) => document.getElementById(id);

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

function money(value) {
  return new Intl.NumberFormat(undefined, { style: "currency", currency: "USD" }).format(Number(value));
}

function countLabel(value, singular, plural) {
  return `${value} ${value === 1 ? singular : plural}`;
}

async function getJson(path) {
  const response = await fetch(`${API_BASE_URL}${path}`);
  if (!response.ok) throw new Error(`API request failed (${response.status})`);
  return response.json();
}

function renderSummary(summary) {
  byId("action-headline").textContent = `${countLabel(summary.action_item_count, "item", "items")} ${summary.action_item_count === 1 ? "needs" : "need"} action today: ${countLabel(summary.order_line_count, "supplier order", "supplier orders")}, ${countLabel(summary.rebalance_move_count, "transfer", "transfers")}`;
  byId("as-of").textContent = `As of ${summary.as_of_date}`;
  const cards = [
    ["High risk", summary.risk_counts.high],
    ["Medium risk", summary.risk_counts.medium],
    ["Low risk", summary.risk_counts.low],
    ["Order lines", summary.order_line_count],
    ["Order cost", money(summary.total_order_cost)],
    ["Rebalance moves", summary.rebalance_move_count],
  ];
  const container = byId("summary-cards");
  container.replaceChildren();
  for (const [label, value] of cards) {
    const card = element("div", undefined, "card");
    card.append(element("span", label, "card-label"), element("strong", value));
    container.append(card);
  }
}

function sortValue(item, key) {
  if (key === "risk_level") return { low: 0, medium: 1, high: 2 }[item[key]];
  return item[key] ?? -1;
}

function renderRisk() {
  const level = byId("level-filter").value;
  const category = byId("category-filter").value;
  const filtered = state.items.filter((item) =>
    (level === "action" ? item.risk_level !== "low" : !level || item.risk_level === level)
    && (!category || item.category === category)
  );
  filtered.sort((a, b) => {
    const first = sortValue(a, state.sortKey);
    const second = sortValue(b, state.sortKey);
    const order = typeof first === "number" ? first - second : String(first).localeCompare(String(second));
    return (state.descending ? -order : order) || a.item_id.localeCompare(b.item_id);
  });
  byId("risk-count").textContent = `${filtered.length} items`;
  const body = byId("risk-rows");
  body.replaceChildren();
  for (const item of filtered) {
    const row = element("tr");
    const values = [item.name, item.category, item.risk_level, `${Math.round(item.risk_score)}%`, item.worst_machine_days_of_cover === null ? "—" : item.worst_machine_days_of_cover.toFixed(1), item.high_risk_machine_count, item.reason];
    for (const [index, value] of values.entries()) {
      const cell = element("td");
      if (index === 2) {
        const label = item.risk_level[0].toUpperCase() + item.risk_level.slice(1);
        cell.append(element("span", label, `badge badge-${item.risk_level}`));
      } else {
        cell.textContent = String(value);
      }
      row.append(cell);
    }
    body.append(row);
  }
  for (const button of document.querySelectorAll(".sort")) {
    const heading = button.closest("th");
    heading.setAttribute("aria-sort", button.dataset.sort === state.sortKey ? (state.descending ? "descending" : "ascending") : "none");
  }
}

function renderOrders(data) {
  const container = byId("orders");
  container.replaceChildren();
  if (!data.suppliers.length) {
    container.append(element("p", "No supplier orders recommended."));
    return;
  }
  for (const supplier of data.suppliers) {
    const section = element("section", undefined, "supplier");
    section.append(element("h3", supplier.supplier));
    section.append(element("p", `${supplier.line_count} lines · ${money(supplier.total_cost)} total`, "muted"));
    const list = element("ul", undefined, "action-list");
    for (const line of supplier.lines) {
      const entry = element("li");
      entry.append(element("strong", `${line.item_id} · ${line.qty} units · ${money(line.line_cost)}`));
      entry.append(element("p", line.reason));
      list.append(entry);
    }
    section.append(list);
    container.append(section);
  }
}

function renderRebalance(data) {
  const container = byId("rebalance");
  container.replaceChildren();
  if (!data.moves.length) {
    container.append(element("p", "No rebalance moves recommended."));
    return;
  }
  const list = element("ul", undefined, "action-list");
  for (const move of data.moves) {
    const entry = element("li");
    entry.append(element("strong", `${move.item_id} · ${move.qty} units · ${move.from_machine} to ${move.to_machine}`));
    entry.append(element("p", move.reason));
    list.append(entry);
  }
  container.append(list);
}

async function load() {
  try {
    const [summary, risk, orders, rebalance] = await Promise.all([
      getJson("/summary"), getJson("/risk?limit=200"), getJson("/orders"), getJson("/rebalance"),
    ]);
    state.items = risk.items;
    const categories = [...new Set(state.items.map((item) => item.category))].sort();
    for (const category of categories) {
      const option = element("option", category);
      option.value = category;
      byId("category-filter").append(option);
    }
    renderSummary(summary);
    renderRisk();
    renderOrders(orders);
    renderRebalance(rebalance);
    byId("status").textContent = "";
  } catch (error) {
    byId("status").textContent = `Could not load the snapshot. ${error.message}`;
  }
}

byId("level-filter").addEventListener("change", renderRisk);
byId("category-filter").addEventListener("change", renderRisk);
for (const button of document.querySelectorAll(".sort")) {
  button.addEventListener("click", () => {
    const key = button.dataset.sort;
    state.descending = state.sortKey === key ? !state.descending : key === "risk_score";
    state.sortKey = key;
    renderRisk();
  });
}
load();
