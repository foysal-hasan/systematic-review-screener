import { $, action, api as call, busy, el, say, showUser } from "/static/common.js";

const api = (path, ...rest) => call("/systematic-review-screener" + path, ...rest);
const POLL_MS = 1500, PAGE = 50;
const TABS = { screen: "Abstracts", conflicts: "Conflicts", fulltext: "Full texts", progress: "Progress", records: "Records" };
const STAGES = { abstract: "Abstract", fulltext: "Full text" };
let review = null, timer = 0, lastVote = null;

const view = $("view");
const p = (textContent, className = "") => el("p", { textContent, className });
const h = (level, textContent) => el(`h${level}`, { textContent });
const cell = (textContent) => el("td", { textContent: String(textContent) });
const paint = (...parts) => view.replaceChildren(...parts.filter(Boolean));
const base = () => `/reviews/${review.id}`;
const percent = (v) => (v === null ? "n/a" : `${Math.round(v * 100)}%`);
const atLeast = (v) => (v === null ? "n/a" : `${Math.floor(v * 100 + 1e-9)}%`); // A bound is never rounded up.
const citation = (r) => p([r.authors, r.year, r.doi, r.source].filter(Boolean).join(". "), "soft");
const sheet = (r, ...rest) => el("article", { className: "sheet" }, h(2, r.title), citation(r), p(r.abstract || "No abstract in this record.", "abstract"), ...rest.filter(Boolean));
const table = (heads, rows) => el("div", { className: "scroll" }, el("table", {}, el("thead", {}, el("tr", {}, ...heads.map((t) => el("th", { scope: "col", textContent: t })))), el("tbody", {}, ...rows)));
const reasonBox = () => el("input", { maxLength: 200, ariaLabel: "Reason for exclusion", placeholder: "Reason, if you exclude", autocomplete: "off" });
const describe = (s) => `${s.decision === "include" ? "Included" : "Excluded"}${s.reason ? ` (${s.reason})` : ""}, ${s.decided_by ? `decided by ${s.decided_by}` : "both votes agreed"}. Votes: ${s.votes.map((v) => `${v.reviewer}: ${v.decision}${v.reason ? ` (${v.reason})` : ""}`).join("; ")}.`;

// A list that loads page by page.
async function pages(path, draw, empty) {
  const list = el("div"), more = action("Show more", (e) => busy(e.target, "Loading…", load));
  let last = "";
  async function load() {
    const page = await api(`${path}${path.includes("?") ? "&" : "?"}limit=${PAGE}${last}`);
    if (page.length) last = `&after=${page.at(-1).id}`;
    more.hidden = page.length < PAGE;
    list.append(...page.map(draw));
    if (!list.childElementCount) list.append(p(empty));
  }
  await load();
  return el("div", {}, list, el("div", { className: "row" }, more));
}
// Looks again while something runs in the background and the same page is open.
function later(work) {
  const at = location.hash;
  clearTimeout(timer);
  timer = setTimeout(async () => { if (location.hash === at) try { await work(); } catch (e) { say(e.message, true); } }, POLL_MS);
}

async function home() {
  const form = el("form", { className: "stack" }), older = action("Show older", (e) => busy(e.target, "Loading…", load)), list = el("ul", { className: "products" });
  let last = null;
  async function load() {
    const page = await api(`/reviews?limit=${PAGE}${last ? `&before=${last}` : ""}`);
    last = page.at(-1)?.id ?? last; older.hidden = page.length < PAGE;
    list.append(...page.map((r) => el("li", {}, el("a", { href: `#${r.id}/screen`, textContent: r.name }), el("span", { textContent: `${r.records.toLocaleString()} records. ${r.question}` }))));
    if (!list.childElementCount) list.append(el("li", { textContent: "No reviews yet. Create one below, or try the example." }));
  }
  await load();
  const field = (label, control) => el("label", {}, label, control);
  form.append(field("Name", el("input", { name: "name", required: true, maxLength: 1000 })), field("Review question", el("input", { name: "question", required: true, maxLength: 1000 })),
    field("Inclusion criteria, one per line", el("textarea", { name: "include", required: true, rows: 4 })), field("Exclusion criteria, one per line", el("textarea", { name: "exclude", rows: 3 })),
    el("div", { className: "row" }, el("button", { className: "main", textContent: "Create review" }), action("Try an example", (e) => busy(e.target, "Loading…", async () => { location.hash = `${(await api("/reviews/example", "POST")).id}/records`; }))));
  const lines = (name) => form.elements[name].value.split("\n").map((t) => t.trim()).filter(Boolean);
  form.onsubmit = (e) => { e.preventDefault(); busy(e.submitter, "Creating…", async () => {
    const saved = await api("/reviews", "POST", { name: form.elements.name.value, question: form.elements.question.value, include: lines("include"), exclude: lines("exclude") });
    location.hash = `${saved.id}/records`;
  }); };
  paint(h(1, "Reviews"), p("Two people read each abstract without seeing each other's votes. The likely relevant records come first. Nothing is included or excluded without people."), list, el("div", { className: "row" }, older), el("section", { className: "block" }, h(2, "New review"), form));
}

function criteria() {
  const list = (kind, title) => el("div", {}, h(3, title), el("ul", {}, ...review.criteria.filter((c) => c.kind === kind).map((c) => el("li", { textContent: c.text }))));
  return el("div", { className: "criteria" }, list("include", "Include if"), list("exclude", "Exclude if"));
}
// `again` is a record that you voted on already and want to change.
async function screen(again = null) {
  const next = await api(`${base()}/next`), r = again ?? next.record;
  const before = !again && lastVote?.review === review.id && el("p", { className: "soft" }, `Your last vote: ${lastVote.label.toLowerCase()} for “${lastVote.title}”. `, action("Change it", (e) => busy(e.target, "Loading…", async () => {
    const found = await api(`${base()}/records/${lastVote.id}`);
    if (!found.settled.abstract) return screen(found);
    lastVote = null; await screen();
    return `This record is decided, so votes are closed. ${describe(found.settled.abstract)}`;
  }), "link"));
  if (!r) {
    if (!review.records) return paint(h(1, "Screen abstracts"), p("This review has no records yet."), el("a", { href: `#${review.id}/records`, textContent: "Import records" }));
    return paint(h(1, "Screen abstracts"), p("Nothing left for you to screen. Records you voted on wait for a second vote, or for a third person if the two votes differ."), before, el("a", { href: `#${review.id}/progress`, textContent: "See the progress" }));
  }
  const vote = (decision, label, key, className) => {
    const button = action(label, (e) => busy(e.currentTarget, "Saving…", async () => {
      for (const b of view.querySelectorAll("button")) b.disabled = true; // A quick second key must not change this vote.
      let problem = null;
      try {
        await api(`${base()}/records/${r.id}/vote`, "POST", { stage: "abstract", decision });
        lastVote = { review: review.id, id: r.id, title: r.title, label };
      } catch (error) { problem = error; }
      try { await screen(); } finally { for (const b of view.querySelectorAll("button")) b.disabled = false; }
      view.focus({ preventScroll: true }); scrollTo(0, 0);
      if (problem) throw problem; // Two others may have voted meanwhile. The next record is on the screen.
      return `Saved: ${label.toLowerCase()}.`;
    }), className);
    button.dataset.key = key; button.append(el("kbd", { textContent: key.toUpperCase() }));
    return button;
  };
  paint(before, again ? p("You are changing your vote on this record.", "note") : p(`${next.remaining.toLocaleString()} left for you. ${next.is_check ? "A recall check is running: its random records come first. Then: " : "Order: "}${next.order}${next.is_ordering ? " (a better order is being made)" : ""}.`, "soft"),
    sheet(r, el("div", { className: "row" }, vote("include", "Include", "i", "yes"), vote("maybe", "Maybe", "m", ""), vote("exclude", "Exclude", "e", "no"))), criteria());
}
document.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey || e.repeat || e.target.matches("input, textarea, select")) return;
  document.querySelector(`button[data-key="${CSS.escape(e.key.toLowerCase())}"]:not(:disabled)`)?.click();
});

function opinionPart(r) {
  const o = r.opinion;
  if (r.stage !== "abstract") return null;
  if (o?.status === "working") return p("The AI is reading the abstract…", "note");
  if (o?.status === "ready") return el("div", {}, h(3, `The AI's checked answers suggest: ${o.opinion.suggestion}`), p("Advice only. You decide.", "soft"),
    table(["Criterion", "Met?", "Words in the record"], o.opinion.criteria.map((c) => el("tr", {}, cell(`${c.kind === "include" ? "Include if" : "Exclude if"}: ${c.text}`), cell(c.answer), el("td", {}, c.quote ? `“${c.quote}”` : "", c.problem && el("span", { className: "problem", textContent: c.problem }))))));
  return el("div", {}, o?.error && p(`No AI opinion: ${o.error}`, "note"), action("Ask the AI for an opinion", (e) => busy(e.target, "Asking…", async () => { await api(`${base()}/records/${r.id}/opinion`, "POST"); await conflicts(); }), ""));
}
const reasons = new Map(); // what you typed, by record
async function conflicts() {
  const waiting = new Set();
  const list = await pages(`${base()}/conflicts`, (r) => {
    if (r.opinion?.status === "working") waiting.add(r.id);
    const reason = reasonBox();
    reason.value = reasons.get(r.id) ?? ""; reason.oninput = () => reasons.set(r.id, reason.value);
    const decide = (decision) => (e) => busy(e.target, "Saving…", async () => { await api(`${base()}/records/${r.id}/decision`, "POST", { stage: r.stage, decision, reason: reason.value }); await conflicts(); return "Decided."; });
    return sheet(r, p(`${STAGES[r.stage]}: two reviewers disagree.`), opinionPart(r), el("div", { className: "row reasons" }, reason, action("Include", decide("include"), "yes"), action("Exclude", decide("exclude"), "no")));
  }, "No conflicts for you to decide.");
  paint(h(1, "Conflicts"), p("Here you decide records on which two other people disagree. You see their votes after your decision. A conflict about a record you voted on goes to somebody else, so a team needs three people to settle all of them.", "soft"), p("Asking for an opinion sends the title and abstract to Anthropic.", "soft"), list);
  // Draws again only when an opinion has arrived, so that a reason you are typing stays.
  const look = async () => {
    const now = await api(`${base()}/conflicts?limit=100`);
    if (now.some((r) => waiting.has(r.id) && r.opinion?.status !== "working")) await conflicts(); else later(look);
  };
  if (waiting.size) later(look);
}

async function fulltext() {
  const list = await pages(`${base()}/fulltexts`, (r) => {
    const url = `${base()}/records/${r.id}`, reason = reasonBox(), settled = r.settled.fulltext, mine = r.my_votes.fulltext;
    const save = (path, method, body) => (e) => busy(e.target, "Saving…", async () => { await api(url + path, method, body()); await fulltext(); return "Saved."; });
    const vote = (decision) => save("/vote", "POST", () => ({ stage: "fulltext", decision, reason: reason.value }));
    const found = (retrieved) => save("/retrieved", "PUT", () => ({ retrieved }));
    const state = settled ? describe(settled) : r.retrieved === false ? "Not retrieved." : mine ? `You voted: ${mine.decision}${mine.reason ? ` (${mine.reason})` : ""}. You can change it until the record is decided.` : "You have not voted yet.";
    const buttons = settled ? null : r.retrieved === false ? el("div", { className: "row" }, action("The full text was found", found(null)))
      : el("div", { className: "row reasons" }, reason, action("Include", vote("include"), "yes"), action("Exclude", vote("exclude"), "no"), action("Could not retrieve", found(false)));
    return el("article", { className: "sheet" }, h(2, r.title), citation(r), p(state), buttons);
  }, "No record has passed abstract screening yet.");
  paint(h(1, "Full texts"), p("Read each paper outside this app, then vote. Excluding needs a reason, because PRISMA reports it.", "soft"), list);
}

async function progress() {
  const g = await api(`${base()}/progress`), c = g.prisma, unique = c.identified - c.duplicates, k = g.check, e = k?.estimate;
  const box = (className, n, label, list = {}) => el("div", { className }, el("b", { textContent: n.toLocaleString() }), label, Object.keys(list).length > 0 && el("ul", {}, ...Object.entries(list).map(([name, count]) => el("li", { textContent: `${name}: ${count}` }))));
  const size = el("input", { type: "number", min: 1, max: 20000, value: g.suggested_check || Math.min(100, c.not_yet_screened) || 1, required: true });
  const form = el("form", { className: "row" }, el("label", {}, "Random records to screen ", size), el("button", { textContent: "Start recall check" }));
  form.onsubmit = (event) => { event.preventDefault(); busy(event.submitter, "Drawing a random sample…", async () => { await api(`${base()}/check`, "POST", { size: Number(size.value) }); await progress(); return "The sample is now at the front of every queue."; }); };
  paint(h(1, "Progress and PRISMA"),
    el("label", {}, `${c.screened.toLocaleString()} of ${unique.toLocaleString()} unique records have a final abstract decision`, el("progress", { max: unique || 1, value: c.screened })),
    p("Only decided records are counted. A number that moved with a single vote would give that vote away.", "soft"),
    g.conflicts_for_me > 0 && el("p", {}, el("a", { href: `#${review.id}/conflicts`, textContent: `${g.conflicts_for_me} conflict(s) wait for your decision.` })),
    el("section", { className: "block" }, h(2, "PRISMA 2020 flow"), el("div", { className: "flow" },
      box("main", c.identified, "Records identified", c.by_source), box("side", c.duplicates, "Duplicates removed before screening"),
      box("main", c.screened, `Records screened. ${c.not_yet_screened.toLocaleString()} not decided yet`), box("side", c.excluded_abstract, "Records excluded"),
      box("main", c.sought, "Reports sought for retrieval"), box("side", c.not_retrieved, "Reports not retrieved"),
      box("main", c.assessed, `Reports assessed. ${c.awaiting_assessment} not decided yet`), box("side", c.excluded_fulltext, "Reports excluded", c.exclusion_reasons), box("main", c.included, "Studies included"))),
    el("section", { className: "block" }, h(2, "Reviewer agreement"), table(["Stage", "Double reviewed", "Agreement", "Kappa"], Object.entries(g.stages).map(([name, s]) => el("tr", {}, cell(STAGES[name]), cell(s.double_reviewed), cell(percent(s.agreement)), cell(s.kappa === null ? "n/a" : s.kappa.toFixed(2)))))),
    el("section", { className: "block" }, h(2, "Can you stop early?"), p("Stopping before every record is read risks missing studies. Screen a random sample of what is left to estimate how many you have found. Plan your checks in the protocol: repeating one until it looks good makes the figure too optimistic."),
      k && !k.estimate && p(`Check in progress: ${k.done} of ${k.sample} sampled records are decided. They come first in every queue.`, "note"),
      e && el("div", { className: "passage" }, p(`Last check, ${new Date(k.created_at).toLocaleString()}: ${e.sample_relevant} relevant in ${e.sample} random records out of ${e.population} undecided.`),
        p(e.recall_low === null ? "No relevant records found yet, so recall cannot be estimated." : `Estimated recall is ${percent(e.recall)}. With 95% confidence it is at least ${atLeast(e.recall_low)}, with at most ${e.missed_high} relevant records missed.`)),
      (!k || k.estimate) && c.not_yet_screened > 0 && el("div", {}, g.suggested_check && p(`If nothing relevant turns up, ${g.suggested_check} records would show at least 95% recall.`, "soft"), form)),
    el("div", { className: "row" }, el("a", { href: `/api/v1/systematic-review-screener${base()}/export.csv`, textContent: "Download all records and decisions (CSV)" })));
}

async function records() {
  const files = el("div"), found = el("div"), form = el("form", { className: "stack" });
  async function showImports() {
    const list = await api(`${base()}/imports`);
    files.replaceChildren(list.length ? table(["File", "Database", "Records", "Duplicates", "Notes"], list.map((i) => el("tr", {}, cell(i.filename), cell(i.source), cell(i.status === "ready" ? i.records : i.status === "failed" ? "Failed" : "Reading…"), cell(i.status === "ready" ? i.duplicates : ""),
      cell([i.error, i.skipped && `${i.skipped} without a title left out`, i.shortened && `${i.shortened} with a very long field cut`].filter(Boolean).join(". "))))) : p("No files yet."));
    return list.some((i) => i.status === "working");
  }
  async function follow() { if (await showImports()) later(follow); else { review = await api(base()); await refresh(); } }
  form.append(el("label", {}, "Database, for example the site you searched", el("input", { name: "source", required: true, maxLength: 1000 })), el("label", { className: "file" }, "File (.ris, .nbib or .csv, up to 5 MB) ", el("input", { name: "file", type: "file", accept: ".ris,.nbib,.csv,.txt", required: true })), el("div", { className: "row" }, el("button", { className: "main", textContent: "Import" })));
  form.onsubmit = (e) => { e.preventDefault(); busy(e.submitter, "Uploading…", async () => { await api(`${base()}/imports`, "POST", new FormData(form)); form.reset(); await follow(); }); };
  const query = el("input", { type: "search", required: true, maxLength: 500, ariaLabel: "Search records" }), search = el("form", {}, query, el("div", { className: "row" }, el("button", { textContent: "Search" })));
  async function find(q, again) {
    const r = await api(`${base()}/search?${new URLSearchParams({ q })}`);
    if (q !== query.value) return;
    const notes = [r.meaning === "pending" && "Found by words so far. Looking for similar meaning…", r.not_indexed > 0 && `${r.not_indexed} records can be found by words only, for now.`].filter(Boolean).join(" ");
    found.replaceChildren(...[notes && p(notes, "note"), ...r.hits.map((x) => sheet(x.record, p([x.matches_words && "Shares words", x.similarity !== null && `Similar meaning (${x.similarity.toFixed(2)})`].filter(Boolean).join(", "), "soft"))), !r.hits.length && p("No matches.")].filter(Boolean));
    if (r.meaning === "pending" && again > 0) later(() => find(q, again - 1));
  }
  search.onsubmit = (e) => { e.preventDefault(); busy(e.submitter, "Searching…", () => find(query.value, 10)); };
  const working = await showImports();
  const summary = p(""), duplicates = el("div");
  const refresh = async () => { summary.textContent = `${review.name}: ${review.records.toLocaleString()} records.`; duplicates.replaceChildren(await listDuplicates()); };
  const listDuplicates = () => pages(`${base()}/records?show=duplicates`, (r) => el("div", { className: "sheet" }, el("strong", { textContent: r.title }), p(`${r.source}, ${r.year || "no year"}. Repeats: ${r.original_title}`, "soft"),
    action("Not a duplicate", (e) => busy(e.target, "Saving…", async () => { await api(`${base()}/records/${r.id}/duplicate`, "DELETE"); await records(); return "The record will be screened."; }))), "None.");
  await refresh();
  paint(h(1, "Records"), summary, files, el("section", { className: "block" }, h(2, "Import"), form), el("section", { className: "block" }, h(2, "Search by words or meaning"), search, found),
    el("section", { className: "block" }, h(2, "Duplicates removed"), duplicates),
    el("section", { className: "block" }, h(2, "Delete"), action("Delete this review", (e) => { if (confirm(`Delete “${review.name}” with all records and votes? This cannot be undone.`)) busy(e.target, "Deleting…", async () => { await api(base(), "DELETE"); location.hash = ""; }); }, "no")));
  if (working) later(follow);
}

async function route() {
  const [id, name] = location.hash.slice(1).split("/"), tab = TABS[name] ? name : "screen";
  clearTimeout(timer); say("Loading…");
  try {
    $("tabs").replaceChildren(...(id ? Object.entries(TABS).map(([key, textContent]) => { const a = el("a", { href: `#${id}/${key}`, textContent }); if (key === tab) a.setAttribute("aria-current", "page"); return a; }) : []));
    if (id) { review = await api(`/reviews/${encodeURIComponent(id)}`); await ({ screen, conflicts, fulltext, progress, records })[tab](); } else await home();
    say("");
  } catch (e) { say(e.message, true); paint(p("This page could not be loaded."), el("a", { href: "#", textContent: "All reviews" })); }
}
addEventListener("hashchange", route);
showUser().then(route, (e) => say(e.message, true));
