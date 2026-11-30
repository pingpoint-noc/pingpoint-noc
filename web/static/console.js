// ==========================================================================
// In-browser terminal. One small script used by the dashboard (a full-screen layer over the page) and by /static/console.html
// (the same terminal in its own tab). The terminal itself is xterm.js, loaded only when a console is opened.
//
// The page never sees a Proxmox credential: it asks the NOC for a one-use ticket (POST /api/console/session) and opens
// WS /api/console/ws with it. Frames to the NOC: "i<keys>" input and "r<cols>,<rows>" a new size. From the NOC: binary frames
// (terminal output) and the text frames "ready" and "closed:<reason>".
// ==========================================================================
(function () {
  "use strict";

  var XTERM_DIR = "/static/vendor/xterm/";
  var KEYS = [
    ["Esc", "\u001b"], ["Tab", "\t"], ["Ctrl", "ctrl"], ["↑", "\u001b[A"], ["↓", "\u001b[B"],
    ["←", "\u001b[D"], ["→", "\u001b[C"], ["/", "/"], ["-", "-"], ["|", "|"], ["~", "~"], ["Paste", "paste"]
  ];
  var libraryPromise = null;
  var statusPromise = null;

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) {
      node.className = className;
    }
    if (text !== undefined) {
      node.textContent = text;
    }
    return node;
  }

  function addScript(src) {
    return new Promise(function (resolve, reject) {
      var tag = document.createElement("script");
      tag.src = src;
      tag.onload = resolve;
      tag.onerror = function () { reject(new Error("Could not load " + src)); };
      document.head.appendChild(tag);
    });
  }

  function loadLibrary() {
    if (window.Terminal && window.FitAddon) {
      return Promise.resolve();
    }
    if (!libraryPromise) {
      var css = document.createElement("link");
      css.rel = "stylesheet";
      css.href = XTERM_DIR + "xterm.css";
      document.head.appendChild(css);
      libraryPromise = addScript(XTERM_DIR + "xterm.js").then(function () {
        return addScript(XTERM_DIR + "addon-fit.js");
      });
      libraryPromise.catch(function () { libraryPromise = null; });
    }
    return libraryPromise;
  }

  function cssColor(name, fallback) {
    var value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return value || fallback;
  }

  function terminalTheme() {
    return {
      background: cssColor("--bg-inset", "#0c0e13"),
      foreground: cssColor("--text-main", "#e6e8ee"),
      cursor: cssColor("--color-cyan", "#37d4e4"),
      selectionBackground: cssColor("--accent-soft", "#33406b")
    };
  }

  function sessionHeaders() {
    var headers = { "Content-Type": "application/json", "X-PingPoint-Request": "1" };
    if (typeof authHeaders === "function") {  // the dashboard also knows the emergency admin token
      headers = authHeaders(headers);
    }
    return headers;
  }

  // The Terminal buttons only appear when the NOC has console credentials (GET /api/console/status) and the person is an admin.
  var knownAvailable = false;
  function available() {
    if (typeof canEditSettings === "function" && !canEditSettings()) {
      knownAvailable = false;
      return Promise.resolve(false);
    }
    if (!statusPromise) {
      statusPromise = fetch("/api/console/status").then(function (response) {
        return response.ok ? response.json() : { configured: false };
      }).then(function (body) { return !!body.configured; }, function () { return false; });
    }
    return statusPromise.then(function (ok) { knownAvailable = ok; return ok; });
  }

  // The consoles that could be opened, kept fresh for the command palette and the cards of the map (a minute at most).
  var targetList = [];
  var targetsFetchedAt = 0;
  function refreshTargets() {
    return available().then(function (ok) {
      if (!ok) {
        targetList = [];
        return targetList;
      }
      if (Date.now() - targetsFetchedAt < 30000) {
        return targetList;
      }
      targetsFetchedAt = Date.now();
      return fetch("/api/console/targets").then(function (response) { return response.ok ? response.json() : { targets: [] }; })
        .then(function (body) { targetList = body.targets || []; return targetList; }, function () { return targetList; });
    });
  }

  function tabUrl(target) {
    var query = new URLSearchParams({ kind: target.kind, hv: target.hypervisor_id, label: target.label || "" });
    if (target.vmid !== null && target.vmid !== undefined) {
      query.set("vmid", String(target.vmid));
    }
    return "/static/console.html?" + query.toString();
  }

  // Opens a terminal inside `container`. options: { onClose, canOpenInTab }. Returns { close }.
  function openConsole(container, target, options) {
    options = options || {};
    var state = { ws: null, term: null, fit: null, ctrl: false, closed: false };
    var root = el("div", "pp-console");
    var bar = el("div", "pp-console-bar");
    var title = el("strong", "pp-console-title", target.label || "Console");
    var status = el("span", "pp-console-state", "Loading...");
    var reconnect = el("button", "btn btn-secondary btn-small hidden", "Reconnect");
    reconnect.type = "button";
    var inTab = el("button", "btn btn-secondary btn-small", "New tab ↗");
    inTab.type = "button";
    var close = el("button", "btn btn-primary btn-small", "Close");
    close.type = "button";
    [title, status, reconnect].forEach(function (node) { bar.appendChild(node); });
    if (options.canOpenInTab !== false) {
      bar.appendChild(inTab);
    }
    bar.appendChild(close);
    var termBox = el("div", "pp-console-term");
    var keys = el("div", "pp-console-keys");
    root.appendChild(bar);
    root.appendChild(termBox);
    root.appendChild(keys);
    container.innerHTML = "";
    container.appendChild(root);

    function setStatus(text, isError) {
      status.textContent = text;
      status.classList.toggle("pp-console-error", !!isError);
    }

    function send(text) {
      if (state.ws && state.ws.readyState === 1) {
        state.ws.send(text);
      }
    }

    function sendSize() {
      if (state.term) {
        send("r" + state.term.cols + "," + state.term.rows);
      }
    }

    // A control key armed with the Ctrl button turns the next letter into its control code (Ctrl+C = 0x03).
    function applyCtrl(data) {
      if (!state.ctrl || data.length !== 1) {
        return data;
      }
      state.ctrl = false;
      ctrlButton.classList.remove("pp-key-armed");
      var code = data.toUpperCase().charCodeAt(0);
      return code >= 64 && code <= 95 ? String.fromCharCode(code & 0x1f) : data;
    }

    var ctrlButton = null;
    KEYS.forEach(function (pair) {
      var button = el("button", "btn btn-secondary btn-small", pair[0]);
      button.type = "button";
      // pointerdown without focus change keeps the on-screen keyboard open on a phone
      button.addEventListener("pointerdown", function (event) { event.preventDefault(); });
      button.addEventListener("click", function () {
        if (pair[1] === "ctrl") {
          state.ctrl = !state.ctrl;
          button.classList.toggle("pp-key-armed", state.ctrl);
        } else if (pair[1] === "paste") {
          if (navigator.clipboard && navigator.clipboard.readText) {
            navigator.clipboard.readText().then(function (text) { if (text) { send("i" + text); } }, function () {});
          }
        } else {
          send("i" + pair[1]);
        }
        if (state.term) {
          state.term.focus();
        }
      });
      if (pair[1] === "ctrl") {
        ctrlButton = button;
      }
      keys.appendChild(button);
    });

    function connect() {
      reconnect.classList.add("hidden");
      setStatus("Connecting...", false);
      var body = { kind: target.kind, hypervisor_id: target.hypervisor_id, vmid: target.vmid };
      return fetch("/api/console/session", { method: "POST", headers: sessionHeaders(), body: JSON.stringify(body) })
        .then(function (response) {
          return response.json().catch(function () { return {}; }).then(function (data) {
            if (!response.ok) {
              throw new Error(response.status === 401 || response.status === 403
                ? "Sign in as an administrator (Settings > Account) to open a console."
                : (data.detail || ("HTTP " + response.status)));
            }
            return data;
          });
        })
        .then(function (session) {
          var scheme = window.location.protocol === "https:" ? "wss://" : "ws://";
          var socket = new WebSocket(scheme + window.location.host + "/api/console/ws?ticket=" + encodeURIComponent(session.ticket));
          socket.binaryType = "arraybuffer";
          state.ws = socket;
          socket.onmessage = function (event) {
            if (typeof event.data === "string") {
              if (event.data === "ready") {
                setStatus("Connected", false);
                sendSize();
                state.term.focus();
              } else if (event.data.indexOf("closed:") === 0) {
                var reason = event.data.slice(7);
                state.term.write("\r\n\u001b[33m[" + reason + "]\u001b[0m\r\n");
                setStatus(reason, true);
              }
            } else {
              state.term.write(new Uint8Array(event.data));
            }
          };
          socket.onclose = function (event) {
            if (state.closed || state.ws !== socket) {
              return;
            }
            if (event.code === 4401 || event.code === 4403 || event.code === 4429) {
              setStatus(event.code === 4429 ? "Too many consoles are open." : "The console ticket was refused.", true);
            } else if (status.textContent === "Connected" || status.textContent === "Connecting...") {
              setStatus("Disconnected", true);
            }
            reconnect.classList.remove("hidden");
          };
          socket.onerror = function () { setStatus("Could not reach the NOC", true); };
        })
        .catch(function (err) {
          setStatus(err.message, true);
          reconnect.classList.remove("hidden");
        });
    }

    function shut() {
      state.closed = true;
      if (state.ws) {
        try { state.ws.close(); } catch (e) { /* already closed */ }
      }
      if (state.observer) {
        state.observer.disconnect();
      }
      if (state.viewportHandler && window.visualViewport) {
        window.visualViewport.removeEventListener("resize", state.viewportHandler);
      }
      if (state.term) {
        state.term.dispose();
      }
      container.innerHTML = "";
      if (typeof options.onClose === "function") {
        options.onClose();
      }
    }

    close.addEventListener("click", shut);
    reconnect.addEventListener("click", function () {
      state.term.write("\r\n\u001b[2m--- reconnecting ---\u001b[0m\r\n");
      connect();
    });
    inTab.addEventListener("click", function () {
      window.open(tabUrl(target), "_blank", "noopener");
      shut();
    });

    loadLibrary().then(function () {
      if (state.closed) {
        return;
      }
      state.term = new window.Terminal({
        cursorBlink: true, scrollback: 5000, fontSize: window.matchMedia("(pointer: coarse)").matches ? 13 : 14,
        fontFamily: cssColor("--font-mono", "ui-monospace, Menlo, Consolas, monospace"), theme: terminalTheme(),
        allowProposedApi: false
      });
      state.fit = new window.FitAddon.FitAddon();
      state.term.loadAddon(state.fit);
      state.term.open(termBox);
      state.term.onData(function (data) { send("i" + applyCtrl(data)); });
      state.term.onResize(function () { sendSize(); });
      var refit = function () {
        // The layer follows the visible part of the screen, so the on-screen keyboard does not cover the cursor.
        if (window.visualViewport && container.classList.contains("pp-console-full")) {
          container.style.height = window.visualViewport.height + "px";
        }
        try { state.fit.fit(); } catch (e) { /* hidden or not laid out yet */ }
      };
      state.observer = new ResizeObserver(refit);
      state.observer.observe(termBox);
      if (window.visualViewport) {
        state.viewportHandler = refit;
        window.visualViewport.addEventListener("resize", refit);
      }
      refit();
      return connect();
    }).catch(function (err) {
      setStatus(err.message, true);
    });

    return { close: shut };
  }

  // A full-screen layer over the dashboard. It takes one step in the browser history, so the Back button (or a phone's Back
  // gesture) closes the layer and returns to the page, instead of leaving the NOC or changing the view underneath it.
  function openOverlay(target) {
    var layer = el("div", "pp-console-full");
    layer.id = "console-overlay";
    document.body.appendChild(layer);
    document.body.classList.add("console-open");
    var instance = null;
    var onBack = function () {
      if (instance) {
        instance.close();  // the history entry is already gone: onClose must not go back again
      }
    };
    window.history.pushState({ ppConsole: true }, "", window.location.href);
    window.addEventListener("popstate", onBack);
    instance = openConsole(layer, target, {
      onClose: function () {
        window.removeEventListener("popstate", onBack);
        layer.remove();
        document.body.classList.remove("console-open");
        if (window.history.state && window.history.state.ppConsole) {
          window.history.back();  // closed with the button: take the step we added back out of the history
        }
      }
    });
    return instance;
  }

  // Fills `container` with the Terminal button (this tab) and the arrow (new tab) when this machine has a console and the
  // person can open one; empties and hides it otherwise.
  function renderButtons(container, target) {
    if (!container) {
      return;
    }
    container.innerHTML = "";
    container.classList.add("hidden");
    if (!target) {
      return;
    }
    available().then(function (ok) {
      if (!ok) {
        return;
      }
      container.innerHTML = "";
      var group = el("span", "web-link");
      var open = el("button", "btn btn-primary btn-small web-link-open", ">_ Terminal");
      open.type = "button";
      open.title = "Open a terminal on " + (target.label || "this machine");
      open.addEventListener("click", function () { openOverlay(target); });
      var tab = el("button", "btn btn-secondary btn-small web-link-tab", "↗");
      tab.type = "button";
      tab.title = "Open the terminal in a new tab";
      tab.setAttribute("aria-label", "Open the terminal in a new tab");
      tab.addEventListener("click", function () { window.open(tabUrl(target), "_blank", "noopener"); });
      group.appendChild(open);
      group.appendChild(tab);
      container.appendChild(group);
      container.classList.remove("hidden");
    });
  }

  // Find out whether consoles are set up (and which), so the map's cards and the palette can offer them. Asked again whenever the
  // map is drawn and nothing is known yet while the person looks like an administrator (a sign-in just happened), and every minute.
  var lastLearn = 0;
  function learn() {
    lastLearn = Date.now();
    return refreshTargets().then(function () {
      if (knownAvailable && typeof TOPOLOGY_STATE !== "undefined" && TOPOLOGY_STATE.data && typeof renderTopologyGraph === "function") {
        renderTopologyGraph();  // the cards get their >_ shortcut
      }
    });
  }

  window.PingPointConsole = {
    open: openConsole, openOverlay: openOverlay, renderButtons: renderButtons, available: available,
    refreshTargets: refreshTargets, targets: function () { return targetList; },
    isAvailable: function () {
      if (!knownAvailable && Date.now() - lastLearn > 5000 && typeof canEditSettings === "function" && canEditSettings()) {
        window.setTimeout(learn, 0);
      }
      return knownAvailable;
    }
  };

  document.addEventListener("DOMContentLoaded", function () {
    if (document.body.hasAttribute("data-console-page")) {
      return;
    }
    window.setTimeout(learn, 1500);  // after the sign-in check of the page
    window.setInterval(learn, 60000);
  });

  // /static/console.html: the same terminal filling the whole tab, taken from the address.
  document.addEventListener("DOMContentLoaded", function () {
    if (!document.body.hasAttribute("data-console-page")) {
      return;
    }
    var query = new URLSearchParams(window.location.search);
    var kind = query.get("kind");
    var target = {
      kind: kind, hypervisor_id: query.get("hv") || "", vmid: query.has("vmid") ? Number(query.get("vmid")) : null,
      label: query.get("label") || "Console"
    };
    document.title = target.label + " - PingPoint NOC";
    var host = document.getElementById("console-host");
    host.classList.add("pp-console-full");
    openConsole(host, target, {
      canOpenInTab: false,
      onClose: function () {
        // a tab this page opened closes; one that was typed in goes back to the dashboard
        window.close();
        window.location.href = "/";
      }
    });
  });
})();
