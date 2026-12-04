// ==========================================================================
// New machines on a hypervisor: a VM or container the Proxmox poller found and nothing monitors yet. The same small panel
// is used in the Topology card of the machine and in the "Getting started" guide. An administrator can add it (a name, the
// address it answers on and what it is) or ignore it; adding shows the command that also collects its metrics and logs.
// Nothing runs on the machine by itself: the command is for the person to paste.
// ==========================================================================

var GUEST_ROLES = [
  ["linux", "Linux host"], ["server", "Server"], ["dns", "DNS resolver"], ["switch", "Switch"], ["ap", "Access point"], ["unknown", "Other"]
];

function guestCommand() {
  return "curl -s " + window.location.origin + "/api/bootstrap.sh | sudo MININOC_ENROLL_TOKEN=" +
    (typeof enrollTokenForCommand === "function" ? enrollTokenForCommand() : "<enrolment token>") + " bash";
}

function copyTextOrSelect(text, codeEl) {
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text).then(function () { return true; }, function () { return false; });
  }
  // Plain http on the local network: no clipboard API, so select the text for the person to copy.
  try {
    var range = document.createRange();
    range.selectNodeContents(codeEl);
    var selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  } catch (e) {
    // nothing else to try
  }
  return Promise.resolve(false);
}

// A notice that stays until it is closed (a Topology card or a list that refreshes would take the command away).
async function showAdoptedNotice(result, guest) {
  var box = document.getElementById("guest-adopted-notice");
  if (!box) {
    return;
  }
  if (typeof loadEnrollToken === "function") {
    await loadEnrollToken();
  }
  box.innerHTML = "";
  var title = document.createElement("strong");
  title.textContent = result.name + " is now monitored" + (result.created ? "" : " (linked to the existing " + result.device_id + ")");
  var intro = document.createElement("p");
  intro.textContent = "It is watched by ping from " + result.ip + " and by its hypervisor. To also collect its CPU, memory, " +
    "disks and logs, run this on the machine:";
  var code = document.createElement("code");
  code.className = "adopted-command";
  code.textContent = guestCommand();
  var note = document.createElement("p");
  note.className = "dest-blurb";
  note.textContent = "A machine with no shell (Home Assistant OS, TrueNAS, an appliance) cannot run it: ping and the " +
    "hypervisor's own numbers are what it gets.";
  var actions = document.createElement("div");
  actions.className = "web-links";
  var copy = document.createElement("button");
  copy.type = "button";
  copy.className = "btn btn-secondary btn-small";
  copy.textContent = "Copy command";
  copy.addEventListener("click", function () {
    copyTextOrSelect(code.textContent, code).then(function (copied) {
      copy.textContent = copied ? "Copied" : "Selected: press Ctrl+C";
    });
  });
  var close = document.createElement("button");
  close.type = "button";
  close.className = "btn btn-primary btn-small";
  close.textContent = "Done";
  close.addEventListener("click", function () { box.classList.add("hidden"); box.innerHTML = ""; });
  actions.appendChild(copy);
  actions.appendChild(close);
  [title, intro, code, note, actions].forEach(function (el) { box.appendChild(el); });
  box.classList.remove("hidden");
  close.focus();
}

function guestFieldRow(labelText, input, id) {
  var row = document.createElement("div");
  row.className = "settings-field";
  var label = document.createElement("label");
  label.setAttribute("for", id);
  label.textContent = labelText;
  input.id = id;
  row.appendChild(label);
  row.appendChild(input);
  return row;
}

// guest: one item of GET /api/guests/new. onChange runs after the machine was added or ignored (to refresh the lists).
function newGuestPanel(guest, onChange) {
  var wrap = document.createElement("div");
  wrap.className = "new-guest";
  var kind = guest.guest_type === "qemu" ? "VM" : "Container";
  var head = document.createElement("p");
  head.className = "dest-blurb";
  head.textContent = kind + " " + guest.vmid + " on " + guest.hypervisor_name + " (" + guest.status + "). " +
    "It exists on the hypervisor but nothing monitors it yet.";
  wrap.appendChild(head);
  if (!canEditSettings()) {
    var locked = document.createElement("p");
    locked.className = "dest-blurb";
    locked.textContent = "An administrator can add it: sign in under Settings > Account.";
    wrap.appendChild(locked);
    return wrap;
  }
  var key = "ng-" + guest.hypervisor_id + "-" + guest.vmid;
  var name = document.createElement("input");
  name.className = "form-input";
  name.type = "text";
  name.maxLength = 64;
  name.value = guest.name;
  var ip = document.createElement("input");
  ip.className = "form-input";
  ip.type = "text";
  ip.spellcheck = false;
  ip.inputMode = "decimal";
  ip.value = guest.ips && guest.ips.length ? guest.ips[0] : "";
  ip.placeholder = guest.ips && guest.ips.length ? "" : "the address it answers on, e.g. 192.0.2.50";
  var role = document.createElement("select");
  role.className = "form-select";
  GUEST_ROLES.forEach(function (pair) {
    var option = document.createElement("option");
    option.value = pair[0];
    option.textContent = pair[1];
    role.appendChild(option);
  });
  var msg = document.createElement("p");
  msg.className = "settings-msg";
  msg.setAttribute("role", "status");
  var add = document.createElement("button");
  add.type = "button";
  add.className = "btn btn-primary btn-small";
  add.textContent = "Add to monitoring";
  var ignore = document.createElement("button");
  ignore.type = "button";
  ignore.className = "btn btn-secondary btn-small";
  ignore.textContent = "Ignore";
  ignore.title = "Leave it out of this list (it can be brought back in Settings > Targets, under Ignored machines)";

  function busy(on) { add.disabled = on; ignore.disabled = on; }
  async function send(action, body) {
    busy(true);
    msg.className = "settings-msg";
    msg.textContent = "Working...";
    try {
      var result = await sendSettingsRequest(
        "POST", "/api/guests/" + encodeURIComponent(guest.hypervisor_id) + "/" + guest.vmid + "/" + action, body
      );
      msg.textContent = "";
      return result;
    } catch (err) {
      msg.className = "settings-msg error";
      msg.textContent = err.message;
      busy(false);
      return null;
    }
  }
  add.addEventListener("click", async function () {
    var result = await send("adopt", { name: name.value.trim(), ip: ip.value.trim(), device_type: role.value });
    if (result) {
      showToast(result.name + " added to monitoring");
      showAdoptedNotice(result, guest);
      if (typeof onChange === "function") { onChange(); }
    }
  });
  ignore.addEventListener("click", async function () {
    var result = await send("dismiss", {});
    if (result) {
      showToast(guest.name + " ignored");
      if (typeof onChange === "function") { onChange(); }
    }
  });
  var actions = document.createElement("div");
  actions.className = "web-links";
  actions.appendChild(add);
  actions.appendChild(ignore);
  wrap.appendChild(guestFieldRow("Name", name, key + "-name"));
  wrap.appendChild(guestFieldRow("Address", ip, key + "-ip"));
  wrap.appendChild(guestFieldRow("What it is", role, key + "-role"));
  wrap.appendChild(actions);
  wrap.appendChild(msg);
  return wrap;
}

// The machines left out of the new-machines list, each with a button that brings it back (administrators only).
async function loadIgnoredGuests() {
  var bar = document.getElementById("ignored-guests-bar");
  var list = document.getElementById("ignored-guests-list");
  if (!bar || !list) {
    return;
  }
  var data;
  try {
    data = await fetchJson("/api/guests/ignored");
  } catch (err) {
    bar.classList.add("hidden");
    return;
  }
  var guests = data.guests || [];
  list.innerHTML = "";
  bar.classList.toggle("hidden", guests.length === 0);
  guests.forEach(function (guest) {
    var item = document.createElement("li");
    item.className = "ignored-guest";
    var text = document.createElement("span");
    text.textContent = guest.name + " (" + (guest.guest_type === "lxc" ? "container" : "VM") + " " + guest.vmid + " on " +
      guest.hypervisor_name + (guest.ips && guest.ips.length ? ", " + guest.ips[0] : "") + ")";
    item.appendChild(text);
    if (canEditSettings()) {
      var back = document.createElement("button");
      back.type = "button";
      back.className = "btn btn-secondary btn-small";
      back.textContent = "Bring back";
      back.addEventListener("click", async function () {
        back.disabled = true;
        try {
          await sendSettingsRequest("POST", "/api/guests/" + encodeURIComponent(guest.hypervisor_id) + "/" + guest.vmid + "/dismiss",
            { restore: true });
          showToast(guest.name + " is a new machine again");
          refreshAfterGuestChange();
        } catch (err) {
          back.disabled = false;
          showToast(err.message);
        }
      });
      item.appendChild(back);
    }
    list.appendChild(item);
  });
}

// What to refresh after a machine was added or ignored, wherever the panel was shown.
function refreshAfterGuestChange() {
  loadIgnoredGuests();
  if (typeof loadTopology === "function") { loadTopology(); }
  if (typeof loadSetupGuide === "function") { loadSetupGuide(); }
  if (typeof loadSettingsInventory === "function") { loadSettingsInventory(); }
  if (typeof loadOverviewAndDevice === "function") { loadOverviewAndDevice(); }
}
