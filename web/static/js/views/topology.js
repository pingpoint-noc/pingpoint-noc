// ==========================================================================
// Network & Infrastructure Topology View (tab-topology)
// Zero-CDN, Pure SVG Interactive Graph & Dependency Tree
// ==========================================================================

var TOPOLOGY_STATE = {
  data: null,
  panX: 40,
  panY: 30,
  scale: 1.0,
  userView: false, // true once the operator zoomed or panned by hand: a resize then leaves the view alone
  isDragging: false,
  dragStartX: 0,
  dragStartY: 0,
  selectedNodeId: null,
  filterType: "all",
  view: "map",  // "map" or "list" (the list is the default on a phone)
  lastMatching: null,
  onlyIssues: false,
  searchQuery: "",
  nodePositions: {},
  nodeOffsets: {},
  suppressClickUntil: 0,
  initialized: false
};

// Nodes the user dragged keep their place between visits (only a small map of id -> offset)
var TOPOLOGY_OFFSETS_KEY = "mininoc.topology.offsets";
function loadTopologyOffsets() {
  try {
    var raw = window.localStorage.getItem(TOPOLOGY_OFFSETS_KEY);
    var parsed = raw ? JSON.parse(raw) : {};
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch (err) {
    return {};
  }
}
function saveTopologyOffsets() {
  if (typeof updateTopologyResetButton === "function") {
    updateTopologyResetButton();
  }
  try {
    window.localStorage.setItem(TOPOLOGY_OFFSETS_KEY, JSON.stringify(TOPOLOGY_STATE.nodeOffsets));
  } catch (err) {
    /* private window or blocked storage: the offsets last until the page closes */
  }
}
TOPOLOGY_STATE.nodeOffsets = loadTopologyOffsets();

// Undo / redo of the card layout: every drag, keyboard nudge and reset first saves the map of offsets as it was.
var TOPOLOGY_UNDO_LIMIT = 50;
var topologyUndoStack = [];
var topologyRedoStack = [];

function topologySnapshot() {
  return JSON.stringify(TOPOLOGY_STATE.nodeOffsets || {});
}

function pushTopologyUndo(snapshot) {
  topologyUndoStack.push(snapshot || topologySnapshot());
  if (topologyUndoStack.length > TOPOLOGY_UNDO_LIMIT) {
    topologyUndoStack.shift();
  }
  topologyRedoStack = [];
  updateTopologyUndoButtons();
}

function applyTopologyLayout(snapshot) {
  TOPOLOGY_STATE.nodeOffsets = JSON.parse(snapshot);
  saveTopologyOffsets();
  renderTopologyGraph();
}

function undoTopologyLayout() {
  if (topologyUndoStack.length === 0) {
    return false;
  }
  topologyRedoStack.push(topologySnapshot());
  applyTopologyLayout(topologyUndoStack.pop());
  updateTopologyUndoButtons();
  return true;
}

function redoTopologyLayout() {
  if (topologyRedoStack.length === 0) {
    return false;
  }
  topologyUndoStack.push(topologySnapshot());
  applyTopologyLayout(topologyRedoStack.pop());
  updateTopologyUndoButtons();
  return true;
}

// "Reset layout" only has something to do once a card was dragged; "Fit View" is the one that refits zoom and position
function updateTopologyResetButton() {
  var resetBtn = document.getElementById("topo-zoom-reset");
  if (resetBtn) {
    resetBtn.disabled = Object.keys(TOPOLOGY_STATE.nodeOffsets || {}).length === 0;
  }
}

function updateTopologyUndoButtons() {
  updateTopologyResetButton();
  var undoBtn = document.getElementById("topo-undo");
  var redoBtn = document.getElementById("topo-redo");
  if (undoBtn) {
    undoBtn.disabled = topologyUndoStack.length === 0;
  }
  if (redoBtn) {
    redoBtn.disabled = topologyRedoStack.length === 0;
  }
}

var TOPOLOGY_MIN_SCALE = 0.15;
var TOPOLOGY_MAX_SCALE = 2.5;

// Zoom keeping the point (cx, cy), given in viewport pixels, where it is
function topologyZoomAt(cx, cy, newScale) {
  newScale = Math.max(TOPOLOGY_MIN_SCALE, Math.min(TOPOLOGY_MAX_SCALE, newScale));
  var k = newScale / TOPOLOGY_STATE.scale;
  TOPOLOGY_STATE.panX = cx - (cx - TOPOLOGY_STATE.panX) * k;
  TOPOLOGY_STATE.panY = cy - (cy - TOPOLOGY_STATE.panY) * k;
  TOPOLOGY_STATE.scale = newScale;
  TOPOLOGY_STATE.userView = true;
  applyTopologyTransform();
}

// Zoom from a button or the keyboard: around the centre of the panel
function topologyZoomCentered(factor) {
  var viewport = document.getElementById("topology-viewport");
  var w = viewport ? viewport.clientWidth : 800;
  var h = viewport ? viewport.clientHeight : 600;
  topologyZoomAt(w / 2, h / 2, TOPOLOGY_STATE.scale * factor);
}

var topologyRenderQueued = false;
function queueTopologyRender() {
  if (topologyRenderQueued) return;
  topologyRenderQueued = true;
  window.requestAnimationFrame(function () {
    topologyRenderQueued = false;
    renderTopologyGraph();
  });
}

// Moves one card by (dx, dy) in map units and redraws it with its links
function nudgeTopologyNode(nodeId, dx, dy) {
  var cur = TOPOLOGY_STATE.nodeOffsets[nodeId] || { x: 0, y: 0 };
  TOPOLOGY_STATE.nodeOffsets[nodeId] = { x: cur.x + dx, y: cur.y + dy };
  queueTopologyRender();
}

async function loadTopology() {
  try {
    var data = await fetchJson("/api/topology");
    TOPOLOGY_STATE.data = data;

    var genUtc = data.summary ? data.summary.generated_utc : Math.floor(Date.now() / 1000);
    setFreshnessBadge("topology-freshness", "ok", genUtc);

    var emptyEl = document.getElementById("topology-empty");
    var svgEl = document.getElementById("topology-svg");

    if (!data.nodes || data.nodes.length === 0) {
      if (emptyEl) emptyEl.classList.remove("hidden");
      if (svgEl) svgEl.classList.add("hidden");
      return;
    }

    if (emptyEl) emptyEl.classList.add("hidden");
    if (svgEl) svgEl.classList.remove("hidden");

    renderTopologyGraph();
  } catch (err) {
    setFreshnessBadge("topology-freshness", "stale", null);
    var el = document.getElementById("topology-empty");
    if (el) {
      el.classList.remove("hidden");
      el.innerHTML = "<p>Failed to load topology: " + escapeHtml(err.message || String(err)) + "</p>";
    }
  }
}

// How many host cards go in one row: what pickTopologyPerRow chose for the panel, or by its width before there is a choice
function topologyHostsPerRow() {
  if (TOPOLOGY_STATE.perRow) return TOPOLOGY_STATE.perRow;
  var viewport = document.getElementById("topology-viewport");
  var w = (viewport && viewport.clientWidth) || window.innerWidth || 1200;
  if (w >= 900) return 8;
  return Math.max(2, Math.min(8, Math.floor((w - 100) / 198)));
}

// The number of cards per row (2 to 8) for the panel as it is now, width and height both: the longest row that still draws
// the whole map readably, and when none does, the one that draws it largest. A phone stays at two.
var TOPOLOGY_READABLE_SCALE = 0.8;

function pickTopologyPerRow(nodes, links) {
  var viewport = document.getElementById("topology-viewport");
  TOPOLOGY_STATE.perRow = 0;
  if (!viewport || !viewport.clientWidth || viewport.clientWidth < 500) return;
  var scales = [];
  var bestScale = 0;
  var n = 0;
  for (n = 2; n <= 8; n += 1) {
    TOPOLOGY_STATE.perRow = n;
    var layout = computeTopologyLayout(nodes, links);
    var xs = Object.keys(layout.positions).map(function (id) { return layout.positions[id]; });
    if (!xs.length) break;
    var width = Math.max.apply(null, xs.map(function (c) { return c.x + c.width; })) - Math.min.apply(null, xs.map(function (c) { return c.x; })) + 64;
    var height = Math.max.apply(null, xs.map(function (c) { return c.y + c.height; })) - Math.min.apply(null, xs.map(function (c) { return c.y; })) + 64;
    var scale = Math.min(1.2, (viewport.clientWidth - 48) / width, (viewport.clientHeight - 48) / height);
    scales.push({ n: n, scale: scale });
    bestScale = Math.max(bestScale, scale);
  }
  var enough = Math.min(bestScale, TOPOLOGY_READABLE_SCALE) - 0.001;
  TOPOLOGY_STATE.perRow = scales.reduce(function (chosen, c) { return c.scale >= enough ? c.n : chosen; }, 0);
}

// ---- The same machines as a list ------------------------------------------------------------------------------------------
// A map with pan and zoom is hard to use with a thumb, and it keeps the page from scrolling under the finger. On a touch screen the
// default is this list instead: grouped by hypervisor, the machines nothing monitors yet apart, one tap for the detail.
var TOPOLOGY_VIEW_KEY = "mininoc.topology.view";

function defaultTopologyView() {
  try {
    var saved = window.localStorage.getItem(TOPOLOGY_VIEW_KEY);
    if (saved === "map" || saved === "list") {
      return saved;
    }
  } catch (err) {
    // storage blocked: use the default below
  }
  return window.matchMedia && window.matchMedia("(pointer: coarse) and (max-width: 900px)").matches ? "list" : "map";
}

function setTopologyView(view, remember) {
  TOPOLOGY_STATE.view = view === "list" ? "list" : "map";
  if (remember) {
    try {
      window.localStorage.setItem(TOPOLOGY_VIEW_KEY, TOPOLOGY_STATE.view);
    } catch (err) {
      // not remembered, still applied
    }
  }
  var pane = document.getElementById("tab-topology");
  if (pane) {
    pane.classList.toggle("topology-as-list", TOPOLOGY_STATE.view === "list");
  }
  var buttons = document.querySelectorAll("[data-topo-view]");
  var b = 0;
  for (b = 0; b < buttons.length; b += 1) {
    var on = buttons[b].getAttribute("data-topo-view") === TOPOLOGY_STATE.view;
    buttons[b].classList.toggle("active", on);
    buttons[b].setAttribute("aria-pressed", on ? "true" : "false");
  }
  var list = document.getElementById("topology-list");
  if (list) {
    list.classList.toggle("hidden", TOPOLOGY_STATE.view !== "list");
  }
  if (TOPOLOGY_STATE.view === "list") {
    renderTopologyList();
  } else if (TOPOLOGY_STATE.data) {
    window.setTimeout(fitTopologyView, 60);  // the map was hidden: it has a size again
  }
}

function topologyRowSubtitle(node) {
  var parts = [];
  if (node.ip) {
    parts.push(node.ip);
  } else if (node.meta && node.meta.vmid) {
    parts.push("VMID " + node.meta.vmid);
  }
  parts.push((node.unmonitored ? "NEW " : "") + getNodeTypeBadge(node.type, node.meta, node.device_type));
  return parts.join(" · ");
}

function topologyListRow(node) {
  var row = document.createElement("li");
  row.className = "topo-row" + (node.unmonitored ? " topo-row-new" : "") + (TOPOLOGY_STATE.selectedNodeId === node.id ? " selected" : "");
  row.setAttribute("data-node-id", node.id);
  var main = document.createElement("button");
  main.type = "button";
  main.className = "topo-row-main";
  main.setAttribute("aria-label", "Details of " + node.label);
  var dot = document.createElement("span");
  dot.className = "topo-row-dot";
  dot.style.background = getNodeStatusColor(node.status);
  var text = document.createElement("span");
  text.className = "topo-row-text";
  var name = document.createElement("strong");
  name.textContent = node.label;
  var sub = document.createElement("span");
  sub.className = "topo-row-sub";
  sub.textContent = topologyRowSubtitle(node);
  text.appendChild(name);
  text.appendChild(sub);
  main.appendChild(dot);
  main.appendChild(text);
  if (node.active_alerts_count) {
    var alerts = document.createElement("span");
    alerts.className = "topo-row-alerts";
    alerts.textContent = String(node.active_alerts_count);
    alerts.setAttribute("aria-label", node.active_alerts_count + " active alerts");
    main.appendChild(alerts);
  }
  main.addEventListener("click", function () { selectTopologyNode(node.id); });
  row.appendChild(main);
  if (node.console && window.PingPointConsole && window.PingPointConsole.isAvailable()) {
    var term = document.createElement("a");
    term.className = "topo-row-term";
    var glyph = document.createElement("span");
    glyph.textContent = node.console.kind === "vm" ? "GUI" : ">_";
    glyph.setAttribute("aria-hidden", "true");
    var word = document.createElement("span");
    word.className = "topo-row-term-word";
    word.textContent = node.console.kind === "vm" ? "Screen" : "Terminal";
    term.append(glyph, word);
    term.setAttribute("aria-label", (node.console.kind === "vm" ? "Open the screen of " : "Open a terminal on ") + node.label);
    window.PingPointConsole.bindLink(term, node.console);
    row.appendChild(term);
  }
  return row;
}

function topologyListSection(title, nodes) {
  var section = document.createElement("section");
  section.className = "topo-section";
  var heading = document.createElement("h3");
  heading.className = "topo-section-title";
  heading.textContent = title;
  var items = document.createElement("ul");
  items.className = "topo-rows";
  nodes.forEach(function (node) { items.appendChild(topologyListRow(node)); });
  section.appendChild(heading);
  section.appendChild(items);
  return section;
}

function renderTopologyList() {
  var box = document.getElementById("topology-list");
  if (!box || !TOPOLOGY_STATE.data) {
    return;
  }
  var nodes = TOPOLOGY_STATE.data.nodes || [];
  var pieces = [];
  var placed = {};
  var network = nodes.filter(function (n) { return n.type === "router" || n.type === "server"; });
  network.forEach(function (n) { placed[n.id] = true; });
  if (network.length) {
    pieces.push(topologyListSection("Network and hosts", network));
  }
  nodes.filter(function (n) { return n.type === "hypervisor"; }).forEach(function (hv) {
    placed[hv.id] = true;
    var guests = nodes.filter(function (n) { return n.type === "guest" && n.parent_id === hv.id; });
    guests.forEach(function (g) { placed[g.id] = true; });
    var monitored = guests.filter(function (g) { return !g.unmonitored; });
    var fresh = guests.filter(function (g) { return g.unmonitored; });
    pieces.push(topologyListSection("Proxmox " + (hv.label || hv.id), [hv].concat(monitored)));
    if (fresh.length) {
      pieces.push(topologyListSection("Not monitored yet on " + (hv.label || hv.id), fresh));
    }
  });
  var rest = nodes.filter(function (n) { return !placed[n.id] && n.type !== "subnet"; });
  if (rest.length) {
    pieces.push(topologyListSection("Other machines", rest));
  }
  var empty = document.createElement("p");
  empty.className = "topo-list-empty hidden";
  empty.setAttribute("role", "status");
  empty.textContent = "No machine matches the search or the filter.";
  box.replaceChildren.apply(box, pieces.concat([empty]));
  applyTopologyListFilter(TOPOLOGY_STATE.lastMatching);
}

// The search, the type filter and "only issues" apply to the list too (the same test as the map's).
function applyTopologyListFilter(matching) {
  TOPOLOGY_STATE.lastMatching = matching;
  var box = document.getElementById("topology-list");
  if (!box) {
    return;
  }
  var visible = 0;
  var rows = box.querySelectorAll(".topo-row");
  var r = 0;
  for (r = 0; r < rows.length; r += 1) {
    var show = !matching || matching[rows[r].getAttribute("data-node-id")] === true;
    rows[r].classList.toggle("hidden", !show);
    if (show) {
      visible += 1;
    }
  }
  box.querySelectorAll(".topo-section").forEach(function (section) {
    section.classList.toggle("hidden", section.querySelectorAll(".topo-row:not(.hidden)").length === 0);
  });
  var empty = box.querySelector(".topo-list-empty");
  if (empty) {
    empty.classList.toggle("hidden", visible > 0 || rows.length === 0);
  }
}

// Cards: the height and where the three lines of text sit inside (type with its status dot, name, address). The text is
// centred in the card with the same room above the first line as below the last.
var TOPO_CARD_H = 84;
var TOPO_CARD_DOT_X = 19;  // centre of the status dot, hanging in the margin
var TOPO_CARD_TEXT_X = 34;  // one left edge for the three lines of text
// Y of the CENTRE of each line (the text is drawn centred on it): about 15 px above the first line and 14 below the last
var TOPO_CARD_BADGE_Y = 20;
var TOPO_CARD_TITLE_Y = 43;
var TOPO_CARD_SUB_Y = 65;
var TOPO_TERM_DROP = 3;  // the shortcut sits this much below the label row, clear of the alert badge hanging on the top border

function computeTopologyLayout(nodes, links) {
  var positions = {};
  var layers = {
    routers: [],
    subnets: [],
    hosts: [],
    guests: []
  };

  var i = 0;
  var typeById = {};
  nodes.forEach(function (x) { typeById[x.id] = x.type; });
  for (i = 0; i < nodes.length; i += 1) {
    var n = nodes[i];
    // A guest of something that is not a hypervisor (a VM inside an ordinary machine) hangs below it like any dependency
    var guestOfMachine = n.type === "guest" && typeById[n.parent_id] && typeById[n.parent_id] !== "hypervisor";
    if (n.type === "router") {
      layers.routers.push(n);
    } else if (n.type === "subnet") {
      layers.subnets.push(n);
    } else if (n.type === "guest" && !guestOfMachine) {
      layers.guests.push(n);
    } else {
      layers.hosts.push(n);
    }
  }

  // Vertical layer Y anchors
  var Y_ROUTER = 50;
  var Y_SUBNET = 170;
  var Y_HOST = 300;
  var Y_GUEST = 450;

  // The cards are 84 px tall so the three lines (type, name, address) have room above and below; the text is placed in
  // renderTopologyGraph (TOPO_CARD_TEXT_*).
  var CARD_ROUTER_W = 190;
  var CARD_ROUTER_H = TOPO_CARD_H;
  var CARD_SUBNET_W = 160;
  var CARD_SUBNET_H = TOPO_CARD_H;
  var CARD_HOST_W = 180;
  var CARD_HOST_H = TOPO_CARD_H;
  var CARD_GUEST_W = 164;
  var CARD_GUEST_H = TOPO_CARD_H;
  var GAP_X = 32;
  var ROW_GAP = 40;  // between two rows of cards
  var NEW_GROUP_GAP = 64;  // before the block of machines nothing monitors yet (it holds its caption and divider)
  var captions = [];

  // The host row is the widest layer: routers and subnets are centred over it so the links fan out evenly
  var perRow = topologyHostsPerRow();
  var hostsInWidestRow = Math.min(layers.hosts.length, perRow);
  var hostRowW = Math.max(0, hostsInWidestRow * (CARD_HOST_W + GAP_X) - GAP_X);
  var hostRows = Math.max(1, Math.ceil(layers.hosts.length / perRow));
  // Balanced rows (7 hosts in two rows are 4 + 3, not 6 + 1)
  perRow = Math.max(1, Math.ceil(layers.hosts.length / hostRows));
  hostsInWidestRow = Math.min(layers.hosts.length, perRow);
  hostRowW = Math.max(0, hostsInWidestRow * (CARD_HOST_W + GAP_X) - GAP_X);
  // Odd rows are shifted half a card so the lines to the second row pass through the gaps of the first, not behind its cards
  var rowStagger = hostRows > 1 ? (CARD_HOST_W + GAP_X) / 2 : 0;
  hostRowW += rowStagger;
  var ROW_STEP = CARD_HOST_H + ROW_GAP;

  // 1. Position Routers
  var totalRouterW = layers.routers.length * (CARD_ROUTER_W + GAP_X) - GAP_X;
  var routerStartX = 60 + Math.max(0, (hostRowW - totalRouterW) / 2);
  for (i = 0; i < layers.routers.length; i += 1) {
    var r = layers.routers[i];
    positions[r.id] = {
      x: routerStartX + i * (CARD_ROUTER_W + GAP_X),
      y: Y_ROUTER,
      width: CARD_ROUTER_W,
      height: CARD_ROUTER_H,
      node: r
    };
  }

  // 2. Position Subnets
  var totalSubnetW = layers.subnets.length * (CARD_SUBNET_W + GAP_X) - GAP_X;
  var subnetStartX = 60 + Math.max(0, (hostRowW - totalSubnetW) / 2);
  for (i = 0; i < layers.subnets.length; i += 1) {
    var s = layers.subnets[i];
    positions[s.id] = {
      x: subnetStartX + i * (CARD_SUBNET_W + GAP_X),
      y: Y_SUBNET,
      width: CARD_SUBNET_W,
      height: CARD_SUBNET_H,
      node: s
    };
  }

  // 3. Hosts and hypervisors. What a machine sits behind ("Behind", or the host it is hosted on) decides its row: it goes
  // below that machine, so a dependency arrow always points down. Hypervisors are a band of their own at the bottom (with room
  // for the caption of their box), so the box drawn around one never cuts through the card of a host that shared its row.
  var totalHostW = hostRowW;
  var hostStartX = 60;
  var STEP_X = CARD_HOST_W + GAP_X;
  var BAND_GAP = 24;  // extra room between rows where one hangs from the other: the arrow needs it
  var HV_BAND_GAP = 48;
  // The link to a hypervisor runs straight down: the cards above it leave that column free, half on each side, otherwise the
  // line goes behind a card and looks as if it belonged to it.
  var CENTER_GAP = 56;
  var hostById = {};
  layers.hosts.forEach(function (h) { hostById[h.id] = h; });
  var upstreamOf = function (h) {
    var up = h.depends_on || h.parent_id;
    return up && up !== h.id && hostById[up] ? up : null;
  };
  var depthOf = function (h) {
    var seen = {};
    var cur = h;
    var depth = 0;
    while (upstreamOf(cur) && !seen[cur.id]) {
      seen[cur.id] = true;
      cur = hostById[upstreamOf(cur)];
      depth += 1;
    }
    return depth;
  };
  // A machine behind a guest or a hypervisor goes below the guests, not in the bands above them (the arrow would point up)
  var guestIds = {};
  layers.guests.forEach(function (g) { guestIds[g.id] = true; });
  var behindOf = function (h) { return h.depends_on || h.parent_id; };
  var underGuest = {};
  var grew = true;
  var hypervisorIds = {};
  layers.hosts.forEach(function (h) { if (h.type === "hypervisor") hypervisorIds[h.id] = true; });
  var isUnder = function (h) {
    var up = behindOf(h);
    return !underGuest[h.id] && (guestIds[up] || underGuest[up] || hypervisorIds[up]);
  };
  var underRows = [];
  while (grew) {
    var level = layers.hosts.filter(function (h) { return h.type !== "hypervisor" && isUnder(h); });
    grew = level.length > 0;
    if (grew) underRows.push(level);
    level.forEach(function (h) { underGuest[h.id] = true; });
  }
  var carries = {};  // guests something sits behind
  underRows.forEach(function (row) { row.forEach(function (h) { carries[behindOf(h)] = true; }); });
  var plainHosts = layers.hosts.filter(function (x) { return x.type !== "hypervisor" && !underGuest[x.id]; });
  var hypervisorCards = layers.hosts.filter(function (x) { return x.type === "hypervisor"; });
  var bands = [];
  plainHosts.forEach(function (h) {
    var d = depthOf(h);
    (bands[d] = bands[d] || []).push(h);
  });
  bands = bands.filter(Boolean);

  var topHosts = bands.length ? bands[0] : [];
  var topRows = Math.ceil(topHosts.length / perRow);
  var topRowW = Math.max(0, Math.min(perRow, topHosts.length) * STEP_X - GAP_X) + (topRows > 1 ? rowStagger : 0);
  if (!topHosts.length) topRowW = hostRowW;
  var middleX = hostStartX + (topRowW - (topRows > 1 ? rowStagger : 0)) / 2;
  var looseHypervisor = hypervisorCards.some(function (h) { return !upstreamOf(h); });
  var centreOf = function (id) { return positions[id] ? positions[id].x + positions[id].width / 2 : middleX; };
  var put = function (h, x, y) {
    positions[h.id] = { x: x, y: y, width: CARD_HOST_W, height: CARD_HOST_H, node: h };
  };

  var nextRowY = Y_HOST;
  // First band: centred rows under the subnets
  var k = 0;
  for (k = 0; k < topHosts.length; k += 1) {
    var hRow = Math.floor(k / perRow);
    var hCol = k % perRow;
    var inThisRow = Math.min(perRow, topHosts.length - hRow * perRow);
    var thisRowW = inThisRow * STEP_X - GAP_X;
    var hx = hostStartX + Math.max(0, (topRowW - (topRows > 1 ? rowStagger : 0) - thisRowW) / 2) + (hRow % 2 === 1 ? rowStagger : 0) + hCol * STEP_X;
    if (looseHypervisor) {  // a lone card goes to one side too
      var onLeft = Math.ceil(inThisRow / 2);
      hx = hCol < onLeft
        ? middleX - CENTER_GAP / 2 - (onLeft - hCol) * CARD_HOST_W - (onLeft - hCol - 1) * GAP_X
        : middleX + CENTER_GAP / 2 + (hCol - onLeft) * STEP_X;
    }
    put(topHosts[k], hx, nextRowY + hRow * ROW_STEP);
  }
  nextRowY += topRows * ROW_STEP;

  // The column the line to a hypervisor takes: under the machine it sits behind
  var columnX = null;
  hypervisorCards.some(function (h) {
    if (upstreamOf(h)) columnX = upstreamOf(h);
    return columnX !== null;
  });

  // Cards of one row, each group centred under the machine it sits behind, pushed apart where they would overlap
  var placeRow = function (row, y, avoidX) {
    var groups = {};
    row.forEach(function (h) {
      var key = upstreamOf(h) || "";
      (groups[key] = groups[key] || []).push(h);
    });
    var wanted = [];
    Object.keys(groups).forEach(function (key) {
      var list = groups[key];
      var mid = key ? centreOf(key) : middleX;
      var split = avoidX !== null && Math.abs(mid - avoidX) < CARD_HOST_W / 2;
      var left = Math.ceil(list.length / 2);
      list.forEach(function (h, i) {
        var x = split
          ? (i < left ? avoidX - CENTER_GAP / 2 - (left - i) * STEP_X + GAP_X : avoidX + CENTER_GAP / 2 + (i - left) * STEP_X)
          : mid + (i - (list.length - 1) / 2) * STEP_X - CARD_HOST_W / 2;
        wanted.push({ h: h, x: x });
      });
    });
    wanted.sort(function (p, q) { return p.x - q.x; });
    var xs = wanted.map(function (w) { return w.x; });
    var i = 0;
    for (i = 1; i < xs.length; i += 1) xs[i] = Math.max(xs[i], xs[i - 1] + STEP_X);
    // pushing only goes right: give half of it back to the left so the row stays centred on its parents
    var drift = 0;
    for (i = 0; i < xs.length; i += 1) drift += xs[i] - wanted[i].x;
    drift = xs.length ? drift / xs.length : 0;
    // a branch that hangs from one side of a free-standing hypervisor's cable stays on that side
    if (looseHypervisor && row.every(function (h) { return upstreamOf(h) && centreOf(upstreamOf(h)) < middleX; })) {
      drift = Math.max(drift, xs[xs.length - 1] + CARD_HOST_W - (middleX - CENTER_GAP / 2));
    }
    for (i = 0; i < wanted.length; i += 1) put(wanted[i].h, xs[i] - drift, y);
  };

  var b = 0;
  for (b = 1; b < bands.length; b += 1) {
    var band = bands[b].slice().sort(function (p, q) { return centreOf(upstreamOf(p)) - centreOf(upstreamOf(q)); });
    var rows = Math.ceil(band.length / perRow);
    var per = Math.ceil(band.length / rows);
    var r2 = 0;
    for (r2 = 0; r2 < rows; r2 += 1) {
      if (r2 === 0) nextRowY += BAND_GAP;
      placeRow(band.slice(r2 * per, (r2 + 1) * per), nextRowY, columnX ? centreOf(columnX) : null);
      nextRowY += ROW_STEP;
    }
  }

  if (hypervisorCards.length) {
    if (plainHosts.length) nextRowY += HV_BAND_GAP;
    var hvRows = Math.ceil(hypervisorCards.length / perRow);
    var hvPer = Math.ceil(hypervisorCards.length / hvRows);
    for (b = 0; b < hvRows; b += 1) {
      placeRow(hypervisorCards.slice(b * hvPer, (b + 1) * hvPer), nextRowY, null);
      nextRowY += ROW_STEP;
    }
  }
  var guestY = plainHosts.length || hypervisorCards.length ? nextRowY - ROW_STEP + (Y_GUEST - Y_HOST) : Y_GUEST;

  // 4. Position Guests (grouped beneath parent hypervisors)
  // Map parent_id -> list of guests
  var guestsByParent = {};
  var orphanGuests = [];
  for (i = 0; i < layers.guests.length; i += 1) {
    var g = layers.guests[i];
    if (g.parent_id && positions[g.parent_id]) {
      if (!guestsByParent[g.parent_id]) {
        guestsByParent[g.parent_id] = [];
      }
      guestsByParent[g.parent_id].push(g);
    } else {
      orphanGuests.push(g);
    }
  }

  // Left to right in the order of the hypervisors; a group that would run into the previous one is pushed right
  var parentIds = Object.keys(guestsByParent).sort(function (p, q) { return centreOf(p) - centreOf(q); });
  var freeX = -Infinity;
  parentIds.forEach(function (parentId) {
    var parentMid = centreOf(parentId);
    // Machines nothing monitors yet go in a block of their own below the monitored ones (a divider and a caption are
    // drawn between the two), so they do not look like children of the containers above them.
    var monitored = guestsByParent[parentId].filter(function (x) { return !x.unmonitored; })
      .sort(function (p, q) { return (carries[p.id] ? 1 : 0) - (carries[q.id] ? 1 : 0); });
    var fresh = guestsByParent[parentId].filter(function (x) { return x.unmonitored; });
    // Guests wrap in balanced rows like the hosts (a phone gets two per row), centred under their hypervisor
    var perGuestRowOf = function (list) {
      var rows = Math.max(1, Math.ceil(list.length / topologyHostsPerRow()));
      return Math.max(1, Math.ceil(list.length / rows));
    };
    var widest = Math.max(monitored.length ? perGuestRowOf(monitored) : 0, fresh.length ? perGuestRowOf(fresh) : 0);
    var blockW = widest * (CARD_GUEST_W + GAP_X) - GAP_X;
    var mid = Math.max(parentMid, freeX + blockW / 2);
    freeX = mid + blockW / 2 + GAP_X;
    var nextY = guestY;
    [monitored, fresh].forEach(function (gList, groupIndex) {
      if (gList.length === 0) {
        return;
      }
      if (groupIndex === 1) {
        if (monitored.length > 0) {
          nextY += NEW_GROUP_GAP - ROW_GAP + 6;
        }
        captions.push({ parent: parentId, y: nextY - 30, text: "NOT MONITORED YET", rowsTop: nextY });
      }
      var perGuestRow = perGuestRowOf(gList);
      var guestRows = Math.ceil(gList.length / perGuestRow);
      var k = 0;
      for (k = 0; k < gList.length; k += 1) {
        var guest = gList[k];
        var gRow = Math.floor(k / perGuestRow);
        var gCol = k % perGuestRow;
        var inRow = Math.min(perGuestRow, gList.length - gRow * perGuestRow);
        var rowW = inRow * (CARD_GUEST_W + GAP_X) - GAP_X;
        positions[guest.id] = {
          x: mid - rowW / 2 + gCol * (CARD_GUEST_W + GAP_X),
          y: nextY + gRow * (CARD_GUEST_H + ROW_GAP),
          width: CARD_GUEST_W,
          height: CARD_GUEST_H,
          node: guest
        };
      }
      nextY += guestRows * (CARD_GUEST_H + ROW_GAP);
    });
  });

  // Orphan guests
  if (orphanGuests.length > 0) {
    var orphanStartX = Math.max(hostStartX + totalHostW + 40, freeX, 60);
    for (i = 0; i < orphanGuests.length; i += 1) {
      var og = orphanGuests[i];
      positions[og.id] = {
        x: orphanStartX + i * (CARD_GUEST_W + GAP_X),
        y: guestY,
        width: CARD_GUEST_W,
        height: CARD_GUEST_H,
        node: og
      };
    }
  }

  // What sits behind a guest: below everything drawn so far (and below the cluster box), centred under that guest
  if (underRows.length) {
    var underY = Math.max.apply(null, Object.keys(positions).map(function (id) { return positions[id].y + positions[id].height; })) +
      ROW_GAP + BAND_GAP;
    underRows.forEach(function (row) {
      var sorted = row.slice().sort(function (p, q) { return centreOf(behindOf(p)) - centreOf(behindOf(q)); });
      var xs = sorted.map(function (h) { return centreOf(behindOf(h)) - CARD_HOST_W / 2; });
      var j = 0;
      for (j = 1; j < xs.length; j += 1) xs[j] = Math.max(xs[j], xs[j - 1] + STEP_X);
      sorted.forEach(function (h, k2) { put(h, xs[k2], underY); });
      underY += ROW_STEP + BAND_GAP;
    });
  }

  // Centre the layers on each other: the hypervisor row sits over its guests (or the guests under the hosts when those
  // are wider), and the router and subnets over the host row, so one wide row does not leave the rest in a corner.
  var layerIds = function (list) {
    return list.filter(function (x) { return positions[x.id]; }).map(function (x) { return x.id; });
  };
  var layerSpan = function (ids) {
    var lo = Infinity;
    var hi = -Infinity;
    ids.forEach(function (id) {
      lo = Math.min(lo, positions[id].x);
      hi = Math.max(hi, positions[id].x + positions[id].width);
    });
    return ids.length ? { lo: lo, hi: hi, mid: (lo + hi) / 2, w: hi - lo } : null;
  };
  var shiftIds = function (ids, dx) {
    ids.forEach(function (id) { positions[id].x += dx; });
  };
  var hostIds = layerIds(layers.hosts.filter(function (h) { return !underGuest[h.id]; }));
  var guestCards = layerIds(layers.guests.concat(layers.hosts.filter(function (h) { return underGuest[h.id]; })));
  var hostSpan = layerSpan(hostIds);
  var guestSpan = layerSpan(guestCards);
  if (hostSpan && guestSpan) {
    if (guestSpan.w >= hostSpan.w) {
      shiftIds(hostIds, guestSpan.mid - hostSpan.mid);
    } else {
      shiftIds(guestCards, hostSpan.mid - guestSpan.mid);
    }
  }
  // over the first band; over the hypervisor when its cable comes straight from the subnet, so that it drops straight
  var cabled = hypervisorCards.filter(function (h) { return !upstreamOf(h); });
  hostSpan = layerSpan(layerIds(cabled.length ? cabled : topHosts.length ? topHosts : layers.hosts));
  if (hostSpan) {
    shiftIds(layerIds(layers.routers), hostSpan.mid - (layerSpan(layerIds(layers.routers)) || hostSpan).mid);
    shiftIds(layerIds(layers.subnets), hostSpan.mid - (layerSpan(layerIds(layers.subnets)) || hostSpan).mid);
  }
  // Nothing may start left of the margin
  var everyId = Object.keys(positions);
  var leftMost = Infinity;
  everyId.forEach(function (id) { leftMost = Math.min(leftMost, positions[id].x); });
  if (leftMost !== Infinity && leftMost !== 60) {
    shiftIds(everyId, 60 - leftMost);
  }

  // Calculate layout bounds
  var maxX = 800;
  var maxY = 550;
  var nid = "";
  for (nid in positions) {
    if (Object.prototype.hasOwnProperty.call(positions, nid)) {
      var pos = positions[nid];
      if (pos.x + pos.width + 80 > maxX) maxX = pos.x + pos.width + 80;
      if (pos.y + pos.height + 80 > maxY) maxY = pos.y + pos.height + 80;
    }
  }

  return {
    positions: positions,
    captions: captions,
    bounds: { width: maxX, height: maxY }
  };
}

function getNodeStatusColor(status) {
  if (status === "ok") return "var(--color-ok, #37d492)";
  if (status === "firing") return "var(--color-danger, #ff6762)";
  if (status === "degraded") return "var(--color-warn, #f9b73f)";
  if (status === "maintenance") return "var(--color-purple, #a78bfa)";
  return "var(--text-muted, #94a3b8)";
}

// What a machine that is not a router, hypervisor or guest says on its card, when its role is a telling one
var TOPOLOGY_ROLE_BADGES = { dns: "DNS", switch: "SWITCH", ap: "AP" };

function getNodeTypeBadge(type, meta, deviceType) {
  if (type === "router") return "ROUTER";
  if (type === "subnet") return "SUBNET";
  if (type === "hypervisor") return "PROXMOX";
  if (type === "guest") {
    if (meta && meta.guest_type) return meta.guest_type.toUpperCase();
    return "VM/CT";
  }
  return TOPOLOGY_ROLE_BADGES[deviceType] || "HOST";
}

function renderTopologyGraph() {
  if (!TOPOLOGY_STATE.data) return;

  var rawNodes = TOPOLOGY_STATE.data.nodes || [];
  var subnets = TOPOLOGY_STATE.data.subnets || [];
  var nodes = rawNodes.slice();

  // Add subnets as layer 1 nodes
  var s = 0;
  for (s = 0; s < subnets.length; s += 1) {
    var sub = subnets[s];
    if (!nodes.some(function (n) { return n.id === sub.id; })) {
      nodes.push({
        id: sub.id,
        label: sub.name + " (" + sub.cidr + ")",
        name: sub.name,
        type: "subnet",
        device_type: "subnet",
        status: "ok",
        ip: sub.cidr,
        meta: { interface: sub.interface_name, nodes_count: sub.nodes_count }
      });
    }
  }

  // Normalize nodes
  var i = 0;
  for (i = 0; i < nodes.length; i += 1) {
    var n = nodes[i];
    n.label = n.label || n.name || n.hostname || n.id;
    var dt = n.device_type || n.type || "server";
    if (dt === "proxmox") dt = "hypervisor";
    if (n.guest_info) dt = "guest";
    n.type = n.type || dt;
    n.parent_id = n.parent_id || n.parent_device_id || (n.guest_info ? n.guest_info.hypervisor_id : null);
    if (n.status === "healthy") n.status = "ok";
    if (n.status === "warning") n.status = "degraded";
    if (n.status === "critical") n.status = "firing";
    n.meta = n.meta || n.metrics || n.guest_info || {};
  }

  var rawLinks = TOPOLOGY_STATE.data.links || [];
  var links = [];
  for (i = 0; i < rawLinks.length; i += 1) {
    var rl = rawLinks[i];
    links.push({
      source: rl.source,
      target: rl.target,
      type: rl.type || rl.link_type || "interface",
      label: rl.label || ""
    });
  }

  // Behind the router is what the cable through its subnet already says: a second line would only run through the subnet card
  var routers = {};
  nodes.forEach(function (x) { if (x.type === "router") routers[x.id] = true; });
  var cabled = {};
  links.forEach(function (x) {
    if (routers[x.source]) {
      links.forEach(function (y) { if (y.source === x.target && y.type === "network") cabled[x.source + ">" + y.target] = true; });
    }
  });
  links = links.filter(function (x) { return x.type !== "dependency" || !cabled[x.source + ">" + x.target]; });

  if (!TOPOLOGY_STATE.userView || !TOPOLOGY_STATE.perRow) pickTopologyPerRow(nodes, links);
  var layout = computeTopologyLayout(nodes, links);
  var savedOffsets = TOPOLOGY_STATE.nodeOffsets || {};
  Object.keys(layout.positions).forEach(function (pid) {
    var off = savedOffsets[pid];
    if (off && isFinite(off.x) && isFinite(off.y)) {
      layout.positions[pid].x += off.x;
      layout.positions[pid].y += off.y;
    }
  });
  TOPOLOGY_STATE.nodePositions = layout.positions;

  var layerBackdrops = document.getElementById("topo-layer-backdrops");
  var layerLinks = document.getElementById("topo-layer-links");
  var layerNodes = document.getElementById("topo-layer-nodes");

  if (!layerBackdrops || !layerLinks || !layerNodes) return;

  layerBackdrops.innerHTML = "";
  layerLinks.innerHTML = "";
  layerNodes.innerHTML = "";

  // 1. Render Hypervisor cluster backdrops
  var pveNodes = nodes.filter(function (n) { return n.type === "hypervisor"; });
  var b = 0;
  for (b = 0; b < pveNodes.length; b += 1) {
    var pve = pveNodes[b];
    var pvePos = layout.positions[pve.id];
    if (pvePos) {
      // Find guest positions
      var guestPosList = [];
      var g = 0;
      for (g = 0; g < nodes.length; g += 1) {
        if (nodes[g].parent_id === pve.id && layout.positions[nodes[g].id]) {
          guestPosList.push(layout.positions[nodes[g].id]);
        }
      }

      if (guestPosList.length > 0) {
        var minX = pvePos.x - 32;
        var maxX = pvePos.x + pvePos.width + 32;
        var minY = pvePos.y - 44;
        var maxY = pvePos.y + pvePos.height + 20;

        for (g = 0; g < guestPosList.length; g += 1) {
          var gp = guestPosList[g];
          if (gp.x - 32 < minX) minX = gp.x - 32;
          if (gp.x + gp.width + 32 > maxX) maxX = gp.x + gp.width + 32;
          if (gp.y + gp.height + 24 > maxY) maxY = gp.y + gp.height + 24;
        }

        var bdW = maxX - minX;
        var bdH = maxY - minY;

        var bdGroup = document.createElementNS("http://www.w3.org/2000/svg", "g");
        bdGroup.innerHTML =
          '<rect class="topo-backdrop-rect" x="' + minX + '" y="' + minY + '" width="' + bdW + '" height="' + bdH + '" rx="10"></rect>' +
          '<text class="topo-backdrop-label" x="' + (minX + 22) + '" y="' + (minY + 20) + '">PROXMOX CLUSTER / ' + escapeHtml((pve.meta && pve.meta.node_name) || pve.label) + '</text>';
        // The block of machines nothing monitors yet: a divider across the cluster and its caption
        (layout.captions || []).forEach(function (cap) {
          if (cap.parent !== pve.id) {
            return;
          }
          bdGroup.innerHTML +=
            '<line class="topo-backdrop-divider" x1="' + (minX + 22) + '" y1="' + (cap.y - 18) + '" x2="' + (maxX - 22) + '" y2="' + (cap.y - 18) + '"></line>' +
            '<text class="topo-backdrop-label" x="' + (minX + 22) + '" y="' + (cap.y + 2) + '">' + escapeHtml(cap.text) + '</text>';
        });
        layerBackdrops.appendChild(bdGroup);
      }
    }
  }

  // 2. Render Links
  var l = 0;
  for (l = 0; l < links.length; l += 1) {
    var link = links[l];
    var sPos = layout.positions[link.source];
    var tPos = layout.positions[link.target];

    if (sPos && tPos) {
      var sx = sPos.x + sPos.width / 2;
      var sy = sPos.y + sPos.height;
      var tx = tPos.x + tPos.width / 2;
      var ty = tPos.y;

      if (sPos.y > tPos.y) {
        sy = sPos.y;
        ty = tPos.y + tPos.height;
      }

      var midY = (sy + ty) / 2;
      // Dependency and hosted-guest lines have an arrowhead. It is a solid triangle of its own (a line marker is cut by the dashes and grows with the
      // line), and the line stops where the head begins. Both ends of the curve are vertical, so the head is vertical too.
      var ARROW_LEN = 10;
      var STUB_LEN = 22;  // straight and vertical, between the curve and the head
      var headD = "";
      var d = "";
      var hasHead = link.type === "dependency" || link.type === "hypervisor_host";
      if (Math.abs(sPos.y - tPos.y) < sPos.height) {
        // Side by side (a card dragged, or a loop): from the facing sides, so the line does not run through both cards
        var dir = tx > sx ? 1 : -1;
        var fromX = sx + dir * sPos.width / 2;
        var toX = tx - dir * tPos.width / 2;
        var fromY = sPos.y + sPos.height / 2;
        var toY = tPos.y + tPos.height / 2;
        var endX = hasHead ? toX - dir * ARROW_LEN : toX;
        var midX = (fromX + toX) / 2;
        d = "M " + fromX + " " + fromY + " C " + midX + " " + fromY + ", " + midX + " " + toY + ", " + endX + " " + toY;
        if (hasHead) {
          headD = "M " + toX + " " + toY + " L " + endX + " " + (toY - 5) + " L " + endX + " " + (toY + 5) + " Z";
        }
      } else if (hasHead) {
        var headDir = sy > ty ? 1 : -1;  // 1: the line comes up from below, the tip points up
        var lineEndY = ty + headDir * ARROW_LEN;
        var curveEndY = ty + headDir * (ARROW_LEN + STUB_LEN);
        var curveMidY = (sy + curveEndY) / 2;
        d = "M " + sx + " " + sy + " C " + sx + " " + curveMidY + ", " + tx + " " + curveMidY + ", " + tx + " " + curveEndY +
          " L " + tx + " " + lineEndY;
        headD = "M " + tx + " " + ty + " L " + (tx - 5) + " " + lineEndY + " L " + (tx + 5) + " " + lineEndY + " Z";
      } else {
        d = "M " + sx + " " + sy + " C " + sx + " " + midY + ", " + tx + " " + midY + ", " + tx + " " + ty;
      }

      var pathEl = document.createElementNS("http://www.w3.org/2000/svg", "path");
      pathEl.setAttribute("d", d);
      var linkClass = "topo-link link-" + (link.type || "interface") + (tPos.node && tPos.node.unmonitored ? " link-new" : "");
      pathEl.setAttribute("class", linkClass);
      pathEl.setAttribute("data-source", link.source);
      pathEl.setAttribute("data-target", link.target);

      layerLinks.appendChild(pathEl);
      if (headD) {
        // right after its line: the stylesheet dims and highlights it together with the line (adjacent sibling)
        var headEl = document.createElementNS("http://www.w3.org/2000/svg", "path");
        headEl.setAttribute("d", headD);
        headEl.setAttribute("class", "topo-link-head" + (link.type === "hypervisor_host" ? " head-hosted" : ""));
        layerLinks.appendChild(headEl);
      }
    }
  }

  // 3. Render Nodes
  var nIdx = 0;
  for (nIdx = 0; nIdx < nodes.length; nIdx += 1) {
    var node = nodes[nIdx];
    var pos = layout.positions[node.id];
    if (pos) {
      var nodeGroup = document.createElementNS("http://www.w3.org/2000/svg", "g");
      var isSelected = TOPOLOGY_STATE.selectedNodeId === node.id;
      nodeGroup.setAttribute("class", "topo-node" + (isSelected ? " selected" : "") + (node.unmonitored ? " topo-node-unmonitored" : ""));
      nodeGroup.setAttribute("data-node-id", node.id);
      nodeGroup.setAttribute("tabindex", "0");
      nodeGroup.setAttribute("role", "button");
      nodeGroup.setAttribute("aria-label", node.label + " (" + node.type + ")");

      var stColor = getNodeStatusColor(node.status);
      var badgeText = (node.unmonitored ? "NEW · " : node.status === "stopped" ? "OFF · " : "") + getNodeTypeBadge(node.type, node.meta, node.device_type);
      var subText = node.ip || (node.meta && node.meta.vmid ? "VMID " + node.meta.vmid : "");
      var titleText = node.label;
      if (node.type === "subnet") {
        // The card shows the name and, below it, the range (the full "name (range)" is still the drawer title)
        titleText = node.name || node.label;
        subText = node.ip || (node.meta && node.meta.interface) || "Subnet Bus";
      }
      // Text never leaves its card: cut with an ellipsis (about 6.4 px per character) and keep the full text as a tooltip
      var maxChars = Math.max(6, Math.floor((pos.width - TOPO_CARD_TEXT_X - 14) / 6.4));
      var fitText = function (t) { t = String(t || ""); return t.length > maxChars ? t.slice(0, maxChars - 1) + "…" : t; };

      var alertBadgeSvg = "";
      if (node.active_alerts_count && node.active_alerts_count > 0) {
        // Flush with the right edge of the card and centred on its top border (K126): 2 px short of the edge it sat on the
        // start of the rounded corner, which read as almost aligned but not quite.
        var abX = pos.x + pos.width - 22;
        var abY = pos.y - 7.5;
        alertBadgeSvg =
          '<g class="topo-node-alert-badge">' +
          '<rect x="' + abX + '" y="' + abY + '" width="22" height="15" rx="7.5" fill="var(--color-danger, #ff6762)"></rect>' +
          '<text x="' + (abX + 11) + '" y="' + (abY + 7.5) + '" fill="#ffffff" font-size="9" font-weight="700" text-anchor="middle" dominant-baseline="central">' + node.active_alerts_count + '</text>' +
          '</g>';
      }

      var cardInner =
        '<rect class="topo-node-card" x="' + pos.x + '" y="' + pos.y + '" width="' + pos.width + '" height="' + pos.height + '" rx="6" ry="6"></rect>' +
        '<circle class="topo-node-dot" cx="' + (pos.x + TOPO_CARD_DOT_X) + '" cy="' + (pos.y + TOPO_CARD_BADGE_Y) + '" r="4.5" fill="' + stColor + '"></circle>' +
        '<text x="' + (pos.x + TOPO_CARD_TEXT_X) + '" y="' + (pos.y + TOPO_CARD_BADGE_Y) + '" class="topo-node-badge" fill="var(--text-muted)">' + escapeHtml(badgeText) + '</text>' +
        '<text x="' + (pos.x + TOPO_CARD_TEXT_X) + '" y="' + (pos.y + TOPO_CARD_TITLE_Y) + '" class="topo-node-title">' + escapeHtml(fitText(titleText)) + '</text>' +
        '<text x="' + (pos.x + TOPO_CARD_TEXT_X) + '" y="' + (pos.y + TOPO_CARD_SUB_Y) + '" class="topo-node-sub">' + escapeHtml(fitText(subText)) + '</text>' +
        alertBadgeSvg;

      // A machine that has a console gets a ">_" shortcut on its card: one click opens the terminal, no drawer in between
      var termSvg = "";
      var canTerminal = !!(node.console && window.PingPointConsole && window.PingPointConsole.isAvailable());
      if (canTerminal) {
        termSvg =
          '<a class="topo-node-term" aria-label="Open ' + (node.console.kind === "vm" ? "the screen" : "a terminal") + ' of ' + escapeHtml(node.label) + '">' +
          '<title>Open ' + (node.console.kind === "vm" ? "the screen" : "a terminal") + ' of ' + escapeHtml(node.label) + '</title>' +
          '<rect x="' + (pos.x + pos.width - 44) + '" y="' + (pos.y + TOPO_CARD_BADGE_Y - 11 + TOPO_TERM_DROP) + '" width="30" height="22" rx="5"></rect>' +
          '<text x="' + (pos.x + pos.width - 29) + '" y="' + (pos.y + TOPO_CARD_BADGE_Y + TOPO_TERM_DROP) + '">' + (node.console.kind === "vm" ? "GUI" : "&gt;_") + '</text></a>';
      }

      nodeGroup.innerHTML = '<title>' + escapeHtml(node.label + (node.ip ? " · " + node.ip : "")) + '</title>' + cardInner + termSvg;
      if (canTerminal) {
        (function (consoleTarget) {
          var termEl = nodeGroup.querySelector(".topo-node-term");
          ["pointerdown", "mousedown", "touchstart", "dblclick", "keydown"].forEach(function (name) {
            termEl.addEventListener(name, function (ev) { ev.stopPropagation(); });
          });
          window.PingPointConsole.bindLink(termEl, consoleTarget);
        })(node.console);
      }

      // Event listener for selection
      (function (nid) {
        nodeGroup.addEventListener("click", function (ev) {
          ev.stopPropagation();
          if (Date.now() < TOPOLOGY_STATE.suppressClickUntil) return;
          selectTopologyNode(nid);
        });
        nodeGroup.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            selectTopologyNode(nid);
            return;
          }
          // Shift + arrows move the focused card (the keyboard equivalent of dragging it)
          var step = ev.key === "ArrowLeft" ? [-20, 0] : ev.key === "ArrowRight" ? [20, 0] : ev.key === "ArrowUp" ? [0, -20] : ev.key === "ArrowDown" ? [0, 20] : null;
          if (step && ev.shiftKey) {
            ev.preventDefault();
            ev.stopPropagation();
            pushTopologyUndo();
            nudgeTopologyNode(nid, step[0], step[1]);
            saveTopologyOffsets();
            window.setTimeout(function () {
              var again = document.querySelector('.topo-node[data-node-id="' + String(nid).replace(/"/g, "") + '"]');
              if (again) again.focus();
            }, 40);
          }
        });
      })(node.id);

      layerNodes.appendChild(nodeGroup);
    }
  }

  applyTopologyTransform();
  applyTopologyFilters();
  // First draw: fit the map to the panel once (the tab may have been hidden while the data loaded)
  if (!TOPOLOGY_STATE.autoFitted) {
    TOPOLOGY_STATE.autoFitted = true;
    window.setTimeout(fitTopologyView, 80);
  }

  if (TOPOLOGY_STATE.selectedNodeId) {
    selectTopologyNode(TOPOLOGY_STATE.selectedNodeId);
  }
  if (TOPOLOGY_STATE.view === "list") {
    renderTopologyList();
  }
}

// U2: arriving in Topology, the card of the selected machine pulses for a second and is brought into view (with reduced motion it is
// only highlighted for that second).
function pulseTopologyNode() {
  if (!STATE.deviceId || STATE.activeTab !== "tab-topology") {
    return;
  }
  var node = document.querySelector('.topo-node[data-node-id="' + String(STATE.deviceId).replace(/"/g, "") + '"]');
  if (!node) {
    return;
  }
  if (node.scrollIntoView) {
    node.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
  }
  node.classList.add("pulse");
  window.setTimeout(function () { node.classList.remove("pulse"); }, 1100);
}

function applyTopologyTransform() {
  var rootGroup = document.getElementById("topology-root-group");
  if (rootGroup) {
    var transform = "translate(" + TOPOLOGY_STATE.panX + ", " + TOPOLOGY_STATE.panY + ") scale(" + TOPOLOGY_STATE.scale + ")";
    rootGroup.setAttribute("transform", transform);
  }
}

// With nodes on the map but none of them matching, a banner says why and offers to undo it.
function updateTopologyNoMatch(nodes, matching, query) {
  var box = document.getElementById("topo-no-match");
  var text = document.getElementById("topo-no-match-text");
  if (!box || !text) {
    return;
  }
  var anyMatch = false;
  var i = 0;
  for (i = 0; i < nodes.length; i += 1) {
    if (matching[nodes[i].id]) {
      anyMatch = true;
    }
  }
  var narrowed = query !== "" || TOPOLOGY_STATE.filterType !== "all" || TOPOLOGY_STATE.onlyIssues;
  var show = nodes.length > 0 && !anyMatch && narrowed;
  box.classList.toggle("hidden", !show);
  if (show) {
    var parts = [];
    if (query !== "") {
      parts.push("the search \u201c" + query + "\u201d");
    }
    if (TOPOLOGY_STATE.filterType !== "all" || TOPOLOGY_STATE.onlyIssues) {
      parts.push("the filter");
    }
    text.textContent = "No device matches " + parts.join(" and ") + ".";
  }
}

function clearTopologyFilters() {
  TOPOLOGY_STATE.searchQuery = "";
  TOPOLOGY_STATE.filterType = "all";
  TOPOLOGY_STATE.onlyIssues = false;
  var searchInput = document.getElementById("topo-search-input");
  if (searchInput) {
    searchInput.value = "";
  }
  syncTopoFilterLabel("all");
  var pills = document.querySelectorAll("[data-topo-filter]");
  var p = 0;
  for (p = 0; p < pills.length; p += 1) {
    var isAll = pills[p].getAttribute("data-topo-filter") === "all";
    pills[p].classList.toggle("active", isAll);
    pills[p].setAttribute("aria-pressed", isAll ? "true" : "false");
  }
  var issuesBtn = document.getElementById("topo-filter-issues-btn");
  if (issuesBtn) {
    issuesBtn.setAttribute("aria-pressed", "false");
  }
  applyTopologyFilters();
}

function applyTopologyFilters() {
  var query = (TOPOLOGY_STATE.searchQuery || "").trim().toLowerCase();
  var filter = TOPOLOGY_STATE.filterType || "all";
  var onlyIssues = TOPOLOGY_STATE.onlyIssues;

  var nodes = TOPOLOGY_STATE.data ? TOPOLOGY_STATE.data.nodes || [] : [];
  var nodeEls = document.querySelectorAll(".topo-node");
  var linkEls = document.querySelectorAll(".topo-link");

  var matchingNodeIds = {};

  var i = 0;
  for (i = 0; i < nodes.length; i += 1) {
    var n = nodes[i];
    var matchQuery = true;
    if (query) {
      var lbl = (n.label || "").toLowerCase();
      var ip = (n.ip || "").toLowerCase();
      var id = (n.id || "").toLowerCase();
      var vmid = (n.meta && n.meta.vmid ? String(n.meta.vmid) : "");
      matchQuery = lbl.indexOf(query) !== -1 || ip.indexOf(query) !== -1 || id.indexOf(query) !== -1 || vmid.indexOf(query) !== -1;
    }

    var matchFilter = true;
    if (filter === "router") matchFilter = n.type === "router";
    else if (filter === "proxmox") matchFilter = n.type === "hypervisor";
    else if (filter === "guest") matchFilter = n.type === "guest";
    else if (filter === "lxc") matchFilter = n.type === "guest" && (n.meta && (n.meta.guest_type === "lxc" || n.meta.guest_type === "ct"));
    else if (filter === "vm") matchFilter = n.type === "guest" && (n.meta && (n.meta.guest_type === "qemu" || n.meta.guest_type === "vm"));
    else if (filter === "host") matchFilter = n.type === "server";

    var matchIssues = true;
    if (onlyIssues) {
      matchIssues = (n.status !== "ok" && n.status !== "unknown" && n.status !== "stopped") || (n.active_alerts_count && n.active_alerts_count > 0);
    }

    if (matchQuery && matchFilter && matchIssues) {
      matchingNodeIds[n.id] = true;
    }
  }

  // Subnets are drawn by the layout (id "subnet:...") and are not in the node list: they are structure, never dimmed
  for (i = 0; i < nodeEls.length; i += 1) {
    var sid = nodeEls[i].getAttribute("data-node-id") || "";
    if (sid.indexOf("subnet:") === 0) matchingNodeIds[sid] = true;
  }

  for (i = 0; i < nodeEls.length; i += 1) {
    var el = nodeEls[i];
    var nid = el.getAttribute("data-node-id");
    if (matchingNodeIds[nid]) {
      el.classList.remove("node-dimmed");
    } else {
      el.classList.add("node-dimmed");
    }
  }

  updateTopologyNoMatch(nodes, matchingNodeIds, query);
  TOPOLOGY_STATE.lastMatching = matchingNodeIds;
  if (TOPOLOGY_STATE.view === "list") {
    applyTopologyListFilter(matchingNodeIds);
  }

  for (i = 0; i < linkEls.length; i += 1) {
    var lEl = linkEls[i];
    var src = lEl.getAttribute("data-source");
    var tgt = lEl.getAttribute("data-target");
    if (matchingNodeIds[src] && matchingNodeIds[tgt]) {
      lEl.classList.remove("link-dimmed");
    } else {
      lEl.classList.add("link-dimmed");
    }
  }
}

function selectTopologyNode(nodeId) {
  TOPOLOGY_STATE.selectedNodeId = nodeId;

  var nodeEls = document.querySelectorAll(".topo-node");
  var linkEls = document.querySelectorAll(".topo-link");
  var drawer = document.getElementById("topology-drawer");
  document.querySelectorAll(".topo-row").forEach(function (row) {
    row.classList.toggle("selected", !!nodeId && row.getAttribute("data-node-id") === nodeId);
  });

  if (!nodeId) {
    if (drawer) drawer.classList.add("hidden");
    var j = 0;
    for (j = 0; j < nodeEls.length; j += 1) nodeEls[j].classList.remove("selected");
    for (j = 0; j < linkEls.length; j += 1) linkEls[j].classList.remove("highlighted");
    return;
  }

  var node = null;
  if (TOPOLOGY_STATE.nodePositions && TOPOLOGY_STATE.nodePositions[nodeId]) {
    node = TOPOLOGY_STATE.nodePositions[nodeId].node;
  } else if (TOPOLOGY_STATE.data && TOPOLOGY_STATE.data.nodes) {
    node = TOPOLOGY_STATE.data.nodes.find(function (n) { return n.id === nodeId; });
  }

  if (!node) {
    // Gone from the map (ignored, removed): forget it, or a later redraw would reopen its dialog by itself
    TOPOLOGY_STATE.selectedNodeId = null;
    if (drawer) drawer.classList.add("hidden");
    return;
  }

  var scroller = drawer && drawer.querySelector(".drawer-scroll");
  if (scroller && drawer.getAttribute("data-node-id") !== nodeId) scroller.scrollTop = 0;
  if (drawer) drawer.setAttribute("data-node-id", nodeId);

  // Update SVG node classes
  var i = 0;
  for (i = 0; i < nodeEls.length; i += 1) {
    if (nodeEls[i].getAttribute("data-node-id") === nodeId) {
      nodeEls[i].classList.add("selected");
    } else {
      nodeEls[i].classList.remove("selected");
    }
  }

  // Highlight connected links
  for (i = 0; i < linkEls.length; i += 1) {
    var src = linkEls[i].getAttribute("data-source");
    var tgt = linkEls[i].getAttribute("data-target");
    if (src === nodeId || tgt === nodeId) {
      linkEls[i].classList.add("highlighted");
    } else {
      linkEls[i].classList.remove("highlighted");
    }
  }

  // Populate drawer
  if (!drawer) return;
  drawer.classList.remove("hidden");

  var typeBadge = document.getElementById("drawer-node-type-badge");
  var nodeName = document.getElementById("drawer-node-name");
  var nodeIp = document.getElementById("drawer-node-ip");
  var stDot = document.getElementById("drawer-status-dot");
  var stText = document.getElementById("drawer-status-text");
  var stDesc = document.getElementById("drawer-status-desc");
  var metricsList = document.getElementById("drawer-metrics-list");
  var relations = document.getElementById("drawer-relations");
  var alertsList = document.getElementById("drawer-alerts-list");
  var viewOverviewBtn = document.getElementById("drawer-view-overview-btn");

  if (typeBadge) {
    var bText = getNodeTypeBadge(node.type, node.meta, node.device_type);
    var v = (node.meta && node.meta.vendor) || node.vendor;
    if (v && v !== "Generic") {
      bText += " · " + v;
    }
    typeBadge.textContent = bText;
  }
  if (nodeName) nodeName.textContent = node.label;
  if (nodeIp) nodeIp.textContent = node.ip || (node.meta && node.meta.vmid ? "VMID " + node.meta.vmid : "No IP configured");

  if (stDot) stDot.style.background = getNodeStatusColor(node.status);
  if (stText) stText.textContent = (node.status || "unknown").toUpperCase();
  if (stDesc) {
    if (node.status === "ok") stDesc.textContent = "Node is operational and responding to health polls.";
    else if (node.status === "firing") stDesc.textContent = (node.active_alerts_count || 1) + " alert(s) currently firing on this target.";
    else if (node.status === "maintenance") stDesc.textContent = "Target is under a scheduled maintenance window.";
    else if (node.status === "degraded") stDesc.textContent = "Metrics or dependent upstream services degraded.";
    else if (node.status === "unmonitored") stDesc.textContent = "The hypervisor reports this machine, but nothing monitors it yet.";
    else stDesc.textContent = "Status unknown or target not actively polled.";
  }

  // Telemetry KPIs
  if (metricsList) {
    var meta = node.meta || {};
    var dtHtml =
      "<dt>Type</dt><dd>" + escapeHtml(node.type) + "</dd>" +
      "<dt>Health Score</dt><dd>" + escapeHtml(node.health_score !== undefined ? node.health_score + " / 100" : "100 / 100") + "</dd>";

    if (meta.vmid) {
      dtHtml += "<dt>VMID</dt><dd>" + escapeHtml(meta.vmid) + "</dd>";
      dtHtml += "<dt>Virtual Type</dt><dd>" + escapeHtml(meta.guest_type || "N/A") + "</dd>";
      dtHtml += "<dt>Guest State</dt><dd>" + escapeHtml(meta.status || "running") + "</dd>";
    }
    if (typeof meta.cpu_pct === "number") {
      dtHtml += "<dt>CPU Usage</dt><dd>" + escapeHtml(meta.cpu_pct.toFixed(1)) + " %</dd>";
    }
    if (typeof meta.mem_pct === "number") {
      dtHtml += "<dt>RAM Usage</dt><dd>" + escapeHtml(meta.mem_pct.toFixed(1)) + " %</dd>";
    }
    if (meta.node_name) {
      dtHtml += "<dt>Hypervisor Node</dt><dd>" + escapeHtml(meta.node_name) + "</dd>";
    }
    if (meta.interface_count) {
      dtHtml += "<dt>Active Interfaces</dt><dd>" + escapeHtml(meta.interface_count) + "</dd>";
    }
    if (meta.device_id) {
      dtHtml += "<dt>Device ID</dt><dd>" + escapeHtml(meta.device_id) + "</dd>";
    }
    if (meta.services && meta.services.length > 0) {
      var sHtml = "<div style='display:flex; flex-wrap:wrap; gap:4px; margin-top:2px;'>";
      var sIdx = 0;
      for (sIdx = 0; sIdx < meta.services.length; sIdx += 1) {
        var sItem = meta.services[sIdx];
        var sBadgeCls = sItem.state === "active" ? "badge-ok" : (sItem.state === "failed" ? "badge-down" : "badge-subtle");
        sHtml += "<span class='badge " + sBadgeCls + "' style='font-size:10px; padding:1px 5px;' title='" + escapeHtml((sItem.substate || sItem.state)) + "'>" + escapeHtml(sItem.service_name) + "</span>";
      }
      sHtml += "</div>";
      dtHtml += "<dt>Monitored Services</dt><dd>" + sHtml + "</dd>";
    }
    metricsList.innerHTML = dtHtml;
  }

  // Hierarchy & Relations
  if (relations) {
    var relHtml = "";
    if (node.parent_id) {
      var pNode = TOPOLOGY_STATE.data.nodes.find(function (n) { return n.id === node.parent_id; });
      var pLabel = pNode ? pNode.label : node.parent_id;
      relHtml += "<div class='relation-item'><span>Parent Hypervisor:</span> <strong>" + escapeHtml(pLabel) + "</strong></div>";
    }

    // Children
    var children = TOPOLOGY_STATE.data.nodes.filter(function (n) { return n.parent_id === node.id; });
    if (children.length > 0) {
      var chLabels = children.map(function (c) { return escapeHtml(c.label); }).join(", ");
      relHtml += "<div class='relation-item'><span>Hosted Guests (" + children.length + "):</span> <div>" + chLabels + "</div></div>";
    }

    // Connected links
    var connected = (TOPOLOGY_STATE.data.links || []).filter(function (l) { return l.source === node.id || l.target === node.id; });
    relHtml += "<div class='relation-item'><span>Connections:</span> " + connected.length + " links</div>";

    relations.innerHTML = relHtml;
  }

  // Active Alerts
  if (alertsList) {
    var metaAlerts = (node.meta && node.meta.active_alerts) || [];
    if (metaAlerts.length === 0) {
      alertsList.innerHTML = "<p class='text-muted' style='margin: 0; font-size: var(--fs-xs);'>No active alerts.</p>";
    } else {
      var aHtml = "";
      var a = 0;
      for (a = 0; a < metaAlerts.length; a += 1) {
        var alt = metaAlerts[a];
        aHtml +=
          "<div class='drawer-alert-item'>" +
          "<strong>" + escapeHtml(alt.rule_id || "ALERT") + "</strong> (" + escapeHtml(alt.severity || "warning") + ")<br>" +
          "<span>" + escapeHtml(alt.summary || alt.message || "Alert active") + "</span>" +
          "</div>";
      }
      alertsList.innerHTML = aHtml;
    }
  }

  renderWebLinks(document.getElementById("drawer-web-links"), node.web_urls);
  if (window.PingPointConsole) {
    window.PingPointConsole.renderButtons(document.getElementById("drawer-terminal"), node.console);
  }

  // A machine the hypervisor reports and nothing monitors: the card offers to add it (or ignore it) instead of an Overview
  var newGuestBox = document.getElementById("drawer-new-guest");
  if (newGuestBox) {
    newGuestBox.classList.toggle("hidden", !node.unmonitored);
    // The map redraws itself on every refresh and selects the card again: keep the form (and what is typed in it) while it is
    // still the same machine.
    var sameForm = node.unmonitored && newGuestBox.getAttribute("data-node") === node.id && newGuestBox.firstChild;
    if (!sameForm) {
      newGuestBox.innerHTML = "";
      newGuestBox.removeAttribute("data-node");
      if (node.unmonitored && node.new_guest) {
        newGuestBox.appendChild(newGuestPanel(node.new_guest, refreshAfterGuestChange));
        newGuestBox.setAttribute("data-node", node.id);
      }
    }
  }
  if (viewOverviewBtn) {
    viewOverviewBtn.classList.toggle("hidden", !!node.unmonitored);
  }

  // Inspect in Overview Button
  if (viewOverviewBtn) {
    viewOverviewBtn.onclick = function () {
      // The card of a device is the device itself; a subnet or a cluster has no Overview of its own
      var targetDev = (node.meta && node.meta.device_id) || node.id;
      if (node.type === "subnet" || !selectDevice(targetDev)) {
        switchTab("tab-overview");
      }
    };
  }
}

function initTopologyControls() {
  if (TOPOLOGY_STATE.initialized) return;
  TOPOLOGY_STATE.initialized = true;

  var viewport = document.getElementById("topology-viewport");
  var searchInput = document.getElementById("topo-search-input");
  var filterButtons = document.querySelectorAll("[data-topo-filter]");
  var issuesBtn = document.getElementById("topo-filter-issues-btn");
  var refreshBtn = document.getElementById("topology-refresh-btn");
  var closeDrawerBtn = document.getElementById("drawer-close-btn");
  watchTopologyResize(viewport);

  // Map or list: a touch screen starts on the list; the choice is remembered
  document.querySelectorAll("[data-topo-view]").forEach(function (button) {
    button.addEventListener("click", function () { setTopologyView(button.getAttribute("data-topo-view"), true); });
  });
  setTopologyView(defaultTopologyView(), false);

  var zoomInBtn = document.getElementById("topo-zoom-in");
  var zoomOutBtn = document.getElementById("topo-zoom-out");
  var zoomFitBtn = document.getElementById("topo-zoom-fit");
  var zoomResetBtn = document.getElementById("topo-zoom-reset");

  // Pointer events cover mouse, pen and touch: one pointer drags the map (or a card), two pinch to zoom
  if (viewport) {
    var pointers = {};
    var gesture = null;

    var pointerCount = function () { return Object.keys(pointers).length; };
    var pinchState = function () {
      var ids = Object.keys(pointers);
      var pa = pointers[ids[0]];
      var pc = pointers[ids[1]];
      return { dist: Math.hypot(pa.x - pc.x, pa.y - pc.y) || 1, cx: (pa.x + pc.x) / 2, cy: (pa.y + pc.y) / 2 };
    };

    viewport.addEventListener("pointerdown", function (e) {
      if (!TOPOLOGY_STATE.unlocked || (e.pointerType === "mouse" && e.button !== 0)) return;
      pointers[e.pointerId] = { x: e.clientX, y: e.clientY };
      if (pointerCount() === 2) {
        var ps0 = pinchState();
        gesture = { type: "pinch", dist: ps0.dist, scale: TOPOLOGY_STATE.scale, moved: true };
        viewport.classList.remove("dragging");
        return;
      }
      var nodeEl = e.target.closest && e.target.closest(".topo-node");
      if (nodeEl) {
        var nid = nodeEl.getAttribute("data-node-id");
        var base = TOPOLOGY_STATE.nodeOffsets[nid] || { x: 0, y: 0 };
        gesture = { type: "node", id: nid, startX: e.clientX, startY: e.clientY, baseX: base.x, baseY: base.y, moved: false, before: topologySnapshot() };
      } else {
        gesture = { type: "pan", startX: e.clientX - TOPOLOGY_STATE.panX, startY: e.clientY - TOPOLOGY_STATE.panY, moved: false };
        TOPOLOGY_STATE.isDragging = true;
        viewport.classList.add("dragging");
      }
    });

    window.addEventListener("pointermove", function (e) {
      if (!pointers[e.pointerId] || !gesture) return;
      pointers[e.pointerId] = { x: e.clientX, y: e.clientY };
      if (gesture.type === "pinch") {
        if (pointerCount() !== 2) return;
        var ps = pinchState();
        var rect = viewport.getBoundingClientRect();
        topologyZoomAt(ps.cx - rect.left, ps.cy - rect.top, gesture.scale * (ps.dist / gesture.dist));
      } else if (gesture.type === "pan") {
        var nx = e.clientX - gesture.startX;
        var ny = e.clientY - gesture.startY;
        if (Math.abs(nx - TOPOLOGY_STATE.panX) + Math.abs(ny - TOPOLOGY_STATE.panY) > 0) gesture.moved = true;
        TOPOLOGY_STATE.panX = nx;
        TOPOLOGY_STATE.panY = ny;
        TOPOLOGY_STATE.userView = true;
        applyTopologyTransform();
      } else if (gesture.type === "node") {
        var dx = e.clientX - gesture.startX;
        var dy = e.clientY - gesture.startY;
        if (!gesture.moved && Math.hypot(dx, dy) < 5) return;
        if (!gesture.moved) pushTopologyUndo(gesture.before);
        gesture.moved = true;
        TOPOLOGY_STATE.nodeOffsets[gesture.id] = { x: gesture.baseX + dx / TOPOLOGY_STATE.scale, y: gesture.baseY + dy / TOPOLOGY_STATE.scale };
        queueTopologyRender();
      }
    });

    var endPointer = function (e) {
      if (!pointers[e.pointerId]) return;
      delete pointers[e.pointerId];
      if (gesture && gesture.moved) {
        // the click that follows a drag must not select anything
        TOPOLOGY_STATE.suppressClickUntil = Date.now() + 80;
        if (gesture.type === "node") saveTopologyOffsets();
      }
      if (pointerCount() === 0 || (gesture && gesture.type === "pinch")) {
        gesture = null;
        TOPOLOGY_STATE.isDragging = false;
        viewport.classList.remove("dragging");
      }
    };
    window.addEventListener("pointerup", endPointer);
    window.addEventListener("pointercancel", endPointer);

    // Wheel (and a trackpad pinch, which arrives as ctrl + wheel) zooms around the cursor
    viewport.addEventListener("wheel", function (e) {
      if (!TOPOLOGY_STATE.unlocked && !e.ctrlKey) return;  // scrolling past the map scrolls the page
      e.preventDefault();
      var wrect = viewport.getBoundingClientRect();
      var factor = e.deltaY < 0 ? 1.1 : 0.9;
      topologyZoomAt(e.clientX - wrect.left, e.clientY - wrect.top, TOPOLOGY_STATE.scale * factor);
    }, { passive: false });

    viewport.addEventListener("click", function (e) {
      if (Date.now() < TOPOLOGY_STATE.suppressClickUntil) return;
      if (e.target.closest && !e.target.closest(".topo-node") && !e.target.closest("#topology-drawer")) {
        selectTopologyNode(null);
      }
    });

    // Keyboard on the focused map: arrows pan, + and - zoom, 0 fits to the panel
    viewport.addEventListener("keydown", function (e) {
      if (e.target !== viewport) return;
      var step = 48;
      if (e.key.indexOf("Arrow") === 0) TOPOLOGY_STATE.userView = true;
      if (e.key === "ArrowLeft") TOPOLOGY_STATE.panX += step;
      else if (e.key === "ArrowRight") TOPOLOGY_STATE.panX -= step;
      else if (e.key === "ArrowUp") TOPOLOGY_STATE.panY += step;
      else if (e.key === "ArrowDown") TOPOLOGY_STATE.panY -= step;
      else if (e.key === "+" || e.key === "=") { e.preventDefault(); topologyZoomCentered(1.2); return; }
      else if (e.key === "-" || e.key === "_") { e.preventDefault(); topologyZoomCentered(1 / 1.2); return; }
      else if (e.key === "0") { e.preventDefault(); fitTopologyView(); return; }
      else return;
      e.preventDefault();
      applyTopologyTransform();
    });
  }

  var lockBtn = document.getElementById("topo-lock");
  if (lockBtn) lockBtn.addEventListener("click", function () { setTopologyUnlocked(!TOPOLOGY_STATE.unlocked); });
  setTopologyUnlocked(false);

  // Zoom buttons (around the centre of the panel)
  if (zoomInBtn) zoomInBtn.addEventListener("click", function () { topologyZoomCentered(1.2); });
  if (zoomOutBtn) zoomOutBtn.addEventListener("click", function () { topologyZoomCentered(1 / 1.2); });
  if (zoomFitBtn) zoomFitBtn.addEventListener("click", function () { fitTopologyView(); });
  var undoBtn = document.getElementById("topo-undo");
  var redoBtn = document.getElementById("topo-redo");
  if (undoBtn) undoBtn.addEventListener("click", undoTopologyLayout);
  if (redoBtn) redoBtn.addEventListener("click", redoTopologyLayout);
  updateTopologyUndoButtons();
  // Ctrl+Z / Cmd+Z undoes a move of the cards, Ctrl+Shift+Z or Ctrl+Y redoes it (only on the Topology view, and never
  // while typing in a field: there the browser's own undo of the text must win).
  document.addEventListener("keydown", function (e) {
    if (!(e.ctrlKey || e.metaKey) || e.altKey || STATE.activeTab !== "tab-topology") return;
    var tag = e.target && e.target.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (e.target && e.target.isContentEditable)) return;
    var key = String(e.key).toLowerCase();
    var done = false;
    if (key === "z" && !e.shiftKey) done = undoTopologyLayout();
    else if ((key === "z" && e.shiftKey) || key === "y") done = redoTopologyLayout();
    else return;
    e.preventDefault();
    if (done) showToast(key === "z" && !e.shiftKey ? "Undid the last move" : "Redid the move");
  });
  // Reset: back to the automatic layout (forgets dragged cards) and fitted to the panel
  if (zoomResetBtn) {
    zoomResetBtn.addEventListener("click", function () {
      pushTopologyUndo();
      TOPOLOGY_STATE.nodeOffsets = {};
      saveTopologyOffsets();
      renderTopologyGraph();
      fitTopologyView();
    });
  }

  var noMatchBtn = document.querySelector("#topo-no-match button");
  if (noMatchBtn) {
    noMatchBtn.addEventListener("click", clearTopologyFilters);
  }

  // Search input
  if (searchInput) {
    searchInput.addEventListener("input", function () {
      TOPOLOGY_STATE.searchQuery = searchInput.value;
      applyTopologyFilters();
    });
  }

  // Type filter pills
  var b = 0;
  for (b = 0; b < filterButtons.length; b += 1) {
    (function (btn) {
      btn.addEventListener("click", function () {
        var k = 0;
        for (k = 0; k < filterButtons.length; k += 1) {
          filterButtons[k].classList.remove("active");
          filterButtons[k].setAttribute("aria-pressed", "false");
        }
        btn.classList.add("active");
        btn.setAttribute("aria-pressed", "true");
        TOPOLOGY_STATE.filterType = btn.getAttribute("data-topo-filter");
        syncTopoFilterLabel(TOPOLOGY_STATE.filterType);
        applyTopologyFilters();
      });
    })(filterButtons[b]);
  }

  // Issues toggle button
  if (issuesBtn) {
    issuesBtn.addEventListener("click", function () {
      TOPOLOGY_STATE.onlyIssues = !TOPOLOGY_STATE.onlyIssues;
      issuesBtn.setAttribute("aria-pressed", String(TOPOLOGY_STATE.onlyIssues));
      applyTopologyFilters();
    });
  }

  // Refresh button
  if (refreshBtn) {
    refreshBtn.addEventListener("click", function () {
      loadTopology();
    });
  }

  // Drawer close button
  if (closeDrawerBtn) {
    closeDrawerBtn.addEventListener("click", function () {
      selectTopologyNode(null);
    });
  }

  watchTopologyDrawerDismiss();

  // Escape closes the drawer; with no drawer open it locks the map again
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    if (TOPOLOGY_STATE.selectedNodeId) {
      selectTopologyNode(null);
    } else if (TOPOLOGY_STATE.unlocked) {
      setTopologyUnlocked(false);
    }
  });
}

// Locked (the default), the map is a picture to read: the wheel and the finger move the page, a click still opens a card.
// Unlocked, the wheel zooms and a drag moves the map or a card. The zoom buttons and the keyboard work either way.
function setTopologyUnlocked(unlocked) {
  TOPOLOGY_STATE.unlocked = unlocked;
  var viewport = document.getElementById("topology-viewport");
  if (viewport) viewport.classList.toggle("unlocked", unlocked);
  var button = document.getElementById("topo-lock");
  if (button) {
    button.setAttribute("aria-pressed", unlocked ? "true" : "false");
    button.textContent = unlocked ? "Done" : "Move & zoom";
  }
}

// The detail dialog closes with a click outside it, and the phone's bottom sheet also by pulling it down
function watchTopologyDrawerDismiss() {
  var drawer = document.getElementById("topology-drawer");
  if (!drawer) return;
  var scroller = drawer.querySelector(".drawer-scroll");
  var phone = window.matchMedia("(max-width: 700px)");

  // Capture: the target is still in the page. Only the dashboard counts as outside (not the terminal or a message over it)
  document.addEventListener("click", function (e) {
    // offsetWidth 0: the dialog is on a tab that is not showing, so there is nothing on screen to dismiss
    if (!TOPOLOGY_STATE.selectedNodeId || drawer.classList.contains("hidden") || !drawer.offsetWidth || drawer.contains(e.target)) return;
    if (!e.target.closest || !e.target.closest(".noc-shell, header")) return;
    // the click that dismisses does nothing else: the page behind is dimmed
    e.preventDefault();
    e.stopPropagation();
    selectTopologyNode(null);
  }, true);

  var startY = null;
  var pulled = 0;
  var settle = function () {
    drawer.style.transform = "";
    startY = null;
    pulled = 0;
  };
  drawer.addEventListener("touchstart", function (e) {
    var fromTop = e.target.closest(".drawer-header") || scroller.scrollTop <= 0;
    startY = phone.matches && e.touches.length === 1 && fromTop ? e.touches[0].clientY : null;
    pulled = 0;
  }, { passive: true });
  drawer.addEventListener("touchmove", function (e) {
    if (startY === null) return;
    var dy = e.touches[0].clientY - startY;
    if (dy <= 0 && !pulled) {
      startY = null;  // going up: an ordinary scroll
      return;
    }
    e.preventDefault();
    pulled = Math.max(0, dy);
    drawer.style.transform = "translateY(" + pulled + "px)";
  }, { passive: false });
  drawer.addEventListener("touchend", function () {
    var close = pulled > 90;
    settle();
    if (close) selectTopologyNode(null);
  });
  drawer.addEventListener("touchcancel", settle);
}

// The panel follows the window: when its size changes the map is laid out again if the number of cards per row changed,
// and fitted to the new size unless the operator has zoomed or panned by hand (Fit / Reset give control back).
// A hidden tab reports width 0: nothing to do until it is shown, which fires the observer again.
function watchTopologyResize(viewport) {
  if (!viewport || typeof ResizeObserver === "undefined") return;
  var lastSize = "";
  var timer = null;
  new ResizeObserver(function () {
    if (timer) window.clearTimeout(timer);
    timer = window.setTimeout(function () {
      timer = null;
      var size = viewport.clientWidth + "x" + viewport.clientHeight;
      if (!viewport.clientWidth || !TOPOLOGY_STATE.data || size === lastSize) return;
      lastSize = size;
      if (!TOPOLOGY_STATE.userView) {
        renderTopologyGraph();
        fitTopologyView();
      }
    }, 120);
  }).observe(viewport);
}

function fitTopologyView() {
  var viewport = document.getElementById("topology-viewport");
  var root = document.getElementById("topology-root-group");
  if (!viewport || !root || !TOPOLOGY_STATE.data) return;
  // What is actually drawn (moved cards, cluster boxes, captions), not what the layout would have drawn
  var box = root.getBBox();
  if (!box.width || !box.height) return;

  var vw = viewport.clientWidth || 800;
  var vh = viewport.clientHeight || 600;

  var scaleX = (vw - 48) / box.width;
  var scaleY = (vh - 48) / box.height;
  var fitScale = Math.min(1.2, Math.max(TOPOLOGY_MIN_SCALE, Math.min(scaleX, scaleY)));

  TOPOLOGY_STATE.scale = fitScale;
  TOPOLOGY_STATE.userView = false;
  TOPOLOGY_STATE.panX = (vw - box.width * fitScale) / 2 - box.x * fitScale;
  TOPOLOGY_STATE.panY = (vh - box.height * fitScale) / 2 - box.y * fitScale;
  applyTopologyTransform();
}


// The kind of machine shown is named on the closed menu; picking one closes it
function syncTopoFilterLabel(type) {
  var menu = document.getElementById("topo-filter-menu");
  var label = document.getElementById("topo-filter-label");
  var pill = document.querySelector('[data-topo-filter="' + type + '"]');
  if (label && pill) {
    label.textContent = pill.textContent.trim();
  }
  if (menu) {
    menu.open = false;
  }
}
