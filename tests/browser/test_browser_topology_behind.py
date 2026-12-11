"""Browser test: the map follows "Behind" (a machine goes below what it depends on) and stays readable at any width."""

import json

from .support import BrowserTestCase
from .test_browser_topology import open_topology


def node(node_id, kind, behind=None, parent=None, **extra):
    data = {"id": node_id, "name": node_id, "label": node_id, "type": kind, "device_type": kind, "status": "healthy",
            "ip": "192.0.2.%d" % (len(node_id) + 10), "depends_on": behind, "parent_device_id": parent, "parent_id": parent}
    data.update(extra)
    return data


def link(source, target, kind):
    return {"source": source, "target": target, "link_type": kind, "label": ""}


# router - switch behind it - access point, DNS and the hypervisor behind the switch - containers and VMs on the hypervisor
SUBNET = "subnet:192.0.2.0/24"
GUESTS = ["apps", "core", "media", "noc", "nas", "soc", "lab", "desk"]
TOPOLOGY = {
    "ok": True,
    "nodes": [
        node("router", "router"),
        node("access-point", "server", behind="switch"),
        node("dns", "server", behind="switch", device_type="dns"),
        node("switch", "server", behind="router"),
        node("pve", "hypervisor", behind="switch"),
        node("service", "server", behind="core"),
    ] + [node(name, "guest", parent="pve") for name in GUESTS],
    "links": [
        link("router", SUBNET, "interface"),
        link(SUBNET, "switch", "network"),
        link("router", "switch", "dependency"),
        link("switch", "access-point", "dependency"),
        link("switch", "dns", "dependency"),
        link("switch", "pve", "dependency"),
        link("core", "service", "dependency"),
    ] + [link("pve", name, "hypervisor_host") for name in GUESTS],
    "subnets": [{"id": SUBNET, "name": "lan", "cidr": "192.0.2.0/24", "interface_name": "lan", "nodes_count": 4}],
}

# Samples every dependency line and returns the cards (other than its two ends) that it runs through
CROSSINGS = """() => {
    const pos = TOPOLOGY_STATE.nodePositions;
    const out = [];
    document.querySelectorAll('.topo-link.link-dependency').forEach(path => {
        const ends = [path.dataset.source, path.dataset.target];
        const len = path.getTotalLength();
        for (let at = 0; at <= len; at += 4) {
            const p = path.getPointAtLength(at);
            Object.keys(pos).forEach(id => {
                const c = pos[id];
                if (!ends.includes(id) && p.x > c.x && p.x < c.x + c.width && p.y > c.y && p.y < c.y + c.height
                        && !out.includes(ends.join('>') + ' through ' + id)) out.push(ends.join('>') + ' through ' + id);
            });
        }
    });
    return out;
}"""

OVERLAPS = """() => {
    const cards = Object.values(TOPOLOGY_STATE.nodePositions);
    const out = [];
    cards.forEach((a, i) => cards.slice(i + 1).forEach(b => {
        if (a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height)
            out.push(a.node.id + ' / ' + b.node.id);
    }));
    return out;
}"""

# How far the drawing is from the middle of the panel, and how much of it sticks out sideways
FRAMING = """() => {
    const view = document.getElementById('topology-viewport').getBoundingClientRect();
    const drawn = document.getElementById('topology-root-group').getBoundingClientRect();
    return {offCentre: Math.abs((drawn.left + drawn.right) / 2 - (view.left + view.right) / 2),
            outside: Math.max(view.left - drawn.left, drawn.right - view.right), scale: TOPOLOGY_STATE.scale};
}"""


class TopologyBehindTest(BrowserTestCase):
    def open_fixture(self, page, topology=TOPOLOGY):
        page.route("**/api/topology*", lambda route: route.fulfill(status=200, content_type="application/json",
                                                                 body=json.dumps(topology)))
        page.reload()
        open_topology(page)
        page.wait_for_selector('.topo-node[data-node-id="access-point"]')

    def test_each_machine_is_below_what_it_sits_behind(self):
        page = self.open_page()
        self.open_fixture(page)
        y = page.evaluate("() => Object.fromEntries(Object.entries(TOPOLOGY_STATE.nodePositions).map(([k, v]) => [k, v.y]))")
        self.assertLess(y["router"], y[SUBNET])
        self.assertLess(y[SUBNET], y["switch"])
        for child in ("access-point", "dns", "pve"):
            self.assertLess(y["switch"], y[child], child + " is not below the switch")
        self.assertLess(y["pve"], y["apps"])
        self.assertLess(y["core"], y["service"], "what runs behind a guest is not below it")
        self.assertEqual(page.evaluate(CROSSINGS), [])
        self.assertEqual(page.evaluate(OVERLAPS), [])

    def test_the_cable_of_a_free_standing_hypervisor_crosses_no_card(self):
        # The hypervisor sits behind nothing: its cable drops from the subnet past the switch and what hangs from it
        free = dict(TOPOLOGY, nodes=[dict(n, depends_on=None) if n["id"] == "pve" else n for n in TOPOLOGY["nodes"]],
                    links=[x for x in TOPOLOGY["links"] if x["target"] != "pve"] + [link(SUBNET, "pve", "network")])
        page = self.open_page()
        self.open_fixture(page, free)
        self.assertEqual(page.evaluate(CROSSINGS.replace(".link-dependency", ".link-network")), [])
        self.assertEqual(page.evaluate(CROSSINGS), [])
        self.assertEqual(page.evaluate(OVERLAPS), [])

    def test_a_dns_server_says_so_on_its_card(self):
        page = self.open_page()
        self.open_fixture(page)
        self.assertEqual(page.locator('.topo-node[data-node-id="dns"] .topo-node-badge').text_content(), "DNS")
        self.assertEqual(page.locator('.topo-node[data-node-id="access-point"] .topo-node-badge').text_content(), "HOST")

    def test_hosted_guest_lines_have_the_style_of_the_legend(self):
        page = self.open_page()
        self.open_fixture(page)
        style = page.evaluate("""() => getComputedStyle(document.querySelector('.topo-link.link-hypervisor_host')).strokeDasharray""")
        self.assertNotEqual(style, "none")

    def test_the_map_is_centred_and_readable_at_every_width(self):
        page = self.open_page()
        self.open_fixture(page)
        for width in (1440, 1280, 1100, 1000, 900, 760, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            page.wait_for_timeout(500)
            framing = page.evaluate(FRAMING)
            self.assertLess(framing["offCentre"], 12, "not centred at %d: %s" % (width, framing))
            self.assertLess(framing["outside"], 1, "wider than the panel at %d: %s" % (width, framing))
            self.assertGreaterEqual(framing["scale"], 0.5, "unreadable at %d: %s" % (width, framing))
            self.assertEqual(page.evaluate(OVERLAPS), [], "overlap at %d" % width)
