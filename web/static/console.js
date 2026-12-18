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

  // The help box is open the first time a console is ever opened (a phone starts closed) and then follows what the person last
  // chose, in every console: closing it once closes it everywhere, opening it keeps it open.
  var HINT_KEY = "pingpoint.console.hint";
  function storedGet(key) {
    try { return window.localStorage.getItem(key); } catch (e) { return null; }
  }
  function storedSet(key, value) {
    try { window.localStorage.setItem(key, value); } catch (e) { /* private mode: it just asks again next time */ }
  }

  var FONT_KEY = "pingpoint.console.font";
  function defaultFont() {
    return window.matchMedia("(pointer: coarse)").matches ? 13 : 14;
  }

  function consoleHelp(text) {
    var details = el("details", "pp-console-hint");
    var remembered = storedGet(HINT_KEY);
    details.open = remembered === null ? !window.matchMedia("(pointer: coarse), (max-width: 700px)").matches : remembered === "open";
    if (remembered === null) {
      storedSet(HINT_KEY, "closed");  // seen once: the next console starts closed unless it is opened by hand
    }
    var summary = el("summary", "", "Console controls");
    details.appendChild(summary);
    details.appendChild(el("p", "", text));
    // Only the person's own click is remembered (the "toggle" event also fires for the state set above)
    summary.addEventListener("click", function () { storedSet(HINT_KEY, details.open ? "closed" : "open"); });
    return details;
  }

  function followViewport(container) {
    var viewport = window.visualViewport;
    if (!viewport || !container.classList.contains("pp-console-full")) {
      return function () {};
    }
    function resize() {
      container.style.height = viewport.height + "px";
    }
    resize();
    viewport.addEventListener("resize", resize);
    return function () { viewport.removeEventListener("resize", resize); };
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

  // The Terminal buttons only appear when the NOC can open that kind of console (GET /api/console/status: `configured` is the
  // Proxmox console token, `ssh` whether SSH terminals work) and the person is an admin. `kind` "ssh" asks about SSH only; any
  // other kind about Proxmox only; none about either.
  var knownAvailable = false;
  function available(kind) {
    if (typeof canEditSettings === "function" && !canEditSettings()) {
      knownAvailable = false;
      return Promise.resolve(false);
    }
    if (!statusPromise) {
      statusPromise = fetch("/api/console/status").then(function (response) {
        return response.ok ? response.json() : {};
      }).then(function (body) { return { pve: !!body.configured, ssh: !!body.ssh }; }, function () { return { pve: false, ssh: false }; });
    }
    return statusPromise.then(function (status) {
      knownAvailable = status.pve || status.ssh;
      if (kind === undefined) return knownAvailable;
      return kind === "ssh" ? status.ssh : status.pve;
    });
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
    var query = new URLSearchParams({ kind: target.kind, hv: target.hypervisor_id || "", label: target.label || "" });
    if (target.device_id) {
      query.set("dev", target.device_id);
    }
    if (target.vmid !== null && target.vmid !== undefined) {
      query.set("vmid", String(target.vmid));
    }
    return "/static/console.html?" + query.toString();
  }

  function bindConsoleLink(link, target) {
    link.setAttribute("href", tabUrl(target));
    link.addEventListener("click", function (event) {
      event.stopPropagation();
      if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      openOverlay(target);
    });
  }

  function newTabLink(target, onMove) {
    var link = el("a", "btn btn-secondary btn-small", "New tab ↗");
    link.href = tabUrl(target);
    link.target = "_blank";
    link.rel = "noopener";
    link.addEventListener("click", function (event) {
      if (!event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
        window.setTimeout(onMove, 0);
      }
    });
    return link;
  }

  // ---- A VM's screen (VNC through noVNC) --------------------------------------------------------------------------------------
  // Same bar, same one-use ticket and same WebSocket as the terminal. The NOC hands over the VNC password (valid for this one
  // connection) in a text frame and then only relays bytes; noVNC is loaded when a screen is opened.
  var rfbPromise = null;

  function loadRfb() {
    if (!rfbPromise) {
      rfbPromise = import("/static/vendor/novnc/core/rfb.js").then(function (module) { return module.default; });
      rfbPromise.catch(function () { rfbPromise = null; });
    }
    return rfbPromise;
  }

  function requestSession(target) {
    var body = { kind: target.kind, hypervisor_id: target.hypervisor_id, vmid: target.vmid, device_id: target.device_id };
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
      });
  }

  // ---- SSH: the two questions the NOC asks before it opens a shell on a machine -------------------------------------------------
  // "hostkey:" shows the fingerprint of the machine's key (first use) and waits for a click; "login:" asks for the user and the
  // password (not needed when the machine takes the NOC's own key). The password goes only into this socket.
  function promptBox(parent, title) {
    var box = el("form", "pp-console-prompt");
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-label", title);
    box.appendChild(el("strong", "", title));
    parent.appendChild(box);
    return box;
  }

  function askHostKey(parent, info, answer) {
    var box = promptBox(parent, "Trust this machine's SSH key?");
    box.appendChild(el("p", "", "First connection to " + info.host + ":" + info.port + ". Check the fingerprint against the machine " +
      "(on it: ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub, or on OpenWrt dropbearkey -y -f /etc/dropbear/dropbear_ed25519_host_key). Once trusted, a different key is refused."));
    var print = el("code", "pp-console-fingerprint", info.fingerprint + "  (" + info.algorithm + ")");
    box.appendChild(print);
    var row = el("div", "pp-console-prompt-row");
    var yes = el("button", "btn btn-primary", "Trust and continue");
    yes.type = "submit";
    var no = el("button", "btn btn-secondary", "Cancel");
    no.type = "button";
    row.appendChild(yes);
    row.appendChild(no);
    box.appendChild(row);
    box.addEventListener("submit", function (event) { event.preventDefault(); box.remove(); answer("trust"); });
    no.addEventListener("click", function () { box.remove(); answer("cancel"); });
    yes.focus();
    return box;
  }

  function askLogin(parent, info, answer) {
    var box = promptBox(parent, "Sign in over SSH");
    if (info.error) {
      var problem = el("p", "pp-console-error", info.error);
      problem.setAttribute("role", "alert");
      box.appendChild(problem);
    }
    function field(label, type, value, autocomplete) {
      var wrap = el("label", "pp-console-field", label);
      var input = el("input", "form-input");
      input.type = type;
      input.value = value || "";
      input.setAttribute("autocomplete", autocomplete);
      input.setAttribute("autocapitalize", "off");
      input.setAttribute("spellcheck", "false");
      input.maxLength = type === "password" ? 1024 : 32;
      wrap.appendChild(input);
      box.appendChild(wrap);
      return input;
    }
    var user = field("User", "text", info.user, "off");
    var password = field("Password", "password", "", "off");
    var row = el("div", "pp-console-prompt-row");
    var go = el("button", "btn btn-primary", "Connect");
    go.type = "submit";
    row.appendChild(go);
    box.appendChild(row);
    box.addEventListener("submit", function (event) {
      event.preventDefault();
      var login = { user: user.value.trim(), password: password.value };
      password.value = "";
      box.remove();
      answer("l" + JSON.stringify(login));
    });
    (info.user ? password : user).focus();
    return box;
  }

  function openSocket(session) {
    var scheme = window.location.protocol === "https:" ? "wss://" : "ws://";
    var socket = new WebSocket(scheme + window.location.host + "/api/console/ws?ticket=" + encodeURIComponent(session.ticket));
    socket.binaryType = "arraybuffer";
    return socket;
  }

  // X11 key symbols of the keys the key bar and the soft keyboard send
  var KEYSYM = { Enter: 0xFF0D, Backspace: 0xFF08, Tab: 0xFF09, Escape: 0xFF1B, Delete: 0xFFFF,
                 ArrowLeft: 0xFF51, ArrowUp: 0xFF52, ArrowRight: 0xFF53, ArrowDown: 0xFF54 };

  function openScreen(container, target, options) {
    options = options || {};
    var state = { ws: null, rfb: null, closed: false, fit: true };
    var root = el("div", "pp-console");
    var bar = el("div", "pp-console-bar");
    var title = el("strong", "pp-console-title", target.label || "Screen");
    var status = el("span", "pp-console-state", "Loading...");
    function barButton(text, className) {
      var button = el("button", className || "btn btn-secondary btn-small", text);
      button.type = "button";
      return button;
    }
    var reconnect = barButton("Reconnect");
    reconnect.classList.add("hidden");
    var cad = barButton("Ctrl+Alt+Del");
    var fit = barButton("Fit to window: on");
    var keyboard = barButton("Keyboard");
    var paste = barButton("Paste");
    var inTab = newTabLink(target, shut);
    var close = barButton("Close", "btn btn-primary btn-small");
    [title, status, reconnect, cad, fit, keyboard, paste].forEach(function (node) { bar.appendChild(node); });
    if (options.canOpenInTab !== false) {
      bar.appendChild(inTab);
    }
    bar.appendChild(close);
    var screen = el("div", "pp-console-screen");
    var keys = el("div", "pp-console-keys");
    // On a phone the soft keyboard needs a text field to type into; what is typed there is sent to the VM key by key.
    var typing = el("textarea", "pp-vnc-input");
    typing.setAttribute("autocapitalize", "off");
    typing.setAttribute("autocomplete", "off");
    typing.setAttribute("autocorrect", "off");
    typing.setAttribute("spellcheck", "false");
    typing.setAttribute("aria-label", "Keyboard input for the screen");
    // What the buttons do, written on the screen (not only in a tooltip): Ctrl+Alt+Del restarts a Linux machine
    var stopFollowing = followViewport(container);
    var hint = consoleHelp("Click the screen to use the keyboard and the mouse (on a phone: tap and drag). Ctrl+Alt+Del sends that key " +
      "combination: it RESTARTS a Linux VM (it asks first) and opens the security screen on Windows. Fit to window scales the screen. " +
      "Keyboard opens the phone keyboard; Esc, Tab, Enter, delete and the arrows send those keys. Paste (or Ctrl+V) types your clipboard " +
      "into the VM key by key; Ctrl+Alt+V sends a real Ctrl+V to the VM. Closed after 30 minutes without use.");
    root.appendChild(bar);
    root.appendChild(hint);
    root.appendChild(screen);
    root.appendChild(keys);
    root.appendChild(typing);
    container.innerHTML = "";
    container.appendChild(root);

    function setStatus(text, isError) {
      status.textContent = text;
      status.classList.toggle("pp-console-error", !!isError);
    }

    function press(keysym) {
      if (state.rfb) {
        state.rfb.sendKey(keysym, null);  // down and up
      }
    }

    [["Esc", "Escape"], ["Tab", "Tab"], ["Enter", "Enter"], ["⌫", "Backspace"], ["←", "ArrowLeft"], ["↑", "ArrowUp"],
     ["↓", "ArrowDown"], ["→", "ArrowRight"]].forEach(function (pair) {
      var button = barButton(pair[0]);
      button.addEventListener("pointerdown", function (event) { event.preventDefault(); });
      button.addEventListener("click", function () { press(KEYSYM[pair[1]]); });
      keys.appendChild(button);
    });

    function keysymFor(character) {
      if (character === "\n") return KEYSYM.Enter;
      if (character === "\t") return KEYSYM.Tab;
      var code = character.codePointAt(0);
      return code < 0x100 ? code : 0x01000000 + code;
    }

    function sendTypedText() {
      var text = typing.value;
      typing.value = "";
      Array.from(text).forEach(function (character) { press(keysymFor(character)); });
    }

    // Pastes by typing: the VM's VNC does not share the clipboard, so the text goes in key by key, slowly enough for the
    // virtual keyboard buffer not to drop keys. Ctrl+V is left alone: it belongs to the machine.
    var PASTE_LIMIT = 4096;
    var PASTE_DELAY_MS = 8;
    var pasting = false;
    function typeText(text) {
      var characters = Array.from(String(text).replace(/\r\n?/g, "\n"));
      if (!characters.length || !state.rfb) return;
      if (characters.length > PASTE_LIMIT) {
        setStatus("Too much to paste (" + characters.length + " characters, the limit is " + PASTE_LIMIT + ")", true);
        return;
      }
      if (pasting) return;
      pasting = true;
      var rfb = state.rfb;
      var index = 0;
      setStatus("Pasting " + characters.length + " characters...", false);
      (function next() {
        if (state.closed || state.rfb !== rfb) { pasting = false; return; }
        if (index >= characters.length) {
          pasting = false;
          setStatus("Pasted", false);
          rfb.focus();
          return;
        }
        press(keysymFor(characters[index++]));
        window.setTimeout(next, PASTE_DELAY_MS);
      })();
    }

    function pasteClipboard() {
      if (navigator.clipboard && navigator.clipboard.readText) {
        navigator.clipboard.readText().then(typeText, function () {
          setStatus("The browser did not allow reading the clipboard: paste into the Keyboard box", true);
          typing.focus();
        });
      } else {
        setStatus("The browser cannot read the clipboard here: paste into the Keyboard box", true);
        typing.focus();
      }
    }
    paste.title = "Types your clipboard into the VM key by key (Ctrl+V and Ctrl+Shift+V do the same). Ctrl+Alt+V sends a real Ctrl+V to the VM.";
    paste.addEventListener("click", pasteClipboard);
    // Ctrl+V pastes what is on this computer's clipboard: the VM's own clipboard is not shared, so a Ctrl+V sent to it would
    // paste something else (or nothing). Ctrl+Alt+V is the way to send the key itself (vim's block mode, a paste inside the VM).
    screen.addEventListener("keydown", function (event) {
      if (!event.ctrlKey || (event.key !== "V" && event.key !== "v") || !state.rfb) {
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      var rfb = state.rfb;
      // noVNC already told the VM that the modifiers went down: let go of them or the text would be typed with them held
      rfb.sendKey(0xFFE9, "AltLeft", false);
      rfb.sendKey(0xFFE1, "ShiftLeft", false);
      if (event.altKey) {
        rfb.sendKey(0x0076, "KeyV", true);
        rfb.sendKey(0x0076, "KeyV", false);
        rfb.sendKey(0xFFE3, "ControlLeft", false);
        return;
      }
      rfb.sendKey(0xFFE3, "ControlLeft", false);
      pasteClipboard();
    }, true);
    typing.addEventListener("input", function (event) {
      if (!event.isComposing) sendTypedText();
    });
    typing.addEventListener("compositionend", sendTypedText);
    typing.addEventListener("beforeinput", function (event) {
      var key = { deleteContentBackward: "Backspace", insertLineBreak: "Enter", insertParagraph: "Enter" }[event.inputType];
      if (key && event.cancelable && !event.isComposing) {
        event.preventDefault();
        press(KEYSYM[key]);
      }
    });
    typing.addEventListener("keydown", function (event) {
      if (event.isComposing || event.keyCode === 229) return;
      if (KEYSYM[event.key] !== undefined) {
        event.preventDefault();
        press(KEYSYM[event.key]);
      }
    });
    keyboard.addEventListener("click", function () { typing.focus(); });
    cad.title = "Sends Ctrl+Alt+Del to the VM. A Linux machine (TrueNAS, Home Assistant...) RESTARTS; Windows shows its security screen.";
    cad.addEventListener("click", function () {
      if (!state.rfb) {
        return;
      }
      // On a Linux machine this key combination reboots it at once: ask first
      if (window.confirm("Ctrl+Alt+Del RESTARTS most Linux machines (TrueNAS, Home Assistant, ...) and opens the security screen on " +
          "Windows.\n\nSend it to " + title.textContent + "?")) {
        state.rfb.sendCtrlAltDel();
      }
    });
    fit.addEventListener("click", function () {
      state.fit = !state.fit;
      fit.setAttribute("aria-pressed", String(state.fit));
      fit.textContent = "Fit to window: " + (state.fit ? "on" : "off");
      if (state.rfb) {
        state.rfb.scaleViewport = state.fit;
        state.rfb.clipViewport = !state.fit;
        state.rfb.dragViewport = !state.fit;
        state.rfb.focus();
      }
    });
    fit.setAttribute("aria-pressed", "true");

    function startScreen(socket, password, RFB) {
      screen.innerHTML = "";
      var rfb = new RFB(screen, socket, { credentials: { password: password } });
      rfb.scaleViewport = state.fit;
      rfb.clipViewport = !state.fit;
      rfb.dragViewport = !state.fit;
      rfb.resizeSession = false;
      rfb.background = cssColor("--bg-inset", "#0c0e13");
      rfb.addEventListener("connect", function () { setStatus("Connected", false); rfb.focus(); });
      rfb.addEventListener("credentialsrequired", function () { rfb.sendCredentials({ password: password }); });
      rfb.addEventListener("securityfailure", function (event) {
        setStatus("The screen was refused" + (event.detail && event.detail.reason ? ": " + event.detail.reason : ""), true);
      });
      rfb.addEventListener("disconnect", function (event) {
        if (state.closed || state.rfb !== rfb) {
          return;
        }
        setStatus(event.detail && event.detail.clean ? "Disconnected" : "The connection was lost", !(event.detail && event.detail.clean));
        reconnect.classList.remove("hidden");
      });
      state.rfb = rfb;
      // noVNC attaches to the socket a moment after it is built; the NOC holds the server's first bytes until the page says "go"
      window.setTimeout(function () { if (socket.readyState === 1) { socket.send("go"); } }, 80);
    }

    function connect() {
      reconnect.classList.add("hidden");
      setStatus("Connecting...", false);
      return Promise.all([requestSession(target), loadRfb()]).then(function (results) {
        if (state.closed) return;
        if (results[0].label) title.textContent = results[0].label;
        if (document.body.hasAttribute("data-console-page")) document.title = title.textContent + " - PingPoint NOC";
        var socket = openSocket(results[0]);
        var RFB = results[1];
        state.ws = socket;
        socket.onmessage = function (event) {
          if (typeof event.data !== "string") {
            return;
          }
          if (event.data.indexOf("vnc-password:") === 0) {
            setStatus("Opening the screen...", false);
            startScreen(socket, event.data.slice(13), RFB);
          } else if (event.data.indexOf("closed:") === 0) {
            setStatus(event.data.slice(7), true);
            reconnect.classList.remove("hidden");
          }
        };
        socket.onclose = function () {
          if (state.closed || state.ws !== socket || state.rfb) {
            return;  // once noVNC owns the socket it reports the disconnection itself
          }
          reconnect.classList.remove("hidden");
        };
        socket.onerror = function () { setStatus("Could not reach the NOC", true); };
      }).catch(function (err) {
        setStatus(err.message, true);
        reconnect.classList.remove("hidden");
      });
    }

    function shut() {
      state.closed = true;
      stopFollowing();
      if (state.rfb) {
        try { state.rfb.disconnect(); } catch (e) { /* already closed */ }
      }
      if (state.ws) {
        try { state.ws.close(); } catch (e) { /* already closed */ }
      }
      container.innerHTML = "";
      if (typeof options.onClose === "function") {
        options.onClose();
      }
    }

    close.addEventListener("click", shut);
    reconnect.addEventListener("click", function () {
      if (state.rfb) {
        try { state.rfb.disconnect(); } catch (e) { /* already closed */ }
        state.rfb = null;
      }
      connect();
    });

    connect();
    return { close: shut };
  }

  // Opens a terminal (or a VM's screen) inside `container`. options: { onClose, canOpenInTab }. Returns { close }.
  function openConsole(container, target, options) {
    options = options || {};
    if (target.kind === "vm") {
      return openScreen(container, target, options);
    }
    var state = { ws: null, term: null, fit: null, ctrl: false, closed: false };
    var root = el("div", "pp-console");
    var bar = el("div", "pp-console-bar");
    var title = el("strong", "pp-console-title", target.label || "Console");
    var status = el("span", "pp-console-state", "Loading...");
    var reconnect = el("button", "btn btn-secondary btn-small hidden", "Reconnect");
    reconnect.type = "button";
    var inTab = newTabLink(target, shut);
    var close = el("button", "btn btn-primary btn-small", "Close");
    close.type = "button";
    [title, status, reconnect].forEach(function (node) { bar.appendChild(node); });
    var keyboard = el("button", "btn btn-secondary btn-small pp-terminal-keyboard", "Keyboard");
    keyboard.type = "button";
    keyboard.addEventListener("click", function () { if (state.term) state.term.focus(); });
    bar.appendChild(keyboard);
    // Text size, remembered for every terminal (Ctrl + mouse wheel does the same on a computer)
    var sizeGroup = el("span", "pp-console-size");
    var smaller = el("button", "btn btn-secondary btn-small", "A−");
    var bigger = el("button", "btn btn-secondary btn-small", "A+");
    smaller.type = "button";
    bigger.type = "button";
    smaller.title = "Smaller text";
    bigger.title = "Bigger text";
    smaller.setAttribute("aria-label", "Smaller text");
    bigger.setAttribute("aria-label", "Bigger text");
    sizeGroup.appendChild(smaller);
    sizeGroup.appendChild(bigger);
    bar.appendChild(sizeGroup);
    function changeFont(delta) {
      var size = Math.max(10, Math.min(28, (Number(storedGet(FONT_KEY)) || defaultFont()) + delta));
      storedSet(FONT_KEY, String(size));
      if (state.term) {
        state.term.options.fontSize = size;
        try { state.fit.fit(); } catch (e) { /* not laid out */ }
        state.term.focus();
      }
    }
    smaller.addEventListener("click", function () { changeFont(-1); });
    bigger.addEventListener("click", function () { changeFont(1); });
    if (options.canOpenInTab !== false) {
      bar.appendChild(inTab);
    }
    bar.appendChild(close);
    var termBox = el("div", "pp-console-term");
    var keys = el("div", "pp-console-keys");
    var stopFollowing = followViewport(container);
    var hint = consoleHelp("Everything you type goes to the machine. Ctrl arms the next letter as a Ctrl key (Ctrl, then C = Ctrl+C). " +
      "Select text to copy it with Ctrl+C (Ctrl+Shift+C always copies); Ctrl+V pastes, and so does a right click with nothing selected. " +
      "Paste pastes your clipboard; Esc, Tab, the arrows and the symbols send those keys. Reconnect opens a new session. " +
      "Closed after 30 minutes without typing.");
    root.appendChild(bar);
    root.appendChild(hint);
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
      ctrlButton.setAttribute("aria-pressed", "false");
      var code = data.toUpperCase().charCodeAt(0);
      return code >= 64 && code <= 95 ? String.fromCharCode(code & 0x1f) : data;
    }

    function copyText(text) {
      if (!text) {
        return;
      }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(function () { flashStatus("Copied"); }, function () { flashStatus("Could not copy"); });
      }
    }

    function pasteClipboard() {
      if (navigator.clipboard && navigator.clipboard.readText) {
        // term.paste handles bracketed paste and line endings, and arrives through onData like typing
        navigator.clipboard.readText().then(function (text) { if (text && state.term) { state.term.paste(text); } }, function () {
          flashStatus("The browser did not allow reading the clipboard: use Ctrl+V");
        });
      }
    }

    // A short message in the status line that then gives way to what was there
    function flashStatus(text) {
      var before = status.textContent, wasError = status.classList.contains("pp-console-error");
      setStatus(text, false);
      setTimeout(function () {
        if (status.textContent === text) {
          setStatus(before, wasError);
        }
      }, 1500);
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
          button.setAttribute("aria-pressed", String(state.ctrl));
        } else if (pair[1] === "paste") {
          pasteClipboard();
        } else {
          send("i" + pair[1]);
        }
        if (state.term) {
          state.term.focus();
        }
      });
      if (pair[1] === "ctrl") {
        ctrlButton = button;
        button.setAttribute("aria-pressed", "false");
      }
      keys.appendChild(button);
    });

    function connect() {
      reconnect.classList.add("hidden");
      setStatus("Connecting...", false);
      return requestSession(target)
        .then(function (session) {
          if (state.closed) return;
          if (session.label) title.textContent = session.label;
          if (document.body.hasAttribute("data-console-page")) document.title = title.textContent + " - PingPoint NOC";
          var socket = openSocket(session);
          state.ws = socket;
          socket.onmessage = function (event) {
            if (typeof event.data === "string") {
              if (event.data === "ready") {
                setStatus("Connected", false);
                sendSize();
                state.term.focus();
              } else if (event.data.indexOf("hostkey:") === 0) {
                setStatus("Waiting for you to check the machine's key", false);
                askHostKey(root, JSON.parse(event.data.slice(8)), function (reply) { send(reply); });
              } else if (event.data.indexOf("login:") === 0) {
                setStatus("Waiting for the login", false);
                askLogin(root, JSON.parse(event.data.slice(6)), function (reply) {
                  setStatus("Signing in...", false);
                  send(reply);
                });
              } else if (event.data.indexOf("closed:") === 0) {
                var reason = event.data.slice(7);
                Array.prototype.forEach.call(root.querySelectorAll(".pp-console-prompt"), function (node) { node.remove(); });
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
      stopFollowing();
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
      Array.prototype.forEach.call(root.querySelectorAll(".pp-console-prompt"), function (node) { node.remove(); });
      connect();
    });

    loadLibrary().then(function () {
      if (state.closed) {
        return;
      }
      state.term = new window.Terminal({
        cursorBlink: true, scrollback: 5000, fontSize: Number(storedGet(FONT_KEY)) || defaultFont(),
        fontFamily: cssColor("--font-mono", "ui-monospace, Menlo, Consolas, monospace"), theme: terminalTheme(),
        allowProposedApi: false
      });
      state.fit = new window.FitAddon.FitAddon();
      state.term.loadAddon(state.fit);
      state.term.open(termBox);
      state.term.onData(function (data) { send("i" + applyCtrl(data)); });
      // Copy and paste like any other app. Ctrl+C copies when text is selected and is the interrupt key when nothing is
      // (as in Windows Terminal); Ctrl+Shift+C always copies. Ctrl+V and Ctrl+Shift+V paste through the browser's own paste
      // event, which xterm turns into input (with bracketed paste when the shell asks for it).
      state.term.attachCustomKeyEventHandler(function (event) {
        if (event.type !== "keydown" || !(event.ctrlKey || event.metaKey) || event.altKey) {
          return true;
        }
        var key = (event.key || "").toLowerCase();
        if (key === "c" && (event.shiftKey || event.metaKey || state.term.hasSelection())) {
          if (state.term.hasSelection()) {
            copyText(state.term.getSelection());
          }
          return false;
        }
        if (key === "v") {
          return false;  // not sent to the machine as ^V; the paste event does the work
        }
        return true;
      });
      termBox.addEventListener("contextmenu", function (event) {
        if (window.matchMedia("(pointer: coarse)").matches) {
          return;
        }
        // Right click: copy the selection, or paste when there is none (what PuTTY and Windows Terminal do)
        event.preventDefault();
        if (state.term.hasSelection()) {
          copyText(state.term.getSelection());
          state.term.clearSelection();
        } else {
          pasteClipboard();
        }
      });
      termBox.addEventListener("wheel", function (event) {
        if (event.ctrlKey) {  // Ctrl + wheel: text size, not the page zoom
          event.preventDefault();
          changeFont(event.deltaY < 0 ? 1 : -1);
        }
      }, { passive: false });
      termBox.addEventListener("click", function () {  // the padding around the text is part of the terminal
        if (state.term && !state.term.hasSelection()) {
          state.term.focus();
        }
      });
      state.term.onResize(function () { sendSize(); });
      var refit = function () {
        try { state.fit.fit(); } catch (e) { /* hidden or not laid out yet */ }
      };
      state.observer = new ResizeObserver(refit);
      state.observer.observe(termBox);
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
    available(target.kind).then(function (ok) {
      if (!ok) {
        return;
      }
      container.innerHTML = "";
      var group = el("span", "web-link");
      var isScreen = target.kind === "vm";
      var open = el("a", "btn btn-secondary btn-small web-link-open web-link-terminal", isScreen ? "Console" : (target.kind === "ssh" ? ">_ SSH" : ">_ Terminal"));
      open.title = (isScreen ? "Open the screen of " : "Open a terminal on ") + (target.label || "this machine");
      bindConsoleLink(open, target);
      var tab = el("a", "btn btn-secondary btn-small web-link-tab");
      tab.innerHTML = "<svg class='web-link-icon' viewBox='0 0 16 16' width='14' height='14' aria-hidden='true' focusable='false'><path d='M6 3.5h6.5V10M12.5 3.5 3.5 12.5' fill='none' stroke='currentColor' stroke-width='1.6' stroke-linecap='round' stroke-linejoin='round'/></svg>";
      tab.href = tabUrl(target);
      tab.target = "_blank";
      tab.rel = "noopener";
      tab.title = isScreen ? "Open the screen in a new tab" : "Open the terminal in a new tab";
      tab.setAttribute("aria-label", tab.title);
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
    bindLink: bindConsoleLink, tabUrl: tabUrl,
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
      kind: kind, hypervisor_id: query.get("hv") || "", device_id: query.get("dev") || undefined,
      vmid: query.has("vmid") ? Number(query.get("vmid")) : null, label: query.get("label") || "Console"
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
