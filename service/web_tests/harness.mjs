// Runs the real web/app.js inside jsdom against a fake rebooking service.
import { JSDOM } from "jsdom";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const WEB = join(dirname(fileURLToPath(import.meta.url)), "..", "web");
export const APP_JS = readFileSync(join(WEB, "app.js"), "utf8");
export const CSS = readFileSync(join(WEB, "styles.css"), "utf8");

export const settle = async (n = 8) => { for (let i = 0; i < n; i++) await new Promise((r) => setTimeout(r, 0)); };

export function flightView(over = {}) {
  return { flight_no: "WN1136", departure_datetime: "2026-11-21T13:25", arrival_datetime: "2026-11-21T15:25", open_seats_total: 6, open_seats_adjacent_max: 4,
    seats_assigned: 4, seats_together: true, role: "whole_party", who: "All 4 passengers seated together", flight_status: "scheduled", ...over };
}
export function suggestion(status, over = {}) {
  const base = { suggestion_id: "sug-" + status, suggestion_status: status, reason: "Earliest arrival with no flags.", picked_by: "model", model: "vendor/model:free",
    source: "Chosen by the model vendor/model:free.", model_error: "", flights: [flightView()], waiver_eligible: true,
    fare_text: "Storm waiver applies: no fare difference, no change fee, and the fare carries over.", documentation_line: "STORM WAIVER DEN NOV26 B", warnings: [], no_option: null };
  if (status === "split_party_confirm") {
    base.flights = [flightView({ flight_no: "WN1046", departure_datetime: "2026-11-19T07:20", open_seats_total: 3, open_seats_adjacent_max: 3, seats_assigned: 3, role: "together_group", who: "3 passengers seated together, including Ada Lovelace" }),
      flightView({ flight_no: "WN1020", departure_datetime: "2026-11-18T14:50", open_seats_total: 6, open_seats_adjacent_max: 2, seats_assigned: 1, role: "single_traveller", who: "the fourth passenger" })];
    base.warnings = ["Split of a party of 4: the customer must agree before booking."];
  }
  if (status === "no_option_found") {
    base.flights = []; base.reason = "";
    base.no_option = { message: "No flight met the rules.", why: "No flight has 4 adjacent seats, and no split is possible.", next_step: "Ask a lead." };
  }
  return { ...base, ...over };
}
export function row(id, status, over = {}) {
  return { booking_id: id, lead_passenger_name: "Ada Lovelace", party_size: 4, origin_airport: "DEN", destination_airport: "PHX", cancellation_time: "2026-11-16T09:00",
    earliest_acceptable_departure: "2026-11-18T08:00", waiver_eligible: true, agent_note: "", opened_seconds_ago: null,
    suggestion: status ? suggestion(status) : null, ...over };
}

/** A fake service. `rows` is the queue. Records every call; `routes` can override a path. */
export function fakeService(rows, { authRequired = false, routes = {} } = {}) {
  const calls = []; const queue = rows.map((r) => ({ ...r }));
  const json = (status, body) => ({ ok: status < 400, status, json: async () => body });
  const fetch = async (url, init = {}) => {
    const method = init.method || "GET"; const body = init.body ? JSON.parse(init.body) : null;
    calls.push({ method, url, body, headers: init.headers || {} });
    const key = `${method} ${url}`; if (routes[key]) return routes[key](body, init);
    if (url === "/health") return json(200, { status: "ok", auth_required: authRequired });
    if (authRequired && (init.headers || {})["X-API-Key"] !== "secret") return json(401, { detail: "missing or wrong X-API-Key" });
    if (key === "GET /agent/queue") return json(200, { as_of: "2026-11-17", waiting: queue.length, confirmed: 0, without_suggestion: 0, bookings: queue });
    let m;
    if ((m = /^POST \/agent\/bookings\/([^/]+)\/open$/.exec(key))) return json(200, { booking_id: m[1], opened_at: "x", opened_seconds_ago: 0, still_valid: true, problems: [] });
    if ((m = /^POST \/agent\/bookings\/([^/]+)\/suggestion$/.exec(key))) return json(200, { booking_id: m[1], suggestion: suggestion("ready_to_confirm") });
    if ((m = /^POST \/agent\/bookings\/([^/]+)\/confirm$/.exec(key))) {
      const r = queue.find((x) => x.booking_id === m[1]); const s = r.suggestion;
      return json(200, { confirmed: true, booking_id: m[1], flights: s.flights.map((f) => f.flight_no), split: s.suggestion_status === "split_party_confirm", seconds_open_to_confirm: 187.4, message: "This assistant does not book: make the booking in Southwest's own systems." });
    }
    return json(404, { detail: "not found" });
  };
  return { fetch, calls };
}

export async function mount(svc, options = {}) {
  const dom = new JSDOM(`<!doctype html><html><body><div id="app"></div></body></html>`, { url: "http://localhost:8000/app/", runScripts: "outside-only", pretendToBeVisual: true });
  const { window } = dom;
  window.STORM_AUTOSTART = false; window.eval(APP_JS);
  const mem = {}; const storage = { getItem: (k) => mem[k] ?? null, setItem: (k, v) => { mem[k] = String(v); }, removeItem: (k) => { delete mem[k]; } };
  if (options.beforeStart) options.beforeStart(window);
  const { beforeStart, ...startOptions } = options;
  const app = window.StormPage.start({ fetch: svc.fetch, storage, lazy: false, timers: false, ...startOptions });
  await settle();
  const q = (sel, root = window.document) => root.querySelector(sel);
  const qa = (sel, root = window.document) => [...root.querySelectorAll(sel)];
  const rowEl = (id) => q(`.row[data-booking='${id}']`);
  const click = async (el) => { el.click(); await settle(); };
  return { window, dom, app, q, qa, rowEl, click, storage: mem };
}
