/* Storm rebooking: the agent page. Plain JavaScript, no build step.
 *
 * Every word about a suggestion (flights, seats, reason, warnings) comes from the rebooking service's API.
 * Nothing about a suggestion is written into this file. All text is set with textContent, never innerHTML,
 * because booking notes and model replies are untrusted.
 *
 * Flow: the list loads from /agent/queue. A row with no stored suggestion asks the service for one (that call is where
 * the model runs). Opening a booking starts the open-to-confirm clock on the server. Confirm records the agent's decision.
 */
(function (root) {
  "use strict";

  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var GENERATION_TIMEOUT_MS = 75000;
  var STATUS_HELP = {
    ready_to_confirm: "One flight for the whole party",
    split_party_confirm: "Party of 4 split: 3 together on one flight, 1 on another",
    no_option_found: "No flight met the rules"
  };

  function fmtDT(iso) { // "2026-11-19T07:20" -> "19 Nov 07:20" (local times, no time zone shift)
    var m = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/.exec(iso || "");
    return m ? parseInt(m[3], 10) + " " + MONTHS[parseInt(m[2], 10) - 1] + " " + m[4] + ":" + m[5] : String(iso || "");
  }
  function fmtDur(sec) {
    sec = Math.max(0, Math.round(sec));
    return Math.floor(sec / 60) + ":" + (sec % 60 < 10 ? "0" : "") + (sec % 60);
  }

  function start(opts) {
    opts = opts || {};
    var doc = opts.document || root.document;
    var host = opts.root || doc.getElementById("app");
    var fetchFn = opts.fetch || root.fetch.bind(root);
    var store = opts.storage || root.sessionStorage;
    var now = opts.now || function () { return Date.now(); };
    var lazy = opts.lazy !== undefined ? opts.lazy : typeof root.IntersectionObserver !== "undefined";
    var useTimers = opts.timers !== false;

    var state = {
      phase: "loading", error: "", authRequired: false, keyMessage: "",
      rows: [], waiting: 0, confirmed: 0, filter: "all",
      openId: null, info: {}, gen: {}, done: [], status: "",
      apiKey: store.getItem("storm_api_key") || "", agent: store.getItem("storm_agent") || ""
    };
    var running = 0, waitQueue = [], observer = null, tickHandle = null;

    // ---------------------------------------------------------------- small helpers
    function el(tag, attrs, kids) {
      var n = doc.createElement(tag);
      Object.keys(attrs || {}).forEach(function (k) {
        var v = attrs[k];
        if (v === undefined || v === null || v === false) return;
        if (k === "text") n.textContent = v;
        else if (k.slice(0, 2) === "on") n.addEventListener(k.slice(2), v);
        else if (k === "disabled" || k === "hidden" || k === "checked") { if (v) n.setAttribute(k, ""); }
        else n.setAttribute(k, v === true ? "" : String(v));
      });
      (kids || []).forEach(function (c) { if (c) n.appendChild(typeof c === "string" ? doc.createTextNode(c) : c); });
      return n;
    }
    function find(id) { return state.rows.filter(function (r) { return r.booking_id === id; })[0]; }
    function say(text) { state.status = text; var n = host.querySelector("[data-live]"); if (n) n.textContent = text; }

    function api(method, path, body, signal) {
      var headers = { "Accept": "application/json" };
      if (body) headers["Content-Type"] = "application/json";
      if (state.apiKey) headers["X-API-Key"] = state.apiKey;
      return fetchFn((opts.apiBase || "") + path, { method: method, headers: headers, body: body ? JSON.stringify(body) : undefined, signal: signal })
        .then(function (res) {
          return res.json().catch(function () { return {}; }).then(function (data) {
            if (!res.ok) {
              var d = data && data.detail;
              var err = new Error(typeof d === "string" ? d : (d && d.message) || ("The request failed (" + res.status + ")."));
              err.status = res.status; err.problems = (d && d.problems) || [];
              throw err;
            }
            return data;
          });
        });
    }

    // ---------------------------------------------------------------- loading
    function load() {
      state.phase = "loading"; renderAll();
      return api("GET", "/health").then(function (h) {
        state.authRequired = !!h.auth_required;
        if (state.authRequired && !state.apiKey) { state.phase = "needskey"; renderAll(); return null; }
        return api("GET", "/agent/queue").then(function (q) {
          state.rows = q.bookings; state.waiting = q.waiting; state.confirmed = q.confirmed; state.phase = "ready";
          state.rows.forEach(function (r) {
            if (r.opened_seconds_ago !== null && r.opened_seconds_ago !== undefined) {
              state.info[r.booking_id] = blankInfo(); state.info[r.booking_id].startedClient = now() - r.opened_seconds_ago * 1000;
            }
          });
          renderAll();
        });
      }).catch(function (err) {
        if (err.status === 401) { state.apiKey = ""; store.removeItem("storm_api_key"); state.authRequired = true; state.keyMessage = "That key was not accepted."; state.phase = "needskey"; }
        else { state.phase = "error"; state.error = err.message; }
        renderAll();
      });
    }
    function blankInfo() { return { startedClient: null, valid: true, problems: [], checks: { agreed: false, adult: false }, message: "", busy: false }; }

    // ---------------------------------------------------------------- suggestions (this is where the model is called)
    function queueMissing() {
      if (observer) observer.disconnect();
      if (lazy && root.IntersectionObserver) {
        observer = new root.IntersectionObserver(function (entries) {
          entries.forEach(function (e) {
            if (e.isIntersecting) { observer.unobserve(e.target); enqueue(e.target.getAttribute("data-booking")); }
          });
        }, { rootMargin: "400px" });
        host.querySelectorAll(".row[data-status=pending]").forEach(function (n) { observer.observe(n); });
      } else {
        state.rows.forEach(function (r) { if (!r.suggestion) enqueue(r.booking_id); });
      }
    }
    function enqueue(id) {
      var r = find(id);
      if (!r || r.suggestion || state.gen[id] || waitQueue.indexOf(id) >= 0) return;
      waitQueue.push(id); pump();
    }
    function pump() {
      while (running < 2 && waitQueue.length) { running++; generate(waitQueue.shift(), {}).then(function () { running--; pump(); }); }
    }
    function generate(id, body) {
      var r = find(id);
      state.gen[id] = { state: "loading" }; replaceRow(id);
      var ctrl = typeof root.AbortController !== "undefined" ? new root.AbortController() : null;
      var timer = ctrl ? root.setTimeout(function () { ctrl.abort(); }, GENERATION_TIMEOUT_MS) : null;
      return api("POST", "/agent/bookings/" + encodeURIComponent(id) + "/suggestion", body, ctrl && ctrl.signal).then(function (d) {
        r.suggestion = d.suggestion; delete state.gen[id];
        var info = state.info[id]; if (info) { info.valid = true; info.problems = []; info.message = ""; }
      }).catch(function (err) {
        state.gen[id] = { state: "error", message: err.name === "AbortError" ? "The model took longer than 75 seconds." : err.message };
      }).then(function () { if (timer) root.clearTimeout(timer); replaceRow(id); renderToolbar(); });
    }

    // ---------------------------------------------------------------- open and confirm
    function openRow(id) {
      var r = find(id);
      if (!r || !r.suggestion) return Promise.resolve();
      var prev = state.openId; state.openId = id;
      var info = state.info[id] = state.info[id] || blankInfo();
      if (prev && prev !== id) replaceRow(prev);
      replaceRow(id); focusPanel(id);
      return api("POST", "/agent/bookings/" + encodeURIComponent(id) + "/open", { agent_name: state.agent || "agent" }).then(function (d) {
        info.startedClient = now() - d.opened_seconds_ago * 1000; info.valid = d.still_valid; info.problems = d.problems; info.message = "";
      }).catch(function (err) { info.message = err.message; }).then(function () { replaceRow(id); focusPanel(id); startTick(); });
    }
    function closeRow(id) { state.openId = null; replaceRow(id); }

    function onConfirm(id) {
      var r = find(id), s = r && r.suggestion;
      if (!s || s.suggestion_status === "no_option_found") return Promise.resolve();
      var info = state.info[id];
      if (!info || info.startedClient === null) return openRow(id); // the first click opens the booking: review comes before Confirm
      if (state.openId !== id) { state.openId = id; replaceRow(id); }
      if (s.suggestion_status === "split_party_confirm" && !(info.checks.agreed && info.checks.adult)) {
        info.message = "Tick both boxes first: the customer agreed to the split, and whoever flies alone is an adult.";
        replaceRow(id); var box = host.querySelector(".row[data-booking='" + id + "'] input[type=checkbox]"); if (box) box.focus();
        return Promise.resolve();
      }
      info.busy = true; info.message = ""; replaceRow(id);
      return api("POST", "/agent/bookings/" + encodeURIComponent(id) + "/confirm", {
        suggestion_id: s.suggestion_id, agent_name: state.agent || "agent",
        customer_agreed_to_split: info.checks.agreed, lone_traveller_is_adult: info.checks.adult
      }).then(function (d) {
        state.rows = state.rows.filter(function (x) { return x.booking_id !== id; });
        state.waiting = Math.max(0, state.waiting - 1); state.confirmed += 1; state.openId = null;
        state.done.push({ booking_id: id, status: s.suggestion_status, flights: d.flights, split: d.split, seconds: d.seconds_open_to_confirm });
        delete state.info[id];
        say("Recorded for " + id + " in " + fmtDur(d.seconds_open_to_confirm) + ". " + d.message);
        renderAll();
      }).catch(function (err) {
        info.busy = false; info.message = err.message; info.problems = err.problems || [];
        if (err.problems && err.problems.length) info.valid = false;
        replaceRow(id);
      });
    }
    function checkAgain(id) { // a fresh suggestion from the service (asks the model again)
      var info = state.info[id]; if (info) { info.message = ""; }
      return generate(id, { refresh: true }).then(function () { if (state.openId === id) return openRow(id); });
    }

    function focusPanel(id) {
      var h = host.querySelector(".row[data-booking='" + id + "'] .detail h3");
      if (h && h.focus) h.focus();
    }
    function startTick() {
      if (!useTimers || tickHandle) return;
      tickHandle = root.setInterval(function () {
        var t = host.querySelector("[data-timer]"); var info = state.openId && state.info[state.openId];
        if (!t || !info || info.startedClient === null) return;
        t.textContent = "Open for " + fmtDur((now() - info.startedClient) / 1000);
      }, 1000);
    }

    // ---------------------------------------------------------------- views
    function waiverChip(r) {
      return el("span", { class: "chip chip-waiver" + (r.waiver_eligible ? "" : " off"), title: "waiver_eligible = " + r.waiver_eligible,
        text: r.waiver_eligible ? "Waiver: no fare difference" : "Not covered: fare rules apply" });
    }
    function suggestionCell(r) {
      var s = r.suggestion, g = state.gen[r.booking_id];
      if (!s && g && g.state === "error") {
        return [el("div", { class: "suggest-line" }, [el("strong", { text: "No suggestion yet. " }), g.message]),
          el("button", { type: "button", "data-action": "retry", onclick: function () { generate(r.booking_id, { refresh: true }); } , text: "Try again" }),
          el("button", { type: "button", "data-action": "rules", onclick: function () { generate(r.booking_id, { refresh: true, use_model: false }); }, text: "Use rules only" })];
      }
      if (!s) {
        return [el("div", { class: "suggest-line", "aria-busy": "true" }, [el("span", { class: "spinner" }), g ? "Getting a suggestion\u2026" : "Suggestion loads when this row is on screen\u2026"])];
      }
      var chip = el("span", { class: "chip chip-" + s.suggestion_status, title: STATUS_HELP[s.suggestion_status], text: s.suggestion_status });
      if (s.suggestion_status === "no_option_found") {
        return [el("div", { class: "suggest-line" }, [chip, "No flight met the rules."])];
      }
      var lines = s.flights.map(function (f) {
        var lead = s.suggestion_status === "split_party_confirm"
          ? (f.role === "together_group" ? f.seats_assigned + " together: " : f.seats_assigned + (s.same_flight ? " passenger, seat apart: " : " passenger: ")) : "";
        return el("div", { class: "suggest-line" }, [lead, el("strong", { text: f.flight_no }), " \u00b7 departs " + fmtDT(f.departure_datetime) +
          " \u00b7 " + f.open_seats_total + " open, " + f.open_seats_adjacent_max + " together"]);
      });
      return [el("div", { class: "suggest-line" }, [chip, waiverChip(r)])].concat(lines);
    }

    function ticked(box, info) { // keep the markup in step with the box, and drop the "tick both boxes" warning once it no longer applies
      if (box.checked) box.setAttribute("checked", ""); else box.removeAttribute("checked");
      if (info.checks.agreed && info.checks.adult && info.message) {
        info.message = ""; var m = box.closest(".detail") && box.closest(".detail").querySelector(".msg"); if (m) m.parentNode.removeChild(m);
      }
    }

    function detailPanel(r) {
      var s = r.suggestion, info = state.info[r.booking_id] || blankInfo();
      var h = el("h3", { tabindex: "-1", text: s.suggestion_status === "no_option_found" ? "No option found" : "Suggested rebooking for " + r.booking_id });
      var d = el("section", { class: "detail", id: "detail-" + r.booking_id, "aria-label": "Booking " + r.booking_id }, [h]);

      if (s.suggestion_status === "no_option_found") {
        d.appendChild(el("p", { class: "plain" }, [el("strong", { text: s.no_option.message + " " }), s.no_option.why]));
        d.appendChild(el("p", { class: "plain", text: "Next step: " + s.no_option.next_step }));
        d.appendChild(el("p", { class: "muted", text: "Nothing to confirm for this booking. It stays on the list until a flight can be found." }));
        d.appendChild(el("button", { type: "button", onclick: function () { checkAgain(r.booking_id); }, text: "Check again" }));
        return d;
      }

      if (!info.valid) {
        d.appendChild(el("div", { class: "banner error", role: "alert" }, [el("strong", { text: "The seats or flights changed since this was suggested. " }),
          el("ul", { class: "warnings" }, info.problems.map(function (p) { return el("li", { text: p }); })),
          el("button", { type: "button", onclick: function () { checkAgain(r.booking_id); }, text: "Get a new suggestion" })]));
      }
      var rowsHtml = s.flights.map(function (f) {
        return el("tr", {}, [el("td", { class: "mono", text: f.flight_no }), el("td", { title: f.departure_datetime, text: fmtDT(f.departure_datetime) }),
          el("td", { text: String(f.open_seats_total) }), el("td", { text: String(f.open_seats_adjacent_max) }), el("td", { text: f.who })]);
      });
      d.appendChild(el("table", { class: "flights" }, [
        el("thead", {}, [el("tr", {}, ["Flight", "Departs", "Open seats", "Largest block side by side", "Seated here"].map(function (t) { return el("th", { text: t }); }))]),
        el("tbody", {}, rowsHtml)]));
      var facts = el("dl", { class: "facts" }, [
        el("dt", { text: "Waiver" }), el("dd", {}, [el("span", { class: "mono", text: "waiver_eligible = " + s.waiver_eligible }), " \u2014 " + s.fare_text]),
        el("dt", { text: "Why this suggestion" }), el("dd", {}, [s.reason, el("div", { class: "muted", text: s.source }),
          s.model_error ? el("div", { class: "muted", text: "Model problem: " + s.model_error }) : null])]);
      if (r.agent_note) { facts.appendChild(el("dt", { text: "Booking note" })); facts.appendChild(el("dd", { text: r.agent_note })); }
      if (s.documentation_line) {
        facts.appendChild(el("dt", { text: "Documentation line to record" })); facts.appendChild(el("dd", { class: "mono", text: s.documentation_line + " (on every rebooked flight)" }));
      }
      d.appendChild(facts);
      if (s.warnings.length) {
        d.appendChild(el("div", {}, [el("strong", { text: "Check before confirming" }), el("ul", { class: "warnings" }, s.warnings.map(function (w) { return el("li", { text: w }); }))]));
      }
      if (s.suggestion_status === "split_party_confirm") {
        d.appendChild(el("fieldset", { class: "checks" }, [el("legend", { text: "Before confirming the split" }),
          el("label", {}, [el("input", { type: "checkbox", checked: info.checks.agreed, "data-check": "agreed", onchange: function (e) { info.checks.agreed = e.target.checked; ticked(e.target, info); } }), (s.same_flight ? " The customer has agreed that one passenger sits apart from the other three on the same flight." : " The customer has agreed to be split across two flights.")]),
          el("label", {}, [el("input", { type: "checkbox", checked: info.checks.adult, "data-check": "adult", onchange: function (e) { info.checks.adult = e.target.checked; ticked(e.target, info); } }), " Whoever flies alone is an adult (no child or lap infant travels without an adult)."])]));
      }
      d.appendChild(el("div", { class: "footer" }, [
        el("button", { type: "button", class: "primary", "data-action": "confirm-panel", disabled: info.busy || info.startedClient === null, onclick: function () { onConfirm(r.booking_id); }, text: info.busy ? "Recording\u2026" : "Confirm" }),
        el("span", { class: "timer", "data-timer": "true", text: info.startedClient === null ? "Starting the clock\u2026" : "Open for " + fmtDur((now() - info.startedClient) / 1000) }),
        s.picked_by !== "model" ? el("button", { type: "button", "data-action": "ask-model", onclick: function () { checkAgain(r.booking_id); }, text: "Ask the model again" }) : null,
        el("span", { class: "muted", text: "This only records your decision. Make the booking in Southwest's own systems." })]));
      if (info.message) d.appendChild(el("div", { class: "banner error msg", role: "alert", text: info.message }));
      return d;
    }

    function buildRow(r) {
      var s = r.suggestion, id = r.booking_id, open = state.openId === id, info = state.info[id];
      var status = s ? s.suggestion_status : "pending";
      var noOpt = status === "no_option_found";
      var confirmDisabled = !s || noOpt || (info && info.busy);
      var article = el("article", { class: "row" + (open ? " is-open" : ""), "data-booking": id, "data-status": status }, [
        el("div", { class: "row-main" }, [
          el("div", { class: "cell who" }, [el("strong", { text: id }), el("div", { text: r.lead_passenger_name }), el("div", { class: "muted", text: "Party of " + r.party_size })]),
          el("div", { class: "cell route" }, [el("div", { text: r.origin_airport + " \u2192 " + r.destination_airport }), el("div", { class: "muted", text: "Earliest " + fmtDT(r.earliest_acceptable_departure) })]),
          el("div", { class: "cell suggestion" }, suggestionCell(r)),
          el("div", { class: "cell actions" }, [
            el("button", { type: "button", "data-action": "toggle", "aria-expanded": open ? "true" : "false", "aria-controls": "detail-" + id, disabled: !s,
              onclick: function () { open ? closeRow(id) : openRow(id); }, text: open ? "Close" : "Open" }),
            el("button", { type: "button", class: "primary", "data-action": "confirm", "aria-label": "Confirm " + id, disabled: confirmDisabled,
              title: noOpt ? "Nothing to confirm: no flight met the rules" : (info && info.startedClient !== null ? "Record the agent's decision" : "Opens the booking for review; click Confirm again to record it"),
              onclick: function () { onConfirm(id); }, text: "Confirm" })])
        ])
      ]);
      if (open && s) article.appendChild(detailPanel(r));
      return article;
    }
    function replaceRow(id) {
      var old = host.querySelector(".row[data-booking='" + id + "']"), r = find(id);
      if (!old || !r) return;
      var focused = doc.activeElement && old.contains(doc.activeElement) ? doc.activeElement.getAttribute("data-action") : null;
      var fresh = buildRow(r); old.parentNode.replaceChild(fresh, old);
      if (focused) { var again = fresh.querySelector("[data-action='" + focused + "']"); if (again && !again.hasAttribute("disabled")) again.focus(); }
      if (lazy && observer && !r.suggestion && !state.gen[id]) observer.observe(fresh);
    }

    function counts() {
      var c = { all: state.rows.length, ready_to_confirm: 0, split_party_confirm: 0, no_option_found: 0, pending: 0 };
      state.rows.forEach(function (r) { c[r.suggestion ? r.suggestion.suggestion_status : "pending"]++; });
      return c;
    }
    function visibleRows() {
      return state.rows.filter(function (r) {
        var st = r.suggestion ? r.suggestion.suggestion_status : "pending";
        return state.filter === "all" || st === state.filter;
      });
    }
    function renderToolbar() {
      var old = host.querySelector("[data-toolbar]"); if (!old) return;
      old.parentNode.replaceChild(toolbar(), old);
    }
    function toolbar() {
      var c = counts();
      var filters = [["all", "All"], ["ready_to_confirm", "ready_to_confirm"], ["split_party_confirm", "split_party_confirm"], ["no_option_found", "no_option_found"], ["pending", "Waiting for suggestion"]]
        .map(function (f) {
          return el("button", { type: "button", "aria-pressed": state.filter === f[0] ? "true" : "false", "data-filter": f[0],
            onclick: function () { state.filter = f[0]; renderAll(); }, text: f[1] + " (" + c[f[0]] + ")" });
        });
      return el("div", { class: "bar filters", "data-toolbar": "true", role: "group", "aria-label": "Filter the list" }, filters);
    }
    function doneSection() {
      if (!state.done.length) return null;
      var secs = state.done.map(function (d) { return d.seconds; });
      var avg = secs.reduce(function (a, b) { return a + b; }, 0) / secs.length, max = Math.max.apply(null, secs);
      return el("section", { class: "bar", "aria-label": "Confirmed this session", style: "display:block" }, [
        el("h2", { text: "Confirmed this session (" + state.done.length + ")" }),
        el("p", { class: "muted", text: "Each time runs from opening the booking to Confirm. Accepted at: average under 7:00, none over 9:00. Average so far " + fmtDur(avg) + ", longest " + fmtDur(max) + "." }),
        el("table", { class: "done" }, [el("thead", {}, [el("tr", {}, ["Booking", "Status", "Flights", "Open to Confirm"].map(function (t) { return el("th", { text: t }); }))]),
          el("tbody", {}, state.done.map(function (d) { return el("tr", {}, [el("td", { text: d.booking_id }), el("td", {}, [el("span", { class: "chip chip-" + d.status, text: d.status })]), el("td", { text: d.flights.join(" + ") + (d.split ? " (split)" : "") }), el("td", { class: "mono", text: fmtDur(d.seconds) })]); }))])]);
    }

    function renderAll() {
      var page = el("main", { class: "page" }, [
        el("h1", { text: "Waiting bookings" }),
        el("p", { class: "muted", text: "Newest cancellation first. The assistant only suggests: Confirm records your decision, and you make the booking in Southwest's own systems." }),
        el("div", { class: "bar" }, [
          el("label", {}, ["Your name ", el("input", { type: "text", "data-input": "agent", value: state.agent, autocomplete: "off",
            onchange: function (e) { state.agent = e.target.value.trim(); store.setItem("storm_agent", state.agent); } })]),
          el("span", { class: "muted", "data-count": "true", text: state.phase === "ready" ? state.waiting + " waiting \u00b7 " + state.confirmed + " confirmed" : "" }),
          el("button", { type: "button", "data-action": "reload", onclick: function () { load(); }, text: "Reload list" })]),
        el("div", { class: "banner ok", role: "status", "aria-live": "polite", "data-live": "true", hidden: !state.status, text: state.status })
      ]);
      if (state.phase === "loading") page.appendChild(el("p", { class: "plain", "aria-busy": "true" }, [el("span", { class: "spinner" }), "Loading the waiting bookings\u2026"]));
      else if (state.phase === "needskey") {
        var input = el("input", { type: "password", "data-input": "key", autocomplete: "off", "aria-label": "API key" });
        page.appendChild(el("form", { class: "bar", onsubmit: function (e) { e.preventDefault(); state.apiKey = input.value.trim(); store.setItem("storm_api_key", state.apiKey); state.keyMessage = ""; load(); } }, [
          el("label", {}, ["API key ", input]), el("button", { type: "submit", text: "Continue" }), state.keyMessage ? el("span", { class: "muted", role: "alert", text: state.keyMessage }) : null]));
      } else if (state.phase === "error") {
        page.appendChild(el("div", { class: "banner error", role: "alert" }, [el("strong", { text: "Could not load the waiting bookings. " }), state.error, " ",
          el("button", { type: "button", onclick: function () { load(); }, text: "Try again" })]));
      } else {
        var done = doneSection(); if (done) page.appendChild(done);
        page.appendChild(toolbar());
        var list = el("div", { class: "list", "data-list": "true" });
        var rows = visibleRows();
        if (!state.rows.length) list.appendChild(el("p", { class: "plain", text: "No bookings are waiting." }));
        else if (!rows.length) list.appendChild(el("p", { class: "plain", text: "No bookings match this filter." }));
        rows.forEach(function (r) { list.appendChild(buildRow(r)); });
        page.appendChild(list);
      }
      host.textContent = ""; host.appendChild(page);
      if (state.phase === "ready") queueMissing();
    }

    renderAll(); load();
    return { state: state, reload: load, openRow: openRow, onConfirm: onConfirm, generate: generate, renderAll: renderAll };
  }

  root.StormPage = { start: start, fmtDT: fmtDT, fmtDur: fmtDur };
  if (root.document && root.STORM_AUTOSTART !== false) { start(); }
})(typeof window !== "undefined" ? window : this);
