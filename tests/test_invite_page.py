"""The invite page, run in Node on its own source against a fake fetch and a small fake DOM (skipped without Node)."""
import json
import subprocess
import unittest

from tests.test_lineupview_page import NODE, plain, read

# The page's elements are those invite.html names, each made when first asked for.
FAKE = r"""
const els = {}, sent = [];
const el = (id) => (els[id] ||= { id, hidden: id === "inviteForm" || id === "inviteError", value: "", textContent: "",
  disabled: false, listeners: {}, addEventListener(t, fn) { this.listeners[t] = fn; }, focus() {}, select() {} });
globalThis.document = { getElementById: el };
let replaced, went;
globalThis.history = { replaceState: (state, title, url) => { replaced = url; } };
globalThis.location = { search: "?code=abc123", replace: (url) => { went = url; } };
globalThis.fetch = async (url, opt) => {
  sent.push([String(url), opt.method, JSON.parse(opt.body)]);
  const [status, body] = ANSWERS[String(url)];
  return { ok: status < 300, status, json: async () => body };
};
const settle = () => new Promise((ok) => setTimeout(ok, 20));
const submit = async () => { await el("inviteForm").listeners.submit({ preventDefault() {} }); await settle(); };
const seen = () => ({ form: !el("inviteForm").hidden, error: el("inviteError").hidden ? "" : el("inviteError").textContent });
"""

LOOK = [200, {"name_hint": "Bo", "verify": False, "email_hint": ""}]


@unittest.skipUnless(NODE, "node is not installed")
class InvitePageTests(unittest.TestCase):
    def run_js(self, body, look=LOOK, accept=(200, {"next": "/welcome.html"})):
        answers = {"/api/invite/look": look, "/api/invite/accept": accept}
        script = "const ANSWERS = %s;\n%s\n%s\n(async () => { await settle(); %s })();" % (
            json.dumps(answers), FAKE, plain(read("invite.js")), body)
        out = subprocess.run([NODE, "-"], input=script, capture_output=True, text=True, timeout=30)
        if out.returncode:
            raise AssertionError(out.stderr)
        return json.loads(out.stdout)

    def test_accept(self):
        got = self.run_js("""const name = el("inviteName").value, first = seen();
el("inviteName").value = " Mia "; el("invitePass").value = "a-long-pass"; await submit();
console.log(JSON.stringify({ name, first, replaced, sent, went }));""")
        self.assertEqual(got, {"name": "Bo", "first": {"form": True, "error": ""}, "replaced": "/invite.html",
                               "went": "/welcome.html", "sent": [
                                   ["/api/invite/look", "POST", {"code": "abc123"}],
                                   ["/api/invite/accept", "POST",
                                    {"code": "abc123", "name": "Mia", "password": "a-long-pass"}]]})

    def test_an_ended_invite_shows_why_and_no_form(self):
        got = self.run_js("console.log(JSON.stringify(seen()));", look=[404, {"error": "This invite has ended."}])
        self.assertEqual(got, {"form": False, "error": "This invite has ended."})

    def test_a_refused_name_keeps_the_form(self):
        got = self.run_js("await submit(); console.log(JSON.stringify([seen(), went || null]));",
                          accept=[400, {"error": "There is already an account named Bo."}])
        self.assertEqual(got, [{"form": True, "error": "There is already an account named Bo."}, None])

    def test_an_invite_that_ends_while_typing_takes_the_form_away(self):
        got = self.run_js("await submit(); console.log(JSON.stringify(seen()));", accept=[404, {"error": "Ended."}])
        self.assertEqual(got, {"form": False, "error": "Ended."})


if __name__ == "__main__":
    unittest.main()
