"""The invite page, run in Node on its own source against a fake fetch and a small fake DOM (skipped without Node)."""
import json
import subprocess
import unittest

from tests.test_lineupview_page import NODE, plain, read

# The page's elements are those invite.html names, each made when first asked for.
FAKE = r"""
const els = {}, sent = [];
const el = (id) => (els[id] ||= { id, hidden: ["inviteForm", "inviteError", "inviteVerify", "inviteSent"].includes(id), value: "", textContent: "",
  disabled: false, listeners: {}, addEventListener(t, fn) { this.listeners[t] = fn; }, focus() {}, select() {} });
globalThis.document = { getElementById: el };
let replaced, went;
globalThis.history = { state: STATE, replaceState(state, title, url) { this.state = state; replaced = url; } };
globalThis.location = { search: SEARCH, replace: (url) => { went = url; } };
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
    def run_js(self, body, look=LOOK, accept=(200, {"next": "/welcome.html"}), search="?code=abc123", state=None,
               send=(200, {})):
        answers = {"/api/invite/look": look, "/api/invite/accept": accept, "/api/invite/code": send}
        script = "const ANSWERS = %s, SEARCH = %s, STATE = %s;\n%s\n%s\n(async () => { await settle(); %s })();" % (
            json.dumps(answers), json.dumps(search), json.dumps(state), FAKE, plain(read("invite.js")), body)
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

    def test_a_reload_keeps_the_invite(self):
        body = "console.log(JSON.stringify([history.state, replaced, sent, seen()]));"
        first = self.run_js(body)
        self.assertEqual(first[:2], [{"code": "abc123"}, "/invite.html"])
        self.assertEqual(self.run_js(body, search="", state=first[0]), first)

    def test_no_code_at_all_asks_nothing(self):
        got = self.run_js("console.log(JSON.stringify([sent, seen()]));", search="")
        self.assertEqual(got, [[], {"form": False, "error": "This invite has ended or was already used."}])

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


    VERIFY = [200, {"name_hint": "Bo", "verify": True, "email_hint": "m***@example.com"}]
    CLICK = 'await el("inviteSend").listeners.click(); await settle();'

    def test_verification_shows_the_masked_address_and_sends_the_code_with_accept(self):
        got = self.run_js("""const first = [!el("inviteVerify").hidden, el("inviteSend").textContent, !el("inviteSent").hidden];
%s const after = [!el("inviteSent").hidden, el("inviteSend").disabled];
el("invitePass").value = "a-long-pass"; el("inviteCode").value = " 123456 "; await submit();
console.log(JSON.stringify({ first, after, sent: sent.slice(1), went }));""" % self.CLICK, look=self.VERIFY)
        self.assertEqual(got, {"first": [True, "Send code to m***@example.com", False], "after": [True, False],
                               "went": "/welcome.html", "sent": [
                                   ["/api/invite/code", "POST", {"code": "abc123"}],
                                   ["/api/invite/accept", "POST", {"code": "abc123", "name": "Bo",
                                                                   "password": "a-long-pass", "email_code": "123456"}]]})

    def test_a_code_that_cannot_be_sent_shows_why(self):
        got = self.run_js(self.CLICK + """
console.log(JSON.stringify([seen(), el("inviteSent").hidden, el("inviteSend").disabled]));""",
                          look=self.VERIFY, send=[400, {"error": "Email is not working."}])
        self.assertEqual(got, [{"form": True, "error": "Email is not working."}, True, False])

    def test_without_verification_there_is_no_code_field(self):
        self.assertEqual(self.run_js('console.log(JSON.stringify(el("inviteVerify").hidden));'), True)

if __name__ == "__main__":
    unittest.main()
