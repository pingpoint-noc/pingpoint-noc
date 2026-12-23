// ==========================================================================
// Pulse board (Overview): one row per machine, one cell per slice of the window.
// The cells come from /api/fleet/pulse: d down, f switched off, c critical alert, w warning alert, o ok, n no data.
// It is an ARIA grid with one tab stop (roving tabindex): arrows move, Home/End jump along the row, Enter opens that moment on
// the Incident Timeline. State is never only a colour: each cell has its own height and pattern, and a text label.
// ==========================================================================

var PULSE_WORDS = { d: "down", f: "switched off", c: "critical alert", w: "warning alert", o: "ok", n: "no data" };
var PULSE_NOW_WORDS = { ok: "up", down: "down", off: "off", unknown: "pending" };
var PULSE = { rows: [], pos: null, scrolledFor: null };

function pulseCellTitle(data, index) {
  var from = data.start_utc + index * data.bucket_seconds;
  var to = from + data.bucket_seconds;
  return formatLocalShort(from) + " to " + formatLocalShort(to);
}

function pulseOpenTimeline(deviceId, ts) {
  // Same jump as an alert card, without the alert: the timeline centres on the instant of the cell
  routeBatch(function () {
    var deviceSelect = document.getElementById("device-select");
    if (deviceSelect && deviceId !== STATE.deviceId) {
      deviceSelect.value = deviceId;
      deviceSelect.dispatchEvent(new Event("change"));
    }
    STATE.timelineAtUtc = ts;
    switchTab("tab-timeline");
  });
  loadTimeline();
}

function pulseSummary(row) {
  var counts = { d: 0, c: 0, w: 0 };
  var i = 0;
  for (i = 0; i < row.cells.length; i += 1) {
    if (counts[row.cells.charAt(i)] !== undefined) {
      counts[row.cells.charAt(i)] += 1;
    }
  }
  var parts = [];
  if (counts.d) {
    parts.push(counts.d + " down");
  }
  if (counts.c) {
    parts.push(counts.c + " critical");
  }
  if (counts.w) {
    parts.push(counts.w + " warning");
  }
  return parts.length ? parts.join(", ") + " of " + row.cells.length + " slices" : "no problems in the window";
}

function renderPulse(data) {
  var board = document.getElementById("pulse-board");
  var empty = document.getElementById("pulse-empty");
  var axis = document.getElementById("pulse-axis");
  if (!board) {
    return;
  }
  PULSE.rows = data.rows;
  board.style.setProperty("--pulse-n", String(data.cells));
  board.textContent = "";
  if (empty) {
    empty.classList.toggle("hidden", data.rows.length > 0);
  }
  if (axis) {
    axis.classList.toggle("hidden", data.rows.length === 0);
    axis.style.setProperty("--pulse-n", String(data.cells));
    axis.querySelector(".pulse-axis-from").textContent = formatLocalShort(data.start_utc);
  }
  var r = 0;
  var c = 0;
  if (PULSE.pos === null || PULSE.pos.r >= data.rows.length || PULSE.pos.c >= data.cells) {
    PULSE.pos = { r: 0, c: Math.max(0, data.cells - 1) };
  }
  for (r = 0; r < data.rows.length; r += 1) {
    var row = data.rows[r];
    var el = document.createElement("div");
    el.className = "pulse-row";
    el.setAttribute("role", "row");
    el.style.setProperty("--pulse-n", String(data.cells));

    var head = document.createElement("div");
    head.className = "pulse-head";
    head.setAttribute("role", "rowheader");
    var name = document.createElement("button");
    name.type = "button";
    name.className = "pulse-name";
    name.setAttribute("data-device", row.id);
    name.setAttribute("title", "Select " + row.name);
    name.textContent = row.name;
    head.appendChild(name);
    el.appendChild(head);

    for (c = 0; c < data.cells; c += 1) {
      var state = row.cells.charAt(c);
      var cell = document.createElement("div");
      cell.className = "pulse-cell pulse-c-" + state;
      cell.setAttribute("role", "gridcell");
      cell.setAttribute("data-r", String(r));
      cell.setAttribute("data-c", String(c));
      cell.setAttribute("tabindex", PULSE.pos.r === r && PULSE.pos.c === c ? "0" : "-1");
      var when = pulseCellTitle(data, c);
      cell.setAttribute("aria-label", when + ", " + PULSE_WORDS[state]);
      cell.setAttribute("title", when + ": " + PULSE_WORDS[state]);
      cell.setAttribute("data-ts", String(data.start_utc + c * data.bucket_seconds + Math.floor(data.bucket_seconds / 2)));
      cell.appendChild(document.createElement("span"));
      el.appendChild(cell);
    }

    var now = document.createElement("div");
    now.className = "pulse-now pulse-now-" + row.now;
    now.setAttribute("role", "gridcell");
    now.setAttribute("title", pulseSummary(row));
    now.textContent = PULSE_NOW_WORDS[row.now] || row.now;
    el.appendChild(now);
    board.appendChild(el);
  }
  // Where the board scrolls sideways (phones) the latest slices are the ones that matter: start at the right end once per window
  var scroller = board.parentNode;
  if (scroller && PULSE.scrolledFor !== data.range) {
    scroller.scrollLeft = scroller.scrollWidth;
    PULSE.scrolledFor = data.range;
  }
}

async function loadPulse() {
  var board = document.getElementById("pulse-board");
  if (!board || STATE.activeTab !== "tab-overview") {
    return;
  }
  // A person moving along the grid keeps it as it is until they leave
  if (board.contains(document.activeElement)) {
    return;
  }
  try {
    var req = viewKey();
    var data = await fetchJson("/api/fleet/pulse?range=" + encodeURIComponent(STATE.range));
    if (isStale(req) || board.contains(document.activeElement)) {
      return;
    }
    renderPulse(data);
    setFreshnessBadge("pulse-freshness", "ok", data.generated_utc);
  } catch (err) {
    setFreshnessBadge("pulse-freshness", "down", null);
  }
}

function pulseFocusCell(r, c) {
  var board = document.getElementById("pulse-board");
  var cell = board ? board.querySelector(".pulse-cell[data-r='" + r + "'][data-c='" + c + "']") : null;
  if (!cell) {
    return;
  }
  var old = board.querySelector(".pulse-cell[tabindex='0']");
  if (old) {
    old.setAttribute("tabindex", "-1");
  }
  cell.setAttribute("tabindex", "0");
  PULSE.pos = { r: r, c: c };
  cell.focus();
}

function initPulse() {
  var board = document.getElementById("pulse-board");
  if (!board) {
    return;
  }
  board.addEventListener("click", function (ev) {
    var name = ev.target.closest ? ev.target.closest(".pulse-name") : null;
    if (name) {
      var select = document.getElementById("device-select");
      if (select) {
        select.value = name.getAttribute("data-device");
        select.dispatchEvent(new Event("change"));
      }
      return;
    }
    var cell = ev.target.closest ? ev.target.closest(".pulse-cell") : null;
    if (cell) {
      pulseOpenTimeline(PULSE.rows[Number(cell.getAttribute("data-r"))].id, Number(cell.getAttribute("data-ts")));
    }
  });
  board.addEventListener("keydown", function (ev) {
    var cell = ev.target.closest ? ev.target.closest(".pulse-cell") : null;
    if (!cell) {
      return;
    }
    var r = Number(cell.getAttribute("data-r"));
    var c = Number(cell.getAttribute("data-c"));
    var last = PULSE.rows.length ? PULSE.rows[0].cells.length - 1 : 0;
    var key = ev.key;
    if (key === "ArrowRight") {
      pulseFocusCell(r, Math.min(last, c + 1));
    } else if (key === "ArrowLeft") {
      pulseFocusCell(r, Math.max(0, c - 1));
    } else if (key === "ArrowDown") {
      pulseFocusCell(Math.min(PULSE.rows.length - 1, r + 1), c);
    } else if (key === "ArrowUp") {
      pulseFocusCell(Math.max(0, r - 1), c);
    } else if (key === "Home") {
      pulseFocusCell(r, 0);
    } else if (key === "End") {
      pulseFocusCell(r, last);
    } else if (key === "Enter" || key === " ") {
      pulseOpenTimeline(PULSE.rows[r].id, Number(cell.getAttribute("data-ts")));
    } else {
      return;
    }
    ev.preventDefault();
  });
}
