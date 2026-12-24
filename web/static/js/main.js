// ==========================================================================
// Master Refresh & Lifecycle Controller
// ==========================================================================

// The auto-refresh is held for at most this many 1 s ticks in a row, then it refreshes anyway.
var MAX_HELD_CYCLES = 60;

// True while repainting the panels would hurt: text selected in the view, a field (anywhere in the page, not only in the
// view: the Target select, an alert's note, a filter) with typed text not yet sent, an editable region, or a <select>
// with its picker open. A field that is only focused and untouched does not hold anything (the focus itself is kept
// by commitRows). While it is true the tick repaints no panel; the alerts and the global status still refresh.
var TEXT_LIKE_INPUTS = ["text", "search", "url", "tel", "email", "password", "number", ""];

function userIsReading() {
  var main = document.getElementById("main-content");
  var sel = window.getSelection ? window.getSelection() : null;
  if (main && sel && !sel.isCollapsed && sel.anchorNode && main.contains(sel.anchorNode)) {
    return true;
  }
  var openPicker = null;
  try {
    openPicker = document.querySelector("select:open");
  } catch (e) {
    openPicker = null;  // browsers without :open
  }
  if (openPicker) {
    return true;
  }
  var active = document.activeElement;
  if (!active || active === document.body) {
    return false;
  }
  if (active.isContentEditable) {
    return true;
  }
  var tag = active.tagName;
  if (tag === "TEXTAREA") {
    return active.value !== active.defaultValue;
  }
  if (tag === "INPUT" && TEXT_LIKE_INPUTS.indexOf(String(active.type || "").toLowerCase()) !== -1) {
    return active.value !== active.defaultValue;
  }
  return false;
}

// Picking another machine: what depends on it is fetched again (in parallel once the device detail has set what kind of
// machine it is); the fleet-wide panels keep what they show until the next timer tick.
async function refreshDevice() {
  STATE.countdownRemaining = STATE.autoRefreshSeconds;
  var cdEl = document.getElementById("refresh-countdown");
  if (cdEl) cdEl.textContent = STATE.countdownRemaining + "s";

  await loadOverviewAndDevice();
  var jobs = [loadBandwidth(), loadFlows(), loadLogs(), loadConfigChanges(), loadTimeline(), loadResources(), loadDnsMetrics()];
  if (STATE.activeTab === "tab-topology") {
    jobs.push(loadTopology());
  }
  await Promise.all(jobs);
  routeSync("replace");
}

async function refreshAll() {
  STATE.countdownRemaining = STATE.autoRefreshSeconds;
  var cdEl = document.getElementById("refresh-countdown");
  if (cdEl) cdEl.textContent = STATE.countdownRemaining + "s";

  var clockEl = document.getElementById("clock-local");
  if (clockEl) {
    clockEl.textContent = formatLocalShort(Math.floor(Date.now() / 1000));
  }

  await loadAlerts();
  await loadOverviewAndDevice();
  await loadBandwidth();
  await loadFlows();
  await loadLogs();
  await loadConfigChanges();
  await loadTimeline();
  await loadHealth();
  await loadNodes();
  await loadDnsMetrics();
  if (STATE.activeTab === "tab-topology") {
    await loadTopology();
  }
  routeSync("replace");
}

// Scroll memory (K122): leaving a view remembers where you were. Coming back within SCROLL_MEMORY_MS returns to that
// place; a view not seen yet, or not for longer than that, starts at its top instead of inheriting the old offset.
var SCROLL_MEMORY = {};
var SCROLL_MEMORY_MS = 5 * 60 * 1000;

function scrollWindowTo(y) {
  window.scrollTo({ top: y, left: 0, behavior: "instant" });
}

// Make a monitored device the current target (as if picked in the Target list) and show its Overview.
// Returns false, with a message, when the device is not in the list.
function selectDevice(deviceId) {
  var select = document.getElementById("device-select");
  var known = false;
  var i = 0;
  if (select && deviceId) {
    for (i = 0; i < select.options.length; i += 1) {
      if (select.options[i].value === deviceId) {
        known = true;
      }
    }
  }
  if (!known) {
    showToast("Device not found: " + deviceId, "error");
    return false;
  }
  if (select.value !== deviceId) {
    select.value = deviceId;
    select.dispatchEvent(new Event("change"));
  }
  switchTab("tab-machine");
  return true;
}

// The views that are about one machine; with one picked they show the machine bar (name and subtabs)
var MACHINE_TABS = ["tab-machine", "tab-bandwidth", "tab-flows", "tab-syslog", "tab-timeline"];

function syncMachineView() {
  var tab = STATE.activeTab;
  var machine = !STATE.allMachines && MACHINE_TABS.indexOf(tab) !== -1;
  // "Pick a machine" (a link to a view of one machine with none picked) keeps the bar, so there is a way back
  var bar = machine || tab === "tab-bandwidth" || tab === "tab-flows" || tab === "tab-timeline";
  if (bar) {
    document.body.setAttribute("data-machine-view", "1");
  } else if (tab === "tab-syslog") {
    // The logs of every machine: only the picker, as their filter
    document.body.setAttribute("data-machine-view", "filter");
  } else {
    document.body.removeAttribute("data-machine-view");
  }
  var buttons = document.querySelectorAll(".nav-tab-btn");
  var i = 0;
  for (i = 0; i < buttons.length; i += 1) {
    var id = buttons[i].getAttribute("data-tab");
    var on = buttons[i].classList.contains("machine-tab") ? bar && id === tab : (bar ? id === "tab-overview" : id === tab);
    buttons[i].classList.toggle("active", on);
    if (on) {
      buttons[i].setAttribute("aria-current", "page");
    } else {
      buttons[i].removeAttribute("aria-current");
    }
  }
  syncSettingsBar(tab);
  updateNavMenuLabel();
}

// Settings and its System section (the platform health view) share one bar of sections
function syncSettingsBar(tab) {
  var system = tab === "tab-health";
  if (system || tab === "tab-settings") {
    document.body.setAttribute("data-settings-view", "1");
  } else {
    document.body.removeAttribute("data-settings-view");
  }
  var buttons = document.querySelectorAll(".settings-sec-btn");
  var i = 0;
  for (i = 0; i < buttons.length; i += 1) {
    var on = buttons[i].getAttribute("data-tab") ? system : !system && buttons[i].getAttribute("data-settings-section") === STATE.activeSettingsSection;
    buttons[i].classList.toggle("active", on);
    buttons[i].setAttribute("aria-pressed", on ? "true" : "false");
  }
  if (system) {
    var main = document.querySelector('.nav-tab-btn[data-tab="tab-settings"]');
    if (main) {
      main.classList.add("active");
      main.setAttribute("aria-current", "page");
    }
  }
}

// A view picked in the header (not a subtab): Logs there means the logs of every machine
function openMainView(tabId) {
  var select = document.getElementById("device-select");
  if (tabId === "tab-syslog" && !STATE.allMachines && select && select.options.length > 0) {
    routeBatch(function () {
      switchTab(tabId);
      select.value = ALL_VALUE;
      select.dispatchEvent(new Event("change"));
    });
    return;
  }
  if (tabId === STATE.activeTab) {
    reloadView(tabId);
  } else {
    switchTab(tabId);
  }
}

// The short fade of a view that was switched to: the class goes away with the animation, so the next switch can replay it.
function playPaneIn(pane) {
  if (pane.classList.contains("active") || window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    return;
  }
  pane.classList.remove("pane-in");
  void pane.offsetWidth;
  pane.classList.add("pane-in");
  pane.addEventListener("animationend", function done() {
    pane.classList.remove("pane-in");
    pane.removeEventListener("animationend", done);
  });
}

function switchTab(targetTabId) {
  var previousTab = STATE.activeTab;
  if (previousTab && previousTab !== targetTabId) {
    SCROLL_MEMORY[previousTab] = { y: window.scrollY, at: Date.now() };
  }
  STATE.activeTab = targetTabId;
  document.body.setAttribute("data-active-tab", targetTabId);
  if (targetTabId === "tab-settings") {
    loadSettings();
  } else if (targetTabId === "tab-topology") {
    Promise.resolve(loadTopology()).then(pulseTopologyNode);
  }
  syncMachineView();

  var panes = document.querySelectorAll(".tab-pane");
  var p = 0;
  for (p = 0; p < panes.length; p += 1) {
    if (panes[p].id === targetTabId) {
      playPaneIn(panes[p]);
      panes[p].classList.add("active");
    } else {
      panes[p].classList.remove("active");
    }
  }

  syncNavMenu();
  if (STATE.boardMode && targetTabId !== "tab-overview") {
    setBoardClass(false);
  }
  if (previousTab !== targetTabId) {
    var saved = SCROLL_MEMORY[targetTabId];
    scrollWindowTo(saved && Date.now() - saved.at < SCROLL_MEMORY_MS ? saved.y : 0);
  }
  routeSync("push");

  // Trigger re-render of canvas charts on tab reveal to fit dimensions
  setTimeout(function () {
    if (targetTabId === "tab-machine") {
      if (STATE.isRouter && STATE.cacheBwPoints.length > 0) {
        renderInteractiveRateChart("overview-chart", "overview-chart-tooltip", STATE.cacheBwPoints, [], {});
      } else if (!STATE.isRouter && STATE.cacheHostPoints.length > 0) {
        renderInteractiveRateChart("overview-chart", "overview-chart-tooltip", STATE.cacheHostPoints, [], STATE.hostChartOptions || {});
      }
    }
    if (STATE.isRouter && targetTabId === "tab-bandwidth" && STATE.cacheBwPoints.length > 0) {
      renderInteractiveRateChart("bw-canvas", "bw-chart-tooltip", STATE.cacheBwPoints, [], bandwidthChartOptions());
    }
    if (targetTabId === "tab-bandwidth" && !STATE.isRouter) {
      if (STATE.cacheHostPoints.length > 0) {
        renderInteractiveRateChart("host-telemetry-canvas", "host-chart-tooltip", STATE.cacheHostPoints, [], STATE.hostChartOptions || {});
      }
      loadBandwidth();
    }
    if (targetTabId === "tab-timeline" && STATE.cacheTlPoints.length > 0) {
      renderInteractiveRateChart("tl-canvas", "tl-chart-tooltip", STATE.cacheTlPoints, STATE.cacheTlLogs, STATE.tlChartOptions || {});
    }
  }, 40);
}

// Pressing the tab you are already on reloads that view (K44): fetch its data again and replay the short fade, so the
// click visibly does something. Other views keep their data until their own turn.
async function reloadView(tabId) {
  syncNavMenu();
  var pane = document.getElementById(tabId);
  if (pane) {
    // Hiding the pane for the replay collapses the page for an instant, which used to throw the view back to the top.
    var keptY = window.scrollY;
    pane.classList.remove("active");
    void pane.offsetWidth;
    playPaneIn(pane);
    pane.classList.add("active");
    scrollWindowTo(keptY);
  }
  STATE.countdownRemaining = STATE.autoRefreshSeconds;
  await loadAlerts();
  if (tabId === "tab-overview" || tabId === "tab-machine") {
    await loadOverviewAndDevice();
    await loadDnsMetrics();
  } else if (tabId === "tab-bandwidth") {
    await loadBandwidth();
  } else if (tabId === "tab-flows") {
    await loadFlows();
  } else if (tabId === "tab-syslog") {
    await loadLogs();
    await loadConfigChanges();
  } else if (tabId === "tab-timeline") {
    await loadTimeline();
  } else if (tabId === "tab-health") {
    await loadHealth();
    await loadNodes();
  } else if (tabId === "tab-settings") {
    await loadSettings();
  } else if (tabId === "tab-topology") {
    await loadTopology();
  }
}

// Narrow screens: the tab list is a menu opened by #nav-menu-btn, which always shows the current view.
// On wide screens the button is hidden by CSS and the tabs stay in a row, so none of this is visible there.
function setNavMenuOpen(open) {
  var btn = document.getElementById("nav-menu-btn");
  var list = document.getElementById("nav-tabs");
  if (!btn || !list) {
    return;
  }
  if (open) {
    list.classList.add("is-open");
    btn.setAttribute("aria-expanded", "true");
  } else {
    list.classList.remove("is-open");
    btn.setAttribute("aria-expanded", "false");
  }
}

// A background refresh can rename the active view while someone is choosing another one.
function updateNavMenuLabel() {
  var label = document.getElementById("nav-menu-label");
  var active = document.querySelector(".nav-tab-btn.active");
  if (label && active) {
    label.textContent = active.textContent.replace(/\s+/g, " ").trim();
  }
}

function syncNavMenu() {
  updateNavMenuLabel();
  setNavMenuOpen(false);
}

function initNavMenu() {
  var btn = document.getElementById("nav-menu-btn");
  var list = document.getElementById("nav-tabs");
  if (!btn || !list) {
    return;
  }
  btn.addEventListener("click", function () {
    setNavMenuOpen(btn.getAttribute("aria-expanded") !== "true");
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && btn.getAttribute("aria-expanded") === "true") {
      setNavMenuOpen(false);
      btn.focus({ preventScroll: true });
    }
  });
  document.addEventListener("click", function (e) {
    if (btn.getAttribute("aria-expanded") !== "true") {
      return;
    }
    if (btn.contains(e.target) || list.contains(e.target)) {
      return;
    }
    setNavMenuOpen(false);
  });
  // The chosen tab disappears when the list closes: keep the keyboard focus on the button, not on nothing.
  var tabButtons = list.querySelectorAll(".nav-tab-btn");
  var i = 0;
  for (i = 0; i < tabButtons.length; i += 1) {
    tabButtons[i].addEventListener("click", function () {
      if (btn.offsetParent !== null) {
        btn.focus({ preventScroll: true });
      }
    });
  }
}

function initDashboard() {
  initTheme();
  applyHints();
  initContextMenu();
  initControls();
  initSettings();
  initAuthBox();
  initWelcome();
  initPulse();
  initBoard();
  initNavMenu();
  initScrollHints();
  initTopologyControls();
  // Navigation Tabs Listener
  var tabButtons = document.querySelectorAll(".nav-tab-btn");
  var t = 0;
  for (t = 0; t < tabButtons.length; t += 1) {
    tabButtons[t].addEventListener("click", function (e) {
      var targetTab = e.currentTarget.getAttribute("data-tab");
      if (!e.currentTarget.classList.contains("machine-tab")) {
        openMainView(targetTab);
        return;
      }
      if (targetTab === STATE.activeTab) {
        reloadView(targetTab);
        return;
      }
      switchTab(targetTab);
    });
  }

  // Quick Jump buttons inside overview
  var systemBtn = document.getElementById("settings-system-btn");
  if (systemBtn) {
    systemBtn.addEventListener("click", function () {
      if (STATE.activeTab === "tab-health") {
        reloadView("tab-health");
      } else {
        switchTab("tab-health");
      }
    });
  }
  var backBtn = document.getElementById("machine-back");
  if (backBtn) {
    backBtn.addEventListener("click", function () { switchTab("tab-overview"); });
  }
  var jumpTabBtns = document.querySelectorAll(".jump-tab-btn");
  var j = 0;
  for (j = 0; j < jumpTabBtns.length; j += 1) {
    jumpTabBtns[j].addEventListener("click", function (e) {
      var target = e.currentTarget.getAttribute("data-target");
      switchTab(target);
    });
  }

  // Time Range Pill Buttons
  var rangePills = document.querySelectorAll(".range-pill-btn");
  var r = 0;
  for (r = 0; r < rangePills.length; r += 1) {
    rangePills[r].addEventListener("click", function (e) {
      var newRange = e.currentTarget.getAttribute("data-range");
      setRange(newRange);
      routeSync("replace");
      loadBandwidth();
      loadFlows();
      loadLogs();
      if (STATE.activeTab === "tab-machine" || STATE.activeTab === "tab-overview") {
        loadOverviewAndDevice();
      }
      showToast("Range updated to " + newRange);
    });
  }

  // Fallback listener for programmatic changes to #range-select
  var rangeSelect = document.getElementById("range-select");
  if (rangeSelect) {
    rangeSelect.addEventListener("change", function (e) {
      setRange(e.target.value);
      routeSync("replace");
      loadBandwidth();
      loadFlows();
      loadLogs();
      if (STATE.activeTab === "tab-machine" || STATE.activeTab === "tab-overview") {
        loadOverviewAndDevice();
      }
    });
  }

  // Device Selector
  var devSel = document.getElementById("device-select");
  // A machine's views stay blank until its own data is in: nobody watches the previous machine turn into this one. The short
  // minimum keeps a fast answer from flickering; the maximum shows what there is when a source hangs.
  var loadingRun = 0;
  function showWhenLoaded(load) {
    var run = (loadingRun += 1);
    var done = function () {
      if (run === loadingRun) document.body.classList.remove("machine-loading");
    };
    var wait = function (ms) { return new Promise(function (resolve) { setTimeout(resolve, ms); }); };
    document.body.classList.add("machine-loading");
    Promise.race([Promise.all([load(), wait(350)]), wait(6000)]).then(done, done);
  }
  if (devSel) {
    // After a pick with the mouse or a finger the list lets go of the focus (it kept its highlighted border); with the keyboard it keeps it.
    var pickedWithPointer = false;
    devSel.addEventListener("pointerdown", function () { pickedWithPointer = true; });
    devSel.addEventListener("keydown", function () { pickedWithPointer = false; });
    devSel.addEventListener("change", function (e) {
      if (pickedWithPointer) {
        pickedWithPointer = false;
        e.target.blur();
      }
      if (e.target.value === ALL_VALUE) {
        STATE.allMachines = true;
        STATE.deviceId = null;
        STATE.cacheDeviceDetail = undefined;
        rememberDevice(ALL_VALUE);
      } else {
        STATE.allMachines = false;
        STATE.deviceId = e.target.value;
        rememberDevice(STATE.deviceId);
      }
      applyAllMachinesUi();
      STATE.selectedIfIndex = null;
      STATE.selectedIfName = "";
      // Picking a machine opens it; "All machines" from its summary goes back to the list
      if (!STATE.allMachines && STATE.activeTab === "tab-overview") {
        switchTab("tab-machine");
      } else if (STATE.allMachines && STATE.activeTab === "tab-machine") {
        switchTab("tab-overview");
      }
      // Replace, not push: Back and Forward (Alt+arrows) walk through the views, not through every device that was picked
      routeSync("replace");
      showWhenLoaded(refreshDevice);
      showToast(STATE.allMachines ? "Showing all machines" : "Selected device: " + STATE.deviceId);
    });
  }

  // The "pick a machine" cards of the views that show one machine.
  document.addEventListener("click", function (e) {
    var btn = e.target.closest ? e.target.closest(".pick-machine-btn") : null;
    if (btn && devSel) {
      devSel.value = btn.getAttribute("data-id");
      devSel.dispatchEvent(new Event("change"));
    }
  });

  // RAM of the hosted guests: used / total or percent.
  document.addEventListener("click", function (e) {
    var ramBtn = e.target.closest ? e.target.closest("[data-ram-mode]") : null;
    if (ramBtn) {
      setGuestRamMode(ramBtn.getAttribute("data-ram-mode"));
    }
  });

  // Manual Refresh
  var refreshBtn = document.getElementById("refresh-btn");
  if (refreshBtn) {
    refreshBtn.addEventListener("click", function () {
      refreshAll();
      showToast("Telemetry refreshed");
    });
  }

  // Interface selector inside Bandwidth tab
  var bwIfSel = document.getElementById("bw-if-select");
  if (bwIfSel) {
    bwIfSel.addEventListener("change", function (e) {
      var opt = e.target.options[e.target.selectedIndex];
      selectInterface(Number(e.target.value), opt.getAttribute("data-name"), false);
    });
  }

  // Chart Toggle Chips
  var chkRx = document.getElementById("chk-show-rx");
  if (chkRx) {
    chkRx.addEventListener("change", function (e) {
      STATE.showRx = e.target.checked;
      renderInteractiveRateChart("bw-canvas", "bw-chart-tooltip", STATE.cacheBwPoints, [], bandwidthChartOptions());
    });
  }
  var chkTx = document.getElementById("chk-show-tx");
  if (chkTx) {
    chkTx.addEventListener("change", function (e) {
      STATE.showTx = e.target.checked;
      renderInteractiveRateChart("bw-canvas", "bw-chart-tooltip", STATE.cacheBwPoints, [], bandwidthChartOptions());
    });
  }
  var chkPeaks = document.getElementById("chk-show-peaks");
  if (chkPeaks) {
    chkPeaks.addEventListener("change", function (e) {
      STATE.showPeaks = e.target.checked;
      renderInteractiveRateChart("bw-canvas", "bw-chart-tooltip", STATE.cacheBwPoints, [], bandwidthChartOptions());
    });
  }
  var chkP95 = document.getElementById("chk-show-p95");
  if (chkP95) {
    chkP95.addEventListener("change", function (e) {
      STATE.showP95 = e.target.checked;
      renderInteractiveRateChart("bw-canvas", "bw-chart-tooltip", STATE.cacheBwPoints, [], bandwidthChartOptions());
    });
  }
  var chkCmp = document.getElementById("chk-compare-24h");
  if (chkCmp) {
    chkCmp.addEventListener("change", function (e) {
      STATE.compare24h = Boolean(e.target.checked);
      loadBandwidth();
    });
  }

  // Command Palette & TV Mode Header Buttons
  var cmdPaletteBtn = document.getElementById("cmd-palette-btn");
  if (cmdPaletteBtn) {
    cmdPaletteBtn.addEventListener("click", function () {
      toggleCommandPalette();
    });
  }

  var tvModeBtn = document.getElementById("tv-mode-btn");
  if (tvModeBtn) {
    tvModeBtn.addEventListener("click", function () {
      toggleTvMode();
    });
  }

  ["board-mode-btn", "board-exit-btn"].forEach(function (id) {
    var boardBtn = document.getElementById(id);
    if (boardBtn) {
      boardBtn.addEventListener("click", function () {
        toggleBoardMode();
      });
    }
  });

  var paletteInput = document.getElementById("cmd-palette-input");
  if (paletteInput) {
    paletteInput.addEventListener("input", function (e) {
      STATE.paletteSelectedIndex = 0;
      renderPaletteResults(e.target.value);
    });
    paletteInput.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        movePaletteSelection(1);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        movePaletteSelection(-1);
      } else if (e.key === "Enter") {
        e.preventDefault();
        runPaletteItem(STATE.paletteSelectedIndex);
      }
    });
  }

  var paletteModal = document.getElementById("cmd-palette-modal");
  if (paletteModal) {
    paletteModal.addEventListener("keydown", trapPaletteFocus);
  }

  var paletteBackdrop = document.getElementById("cmd-palette-backdrop");
  if (paletteBackdrop) {
    paletteBackdrop.addEventListener("click", function () {
      closeCommandPalette();
    });
  }

  // Syslog Filter Buttons & Inputs
  var logBtn = document.getElementById("log-filter-btn");
  if (logBtn) {
    logBtn.addEventListener("click", function () {
      var sevSel = document.getElementById("log-severity-select");
      var qInput = document.getElementById("log-search-input");
      if (sevSel) STATE.logSeverity = sevSel.value;
      if (qInput) STATE.logQuery = qInput.value;
      routeSync("replace");
      loadLogs();
      showToast("Syslog filter applied");
    });
  }

  // The severity applies as soon as it changes (like the severity pills); no hidden "pending" state.
  var logSevSelect = document.getElementById("log-severity-select");
  if (logSevSelect) {
    logSevSelect.addEventListener("change", function (e) {
      STATE.logSeverity = e.target.value;
      routeSync("replace");
      loadLogs();
    });
  }

  var logInput = document.getElementById("log-search-input");
  if (logInput) {
    logInput.addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        var sevSel = document.getElementById("log-severity-select");
        if (sevSel) STATE.logSeverity = sevSel.value;
        STATE.logQuery = e.target.value;
        routeSync("replace");
        loadLogs();
      }
    });
  }

  // Timeline controls
  var tlWindowSel = document.getElementById("tl-window-select");
  if (tlWindowSel) {
    tlWindowSel.addEventListener("change", function (e) {
      STATE.timelineSpanSeconds = Number(e.target.value);
      loadTimeline();
    });
  }
  [["tl-earlier-btn", -1], ["tl-later-btn", 1]].forEach(function (pair) {
    var step = document.getElementById(pair[0]);
    if (step) step.addEventListener("click", function () { stepTimeline(pair[1]); });
  });
  var tlList = document.getElementById("tl-logs-list");
  if (tlList) {
    var openEvent = function (e) {
      if (e.type === "keydown" && e.key !== "Enter" && e.key !== " ") return;
      var row = e.target.closest("li[data-ts]");
      if (!row) return;
      e.preventDefault();
      centreTimelineAt(Number(row.getAttribute("data-ts")));
    };
    tlList.addEventListener("click", openEvent);
    tlList.addEventListener("keydown", openEvent);
  }
  var tlResetBtn = document.getElementById("tl-reset-now-btn");
  if (tlResetBtn) {
    tlResetBtn.addEventListener("click", function () {
      STATE.timelineAtUtc = null;
      routeSync("replace");
      updateTimelineOrigin();
      loadTimeline();
      showToast("Incident timeline reset to live now");
    });
  }

  // Toggle Alert History Drawer
  var alertToggleBtn = document.getElementById("toggle-alert-history-btn");
  if (alertToggleBtn) {
    alertToggleBtn.addEventListener("click", function () {
      var box = document.getElementById("alert-history-box");
      if (box.className.indexOf("hidden") !== -1) {
        box.className = "alert-history-box";
        alertToggleBtn.textContent = "Hide Alert History";
      } else {
        box.className = "alert-history-box hidden";
        alertToggleBtn.textContent = "Show Alert History";
      }
    });
  }

  // Close Host Drilldown Drawer
  var closeDrillBtn = document.getElementById("close-host-drilldown-btn");
  if (closeDrillBtn) {
    closeDrillBtn.addEventListener("click", function () {
      var box = document.getElementById("host-drilldown-box");
      if (box) box.className = "drilldown-drawer hidden";
    });
  }

  // Copy-to-clipboard buttons
  var copyBtns = document.querySelectorAll(".copy-btn");
  var c = 0;
  for (c = 0; c < copyBtns.length; c += 1) {
    copyBtns[c].addEventListener("click", function (e) {
      var targetId = e.currentTarget.getAttribute("data-target");
      var codeEl = document.getElementById(targetId);
      if (codeEl) {
        var text = codeEl.textContent.trim();
        navigator.clipboard.writeText(text).then(function () {
          showToast("Copied to clipboard: " + text);
        }).catch(function () {
          showToast("Failed to copy command");
        });
      }
    });
  }

  // Responsive Canvas Resize Observer
  window.addEventListener("resize", function () {
    if (STATE.isRouter && STATE.cacheBwPoints.length > 0) {
      renderInteractiveRateChart("overview-chart", "overview-chart-tooltip", STATE.cacheBwPoints, [], {});
      renderInteractiveRateChart("bw-canvas", "bw-chart-tooltip", STATE.cacheBwPoints, [], bandwidthChartOptions());
    } else if (!STATE.isRouter && STATE.cacheHostPoints.length > 0) {
      renderInteractiveRateChart("overview-chart", "overview-chart-tooltip", STATE.cacheHostPoints, [], STATE.hostChartOptions || {});
      renderInteractiveRateChart("host-telemetry-canvas", "host-chart-tooltip", STATE.cacheHostPoints, [], STATE.hostChartOptions || {});
    }
    if (STATE.cacheTlPoints.length > 0) {
      renderInteractiveRateChart("tl-canvas", "tl-chart-tooltip", STATE.cacheTlPoints, STATE.cacheTlLogs, STATE.tlChartOptions || {});
    }
  });

  // Clock Ticker (every 1 second)
  setInterval(function () {
    var clockEl = document.getElementById("clock-local");
    if (clockEl) {
      clockEl.textContent = formatLocalShort(Math.floor(Date.now() / 1000));
    }
    // Auto-refresh countdown (frozen while paused)
    if (STATE.paused) {
      return;
    }
    var cdEl = document.getElementById("refresh-countdown");
    if (STATE.countdownRemaining > 1) {
      STATE.countdownRemaining -= 1;
    } else if (userIsReading() && STATE.heldCycles < MAX_HELD_CYCLES) {
      // The panels are rebuilt on every refresh, which would drop the selection or the typed text.
      // Hold the repaint of this cycle (the countdown says so); the Refresh button and the next cycles still work.
      // The alerts and the global status do not wait: a new alarm must show up while somebody is typing a note.
      STATE.heldCycles += 1;
      if (cdEl) {
        cdEl.textContent = "hold";
      }
      if (STATE.heldCycles % 5 === 1) {
        loadAlerts();
      }
      return;
    } else {
      STATE.heldCycles = 0;
      STATE.countdownRemaining = STATE.autoRefreshSeconds;
      refreshAll();
    }
    if (cdEl) {
      cdEl.textContent = STATE.countdownRemaining + "s";
    }
  }, 1000);

  var copyLinkBtn = document.getElementById("copy-link-btn");
  if (copyLinkBtn) {
    copyLinkBtn.addEventListener("click", copyViewLink);
  }

  // A deep link opens its own view straight away; the first load (several seconds on a big database) fills it in
  // afterwards. Without this the page showed Overview until every request had finished, and only then switched.
  if (window.location.hash && typeof parseRoute === "function") {
    var early = parseRoute(window.location.hash);
    if (early && ROUTE_VIEWS[early.view] && ROUTE_VIEWS[early.view] !== STATE.activeTab) {
      switchTab(ROUTE_VIEWS[early.view]);
    }
  }

  // Initial load; then the hash (a deep link, or an old "#timeline/<device>/<epoch>" link from a notification) is restored.
  refreshAll().then(function () {
    return initRoute();
  });
}

// Selected range -> state, the pills and the hidden select (shared by the pills, the select and the link restore).
function setRange(newRange) {
  STATE.range = newRange;
  var pills = document.querySelectorAll(".range-pill-btn");
  var i = 0;
  for (i = 0; i < pills.length; i += 1) {
    pills[i].classList.toggle("active", pills[i].getAttribute("data-range") === newRange);
  }
  var rangeSel = document.getElementById("range-select");
  if (rangeSel) {
    rangeSel.value = newRange;
  }
}

// "#timeline/<device>/<epoch seconds>" -> { device, ts }, or null for anything else (never trusts the text).
function parseTimelineHash(hash) {
  var match = /^#timeline\/([^/]{1,200})\/(\d{1,12})$/.exec(String(hash || ""));
  if (!match) {
    return null;
  }
  var device = "";
  try {
    device = decodeURIComponent(match[1]);
  } catch (e) {
    return null;
  }
  return { device: device, ts: Number(match[2]) };
}

document.addEventListener("DOMContentLoaded", function () {
  // With sign-in required for reads (the server says so in the page) nothing is requested or drawn until the gate lets
  // the visitor in. Without it the dashboard starts at once, exactly as before.
  var gateMeta = document.querySelector('meta[name="mini-noc-read-auth"]');
  if (gateMeta && gateMeta.getAttribute("content") === "1") {
    runAccessGate().then(initDashboard);
  } else {
    initDashboard();
  }
});
