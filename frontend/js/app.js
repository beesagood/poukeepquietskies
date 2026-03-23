/* ── POUkeepQuietSkies.org — frontend app ─────────────────────────────────── */

const API = "";   // same-origin; change to "http://localhost:8000" for dev

// Chart.js defaults
Chart.defaults.color           = "#94a3b8";
Chart.defaults.borderColor     = "rgba(56,189,248,0.1)";
Chart.defaults.font.family     = "Inter, system-ui, sans-serif";

// ── State ─────────────────────────────────────────────────────────────────────
let yearlyChart  = null;
let monthlyChart = null;
let dailyChart   = null;
let activeYear   = null;
let activeMonth  = null;

// ── Helpers ───────────────────────────────────────────────────────────────────
const fmt = (n, decimals = 0) =>
  Number(n).toLocaleString("en-US", { maximumFractionDigits: decimals });

const fmtDate = (str) => {
  if (!str) return "—";
  const [y, m, d] = str.split("-");
  return new Date(y, m - 1, d).toLocaleDateString("en-US", {
    month: "long", day: "numeric", year: "numeric",
  });
};

async function apiFetch(path) {
  const res = await fetch(API + path);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

// ── Hero / summary cards ──────────────────────────────────────────────────────
async function loadSummary() {
  try {
    const s = await apiFetch("/api/summary");

    // Hero big number
    document.getElementById("hero-minutes").textContent =
      fmt(s.current_year_minutes, 0);
    document.getElementById("hero-year").textContent =
      new Date().getFullYear();

    // Stat cards
    document.getElementById("stat-cy-minutes").textContent =
      fmt(s.current_year_minutes, 0);
    document.getElementById("stat-cy-flights").textContent =
      fmt(s.current_year_flights);
    document.getElementById("stat-alltime").textContent =
      fmt(s.all_time_minutes, 0);
    document.getElementById("stat-worst-day").textContent =
      fmt(s.worst_day_minutes, 0);
    document.getElementById("stat-worst-day-label").textContent =
      s.worst_day_date ? fmtDate(s.worst_day_date) : "no data yet";
    document.getElementById("stat-since").textContent =
      s.data_since ? fmtDate(s.data_since) : "awaiting data";

    if (s.last_updated) {
      const el = document.getElementById("last-updated");
      if (el) {
        const d = new Date(s.last_updated + "Z");
        el.textContent = d.toLocaleString();
      }
    }
  } catch (err) {
    console.warn("summary fetch failed:", err);
    document.getElementById("hero-minutes").textContent = "—";
  }
}

// ── Year selector ─────────────────────────────────────────────────────────────
async function loadYears() {
  let years;
  try {
    years = await apiFetch("/api/years");
  } catch {
    years = [];
  }

  const container = document.getElementById("year-tabs");
  container.innerHTML = "";

  if (!years.length) {
    container.innerHTML = '<span class="no-data">No historical data loaded yet.</span>';
    return;
  }

  years.forEach((y) => {
    const btn = document.createElement("button");
    btn.className = "year-btn";
    btn.textContent = y;
    btn.dataset.year = y;
    btn.addEventListener("click", () => selectYear(y));
    container.appendChild(btn);
  });

  // Default to most recent year
  selectYear(years[years.length - 1]);
}

function selectYear(year) {
  activeYear = year;
  activeMonth = null;

  document.querySelectorAll(".year-btn").forEach((b) => {
    b.classList.toggle("active", Number(b.dataset.year) === Number(year));
  });

  loadYearlyChart();
  loadMonthlyChart(year);
  hideDailyChart();
}

// ── Yearly overview chart ─────────────────────────────────────────────────────
async function loadYearlyChart() {
  const el = document.getElementById("yearly-chart");
  el.innerHTML = '<div class="loading"><span class="spinner"></span>Loading…</div>';

  let rows;
  try {
    rows = await apiFetch("/api/stats/yearly");
  } catch {
    el.innerHTML = '<div class="no-data">Unable to load yearly data.</div>';
    return;
  }

  if (!rows.length) {
    el.innerHTML = '<div class="no-data">No data available yet.<br>Start the live monitor or run the historical ingestion script.</div>';
    return;
  }

  el.innerHTML = '<div class="chart-title">Total minutes below 5,000 ft — by year</div><canvas id="yearly-canvas"></canvas>';

  const labels  = rows.map((r) => String(r.year));
  const minutes = rows.map((r) => r.total_minutes);
  const maxVal  = Math.max(...minutes);

  if (yearlyChart) yearlyChart.destroy();
  yearlyChart = new Chart(document.getElementById("yearly-canvas"), {
    type: "bar",
    data: {
      labels,
      datasets: [{
        label: "Minutes below 5,000 ft",
        data: minutes,
        backgroundColor: minutes.map((v) =>
          v === maxVal ? "rgba(239,68,68,0.7)" : "rgba(56,189,248,0.5)"
        ),
        borderColor: minutes.map((v) =>
          v === maxVal ? "#ef4444" : "#38bdf8"
        ),
        borderWidth: 1,
        borderRadius: 4,
      }],
    },
    options: chartOptions("Minutes"),
  });
}

// ── Monthly chart ─────────────────────────────────────────────────────────────
async function loadMonthlyChart(year) {
  const el = document.getElementById("monthly-chart");
  el.innerHTML = '<div class="loading"><span class="spinner"></span>Loading…</div>';

  let rows;
  try {
    rows = await apiFetch(`/api/stats/monthly/${year}`);
  } catch {
    el.innerHTML = '<div class="no-data">Unable to load monthly data.</div>';
    return;
  }

  // Fill missing months
  const byMonth = Object.fromEntries(rows.map((r) => [r.month, r]));
  const all12   = Array.from({ length: 12 }, (_, i) => {
    const m = i + 1;
    return byMonth[m] || { month: m, month_name: monthName(m), total_minutes: 0, total_flights: 0 };
  });

  el.innerHTML = `<div class="chart-title">Monthly breakdown — ${year}</div><canvas id="monthly-canvas"></canvas>`;

  if (monthlyChart) monthlyChart.destroy();
  monthlyChart = new Chart(document.getElementById("monthly-canvas"), {
    type: "bar",
    data: {
      labels: all12.map((r) => r.month_name),
      datasets: [{
        label: "Minutes below 5,000 ft",
        data: all12.map((r) => r.total_minutes),
        backgroundColor: "rgba(56,189,248,0.5)",
        borderColor: "#38bdf8",
        borderWidth: 1,
        borderRadius: 4,
      }],
    },
    options: {
      ...chartOptions("Minutes"),
      onClick(evt, elements) {
        if (elements.length) {
          const month = elements[0].index + 1;
          selectMonth(activeYear, month);
        }
      },
    },
  });

  // Add click hint
  const hint = document.createElement("p");
  hint.style.cssText = "font-size:0.75rem;color:#64748b;margin-top:0.5rem;text-align:center";
  hint.textContent = "Click a bar to see daily breakdown";
  el.appendChild(hint);
}

// ── Daily chart ───────────────────────────────────────────────────────────────
async function selectMonth(year, month) {
  activeMonth = month;
  loadDailyChart(year, month);
}

async function loadDailyChart(year, month) {
  const section = document.getElementById("daily-section");
  const el      = document.getElementById("daily-chart");
  section.hidden = false;
  el.innerHTML = '<div class="loading"><span class="spinner"></span>Loading…</div>';

  let rows;
  try {
    rows = await apiFetch(`/api/stats/daily/${year}/${month}`);
  } catch {
    el.innerHTML = '<div class="no-data">Unable to load daily data.</div>';
    return;
  }

  const mName = monthName(month);
  document.getElementById("daily-title").textContent = `Daily breakdown — ${mName} ${year}`;

  el.innerHTML = `<canvas id="daily-canvas"></canvas>`;

  if (dailyChart) dailyChart.destroy();
  dailyChart = new Chart(document.getElementById("daily-canvas"), {
    type: "bar",
    data: {
      labels: rows.map((r) => r.date.slice(8)),   // day number only
      datasets: [{
        label: "Minutes below 5,000 ft",
        data: rows.map((r) => r.minutes_below),
        backgroundColor: "rgba(245,158,11,0.55)",
        borderColor: "#f59e0b",
        borderWidth: 1,
        borderRadius: 3,
      }],
    },
    options: chartOptions("Min"),
  });
}

function hideDailyChart() {
  const section = document.getElementById("daily-section");
  if (section) section.hidden = true;
}

// ── Shared Chart.js options ───────────────────────────────────────────────────
function chartOptions(yLabel) {
  return {
    responsive: true,
    maintainAspectRatio: true,
    interaction: { mode: "index", intersect: false },
    plugins: {
      legend: { display: false },
      tooltip: {
        backgroundColor: "#0d2044",
        borderColor: "rgba(56,189,248,0.3)",
        borderWidth: 1,
        callbacks: {
          label: (ctx) => ` ${fmt(ctx.parsed.y, 1)} ${yLabel}`,
        },
      },
    },
    scales: {
      x: {
        grid: { color: "rgba(56,189,248,0.06)" },
        ticks: { color: "#64748b" },
      },
      y: {
        grid: { color: "rgba(56,189,248,0.06)" },
        ticks: {
          color: "#64748b",
          callback: (v) => fmt(v),
        },
        title: { display: true, text: yLabel, color: "#64748b", font: { size: 11 } },
      },
    },
  };
}

// ── Leaflet map ───────────────────────────────────────────────────────────────
function initMap() {
  const KPOU = [41.6265, -73.8846];
  const map  = L.map("map", { zoomControl: true }).setView(KPOU, 11);

  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
    maxZoom: 18,
  }).addTo(map);

  // 5-mile radius circle (~8047 metres)
  L.circle(KPOU, {
    radius:      8046.72,
    color:       "#38bdf8",
    fillColor:   "#38bdf8",
    fillOpacity: 0.06,
    weight:      2,
    dashArray:   "6 4",
  }).addTo(map).bindPopup("5-statute-mile monitoring radius around KPOU");

  // Airport marker
  const icon = L.divIcon({
    html: `<div style="
      width:14px;height:14px;border-radius:50%;
      background:#f59e0b;border:2px solid #fff;
      box-shadow:0 0 6px rgba(245,158,11,0.8)">
    </div>`,
    iconSize: [14, 14],
    iconAnchor: [7, 7],
    className: "",
  });

  L.marker(KPOU, { icon })
    .addTo(map)
    .bindPopup("<strong>KPOU</strong><br>Hudson Valley Regional Airport<br>Poughkeepsie, NY");
}

// ── Util ──────────────────────────────────────────────────────────────────────
function monthName(m) {
  return ["Jan","Feb","Mar","Apr","May","Jun",
          "Jul","Aug","Sep","Oct","Nov","Dec"][m - 1];
}

// ── Boot ──────────────────────────────────────────────────────────────────────
document.addEventListener("DOMContentLoaded", () => {
  loadSummary();
  loadYears();
  initMap();

  // Refresh summary every 2 minutes
  setInterval(loadSummary, 120_000);
});
