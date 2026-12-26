// Report a problem: a screenshot of this page and the log, both cleaned by the server so they do not name the IPTV
// service, then a new GitHub issue. GitHub takes no file in a link, so the files are saved for the user to drag in.
// Nothing is sent anywhere by coax itself. Clipboard and screen capture need https, which a LAN coax lacks.
import { api } from "./api.js";
import { $, esc, openModal, toast, toastError } from "./ui.js";

const REPO = "https://github.com/keithah/coax/issues/new";
const URL_MAX = 7000;   // GitHub refuses links past about 8,000 characters

// The page as it is on screen, as a copy with everything private taken out.
function copyPage() {
  const copy = document.body.cloneNode(true);
  const from = document.body.querySelectorAll("input, textarea, select");
  copy.querySelectorAll("input, textarea, select").forEach((el, i) => {
    const src = from[i];
    if (el.tagName === "SELECT") [...el.options].forEach((o, n) => o.toggleAttribute("selected", n === src.selectedIndex));
    else if (el.tagName === "TEXTAREA") el.textContent = src.value;
    else if (src.type === "checkbox" || src.type === "radio") el.toggleAttribute("checked", src.checked);
    else el.setAttribute("value", src.type === "password" ? "" : src.value);
  });
  // Address, sign-in and viewer details; other sites' pictures (a logo can name the service) and frames.
  copy.querySelectorAll("script, style, iframe, video, #netPill, #who, #toasts, #modalRoot, [data-private]").forEach((el) => el.remove());
  copy.querySelectorAll("img:not([src^='brand/'])").forEach((el) => el.removeAttribute("src"));
  copy.querySelectorAll("img[src^='brand/']").forEach((el) => el.remove());
  copy.querySelectorAll("[srcset], [style*='url(']").forEach((el) => { el.removeAttribute("srcset"); el.style.backgroundImage = "none"; });
  return copy;
}

// Every place a word can show, so the server can clean them all.
function words(copy) {
  const slots = [];
  const walk = document.createTreeWalker(copy, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    if (n.nodeValue.trim()) slots.push([n.nodeValue, (v) => { n.nodeValue = v; }]);
  }
  for (const el of copy.querySelectorAll("*")) {
    for (const name of ["value", "placeholder", "title"]) {
      const v = el.getAttribute(name);
      if (v && v.trim()) slots.push([v, (s) => el.setAttribute(name, s)]);
    }
  }
  return slots;
}

async function draw(copy) {
  const w = window.innerWidth, h = window.innerHeight;
  let css = "";
  for (const sheet of document.styleSheets) {
    try { css += [...sheet.cssRules].map((r) => r.cssText).join("\n"); } catch {}
  }
  const page = document.createElement("html");
  page.setAttribute("data-theme", document.documentElement.dataset.theme || "dark");
  const style = document.createElement("style");
  style.textContent = css.replace(/:root/g, "html") + `\n*{animation:none !important;transition:none !important}body{margin:${-window.scrollY}px 0 0 !important;width:${w}px}`;
  page.append(style, copy);
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}"><foreignObject width="100%" height="100%">${new XMLSerializer().serializeToString(page)}</foreignObject></svg>`;
  const img = new Image();
  await new Promise((done, fail) => {
    img.onload = done;
    img.onerror = () => fail(new Error("the browser could not draw the page"));
    img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;   // a blob: address would taint the canvas
  });
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const g = canvas.getContext("2d");
  g.fillStyle = getComputedStyle(document.body).backgroundColor;
  g.fillRect(0, 0, w, h);
  g.drawImage(img, 0, 0);
  return canvas.toDataURL("image/png");
}

// The lines worth putting in the link itself, newest kept, within what the link can carry.
export function excerpt(log, fits) {
  const lines = log.split("\n").filter(Boolean);
  const notable = lines.filter((l) => / (WARNING|ERROR|CRITICAL) |audio|status: /.test(l));
  const out = [];
  for (const line of (notable.length ? notable : lines).reverse()) {
    if (!fits([line, ...out].join("\n"))) break;
    out.unshift(line);
  }
  return out.join("\n");
}

export function issueUrl(title, what, info, log, shot) {
  const body = (tail) => [
    "### What happened", what || "(describe it here)",
    "### Setup", `- coax ${info.version}`, `- Providers: ${info.providers}`, `- Transcode: ${info.transcode ? "on" : "off"}`,
    `- Page: ${info.page}`, `- Browser: ${info.browser}`,
    shot ? "### Screenshot\nDrag `coax-screenshot.png` (saved to your downloads) here." : "",
    log ? "### Log\nDrag `coax-log.txt` (saved to your downloads) here. Latest notable lines:\n\n```\n" + tail + "\n```" : "",
  ].filter(Boolean).join("\n\n");
  const url = (tail) => `${REPO}?${new URLSearchParams({ title, body: body(tail) })}`;
  return url(log ? excerpt(log, (t) => url(t).length <= URL_MAX) : "");
}

function save(name, href) {
  const a = document.createElement("a");
  a.href = href;
  a.download = name;
  a.click();
}

export async function openReport() {
  const info = { page: location.hash.replace(/^#\/?/, "").split(/[/?]/)[0] || "channels", browser: navigator.userAgent };
  let shot = "";
  try {
    const copy = copyPage(), slots = words(copy);   // taken before the dialog covers the page
    const r = await api.report(slots.map((s) => s[0]));
    Object.assign(info, { version: r.version, providers: r.providers, transcode: r.transcode, log: r.log });
    slots.forEach((s, i) => s[1](r.texts[i]));
    shot = await draw(copy).catch((e) => { console.warn(e); return ""; });
  } catch (err) { toastError("Could not prepare the report", err); return; }

  const m = openModal({ title: "Report a problem", wide: true, body: `
    <p class="faint small">This opens a new issue on GitHub, which anyone can read. coax has hidden logins, addresses and your IPTV provider's name. Look over both before you send them: channel and group names are left in.</p>
    <div class="field"><label for="rpTitle">Title</label><input class="input" id="rpTitle" placeholder="Audio cut out on a channel"></div>
    <div class="field" style="margin:10px 0"><label for="rpWhat">What happened</label><textarea class="input" id="rpWhat" rows="3" placeholder="What you were watching, on which device, and what time"></textarea></div>
    ${shot ? `<label class="row" style="gap:8px"><input type="checkbox" class="check" id="rpShotOn" checked> Include screenshot</label>
    <img id="rpShot" src="${shot}" alt="Screenshot of the page you were on" style="display:block;max-width:100%;max-height:220px;border:1px solid var(--border);margin:6px 0">`
    : `<p class="faint small">The screenshot could not be made. You can attach your own on GitHub.</p>`}
    <label class="row" style="gap:8px;margin:8px 0"><input type="checkbox" class="check" id="rpLogOn" checked> Include log (you can delete lines)</label>
    <textarea class="input mono small" id="rpLog" rows="10" wrap="off" style="width:100%">${esc(info.log)}</textarea>`,
    foot: `<button class="btn" data-close>Cancel</button><button class="btn btn-primary" data-send>Open GitHub issue</button>` });

  $("#rpShotOn", m.el)?.addEventListener("change", (e) => { $("#rpShot", m.el).style.display = e.target.checked ? "block" : "none"; });
  $("#rpLogOn", m.el).addEventListener("change", (e) => { $("#rpLog", m.el).hidden = !e.target.checked; });
  $("[data-send]", m.el).addEventListener("click", () => {
    const log = $("#rpLogOn", m.el).checked ? $("#rpLog", m.el).value : "";
    const withShot = !!$("#rpShotOn", m.el)?.checked;
    const title = $("#rpTitle", m.el).value.trim() || "Problem report";
    // First, while this is still the click: a later window.open is blocked as a popup.
    window.open(issueUrl(title, $("#rpWhat", m.el).value.trim(), info, log, withShot), "_blank", "noopener");
    if (withShot) save("coax-screenshot.png", shot);
    if (log) save("coax-log.txt", URL.createObjectURL(new Blob([log], { type: "text/plain" })));
    if (withShot || log) toast("Files saved", "Drag them from your downloads into the issue.", "ok", 9000);
    m.close();
  });
}
