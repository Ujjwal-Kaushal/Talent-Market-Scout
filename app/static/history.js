import { $, add } from "./dom.js";

const date = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

export async function showHistory(api) {
  $("archive").hidden = false;
  const list = $("reports"), filter = $("filter"), more = $("more");
  let reports;
  try {
    reports = await api("/api/history");
  } catch (error) {
    $("count").textContent = error.message;
    add(list, "button", "Try again").onclick = () => location.reload();
    return;
  }
  if (!reports.length) {
    filter.hidden = true;
    $("count").textContent = "Your completed reports will appear here.";
    add(list, "a", "Go to research →", "primary").href = "/";
    return;
  }

  let limit = 10;
  function render() {
    const query = filter.value.trim().toLowerCase();
    const matches = reports.filter(r => (r.role + " " + r.location).toLowerCase().includes(query));
    $("count").textContent = matches.length + (matches.length === 1 ? " report" : " reports") + " · Newest first";
    list.replaceChildren();
    if (!matches.length) add(list, "p", "No reports match your search. Try another role or location.");
    for (const r of matches.slice(0, limit)) {
      const row = add(list, "a", "", "saved-report");
      row.href = "/history?report=" + encodeURIComponent(r.run_id);
      const title = add(row, "div", "");
      add(title, "strong", r.role);
      add(title, "span", r.location);
      const meta = add(row, "div", "");
      add(meta, "time", date.format(new Date(r.retrieved))).dateTime = r.retrieved;
      add(meta, "small", r.analysed + (r.analysed === 1 ? " posting" : " postings") +
        " · " + r.days + (r.days === 1 ? " day" : " days") + (r.demo ? " · Demo" : ""));
      add(row, "span", "View report →");
    }
    more.hidden = matches.length <= limit;
  }
  filter.oninput = () => { limit = 10; render(); };
  more.onclick = () => { limit += 10; render(); };
  render();
}
