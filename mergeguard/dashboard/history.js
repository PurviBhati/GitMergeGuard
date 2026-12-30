const list = document.querySelector("#history-list");
const empty = document.querySelector("#history-empty");
const error = document.querySelector("#history-error");

function addText(parent, tag, className, value) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  element.textContent = value;
  parent.appendChild(element);
  return element;
}

function renderEntry(entry) {
  const card = document.createElement("article");
  card.className = "history-entry";

  const heading = document.createElement("div");
  heading.className = "history-heading";
  const title = document.createElement("div");
  title.className = "history-repository";
  title.title = entry.repository;
  title.textContent = entry.repository;
  heading.appendChild(title);
  addText(heading, "span", "history-total", `${entry.summary.total} findings`);
  card.appendChild(heading);

  addText(card, "p", "history-branches", `${entry.comparison.base_branch}  →  ${entry.comparison.target_branch}`);
  addText(card, "p", "history-date", new Date(entry.generated_at).toLocaleString());

  const counts = document.createElement("div");
  counts.className = "history-counts";
  addText(counts, "span", "", `${entry.summary.confirmed_errors} confirmed`);
  addText(counts, "span", "", `${entry.summary.potential_risks} potential risks`);
  for (const severity of ["critical", "high"]) {
    const count = entry.summary.by_severity[severity] || 0;
    addText(counts, "span", `history-severity ${severity}`, `${count} ${severity}`);
  }
  card.appendChild(counts);

  const findingBlock = document.createElement("div");
  findingBlock.className = "history-findings";
  addText(findingBlock, "strong", "", `Saved findings (${(entry.findings || []).length})`);
  if (entry.findings?.length) {
    const items = document.createElement("ul");
    for (const finding of entry.findings) {
      const item = document.createElement("li");
      const severity = addText(item, "span", `history-finding-severity ${finding.severity}`, finding.severity.toUpperCase());
      severity.setAttribute("aria-label", `Severity ${finding.severity}`);
      addText(item, "strong", "history-finding-title", `${finding.rule_id}: ${finding.title}`);
      addText(item, "span", "history-finding-location", `${finding.affected.file}:${finding.affected.line}`);
      addText(item, "p", "", finding.explanation);
      items.appendChild(item);
    }
    findingBlock.appendChild(items);
  } else {
    addText(findingBlock, "p", "", "No findings in this analysis.");
  }
  card.appendChild(findingBlock);

  const warningBlock = document.createElement("div");
  warningBlock.className = "history-warnings";
  const warnings = entry.warnings || [];
  addText(warningBlock, "strong", "", `Analysis warnings (${warnings.length})`);
  if (warnings.length) {
    const items = document.createElement("ul");
    for (const warning of warnings) addText(items, "li", "", warning);
    warningBlock.appendChild(items);
  } else {
    addText(warningBlock, "p", "", "No analysis warnings.");
  }
  card.appendChild(warningBlock);
  return card;
}

async function loadHistory() {
  try {
    const response = await fetch("/api/history");
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Could not load history.");
    list.replaceChildren(...data.items.map(renderEntry));
    empty.hidden = data.items.length > 0;
  } catch (problem) {
    error.textContent = problem.message || "Could not load history.";
    error.hidden = false;
  }
}

loadHistory();
