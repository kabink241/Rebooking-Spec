// End to end: the real page code (in jsdom) against a RUNNING rebooking service and its real data.
//   STORM_BASE=http://127.0.0.1:8765 STORM_KEY=... node e2e.mjs [--dump page.html]
import { JSDOM } from "jsdom";
import { readFileSync, writeFileSync } from "node:fs";
import { APP_JS, CSS, settle } from "./harness.mjs";
import assert from "node:assert/strict";

const BASE = process.env.STORM_BASE || "http://127.0.0.1:8765";
const KEY = process.env.STORM_KEY || "";
const arg = (name) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : null);
const dumpDir = arg("--dump-dir");  // writes review.html (before Confirm) and confirmed.html (after) for rendering a picture
const get = async (p) => (await fetch(BASE + p, { headers: KEY ? { "X-API-Key": KEY } : {} })).json();
const text = (el) => el.textContent.replace(/\s+/g, " ").trim();
const log = (...a) => console.log(...a);

const dom = new JSDOM(`<!doctype html><html><body><div id="app"></div></body></html>`, { url: BASE + "/app/", runScripts: "outside-only", pretendToBeVisual: true });
const { window } = dom; window.STORM_AUTOSTART = false; window.eval(APP_JS);
const mem = KEY ? { storm_api_key: KEY } : {}; const storage = { getItem: (k) => mem[k] ?? null, setItem: (k, v) => { mem[k] = String(v); }, removeItem: (k) => { delete mem[k]; } };
const app = window.StormPage.start({ fetch: (u, i) => fetch(BASE + u, i), storage, lazy: false, timers: false });
const q = (s, r = window.document) => r.querySelector(s); const qa = (s, r = window.document) => [...r.querySelectorAll(s)];
const click = async (el) => { el.click(); await settle(10); };


const SHIM = `.row-main{display:block}.cell{display:inline-block;vertical-align:top}.cell.who{width:210px}.cell.route{width:180px}.cell.suggestion{width:500px}.cell.actions{width:200px;text-align:right}
.bar{display:block}.bar>*{display:inline-block;vertical-align:middle}.footer{display:block}.footer>*{display:inline-block;margin-right:14px}.warnings{margin:6px 0 6px 20px}`;
function snapshot(file, keepIds, trimmedNote) {
  if (!dumpDir) return;
  const body = window.document.body.cloneNode(true);
  const all = [...body.querySelectorAll("[data-list] .row")]; let shown = 0;
  all.forEach((r, i) => { if (i < 3 || keepIds.includes(r.dataset.booking)) shown++; else r.remove(); });
  const list = body.querySelector("[data-list]");
  if (list && all.length > shown) { const n = window.document.createElement("p"); n.className = "muted"; n.textContent = `(${all.length - shown} more waiting bookings not drawn in this picture)`; list.appendChild(n); }
  const banner = `<div style="background:#fff8dc;border:2px solid #c9a227;padding:8px 12px;margin:0 0 8px;font:14px Arial,sans-serif"><strong>${trimmedNote}</strong></div>`;
  const html = `<!doctype html><html><head><meta charset="utf-8"><style>${CSS}${SHIM}</style></head><body>${banner}${body.innerHTML.replace(/<script[\s\S]*?<\/script>/g, "")}</body></html>`;
  writeFileSync(`${dumpDir}/${file}`, html); log("dumped", `${dumpDir}/${file}`);
}
const NOTE = "Rendered from the page's own DOM and stylesheet against local CSV data, with the rules pick (no model, no Supabase). Not a live screenshot.";

// wait for every row to have its suggestion
for (let i = 0; i < 600 && !(app.state.rows.length && app.state.rows.every((r) => r.suggestion)); i++) await new Promise((r) => setTimeout(r, 100));
const rows = app.state.rows;
log(`rows listed: ${rows.length}; with a suggestion: ${rows.filter((r) => r.suggestion).length}`);
assert.ok(rows.length > 0 && rows.every((r) => r.suggestion), "every waiting booking has a suggestion");

// newest cancellation first
const times = rows.map((r) => r.cancellation_time);
assert.deepEqual(times, [...times].sort().reverse(), "newest cancellation_time first");
const by = {}; rows.forEach((r) => { by[r.suggestion.suggestion_status] = (by[r.suggestion.suggestion_status] || 0) + 1; });
log("statuses:", JSON.stringify(by));

// the family of four
const target = rows.find((r) => r.party_size === 4 && r.suggestion.suggestion_status === "split_party_confirm");
assert.ok(target, "a party of 4 with a split_party_confirm suggestion exists");
const id = target.booking_id; log(`family of four: ${id} (${target.lead_passenger_name})`);
const rowEl = () => q(`.row[data-booking='${id}']`);
assert.equal(qa(".chip", rowEl()).filter((c) => c.textContent === "split_party_confirm").length, 1);

await click(q("[data-action=toggle]", rowEl()));
const panel = text(q(".detail", rowEl()));
const [g3, g1] = target.suggestion.flights;
assert.ok(panel.includes(g3.flight_no) && panel.includes(g1.flight_no), "both flight numbers shown");
assert.ok(panel.includes(`including ${target.lead_passenger_name}`), "the three include the lead passenger");
assert.equal(g3.seats_assigned, 3); assert.ok(g3.open_seats_adjacent_max >= 3 && g3.open_seats_total >= 3);
assert.equal(g1.seats_assigned, 1); assert.ok(g1.open_seats_total >= 1 && g1.flight_no !== g3.flight_no);
for (const f of [g3, g1]) assert.ok(f.departure_datetime >= target.earliest_acceptable_departure, `${f.flight_no} departs at or after the earliest acceptable departure`);
assert.ok(panel.includes("waiver_eligible = " + target.waiver_eligible) && panel.includes(target.suggestion.reason));
log("panel shows:", g3.flight_no, g3.departure_datetime, `(${g3.open_seats_total} open, ${g3.open_seats_adjacent_max} together) + `, g1.flight_no, g1.departure_datetime);

// not confirmed automatically, and not without the two boxes
assert.ok(rowEl(), "still listed until Confirm is clicked");
await click(q("[data-action=confirm-panel]", rowEl()));
assert.ok(text(q(".msg", rowEl())).includes("Tick both boxes first"));
for (const b of qa("input[type=checkbox]", rowEl())) { b.checked = true; b.dispatchEvent(new window.Event("change")); }
await settle(); snapshot("review.html", [id], NOTE);
await click(q("[data-action=confirm-panel]", rowEl()));
snapshot("confirmed.html", [], NOTE);
assert.equal(rowEl(), null, "the booking left the waiting list");
const t = await get("/agent/timings");
const rec = t.confirmations.find((c) => c.booking_id === id);
assert.ok(rec && rec.split === true && rec.flights.length === 2, "the service recorded the split confirmation");
log(`confirmed ${id}: ${rec.flights.join(" + ")}, open to Confirm ${rec.seconds_open_to_confirm}s`);
assert.ok(text(q("[aria-label='Confirmed this session']")).includes("split_party_confirm"));
const q2 = await get("/agent/queue"); assert.ok(!q2.bookings.some((b) => b.booking_id === id)); log(`waiting now: ${q2.waiting}`);

// a no_option_found booking opens and has nothing to confirm
const none = app.state.rows.find((r) => r.suggestion.suggestion_status === "no_option_found");
if (none) {
  await click(q(`.row[data-booking='${none.booking_id}'] [data-action=toggle]`));
  const p2 = text(q(`.row[data-booking='${none.booking_id}'] .detail`));
  assert.ok(p2.includes("No flight met the rules."), "no_option_found says so plainly");
  assert.ok(q(`.row[data-booking='${none.booking_id}'] [data-action=confirm]`).hasAttribute("disabled"));
  await click(q(`.row[data-booking='${none.booking_id}'] [data-action=toggle]`));
  log(`no_option_found ${none.booking_id} opens: "${p2.slice(0, 70)}..."`);
}
// a ready_to_confirm booking: open, then Confirm
const ready = app.state.rows.find((r) => r.suggestion.suggestion_status === "ready_to_confirm");
await click(q(`.row[data-booking='${ready.booking_id}'] [data-action=confirm]`));
await click(q(`.row[data-booking='${ready.booking_id}'] [data-action=confirm-panel]`));
assert.equal(q(`.row[data-booking='${ready.booking_id}']`), null); log(`ready_to_confirm ${ready.booking_id} confirmed`);

log("E2E OK");
process.exit(0);
