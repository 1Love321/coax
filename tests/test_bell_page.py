"""The notifications bell (app.js) and its Send a message form, run in Node with the real ui.js helpers (skipped
without Node)."""
import json
import subprocess
import unittest

from app import clientapi
from tests.test_lineupview_page import NODE, plain, read


def bell():
    source = read("app.js")
    return source[source.index("// ---------- Notifications bell"):source.index('$("#bell").addEventListener')]


def note(nid, kind, text="", **more):
    return {"id": str(nid), "t": 1800000000, "kind": kind, "channel": "", "text": text, "read": False,
            "undone": False, "undo": None, **more}


@unittest.skipUnless(NODE, "node is not installed")
class BellTests(unittest.TestCase):
    def run_js(self, body, role="admin"):
        script = "globalThis.document = { addEventListener() {}, body: { dataset: { role: %s } } };\n%s\n%s\n%s" % (
            json.dumps(role), plain(read("ui.js")).replace("const toastError", "let toastError"), bell(),
            "(async () => { const out = await (async () => { %s })(); console.log(JSON.stringify(out)); })();" % body)
        out = subprocess.run([NODE, "-"], input=script, capture_output=True, text=True, timeout=30)
        if out.returncode:
            raise AssertionError(out.stderr)
        return json.loads(out.stdout)

    def shown(self, items, role="admin"):
        return self.run_js("notes = %s; return notesHtml();" % json.dumps({"items": items, "unread": 0}), role)

    def test_a_messages_text_is_escaped(self):
        got = self.shown([note(1, "message", "<b>x</b>")])
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", got)
        self.assertNotIn("<b>x</b>", got)

    def test_only_an_admin_can_send_and_delete_and_only_messages(self):
        items = [note(1, "message", "Dinner"), note(2, "blocked", "Slow")]
        admin, manager = self.shown(items), self.shown(items, "manager")
        self.assertIn("Send a message", admin)
        self.assertEqual(admin.count("Delete for everyone"), 1)
        self.assertIn('data-delete="1"', admin)
        self.assertNotIn("Send a message", manager)
        self.assertNotIn("Delete for everyone", manager)
        self.assertIn("Send a message", self.shown([]))   # an empty bell too

    def test_the_new_kinds_have_their_titles(self):
        for kind in ("message", "recording_stopped", "recording_done", "overflow"):
            self.assertIn(">%s</span>" % clientapi.NOTE_TITLES[kind], self.shown([note(1, kind)]), kind)

    def test_the_picker_offers_only_channels_a_lineup_lists(self):
        ref = lambda off=False: {"provider_off": off}
        channel = lambda i, **more: {"id": i, "number": str(i), "name": "C%d" % i, "lineups": ["a"],
                                     "streams": [ref()], **more}
        channels = [channel(10), channel(2), channel(3, event=True), channel(4, enabled=False),
                    channel(5, lineups=[]), channel(6, lineups=["off"]), channel(7, streams=[ref(True)])]
        lineups = [{"id": "a"}, {"id": "off", "enabled": False}]
        got = self.run_js("return noteChannels(%s, %s).map((c) => c.id);" % (json.dumps(channels), json.dumps(lineups)))
        self.assertEqual(got, [2, 10])

    def test_the_counter_is_the_servers_and_a_failed_send_keeps_the_text(self):
        got = self.run_js(r"""
const el = () => ({ value: "", listeners: {}, classList: { toggle() {}, add() {}, remove() {} },
  addEventListener(t, fn) { this.listeners[t] = fn; } });
const parts = {}, box = { ...el(), querySelector: (s) => (parts[s] ||= el()) };
const sent = [], errors = [], seen = [];
let fail = true;
globalThis.api = { notificationSend: async (body) => { sent.push(body); if (fail) throw new Error("unknown channel");
  return { items: [], unread: 0 }; } };
toast = () => {}; toastError = (what, e) => errors.push(what + ": " + e.message);
wireSend(box, () => {});
const text = parts["[data-note-text]"], send = parts["[data-note-send]"], count = parts["[data-note-count]"];
const type = (v) => { text.value = v; text.listeners.input(); seen.push([count.textContent, send.disabled]); };
type("  "); type("🎬".repeat(280)); type("🎬".repeat(281)); type(" hi\nthere ");
const submit = () => parts["form"].listeners.submit({ preventDefault() {} });
await submit(); const kept = text.value;
fail = false; parts["[data-note-channel]"].value = "7"; await submit();
return { seen, sent, errors, kept, after: [text.value, send.disabled] };
""")
        self.assertEqual(got["seen"], [["0/280", True], ["280/280", False], ["281/280", True], ["8/280", False]])
        self.assertEqual(got["errors"], ["Could not send: unknown channel"])
        self.assertEqual(got["kept"], " hi\nthere ")
        self.assertEqual(got["sent"], [{"text": " hi\nthere "}, {"text": " hi\nthere ", "channel": 7}])
        self.assertEqual(got["after"], ["", True])

    def test_a_dismiss_redraws_the_list_and_not_the_form(self):
        got = self.run_js(r"""
const list = { innerHTML: "" }, box = { addEventListener() {}, querySelector: () => ({ value: "", classList: { toggle() {} },
  addEventListener() {} }) };
let draws = 0, click;
const m = { body: { set innerHTML(v) { draws++; }, querySelector: (s) => (s === "[data-notes]" ? list : box) },
  el: { addEventListener(t, fn) { click = fn; } } };
openModal = () => m; pollNotes = async () => {};
globalThis.api = { notificationDismiss: async () => ({ items: [], unread: 0 }) };
await openNotes();
await click({ target: { closest: (s) => (s === "[data-dismiss]" ? { dataset: { dismiss: "1" } } : null) } });
return [draws, list.innerHTML];""")
        self.assertEqual(got[0], 0)
        self.assertIn("Nothing yet", got[1])


if __name__ == "__main__":
    unittest.main()
