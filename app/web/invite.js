// The invite page: open to anyone holding a link. Plain fetch, as login.js: there is no sign-in to come back from.

const form = document.getElementById("inviteForm");
const error = document.getElementById("inviteError");
const button = document.getElementById("inviteBtn");
const nameInput = document.getElementById("inviteName");
const passInput = document.getElementById("invitePass");

const code = new URLSearchParams(location.search).get("code") || "";
history.replaceState(null, "", "/invite.html");   // the code stays out of the address bar and the history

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
  const data = await post("/api/invite/accept", { code, name: nameInput.value.trim(), password: passInput.value });
  if (data) location.replace(data.next);
  else button.disabled = false;
});

post("/api/invite/look", { code }).then((data) => {
  if (!data) return;
  nameInput.value = data.name_hint;
  form.hidden = false;
});
