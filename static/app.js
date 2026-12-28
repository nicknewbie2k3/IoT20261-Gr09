const state = {
  activeDeviceId: null,
  settingsLoadedFor: null,
  sliderDragging: false,
  savingAuto: false,
  pollSeq: 0,
  limitsDirty: false,
  latestSnapshot: null,
  latestHistory: null,
  sets: [],
  activeTab: "grid",
  arcLength: 335,
  dismissedPromptIds: new Set(),
  modalDeviceId: null,
  relayConnected: false,
  relayState: null,
  relayCooldown: 0,
  relayAutoActive: false,
  sendingRelay: false,
};

const GRID_ROWS = [0, 1, 2];
const GRID_COLS = ["a", "b", "c"];

const $ = (id) => document.getElementById(id);
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const esc = (v) =>
  String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");

const SLIDER_COLORS = {
  temp_target_slider: "#f59e0b",
  humidity_target_slider: "#d946ef",
  soil_target_slider: "#10b981",
  water_target_slider: "#2563eb",
};

function initGaugeArcs() {
  const sample = $("arc-temp");
  if (sample && typeof sample.getTotalLength === "function") {
    state.arcLength = sample.getTotalLength();
  }
  ["arc-temp", "arc-humidity", "arc-soil", "arc-water"].forEach((id) => {
    const el = $(id);
    if (!el) return;
    el.style.strokeDasharray = `${state.arcLength}`;
    el.style.strokeDashoffset = `${state.arcLength}`;
  });
}

function setGauge(arcId, value, minVal, maxVal, alertObj) {
  const el = $(arcId);
  if (!el) return;
  const pct = clamp((value - minVal) / Math.max(maxVal - minVal, 1), 0, 1);
  el.style.strokeDashoffset = `${state.arcLength * (1 - pct)}`;
  el.classList.remove("alert-warn", "alert-crit");
  if (alertObj && alertObj.active) {
    el.classList.add(alertObj.severity === "CRITICAL" ? "alert-crit" : "alert-warn");
  }
}

function paintSliderTrack(sliderId) {
  const el = $(sliderId);
  if (!el) return;
  const min = parseFloat(el.min) || 0;
  const max = parseFloat(el.max) || 100;
  const val = parseFloat(el.value) || 0;
  const pct = clamp(((val - min) / Math.max(max - min, 1)) * 100, 0, 100);
  const color = SLIDER_COLORS[sliderId] || "#1a3ee0";
  el.style.background = `linear-gradient(to right, ${color} 0%, ${color} ${pct}%, #e4e8f0 ${pct}%, #e4e8f0 100%)`;
}

function setCircle(id, isOn) {
  const el = $(id);
  if (!el) return;
  el.classList.toggle("on", Boolean(isOn));
  el.classList.toggle("off", !isOn);
  el.textContent = isOn ? "ON" : "OFF";
}

function updateBannersVisibility() {
  const onGrid = state.activeTab === "grid";
  const snap = state.latestSnapshot;
  if (onGrid || !snap) {
    $("inactive-banner").classList.add("hidden");
    $("alert-banner").classList.add("hidden");
    return;
  }
  const health = snap.sensor_health || { display_paused: false };
  const isPaused = Boolean(health.display_paused);
  $("inactive-banner").classList.toggle("hidden", !isPaused);

  const analysis = snap.analysis || {};
  const activeAlerts = ["temperature", "humidity", "soil_moisture", "water_level"]
    .map((k) => analysis[k] && analysis[k].alert)
    .filter((a) => a && a.active);
  $("alert-banner").classList.toggle("hidden", !(activeAlerts.length > 0 && !isPaused));
}

function switchTab(tabName) {
  state.activeTab = tabName;
  if (tabName === "presets") runPreset("load");
  document.querySelectorAll(".nav-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabName);
    if (b.dataset.tab === tabName) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `tab-${tabName}`));
  updateBannersVisibility();
  if (tabName === "trends" && state.latestHistory && state.latestSnapshot) {
    renderCharts(state.latestHistory, state.latestSnapshot.settings);
  }
}

function renderSetsUI(sets, unassigned) {
  state.sets = sets || [];

  // Header Set Selector
  const sel = $("set-selector");
  const prevVal = state.activeDeviceId || sel.value;
  sel.innerHTML = state.sets
    .map((s) => {
      const label = s.position_name ? s.position_name : `Unassigned (${s.device_id.slice(-4)})`;
      return `<option value="${esc(s.device_id)}">${esc(label)}</option>`;
    })
    .join("");
  if (state.sets.some((s) => s.device_id === prevVal)) {
    sel.value = prevVal;
    state.activeDeviceId = prevVal;
  } else if (state.sets.length > 0) {
    sel.value = state.sets[0].device_id;
    state.activeDeviceId = state.sets[0].device_id;
  }

  // Unassigned badge on Grid tab
  const uCount = (unassigned || []).length;
  const uBadge = $("tab-unassigned-count");
  uBadge.textContent = uCount;
  uBadge.classList.toggle("hidden", uCount === 0);

  // Unassigned list inside Grid tab
  const uStrip = $("unassigned-strip");
  uStrip.classList.toggle("hidden", uCount === 0);
  if (uCount > 0) {
    $("unassigned-list").innerHTML = unassigned
      .map((u) => {
        const preview = u.temperature != null ? `${u.temperature}°C · ${u.soil_moisture ?? "--"}% dirt` : "Waiting for data";
        return `
          <div class="unassigned-row">
            <div><strong>${esc(u.device_id)}</strong> <span style="color:#64748b">· ${esc(preview)}</span></div>
            <button class="btn-blue" type="button" data-assign-dev="${esc(u.device_id)}">Assign Position</button>
          </div>
        `;
      })
      .join("");
  }

  // Visual 3x3 Grid Map (0-2, a-c) with exact color states:
  // Empty = White | Inactive = Gray | Warning = Red | Normal = Green
  const byPos = {};
  const extraSets = [];
  state.sets.forEach((s) => {
    if (!s.position_name) return;
    byPos[s.position_name] = s;
    if (!GRID_ROWS.includes(s.grid_row) || !GRID_COLS.includes(s.grid_col)) {
      extraSets.push(s);
    }
  });

  const renderOccupiedCell = (pos, s) => {
    const isSel = s.device_id === state.activeDeviceId;
    const gState = s.grid_state || (s.inactive ? "inactive" : (s.has_warning ? "warning" : "normal"));
    const stateLabel = gState === "inactive" ? "Inactive" : (gState === "warning" ? "Warning" : "Normal");
    const stats = `${s.temperature != null ? s.temperature.toFixed(1) + "°C" : "--"} · ${s.soil_moisture != null ? s.soil_moisture.toFixed(0) + "% dirt" : "--"}`;
    const footText = gState === "inactive"
      ? (s.last_seen_text ? `${s.last_seen_text} ago` : "Paused")
      : (s.add_water_active ? "Add Water ON" : "OK");
    return `
      <div class="grid-cell occupied state-${esc(gState)} ${isSel ? "selected" : ""}" data-select-dev="${esc(s.device_id)}">
        <div class="cell-top">
          <span class="cell-pos">${esc(pos)}</span>
          <span class="cell-status">${esc(stateLabel)}</span>
        </div>
        <div class="cell-stats">${esc(stats)}</div>
        <div class="cell-foot">
          <span>${esc(footText)}</span>
          <button class="cell-move-btn" type="button" data-move-dev="${esc(s.device_id)}">Move</button>
        </div>
      </div>
    `;
  };

  const cells = [];
  for (const r of GRID_ROWS) {
    for (const c of GRID_COLS) {
      const pos = `${r}${c}`;
      const s = byPos[pos];
      if (s) {
        cells.push(renderOccupiedCell(pos, s));
      } else {
        cells.push(`
          <div class="grid-cell state-empty">
            <div class="cell-top"><span class="cell-pos">${pos}</span></div>
            <div class="cell-stats">Empty</div>
          </div>
        `);
      }
    }
  }

  extraSets.forEach((s) => cells.push(renderOccupiedCell(s.position_name, s)));

  $("grid-map").innerHTML = cells.join("");

  // Auto-prompt modal if a brand-new unassigned ESP32 appears!
  if (uCount > 0 && $("assign-modal").classList.contains("hidden")) {
    const firstNew = unassigned.find((u) => !state.dismissedPromptIds.has(u.device_id));
    if (firstNew) {
      openAssignModal(firstNew.device_id);
    }
  }
}

function openAssignModal(deviceId) {
  state.modalDeviceId = deviceId;
  const info = state.sets.find((s) => s.device_id === deviceId);
  $("modal-device-id").textContent = deviceId;
  $("modal-preview").textContent =
    info && info.temperature != null ? `(${info.temperature}°C, ${info.soil_moisture ?? "--"}% dirt)` : "";
  $("modal-error").textContent = "";

  // Find occupied positions (excluding this board itself if moving)
  const taken = new Set(
    state.sets.filter((s) => s.position_name && s.device_id !== deviceId).map((s) => s.position_name)
  );

  // Pick default free cell
  let defaultRow = info && info.grid_row != null ? info.grid_row : 0;
  let defaultCol = info && info.grid_col ? info.grid_col : "a";
  if (taken.has(`${defaultRow}${defaultCol}`)) {
    outer: for (const r of GRID_ROWS) {
      for (const c of GRID_COLS) {
        if (!taken.has(`${r}${c}`)) {
          defaultRow = r;
          defaultCol = c;
          break outer;
        }
      }
    }
  }

  $("pick-row").value = defaultRow;
  $("pick-col").value = defaultCol;
  renderPickerGrid(taken);
  syncPickerPreview();
  $("assign-modal").classList.remove("hidden");
}

function renderPickerGrid(taken) {
  const currPos = `${$("pick-row").value}${($("pick-col").value || "").trim().toLowerCase()}`;
  const html = [];
  for (const r of GRID_ROWS) {
    for (const c of GRID_COLS) {
      const pos = `${r}${c}`;
      const isTaken = taken.has(pos);
      const isChosen = pos === currPos && !isTaken;
      html.push(
        `<button type="button" class="pick-cell ${isChosen ? "chosen" : ""}" data-pick-row="${r}" data-pick-col="${c}" ${
          isTaken ? "disabled" : ""
        }>${pos}</button>`
      );
    }
  }
  $("modal-grid-picker").innerHTML = html.join("");
}

function syncPickerPreview() {
  const r = $("pick-row").value;
  const c = ($("pick-col").value || "").trim().toLowerCase();
  const pos = `${r}${c}`;
  $("pick-name-preview").textContent = pos;
  $("btn-modal-confirm").textContent = `Confirm (${pos})`;
  $("modal-grid-picker").querySelectorAll(".pick-cell").forEach((b) => {
    b.classList.toggle("chosen", `${b.dataset.pickRow}${b.dataset.pickCol}` === pos && !b.disabled);
  });
}

function closeAssignModal(markDismissed = false) {
  if (markDismissed && state.modalDeviceId) {
    state.dismissedPromptIds.add(state.modalDeviceId);
  }
  state.modalDeviceId = null;
  $("assign-modal").classList.add("hidden");
}

async function confirmAssignPosition() {
  if (!state.modalDeviceId) return;
  const row = parseInt($("pick-row").value, 10);
  const col = ($("pick-col").value || "").trim().toLowerCase();
  const btn = $("btn-modal-confirm");
  btn.disabled = true;
  btn.textContent = "Saving...";
  $("modal-error").textContent = "";

  try {
    const res = await fetch("/api/sets/assign", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ device_id: state.modalDeviceId, grid_row: row, grid_col: col }),
    }).then((r) => r.json());

    if (!res.ok) {
      $("modal-error").textContent = res.error || "Could not assign position";
      return;
    }

    const assignedDev = state.modalDeviceId;
    state.dismissedPromptIds.delete(assignedDev);
    state.activeDeviceId = assignedDev;
    state.settingsLoadedFor = null;
    closeAssignModal(false);
    await fetchAll();
  } finally {
    btn.disabled = false;
  }
}

function renderSnapshot(snapshot, unackAlerts) {
  state.latestSnapshot = snapshot;
  if (state.activeTab === "presets") previewPreset();
  const { settings, analysis, sensor_health, set_info } = snapshot;
  const health = sensor_health || { display_paused: false };
  const isPaused = Boolean(health.display_paused);
  const setLabel = (set_info && set_info.position_name) || snapshot.device_id;

  $("limits-set-label").textContent = setLabel;

  const dot = $("db-dot");
  dot.className = isPaused ? "live-dot warn" : "live-dot online";
  dot.title = isPaused ? `${setLabel}: Sensors Inactive — Display Paused` : `${setLabel}: Layerbase Live DB`;

  if (isPaused) {
    $("inactive-banner-msg").textContent = `[${setLabel}] Sensors inactive (${health.last_seen_text || "--"} ago) — display paused`;
  }
  $("charts-grid").classList.toggle("paused", isPaused);

  // Alert badge & compact bar
  const activeAlerts = ["temperature", "humidity", "soil_moisture", "water_level"]
    .map((k) => analysis[k] && analysis[k].alert)
    .filter((a) => a && a.active);
  const unackCount = (unackAlerts || []).length;
  const badge = $("tab-alert-count");
  badge.textContent = unackCount;
  badge.classList.toggle("hidden", unackCount === 0);

  if (activeAlerts.length > 0 && !isPaused) {
    $("alert-banner-list").textContent = activeAlerts.map((a) => a.message).join(" · ");
  }
  updateBannersVisibility();

  // 1. Temperature Gauge
  const t = analysis.temperature;
  if (t) {
    $("card-temp").classList.toggle("paused", Boolean(t.inactive));
    $("temp-current").textContent = t.current.toFixed(1);
    setGauge("arc-temp", t.current, 0, 50, t.alert);
  } else {
    $("card-temp").classList.add("paused");
    $("temp-current").textContent = "--";
    setGauge("arc-temp", 0, 0, 50, null);
  }

  // 2. Humidity Gauge
  const h = analysis.humidity;
  if (h) {
    $("card-humidity").classList.toggle("paused", Boolean(h.inactive));
    $("humidity-current").textContent = h.current.toFixed(1);
    setGauge("arc-humidity", h.current, 0, 100, h.alert);
  } else {
    $("card-humidity").classList.add("paused");
    $("humidity-current").textContent = "--";
    setGauge("arc-humidity", 0, 0, 100, null);
  }

  // 3. Dirt Moisture Gauge
  const s = analysis.soil_moisture;
  if (s) {
    $("card-soil").classList.toggle("paused", Boolean(s.inactive));
    $("soil-current").textContent = s.current.toFixed(1);
    setGauge("arc-soil", s.current, 0, 100, s.alert);
  } else {
    $("card-soil").classList.add("paused");
    $("soil-current").textContent = "--";
    setGauge("arc-soil", 0, 0, 100, null);
  }

  // 4. Water Level Gauge (%)
  const w = analysis.water_level;
  if (w) {
    $("card-water").classList.toggle("paused", Boolean(w.inactive));
    $("water-current").textContent = w.current_percent.toFixed(0);
    setGauge("arc-water", w.current_percent, 0, 100, w.alert);
  } else {
    $("card-water").classList.add("paused");
    $("water-current").textContent = "--";
    setGauge("arc-water", 0, 0, 100, null);
  }

  // Auto Mode circle & Water Pump live indicator
  if (!state.savingAuto) {
    const autoOn = Boolean(settings.auto_control_enabled);
    setCircle("btn-auto-toggle", autoOn);
    $("auto-status-note").textContent = autoOn ? "Automatic" : "Manual";
  }
  renderPumpControl();

  // Sync sliders when user isn't dragging
  if (!state.sliderDragging) {
    $("temp_target_slider").value = settings.temp_target;
    $("val-temp").textContent = `${Number(settings.temp_target).toFixed(0)}°C`;

    $("humidity_target_slider").value = settings.humidity_target;
    $("val-humidity").textContent = `${Number(settings.humidity_target).toFixed(0)}%`;

    $("soil_target_slider").value = settings.soil_target;
    $("val-soil").textContent = `${Math.round(settings.soil_target)}%`;

    const wMax = Math.max(Number(settings.water_sensor_max) || 2000, 1);
    const wTargetPct = Math.round(clamp((Number(settings.water_target) / wMax) * 100, 0, 100));
    $("water_target_slider").value = wTargetPct;
    $("val-water").textContent = `${wTargetPct}%`;

    Object.keys(SLIDER_COLORS).forEach(paintSliderTrack);
  }

  // Sync limits form for current device
  if (state.settingsLoadedFor !== snapshot.device_id || !state.limitsDirty) {
    const keys = [
      "temp_min", "temp_max", "temp_tolerance",
      "humidity_min", "humidity_max", "humidity_tolerance",
      "soil_min", "soil_max", "soil_dry_raw", "soil_wet_raw",
      "water_min", "water_max", "water_tolerance", "water_sensor_max",
      "sensor_timeout_seconds",
    ];
    keys.forEach((k) => { if ($(k) && settings[k] !== undefined) $(k).value = settings[k]; });
    state.settingsLoadedFor = snapshot.device_id;
  }
}

/* Light-themed Canvas Trend Charts */
function drawChart(canvasId, points, color, targetVal, minVal, maxVal) {
  const canvas = $(canvasId);
  if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  if (rect.width === 0) return;

  const dpr = window.devicePixelRatio || 1;
  const w = rect.width;
  const h = 170;
  canvas.width = w * dpr;
  canvas.height = h * dpr;

  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);

  const pad = { top: 12, right: 12, bottom: 22, left: 38 };
  const pw = w - pad.left - pad.right;
  const ph = h - pad.top - pad.bottom;

  if (!points || points.length === 0) {
    ctx.fillStyle = "#64748b";
    ctx.font = "12px Inter, sans-serif";
    ctx.fillText("No readings", pad.left + 8, h / 2);
    return;
  }

  const vals = points.map((p) => p.v);
  const all = [...vals, targetVal, minVal, maxVal].filter((x) => x !== null && x !== undefined);
  let yMin = Math.min(...all);
  let yMax = Math.max(...all);
  const m = Math.max((yMax - yMin) * 0.15, 2);
  yMin = Math.max(0, yMin - m);
  yMax += m;

  const xAt = (i) => pad.left + (points.length === 1 ? pw / 2 : (i / (points.length - 1)) * pw);
  const yAt = (v) => pad.top + ph - ((v - yMin) / Math.max(yMax - yMin, 1)) * ph;

  ctx.strokeStyle = "#e2e8f0";
  ctx.fillStyle = "#64748b";
  ctx.font = "10px Inter, sans-serif";
  for (let i = 0; i <= 4; i++) {
    const val = yMin + ((yMax - yMin) * i) / 4;
    const y = yAt(val);
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(w - pad.right, y);
    ctx.stroke();
    ctx.fillText(`${Math.round(val * 10) / 10}`, 4, y + 3);
  }

  const ref = (v, stroke) => {
    if (v === null || v === undefined) return;
    const y = yAt(v);
    ctx.save();
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = stroke;
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(w - pad.right, y);
    ctx.stroke();
    ctx.restore();
  };

  ref(minVal, "rgba(220, 38, 38, 0.5)");
  ref(maxVal, "rgba(220, 38, 38, 0.5)");
  ref(targetVal, "#1538b8");

  ctx.strokeStyle = color;
  ctx.lineWidth = 2.2;
  ctx.beginPath();
  points.forEach((p, i) => {
    const x = xAt(i);
    const y = yAt(p.v);
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.stroke();

  ctx.fillStyle = "#64748b";
  ctx.fillText((points[0].t || "").slice(11, 19), pad.left, h - 6);
  ctx.fillText((points[points.length - 1].t || "").slice(11, 19), w - pad.right - 44, h - 6);
}

function renderCharts(hist, s) {
  const wMax = Math.max(Number(s.water_sensor_max) || 2000, 1);
  const wPct = (v) => clamp((v / wMax) * 100, 0, 100);
  drawChart("chart-temp", (hist.dht11 || []).map((r) => ({ v: r.temperature, t: r.recorded_at })), "#f59e0b", s.temp_target, s.temp_min, s.temp_max);
  drawChart("chart-humidity", (hist.dht11 || []).map((r) => ({ v: r.humidity, t: r.recorded_at })), "#d946ef", s.humidity_target, s.humidity_min, s.humidity_max);
  drawChart("chart-soil", (hist.soil_moisture || []).map((r) => ({ v: r.soil_moisture_pct, t: r.recorded_at })), "#10b981", s.soil_target, s.soil_min, s.soil_max);
  drawChart("chart-water", (hist.water_level || []).map((r) => ({ v: wPct(r.water_level_raw), t: r.recorded_at })), "#2563eb", wPct(s.water_target), wPct(s.water_min), wPct(s.water_max));
}

function renderActionLogs(rows) {
  const tbody = $("action-logs-body");
  if (!rows || rows.length === 0) {
    tbody.innerHTML = '<tr><td colspan="4" class="empty">No actions</td></tr>';
    return;
  }
  tbody.innerHTML = rows
    .map((r) => {
      const cls = r.action === "HOLD" ? "ok" : "active";
      return `<tr>
        <td style="white-space:nowrap">${esc(r.created_at.slice(11, 19))}</td>
        <td>${esc(r.actuator.replace("_", " "))}</td>
        <td><span class="tag ${cls}">${esc(r.action)} ${esc(r.intensity_percent)}%</span></td>
        <td style="white-space:nowrap">${esc(r.current_value)} → ${esc(r.target_value)}</td>
      </tr>`;
    })
    .join("");
}

function renderAlertLogs(rows) {
  const tbody = $("alert-logs-body");
  if (!rows || rows.length === 0) {
    tbody.innerHTML = '<tr><td colspan="4" class="empty">No alerts</td></tr>';
    return;
  }
  tbody.innerHTML = rows
    .map((r) => {
      const cls = r.severity === "CRITICAL" ? "crit" : r.severity === "WARNING" ? "warn" : "ok";
      const ack = r.acknowledged ? "Acked" : `<button class="btn-outline" data-ack-id="${esc(r.id)}" type="button">Ack</button>`;
      return `<tr>
        <td style="white-space:nowrap">${esc(r.created_at.slice(11, 19))}</td>
        <td><span class="tag ${cls}">${esc(r.severity)}</span></td>
        <td>${esc(r.message)}</td>
        <td>${ack}</td>
      </tr>`;
    })
    .join("");
}

async function fetchAll() {
  if (state.savingAuto) return;
  const seq = ++state.pollSeq;
  const reqDevId = state.activeDeviceId;
  try {
    const devParam = reqDevId ? `device_id=${encodeURIComponent(reqDevId)}` : "";
    const paramFilter = $("action-filter").value;
    const actionQs = [devParam, "limit=35", paramFilter ? `parameter=${encodeURIComponent(paramFilter)}` : ""]
      .filter(Boolean)
      .join("&");

    const [stateRes, histRes, actionRes, alertRes] = await Promise.all([
      fetch(`/api/state${devParam ? "?" + devParam : ""}`, { cache: "no-store" }).then((r) => r.json()),
      fetch(`/api/history?limit=60${devParam ? "&" + devParam : ""}`, { cache: "no-store" }).then((r) => r.json()),
      fetch(`/api/logs/actions?${actionQs}`, { cache: "no-store" }).then((r) => r.json()),
      fetch(`/api/logs/alerts?limit=35${devParam ? "&" + devParam : ""}`, { cache: "no-store" }).then((r) => r.json()),
    ]);

    // Discard stale poll if a user toggle, settings save, device switch, or newer poll happened mid-flight
    if (seq !== state.pollSeq || state.savingAuto) return;

    if (stateRes.ok) {
      if (!state.activeDeviceId) state.activeDeviceId = stateRes.data.device_id;
      renderSetsUI(stateRes.sets || [], stateRes.unassigned || []);
      renderSnapshot(stateRes.data, stateRes.unacknowledged_alerts);
    }
    if (histRes.ok) {
      state.latestHistory = histRes.data;
      if (state.activeTab === "trends" && stateRes.ok) {
        renderCharts(histRes.data, stateRes.data.settings);
      }
    }
    if (actionRes.ok) renderActionLogs(actionRes.data);
    if (alertRes.ok) renderAlertLogs(alertRes.data);
  } catch (err) {
    $("db-dot").className = "live-dot offline";
  }
}

let sliderSaveTimer = null;
function scheduleTargetSave() {
  clearTimeout(sliderSaveTimer);
  $("save-toast").textContent = "Saving...";
  sliderSaveTimer = setTimeout(async () => {
    const settings = state.latestSnapshot ? state.latestSnapshot.settings : { water_sensor_max: 2000 };
    const wMax = Math.max(Number(settings.water_sensor_max) || 2000, 1);
    const wTargetRaw = Math.round((parseFloat($("water_target_slider").value) / 100) * wMax);

    const payload = {
      device_id: state.activeDeviceId,
      temp_target: parseFloat($("temp_target_slider").value),
      humidity_target: parseFloat($("humidity_target_slider").value),
      soil_target: parseInt($("soil_target_slider").value, 10),
      water_target: wTargetRaw,
    };

    try {
      const res = await fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }).then((r) => r.json());
      $("save-toast").textContent = res.ok ? "Saved" : (res.error || "Save error");
      setTimeout(() => { if ($("save-toast").textContent === "Saved") $("save-toast").textContent = ""; }, 2000);
      await fetchAll();
    } finally {
      state.sliderDragging = false;
    }
  }, 350);
}

async function saveLimits(e) {
  e.preventDefault();
  const fb = $("limits-feedback");
  fb.className = "limits-feedback";
  fb.textContent = "Saving...";

  const payload = {
    device_id: state.activeDeviceId,
    temp_min: parseFloat($("temp_min").value),
    temp_max: parseFloat($("temp_max").value),
    temp_tolerance: parseFloat($("temp_tolerance").value),
    humidity_min: parseFloat($("humidity_min").value),
    humidity_max: parseFloat($("humidity_max").value),
    humidity_tolerance: parseFloat($("humidity_tolerance").value),
    soil_min: parseInt($("soil_min").value, 10),
    soil_max: parseInt($("soil_max").value, 10),
    soil_dry_raw: parseInt($("soil_dry_raw").value, 10),
    soil_wet_raw: parseInt($("soil_wet_raw").value, 10),
    water_min: parseInt($("water_min").value, 10),
    water_max: parseInt($("water_max").value, 10),
    water_tolerance: parseInt($("water_tolerance").value, 10),
    water_sensor_max: parseInt($("water_sensor_max").value, 10),
    sensor_timeout_seconds: parseInt($("sensor_timeout_seconds").value, 10),
  };

  const res = await fetch("/api/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }).then((r) => r.json());

  if (!res.ok) {
    fb.className = "limits-feedback error";
    fb.textContent = res.error || "Failed";
    return;
  }
  state.limitsDirty = false;
  fb.textContent = "Saved";
  setTimeout(() => { if (fb.textContent === "Saved") fb.textContent = ""; }, 2500);
  await fetchAll();
}

let presets = [];
let selectedId = null;
const selectedPreset = () => presets.find(p => p.id === selectedId);

function previewPreset() {
  const preset = selectedPreset();
  const snapshot = state.latestSnapshot;
  const current = snapshot && snapshot.device_id === state.activeDeviceId ? snapshot.settings : null;
  const device = current && (snapshot.set_info?.position_name || snapshot.device_id);
  $("preset-controls").hidden = $("preset-files").hidden = !preset;
  $("preset-title").textContent = preset?.name || (device ? "Device " + device + " settings" : "Device settings");
  $("preset-apply").textContent = device ? "Apply to " + device : "Apply to device";
  $("preset-note").textContent = preset
    ? "Blue values differ from the device. Water is shown as a percentage of its calibrated maximum."
    : "New presets use these saved values. Calibration and automatic control stay with the device.";
  const table = $("preset-values");
  table.replaceChildren();
  const values = preset?.settings || current;
  if (!values) return;
  for (const [sensor, label] of Object.entries({
    temp: "Temperature", humidity: "Humidity", soil: "Soil moisture", water: "Water level",
  })) {
    const row = table.insertRow();
    row.className = sensor;
    row.insertCell().textContent = label;
    for (const field of ["target", "min", "max", "tolerance"]) {
      const key = sensor + "_" + field;
      const water = sensor === "water";
      const value = water && !preset ? values[key] * 100 / current.water_sensor_max : values[key];
      const unit = sensor === "temp" ? "°C" : "%";
      const cell = row.insertCell();
      cell.textContent = Number(value.toFixed(3)) + unit;
      if (!current || !preset) continue;
      const raw = water ? Math.round(value * current.water_sensor_max / 100) : value;
      cell.classList.toggle("changed", raw !== current[key]);
      const previous = water ? current[key] * 100 / current.water_sensor_max : current[key];
      cell.title = "Device: " + Number(previous.toFixed(3)) + unit;
    }
  }
}

function presetDialog(title, message, action, name) {
  const dialog = $("preset-dialog");
  const input = $("preset-name");
  $("preset-heading").textContent = title;
  $("preset-question").textContent = message;
  $("preset-submit").textContent = action;
  $("preset-submit").classList.toggle("danger", action === "Delete");
  $("preset-label").hidden = input.disabled = name === undefined;
  input.value = name ?? "";
  dialog.returnValue = "";
  dialog.showModal();
  if (!input.disabled) input.select();
  else $("preset-cancel").focus();
  return new Promise(resolve => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "ok"), { once: true });
  });
}

async function presetRequest(path = "", method = "GET", data) {
  const response = await fetch("/api/presets" + path, {
    method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
  });
  if (!response.headers.get("content-type")?.includes("application/json")) {
    throw new Error("Preset service unavailable. Check the dashboard server.");
  }
  const result = await response.json();
  if (!result.ok) throw new Error(result.error);
  return result;
}

function showPresets(id) {
  selectedId = presets.find(p => p.id === id)?.id ?? presets[0]?.id ?? null;
  $("preset-count").textContent = presets.length;
  $("preset-empty").hidden = presets.length > 0;
  $("preset-list").replaceChildren(...presets.map(p => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = p.name;
    button.setAttribute("aria-pressed", p.id === selectedId);
    button.addEventListener("click", () => {
      selectedId = p.id;
      for (const item of $("preset-list").querySelectorAll("[aria-pressed]")) {
        item.setAttribute("aria-pressed", item === button);
      }
      $("preset-status").textContent = "";
      previewPreset();
    });
    return button;
  }));
  previewPreset();
}

async function runPreset(action) {
  const tools = $("preset-tools");
  if (tools.disabled) return;
  const preset = selectedPreset();
  const status = $("preset-status");
  const device_id = state.activeDeviceId;
  const label = state.latestSnapshot?.set_info?.position_name || device_id;
  status.classList.remove("error");
  status.textContent = "";
  tools.disabled = true;
  try {
    if (action === "load") {
      presets = (await presetRequest()).data;
      showPresets(preset?.id);
      return;
    }
    if (["create", "save", "apply"].includes(action)) {
      if (!device_id || state.latestSnapshot?.device_id !== device_id || state.sliderDragging || state.savingAuto) {
        throw new Error("Wait for device settings to finish loading or saving.");
      }
      if (state.limitsDirty) throw new Error("Save your changes in Limits first.");
    }
    if (action === "export") {
      const { name, settings } = preset;
      const file = new Blob([JSON.stringify({ name, settings }, null, 2)], { type: "application/json" });
      const link = document.createElement("a");
      link.href = URL.createObjectURL(file);
      link.download = name + ".json";
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      return;
    }
    if (action === "delete") {
      if (!await presetDialog("Delete preset?", 'Remove "' + preset.name + '" from the shared library? Device settings will stay unchanged.', "Delete")) return;
      await presetRequest("/" + preset.id, "DELETE");
      presets = presets.filter(p => p.id !== preset.id);
      showPresets(selectedId);
      status.textContent = 'Deleted preset "' + preset.name + '".';
      return;
    }
    if (action === "apply") {
      if (!await presetDialog("Apply preset?", 'Replace targets and limits on ' + label + ' with "' + preset.name + '"?', "Apply")) return;
      const result = await presetRequest("/" + preset.id + "/apply", "POST", { device_id, preview: preset.settings });
      if (device_id === state.activeDeviceId) renderSnapshot(result.snapshot, null);
      status.textContent = "Applied " + preset.name + " to " + label + ".";
      return;
    }

    let data = { device_id };
    if (action === "import") {
      const file = $("preset-file").files[0];
      if (!file || file.size > 65536) throw new Error("Select a JSON file up to 64 KB.");
      const content = JSON.parse(await file.text());
      if (!content?.settings || typeof content.name !== "string") throw new Error("Expected a preset name and settings.");
      if (!await presetDialog("Import preset", "Add this file to the shared library without changing device settings.", "Import", content.name)) return;
      data = { name: $("preset-name").value.trim(), settings: content.settings };
    } else if (action === "create") {
      if (!await presetDialog("New preset", "Save the current targets and limits from device " + label + ".", "Create", "")) return;
      data.name = $("preset-name").value.trim();
    } else if (!await presetDialog("Update preset?", 'Overwrite "' + preset.name + '" with saved settings from ' + label + '?', "Save")) {
      return;
    }
    const saved = action === "save"
      ? await presetRequest("/" + preset.id, "PUT", { device_id, preview: preset.settings })
      : await presetRequest("", "POST", data);
    presets = presets.filter(p => p.id !== saved.data.id);
    presets.push(saved.data);
    presets.sort((a, b) => a.name.localeCompare(b.name));
    showPresets(saved.data.id);
    if (action === "create") $("preset-name").value = "";
    status.textContent = (action === "import" ? "Imported " : "Saved ") + saved.data.name + ".";
  } catch (error) {
    status.classList.add("error");
    status.textContent = error instanceof SyntaxError ? "Invalid JSON file." : error.message;
  } finally {
    tools.disabled = false;
    $("preset-file").value = "";
  }
}

function wirePresets() {
  $("preset-cancel").addEventListener("click", () => $("preset-dialog").close());
  $("preset-create").addEventListener("click", () => runPreset("create"));
  for (const action of ["save", "apply", "delete", "export"]) {
    $("preset-" + action).addEventListener("click", () => runPreset(action));
  }
  $("preset-import").addEventListener("click", () => $("preset-file").click());
  $("preset-file").addEventListener("change", () => runPreset("import"));
}

function wireEvents() {
  wirePresets();
  document.querySelectorAll(".nav-btn").forEach((b) => {
    b.addEventListener("click", () => switchTab(b.dataset.tab));
  });

  $("set-selector").addEventListener("change", async (e) => {
    state.pollSeq++;
    state.activeDeviceId = e.target.value;
    state.settingsLoadedFor = null;
    state.limitsDirty = false;
    await Promise.all([fetchAll(), refreshPump()]);
  });

  const bindSlider = (id, labelId, suffix) => {
    const el = $(id);
    el.addEventListener("input", () => {
      state.sliderDragging = true;
      $(labelId).textContent = `${el.value}${suffix}`;
      paintSliderTrack(id);
    });
    el.addEventListener("change", () => scheduleTargetSave());
  };

  bindSlider("temp_target_slider", "val-temp", "°C");
  bindSlider("humidity_target_slider", "val-humidity", "%");
  bindSlider("soil_target_slider", "val-soil", "%");
  bindSlider("water_target_slider", "val-water", "%");

  $("btn-auto-toggle").addEventListener("click", async () => {
    if (!state.latestSnapshot || state.savingAuto) return;
    const btn = $("btn-auto-toggle");
    const prev = Boolean(state.latestSnapshot.settings.auto_control_enabled);
    const next = !prev;
    state.savingAuto = true;
    state.pollSeq++; // Invalidate any in-flight fetchAll() poll so it cannot revert the button
    btn.disabled = true;
    state.latestSnapshot.settings.auto_control_enabled = next;
    setCircle("btn-auto-toggle", next);
    $("auto-status-note").textContent = next ? "Automatic" : "Manual";

    try {
      const res = await fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ device_id: state.activeDeviceId, auto_control_enabled: next }),
      }).then((r) => r.json());
      state.pollSeq++;
      if (res.ok && res.snapshot) {
        state.savingAuto = false;
        renderSnapshot(res.snapshot, null);
      } else {
        state.latestSnapshot.settings.auto_control_enabled = prev;
        setCircle("btn-auto-toggle", prev);
        $("auto-status-note").textContent = prev ? "Automatic" : "Manual";
        $("save-toast").textContent = res.error || "Save failed";
      }
    } catch (_) {
      state.latestSnapshot.settings.auto_control_enabled = prev;
      setCircle("btn-auto-toggle", prev);
      $("auto-status-note").textContent = prev ? "Automatic" : "Manual";
      $("save-toast").textContent = "Network error";
    } finally {
      state.savingAuto = false;
      btn.disabled = false;
    }
  });

  $("btn-pump-toggle").addEventListener("click", () => {
    if (state.sendingRelay || !state.relayConnected || !state.relayState) return;
    const nextCmd = state.relayState === "ON" ? "OFF" : "ON";
    commandPump(nextCmd);
  });

  // Grid interactions
  $("grid-map").addEventListener("click", async (e) => {
    const moveBtn = e.target.closest("[data-move-dev]");
    if (moveBtn) {
      e.stopPropagation();
      openAssignModal(moveBtn.dataset.moveDev);
      return;
    }
    const cell = e.target.closest("[data-select-dev]");
    if (cell) {
      state.pollSeq++;
      state.activeDeviceId = cell.dataset.selectDev;
      state.settingsLoadedFor = null;
      state.limitsDirty = false;
      switchTab("control");
      await Promise.all([fetchAll(), refreshPump()]);
    }
  });

  $("unassigned-list").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-assign-dev]");
    if (btn) openAssignModal(btn.dataset.assignDev);
  });

  // Modal interactions
  $("modal-grid-picker").addEventListener("click", (e) => {
    const cell = e.target.closest("[data-pick-row]");
    if (!cell || cell.disabled) return;
    $("pick-row").value = cell.dataset.pickRow;
    $("pick-col").value = cell.dataset.pickCol;
    syncPickerPreview();
  });
  $("pick-row").addEventListener("input", syncPickerPreview);
  $("pick-col").addEventListener("input", syncPickerPreview);
  $("btn-modal-confirm").addEventListener("click", confirmAssignPosition);
  $("btn-modal-later").addEventListener("click", () => closeAssignModal(true));
  $("btn-modal-close").addEventListener("click", () => closeAssignModal(true));

  // Limits & Logs
  $("limits-form").querySelectorAll("input").forEach((el) => {
    el.addEventListener("input", () => { state.limitsDirty = true; });
  });
  $("limits-form").addEventListener("submit", saveLimits);

  $("action-filter").addEventListener("change", fetchAll);
  const ackAll = async () => {
    await fetch("/api/alerts/ack-all", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ device_id: state.activeDeviceId }),
    });
    await fetchAll();
  };
  $("btn-ack-all-banner").addEventListener("click", ackAll);
  $("btn-ack-all-table").addEventListener("click", ackAll);

  $("alert-logs-body").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-ack-id]");
    if (!btn) return;
    await fetch(`/api/alerts/${btn.dataset.ackId}/ack`, { method: "POST" });
    await fetchAll();
  });
}

function renderPumpControl() {
  const btn = $("btn-pump-toggle");
  const note = $("pump-status-note");
  if (!btn || !note) return;

  const ready = Boolean(state.relayConnected && state.relayState);
  const isOn = ready && state.relayState === "ON";
  btn.disabled = !ready || state.sendingRelay;
  setCircle("btn-pump-toggle", isOn);

  const snap = state.latestSnapshot;
  const blocked = snap && snap.add_water_relay ? snap.add_water_relay.blocked_reason : null;
  const autoNeedsWater = Boolean(snap && snap.add_water_relay && snap.add_water_relay.active && !snap.sensor_health?.display_paused);

  if (blocked === "soil_sensor_fault") {
    note.textContent = "Stopped · Soil sensor fault";
    note.classList.remove("live");
  } else if (!ready) {
    note.textContent = "Waiting for ESP32 relay";
    note.classList.remove("live");
  } else if (isOn) {
    note.textContent = state.relayAutoActive ? "Auto running · max 10s" : "Running · auto-off 10s";
    note.classList.add("live");
  } else if (autoNeedsWater && state.relayCooldown > 0) {
    note.textContent = `Auto soak cooldown (${state.relayCooldown}s)`;
    note.classList.add("live");
  } else if (autoNeedsWater) {
    note.textContent = "Auto: watering ready";
    note.classList.add("live");
  } else {
    note.textContent = "ESP32 Ready · max 10s";
    note.classList.remove("live");
  }
}

async function refreshPump() {
  try {
    const devParam = state.activeDeviceId ? `?device_id=${encodeURIComponent(state.activeDeviceId)}` : "";
    const res = await fetch(`/api/relay${devParam}`);
    const data = await res.json();
    state.relayConnected = Boolean(data.connected);
    state.relayState = data.state || null;
    state.relayCooldown = Number(data.cooldown_seconds || 0);
    state.relayAutoActive = Boolean(data.auto_active);
  } catch (_) {
    state.relayConnected = false;
    state.relayState = null;
    state.relayCooldown = 0;
    state.relayAutoActive = false;
  }
  renderPumpControl();
}

async function commandPump(targetState) {
  const msg = $("pump-message");
  state.sendingRelay = true;
  msg.classList.remove("error");
  msg.textContent = targetState === "ON" ? "Turning pump ON..." : "Turning pump OFF...";
  renderPumpControl();

  try {
    const res = await fetch("/api/relay", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ device_id: state.activeDeviceId, state: targetState }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Failed to send pump command");
    state.relayState = targetState;
    msg.textContent = targetState === "ON" ? "Pump ON (auto-off after 10s)" : "Pump turned OFF";
    setTimeout(() => {
      if (msg.textContent.startsWith("Pump ")) msg.textContent = "";
    }, 3000);
    await refreshPump();
  } catch (error) {
    msg.classList.add("error");
    msg.textContent = error.message;
  } finally {
    state.sendingRelay = false;
    renderPumpControl();
  }
}

document.addEventListener("DOMContentLoaded", () => {
  initGaugeArcs();
  wireEvents();
  fetchAll();
  refreshPump();
  setInterval(fetchAll, 2500);
  setInterval(refreshPump, 2000);
});
