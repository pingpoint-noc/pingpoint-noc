// ==========================================================================
// Home: the logo and H come back to the Overview; how many machines need somebody (for the header badge)
// ==========================================================================

// Down or stale machines; one switched off on purpose or still being probed does not count
function countAttention(devices) {
  STATE.devicesAttention = devices.filter(function (d) {
    if (d.powered_off || d.source_status === "indeterminate" || d.probe_status === "pending") {
      return false;
    }
    return !(d.reachable && d.source_status !== "down");
  }).length;
  if (typeof syncAttentionBadge === "function") {
    syncAttentionBadge();
  }
}

function goHome() {
  switchTab("tab-overview");
  window.scrollTo(0, 0);
  var main = document.getElementById("main-content");
  if (main) {
    main.focus({ preventScroll: true });
  }
}

// Phones (K116): the alert list outside Overview and three Overview blocks start folded, each behind a button.
function setFolded(button, target, folded, labelOpen, labelClosed) {
  target.classList.toggle("phone-folded", folded);
  button.setAttribute("aria-expanded", folded ? "false" : "true");
  button.textContent = folded ? labelClosed : labelOpen;
}

function initPhoneFolds() {
  var buttons = document.querySelectorAll(".phone-fold-btn");
  var i = 0;
  for (i = 0; i < buttons.length; i += 1) {
    var target = document.getElementById(buttons[i].getAttribute("data-fold"));
    if (!target) {
      continue;
    }
    setFolded(buttons[i], target, true, "Hide", "Show");
    buttons[i].addEventListener("click", function (ev) {
      var btn = ev.currentTarget;
      var el = document.getElementById(btn.getAttribute("data-fold"));
      setFolded(btn, el, !el.classList.contains("phone-folded"), "Hide", "Show");
    });
  }
  var alertsBtn = document.getElementById("alerts-fold-btn");
  var alertsBox = document.getElementById("alerts-section");
  if (alertsBtn && alertsBox) {
    alertsBtn.addEventListener("click", function () {
      var open = alertsBtn.getAttribute("aria-expanded") === "true";
      alertsBtn.setAttribute("aria-expanded", open ? "false" : "true");
      alertsBtn.textContent = open ? "Show alerts" : "Hide alerts";
    });
  }
}

function initWelcome() {
  initPhoneFolds();
  var brand = document.getElementById("brand-home");
  if (brand) {
    brand.addEventListener("click", function (ev) {
      ev.preventDefault();
      goHome();
    });
  }
}
