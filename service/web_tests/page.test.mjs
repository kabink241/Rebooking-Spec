import test from "node:test";
import assert from "node:assert/strict";
import { mount, fakeService, row, suggestion, flightView, settle } from "./harness.mjs";

const text = (el) => el.textContent.replace(/\s+/g, " ").trim();

test("every waiting booking is listed in the order the service sends, with the row fields and a Confirm button", async () => {
  const svc = fakeService([row("B3", "ready_to_confirm"), row("B2", "split_party_confirm"), row("B1", "no_option_found")]);
  const p = await mount(svc);
  assert.deepEqual(p.qa(".row").map((r) => r.dataset.booking), ["B3", "B2", "B1"]);
  const r = text(p.rowEl("B2"));
  for (const part of ["B2", "Ada Lovelace", "Party of 4", "DEN", "PHX", "18 Nov 08:00"]) assert.ok(r.includes(part), `row shows ${part}`);
  assert.equal(p.qa("button[data-action=confirm]").length, 3);
  assert.ok(p.qa("button[data-action=confirm]").every((b) => b.textContent === "Confirm"));
});

test("each row shows exactly one suggestion and its status", async () => {
  const p = await mount(fakeService([row("B1", "ready_to_confirm"), row("B2", "split_party_confirm"), row("B3", "no_option_found")]));
  for (const [id, status] of [["B1", "ready_to_confirm"], ["B2", "split_party_confirm"], ["B3", "no_option_found"]]) {
    const chips = p.qa(".chip[class*='chip-" + status + "']", p.rowEl(id));
    assert.equal(chips.length, 1); assert.equal(chips[0].textContent, status);
  }
  assert.ok(text(p.rowEl("B1")).includes("WN1136") && text(p.rowEl("B1")).includes("21 Nov 13:25"));
  assert.ok(text(p.rowEl("B2")).includes("3 together: WN1046") && text(p.rowEl("B2")).includes("1 passenger: WN1020"));
});

test("an opened booking shows flight, departure, open seats, the largest block together, waiver_eligible and the reason", async () => {
  const p = await mount(fakeService([row("B1", "ready_to_confirm")]));
  await p.click(p.q("[data-action=toggle]", p.rowEl("B1")));
  const panel = text(p.q(".detail", p.rowEl("B1")));
  for (const part of ["WN1136", "21 Nov 13:25", "Open seats", "Largest block side by side", "waiver_eligible = true", "Earliest arrival with no flags.", "Chosen by the model vendor/model:free."]) assert.ok(panel.includes(part), `panel shows ${part}`);
  const cells = p.qa("table.flights tbody td", p.rowEl("B1")).map((c) => c.textContent);
  assert.deepEqual(cells.slice(0, 4), ["WN1136", "21 Nov 13:25", "6", "4"]);
});

test("a waiver_eligible = false booking says the original fare rules apply", async () => {
  const s = suggestion("ready_to_confirm", { waiver_eligible: false, fare_text: "Not covered by the waiver: the original Anytime rules apply." });
  const p = await mount(fakeService([row("B1", null, { waiver_eligible: false, suggestion: s })]));
  assert.ok(text(p.rowEl("B1")).includes("Not covered: fare rules apply"));
  await p.click(p.q("[data-action=toggle]", p.rowEl("B1")));
  assert.ok(text(p.q(".detail", p.rowEl("B1"))).includes("waiver_eligible = false"));
});

test("no_option_found still opens, says plainly that no flight met the rules, and has nothing to confirm", async () => {
  const p = await mount(fakeService([row("B1", "no_option_found")]));
  const confirm = p.q("[data-action=confirm]", p.rowEl("B1"));
  assert.ok(confirm.hasAttribute("disabled"));
  await p.click(p.q("[data-action=toggle]", p.rowEl("B1")));
  const panel = p.q(".detail", p.rowEl("B1"));
  assert.ok(text(panel).includes("No flight met the rules.") && text(panel).includes("Next step: Ask a lead."));
  assert.equal(p.qa(".spinner", panel).length, 0); assert.ok(text(panel).length > 40);
});

test("the first Confirm click opens the booking (starting the clock); the second records it and the row leaves the list", async () => {
  const svc = fakeService([row("B1", "ready_to_confirm"), row("B2", "ready_to_confirm")]);
  const p = await mount(svc);
  await p.click(p.q("[data-action=confirm]", p.rowEl("B1")));
  assert.ok(svc.calls.some((c) => c.url === "/agent/bookings/B1/open") && !svc.calls.some((c) => c.url.endsWith("/confirm")));
  assert.ok(p.q(".detail", p.rowEl("B1")));
  await p.click(p.q("[data-action=confirm]", p.rowEl("B1")));
  const sent = svc.calls.find((c) => c.url === "/agent/bookings/B1/confirm");
  assert.equal(sent.body.suggestion_id, "sug-ready_to_confirm");
  assert.equal(p.rowEl("B1"), null); assert.ok(p.rowEl("B2"));
  assert.ok(text(p.q("[aria-label='Confirmed this session']")).includes("B1") && text(p.q("[aria-label='Confirmed this session']")).includes("3:07"));
  assert.ok(text(p.q("[data-live]")).includes("does not book"));
});

test("a split is not confirmed until both boxes are ticked, then both are sent", async () => {
  const svc = fakeService([row("B1", "split_party_confirm")]);
  const p = await mount(svc);
  await p.click(p.q("[data-action=toggle]", p.rowEl("B1")));
  await p.click(p.q("[data-action=confirm-panel]", p.rowEl("B1")));
  assert.ok(text(p.q(".msg", p.rowEl("B1"))).includes("Tick both boxes first"));
  assert.ok(!svc.calls.some((c) => c.url.endsWith("/confirm")) && p.rowEl("B1"));
  const [agreed, adult] = p.qa("input[type=checkbox]", p.rowEl("B1"));
  agreed.checked = true; agreed.dispatchEvent(new p.window.Event("change"));
  await p.click(p.q("[data-action=confirm-panel]", p.rowEl("B1")));
  assert.ok(!svc.calls.some((c) => c.url.endsWith("/confirm")), "one box is not enough");
  adult.checked = true; adult.dispatchEvent(new p.window.Event("change"));
  await p.click(p.q("[data-action=confirm-panel]", p.rowEl("B1")));
  const sent = svc.calls.find((c) => c.url.endsWith("/confirm"));
  assert.equal(sent.body.customer_agreed_to_split, true); assert.equal(sent.body.lone_traveller_is_adult, true);
  assert.equal(p.rowEl("B1"), null);
  const done = text(p.q("[aria-label='Confirmed this session']"));
  assert.ok(done.includes("split_party_confirm") && done.includes("WN1046 + WN1020 (split)"), "the confirmed record keeps its split_party_confirm label");
});

test("the split panel shows three together including the lead, and the other flight with its departure", async () => {
  const p = await mount(fakeService([row("B1", "split_party_confirm")]));
  await p.click(p.q("[data-action=toggle]", p.rowEl("B1")));
  const panel = text(p.q(".detail", p.rowEl("B1")));
  assert.ok(panel.includes("3 passengers seated together, including Ada Lovelace") && panel.includes("WN1046") && panel.includes("19 Nov 07:20"));
  assert.ok(panel.includes("the fourth passenger") && panel.includes("WN1020") && panel.includes("18 Nov 14:50"));
});

test("a row with no suggestion asks the service for one and then shows it", async () => {
  const svc = fakeService([row("B1", null)]);
  const p = await mount(svc);
  assert.ok(svc.calls.some((c) => c.url === "/agent/bookings/B1/suggestion"));
  assert.equal(p.rowEl("B1").dataset.status, "ready_to_confirm"); assert.equal(p.qa(".spinner").length, 0);
});

test("a failed or timed-out suggestion shows the problem and two ways forward, never an endless spinner", async () => {
  const fail = fakeService([row("B1", null)], { routes: { "POST /agent/bookings/B1/suggestion": async () => { const e = new Error("aborted"); e.name = "AbortError"; throw e; } } });
  const p = await mount(fail);
  const cell = text(p.q(".cell.suggestion", p.rowEl("B1")));
  assert.ok(cell.includes("took longer than 75 seconds") && p.q("[data-action=retry]", p.rowEl("B1")) && p.q("[data-action=rules]", p.rowEl("B1")));
  assert.equal(p.qa(".spinner", p.rowEl("B1")).length, 0);
  await p.click(p.q("[data-action=rules]", p.rowEl("B1")));
  const retry = fail.calls.filter((c) => c.url === "/agent/bookings/B1/suggestion").pop();
  assert.deepEqual(retry.body, { refresh: true, use_model: false });
});

test("a server refusal (seats changed) is shown with the problems and a way to get a new suggestion", async () => {
  const svc = fakeService([row("B1", "ready_to_confirm")], { routes: { "POST /agent/bookings/B1/confirm": async () => ({ ok: false, status: 409,
    json: async () => ({ detail: { message: "The seats or flights changed since this suggestion was made. Get a new suggestion.", problems: ["WN1136 has 1 open seats now, fewer than the party of 4."] } }) }) } });
  const p = await mount(svc);
  await p.click(p.q("[data-action=confirm]", p.rowEl("B1"))); await p.click(p.q("[data-action=confirm-panel]", p.rowEl("B1")));
  const panel = text(p.q(".detail", p.rowEl("B1")));
  assert.ok(panel.includes("changed since") && panel.includes("fewer than the party of 4") && panel.includes("Get a new suggestion"));
  assert.ok(p.rowEl("B1"));
});

test("when the service needs an API key the page asks for it, then sends it on every request", async () => {
  const svc = fakeService([row("B1", "ready_to_confirm")], { authRequired: true });
  const p = await mount(svc);
  assert.ok(p.q("input[data-input=key]") && p.qa(".row").length === 0);
  p.q("input[data-input=key]").value = "secret"; p.q("form").dispatchEvent(new p.window.Event("submit", { cancelable: true })); await settle();
  assert.equal(p.qa(".row").length, 1);
  assert.equal(svc.calls.filter((c) => c.url === "/agent/queue").pop().headers["X-API-Key"], "secret");
  assert.equal(p.storage.storm_api_key, "secret");
});

test("a wrong key is rejected with a message and asks again", async () => {
  const svc = fakeService([row("B1", "ready_to_confirm")], { authRequired: true });
  const p = await mount(svc, { storage: { getItem: (k) => (k === "storm_api_key" ? "wrong" : null), setItem() {}, removeItem() {} } });
  assert.ok(text(p.q("form")).includes("That key was not accepted."));
});

test("model and booking text is shown as text, never run as HTML", async () => {
  const evil = "<img src=x onerror=window.pwned=1><script>window.pwned=2</script>";
  const s = suggestion("ready_to_confirm", { reason: evil, warnings: [evil] });
  const p = await mount(fakeService([row("B1", null, { lead_passenger_name: evil, suggestion: s })]));
  await p.click(p.q("[data-action=toggle]", p.rowEl("B1")));
  assert.equal(p.qa("img").length, 0); assert.equal(p.window.pwned, undefined);
  assert.ok(text(p.q(".detail", p.rowEl("B1"))).includes("<img src=x"));
});

test("filters narrow the list and show counts", async () => {
  const p = await mount(fakeService([row("A", "ready_to_confirm"), row("B", "split_party_confirm"), row("C", "no_option_found"), row("D", "split_party_confirm")]));
  assert.ok(text(p.q("[data-filter=split_party_confirm]")).includes("(2)"));
  await p.click(p.q("[data-filter=split_party_confirm]"));
  assert.deepEqual(p.qa(".row").map((r) => r.dataset.booking), ["B", "D"]);
});

test("an empty queue and a failed load each say so, and the load can be retried", async () => {
  const empty = await mount(fakeService([]));
  assert.ok(text(empty.q("[data-list]")).includes("No bookings are waiting."));
  const bad = await mount(fakeService([], { routes: { "GET /agent/queue": async () => ({ ok: false, status: 500, json: async () => ({ detail: "database down" }) }) } }));
  assert.ok(text(bad.q("[role=alert]")).includes("database down") && text(bad.q("[role=alert]")).includes("Try again"));
});

test("keyboard users can reach Open and Confirm as real buttons", async () => {
  const p = await mount(fakeService([row("B1", "ready_to_confirm")]));
  for (const b of p.qa("button", p.rowEl("B1"))) assert.equal(b.tagName, "BUTTON");
  assert.equal(p.q("[data-action=confirm]", p.rowEl("B1")).getAttribute("aria-label"), "Confirm B1");
  assert.equal(p.q("[data-action=toggle]", p.rowEl("B1")).getAttribute("aria-expanded"), "false");
});

test("the tick-both-boxes warning goes away once both boxes are ticked", async () => {
  const p = await mount(fakeService([row("B1", "split_party_confirm")]));
  await p.click(p.q("[data-action=toggle]", p.rowEl("B1")));
  await p.click(p.q("[data-action=confirm-panel]", p.rowEl("B1")));
  assert.ok(p.q(".msg", p.rowEl("B1")));
  const [agreed, adult] = p.qa("input[type=checkbox]", p.rowEl("B1"));
  agreed.checked = true; agreed.dispatchEvent(new p.window.Event("change"));
  assert.ok(p.q(".msg", p.rowEl("B1")), "one box is not enough to clear it");
  adult.checked = true; adult.dispatchEvent(new p.window.Event("change"));
  assert.equal(p.q(".msg", p.rowEl("B1")), null);
  assert.ok(p.qa("input[type=checkbox]", p.rowEl("B1")).every((b) => b.hasAttribute("checked")));
});

test("the recorded message reads cleanly", async () => {
  const p = await mount(fakeService([row("B1", "ready_to_confirm")]));
  await p.click(p.q("[data-action=confirm]", p.rowEl("B1"))); await p.click(p.q("[data-action=confirm-panel]", p.rowEl("B1")));
  const live = text(p.q("[data-live]"));
  assert.ok(live.startsWith("Recorded for B1 in 3:07. This assistant does not book") && !live.includes("Recorded. "));
});

test("the opened booking shows the customer's note as plain text", async () => {
  const p = await mount(fakeService([row("B1", "split_party_confirm", { agent_note: "Party of 4 must sit together." })]));
  await p.click(p.q("[data-action=toggle]", p.rowEl("B1")));
  const dts = p.qa("dt", p.rowEl("B1")).map((d) => d.textContent);
  const i = dts.indexOf("Booking note");
  assert.ok(i >= 0 && p.qa("dd", p.rowEl("B1"))[i].textContent === "Party of 4 must sit together.");
});

test("with lazy loading, a suggestion is requested only for rows that scroll into view", async () => {
  const observed = []; let callback;
  const svc = fakeService([row("B1", null), row("B2", null), row("B3", null)]);
  const p = await mount(svc, { lazy: true, beforeStart: (w) => {
    w.IntersectionObserver = class { constructor(cb) { callback = cb; } observe(el) { observed.push(el); } unobserve() {} disconnect() {} };
  } });
  const asked = () => svc.calls.filter((c) => c.url.endsWith("/suggestion")).map((c) => c.url);
  assert.deepEqual(asked(), [], "nothing is asked for before a row is on screen");
  assert.equal(observed.length, 3);
  callback([{ isIntersecting: true, target: observed[1] }]); await settle();
  assert.deepEqual(asked(), ["/agent/bookings/B2/suggestion"]);
  assert.equal(p.rowEl("B2").dataset.status, "ready_to_confirm"); assert.equal(p.rowEl("B1").dataset.status, "pending");
});

test("a pick the model did not make offers 'Ask the model again', which asks for a fresh suggestion", async () => {
  const svc = fakeService([row("B1", null, { suggestion: suggestion("ready_to_confirm", { picked_by: "rules_fallback" }) }),
    row("B2", null, { suggestion: suggestion("ready_to_confirm", { picked_by: "model" }) })]);
  const p = await mount(svc);
  await p.click(p.q("[data-action=toggle]", p.rowEl("B2")));
  assert.equal(p.q("[data-action=ask-model]", p.rowEl("B2")), null, "a model pick has nothing to ask again");
  await p.click(p.q("[data-action=toggle]", p.rowEl("B1")));
  await p.click(p.q("[data-action=ask-model]", p.rowEl("B1")));
  const asked = svc.calls.filter((c) => c.url === "/agent/bookings/B1/suggestion").pop();
  assert.deepEqual(asked.body, { refresh: true });
});

test("a same-flight split asks about one seat apart, not about two flights", async () => {
  const s = suggestion("split_party_confirm");
  s.same_flight = true; s.flights[1].flight_no = s.flights[0].flight_no; s.flights[1].who = "the fourth passenger, in a seat apart from the other three on this same flight";
  const p = await mount(fakeService([row("B1", null, { suggestion: s })]));
  assert.ok(text(p.rowEl("B1")).includes("1 passenger, seat apart:"));
  await p.click(p.q("[data-action=toggle]", p.rowEl("B1")));
  const boxes = text(p.q(".checks", p.rowEl("B1")));
  assert.ok(boxes.includes("one passenger sits apart from the other three on the same flight") && !boxes.includes("split across two flights"));
});
