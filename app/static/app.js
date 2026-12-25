import { $, out, add } from "./dom.js";
import { showHistory } from "./history.js";
import { renderBrief, skillList, saveBrief } from "./report.js";

let path,
  generation = 0;
async function api(url, data, method = "POST") {
  const r = await fetch(
    url,
    data
      ? { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) }
      : {},
  );
  if (r.status === 401) location.replace("/login");
  const value = await r.json().catch(() => null);
  if (!value)
    throw Error(
      "Server returned an unexpected response (HTTP " +
        r.status +
        "). Check the server terminal and retry.",
    );
  if (!r.ok)
    throw Error(
      typeof value.detail === "string" ? value.detail : "Check your inputs and try again.",
    );
  return value;
}
function reset() {
  generation++;
  sessionStorage.removeItem("run");
  sessionStorage.removeItem("previousRun");
  if (location.pathname === "/history") return location.assign("/");
  path = null;
  out.replaceChildren();
  $("notice").textContent = "";
  $("entry").hidden = false;
  $("query").focus();
  $("query").select();
  window.scrollTo(0, 0);
}
$("home").onclick = reset;
$("research").onclick = location.pathname === "/history" ? () => location.assign("/") : reset;
document.querySelectorAll("header [aria-controls]").forEach((button) => {
  button.onclick = async () => {
    const dialog = $(button.getAttribute("aria-controls"));
    dialog.showModal();
    if (dialog.id !== "markets" || $("countries").children.length) return;
    $("countries").textContent = "Loading…";
    try {
      const markets = await api("/markets");
      $("countries").replaceChildren();
      for (const [country, currency] of markets) {
        add(add($("countries"), "li", country), "small", currency);
      }
    } catch (e) {
      $("countries").textContent = e.message;
    }
  };
});
function leaveWorkspace() {
  generation++;
  sessionStorage.removeItem("run");
  sessionStorage.removeItem("previousRun");
  location.replace("/");
}
window.addEventListener("storage", (event) => {
  if (event.key === "scout:session") leaveWorkspace();
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted) location.reload();
});
api("/auth/me").then((profile) => {
  $("company").textContent = profile.company;
  $("company").title = profile.email;
}).catch((e) => ($("notice").textContent = e.message));
function previous() {
  if (location.pathname === "/history") return;
  const old = sessionStorage.getItem("previousRun");
  if (!old) return;
  add(out, "button", "Back to previous report").onclick = () => {
    path = old;
    sessionStorage.setItem("run", path);
    sessionStorage.removeItem("previousRun");
    poll();
  };
}
function again() {
  add(out, "button", "New search").onclick = reset;
}
function field(form, label, value = "", type = "text") {
  const input = add(add(form, "label", label), "input", "");
  input.type = type;
  input.value = value;
  input.required = true;
  return input;
}
async function submit(url, data) {
  const current = ++generation;
  $("notice").textContent = "";
  try {
    const value = await api(url, data);
    if (current !== generation) return;
    if (url.endsWith("/rerun") || url.endsWith("/retry"))
      sessionStorage.setItem("previousRun", path);
    path = "/runs/" + value.run_id;
    sessionStorage.setItem("run", path);
    if (location.pathname === "/history") return location.assign("/");
    await poll();
  } catch (e) {
    if (current === generation) $("notice").textContent = e.message;
  }
}
function pause(s) {
  const form = add(out, "form", "");
  const questions = s.kind === "clarify";
  add(form, "h2", questions ? "A few details first" : "Review the search plan");
  let read;
  if (questions) {
    const inputs = s.questions.map((q) => field(form, q));
    inputs.forEach((i) => (i.maxLength = 120));
    if (s.roles?.length) {
      const choices = document.createElement("div");
      choices.className = "examples";
      inputs[0].placeholder = "Choose below or type a different role";
      inputs[0].parentElement.after(choices);
      for (const title of s.roles) {
        const button = add(choices, "button", title);
        button.type = "button";
        button.onclick = () => {
          inputs[0].value = title;
          inputs[0].focus();
        };
      }
    }
    read = () => ({ action: "answer", answers: inputs.map((i) => i.value) });
  } else {
    const p = s.plan;
    const titles = field(form, "Titles, separated by commas", p.variants.join(", "));
    const place = field(form, "Location · " + p.country.toUpperCase(), p.location);
    const days = field(form, "Look back (days)", p.days, "number");
    days.min = 1;
    days.max = 90;
    const target = field(form, "Target postings", p.target, "number");
    target.min = 1;
    target.max = 250;
    const expand = field(form, "Allow a wider date range if needed ", "", "checkbox");
    expand.required = false;
    expand.checked = p.expand_dates;
    read = () => ({
      action: "approve",
      plan: {
        ...p,
        variants: titles.value.split(",").map((t) => t.trim()),
        location: place.value,
        days: +days.value,
        target: +target.value,
        expand_dates: expand.checked,
      },
    });
  }
  const nav = add(form, "nav", "");
  nav.style.marginTop = "20px";
  add(nav, "button", questions ? "Continue →" : "Approve and search →", "primary");
  if (!questions) {
    const cancel = add(nav, "button", "Cancel run");
    cancel.type = "button";
    cancel.onclick = () => submit(path + "/resume", { id: s.id, action: "cancel" });
  }
  form.onsubmit = (e) => {
    e.preventDefault();
    submit(path + "/resume", { id: s.id, ...read() });
  };
}
function report(b, retryId, markdown, identity) {
  const n = b.run_notes,
    r = b.recommendations;
  const plan = n.plans.at(-1);
  $("query").value = n.request;
  const title = add(out, "h2", identity.role, "report-title");
  add(title, "span", " · " + identity.location, "market");
  if (retryId) {
    const box = add(out, "div", "", "range");
    add(box, "button", "View retried report", "primary").onclick = () => {
      if (location.pathname === "/history") return location.assign("/history?report=" + retryId);
      sessionStorage.setItem("previousRun", path);
      path = "/runs/" + retryId;
      sessionStorage.setItem("run", path);
      poll();
    };
    add(box, "span", "This is the original report. A newer search is available.");
  } else if (n.relevant < plan.target && n.retries < 2) {
    const box = add(out, "div", "", "range");
    const retry = add(box, "button", "Retry search", "primary");
    const remaining = 2 - n.retries;
    add(
      box,
      "span",
      n.relevant +
        " of " +
        plan.target +
        " matches · " +
        remaining +
        (remaining === 1 ? " retry" : " retries") +
        " left",
    );
    add(
      box,
      "small",
      "Keep these matches and continue the interrupted search. " +
        (plan.expand_dates ? "The search may widen to 90 days." : "The date range stays fixed."),
    );
    retry.onclick = async () => {
      retry.disabled = true;
      try {
        await submit(path + "/retry", {});
      } finally {
        retry.disabled = false;
      }
    };
  }
  const current = n.plans.at(-1).days;
  const range = add(out, "form", "", "range");
  const days = field(range, "Look back (days)", current, "number");
  days.min = 1;
  days.max = 90;
  days.step = 1;
  const rerun = add(range, "button", "Update results", "primary");
  add(
    range,
    "small",
    "Showing the last " +
      current +
      (current === 1 ? " day" : " days") +
      ". Choose 1–90 days to start a fresh search with a fixed date range.",
  );
  range.onsubmit = async (e) => {
    e.preventDefault();
    if (rerun.disabled) return;
    rerun.disabled = true;
    try {
      await submit(path + "/rerun", { days: days.valueAsNumber });
    } finally {
      rerun.disabled = false;
    }
  };
  renderBrief(b);
  const links = add(out, "nav", "");
  add(links, "button", "Download Markdown").onclick = () =>
    saveBrief(identity.filename + ".md", "text/markdown", markdown);
  add(links, "button", "Download JSON").onclick = () =>
    saveBrief(identity.filename + ".json", "application/json", JSON.stringify(b, null, 2));
  add(links, "button", "New search", "primary").onclick = reset;
  previous();
  if (r) skillList(out, b);
}
// A new search or Home invalidates responses from earlier polls.
async function poll() {
  const current = ++generation,
    url = path;
  $("entry").hidden = true;
  out.replaceChildren();
  add(out, "h2", "Research in progress…");
  try {
    let s = await api(url);
    while (s.status === "running") {
      if (current !== generation) return;
      await new Promise((resolve) => setTimeout(resolve, 950));
      if (current !== generation) return;
      s = await api(url);
    }
    if (current !== generation) return;
    out.replaceChildren();
    if (s.status === "awaiting_input") pause(s);
    else if (s.result) report(s.result, s.retry_run_id, s.markdown, s.identity);
    else {
      add(out, "p", s.message || "Search cancelled. No postings fetched.");
      again();
      previous();
    }
  } catch (e) {
    if (current !== generation) return;
    out.replaceChildren();
    add(out, "p", e.message);
    again();
    previous();
  }
}
document.querySelectorAll(".examples button").forEach(
  (b) =>
    (b.onclick = () => {
      $("query").value = b.textContent;
    }),
);
$("start").onsubmit = (e) => {
  e.preventDefault();
  submit("/runs", { text: $("query").value, review: $("review").checked });
};
$("pref").onchange = () => ($("saved").textContent = "");
$("save").onclick = async () => {
  $("saved").textContent = "";
  try {
    await api("/preferences", { currency: $("pref").value || null }, "PUT");
    $("saved").textContent = "Saved";
  } catch (e) {
    $("saved").textContent = e.message;
  }
};
api("/healthz").then(
  (h) =>
    ($("mode").textContent = h.demo ? "Offline demo · Synthetic data" : "Live search · Adzuna"),
);
api("/preferences")
  .then((p) => ($("pref").value = p.currency || ""))
  .catch((e) => ($("notice").textContent = e.message));
if (location.pathname === "/history") {
  $("history-tab").setAttribute("aria-current", "page");
  document.title = "Report history · Talent Market Scout";
  const run = new URLSearchParams(location.search).get("report");
  if (/^[a-f0-9]{32}$/.test(run || "")) {
    $("back-history").hidden = false;
    path = "/runs/" + run;
    poll();
  } else {
    showHistory(api);
  }
} else {
  $("research").setAttribute("aria-current", "page");
  path = sessionStorage.getItem("run");
  if (path) poll();
  else $("entry").hidden = false;
}
