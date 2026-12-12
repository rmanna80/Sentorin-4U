// The printed operations plan: what a sergeant hands out at briefing. Laid out like the Incident
// Action Plan forms agencies already use for events (ICS 202 objectives, 203 organization,
// 204 assignment lists, 205 radio plan), filled from the saved plan. Read-only: change the plan in
// the planner, save, and print again.
(function () {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmt = (n) => Number(n || 0).toLocaleString();
  const time = (iso) => iso ? new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }) : "";
  const day = (iso) => iso ? new Date(iso + (iso.length === 10 ? "T12:00:00" : "")).toLocaleDateString([], { weekday: "long", year: "numeric", month: "long", day: "numeric" }) : "";
  const TYPE = {
    traffic: ["Traffic", "#e39b00", "square"], barricade: ["Barricade", "#7b8492", "square"], staging: ["Staging", "#6b3fa0", ""],
    dispersal: ["Dispersal", "#6b3fa0", ""], hotspot: ["Busy spot", "#c8371e", "diamond"], foot: ["Foot post", "#1f5fbf", ""],
    entry: ["Entry", "#14213d", "square"], fixed: ["Fixed", "#14213d", ""], command_post: ["Command", "#1f7a4d", "square"],
  };
  const typeOf = (t) => TYPE[t] || TYPE.fixed;
  const blank = (n = 1) => Array.from({ length: n }, () => '<span class="line"></span>').join("");

  async function get(path) {
    const r = await fetch(path, { credentials: "same-origin" });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `${r.status}`);
    return r.json();
  }

  function render(plan, settings) {
    const r = plan.result;
    const ev = plan.data.event || {};
    const s = r.summary;
    const ranks = settings.rank_titles || {};
    const sectors = r.sectors && r.sectors.length ? r.sectors : [{ id: null, name: "All posts", officers: s.posted, radio: null, first: "", last: "" }];
    const posts = r.posts;
    const closures = posts.filter((p) => p.barrier);
    const radio = r.radio;
    const status = plan.status === "approved" || plan.status === "changed"
      ? `Approved by ${esc(plan.approved_by)}, ${new Date(plan.approved_at).toLocaleString()} · revision ${plan.revision}${plan.status === "changed" ? " · <b>changed since approval</b>" : ""}`
      : plan.status === "cancelled" ? "<b>Cancelled</b>" : "<b>Draft — not approved</b>";
    const cost = r.cost || {};
    const eq = r.equipment || {};
    const head = (form, title) => `<header class="form-head"><div><b>${esc(settings.agency_name)}</b><span>${esc(ev.name || plan.name)} · ${esc(day(ev.date))}</span></div><div class="form-id"><b>${title}</b><span>${form}</span></div></header>`;
    const sig = `<div class="sign"><div>Prepared by ${blank()}</div><div>Approved by ${plan.approved_by ? `<b>${esc(plan.approved_by)}</b>` : blank()}</div><div>Date ${blank()}</div></div>`;

    // 1. Event summary and objectives (ICS 202)
    let html = `<section class="page">
      ${head("ICS 202 · event objectives", "Operations plan")}
      <h1>${esc(ev.name || plan.name)}</h1>
      <p class="when">${esc(day(ev.date))} · event ${esc(time(r.times.start))}–${esc(time(r.times.end))} · on duty ${esc(time(r.times.report))}–${esc(time(r.times.release))} (${r.times.duty_hours} h)</p>
      <p class="status">${status}</p>
      <div class="kpis">
        <div><b>${s.on_duty}</b><span>on duty at the busiest time${r.range && r.range.low !== r.range.high ? ` (${r.range.low}–${r.range.high})` : ""}</span></div>
        <div><b>${posts.filter((p) => p.officers > 0).length}</b><span>staffed posts in ${sectors.length} sector${sectors.length === 1 ? "" : "s"}</span></div>
        <div><b>${eq.closures || 0}</b><span>road closures · ${eq.block_vehicles || 0} block vehicle${eq.block_vehicles === 1 ? "" : "s"} · ${eq.barricades || 0} barricades</span></div>
        <div><b>${fmt(r.crowd.attendance)}</b><span>expected crowd (${esc(r.crowd.source)}) · ${esc(r.crowd.density_level)}</span></div>
        <div><b>${fmt(cost.total_hours)}</b><span>hours${cost.estimate != null ? ` · about $${fmt(Math.round(cost.estimate))}` : ""}</span></div>
      </div>
      <h2>Briefing for everyone on the detail</h2>
      <div class="box">${ev.notes ? esc(ev.notes).replace(/\n/g, "<br>") : blank(3)}</div>
      <h2>Objectives</h2>
      <ol class="objectives">
        <li>Keep the ${r.crowd.route_length_m ? "parade route" : "event area"} and its ${fmt(r.crowd.attendance)} people safe: every post staffed from report time until release.</li>
        ${eq.closures ? `<li>Hold ${eq.closures} road closure${eq.closures === 1 ? "" : "s"}${eq.block_vehicles ? `, ${eq.block_vehicles} with a block vehicle against vehicle intrusion` : ""}; no vehicle enters the crowd.</li>` : ""}
        <li>Keep emergency lanes open${(r.warnings || []).some((w) => /emergency access/.test(w)) ? " (hospital access noted below)" : ""}; standby at ${esc((r.station && r.station.name) || "the station")} answers calls and surges.</li>
        <li>Report incidents to command${radio ? ` on ${esc(radio.command)}` : ""}; release only when the crowd has gone.</li>
      </ol>
      <h2>Why this many</h2>
      <p>${esc(r.explanation.join(" "))}</p>
      <table class="grid"><thead><tr><th>Line</th><th class="n">People</th></tr></thead><tbody>
        ${r.breakdown.filter((b) => b.count).map((b) => `<tr><td>${esc(b.label)}<small>${esc(b.detail)}</small></td><td class="n">${b.count}</td></tr>`).join("")}
        <tr class="total"><td>Total on duty</td><td class="n">${s.on_duty}</td></tr></tbody></table>
      ${r.factors.length ? `<h2>Risk factors</h2><p>${r.factors.map((f) => `× ${f.value.toFixed(2)} ${esc(f.label)}`).join(" · ")} = ${r.combined_factor.toFixed(2)}${r.factor_capped ? " (capped)" : ""}</p>` : ""}
      ${(r.warnings || []).length ? `<h2>Check before the event</h2><ul class="checks">${r.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>` : ""}
      ${sig}
    </section>`;

    // 2. Map
    html += `<section class="page map-page" id="mapPage">${head("Map", "Posts and closures")}<div id="pmap"></div>
      <div class="legend">${Object.entries({ traffic: "Traffic post", barricade: "Barricade (B)", staging: "Staging / dispersal", hotspot: "Busy spot", foot: "Foot post" })
        .map(([t, l]) => `<span><i class="sw ${typeOf(t)[2]}" style="background:${typeOf(t)[1]}"></i>${l}</span>`).join("")}<span>Numbers: officers at the post · letters: sector</span></div></section>`;

    // 3. Organization (ICS 203)
    html += `<section class="page">${head("ICS 203 · organization", "Who is in charge")}
      <table class="grid org"><thead><tr><th>Position</th><th>Covers</th><th>Radio</th><th>Name</th></tr></thead><tbody>
      ${s.command ? `<tr><td><b>Event command</b><small>${esc(ranks.command || "Lieutenant")}</small></td><td>The whole detail</td><td>${esc(radio ? radio.command : "")}</td><td>${blank()}</td></tr>` : ""}
      ${sectors.map((sc) => `<tr><td><b>${esc(sc.name)} supervisor</b><small>${esc(ranks.supervisor || "Sergeant")}</small></td><td>${sc.officers} officers${sc.first ? `: ${esc(sc.first)}${sc.last && sc.last !== sc.first ? ` to ${esc(sc.last)}` : ""}` : ""}</td><td>${esc(sc.radio || "")}</td><td>${blank()}</td></tr>`).join("")}
      ${s.supervisors > (r.sectors || []).length && (r.sectors || []).length ? `<tr><td><b>Supervisor</b><small>${esc(ranks.supervisor || "Sergeant")}</small></td><td>Floats where needed</td><td>${esc(radio ? radio.command : "")}</td><td>${blank()}</td></tr>` : ""}
      ${s.response ? `<tr><td><b>Response team</b></td><td>${s.response} officers, mobile inside the event</td><td>${esc(radio ? radio.command : "")}</td><td>${blank()}</td></tr>` : ""}
      ${s.relief ? `<tr><td><b>Break relief</b></td><td>${s.relief} officers</td><td></td><td>${blank()}</td></tr>` : ""}
      ${s.backup_at_station ? `<tr><td><b>Standby</b></td><td>${esc((r.station && r.station.name) || "The station")}${r.station ? `, ${fmt(r.station.distance_m)} m away` : ""}: calls, surges${settings.standby_covers_breaks ? ", breaks" : ""}</td><td>${esc(radio ? radio.command : "")}</td><td>${blank()}</td></tr>` : ""}
      </tbody></table>
      <h2>Radio plan</h2>
      <table class="grid"><thead><tr><th>Channel</th><th>Used by</th></tr></thead><tbody>
      ${radio ? radio.rows.map((x) => `<tr><td><b>${esc(x.channel)}</b></td><td>${esc(x.use)}</td></tr>`).join("")
        : [["Command, supervisors and the station"], ...sectors.map((sc) => [sc.name])].map(([u]) => `<tr><td>${blank()}</td><td>${esc(u)}</td></tr>`).join("")}
      </tbody></table>
      <h2>Through the day</h2>
      <table class="grid"><thead><tr><th>Phase</th><th>From</th><th>To</th><th class="n">On duty</th></tr></thead><tbody>
      ${r.phases.map((p) => `<tr><td>${esc(p.name)}</td><td>${time(p.start)}</td><td>${time(p.end)}</td><td class="n">${p.with_supervision}</td></tr>`).join("")}</tbody></table>
      ${closures.length ? `<h2>Road closures</h2><table class="grid"><thead><tr><th>Where</th><th>Closed with</th><th>From</th><th>Until</th><th class="n">Officers</th></tr></thead><tbody>
        ${closures.map((p) => `<tr><td>${esc(p.name)}<small>Sector ${esc(p.sector || "")}</small></td><td>${esc(p.barrier)}</td><td>${time(p.report)}</td><td>${time(p.release)}</td><td class="n">${p.officers}</td></tr>`).join("")}</tbody></table>` : ""}
    </section>`;

    // 4. One assignment list per sector (ICS 204)
    sectors.forEach((sc) => {
      const list = posts.filter((p) => sc.id === null || p.sector === sc.id);
      html += `<section class="page">${head("ICS 204 · assignment list", esc(sc.name))}
        <p class="sector-line">${sc.officers} officers${sc.radio ? ` · radio <b>${esc(sc.radio)}</b>` : ""} · report ${time(r.times.report)} · supervisor <span class="inline-line"></span></p>
        <table class="grid assign"><thead><tr><th>Post</th><th class="n">Officers</th><th>On post</th><th>Instructions</th><th class="names">Assigned</th></tr></thead><tbody>
        ${list.map((p) => `<tr class="${p.officers ? "" : "quiet"}"><td><i class="sw ${typeOf(p.type)[2]}" style="background:${typeOf(p.type)[1]}"></i><b>${esc(p.name)}</b><small>${esc(typeOf(p.type)[0])}${p.barrier ? ` · ${esc(p.barrier)}` : ""} · ${p.lat.toFixed(5)}, ${p.lng.toFixed(5)}</small></td>
          <td class="n">${p.officers || "—"}</td><td class="when-cell">${time(p.report)}<br>${time(p.release)}</td>
          <td>${p.note ? `<b class="note">${esc(p.note)}</b>` : ""}<small>${esc(p.reason)}</small></td>
          <td class="names">${p.officers ? blank(p.officers) : ""}</td></tr>`).join("")}
        </tbody></table></section>`;
    });
    $("#doc").innerHTML = html;
    document.title = `${ev.name || plan.name} — operations plan`;
  }

  function drawMap(plan) {
    const r = plan.result;
    const map = L.map("pmap", { zoomControl: false, attributionControl: true, dragging: false, scrollWheelZoom: false, zoomSnap: 0.25 });
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, referrerPolicy: "strict-origin-when-cross-origin",
      attribution: "&copy; OpenStreetMap contributors" }).addTo(map);
    const all = L.featureGroup().addTo(map);
    for (const f of (plan.data.features.features || [])) {
      const k = f.properties.kind;
      if (k === "route") L.geoJSON(f, { style: { color: "#14213d", weight: 6, opacity: 0.8 } }).addTo(all);
      if (k === "area") L.geoJSON(f, { style: { color: "#1f5fbf", weight: 2, fillOpacity: 0.12 } }).addTo(all);
    }
    for (const p of r.posts) {
      const [, color, shape] = typeOf(p.type);
      const label = p.type === "barricade" ? "B" : p.officers;
      L.marker([p.lat, p.lng], { icon: L.divIcon({ className: "", iconSize: [22, 22], iconAnchor: [11, 11],
        html: `<div class="pin ${shape}" style="background:${color}"><span>${label}</span>${p.sector ? `<em>${esc(p.sector)}</em>` : ""}</div>` }) }).addTo(all);
    }
    if (all.getLayers().length) map.fitBounds(all.getBounds().pad(0.08));
    return map;
  }

  (async function start() {
    const m = location.hash.match(/^#plan-([a-z0-9]+)$/);
    try {
      if (!m) throw new Error("Open this page from a saved plan (Print operations plan).");
      const [plan, { settings }] = await Promise.all([get(`/api/plans/${m[1]}`), get("/api/settings")]);
      if (!plan.result) throw new Error("This plan has not been calculated yet. Calculate and save it first.");
      render(plan, settings);
      drawMap(plan);
      $("#toolbarNote").textContent = plan.status === "approved" ? "Approved plan, ready to print." : "This plan is not approved yet: the print says so.";
      $("#btnPrint").disabled = false;
    } catch (err) {
      $("#doc").innerHTML = `<p class="error">${esc(err.message)}</p>`;
      $("#toolbarNote").textContent = "";
    }
  })();
  $("#btnPrint").addEventListener("click", () => window.print());
  $("#optMap").addEventListener("change", (e) => document.body.classList.toggle("no-map", !e.target.checked));
  $("#optBlank").addEventListener("change", (e) => document.body.classList.toggle("no-blanks", !e.target.checked));
})();
