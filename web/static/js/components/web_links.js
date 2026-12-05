// ==========================================================================
// Links to a machine's own web interface (Proxmox :8006, a router page, Home Assistant...). Each link has two buttons:
// the label opens it in this tab, the arrow in a new one. They are plain anchors, so middle click, copy link and the
// installed app's own handling of outside addresses all work. The server only stores http(s) addresses; the page
// checks again before it writes one into the DOM.
// ==========================================================================

function webLinksHtml(links) {
  var html = "";
  var i = 0;
  if (!Array.isArray(links)) {
    return html;
  }
  for (i = 0; i < links.length; i += 1) {
    var link = links[i];
    if (!link || typeof link.url !== "string" || !/^https?:\/\//i.test(link.url)) {
      continue;
    }
    var label = escapeHtml(link.label || "Web UI");
    var href = escapeHtml(link.url);
    html += "<span class='web-link'>" +
      "<a class='btn btn-secondary btn-small web-link-open' href='" + href + "' rel='noopener noreferrer'>" + label + "</a>" +
      "<a class='btn btn-secondary btn-small web-link-tab' href='" + href + "' target='_blank' rel='noopener noreferrer'" +
      " title='Open " + label + " in a new tab' aria-label='Open " + label + " in a new tab'><svg class='web-link-icon' viewBox='0 0 16 16' width='14' height='14' aria-hidden='true' focusable='false'><path d='M6 3.5h6.5V10M12.5 3.5 3.5 12.5' fill='none' stroke='currentColor' stroke-width='1.6' stroke-linecap='round' stroke-linejoin='round'/></svg></a>" +
      "</span>";
  }
  return html;
}

// Fills (and shows or hides) a container with the links of one machine.
function renderWebLinks(container, links) {
  if (!container) {
    return;
  }
  var html = webLinksHtml(links);
  container.innerHTML = html;
  container.classList.toggle("hidden", html === "");
}
