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


# Two dialogs' worth of Send forms over fake elements, with sends and channel lists answered by hand.
FORMS = r"""
let focused = null;
const el = () => ({ value: "", listeners: {}, classList: { toggle() {}, add() {}, remove() {} },
  addEventListener(t, fn) { this.listeners[t] = fn; }, focus() { focused = this; } });
const open = () => {
  const parts = {}, box = { ...el(), open: true, querySelector: (s) => (parts[s] ||= el()) };
  const f = { draws: 0, text: box.querySelector("[data-note-text]"), channel: box.querySelector("[data-note-channel]"),
    send: box.querySelector("[data-note-send]"), hint: box.querySelector("[data-note-hint]") };
  f.text.value = draft.text;
  wireSend(box, () => f.draws++);
  f.load = () => box.listeners.toggle();
  f.submit = () => box.querySelector("form").listeners.submit({ preventDefault() {} });
  f.type = (v) => { f.text.value = v; f.text.listeners.input(); };
  return f;
};
const sent = [];
let answer, refuse, lists, noLists;
globalThis.api = {
  notificationSend: (body) => new Promise((ok, no) => { sent.push(body); answer = () => ok({ items: [], unread: 0 }); refuse = () => no(new Error("down")); }),
  listChannels: () => new Promise((ok, no) => { lists = () => ok([]); noLists = () => no(new Error("down")); }),
  listLineups: async () => [],
};
toast = () => {}; toastError = () => {}; pollNotes = () => {};
"""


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
  addEventListener(t, fn) { this.listeners[t] = fn; }, focus() {} });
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

    def test_send_waits_for_a_drafted_channel(self):
        got = self.run_js(FORMS + r"""
draft.text = "Dinner"; draft.channel = "7";
const f = open(), before = f.send.disabled, loading = f.load(), during = f.send.disabled;
await f.submit();
const early = sent.length;
lists(); await loading;
const after = f.send.disabled, done = f.submit(); answer(); await done;
return [before, during, early, after, sent];
""")
        self.assertEqual(got, [True, True, 0, False, [{"text": "Dinner", "channel": 7}]])

    def test_without_the_channel_list_the_form_says_so_and_sends_without_one(self):
        got = self.run_js(FORMS + r"""
draft.text = "Dinner"; draft.channel = "7";
const f = open(), loading = f.load();
noLists(); await loading;
const state = [f.send.disabled, f.hint.textContent, draft.channel];
const done = f.submit(); answer(); await done;
return [state, sent];
""")
        self.assertEqual(got[0], [False, "The channel list could not be loaded. Send sends the message without a channel.", "7"])
        self.assertEqual(got[1], [{"text": "Dinner"}])

    def test_a_second_submit_sends_nothing(self):
        got = self.run_js(FORMS + r"""
const f = open(); f.type("Dinner");
const done = f.submit(); await f.submit(); answer(); await done;
return sent.length;
""")
        self.assertEqual(got, 1)

    def test_a_dialog_reopened_during_a_send(self):
        got = self.run_js(FORMS + r"""
const out = [];
for (const [newer, ok] of [["", true], ["Bedtime", true], ["", false]]) {
  sent.length = 0;
  const a = open(); a.type("Dinner");
  const done = a.submit(), b = open();
  const waiting = b.send.disabled;
  await b.submit();
  if (newer) b.type(newer);
  const still = b.send.disabled;
  (ok ? answer : refuse)(); await done;
  out.push([waiting, still, sent.length, b.text.value, b.send.disabled, b.draws, draft.text]);
  draft.text = "";
}
return out;
""")
        self.assertEqual(got, [[True, True, 1, "", True, 1, ""],
                               [True, True, 1, "Bedtime", False, 1, "Bedtime"],
                               [True, True, 1, "Dinner", False, 1, "Dinner"]])

    def test_a_sent_draft_is_cleared_when_the_field_dropped_a_leading_line_break(self):
        got = self.run_js(FORMS + r"""
draft.text = "\nDinner";
const f = open();
f.text.value = "Dinner";   // as the HTML parser leaves a textarea
const done = f.submit(); answer(); await done;
return [f.text.value, draft.text, f.send.disabled];
""")
        self.assertEqual(got, ["", "", True])

    def test_after_a_send_the_text_field_has_the_focus(self):
        got = self.run_js(FORMS + r"""
const f = open(); f.type("Dinner");
const done = f.submit(); answer(); await done;
return focused === f.text;
""")
        self.assertIs(got, True)

    def test_after_a_send_an_open_confirmation_keeps_the_focus(self):
        got = self.run_js(FORMS + r"""
const f = open(); f.type("Dinner");
const done = f.submit(); document.activeElement = el(); answer(); await done;
return focused === null;
""")
        self.assertIs(got, True)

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
