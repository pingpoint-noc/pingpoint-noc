// ==========================================================================
// Board only: what fills the window under the table of machines (recent alerts, highest usage, latest logs, shortcuts).
// The CSS decides what shows for the room there is (container queries); this file only fills the lists.
// ==========================================================================

var BOARD_MAX_ITEMS = 20;
var BOARD_SEVERE = ["err", "crit", "alert", "emerg", "critical"];

function boardPart(className, text) {
  var el = document.createElement("span");
  el.className = className;
  el.textContent = text;
  return el;
}

function boardTone(severity) {
  var s = String(severity).toLowerCase();
  if (BOARD_SEVERE.indexOf(s) !== -1) {
    return "board-bad";
  }
  return s === "warning" ? "board-warn" : "board-calm";
}

// One entry of a list: a button, so it works with the keyboard; `parts` are its spans
function boardItem(attrs, parts) {
  var li = document.createElement("li");
  var button = document.createElement("button");
  button.type = "button";
  button.className = "board-item";
  Object.keys(attrs).forEach(function (name) {
    button.setAttribute(name, String(attrs[name]));
  });
  parts.forEach(function (part) {
    button.appendChild(part);
  });
  li.appendChild(button);
  return li;
}

// Only whole entries: the ones that wrapped out of the box are also out of the tab order
function boardTrim(list) {
  var i = 0;
  for (i = 0; i < list.children.length; i += 1) {
    list.children[i].inert = list.children[i].offsetLeft - list.offsetLeft >= list.clientWidth - 1;
  }
}

function boardFill(id, items, emptyText) {
  var list = document.getElementById(id);
  if (!list) {
    return;
  }
  var holder = beginRows(list);
  items.slice(0, BOARD_MAX_ITEMS).forEach(function (item) {
    holder.appendChild(item);
  });
  if (!items.length) {
    var none = document.createElement("li");
    none.className = "board-empty";
    none.textContent = emptyText;
    holder.appendChild(none);
  }
  commitRows(list, holder);
  boardTrim(list);
}

function boardDeviceName(id) {
  var row = PULSE.rows.filter(function (r) { return r.id === id; })[0];
  return row ? row.name : id;
}

function renderBoardAlerts() {
  if (!STATE.boardMode) {
    return;
  }
  if (STATE.alertsDown) {
    boardFill("board-alerts", [], "Alerts unavailable");
    return;
  }
  var active = (STATE.cacheActiveAlerts || []).slice().sort(function (a, b) {
    return (boardTone(a.severity) === "board-bad" ? 0 : 1) - (boardTone(b.severity) === "board-bad" ? 0 : 1) || b.fired_utc - a.fired_utc;
  });
  var resolved = (STATE.cacheAlertHistory || []).filter(function (a) { return a.status === "resolved"; })
    .sort(function (a, b) { return b.resolved_utc - a.resolved_utc; });
  var items = active.concat(resolved).map(function (al) {
    var over = al.status === "resolved";
    var head = boardPart("board-line", "");
    head.appendChild(boardPart("board-tag " + (over ? "board-good" : boardTone(al.severity)), over ? "resolved" : al.severity));
    head.appendChild(boardPart("board-name", boardDeviceName(al.device_id)));
    head.appendChild(boardPart("board-time", formatLocalShort(over ? al.resolved_utc : al.fired_utc)));
    return boardItem({ "data-alert-device": al.device_id, "data-ts": al.fired_utc, title: al.message },
      [head, boardPart("board-text", al.message)]);
  });
  boardFill("board-alerts", items, "No alerts yet");
}

// The fullest figure of each machine that answers, highest first
function renderBoardUsage() {
  var top = [];
  PULSE.rows.forEach(function (row) {
    var best = null;
    PULSE_FIGURES.forEach(function (f) {
      var value = row[f[0]];
      if (f[2] === "%" && value !== null && value !== undefined && (best === null || value > best.value)) {
        best = { id: row.id, name: row.name, what: f[1], value: value };
      }
    });
    if (best) {
      top.push(best);
    }
  });
  top.sort(function (a, b) { return b.value - a.value; });
  boardFill("board-usage", top.map(function (u) {
    var bar = boardPart("board-bar", "");
    var fill = boardPart("", "");
    fill.style.width = Math.min(100, Math.max(0, u.value)) + "%";
    bar.appendChild(fill);
    return boardItem({ "data-device": u.id, title: u.name + ": " + u.what + " " + Math.round(u.value) + "%" },
      [boardPart("board-name", u.name), boardPart("board-what", u.what), bar, boardPart("board-pct", Math.round(u.value) + "%")]);
  }), "No figures yet");
}

async function loadBoardLogs() {
  var list = document.getElementById("board-logs");
  // Not asked for while the card has no room
  if (!STATE.boardMode || !list || list.offsetParent === null) {
    return;
  }
  try {
    var data = await fetchJson("/api/logs?limit=" + BOARD_MAX_ITEMS);
    boardFill("board-logs", data.events.map(function (ev) {
      var head = boardPart("board-line", "");
      head.appendChild(boardPart("board-tag " + boardTone(ev.severity), ev.severity));
      head.appendChild(boardPart("board-name", ev.device_name || ev.device_id));
      head.appendChild(boardPart("board-time", formatLocalShort(ev.ts_utc)));
      return boardItem({ "data-view": "tab-syslog", title: ev.message }, [head, boardPart("board-text", ev.message)]);
    }), "No logs yet");
  } catch (err) {
    boardFill("board-logs", [], "Could not load the logs");
  }
}

function loadBoard() {
  if (!STATE.boardMode) {
    return;
  }
  renderBoardAlerts();
  renderBoardUsage();
  loadBoardLogs();
}

function initBoard() {
  var extra = document.getElementById("board-extra");
  if (!extra) {
    return;
  }
  extra.addEventListener("click", function (ev) {
    var target = ev.target.closest ? ev.target.closest("button") : null;
    if (!target) {
      return;
    }
    var view = target.getAttribute("data-view");
    if (view === "alerts") {
      document.getElementById("global-status-badge").click(); // leaves the board and brings the alerts up
    } else if (view) {
      openMainView(view);
    } else if (target.hasAttribute("data-alert-device")) {
      openAlertTimelineFor(target.getAttribute("data-alert-device"), Number(target.getAttribute("data-ts")));
    } else {
      selectDevice(target.getAttribute("data-device"));
    }
  });
  if (window.ResizeObserver) {
    // A list that got room (or lost it) shows the entries that fit; the logs are fetched when their card first appears
    var observer = new ResizeObserver(function (entries) {
      entries.forEach(function (entry) {
        var list = entry.target;
        if (list.id === "board-logs" && !list.children.length) {
          loadBoardLogs();
        }
        boardTrim(list);
      });
    });
    extra.querySelectorAll(".board-list").forEach(function (list) {
      observer.observe(list);
    });
  }
}
