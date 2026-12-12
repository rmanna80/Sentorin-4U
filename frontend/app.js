/* Sentorin Detail — planner screens. Plain JavaScript, no build step. */
"use strict";
{
  // ------------------------------------------------------------------ helpers
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const uid = () => Math.random().toString(36).slice(2, 10);
  const fmt = (n) => Number(n || 0).toLocaleString();
  const store = {
    get(k, d = null) { try { const v = localStorage.getItem("detail." + k); return v ? JSON.parse(v) : d; } catch { return d; } },
    set(k, v) { try { localStorage.setItem("detail." + k, JSON.stringify(v)); } catch { /* storage unavailable */ } },
    del(k) { try { localStorage.removeItem("detail." + k); } catch { /* ignore */ } },
  };

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      method: opts.method || (opts.body ? "POST" : "GET"),
      headers: opts.body ? { "Content-Type": "application/json" } : {},
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    });
    let data = null;
    try { data = await res.json(); } catch { /* empty body */ }
    if (!res.ok) {
      const d = data && data.detail;
      const err = new Error(typeof d === "string" ? d : d && d.message ? d.message
        : Array.isArray(d) ? d.map((x) => x.msg).join("; ") : `Request failed (${res.status})`);
      err.status = res.status;
      err.detail = d;
      throw err;
    }
    return data;
  }

  // When the server cannot reach OpenStreetMap's services (blocked, proxy, HTTPS scanning),
  // this browser, which already loads the map from them, asks them directly.
  async function browserFetch(url, opts = {}) {
    let res;
    try { res = await fetch(url, { referrerPolicy: "strict-origin-when-cross-origin", ...opts }); }
    catch { throw new Error("this browser could not reach it either"); }
    if (!res.ok) throw new Error(`this browser was refused too (HTTP ${res.status})`);
    return res.json();
  }

  async function geocode(q) {
    try {
      return (await api(`/api/geocode?q=${encodeURIComponent(q)}`)).results;
    } catch (serverErr) {
      const base = (state.meta && state.meta.nominatim_url) || "https://nominatim.openstreetmap.org";
      try {
        const rows = await browserFetch(`${base}/search?format=jsonv2&limit=5&q=${encodeURIComponent(q)}`);
        return rows.map((r) => ({ label: r.display_name, lat: Number(r.lat), lng: Number(r.lon), bbox: (r.boundingbox || []).map(Number) }));
      } catch (browserErr) { throw new Error(`${serverErr.message} ${browserErr.message[0].toUpperCase()}${browserErr.message.slice(1)}.`); }
    }
  }

  async function loadPlaces(fc) {
    try {
      return await api("/api/places", { body: { features: fc, event: {} } });
    } catch (err) {
      const d = err.detail;
      if (!(err.status === 502 && d && d.query)) throw err;
      $("#placesInfo").textContent = "The server can't reach the map data service; fetching it from this browser…";
      let data;
      try {
        data = await browserFetch(d.overpass_url, { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: "data=" + encodeURIComponent(d.query) });
      } catch (browserErr) { throw new Error(`${d.message} ${browserErr.message[0].toUpperCase()}${browserErr.message.slice(1)}.`); }
      return api("/api/places/import", { body: { bbox: d.bbox, elements: data.elements || [] } });
    }
  }

  let toastTimer;
  function toast(msg, error = false) {
    const t = $("#toast");
    t.textContent = msg;
    t.className = "toast" + (error ? " error" : "");
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (t.hidden = true), error ? 7000 : 3500);
  }

  function debounce(fn, ms) {
    let t;
    return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
  }

  function timeOf(iso) {
    const d = new Date(iso);
    return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  }

  // ------------------------------------------------------------------ state
  const state = {
    planId: null, status: "draft", revision: 0, tool: null, places: [], excluded: new Set(),
    result: null, stale: false, meta: null, plan: null, dirty: false, closedPlaces: [], postNotes: [],
  };

  const TYPE_STYLE = {
    traffic: { color: "#e39b00", label: "Traffic", shape: "square" },
    barricade: { color: "#7b8492", label: "Barricade", shape: "square" },
    staging: { color: "#6b3fa0", label: "Staging", shape: "" },
    dispersal: { color: "#6b3fa0", label: "Dispersal", shape: "" },
    hotspot: { color: "#c8371e", label: "Busy spot", shape: "diamond" },
    foot: { color: "#1f5fbf", label: "Foot post", shape: "" },
    entry: { color: "#14213d", label: "Entry", shape: "square" },
    fixed: { color: "#14213d", label: "Fixed", shape: "" },
    command_post: { color: "#1f7a4d", label: "Command", shape: "square" },
  };
  const PLACE_COLOR = {
    bar: "#c8371e", alcohol_shop: "#e0703a", venue: "#6b3fa0", attraction: "#1f7a4d", transit: "#1f5fbf",
    park: "#4c9a2a", school: "#e39b00", market: "#b07d12", worship: "#7b8492", food: "#d98c8c",
    hotel: "#8a94a6", hospital: "#d62b3a", emergency: "#14213d", hotspot: "#c8371e",
  };
  const STYLE = {
    area: { color: "#1f5fbf", weight: 2, fillColor: "#1f5fbf", fillOpacity: 0.12 },
    route: { color: "#14213d", weight: 7, opacity: 0.85, lineCap: "round" },
  };

  // ------------------------------------------------------------------ map
  const saved = store.get("view");
  const map = L.map("map", { zoomControl: true }).setView(saved ? saved.center : [39.5, -98.35], saved ? saved.zoom : 4);
  const streets = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19, referrerPolicy: "strict-origin-when-cross-origin", // OSM blocks tiles without a Referer
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map);
  const light = L.tileLayer("https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png", {
    maxZoom: 20, subdomains: "abcd", referrerPolicy: "strict-origin-when-cross-origin",
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors &copy; <a href="https://carto.com/attributions">CARTO</a>',
  });
  L.control.layers({ Streets: streets, Light: light }, null, { position: "bottomleft" }).addTo(map);
  L.control.scale({ position: "bottomleft", imperial: true }).addTo(map);
  map.on("moveend", () => store.set("view", { center: map.getCenter(), zoom: map.getZoom() }));

  window.detailMap = map; // used by the browser smoke test
  // While drawing or picking a spot, markers (places, results, the station) let clicks through to the map.
  function setPicking(on) { map.getContainer().classList.toggle("drawing", on); }
  const drawn = L.featureGroup().addTo(map);
  const placesLayer = L.layerGroup().addTo(map);
  const resultLayer = L.layerGroup().addTo(map);
  const reachLayer = L.layerGroup();
  map.pm.setGlobalOptions({ layerGroup: drawn, snappable: true, snapDistance: 12 });
  map.pm.setLang("en");

  function pinIcon(type, text, { planner = false, size = 26, passive = false, noted = false } = {}) {
    const st = TYPE_STYLE[type] || TYPE_STYLE.fixed;
    return L.divIcon({
      className: passive ? "passive" : "",
      html: `<div class="pin ${st.shape} ${planner ? "planner" : ""} ${noted ? "noted" : ""}" style="width:${size}px;height:${size}px;background:${st.color}"><span>${esc(text)}</span></div>`,
      iconSize: [size, size], iconAnchor: [size / 2, size / 2], popupAnchor: [0, -size / 2],
    });
  }
  function drawnIcon(props) {
    if (props.kind === "hotspot") return pinIcon("hotspot", "!", { planner: true, size: 24 });
    return pinIcon(props.post_type || "fixed", props.officers ?? 1, { planner: true, size: 28 });
  }

  // ------------------------------------------------------------------ tools
  const HINTS = {
    area: "Click to outline the area. Click the first point to finish.",
    route: "Click along the parade route from start to finish, then click the last point again to finish.",
    post: "Click where you need a post.",
    hotspot: "Click a spot that gets busy or has trouble.",
    edit: "Drag corners and markers to adjust. Click Edit shapes again when done.",
    remove: "Click a shape or marker to remove it. Click Remove again when done.",
  };

  function stopTools() {
    map.pm.disableDraw();
    if (map.pm.globalEditModeEnabled()) map.pm.disableGlobalEditMode();
    if (map.pm.globalRemovalModeEnabled()) map.pm.disableGlobalRemovalMode();
  }

  function setTool(tool) {
    const same = state.tool === tool;
    stopTools();
    state.tool = same ? null : tool;
    if (state.tool === "area") map.pm.enableDraw("Polygon", { pathOptions: STYLE.area, templineStyle: { color: "#1f5fbf" }, hintlineStyle: { color: "#1f5fbf", dashArray: "5,5" } });
    if (state.tool === "route") map.pm.enableDraw("Line", { pathOptions: STYLE.route, templineStyle: { color: "#14213d", weight: 5 }, hintlineStyle: { color: "#14213d", dashArray: "5,5" } });
    if (state.tool === "post") map.pm.enableDraw("Marker", { markerStyle: { icon: drawnIcon({ kind: "post", post_type: "fixed", officers: 1 }) }, continueDrawing: false });
    if (state.tool === "hotspot") map.pm.enableDraw("Marker", { markerStyle: { icon: drawnIcon({ kind: "hotspot" }) }, continueDrawing: false });
    if (state.tool === "edit") map.pm.enableGlobalEditMode();
    if (state.tool === "remove") map.pm.enableGlobalRemovalMode();
    updateToolUI();
  }

  function updateToolUI() {
    $$(".tool").forEach((b) => b.classList.toggle("active", b.dataset.tool === state.tool));
    setPicking(["area", "route", "post", "hotspot"].includes(state.tool));
    const hint = $("#toolHint");
    hint.hidden = !state.tool;
    hint.textContent = state.tool ? HINTS[state.tool] + " (Esc to stop)" : "";
  }

  $$(".tool").forEach((b) => b.addEventListener("click", () => setTool(b.dataset.tool)));
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && state.tool) { stopTools(); state.tool = null; updateToolUI(); }
    if (e.key === "Escape" && !$("#placeEditor").hidden) closePlaceEditor();
  });

  const DEFAULTS = {
    area: () => ({ name: "Event area", close_roads: false }),
    route: () => ({ name: "Parade route", spectator_depth_m: null }),
    post: () => ({ name: "", post_type: "fixed", officers: 1 }),
    hotspot: () => ({ name: "Hotspot", weight: 3, note: "" }),
  };

  function wireLayer(layer) {
    layer.on("pm:edit pm:dragend", () => changed({ places: true }));
    layer.on("click", () => { if (!state.tool) focusFeature(layer); });
  }

  map.on("pm:create", (e) => {
    const kind = e.shape === "Line" ? "route" : e.shape === "Marker" ? (state.tool === "hotspot" ? "hotspot" : "post") : "area";
    e.layer.feature = { type: "Feature", properties: { kind, id: uid(), ...DEFAULTS[kind]() } };
    if (e.layer.setIcon) e.layer.setIcon(drawnIcon(e.layer.feature.properties));
    wireLayer(e.layer);
    state.tool = null;
    stopTools();
    updateToolUI();
    renderFeatures();
    changed({ places: kind === "area" || kind === "route" });
  });
  map.on("pm:remove", (e) => {
    drawn.removeLayer(e.layer);
    renderFeatures();
    changed({ places: true });
  });

  function features() {
    return {
      type: "FeatureCollection",
      features: drawn.getLayers().filter((l) => l.feature).map((l) => {
        const g = l.toGeoJSON(6);
        g.properties = { ...l.feature.properties };
        return g;
      }),
    };
  }

  function loadFeatures(fc) {
    drawn.clearLayers();
    L.geoJSON(fc, {
      pointToLayer: (f, latlng) => L.marker(latlng, { icon: drawnIcon(f.properties) }),
      style: (f) => (f.properties.kind === "route" ? STYLE.route : STYLE.area),
      onEachFeature: (f, layer) => { drawn.addLayer(layer); wireLayer(layer); },
    });
    renderFeatures();
  }

  // ------------------------------------------------------------------ feature list
  const KIND_LABEL = { area: "Area", route: "Route", post: "Post", hotspot: "Hotspot" };

  function renderFeatures() {
    const list = $("#featureList");
    const layers = drawn.getLayers().filter((l) => l.feature);
    for (const l of layers) {                       // name each area and route on the map
      const p = l.feature.properties;
      if ((p.kind === "area" || p.kind === "route") && !l.getTooltip()) l.bindTooltip(esc(p.name || KIND_LABEL[p.kind]), { sticky: true });
    }
    if (!layers.length) {
      list.innerHTML = '<p class="muted">Nothing drawn yet. Find the town with the search box on the map, then pick a tool.</p>';
      return;
    }
    list.innerHTML = layers.map((l) => {
      const p = l.feature.properties;
      let extra = "";
      if (p.kind === "area") {
        extra = `<label>Crowd here <input type="number" min="0" step="50" data-prop="crowd" value="${esc(p.crowd ?? "")}" placeholder="share" title="Expected people in this area. Blank: its share of the event's crowd"></label>
          <label><input type="checkbox" data-prop="close_roads" ${p.close_roads ? "checked" : ""}> Close roads into this area</label>`;
      } else if (p.kind === "route") {
        const len = routeLength(l);
        extra = `<span class="muted">${fmt(Math.round(len))} m</span>
          <label>Crowd depth each side <input type="number" min="1" max="40" step="1" data-prop="spectator_depth_m" value="${esc(p.spectator_depth_m ?? "")}" placeholder="${esc(state.meta?.spectator_depth ?? 5)}"> m</label>`;
      } else if (p.kind === "post") {
        extra = `<label>Type <select data-prop="post_type">${["fixed", "traffic", "entry", "command_post"].map((t) => `<option value="${t}" ${p.post_type === t ? "selected" : ""}>${TYPE_STYLE[t].label}</option>`).join("")}</select></label>
          <label>Officers <input type="number" min="0" max="50" data-prop="officers" value="${esc(p.officers)}"></label>`;
      } else if (p.kind === "hotspot") {
        extra = `<label>How busy <select data-prop="weight">${[1, 2, 3, 4, 5].map((w) => `<option value="${w}" ${Number(p.weight) === w ? "selected" : ""}>${w}${w === 1 ? " (a little)" : w === 5 ? " (very)" : ""}</option>`).join("")}</select></label>`;
      }
      return `<div class="feature" data-id="${esc(p.id)}">
        <div class="feature-head"><span class="kind">${KIND_LABEL[p.kind]}</span>
          <input data-prop="name" value="${esc(p.name)}" maxlength="80" aria-label="Name" placeholder="Name">
          <button class="ghost" data-act="zoom" title="Zoom to">Show</button>
          <button class="danger" data-act="delete" title="Remove">✕</button></div>
        <div class="feature-row">${extra}</div></div>`;
    }).join("");
  }

  function routeLength(layer) {
    const pts = layer.getLatLngs();
    let d = 0;
    for (let i = 1; i < pts.length; i++) d += map.distance(pts[i - 1], pts[i]);
    return d;
  }

  function layerById(id) { return drawn.getLayers().find((l) => l.feature && l.feature.properties.id === id); }

  function focusFeature(layer) {
    const el = $(`.feature[data-id="${CSS.escape(layer.feature.properties.id)}"]`);
    if (el) { el.scrollIntoView({ behavior: "smooth", block: "center" }); el.querySelector("input")?.focus(); }
  }

  $("#featureList").addEventListener("input", (e) => {
    const card = e.target.closest(".feature");
    const prop = e.target.dataset.prop;
    if (!card || !prop) return;
    const layer = layerById(card.dataset.id);
    if (!layer) return;
    const p = layer.feature.properties;
    let v = e.target.type === "checkbox" ? e.target.checked : e.target.value;
    if (["officers", "weight", "spectator_depth_m", "crowd"].includes(prop)) v = v === "" ? null : Number(v);
    if (prop === "name" && layer.getTooltip()) layer.setTooltipContent(esc(v || KIND_LABEL[p.kind]));
    p[prop] = v;
    if (layer.setIcon && (prop === "officers" || prop === "post_type")) layer.setIcon(drawnIcon(p));
    changed({ places: false });
  });
  $("#featureList").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-act]");
    if (!btn) return;
    const layer = layerById(btn.closest(".feature").dataset.id);
    if (!layer) return;
    if (btn.dataset.act === "zoom") {
      if (layer.getBounds) map.fitBounds(layer.getBounds(), { padding: [40, 40], maxZoom: 18 });
      else map.setView(layer.getLatLng(), Math.max(map.getZoom(), 17));
    } else {
      drawn.removeLayer(layer);
      renderFeatures();
      changed({ places: true });
    }
  });

  // ------------------------------------------------------------------ event form
  const form = $("#eventForm");

  function getEvent() {
    const f = new FormData(form);
    const n = f.get("expected_attendance");
    return {
      name: f.get("name").trim(), event_type: f.get("event_type"), date: f.get("date"),
      start_time: f.get("start_time"), end_time: f.get("end_time"),
      expected_attendance: n === "" ? null : Number(n), crowd_density: f.get("crowd_density"),
      alcohol: f.get("alcohol") === "on", vip: f.get("vip") === "on",
      incident_history: f.get("incident_history"), threat_level: f.get("threat_level"),
      weather: f.get("weather"), notes: f.get("notes"),
    };
  }

  function setEvent(ev) {
    for (const el of form.elements) {
      if (!el.name || !(el.name in ev)) continue;
      if (el.type === "checkbox") el.checked = !!ev[el.name];
      else el.value = ev[el.name] ?? "";
    }
    dayInfo();
  }

  form.addEventListener("input", (e) => {
    if (e.target.name === "date") dayInfo();
    if (e.target.name === "name" && !$("#planName").value) $("#planName").placeholder = e.target.value || "Untitled plan";
    changed({ places: false });
  });

  const dayInfo = debounce(async () => {
    const d = form.elements.date.value;
    const el = $("#dayInfo");
    if (!d) { el.textContent = ""; return; }
    try {
      const r = await api(`/api/day?date=${encodeURIComponent(d)}`);
      const busy = r.high_activity || r.federal_holiday;
      el.innerHTML = esc(r.weekday) + (busy ? ` · <b>${esc(busy)}</b>${r.high_activity ? " — a high-activity day" : " — federal holiday"}` : "");
    } catch { el.textContent = ""; }
  }, 250);

  $("#btnForecast").addEventListener("click", async () => {
    const ev = getEvent();
    const fc = features();
    const info = $("#forecastInfo");
    if (!fc.features.length) return toast("Draw the area or route first, so the forecast is for the right place.", true);
    if (!ev.date) return toast("Set the date first.", true);
    const c = drawn.getBounds().getCenter();
    info.textContent = "Checking the National Weather Service…";
    try {
      const w = await api(`/api/weather?lat=${c.lat}&lng=${c.lng}&date=${ev.date}&start_time=${ev.start_time}&end_time=${ev.end_time}`);
      form.elements.weather.value = w.category;
      info.textContent = `${w.summary} · ${w.min_temp_f}–${w.max_temp_f}°F · ${w.precip_chance}% rain` + (w.alerts.length ? ` · ALERT: ${w.alerts.join(", ")}` : "");
      changed({ places: false });
    } catch (err) { info.textContent = err.message; }
  });

  // ------------------------------------------------------------------ places
  const fetchPlaces = debounce(async () => {
    const fc = features();
    const hasShape = fc.features.some((f) => f.properties.kind === "area" || f.properties.kind === "route");
    const info = $("#placesInfo");
    if (!hasShape) { state.places = []; state.closedPlaces = []; renderPlaces(); info.textContent = "Draw an area or route to look up places."; state.placesBusy = false; return; }
    info.textContent = "Looking up places and roads…";
    try {
      const r = await loadPlaces(fc);
      state.places = r.venues;
      state.closedPlaces = r.closed || [];
      const from = r.source === "fixture" ? "the test map" : String(r.source).includes("browser") ? "OpenStreetMap (fetched by this browser)" : "OpenStreetMap";
      info.textContent = `${r.venues.length} places and ${r.roads} road segments from ${from}. Only places near the drawing affect the plan.`;
      renderPlaces();
    } catch (err) {
      info.textContent = err.message + " You can still calculate; mark busy places and traffic posts by hand.";
    } finally {
      state.placesBusy = false;
    }
  }, 700);

  function refreshPlaces() {
    state.placesBusy = true;
    fetchPlaces();
  }

  function renderPlaces() {
    placesLayer.clearLayers();
    const groups = {};
    for (const p of state.places) (groups[p.label] = groups[p.label] || []).push(p);
    const tag = (p) => p.source !== "department" ? "" : p.replaces ? ' <span class="ptag">corrected</span>' : ' <span class="ptag">added</span>';
    $("#placesList").innerHTML = Object.entries(groups).sort((a, b) => b[1].length - a[1].length).map(([label, items]) => {
      const color = PLACE_COLOR[items[0].category] || "#888";
      const open = ["bar", "venue", "transit"].includes(items[0].category) || items.some((p) => p.source === "department");
      return `<details class="place-group" ${open ? "open" : ""}>
        <summary><span class="dot" style="background:${color}"></span>${esc(label)} <span class="muted">(${items.length})</span></summary>
        <ul>${items.map((p) => `<li><label><input type="checkbox" data-place="${esc(p.id)}" ${state.excluded.has(p.id) ? "" : "checked"}>${esc(p.name || "(no name)")}${tag(p)}</label><button type="button" class="link" data-edit="${esc(p.id)}">Edit</button></li>`).join("")}</ul>
      </details>`;
    }).join("") + (state.closedPlaces.length ? `<p class="muted closed-list">Marked closed: ${state.closedPlaces.map((c) =>
      `${esc(c.name)} <button type="button" class="link" data-reopen="${esc(c.library_id)}">reopen</button>`).join(", ")}</p>` : "");
    for (const p of state.places) {
      const off = state.excluded.has(p.id);
      L.marker([p.lat, p.lng], {
        pmIgnore: true, interactive: true,
        icon: L.divIcon({ className: "passive", html: `<div class="pdot ${off ? "off" : ""} ${p.source === "department" ? "dept" : ""}" style="background:${PLACE_COLOR[p.category] || "#888"}"></div>`, iconSize: [12, 12], iconAnchor: [6, 6] }),
      }).bindTooltip(`${esc(p.name || "(no name)")} — ${esc(p.label)}${p.source === "department" ? (p.replaces ? " (corrected by the department)" : " (added by the department)") : ""}${off ? " (switched off for this plan)" : ""}`)
        .on("click", () => openPlaceEditor({ place: p })).addTo(placesLayer);
    }
  }

  $("#placesList").addEventListener("change", (e) => {
    const id = e.target.dataset.place;
    if (!id) return;
    if (e.target.checked) state.excluded.delete(id); else state.excluded.add(id);
    renderPlaces();
    changed({ places: false });
  });
  $("#placesList").addEventListener("click", async (e) => {
    const edit = e.target.dataset.edit;
    const reopen = e.target.dataset.reopen;
    if (edit) openPlaceEditor({ place: state.places.find((p) => p.id === edit) });
    if (reopen) {
      try { await api(`/api/library/places/${reopen}`, { method: "DELETE" }); toast("Reopened: the map's place counts again."); placesChanged(); }
      catch (err) { toast(err.message, true); }
    }
  });

  // ------------------------------------------------------------------ the department's places
  // A place OpenStreetMap is missing (a new bar, a venue, a building that draws crowds), or a fix to one it
  // has (wrong name, a restaurant that is a bar at night, closed for good). Saved for the whole department:
  // every plan after this one sees it.
  let editorMarker = null;

  function placesChanged() {
    closePlaceEditor();
    refreshPlaces();
    if (state.result) { state.stale = true; $("#staleNote").hidden = false; }
  }

  function closePlaceEditor() {
    $("#placeEditor").hidden = true;
    $("#placeEditor").innerHTML = "";
    if (editorMarker) { editorMarker.remove(); editorMarker = null; }
  }

  $("#btnAddPlace").addEventListener("click", () => {
    stopTools(); state.tool = null; updateToolUI();
    closePlaceEditor();
    const hint = $("#toolHint");
    hint.hidden = false;
    hint.textContent = "Click where the place is (Esc to stop).";
    setPicking(true);
    const cancel = (ev) => { if (ev.key === "Escape") { hint.hidden = true; setPicking(false); map.off("click", pick); document.removeEventListener("keydown", cancel); } };
    const pick = (ev) => { hint.hidden = true; setPicking(false); document.removeEventListener("keydown", cancel); openPlaceEditor({ latlng: ev.latlng }); };
    map.once("click", pick);
    document.addEventListener("keydown", cancel);
  });

  function openPlaceEditor({ place = null, latlng = null }) {
    closePlaceEditor();
    const own = place && place.source === "department";
    const fromMap = place && !own;
    const correction = own && place.replaces;
    const pos = latlng || L.latLng(place.lat, place.lng);
    const kinds = (state.meta && state.meta.place_kinds) || [];
    const current = place ? place.category : "bar";
    const box = $("#placeEditor");
    box.innerHTML = `<form class="place-form" autocomplete="off">
      <b>${place ? (fromMap ? "Correct this map place" : correction ? "Edit your correction" : "Edit your place") : "Add a missing place"}</b>
      <p class="muted">${fromMap ? "From OpenStreetMap. Your fix is saved for every plan." : "Saved for the whole department: every plan sees it."} Drag the marker to move it.</p>
      <label>Name<input name="name" maxlength="80" required value="${esc(place ? place.name : "")}" placeholder="e.g. Murphy's Pub"></label>
      <label>What it is<select name="category">${kinds.map((k) => `<option value="${k.value}" ${k.value === current ? "selected" : ""}>${esc(k.label)}</option>`).join("")}
        ${fromMap || correction ? `<option value="closed">Closed for good: ignore it</option>` : ""}</select></label>
      <label>Note<input name="note" maxlength="300" value="${esc(place && place.note || "")}" placeholder="optional: busy on game nights"></label>
      <div class="row"><button type="submit" class="small">Save</button><button type="button" class="ghost small" data-act="cancel">Cancel</button>
        ${own ? `<button type="button" class="danger small" data-act="delete">${correction ? "Undo correction" : "Delete place"}</button>` : ""}</div>
    </form>`;
    box.hidden = false;
    editorMarker = L.marker(pos, { draggable: true, pmIgnore: true, zIndexOffset: 1000,
      icon: L.divIcon({ className: "", html: '<div class="pin diamond planner" style="width:22px;height:22px;background:#c8371e"><span>+</span></div>', iconSize: [22, 22], iconAnchor: [11, 11] }) }).addTo(map);
    box.scrollIntoView({ behavior: "smooth", block: "center" });
    const form = box.querySelector("form");
    form.elements.name.focus();
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const ll = editorMarker.getLatLng();
      const body = { name: form.elements.name.value.trim(), category: form.elements.category.value,
        lat: Number(ll.lat.toFixed(6)), lng: Number(ll.lng.toFixed(6)), note: form.elements.note.value.trim(),
        replaces: fromMap ? place.id : (correction ? place.replaces : null) };
      try {
        if (own) await api(`/api/library/places/${place.library_id}`, { method: "PUT", body });
        else await api("/api/library/places", { body });
        toast(body.category === "closed" ? `${body.name} is marked closed for every plan.` : `${body.name} saved for every plan.`);
        placesChanged();
      } catch (err) { toast(err.message, true); }
    });
    box.querySelector('[data-act="cancel"]').addEventListener("click", closePlaceEditor);
    box.querySelector('[data-act="delete"]')?.addEventListener("click", async () => {
      try { await api(`/api/library/places/${place.library_id}`, { method: "DELETE" }); toast(correction ? "Correction undone." : "Place deleted."); placesChanged(); }
      catch (err) { toast(err.message, true); }
    });
  }

  // ------------------------------------------------------------------ change tracking
  function changed({ places }) {
    state.dirty = true;
    if (state.result) { state.stale = true; $("#staleNote").hidden = false; }
    if (places) refreshPlaces();
    saveDraft();
  }

  const saveDraft = debounce(() => {
    store.set("draft", { planId: state.planId, name: $("#planName").value, features: features(), event: getEvent(), excluded: [...state.excluded], postNotes: state.postNotes });
  }, 400);

  $("#planName").addEventListener("input", () => { state.dirty = true; saveDraft(); });

  // ------------------------------------------------------------------ calculate
  $("#btnCalc").addEventListener("click", calculate);

  async function calculate() {
    const fc = features();
    if (!fc.features.some((f) => ["area", "route"].includes(f.properties.kind))) return toast("Draw an event area or a parade route first.", true);
    const ev = getEvent();
    if (!ev.date || !ev.start_time || !ev.end_time) return toast("Set the date, start and end time.", true);
    const btn = $("#btnCalc");
    btn.disabled = true;
    btn.textContent = "Looking up places…";
    for (let i = 0; i < 150 && state.placesBusy; i++) await new Promise((r) => setTimeout(r, 200));
    btn.textContent = "Calculating…";
    try {
      state.result = await api("/api/compute", { body: { features: fc, event: ev, excluded_venues: [...state.excluded], post_notes: state.postNotes } });
      state.stale = false;
      $("#staleNote").hidden = true;
      renderResult();
      $("#resultBlock").scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "Calculate staffing";
    }
  }

  function renderResult() {
    const r = state.result;
    $("#resultBlock").hidden = !r;
    $("#approveBlock").hidden = !r;
    resultLayer.clearLayers();
    reachLayer.clearLayers();
    if (!r) { $("#mapCard").hidden = true; return; }
    const s = r.summary;
    const range = r.range && (r.range.low !== r.range.high)
      ? `${r.range.low}–${r.range.high} for crowds of ${fmt(r.range.attendance_low)}–${fmt(r.range.attendance_high)}`
      : r.range ? `Holds from ${fmt(r.range.attendance_low)} to ${fmt(r.range.attendance_high)} people` : "";
    const rows = r.breakdown.map((b) => `<tr><td>${esc(b.label)}<span class="detail">${esc(b.detail)}</span></td><td class="n">${b.count}</td></tr>`).join("");
    const base = state.meta ? state.meta.attendees_per_officer : null;
    const c = r.crowd;
    const eq = r.equipment || {};
    const cost = r.cost || {};
    const postRow = (p, i) => {
      const st = TYPE_STYLE[p.type] || TYPE_STYLE.fixed;
      return `<li data-post="${i}"><span class="tag" style="background:${st.color}">${st.label}</span><span>${esc(p.name)}<br><span class="muted">${timeOf(p.report)}–${timeOf(p.release)}${p.barrier === "block vehicle" ? " · block vehicle" : ""}</span>${p.note ? `<span class="pnote">${esc(p.note)}</span>` : ""}</span><span class="n">${p.officers}</span>${p.officers > 0 ? `<button type="button" class="link note-btn" data-note="${i}">${p.note ? "Edit note" : "Add note"}</button>` : "<span></span>"}</li>`;
    };
    const indexed = r.posts.map((p, i) => [p, i]);
    const group = (list) => {
      const staffed = list.filter(([p]) => p.officers > 0);
      const quiet = list.filter(([p]) => p.officers <= 0);
      return `<ul class="posts">${staffed.map(([p, i]) => postRow(p, i)).join("")}</ul>`
        + (quiet.length ? `<details class="quiet-posts"><summary>${quiet.length} barricaded street${quiet.length === 1 ? "" : "s"} (no officer; watched by a post nearby)</summary><ul class="posts">${quiet.map(([p, i]) => postRow(p, i)).join("")}</ul></details>` : "");
    };
    const sectors = r.sectors || [];
    const postsHtml = sectors.length
      ? sectors.map((sc) => `<div class="sector"><div class="sector-head"><b>${esc(sc.name)}</b><span>${sc.officers} officer${sc.officers === 1 ? "" : "s"} · 1 supervisor${sc.radio ? ` · radio ${esc(sc.radio)}` : ""}</span></div>${group(indexed.filter(([p]) => p.sector === sc.id))}</div>`).join("")
        + group(indexed.filter(([p]) => !p.sector))
      : group(indexed);
    $("#result").innerHTML = `
      <div class="headline"><div class="big">${s.on_duty}</div>
        <div class="what">people on duty at the busiest time</div>
        <div class="range">${esc(range)}${s.shifts > 1 ? ` · ${s.people_needed} people across ${s.shifts} shifts` : ""}</div></div>
      <p class="driver">${esc(r.explanation[0])}</p>
      <table class="breakdown"><tbody>${rows}<tr class="total"><td>Total on duty</td><td class="n">${s.on_duty}</td></tr></tbody></table>
      <div class="sub">Crowd</div>
      <p class="facts">${fmt(c.attendance)} expected (${c.source}) · ${esc(c.density_level)} crowd · ${c.people_per_m2} people/m² of ${fmt(c.standing_area_m2)} m² standing room${c.route_length_m ? ` · ${fmt(c.route_length_m)} m of route` : ""}.
        ${(c.zones || []).length > 1 ? `By place: ${c.zones.map((z) => `${esc(z.name)} ${fmt(z.crowd)} (${esc(z.density_level)}${z.given ? ", own figure" : ""})`).join(" · ")}.` : ""}
        Each officer watches about ${r.coverage.radius_m} m${r.coverage.risk_reach < 0.999 ? " (closer together because of the risk factors)" : ""}.
        ${c.capacity && c.capacity.at_2 ? `Room for about ${fmt(c.capacity.at_2)} at 2 people per m² (Jacobs method).` : ""}</p>
      ${eq.closures ? `<div class="sub">Road closures</div><p class="facts">${eq.closures} closure${eq.closures === 1 ? "" : "s"}: ${eq.block_vehicles ? `<b>${eq.block_vehicles} block vehicle${eq.block_vehicles === 1 ? "" : "s"}</b> (DPW truck, plow or water-filled barrier) at ${esc({ major: "the major roads", route: "every closure on the route and the major roads", all: "every closure", none: "" }[eq.level])}${eq.raised_for_threat ? " (raised for the threat level)" : ""}` : "barricades only"}${eq.barricades ? ` · ${fmt(eq.barricades)} barricades` : ""}.</p>` : ""}
      ${cost.total_hours ? `<div class="sub">Hours${cost.estimate != null ? " and cost" : ""}</div><p class="facts">${fmt(cost.hours.officer)} officer, ${fmt(cost.hours.supervisor)} supervisor${cost.hours.command ? `, ${fmt(cost.hours.command)} command` : ""} hours = <b>${fmt(cost.total_hours)} hours</b>${cost.estimate != null ? ` · about <b>$${fmt(Math.round(cost.estimate))}</b>` : " · enter hourly rates in Settings for a cost estimate"}${cost.minimum_hours ? ` (at least ${cost.minimum_hours} h a person)` : ""}.</p>` : ""}
      <div class="sub">Risk factors</div>
      <p class="facts" style="margin-bottom:6px">They bring officers closer together${r.coverage.area ? " and set how many foot posts an event area gets" : ""}. For comparison, a flat 1 officer per ${fmt(base || 500)} people would call for ${fmt(c.ratio_reference)}.</p>
      <ul class="factors">${r.factors.length ? r.factors.map((f) => `<li><span class="x">× ${f.value.toFixed(2)}</span><span>${esc(f.label)}</span></li>`).join("") + `<li><span class="x">= ${r.combined_factor.toFixed(2)}</span><span>combined${r.factor_capped ? " (capped)" : ""}</span></li>` : '<li class="muted">None: an ordinary day and event.</li>'}</ul>
      ${r.explanation.length > 1 ? `<p class="facts" style="margin-top:8px">${esc(r.explanation.slice(1).filter((x) => !x.startsWith("Closures:")).join(" "))}</p>` : ""}
      <div class="sub">Through the day</div>
      <div class="phases">${r.phases.map((p) => `<div class="phase"><b>${p.with_supervision}</b>${esc(p.name)}<br><span class="muted">${timeOf(p.start)}–${timeOf(p.end)}</span></div>`).join("")}</div>
      ${r.warnings.length ? `<div class="sub">Check</div><ul class="warnings">${r.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>` : ""}
      <div class="sub">Posts (${r.posts.length}) — click one to find it, or add a note for the officers posted there</div>
      ${(r.unmatched_notes || []).length ? `<div class="lost-notes"><b>Notes that lost their post</b><span class="muted">The plan changed and these posts are gone. Move each note to a post, or delete it.</span>
        ${r.unmatched_notes.map((n) => `<div class="lost"><span>${esc(n.text)}<br><span class="muted">was at ${esc(n.name || "a post")}</span></span>
          <select data-move="${esc(n.key)}" aria-label="Move this note to a post"><option value="">Move to…</option>${r.posts.map((p, i) => p.officers > 0 && !p.note ? `<option value="${i}">${esc(p.name)}</option>` : "").join("")}</select>
          <button type="button" class="link" data-drop="${esc(n.key)}">Delete</button></div>`).join("")}</div>` : ""}
      ${postsHtml}
      <div class="sub">Print and share</div>
      <div class="row exports"><button class="small" id="btnPrint">Print operations plan</button>
        <button class="ghost small" data-export="kml" title="Google Earth, ArcGIS Field Maps, ATAK / iTAK / WinTAK">Map for field apps (KML)</button>
        <button class="ghost small" data-export="csv">Assignments (CSV)</button>
        <button class="ghost small" data-export="geojson">GeoJSON</button>
        <button class="ghost small" data-export="kml" data-public="1" title="Route, areas and road closures only: no officer posts">Public road-closure map</button></div>`;
    $("#btnPrint").addEventListener("click", () => withSavedPlan((id) => window.open(`/print#plan-${id}`, "_blank")));
    $$("#result [data-export]").forEach((b) => b.addEventListener("click", () => withSavedPlan((id) => {
      const a = document.createElement("a");
      a.href = `/api/plans/${id}/export?format=${b.dataset.export}${b.dataset.public ? "&public=true" : ""}`;
      a.download = "";
      document.body.appendChild(a);
      a.click();
      a.remove();
    })));

    const markers = [];
    r.posts.forEach((p, i) => {
      const st = TYPE_STYLE[p.type] || TYPE_STYLE.fixed;
      const label = p.type === "barricade" ? "B" : p.officers;
      const m = L.marker([p.lat, p.lng], { icon: pinIcon(p.type, label, { planner: p.source === "planner", passive: true, noted: !!p.note }), pmIgnore: true, zIndexOffset: 500 })
        .bindPopup(`<b>${esc(p.name)}</b><br>${esc(st.label)} · ${p.officers} officer${p.officers === 1 ? "" : "s"}${p.added ? ` (incl. ${p.added} for crowd size)` : ""}${p.sector ? ` · Sector ${esc(p.sector)}` : ""}${p.barrier ? ` · ${esc(p.barrier)}` : ""}<br>${esc(p.reason)}<br><span class="muted">Report ${timeOf(p.report)} · release ${timeOf(p.release)}</span>`
          + (p.note ? `<span class="pnote">${esc(p.note)}</span>` : "")
          + (p.officers > 0 ? `<div class="popup-actions"><button type="button" class="small ghost" data-note-popup="${i}">${p.note ? "Edit note" : "Add note"}</button>`
            + (p.source !== "planner" ? `<button type="button" class="small keep" data-keep="${i}">Keep as my post</button>` : "") + "</div>" : ""));
      m.addTo(resultLayer);
      markers.push(m);
      if (p.radius_m > 0) L.circle([p.lat, p.lng], { radius: p.radius_m, color: st.color, weight: 1, dashArray: "4,4", fillOpacity: 0.05, pmIgnore: true, interactive: false }).addTo(reachLayer);
    });
    $$("#result .posts li").forEach((li) => li.addEventListener("click", (e) => {
      if (e.target.closest("[data-note], .note-editor") || li.classList.contains("note-editor") || !li.dataset.post) return;
      const i = Number(li.dataset.post);
      map.setView([r.posts[i].lat, r.posts[i].lng], Math.max(map.getZoom(), 17));
      markers[i].openPopup();
    }));
    const card = $("#mapCard");
    card.hidden = false;
    card.innerHTML = `<b>${s.on_duty}</b><span>on duty${r.range && r.range.low !== r.range.high ? ` · ${r.range.low}–${r.range.high}` : ""}</span>`;
    renderApprove();
  }

  // A calculated post the commander wants fixed: it becomes the planner's own post (stays put, can be
  // dragged with Edit shapes, officers editable) and the next calculation plans around it.
  map.on("popupopen", (e) => {
    const el = e.popup.getElement();
    const b = el && el.querySelector("[data-keep]");
    if (b) b.addEventListener("click", () => { keepPost(Number(b.dataset.keep)); map.closePopup(); });
    const n = el && el.querySelector("[data-note-popup]");
    if (n) n.addEventListener("click", () => { map.closePopup(); openNoteEditor(Number(n.dataset.notePopup)); });
  });

  // ------------------------------------------------------------------ notes for the officers at a post
  // The sergeant's instructions ("watch the side door of Murphy's at closing"). Saved with the plan by
  // where the post stands; after each calculation the server puts every note back on its post
  // (backend/detail/notes.py). Approving sends them to Muster at the start of each officer's shift note.
  $("#result").addEventListener("click", (e) => {
    const add = e.target.closest("[data-note]");
    const drop = e.target.closest("[data-drop]");
    if (add) { e.stopPropagation(); openNoteEditor(Number(add.dataset.note)); }
    if (drop) {
      state.postNotes = state.postNotes.filter((n) => n.key !== drop.dataset.drop);
      state.result.unmatched_notes = (state.result.unmatched_notes || []).filter((n) => n.key !== drop.dataset.drop);
      notesChanged("Note deleted.");
    }
  });
  $("#result").addEventListener("change", (e) => {
    const key = e.target.dataset.move;
    if (!key || e.target.value === "") return;
    const p = state.result.posts[Number(e.target.value)];
    const n = state.postNotes.find((x) => x.key === key);
    if (!n || !p) return;
    Object.assign(n, { post_id: p.id, type: p.type, lat: p.lat, lng: p.lng, name: p.name.slice(0, 80) });
    p.note = n.text;
    p.note_key = n.key;
    state.result.unmatched_notes = state.result.unmatched_notes.filter((x) => x.key !== key);
    notesChanged(`Note moved to ${p.name}.`);
  });

  function openNoteEditor(i) {
    $$("#result .note-editor").forEach((el) => el.remove());
    const p = state.result.posts[i];
    const li = $(`#result .posts li[data-post="${i}"]`);
    if (!p || !li) return;
    li.insertAdjacentHTML("afterend", `<li class="note-editor"><label>Note for the ${p.officers === 1 ? "officer" : `${p.officers} officers`} at ${esc(p.name)}
        <textarea maxlength="500" rows="3" placeholder="e.g. Watch the side door of Murphy's at closing. Keep the fire lane on Erie St clear.">${esc(p.note || "")}</textarea></label>
      <span class="muted">Goes on their shift in Muster and on the printed plan.</span>
      <div class="row"><button type="button" class="small" data-act="save">Save note</button><button type="button" class="ghost small" data-act="cancel">Cancel</button>
      ${p.note ? '<button type="button" class="danger small" data-act="remove">Remove note</button>' : ""}</div></li>`);
    const ed = li.nextElementSibling;
    const box = ed.querySelector("textarea");
    ed.scrollIntoView({ behavior: "smooth", block: "center" });
    box.focus();
    ed.querySelector('[data-act="save"]').addEventListener("click", () => setNote(i, box.value));
    ed.querySelector('[data-act="cancel"]').addEventListener("click", () => ed.remove());
    ed.querySelector('[data-act="remove"]')?.addEventListener("click", () => setNote(i, ""));
  }

  function setNote(i, raw) {
    const p = state.result.posts[i];
    const text = raw.trim().slice(0, 500);
    const n = p.note_key && state.postNotes.find((x) => x.key === p.note_key);
    if (!text) {
      if (n) state.postNotes = state.postNotes.filter((x) => x !== n);
      p.note = p.note_key = null;
      return notesChanged("Note removed.");
    }
    const where = { post_id: p.id, type: p.type, lat: p.lat, lng: p.lng, name: p.name.slice(0, 80), text };
    if (n) Object.assign(n, where);
    else { const fresh = { key: uid(), ...where }; state.postNotes.push(fresh); p.note_key = fresh.key; }
    p.note = text;
    notesChanged(["approved", "changed"].includes(state.status)
      ? "Note saved. Save the plan, then approve again to send it to Muster."
      : "Note saved. Save the plan to keep it.");
  }

  function notesChanged(message) {
    state.dirty = true;
    saveDraft();
    renderResult();
    if (message) toast(message);
  }

  async function withSavedPlan(then) {
    try {
      if (!state.planId || state.dirty) await save({ quiet: true });
      if (state.stale) return toast("Recalculate first: the inputs changed since the last calculation.", true);
      then(state.planId);
    } catch { /* save() already said why */ }
  }

  function keepPost(i) {
    const p = state.result.posts[i];
    const type = { traffic: "traffic", entry: "entry", command_post: "command_post" }[p.type] || "fixed";
    const props = { kind: "post", id: uid(), name: p.name.replace(/^Foot post \d+ — /, "").slice(0, 80), post_type: type, officers: p.officers };
    const layer = L.marker([p.lat, p.lng], { icon: drawnIcon(props) });
    layer.feature = { type: "Feature", properties: props };
    drawn.addLayer(layer);
    wireLayer(layer);
    renderFeatures();
    changed({ places: false });
    toast("Now your post: it stays put. Drag it with Edit shapes or change its officers, then recalculate.");
  }

  $("#reachToggle").addEventListener("change", (e) => (e.target.checked ? reachLayer.addTo(map) : reachLayer.remove()));

  // ------------------------------------------------------------------ approve & Muster
  const STATUS_TEXT = { draft: "Draft", approved: "Approved", changed: "Changed since approval", cancelled: "Cancelled" };

  function renderStatus() {
    const chip = $("#statusChip");
    chip.textContent = STATUS_TEXT[state.status] + (state.revision ? ` · rev ${state.revision}` : "");
    chip.className = "chip " + state.status;
  }

  function renderApprove() {
    renderStatus();
    const p = state.plan;
    const m = state.meta ? state.meta.muster : { pull_enabled: false, webhook_enabled: false };
    const conn = m.pull_enabled || m.webhook_enabled
      ? `<span class="ok">Connected</span>: ${[m.pull_enabled ? "Muster pulls approved plans" : "", m.webhook_enabled ? "approvals are pushed to Muster" : ""].filter(Boolean).join(" and ")}.`
      : `<span class="bad">Not connected</span>. Approved plans are kept here until the Muster connection is set up (see the README).`;
    let status = "";
    if (state.status === "approved") status = `Approved by ${esc(p.approved_by)} on ${new Date(p.approved_at).toLocaleString()}.`;
    if (state.status === "changed") status = `Changed since ${esc(p.approved_by)} approved revision ${state.revision}. Muster still has the approved version until you approve again.`;
    if (state.status === "cancelled") status = "Cancelled. Muster has been told to release the shifts.";
    const fill = p && p.muster_fill;
    const pct = fill && fill.required_total ? Math.round((fill.filled_total / fill.required_total) * 100) : 0;
    const last = p && p.deliveries && p.deliveries[0];
    const after = p && p.after_action;
    $("#approveBody").innerHTML = `
      <p class="status-line">${conn}</p>
      ${status ? `<p class="status-line">${status}</p>` : ""}
      ${fill ? `<div class="fill"><span><b>${fill.filled_total} of ${fill.required_total}</b> slots filled in Muster${fill.overtime_hours != null ? ` · ${fmt(fill.overtime_hours)} overtime hours` : ""}${fill.overtime_cost != null ? ` · $${fmt(fill.overtime_cost)}` : ""}${fill.stale ? " · (for an older revision)" : ""}</span>
        <div class="meter"><span style="width:${pct}%"></span></div><span class="muted">Reported ${new Date(fill.received_at).toLocaleString()}</span></div>` : ""}
      ${last ? `<p class="status-line">Last push to Muster: <span class="${last.ok ? "ok" : "bad"}">${last.ok ? "delivered" : "failed"}</span> ${new Date(last.created_at).toLocaleString()}${last.error ? ` — ${esc(last.error)}` : ""} ${m.webhook_enabled ? '<button class="ghost small" id="btnResend">Send again</button>' : ""}</p>` : ""}
      ${state.status !== "cancelled" ? `<div class="row"><input id="approvedBy" placeholder="Approved by (name and rank)" maxlength="80" value="${esc(store.get("approvedBy", ""))}">
        <button class="primary" id="btnApprove">${state.status === "draft" ? "Approve and send" : "Approve this version"}</button></div>` : ""}
      <div class="row">
        ${state.planId ? '<button class="ghost small" id="btnPayload">See what Muster receives</button>' : ""}
        ${state.planId && ["approved", "changed"].includes(state.status) ? '<button class="danger small" id="btnCancel">Cancel plan</button>' : ""}
      </div>
      ${after ? `<p class="muted">After-action recorded: ${esc(after.staffing.replace("_", " "))}${after.officers_used != null ? `, ${after.officers_used} officers used` : ""}.</p>` : ""}`;
    $("#afterBlock").hidden = !(state.planId && ["approved", "changed"].includes(state.status));
    $("#btnApprove")?.addEventListener("click", approve);
    $("#btnPayload")?.addEventListener("click", showPayload);
    $("#btnResend")?.addEventListener("click", async () => {
      try { await api(`/api/plans/${state.planId}/resend`, { method: "POST" }); await openPlan(state.planId, { keepView: true }); toast("Sent to Muster again."); } catch (err) { toast(err.message, true); }
    });
    const cancelBtn = $("#btnCancel");
    cancelBtn?.addEventListener("click", async () => {
      if (cancelBtn.dataset.confirm !== "1") { cancelBtn.dataset.confirm = "1"; cancelBtn.textContent = "Click again to cancel the plan"; return; }
      try { await api(`/api/plans/${state.planId}/cancel`, { method: "POST" }); await openPlan(state.planId, { keepView: true }); toast("Plan cancelled."); } catch (err) { toast(err.message, true); }
    });
  }

  async function approve() {
    const who = $("#approvedBy").value.trim();
    if (who.length < 2) return toast("Enter the name of the person approving.", true);
    store.set("approvedBy", who);
    try {
      await save({ quiet: true });
      const p = await api(`/api/plans/${state.planId}/approve`, { body: { approved_by: who } });
      await openPlan(p.id, { keepView: true });
      const d = p.delivery;
      toast(d ? (d.ok ? "Approved and sent to Muster." : "Approved, but the push to Muster failed. Muster can still pull it.") : "Approved. Muster picks it up on its next check.");
    } catch (err) { toast(err.message, true); }
  }

  async function showPayload() {
    try {
      const payload = await api(`/api/plans/${state.planId}/staffing-request`);
      $("#payloadView").textContent = JSON.stringify(payload, null, 2);
      $("#dlgPayload").showModal();
    } catch (err) { toast(err.message, true); }
  }
  $("#btnCopyPayload").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($("#payloadView").textContent); toast("Copied."); } catch { toast("Copy was blocked; select the text instead.", true); }
  });

  $("#afterForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    const num = (k) => (f.get(k) === "" ? null : Number(f.get(k)));
    try {
      await api(`/api/plans/${state.planId}/after-action`, { body: { actual_attendance: num("actual_attendance"), officers_used: num("officers_used"), incidents: num("incidents"), staffing: f.get("staffing"), notes: f.get("notes") } });
      await openPlan(state.planId, { keepView: true });
      toast("After-action record saved.");
    } catch (err) { toast(err.message, true); }
  });

  // ------------------------------------------------------------------ plans
  async function save({ quiet = false } = {}) {
    const name = $("#planName").value.trim() || getEvent().name || "Untitled plan";
    $("#planName").value = name;
    const body = { name, features: features(), event: getEvent(), excluded_venues: [...state.excluded], post_notes: state.postNotes, result: state.stale ? null : state.result };
    try {
      const p = state.planId ? await api(`/api/plans/${state.planId}`, { method: "PUT", body }) : await api("/api/plans", { body });
      state.planId = p.id;
      state.plan = { ...(state.plan || {}), ...p };
      state.status = p.status;
      state.revision = p.revision;
      state.dirty = false;
      history.replaceState(null, "", "#plan-" + p.id);
      saveDraft();
      renderStatus();
      if (state.result) renderApprove();
      if (!quiet) toast("Saved.");
    } catch (err) {
      toast(err.message, true);
      throw err;
    }
  }
  $("#btnSave").addEventListener("click", () => save().catch(() => {}));

  async function openPlan(id, { keepView = false } = {}) {
    const p = await api(`/api/plans/${encodeURIComponent(id)}`);
    state.plan = p;
    state.planId = p.id;
    state.status = p.status;
    state.revision = p.revision;
    state.excluded = new Set(p.data.excluded_venues || []);
    state.postNotes = p.data.post_notes || [];
    $("#planName").value = p.name;
    loadFeatures(p.data.features);
    setEvent(p.data.event || {});
    state.result = p.result;
    state.stale = false;
    state.dirty = false;
    $("#staleNote").hidden = true;
    map.invalidateSize();
    if (!keepView && drawn.getLayers().length) map.fitBounds(drawn.getBounds(), { padding: [40, 40], maxZoom: 17, animate: false });
    history.replaceState(null, "", "#plan-" + p.id);
    renderResult();
    renderStatus();
    if (!p.result) { $("#approveBlock").hidden = true; }
    refreshPlaces();
    saveDraft();
  }

  function newPlan() {
    state.planId = null; state.plan = null; state.status = "draft"; state.revision = 0;
    state.result = null; state.stale = false; state.excluded = new Set(); state.dirty = false; state.postNotes = [];
    $("#planName").value = "";
    drawn.clearLayers();
    renderFeatures();
    form.reset();
    form.elements.date.value = "";
    dayInfo();
    renderResult();
    renderStatus();
    state.places = [];
    renderPlaces();
    $("#placesInfo").textContent = "Draw an area or route to look up places.";
    history.replaceState(null, "", location.pathname);
    store.del("draft");
  }
  $("#btnNew").addEventListener("click", (e) => {
    const b = e.currentTarget;
    if (state.dirty && b.dataset.confirm !== "1") {
      b.dataset.confirm = "1"; b.textContent = "Discard changes?";
      setTimeout(() => { b.dataset.confirm = ""; b.textContent = "New"; }, 4000);
      return;
    }
    b.dataset.confirm = ""; b.textContent = "New";
    newPlan();
  });

  $("#btnPlans").addEventListener("click", async () => {
    const dlg = $("#dlgPlans");
    const list = $("#plansList");
    list.innerHTML = '<p class="muted">Loading…</p>';
    dlg.showModal();
    try {
      const { plans } = await api("/api/plans");
      list.innerHTML = plans.length ? plans.map((p) => `<div class="plan-row"><div><b>${esc(p.name)}</b><small>${esc(p.date || "no date")} · ${STATUS_TEXT[p.status]}${p.revision ? ` · rev ${p.revision}` : ""} · saved ${new Date(p.updated_at).toLocaleDateString()}</small></div>
        <button class="small" data-open="${esc(p.id)}">Open</button><button class="ghost small" data-copy="${esc(p.id)}" title="Same drawing and details, as a new draft">Copy</button><button class="danger small" data-del="${esc(p.id)}">Delete</button></div>`).join("") : '<p class="muted">No saved plans yet.</p>';
    } catch (err) { list.innerHTML = `<p class="bad">${esc(err.message)}</p>`; }
  });
  $("#plansList").addEventListener("click", async (e) => {
    const open = e.target.dataset.open;
    const del = e.target.dataset.del;
    const copy = e.target.dataset.copy;
    if (open) { $("#dlgPlans").close(); try { await openPlan(open); } catch (err) { toast(err.message, true); } }
    if (copy) {
      $("#dlgPlans").close();
      try { const p = await api(`/api/plans/${copy}/copy`, { method: "POST" }); await openPlan(p.id); toast("Copied as a new draft. Change the date, then recalculate."); }
      catch (err) { toast(err.message, true); }
    }
    if (del) {
      if (e.target.dataset.confirm !== "1") { e.target.dataset.confirm = "1"; e.target.textContent = "Confirm"; return; }
      try { await api(`/api/plans/${del}`, { method: "DELETE" }); e.target.closest(".plan-row").remove(); if (del === state.planId) newPlan(); } catch (err) { toast(err.message, true); }
    }
  });
  $$("[data-close]").forEach((b) => b.addEventListener("click", () => b.closest("dialog").close()));

  // ------------------------------------------------------------------ settings
  const SETTINGS_SPEC = [
    ["Agency", [["agency_name", "Agency name", "text"], ["agency_code", "Agency code in Muster", "text", "Letters, digits, hyphens (e.g. VGPD)"], ["timezone", "Time zone", "text", "e.g. America/New_York"]]],
    ["Station and standby", [["station_name", "Station name", "text", "e.g. Goshen Police Department"], ["station_lat", "Station latitude", "coord"], ["station_lng", "Station longitude", "coord", "Use Pick on map below"],
      ["standby_at_station", "Officers on standby at the station back up the detail", "checkbox", "No response team on the detail when the event is within reach"], ["standby_reach_m", "Standby reach (m)", "number", "2,500 m ≈ a few minutes' drive"], ["standby_covers_breaks", "Standby officers cover breaks", "checkbox"]]],
    ["Crowd", [["attendees_per_officer", "Attendees per officer", "number", "Default 500 (CNA calculator, from the Special Events Contingency Planning Job Aids Manual). Caps foot posts in a large event area; shown for comparison"], ["crowd_ratio_floor", "Also use it as a minimum headcount", "checkbox", "Off: placement decides the number"], ["multiplier_cap", "Cap on combined factors", "number"], ["alcohol_factor", "Alcohol served ×", "number"], ["night_factor", "Runs into the night ×", "number"], ["weekend_night_factor", "Friday/Saturday night ×", "number"], ["high_activity_day_factor", "High-activity day ×", "number", "July 4th, New Year's Eve, St. Patrick's Day…"], ["holiday_factor", "Other federal holiday ×", "number"], ["vip_factor", "VIP attending ×", "number"], ["rain_attendance_share", "Crowd share when rain is likely", "number", "0.85 = 15% smaller"], ["spectator_depth_m", "Parade crowd depth each side (m)", "number"], ["area_usable_share", "Standing share of a drawn area", "number", "0.5 = half (buildings, lots)"]]],
    ["Coverage", [["foot_post_radius_m", "Foot-post reach (m)", "number", "How far one officer is expected to watch and reach"], ["risk_shrinks_reach", "Risk factors bring officers closer together", "checkbox"], ["area_streets_only", "In event areas, cover streets and busy places only", "checkbox", "Not yards, fields or water"], ["officers_per_foot_post", "Officers per foot post", "number", "2 = pairs"], ["coverage_target", "Share of the area to cover", "number", "0.95 = 95%"], ["traffic_post_coverage_share", "Traffic officer's crowd reach share", "number"], ["venue_buffer_m", "Count places this far outside (m)", "number"], ["hotspot_post_threshold", "Busy-spot score for its own post", "number", "Two bars at night score 6"]]],
    ["Roads", [["major_crossing_officers", "Officers at major-road closures", "number"], ["minor_crossing_officers", "Officers at side-street closures", "number", "0 = barricade; an officer nearby watches it"], ["barricades_must_be_watched", "Every barricade within reach of an officer", "checkbox"], ["route_end_posts", "Officers at staging and at dispersal", "number"],
      ["block_vehicles_at", "Block vehicles at", "select:major=Major-road closures|route=Every closure on the route|all=Every closure|none=None (barricades only)", "DPW trucks, plows or water-filled barriers against vehicle ramming (CISA). Elevated or high threat raises it a step"],
      ["barricades_per_closure", "Barricades per closure", "number"]]],
    ["Radio and cost", [["radio_channels", "Radio channels, command first", "text", "e.g. Ch 1 Command, Ch 3 Events A, Ch 4 Events B: sectors take them in turn"],
      ["minimum_billable_hours", "Minimum hours paid per person", "number", "Call-out minimum in the contract; 0 = none"]]],
    ["People and time", [["supervisor_span", "Officers per supervisor", "number"], ["command_threshold", "Add event command at (people)", "number"], ["response_team_size", "Response team size", "number"], ["response_team_min_attendance", "Response team from crowds of", "number"], ["break_relief_after_hours", "Break relief after (hours)", "number"], ["break_relief_ratio", "Posted officers per relief officer", "number"], ["max_shift_hours", "Longest shift (hours)", "number"], ["pre_event_minutes", "Closures and staging start (min before)", "number"], ["foot_post_lead_minutes", "Foot posts start (min before)", "number"], ["dispersal_minutes", "Dispersal lasts (min after)", "number"]]],
  ];
  const DICT_SPEC = [["rank_titles", "Rank titles sent to Muster (use Muster's, e.g. Patrol Officer)", "text"], ["hourly_rates", "Hourly overtime rate by rank ($, 0 = no estimate)", "number"], ["venue_weights", "How much each kind of place matters", "number"], ["event_type_factors", "Event type ×", "number"]];

  async function openSettings() {
    try {
      const [{ settings }, cal] = await Promise.all([api("/api/settings"), api("/api/calibration")]);
      const f = $("#settingsForm");
      const field = ([k, label, type, help]) => type.startsWith("select:")
        ? `<label>${esc(label)}<select name="${k}">${type.slice(7).split("|").map((o) => o.split("=")).map(([v, t]) => `<option value="${v}" ${settings[k] === v ? "selected" : ""}>${esc(t)}</option>`).join("")}</select>${help ? `<small>${esc(help)}</small>` : ""}</label>`
        : type === "checkbox"
        ? `<label class="check-row"><span><input name="${k}" type="checkbox" ${settings[k] ? "checked" : ""}> ${esc(label)}</span>${help ? `<small>${esc(help)}</small>` : ""}</label>`
        : `<label>${esc(label)}<input name="${k}" type="${type === "coord" ? "number" : type}" ${type === "number" ? 'step="any" min="0"' : type === "coord" ? 'step="any" data-nullable="1"' : ""} value="${esc(settings[k] ?? "")}">${help ? `<small>${esc(help)}</small>` : ""}</label>`;
      f.innerHTML = SETTINGS_SPEC.map(([legend, fields]) => `<fieldset><legend>${legend}</legend>${fields.map(field).join("")}${legend === "Station and standby" ? '<div class="pick"><button type="button" class="ghost small" id="btnPickStation">Pick on map</button></div>' : ""}</fieldset>`).join("")
        + DICT_SPEC.map(([k, legend, type]) => `<fieldset><legend>${legend}</legend>${Object.entries(settings[k]).map(([kk, vv]) =>
          `<label>${esc(kk.replace(/_/g, " "))}<input data-dict="${k}" name="${k}.${esc(kk)}" type="${type}" ${type === "number" ? 'step="any" min="0"' : ""} value="${esc(vv)}"></label>`).join("")}</fieldset>`).join("")
        + `<fieldset><legend>Department dates</legend><label style="grid-column:1/-1">One per line: date (MM-DD or YYYY-MM-DD) | name | factor
          <textarea name="custom_dates" rows="4" placeholder="06-12 | Homecoming weekend | 1.3">${esc((settings.custom_dates || []).map((d) => `${d.date} | ${d.name} | ${d.factor}`).join("\n"))}</textarea></label></fieldset>`;
      $("#btnPickStation").addEventListener("click", pickStation);
      $("#calibration").innerHTML = cal.events ? `<b>From ${cal.events} after-action record${cal.events === 1 ? "" : "s"}:</b> ${cal.suggestions.map(esc).join(" ") || "no suggestions yet."}` : "";
      $("#dlgSettings").showModal();
    } catch (err) { toast(err.message, true); }
  }
  $("#btnSettings").addEventListener("click", openSettings);

  $("#btnResetSettings").addEventListener("click", async (e) => {
    const b = e.currentTarget;
    if (b.dataset.confirm !== "1") {
      b.dataset.confirm = "1"; b.textContent = "Click again: agency, station and dates stay";
      setTimeout(() => { b.dataset.confirm = ""; b.textContent = "Restore default numbers"; }, 5000);
      return;
    }
    b.dataset.confirm = ""; b.textContent = "Restore default numbers";
    try {
      await api("/api/settings", { method: "DELETE" });
      $("#dlgSettings").close();
      await loadMeta();
      await openSettings();
      toast("Default numbers restored. Recalculate to apply them.");
      if (state.result) { state.stale = true; $("#staleNote").hidden = false; }
    } catch (err) { toast(err.message, true); }
  });

  $("#btnSaveSettings").addEventListener("click", async () => {
    const out = {};
    for (const el of $("#settingsForm").elements) {
      if (!el.name) continue;
      if (el.dataset.dict) {
        const [k, kk] = el.name.split(".");
        out[k] = out[k] || {};
        out[k][kk] = el.type === "number" ? Number(el.value) : el.value;
      } else if (el.name === "custom_dates") {
        out.custom_dates = el.value.split("\n").map((l) => l.split("|").map((x) => x.trim())).filter((x) => x[0])
          .map(([date, name, factor]) => ({ date, name: name || "Department date", factor: Number(factor) || 1 }));
      } else if (el.type === "checkbox") {
        out[el.name] = el.checked;
      } else if (el.dataset.nullable) {
        out[el.name] = el.value === "" ? null : Number(el.value);
      } else {
        out[el.name] = el.type === "number" ? Number(el.value) : el.value;
      }
    }
    try {
      await api("/api/settings", { method: "PUT", body: out });
      await loadMeta();
      $("#dlgSettings").close();
      toast("Settings saved. Recalculate to apply them.");
      if (state.result) { state.stale = true; $("#staleNote").hidden = false; }
    } catch (err) { toast(err.message, true); }
  });

  // ------------------------------------------------------------------ search
  $("#searchForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = $("#searchInput").value.trim();
    const box = $("#searchResults");
    if (q.length < 2) return;
    box.hidden = false;
    box.innerHTML = '<button type="button" disabled>Searching…</button>';
    try {
      const results = await geocode(q);
      box.innerHTML = results.length ? results.map((r, i) => `<button type="button" data-i="${i}">${esc(r.label)}</button>`).join("") : '<button type="button" disabled>No match</button>';
      $$("button[data-i]", box).forEach((b) => b.addEventListener("click", () => {
        const r = results[Number(b.dataset.i)];
        if (r.bbox && r.bbox.length === 4) map.fitBounds([[r.bbox[0], r.bbox[2]], [r.bbox[1], r.bbox[3]]], { maxZoom: 17 });
        else map.setView([r.lat, r.lng], 16);
        box.hidden = true;
      }));
    } catch (err) { box.innerHTML = `<button type="button" disabled>${esc(err.message)}</button>`; }
  });
  document.addEventListener("click", (e) => { if (!e.target.closest("#searchForm")) $("#searchResults").hidden = true; });

  // ------------------------------------------------------------------ start
  function pickStation() {
    $("#dlgSettings").close();
    const hint = $("#toolHint");
    hint.hidden = false;
    hint.textContent = "Click the police station on the map.";
    setPicking(true);
    map.once("click", (e) => {
      hint.hidden = true;
      setPicking(false);
      const f = $("#settingsForm");
      f.elements.station_lat.value = e.latlng.lat.toFixed(6);
      f.elements.station_lng.value = e.latlng.lng.toFixed(6);
      $("#dlgSettings").showModal();
    });
  }

  const stationLayer = L.layerGroup().addTo(map);
  function drawStation(settings) {
    stationLayer.clearLayers();
    if (settings.station_lat == null || settings.station_lng == null) return;
    L.marker([settings.station_lat, settings.station_lng], {
      pmIgnore: true, zIndexOffset: 400,
      icon: L.divIcon({ className: "passive", html: '<div class="pin square station" style="width:30px;height:30px"><span>PD</span></div>', iconSize: [30, 30], iconAnchor: [15, 15] }),
    }).bindTooltip(`${esc(settings.station_name || "Police station")}: standby backs up the detail`).addTo(stationLayer);
  }

  async function loadMeta() {
    const [meta, { settings }] = await Promise.all([api("/api/meta"), api("/api/settings")]);
    state.meta = { ...meta, attendees_per_officer: settings.attendees_per_officer, spectator_depth: settings.spectator_depth_m };
    drawStation(settings);
    $("#agencyName").textContent = meta.agency_name;
    const sel = $("#eventType");
    const current = sel.value;
    sel.innerHTML = meta.event_types.map((t) => `<option value="${t}">${t.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase())}</option>`).join("");
    sel.value = current || "parade";
  }

  (async function start() {
    renderFeatures();
    renderStatus();
    try { await loadMeta(); } catch (err) { toast(err.message, true); }
    const m = location.hash.match(/^#plan-([a-z0-9]+)$/);
    const draft = store.get("draft");
    if (m) {
      try { await openPlan(m[1]); return; } catch (err) { toast(err.message, true); }
    }
    if (draft && (draft.features?.features?.length || draft.event?.date)) {
      if (draft.planId) { try { await openPlan(draft.planId); } catch { /* plan gone: restore the draft below */ state.planId = null; } }
      const savedVersion = state.plan ? JSON.stringify([state.plan.data.features, state.plan.data.event, state.plan.data.post_notes || []]) : null;
      $("#planName").value = draft.name || $("#planName").value;
      loadFeatures(draft.features);
      setEvent(draft.event || {});
      state.excluded = new Set(draft.excluded || []);
      state.postNotes = draft.postNotes || state.postNotes;
      const unsaved = JSON.stringify([features(), getEvent(), state.postNotes]) !== savedVersion;
      if (unsaved && state.plan) { state.dirty = true; if (state.result) { state.stale = true; $("#staleNote").hidden = false; } }
      if (drawn.getLayers().length) { map.fitBounds(drawn.getBounds(), { padding: [40, 40], maxZoom: 17 }); refreshPlaces(); }
    }
  })();
}
