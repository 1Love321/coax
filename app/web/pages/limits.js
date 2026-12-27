// Providers > Limits (#/providers/limits): how many streams coax plays at once from each FastChannels source, how the
// source signs in, and the order of the services that carry the same channels. Every change is saved at once.
import { api } from "../api.js";
import { $, esc, icon, toast, toastError, emptyState, skeletonCards, fmtInt } from "../ui.js";
import { invalidate } from "../state.js";

const KINDS = [["direct", "Direct"], ["tve", "TVE"], ["", "Free"]];
let root, lists = [], gen = 0;   // lists: [{p: provider, d: its sources answer}]

export async function mount(el) {
  root = el;
  root.innerHTML = `
    <div class="page-head">
      <div><div class="eyebrow"><a href="#/providers">Providers</a></div><h1>Limits</h1>
      <p class="sub">How many streams coax plays at once from each FastChannels source. When a source is full, coax plays the channel's next stream. A change applies from the next tune or switch and never stops a stream that is playing.</p></div>
      <div class="page-actions"><a class="btn" href="#/providers">Back to Providers</a></div>
    </div>
    <div class="grid" id="lList">${skeletonCards(1, 300)}</div>`;
  root.onclick = onClick;
  root.onchange = onChange;
  const mine = ++gen;
  try {
    const all = (await api.listProviders()).filter((p) => p.type === "fastchannels");
    const got = await Promise.all(all.map(async (p) => ({ p, d: await api.getSources(p.id) })));
    if (mine !== gen) return;
    lists = got;
    draw();
  } catch (e) {
    if (mine !== gen) return;
    $("#lList", root).innerHTML = `<div class="card">${emptyState({ title: "Limits could not load", text: e.message, actions: `<a class="btn" href="#/providers">Back to Providers</a>` })}</div>`;
  }
}
export function unmount() { gen++; }

function draw() {
  $("#lList", root).innerHTML = lists.map(cardHtml).join("")
    || `<div class="card">${emptyState({ title: "No FastChannels provider", text: "Limits are for the sources of a FastChannels provider. Other providers have a limit per line." })}</div>`;
}

export function cardHtml({ p, d }) {
  const at = (k) => (d.order.includes(k) ? d.order.indexOf(k) : 99);
  // Subscriptions first, the services that have an order on top, sources whose group is not selected last.
  const rank = (s) => [s.kind || s.limit ? 0 : 1, at(s.key), s.selected ? 0 : 1];
  const rows = [...d.sources].sort((a, b) => { const x = rank(a), y = rank(b); return x[0] - y[0] || x[1] - y[1] || x[2] - y[2] || a.name.localeCompare(b.name); });
  const paid = rows.filter((s) => s.kind || s.limit), free = rows.filter((s) => !(s.kind || s.limit));
  const list = (some) => some.map((s) => rowHtml(s, d.order)).join("");
  return `<section class="card limits-card" data-id="${esc(p.id)}"><div class="card-head"><h2>${esc(p.name)}</h2></div><div class="card-body">
    ${d.sources.length ? "" : `<p class="faint small">No sources yet. Refresh the provider first.</p>`}
    <p class="faint small" style="margin-bottom:8px">coax fills the numbered services in that order when a channel is on more than one of them. Channels Sling allows on one device at a time (ESPN, Disney Channel, Freeform and others) are never played from Sling.</p>
    <div class="group-list">${list(paid)}</div>
    ${free.length ? `<details class="events"><summary><span>Free sources, no limit</span><span class="faint small">${fmtInt(free.length)}</span></summary><div class="group-list">${list(free)}</div></details>` : ""}
  </div></section>`;
}

function rowHtml(s, order) {
  const name = esc(s.name), key = esc(s.key), i = order.indexOf(s.key), n = s.playing.length;
  const arrow = (step, word) => `<button type="button" class="btn btn-sm btn-ghost btn-icon" data-move="${step}" aria-label="Use ${name} ${word}" title="Use ${word}" ${order[i + step] ? "" : "disabled"}>${icon(step < 0 ? "arrowUp" : "arrowDown")}</button>`;
  return `<div class="group-item group-row limit-row" data-key="${key}">
    <span class="gname">${i < 0 ? "" : `<span class="num faint">${i + 1}.</span> `}${name}${s.selected ? "" : ` <span class="faint small">group not selected</span>`}</span>
    <span class="faint small num" title="${esc(s.playing.join(", "))}">${n} playing</span>
    ${i < 0 ? "" : `<span class="row" style="flex:none">${arrow(-1, "earlier")}${arrow(1, "later")}</span>`}
    <select class="input input-sm" data-kind aria-label="How ${name} signs in">${KINDS.map(([v, t]) => `<option value="${v}" ${v === s.kind ? "selected" : ""}>${t}</option>`).join("")}</select>
    <label class="row small" style="gap:6px;flex:none">Streams <input class="input input-sm mono" type="number" min="0" max="100" data-limit value="${esc(s.limit)}" aria-label="Streams at once from ${name}, 0 for no limit" title="0 for no limit"></label>
    <button type="button" class="btn btn-sm btn-ghost" data-reset ${s.changed ? "" : "disabled"} aria-label="Reset ${name}">Reset</button>
  </div>`;
}

const found = (el) => {
  const list = lists.find((x) => x.p.id === el.closest("[data-id]")?.dataset.id);
  return { list, key: el.closest("[data-key]")?.dataset.key };
};

// One save at a time, in the order made: body() is read when its turn comes, and only the last one redraws.
let queue = Promise.resolve(), waiting = 0;
function save(list, key, body, focus) {
  waiting++;
  return queue = queue.then(() => saveNow(list, key, body(), focus));
}

async function saveNow(list, key, body, focus) {
  const mine = gen;
  let saved = false;
  try {
    const d = await api.saveSources(list.p.id, body);
    invalidate("providers");
    saved = true;
    list.d = d;   // also after the page is left: a queued move starts from it
    if (mine !== gen) return;
    toast("Limits saved", d.sources.find((s) => s.key === key)?.name || "", "ok", 2500);
  } catch (e) {
    toastError("Could not save the limit", e);
    if (mine !== gen) return;
  } finally { waiting--; }
  if (!waiting) redraw(list, key, focus, saved);   // what the server has, also after a failed save
}

function redraw(list, key, focus, saved) {
  const typing = document.activeElement?.closest?.("[data-limit]"), row = typing && root.contains(typing) ? found(typing) : null;
  // A limit being typed: taking its field away would save what is there so far. Its own save redraws the page.
  if (row?.list && typing.value !== typing.defaultValue && typing.value !== String(row.list.d.sources.find((s) => s.key === row.key)?.limit)
    && (saved || row.list !== list || row.key !== key || focus !== "[data-limit]")) return;
  const open = [...root.querySelectorAll("details[open]")].map((d) => d.closest("[data-id]").dataset.id);
  const at = (id, k, what) => root.querySelector(`[data-id="${CSS.escape(id)}"] [data-key="${CSS.escape(k)}"] ${what}`);
  draw();
  root.querySelectorAll("details").forEach((d) => { d.open = open.includes(d.closest("[data-id]").dataset.id); });
  (row?.list ? at(row.list.p.id, row.key, "[data-limit]") : at(list.p.id, key, focus))?.focus();
}

function onChange(e) {
  const { list, key } = found(e.target), t = e.target;
  if (!key) return;
  if (t.matches("[data-kind]")) return save(list, key, () => ({ changes: { [key]: { kind: t.value } } }), "[data-kind]");
  if (!t.matches("[data-limit]")) return;
  const limit = Number(t.value);
  if (t.value.trim() === "" || !Number.isInteger(limit) || limit < 0 || limit > 100) {
    toast("Not saved", "Streams must be a whole number from 0 to 100. 0 means no limit.", "bad");
    return redraw(list, key, "[data-limit]");
  }
  save(list, key, () => ({ changes: { [key]: { limit } } }), "[data-limit]");
}

function onClick(e) {
  const b = e.target.closest("[data-move], [data-reset]");
  if (!b) return;
  const { list, key } = found(b);
  if (b.dataset.reset != null) return save(list, key, () => ({ changes: { [key]: null } }), "[data-limit]");
  save(list, key, () => {
    const order = [...list.d.order], i = order.indexOf(key), j = i + Number(b.dataset.move);
    if (j >= 0 && j < order.length) [order[i], order[j]] = [order[j], order[i]];
    return { order };
  }, `[data-move="${b.dataset.move}"]`);
}
