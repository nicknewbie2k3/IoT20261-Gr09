const state = {
  settingsLoaded: false,
  formDirty: false,
  latestSnapshot: null,
  latestHistory: null,
  activeTab: "targets",
};

const PRESETS = {
  optimal: {
    water_target: 1200, water_min: 600, water_max: 1800, water_tolerance: 50, water_sensor_max: 2000,
    soil_target: 60, soil_min: 30, soil_max: 85, soil_tolerance: 5, soil_dry_raw: 2500, soil_wet_raw: 1050,
    temp_target: 25.0, temp_min: 20.0, temp_max: 30.0, temp_tolerance: 0.5,
    humidity_target: 65.0, humidity_min: 50.0, humidity_max: 75.0, humidity_tolerance: 2.0,
  },
  high_water: {
    water_target: 1650, water_min: 900, water_max: 1950, water_tolerance: 50, water_sensor_max: 2000,
    soil_target: 75, soil_min: 45, soil_max: 90, soil_tolerance: 5, soil_dry_raw: 2500, soil_wet_raw: 1050,
    temp_target: 24.5, temp_min: 20.0, temp_max: 29.0, temp_tolerance: 0.5,
    humidity_target: 62.0, humidity_min: 48.0, humidity_max: 75.0, humidity_tolerance: 2.0,
  },
  cool_humid: {
    water_target: 1400, water_min: 800, water_max: 1850, water_tolerance: 50, water_sensor_max: 2000,
    soil_target: 70, soil_min: 40, soil_max: 88, soil_tolerance: 5, soil_dry_raw: 2500, soil_wet_raw: 1050,
    temp_target: 22.5, temp_min: 19.0, temp_max: 27.0, temp_tolerance: 0.5,
    humidity_target: 76.0, humidity_min: 60.0, humidity_max: 86.0, humidity_tolerance: 2.0,
  },
};

const $ = (id) => document.getElementById(id);
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

function pillClass(item) {
  if (!item) return "neutral";
  if (item.inactive || item.status === "INACTIVE") return "warn";
  if (item.alert && item.alert.active) return item.alert.severity === "CRITICAL" ? "crit" : "warn";
  if (item.status === "ON_TARGET") return "ok";
  if (item.status === "PAUSED") return "neutral";
  return "active";
}

function setBar(prefix, val, target, minVal, maxVal, lo, hi) {
  const span = Math.max(hi - lo, 1);
  const pct = (v) => clamp(((v - lo) / span) * 100, 0, 100);
  const safe = $(`${prefix}-safe-zone`);
  const left = pct(minVal);
  const right = pct(maxVal);
  safe.style.left = `${left}%`;
  safe.style.width = `${Math.max(right - left, 2)}%`;
  $(`${prefix}-target-pin`).style.left = `${pct(target)}%`;
  $(`${prefix}-current-pin`).style.left = `${pct(val)}%`;
}

function switchTab(tabName) {
  state.activeTab = tabName;
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === tabName));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
  if (tabName === "trends" && state.latestHistory && state.latestSnapshot) {
    renderCharts(state.latestHistory, state.latestSnapshot.settings);
  }
}

function renderSnapshot(snapshot, unackAlerts) {
  state.latestSnapshot = snapshot;
  const { settings, analysis, sim_enabled, server_time, sensor_health } = snapshot;
  const health = sensor_health || { display_paused: false, any_inactive: false, per_sensor: {} };
  const isPaused = Boolean(health.display_paused && !sim_enabled);

  $("last-sync").textContent = isPaused
    ? `Paused (last data ${health.last_seen_text || "--"} ago)`
    : ((server_time || "").slice(11, 19) || "--:--:--");
  $("db-dot").className = isPaused ? "dot warn" : "dot online";
  $("db-status-text").textContent = isPaused
    ? "Sensors Inactive · Display Paused"
    : "Layerbase PostgreSQL";

  // Inactive Sensor Banner & Trends Paused State
  $("inactive-banner").classList.toggle("hidden", !isPaused);
  if (isPaused) {
    $("inactive-banner-msg").textContent = health.message;
  }
  $("trends-paused-note").classList.toggle("hidden", !isPaused);
  $("charts-grid").classList.toggle("paused", isPaused);

  const headerTag = $("header-mode-tag");
  if (headerTag) {
    headerTag.textContent = isPaused ? "Live DB · Paused" : "Live DB";
    headerTag.classList.toggle("paused", isPaused);
  }
  $("mode-pill").textContent = isPaused ? "Display Paused" : "Live DB";
  $("mode-pill").className = `pill ${isPaused ? "warn" : "neutral"}`;

  const autoOn = Boolean(settings.auto_control_enabled);
  $("btn-auto-toggle").className = `auto-btn ${autoOn ? "on" : "off"}`;
  $("auto-toggle-label").textContent = autoOn ? "Auto: ON" : "Auto: PAUSED";

  // Alert Strip & Tab Badge
  const activeAlerts = ["water_level", "soil_moisture", "temperature", "humidity"]
    .map((k) => analysis[k] && analysis[k].alert)
    .filter((a) => a && a.active);
  const unackCount = (unackAlerts || []).length;
  const tabBadge = $("tab-alert-count");
  tabBadge.textContent = unackCount;
  tabBadge.classList.toggle("hidden", unackCount === 0);

  const banner = $("alert-banner");
  if (activeAlerts.length > 0 && !isPaused) {
    banner.classList.remove("hidden");
    $("alert-banner-list").innerHTML = activeAlerts
      .map((a) => `<span><strong>${a.severity}:</strong> ${a.message}</span>`)
      .join(" &nbsp;·&nbsp; ");
  } else {
    banner.classList.add("hidden");
  }

  // 1. Water Level
  const w = analysis.water_level;
  if (w) {
    const wPaused = Boolean(w.inactive);
    $("card-water").classList.toggle("paused", wPaused);
    $("water-current").textContent = Math.round(w.current);
    $("water-pct-display").textContent = `${w.current_percent}%`;
    $("water-target-val").textContent = Math.round(w.target);
    $("water-range-val").textContent = `${Math.round(w.min)}–${Math.round(w.max)}`;
    const badge = $("water-status-badge");
    badge.textContent = wPaused ? "INACTIVE" : (w.alert.active ? w.alert.severity : w.status.replace("_", " "));
    badge.className = `pill ${pillClass(w)}`;

    const foot = $("water-actuator-chip");
    if (wPaused) {
      foot.textContent = "Paused · Sensor inactive";
      foot.classList.remove("running");
    } else if (w.action === "INCREASE") {
      foot.textContent = `Water Pump · ${w.intensity_percent}% (~${w.metrics.flow_rate_ml_min} ml/min)`;
      foot.classList.add("running");
    } else if (w.action === "DECREASE") {
      foot.textContent = `Drain Valve · ${w.intensity_percent}% (~${w.metrics.flow_rate_ml_min} ml/min)`;
      foot.classList.add("running");
    } else {
      foot.textContent = w.status === "PAUSED" ? "Paused" : "On Target · Idle";
      foot.classList.remove("running");
    }
    setBar("water", w.current, w.target, w.min, w.max, 0, settings.water_sensor_max || 2000);
    $("reason-water").textContent = w.reason;
  }

  // 2. Dirt Moisture (%)
  const s = analysis.soil_moisture;
  if (s) {
    const sPaused = Boolean(s.inactive);
    $("card-soil").classList.toggle("paused", sPaused);
    $("soil-current").textContent = s.current.toFixed(1);
    $("soil-raw-display").textContent = `${s.current_raw} raw`;
    $("soil-target-val").textContent = Math.round(s.target);
    $("soil-range-val").textContent = `${Math.round(s.min)}–${Math.round(s.max)}%`;
    const badge = $("soil-status-badge");
    badge.textContent = sPaused ? "INACTIVE" : (s.alert.active ? s.alert.severity : s.status.replace("_", " "));
    badge.className = `pill ${pillClass(s)}`;

    const foot = $("soil-actuator-chip");
    if (sPaused) {
      foot.textContent = "Paused · Sensor inactive";
      foot.classList.remove("running");
    } else if (s.action === "INCREASE") {
      foot.textContent = `Drip Irrigation · ${s.intensity_percent}% (~${s.metrics.flow_rate_ml_min} ml/min)`;
      foot.classList.add("running");
    } else if (s.action === "DECREASE") {
      foot.textContent = `Soil Aeration · ${s.intensity_percent}%`;
      foot.classList.add("running");
    } else {
      foot.textContent = s.status === "PAUSED" ? "Paused" : "On Target · Idle";
      foot.classList.remove("running");
    }
    setBar("soil", s.current, s.target, s.min, s.max, 0, 100);
    $("reason-soil").textContent = s.reason;
  }

  // 3. Temperature
  const t = analysis.temperature;
  if (t) {
    const tPaused = Boolean(t.inactive);
    $("card-temp").classList.toggle("paused", tPaused);
    $("temp-current").textContent = t.current.toFixed(1);
    $("temp-target-val").textContent = t.target.toFixed(1);
    $("temp-range-val").textContent = `${t.min.toFixed(0)}–${t.max.toFixed(0)}°C`;
    const badge = $("temp-status-badge");
    badge.textContent = tPaused ? "INACTIVE" : (t.alert.active ? t.alert.severity : t.status.replace("_", " "));
    badge.className = `pill ${pillClass(t)}`;

    const foot = $("temp-actuator-chip");
    if (tPaused) {
      foot.textContent = "Paused · Sensor inactive";
      foot.classList.remove("running");
    } else if (t.action === "DECREASE") {
      foot.textContent = `Cooling Fan · ${t.intensity_percent}% (${t.metrics.fan_rpm} RPM)`;
      foot.classList.add("running");
    } else if (t.action === "INCREASE") {
      foot.textContent = `Heater · ${t.intensity_percent}% duty`;
      foot.classList.add("running");
    } else {
      foot.textContent = t.status === "PAUSED" ? "Paused" : "On Target · Idle";
      foot.classList.remove("running");
    }
    setBar("temp", t.current, t.target, t.min, t.max, 10, 45);
    $("reason-temp").textContent = t.reason;
  }

  // 4. Humidity
  const h = analysis.humidity;
  if (h) {
    const hPaused = Boolean(h.inactive);
    $("card-humidity").classList.toggle("paused", hPaused);
    $("humidity-current").textContent = h.current.toFixed(1);
    $("humidity-target-val").textContent = h.target.toFixed(1);
    $("humidity-range-val").textContent = `${h.min.toFixed(0)}–${h.max.toFixed(0)}%`;
    const badge = $("humidity-status-badge");
    badge.textContent = hPaused ? "INACTIVE" : (h.alert.active ? h.alert.severity : h.status.replace("_", " "));
    badge.className = `pill ${pillClass(h)}`;

    const foot = $("humidity-actuator-chip");
    if (hPaused) {
      foot.textContent = "Paused · Sensor inactive";
      foot.classList.remove("running");
    } else if (h.action === "INCREASE") {
      foot.textContent = `Mist Humidifier · ${h.intensity_percent}%`;
      foot.classList.add("running");
    } else if (h.action === "DECREASE") {
      foot.textContent = `Dehumidifier · ${h.intensity_percent}%`;
      foot.classList.add("running");
    } else {
      foot.textContent = h.status === "PAUSED" ? "Paused" : "On Target · Idle";
      foot.classList.remove("running");
    }
    setBar("humidity", h.current, h.target, h.min, h.max, 0, 100);
    $("reason-humidity").textContent = h.reason;
  }

  if (!state.settingsLoaded || !state.formDirty) {
    populateForm(settings);
    state.settingsLoaded = true;
  }
}

function populateForm(s) {
  const keys = [
    "water_target", "water_min", "water_max", "water_tolerance", "water_sensor_max",
    "soil_target", "soil_min", "soil_max", "soil_tolerance", "soil_dry_raw", "soil_wet_raw",
    "temp_target", "temp_min", "temp_max", "temp_tolerance",
    "humidity_target", "humidity_min", "humidity_max", "humidity_tolerance",
    "sensor_timeout_seconds",
  ];
  for (const k of keys) {
    if ($(k) && s[k] !== undefined) $(k).value = s[k];
  }
  $("water_target_slider").max = s.water_sensor_max || 2000;
  $("water_target_slider").value = s.water_target;
  $("soil_target_slider").value = s.soil_target;
  $("temp_target_slider").value = s.temp_target;
  $("humidity_target_slider").value = s.humidity_target;
  updatePctHints();
}

function updatePctHints() {
  const wMax = Math.max(parseFloat($("water_sensor_max").value) || 2000, 1);
  const wPct = clamp(((parseFloat($("water_target").value) || 0) / wMax) * 100, 0, 100).toFixed(0);
  $("form-water-pct-hint").textContent = `${wPct}%`;
  $("water_target_slider").max = wMax;

  const dry = parseInt($("soil_dry_raw").value, 10) || 2500;
  const wet = parseInt($("soil_wet_raw").value, 10) || 1050;
  $("form-soil-calib-hint").textContent = `Dry ${dry} · Wet ${wet}`;
}

function drawChart(canvasId, points, color, targetVal, minVal, maxVal) {
  const canvas = $(canvasId);
  if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  if (rect.width === 0) return;

  const dpr = window.devicePixelRatio || 1;
  const w = rect.width;
  const h = 180;
  canvas.width = w * dpr;
  canvas.height = h * dpr;

  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);

  const pad = { top: 14, right: 14, bottom: 24, left: 42 };
  const pw = w - pad.left - pad.right;
  const ph = h - pad.top - pad.bottom;

  if (!points || points.length === 0) {
    ctx.fillStyle = "#8b9bb4";
    ctx.font = "12px Inter, sans-serif";
    ctx.fillText("No readings yet", pad.left + 8, h / 2);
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

  ctx.strokeStyle = "rgba(148,163,184,0.12)";
  ctx.fillStyle = "#8b9bb4";
  ctx.font = "11px Inter, sans-serif";
  for (let i = 0; i <= 4; i++) {
    const val = yMin + ((yMax - yMin) * i) / 4;
    const y = yAt(val);
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(w - pad.right, y);
    ctx.stroke();
    ctx.fillText(`${Math.round(val * 10) / 10}`, 4, y + 4);
  }

  const refLine = (v, stroke) => {
    if (v === null || v === undefined) return;
    const y = yAt(v);
    ctx.save();
    ctx.setLineDash([5, 4]);
    ctx.strokeStyle = stroke;
    ctx.lineWidth = 1.3;
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(w - pad.right, y);
    ctx.stroke();
    ctx.restore();
  };

  refLine(minVal, "rgba(239, 68, 68, 0.65)");
  refLine(maxVal, "rgba(239, 68, 68, 0.65)");
  refLine(targetVal, "#fde047");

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

  const grad = ctx.createLinearGradient(0, pad.top, 0, pad.top + ph);
  grad.addColorStop(0, color + "2e");
  grad.addColorStop(1, color + "00");
  ctx.lineTo(xAt(points.length - 1), pad.top + ph);
  ctx.lineTo(xAt(0), pad.top + ph);
  ctx.closePath();
  ctx.fillStyle = grad;
  ctx.fill();

  ctx.fillStyle = "#8b9bb4";
  ctx.font = "10px Inter, sans-serif";
  ctx.fillText((points[0].t || "").slice(11, 19), pad.left, h - 6);
  ctx.fillText((points[points.length - 1].t || "").slice(11, 19), w - pad.right - 44, h - 6);
}

function renderCharts(hist, s) {
  drawChart("chart-water", (hist.water_level || []).map((r) => ({ v: r.water_level_raw, t: r.recorded_at })), "#38bdf8", s.water_target, s.water_min, s.water_max);
  drawChart("chart-soil", (hist.soil_moisture || []).map((r) => ({ v: r.soil_moisture_pct, t: r.recorded_at })), "#f59e0b", s.soil_target, s.soil_min, s.soil_max);
  drawChart("chart-temp", (hist.dht11 || []).map((r) => ({ v: r.temperature, t: r.recorded_at })), "#fb7185", s.temp_target, s.temp_min, s.temp_max);
  drawChart("chart-humidity", (hist.dht11 || []).map((r) => ({ v: r.humidity, t: r.recorded_at })), "#34d399", s.humidity_target, s.humidity_min, s.humidity_max);
}

function renderActionLogs(rows) {
  const tbody = $("action-logs-body");
  if (!rows || rows.length === 0) {
    tbody.innerHTML = '<tr><td colspan="5" class="empty">No actions logged yet.</td></tr>';
    return;
  }
  tbody.innerHTML = rows
    .map((r) => {
      const cls = r.action === "HOLD" ? "ok" : "active";
      return `
        <tr>
          <td style="white-space:nowrap">${r.created_at.slice(11, 19)}</td>
          <td><strong>${r.actuator.replace("_", " ")}</strong></td>
          <td><span class="pill ${cls}">${r.action} ${r.intensity_percent}%</span></td>
          <td style="white-space:nowrap">${r.current_value} → ${r.target_value}</td>
          <td>${r.reason}</td>
        </tr>
      `;
    })
    .join("");
}

function renderAlertLogs(rows) {
  const tbody = $("alert-logs-body");
  if (!rows || rows.length === 0) {
    tbody.innerHTML = '<tr><td colspan="4" class="empty">No alerts yet.</td></tr>';
    return;
  }
  tbody.innerHTML = rows
    .map((r) => {
      const cls = r.severity === "CRITICAL" ? "crit" : r.severity === "WARNING" ? "warn" : "ok";
      const status = r.acknowledged
        ? '<span class="ack-done">Acked</span>'
        : `<button class="ack-btn" data-ack-id="${r.id}" type="button">Ack</button>`;
      return `
        <tr>
          <td style="white-space:nowrap">${r.created_at.slice(11, 19)}</td>
          <td><span class="pill ${cls}">${r.severity}</span></td>
          <td>${r.message}</td>
          <td>${status}</td>
        </tr>
      `;
    })
    .join("");
}

async function fetchAll() {
  try {
    const paramFilter = $("action-filter").value;
    const actionUrl = paramFilter
      ? `/api/logs/actions?limit=40&parameter=${encodeURIComponent(paramFilter)}`
      : "/api/logs/actions?limit=40";

    const [stateRes, histRes, actionRes, alertRes] = await Promise.all([
      fetch("/api/state").then((r) => r.json()),
      fetch("/api/history?limit=60").then((r) => r.json()),
      fetch(actionUrl).then((r) => r.json()),
      fetch("/api/logs/alerts?limit=40").then((r) => r.json()),
    ]);

    if (stateRes.ok) renderSnapshot(stateRes.data, stateRes.unacknowledged_alerts);
    if (histRes.ok) {
      state.latestHistory = histRes.data;
      if (state.activeTab === "trends" && stateRes.ok) {
        renderCharts(histRes.data, stateRes.data.settings);
      }
    }
    if (actionRes.ok) renderActionLogs(actionRes.data);
    if (alertRes.ok) renderAlertLogs(alertRes.data);
  } catch (err) {
    $("db-dot").className = "dot offline";
    $("db-status-text").textContent = "Reconnecting...";
  }
}

async function saveSettings(e) {
  e.preventDefault();
  const btn = $("btn-save");
  const fb = $("save-feedback");
  btn.disabled = true;
  fb.className = "save-feedback";
  fb.textContent = "Saving...";

  const payload = {
    water_target: parseInt($("water_target").value, 10),
    water_min: parseInt($("water_min").value, 10),
    water_max: parseInt($("water_max").value, 10),
    water_tolerance: parseInt($("water_tolerance").value, 10),
    water_sensor_max: parseInt($("water_sensor_max").value, 10),
    soil_target: parseInt($("soil_target").value, 10),
    soil_min: parseInt($("soil_min").value, 10),
    soil_max: parseInt($("soil_max").value, 10),
    soil_tolerance: parseInt($("soil_tolerance").value, 10),
    soil_dry_raw: parseInt($("soil_dry_raw").value, 10),
    soil_wet_raw: parseInt($("soil_wet_raw").value, 10),
    temp_target: parseFloat($("temp_target").value),
    temp_min: parseFloat($("temp_min").value),
    temp_max: parseFloat($("temp_max").value),
    temp_tolerance: parseFloat($("temp_tolerance").value),
    humidity_target: parseFloat($("humidity_target").value),
    humidity_min: parseFloat($("humidity_min").value),
    humidity_max: parseFloat($("humidity_max").value),
    humidity_tolerance: parseFloat($("humidity_tolerance").value),
    sensor_timeout_seconds: parseInt($("sensor_timeout_seconds").value, 10),
  };

  try {
    const res = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }).then((r) => r.json());

    if (!res.ok) {
      fb.className = "save-feedback error";
      fb.textContent = res.error || "Save failed";
      return;
    }

    state.formDirty = false;
    fb.textContent = "Saved to Layerbase!";
    setTimeout(() => { if (fb.textContent === "Saved to Layerbase!") fb.textContent = ""; }, 3000);
    await fetchAll();
  } catch (err) {
    fb.className = "save-feedback error";
    fb.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
}

function wireEvents() {
  document.querySelectorAll(".tab").forEach((t) => {
    t.addEventListener("click", () => switchTab(t.dataset.tab));
  });

  const bind = (slider, input, extra) => {
    $(slider).addEventListener("input", () => { $(input).value = $(slider).value; state.formDirty = true; if (extra) extra(); });
    $(input).addEventListener("input", () => { $(slider).value = $(input).value; state.formDirty = true; if (extra) extra(); });
  };
  bind("water_target_slider", "water_target", updatePctHints);
  bind("soil_target_slider", "soil_target", updatePctHints);
  bind("temp_target_slider", "temp_target");
  bind("humidity_target_slider", "humidity_target");

  $("settings-form").querySelectorAll("input").forEach((el) => {
    el.addEventListener("input", () => {
      state.formDirty = true;
      if (el.id === "water_sensor_max" || el.id === "soil_dry_raw" || el.id === "soil_wet_raw") updatePctHints();
    });
  });

  $("settings-form").addEventListener("submit", saveSettings);

  $("btn-auto-toggle").addEventListener("click", async () => {
    if (!state.latestSnapshot) return;
    await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ auto_control_enabled: !state.latestSnapshot.settings.auto_control_enabled }),
    });
    await fetchAll();
  });

  document.querySelectorAll("[data-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = PRESETS[btn.dataset.preset];
      if (!p) return;
      populateForm(p);
      state.formDirty = true;
      $("save-feedback").textContent = "Preset loaded — click Save Targets";
    });
  });

  $("btn-view-alerts").addEventListener("click", () => switchTab("logs"));
  $("action-filter").addEventListener("change", fetchAll);

  const ackAll = async () => {
    await fetch("/api/alerts/ack-all", { method: "POST" });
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

document.addEventListener("DOMContentLoaded", () => {
  wireEvents();
  fetchAll();
  setInterval(fetchAll, 2500);
});
