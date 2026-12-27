// The invite page: open to anyone holding a link. Plain fetch, as login.js: there is no sign-in to come back from.

const form = document.getElementById("inviteForm");
const error = document.getElementById("inviteError");
const button = document.getElementById("inviteBtn");
const nameInput = document.getElementById("inviteName");
const passInput = document.getElementById("invitePass");
const sendButton = document.getElementById("inviteSend");
const sentNote = document.getElementById("inviteSent");
const codeInput = document.getElementById("inviteCode");
let verify = false;   // the invite wants the code mailed to its address

// Out of the address bar, but in the entry's state: a reload, or a phone that dropped the tab, keeps the invite.
const code = new URLSearchParams(location.search).get("code") || history.state?.code || "";
history.replaceState({ code }, "", "/invite.html");

function show(message) {
  error.textContent = message;
  error.hidden = !message;
}

// The answer, or null once why not is on the page. 404: the invite has ended, so there is nothing left to fill in.
async function post(path, body) {
  try {
    const res = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), cache: "no-store" });
    let data = {};
    try { data = await res.json(); } catch {}
    if (res.ok) return data;
    if (res.status === 404) form.hidden = true;
    show(data.error || `That did not work (${res.status}).`);
  } catch {
    show("Could not reach the coax server.");
  }
  return null;
}

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  show("");
  button.disabled = true;
  const data = await post("/api/invite/accept", { code, name: nameInput.value.trim(), password: passInput.value,
    ...(verify && { email_code: codeInput.value.trim() }) });
  if (data) location.replace(data.next);
  else button.disabled = false;
});

sendButton.addEventListener("click", async () => {
  show("");
  sentNote.hidden = true;
  sendButton.disabled = true;
  if (await post("/api/invite/code", { code })) sentNote.hidden = false;
  sendButton.disabled = false;
});

if (!code) show("This invite has ended or was already used.");   // nothing to ask, and asking counts a failed try
else post("/api/invite/look", { code }).then((data) => {
  if (!data) return;
  nameInput.value = data.name_hint;
  verify = data.verify;
  if (verify) sendButton.textContent = `Send code to ${data.email_hint}`;
  document.getElementById("inviteVerify").hidden = !verify;
  form.hidden = false;
});
