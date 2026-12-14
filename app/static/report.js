// Render only the supplied evidence. Network and session state belong to app.js.
import { out, add } from "./dom.js";
function chapter(parent, num, title) {
  const heading = add(parent, "h3", "", "chapter");
  add(heading, "span", String(num).padStart(2, "0"));
  add(heading, "div", title);
}
function badge(parent, label) {
  const colors = {
    High: "good",
    Medium: "mixed",
    Low: "thin",
    Favourable: "good",
    Competitive: "mixed",
    "Hard to fill": "hard",
  };
  return add(parent, "span", label, "tag " + colors[label]);
}
function runNotes(n, number) {
  const panel = add(out, "div", "", "notes");
  chapter(panel, number, "Run notes");
  add(
    panel,
    "p",
    n.analysed +
      " postings analysed · Target " +
      n.plans.at(-1).target +
      " · " +
      n.retries +
      " of 2 search retries used",
  );
  if (n.stop_reason) add(panel, "p", n.stop_reason);
  add(panel, "h4", "Original request");
  add(panel, "p", n.request);
  if (n.plan_review) add(panel, "p", "Plan review — " + n.plan_review);
  add(panel, "h4", "Questions and answers");
  if (!n.exchanges.length) add(panel, "p", "No clarification needed.");
  for (const turn of n.exchanges) {
    turn.questions.forEach((q, i) => {
      add(panel, "div", q);
      add(panel, "p", "Answer — " + turn.answers[i]);
    });
  }
  if (n.rounds?.length) {
    add(panel, "h4", "Search history");
    for (const step of n.rounds) {
      const row = add(panel, "div", "", "line");
      add(
        row,
        "span",
        (step.attempt ? "Retry " + step.attempt : "Initial search") + " · " + step.days + " days",
      );
      add(
        row,
        "small",
        step.fetched + " fetched · " + step.added + " new matches · " + step.total + " total",
        "chip",
      );
      add(panel, "p", step.queries.join(", ") + (step.failed ? " · Provider error" : ""));
    }
  }
  for (const [label, items] of [
    ["Assumptions", n.assumptions],
    ["Limitations", n.warnings],
  ]) {
    if (!items.length) continue;
    add(panel, "h4", label);
    const list = add(panel, "ul", "");
    for (const item of items) add(list, "li", item);
  }
}
function saveBrief(filename, type, text) {
  const url = URL.createObjectURL(new Blob([text], { type: type + ";charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}
function skillRow(parent, name, count, confidence, rows) {
  const item = add(parent, "details", "", "skill");
  const heading = add(item, "summary", "");
  add(heading, "span", name);
  add(heading, "small", count);
  if (confidence) badge(heading, confidence);
  const list = add(item, "ul", "");
  for (const { id, ad, quote, kind } of rows) {
    const li = add(
      list,
      "li",
      [ad.employer || "Unknown employer", ad.title, ad.location].filter(Boolean).join(" · "),
    );
    add(
      li,
      "small",
      [kind, quote ? "“" + quote + "”" : "", "ID " + id].filter(Boolean).join(" · "),
    );
  }
}
function skillList(parent, b) {
  const groups = new Map();
  for (const [id, ad] of Object.entries(b.evidence || {})) {
    for (const [name, quote] of Object.entries(ad.skill_mentions || {})) {
      if (!groups.has(name)) groups.set(name, []);
      groups
        .get(name)
        .push({ id, ad, quote, requested: Object.hasOwn(ad.requested_skills || {}, name) });
    }
  }
  if (!groups.size) return;
  const panel = add(parent, "details", "", "skills-list");
  add(panel, "summary", "Appendix · All " + groups.size + " distinct skills and supporting ads");
  add(
    panel,
    "p",
    "Expand a skill to see the wording in each ad. Each posting counts once per skill. Confidence here refers to mentions.",
  );
  const rank = new Map((b.requested_skills || []).map((s, i) => [s.name, i]));
  for (const [name, rows] of [...groups].sort(
    (a, b) =>
      (rank.get(a[0]) ?? Infinity) - (rank.get(b[0]) ?? Infinity) ||
      b[1].length - a[1].length ||
      a[0].localeCompare(b[0]),
  )) {
    const count = b.requested_skills
      ? rows.filter((r) => r.requested).length + " requested · "
      : "";
    const insight = b.insights.find(
      (i) => i.category === "Skills" && i.finding.startsWith(name + " mentioned in "),
    );
    skillRow(
      panel,
      name,
      count + rows.length + (rows.length === 1 ? " mention" : " mentions"),
      insight?.confidence,
      rows.map(({ id, ad, quote, requested }) => ({
        id,
        ad,
        quote: requested ? ad.requested_skills[name] : quote,
        kind: b.requested_skills ? (requested ? "Requested" : "Mention only") : "",
      })),
    );
  }
}

export function renderBrief(b) {
  const n = b.run_notes,
    r = b.recommendations;
  chapter(out, 1, "Summary");
  add(out, "p", b.summary);
  if (n.date_coverage) add(out, "p", n.date_coverage, "muted");
  if (n.stop_reason) add(out, "small", n.retries + " of 2 retries used · " + n.stop_reason, "chip");
  if (r) {
    chapter(out, 2, "Insights");
    const legend = add(out, "div", "", "legend");
    for (const [level, hint] of [
      ["High", "Strong evidence"],
      ["Medium", "Partial evidence"],
      ["Low", "Directional only"],
    ]) {
      badge(legend, level);
      add(legend, "span", hint);
    }
    let group = "",
      skillRows = 0;
    for (const i of b.insights) {
      if (i.category === "Skills" && (b.requested_skills || ++skillRows > 5)) continue;
      const name = i.category || "Findings";
      if (group !== name) {
        group = name;
        add(out, "h4", name);
        if (name === "Compensation" && b.compensation) {
          const d = b.compensation;
          add(
            out,
            "small",
            "Annualized pay in " +
              n.currency +
              " · " +
              d.count +
              " ads · Based on the midpoint of each pay range",
          );
          const stats = add(out, "div", "", "stats");
          for (const [label, value] of [
            ["25th percentile", d.p25],
            ["Median · 50th percentile", d.median],
            ["75th percentile", d.p75],
          ]) {
            const box = add(stats, "div", "");
            add(box, "small", label);
            add(
              box,
              "strong",
              n.currency + " " + value.toLocaleString("en-US", { maximumFractionDigits: 2 }),
            );
          }
          add(
            out,
            "p",
            "The 25th to 75th percentiles describe the middle half of the pay figures. The median is the midpoint of the sorted figures.",
          );
          if (d.caveat) add(out, "p", d.caveat, "caution");
        }
      }
      const row = add(out, "div", "", "line");
      add(row, "span", i.finding);
      const counts = add(row, "div", "", "evidence");
      add(counts, "small", i.support + " of " + i.denominator + " ads");
      badge(counts, i.confidence);
    }
    if (b.requested_skills) {
      add(out, "h4", "Most-requested skills");
      add(
        out,
        "p",
        "Each ad counts once per skill. Select a row or confidence badge to see which ads requested it.",
        "muted",
      );
      for (const skill of b.requested_skills.slice(0, 5)) {
        skillRow(
          out,
          skill.name,
          skill.support + " of " + n.analysed + " ads",
          skill.confidence,
          skill.ids.map((id) => ({
            id,
            ad: b.evidence[id],
            quote: b.evidence[id].requested_skills?.[skill.name],
            kind: "Requested",
          })),
        );
      }
      if (!b.requested_skills.length)
        add(out, "p", "No skill requests verified in the available text.");
    }
    chapter(out, 3, "Recommendations");
    const recs = add(out, "dl", "", "recommendations");
    function recommendation(label, value) {
      const card = add(recs, "div", "");
      add(card, "dt", label);
      return add(card, "dd", value);
    }
    recommendation("Suggested job title", r.title);
    recommendation(
      "Annual salary band",
      r.annual_band
        ? n.currency +
            " " +
            r.annual_band
              .map((v) => v.toLocaleString("en-US", { maximumFractionDigits: 2 }))
              .join(" – ")
        : b.compensation?.caveat
          ? "Withheld because repeated ads dominate the pay sample."
          : "Insufficient evidence",
    );
    const tags = recommendation(
      b.requested_skills
        ? "Most-requested skills to highlight"
        : "Skills mentioned in this saved sample",
      r.skills.length ? "" : "Insufficient evidence for skill recommendations.",
    );
    for (const name of r.skills) add(tags, "span", name);
    if (n.skill_matches !== undefined) {
      add(
        out,
        "p",
        n.skill_matches +
          " of " +
          n.analysed +
          " searchable ads mention a recognized skill. Mentions include work activities and tools, which may be optional.",
      );
    }
    chapter(out, 4, "Hiring outlook");
    badge(out, b.hiring_outlook.label);
    add(out, "p", b.hiring_outlook.reason);
    if (b.hiring_outlook.explanation) {
      add(out, "h4", "Why this rating?");
      add(out, "p", b.hiring_outlook.explanation);
    }
  }
  runNotes(n, r ? 5 : 2);
}
export { skillList, saveBrief };
