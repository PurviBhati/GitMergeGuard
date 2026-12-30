const form = document.querySelector("#analysis-form");
const button = document.querySelector("#analyze-button");
const errorBanner = document.querySelector("#error");
const emptyState = document.querySelector("#empty-state");
const reportSection = document.querySelector("#report");
const findingsContainer = document.querySelector("#findings");
const filter = document.querySelector("#severity-filter");
const findingsPagination = document.querySelector("#findings-pagination");
const resolvedFindingsPanel = document.querySelector("#resolved-findings");
const resolvedFindingsList = document.querySelector("#resolved-findings-list");
const downloadButton = document.querySelector("#download-report");
const copyReportButton = document.querySelector("#copy-report");
const activityLog = document.querySelector("#activity-log");
const runStatus = document.querySelector("#run-status");
const fetchBranchesButton = document.querySelector("#fetch-branches");
const branchFetchNote = document.querySelector("#branch-fetch-note");
const baseSelect = document.querySelector("#base");
const targetSelect = document.querySelector("#target");
const workingTreeToggle = document.querySelector("#include-working-tree");
const changeDiffs = document.querySelector("#change-diffs");
let currentReport = null;
let findingsPage = 1;
const FINDINGS_PER_PAGE = 5;
let branchesForRepository = null;
const SESSION_KEYS = {
  repository: "mergeguard.repository",
  base: "mergeguard.base",
  target: "mergeguard.target",
  workingTree: "mergeguard.workingTree",
  filter: "mergeguard.filter",
  report: "mergeguard.report",
  branches: "mergeguard.branches",
  branchesRepository: "mergeguard.branchesRepository",
};

if (new URLSearchParams(window.location.search).get("new") === "1") {
  try { Object.values(SESSION_KEYS).forEach(key => sessionStorage.removeItem(key)); } catch { /* Session storage can be disabled. */ }
  window.history.replaceState({}, "", "/");
}

function sessionGet(key) {
  try { return sessionStorage.getItem(key); } catch { return null; }
}

function sessionSet(key, value) {
  try { sessionStorage.setItem(key, value); } catch { /* Session storage can be disabled or full. */ }
}

function currentComparisonKey() {
  const value = select => select.value || select.dataset.preferred || "";
  return JSON.stringify([
    document.querySelector("#repository").value.trim(),
    value(baseSelect),
    value(targetSelect),
    workingTreeToggle.checked,
  ]);
}

function saveInputs() {
  sessionSet(SESSION_KEYS.repository, document.querySelector("#repository").value);
  sessionSet(SESSION_KEYS.base, baseSelect.value || baseSelect.dataset.preferred || "");
  sessionSet(SESSION_KEYS.target, targetSelect.value || targetSelect.dataset.preferred || "");
  sessionSet(SESSION_KEYS.workingTree, String(workingTreeToggle.checked));
  sessionSet(SESSION_KEYS.filter, filter.value);
  try {
    const saved = sessionGet(SESSION_KEYS.report);
    const report = saved ? JSON.parse(saved) : null;
    if (report && report.request_key !== currentComparisonKey()) {
      sessionSet(SESSION_KEYS.report, "");
      currentReport = null;
      reportSection.hidden = true;
      emptyState.hidden = false;
    }
  } catch {
    sessionSet(SESSION_KEYS.report, "");
  }
}

function setBranchChoices(branches, repositoryPath, preferredBase = "main", preferredTarget = "") {
  const values = [...new Set(branches)].sort((a, b) => a.localeCompare(b));
  baseSelect.replaceChildren();
  targetSelect.replaceChildren();
  const basePlaceholder = document.createElement("option");
  basePlaceholder.value = "";
  basePlaceholder.textContent = values.length ? "Choose base branch" : "Fetch branches first";
  basePlaceholder.disabled = true;
  baseSelect.appendChild(basePlaceholder);
  const targetPlaceholder = document.createElement("option");
  targetPlaceholder.value = "";
  targetPlaceholder.textContent = values.length ? "Choose target branch" : "Fetch branches first";
  targetPlaceholder.disabled = true;
  targetSelect.appendChild(targetPlaceholder);
  const groups = [
    { label: "origin branches", branches: values.filter(branch => branch.startsWith("origin/")) },
    { label: "local branches", branches: values.filter(branch => !branch.startsWith("origin/")) },
  ];
  for (const group of groups) {
    if (!group.branches.length) continue;
    const baseGroup = document.createElement("optgroup");
    baseGroup.label = group.label;
    const targetGroup = document.createElement("optgroup");
    targetGroup.label = group.label;
    for (const branch of group.branches) {
      const baseOption = document.createElement("option");
      baseOption.value = branch;
      baseOption.textContent = branch;
      baseGroup.appendChild(baseOption);
      const targetOption = document.createElement("option");
      targetOption.value = branch;
      targetOption.textContent = branch;
      targetGroup.appendChild(targetOption);
    }
    baseSelect.appendChild(baseGroup);
    targetSelect.appendChild(targetGroup);
  }

  const preferredRemoteBase = preferredBase && !preferredBase.startsWith("origin/")
    ? `origin/${preferredBase}` : preferredBase;
  baseSelect.value = values.includes(preferredRemoteBase) ? preferredRemoteBase
    : values.includes(preferredBase) ? preferredBase
      : values.includes("origin/main") ? "origin/main" : values[0] || "";
  const preferredRemoteTarget = preferredTarget && !preferredTarget.startsWith("origin/")
    ? `origin/${preferredTarget}` : preferredTarget;
  targetSelect.value = values.includes(preferredRemoteTarget) ? preferredRemoteTarget
    : values.includes(preferredTarget) ? preferredTarget : "";
  delete baseSelect.dataset.preferred;
  delete targetSelect.dataset.preferred;
  branchesForRepository = repositoryPath;
  sessionSet(SESSION_KEYS.branches, JSON.stringify(values));
  sessionSet(SESSION_KEYS.branchesRepository, repositoryPath);
}

function cacheReport(report) {
  const cached = {
    request_key: currentComparisonKey(),
    summary: report.summary,
    comparison: report.comparison,
    engine: report.engine,
    warnings: report.warnings || [],
    review: report.review,
    changed_files: report.changed_files.map(({ status, path, old_path, diff, review_status, review_reason }) =>
      ({ status, path, old_path, diff, review_status, review_reason })),
    findings: report.findings,
    report_markdown: report.report_markdown,
  };
  sessionSet(SESSION_KEYS.report, JSON.stringify(cached));
}

function restoreSession() {
  const repository = sessionGet(SESSION_KEYS.repository);
  if (repository !== null) document.querySelector("#repository").value = repository;
  const savedBranches = sessionGet(SESSION_KEYS.branches);
  if (sessionGet(SESSION_KEYS.branchesRepository) === document.querySelector("#repository").value && savedBranches) {
    try { setBranchChoices(JSON.parse(savedBranches), document.querySelector("#repository").value); } catch { /* Ignore stale session data. */ }
  }
  const savedBase = sessionGet(SESSION_KEYS.base);
  const savedTarget = sessionGet(SESSION_KEYS.target);
  const savedWorkingTree = sessionGet(SESSION_KEYS.workingTree);
  if (savedWorkingTree !== null) workingTreeToggle.checked = savedWorkingTree === "true";
  if (savedBase && [...baseSelect.options].some(option => option.value === savedBase)) baseSelect.value = savedBase;
  else if (savedBase) baseSelect.dataset.preferred = savedBase;
  if (savedTarget && [...targetSelect.options].some(option => option.value === savedTarget)) targetSelect.value = savedTarget;
  else if (savedTarget) targetSelect.dataset.preferred = savedTarget;
  const savedFilter = sessionGet(SESSION_KEYS.filter);
  if ([...filter.options].some(option => option.value === savedFilter)) filter.value = savedFilter;
  updateWorkingTreeAvailability();
  try {
    const savedReport = sessionGet(SESSION_KEYS.report);
    const report = savedReport ? JSON.parse(savedReport) : null;
    if (report?.summary && report?.findings && report?.changed_files
        && report.request_key === currentComparisonKey()) {
      renderReport(report);
      logEvent("Restored the last report from this browser tab session.", "success");
    } else if (report) {
      sessionSet(SESSION_KEYS.report, "");
      logEvent("Cleared a saved report because its repository or branch selection no longer matches.", "info");
    }
  } catch {
    sessionSet(SESSION_KEYS.report, "");
  }
}

function updateWorkingTreeAvailability() {
  const repository = document.querySelector("#repository").value.trim();
  const remote = /^(https?:\/\/|git@)/i.test(repository);
  workingTreeToggle.disabled = remote;
  if (remote) workingTreeToggle.checked = false;
}

function setRunStatus(title, detail) {
  text("#run-title", title);
  text("#run-detail", detail);
  runStatus.classList.toggle("complete", title === "Analysis complete");
  runStatus.hidden = false;
}

function logEvent(message, level = "info") {
  const empty = activityLog.querySelector(".log-empty");
  if (empty) empty.remove();
  const item = document.createElement("li");
  item.className = `log-${level}`;
  const time = document.createElement("time");
  time.className = "log-time";
  time.dateTime = new Date().toISOString();
  time.textContent = new Date().toLocaleTimeString();
  item.append(time, document.createTextNode(message));
  activityLog.appendChild(item);
  while (activityLog.children.length > 50) activityLog.firstElementChild.remove();
  text("#log-count", String(activityLog.children.length));
  activityLog.scrollTop = activityLog.scrollHeight;
}

async function checkHealth() {
  const status = document.querySelector("#status");
  try {
    const response = await fetch("/health");
    if (!response.ok) throw new Error();
    status.innerHTML = "<span></span> API ready";
    status.classList.remove("error");
    logEvent("API health check passed.", "success");
  } catch {
    status.innerHTML = "<span></span> API unavailable";
    status.classList.add("error");
    logEvent("API health check failed. Check that the MergeGuard server is running, then reload.", "error");
  }
}

function text(id, value) {
  document.querySelector(id).textContent = value;
}

function setError(message) {
  errorBanner.textContent = message;
  errorBanner.hidden = !message;
}

async function copyText(value, button, successLabel) {
  const original = button.textContent;
  try {
    await navigator.clipboard.writeText(value);
    button.textContent = successLabel;
  } catch {
    setError("Clipboard access is unavailable. Select the text and copy it manually.");
    return;
  }
  window.setTimeout(() => { button.textContent = original; }, 1800);
}

function findingText(finding) {
  return [
    `[${finding.severity.toUpperCase()}] ${finding.rule_id}: ${finding.title}`,
    `Type: ${finding.kind === "confirmed_error" ? "Confirmed error" : "Potential risk"}`,
    `Breaking point: ${finding.affected.file}:${finding.affected.line}`,
    `Triggered by: ${finding.changed.file}:${finding.changed.line}`,
    `Confidence: ${finding.confidence}`,
    `What is wrong: ${finding.explanation}`,
    finding.evidence?.affected_code ? `Affected code: ${finding.evidence.affected_code}` : "",
    finding.suggested_fix ? `Suggested fix: ${finding.suggested_fix}` : "",
  ].filter(Boolean).join("\n");
}

function renderFindings() {
  const severity = filter.value;
  const findings = currentReport.findings.filter(
    finding => severity === "all" || finding.severity === severity
  );

  findingsContainer.replaceChildren();
  findingsPagination.replaceChildren();
  if (!findings.length) {
    const empty = document.createElement("div");
    empty.className = "no-findings";
    if (currentReport.comparison.target_is_behind_base) {
      empty.textContent = "This target branch has no commits beyond the shared base, so there are no target-side changes to analyze.";
    } else if (!currentReport.findings.length) {
      empty.textContent = currentReport.changed_files.length
        ? `The checks found ${currentReport.summary.total} problems. ${currentReport.review.files_checked} file(s) checked and ${currentReport.review.files_not_checked} not checked. Review each file below.`
        : "No changed files were detected. Check the repository path, selected branch, and Include uncommitted changes setting.";
    } else {
      empty.textContent = "No findings match this filter.";
    }
    findingsContainer.appendChild(empty);
    findingsPagination.hidden = true;
    return;
  }

  const pageCount = Math.ceil(findings.length / FINDINGS_PER_PAGE);
  findingsPage = Math.min(Math.max(findingsPage, 1), pageCount);
  const start = (findingsPage - 1) * FINDINGS_PER_PAGE;
  findings.slice(start, start + FINDINGS_PER_PAGE).forEach(finding => {
    const row = document.createElement("article");
    row.className = "finding-card";

    const rule = document.createElement("div");
    rule.className = "finding-rule";
    rule.textContent = finding.rule_id;

    const body = document.createElement("div");
    body.className = "finding-card-body";
    const title = document.createElement("div");
    title.className = "finding-title";
    title.textContent = finding.title;
    const type = document.createElement("span");
    type.className = `finding-kind ${finding.kind}`;
    type.textContent = finding.kind === "confirmed_error" ? "Confirmed error" : "Potential risk";

    const badge = document.createElement("span");
    badge.className = `severity ${finding.severity}`;
    badge.textContent = finding.severity;

    const heading = document.createElement("div");
    heading.className = "finding-card-heading";
    const identity = document.createElement("div");
    identity.className = "finding-identity";
    identity.append(rule, title);
    heading.append(identity, badge);

    const impact = document.createElement("p");
    impact.className = "finding-impact";
    impact.textContent = finding.explanation;

    const location = document.createElement("div");
    location.className = "finding-location";
    const locationLabel = document.createElement("strong");
    locationLabel.textContent = "Where it may cause damage";
    const locationValue = document.createElement("code");
    locationValue.textContent = `${finding.affected.file}:${finding.affected.line}`;
    location.append(locationLabel, locationValue);

    const source = document.createElement("div");
    source.className = "finding-meta";
    source.textContent = `Triggered by ${finding.changed.file}:${finding.changed.line} · ${finding.confidence} confidence`;
    body.append(type, impact, location, source);

    if (finding.suggested_fix) {
      const fix = document.createElement("div");
      fix.className = "finding-fix";
      const fixLabel = document.createElement("strong");
      fixLabel.textContent = "Suggested fix";
      const fixText = document.createElement("p");
      fixText.textContent = finding.suggested_fix;
      fix.append(fixLabel, fixText);
      body.appendChild(fix);
    }

    const footer = document.createElement("div");
    footer.className = "finding-card-footer";
    const copy = document.createElement("button");
    copy.className = "copy-finding secondary-button";
    copy.type = "button";
    copy.textContent = "Copy finding";
    copy.addEventListener("click", () => copyText(findingText(finding), copy, "Copied"));

    footer.appendChild(copy);
    row.append(heading, body, footer);
    findingsContainer.appendChild(row);
  });

  findingsPagination.hidden = pageCount <= 1;
  if (pageCount <= 1) return;
  const previous = document.createElement("button");
  previous.type = "button";
  previous.className = "page-button";
  previous.textContent = "Previous";
  previous.disabled = findingsPage === 1;
  previous.addEventListener("click", () => { findingsPage--; renderFindings(); });
  findingsPagination.appendChild(previous);

  const firstPage = Math.max(1, Math.min(findingsPage - 2, pageCount - 4));
  const lastPage = Math.min(pageCount, firstPage + 4);
  for (let page = firstPage; page <= lastPage; page++) {
    const pageButton = document.createElement("button");
    pageButton.type = "button";
    pageButton.className = `page-button${page === findingsPage ? " active" : ""}`;
    pageButton.textContent = String(page);
    pageButton.setAttribute("aria-label", `Page ${page}`);
    if (page === findingsPage) pageButton.setAttribute("aria-current", "page");
    pageButton.addEventListener("click", () => { findingsPage = page; renderFindings(); });
    findingsPagination.appendChild(pageButton);
  }

  const next = document.createElement("button");
  next.type = "button";
  next.className = "page-button";
  next.textContent = "Next";
  next.disabled = findingsPage === pageCount;
  next.addEventListener("click", () => { findingsPage++; renderFindings(); });
  findingsPagination.appendChild(next);

  const pageSummary = document.createElement("span");
  pageSummary.className = "page-summary";
  pageSummary.textContent = `${start + 1}–${Math.min(start + FINDINGS_PER_PAGE, findings.length)} of ${findings.length}`;
  findingsPagination.appendChild(pageSummary);
}

function renderReport(report) {
  const previousReport = currentReport;
  if (!report.review) {
    report.review = {
      files_checked: 0,
      files_not_checked: report.changed_files.length,
      not_checked: report.changed_files.map(file => ({
        path: file.path,
        status: "not_checked",
        reason: "This saved report predates file coverage details. Run the analysis again.",
      })),
    };
    report.changed_files.forEach(file => {
      file.review_status = "not_checked";
      file.review_reason = "This saved report predates file coverage details. Run the analysis again.";
    });
  }
  currentReport = report;
  findingsPage = 1;
  if (report.history_warning) {
    logEvent(report.history_warning, "error");
  } else if (report.history_id) {
    logEvent(`Saved this analysis in history as #${report.history_id}.`, "success");
  }
  const summary = report.summary;

  text("#report-note", summary.total
    ? `${summary.total} problem(s) found. ${report.review.files_checked} file(s) checked; ${report.review.files_not_checked} not checked. Review the scan limits and file statuses below.`
    : report.comparison.target_is_behind_base
      ? "The selected target is behind the base branch and has no unique changes to review. Update it or choose a target branch with new commits."
      : report.changed_files.length
        ? `No problems were found by the automated checks. ${report.review.files_checked} changed file(s) checked; ${report.review.files_not_checked} not checked. Review the reasons and diffs below.`
        : "No changed files were detected. Verify the selected repository and branches.");
  text("#metric-total", String(summary.total));
  text("#metric-files", String(report.changed_files.length));
  text("#metric-checked", String(report.review.files_checked));
  text("#metric-not-checked", String(report.review.files_not_checked));
  text("#base-value", report.comparison.base_branch);
  text("#target-value", report.comparison.target_branch);
  text("#parser-value", report.engine.parser);
  text("#phpstan-value", report.engine.phpstan);

  resolvedFindingsList.replaceChildren();
  const sameComparison = previousReport
    && previousReport.comparison.base_branch === report.comparison.base_branch
    && previousReport.comparison.target_branch === report.comparison.target_branch
    && previousReport.repository === report.repository;
  const currentKeys = new Set(report.findings.map(finding =>
    `${finding.rule_id}|${finding.title}|${finding.affected.file}|${finding.affected.line}`));
  const resolved = sameComparison ? previousReport.findings.filter(finding =>
    !currentKeys.has(`${finding.rule_id}|${finding.title}|${finding.affected.file}|${finding.affected.line}`)) : [];
  resolved.forEach(finding => {
    const item = document.createElement("li");
    item.textContent = `${finding.rule_id}: ${finding.title} — ${finding.affected.file}:${finding.affected.line}`;
    resolvedFindingsList.appendChild(item);
  });
  resolvedFindingsPanel.hidden = resolved.length === 0;
  if (resolved.length) logEvent(`${resolved.length} previous finding(s) are no longer present in this scan.`, "success");

  const warningPanel = document.querySelector("#warnings");
  const warningList = document.querySelector("#warning-list");
  const warnings = report.warnings || [];
  warningList.replaceChildren();
  warnings.forEach(warning => {
    const item = document.createElement("li");
    item.textContent = warning;
    warningList.appendChild(item);
  });
  text("#warning-count", String(warnings.length));
  document.querySelector("#warning-empty").hidden = warnings.length > 0;

  const files = document.querySelector("#changed-files");
  files.replaceChildren();
  report.changed_files.slice(0, 12).forEach(change => {
    const row = document.createElement("div");
    row.className = "changed-file";
    const status = document.createElement("span");
    status.className = "file-status";
    status.textContent = change.status;
    const path = document.createElement("span");
    path.textContent = change.path;
    const reviewStatus = document.createElement("span");
    reviewStatus.className = `review-file-status ${change.review_status}`;
    reviewStatus.textContent = change.review_status === "checked" ? "Checked" : "Not checked";
    row.append(status, path, reviewStatus);
    files.appendChild(row);
  });
  if (!report.changed_files.length) {
    const noFiles = document.createElement("div");
    noFiles.className = "finding-meta";
    noFiles.textContent = "No changed files detected.";
    files.appendChild(noFiles);
  }

  const diffs = document.querySelector("#change-diffs");
  diffs.replaceChildren();
  report.changed_files.forEach(change => {
    const details = document.createElement("details");
    details.className = "change-diff-card";
    const summaryRow = document.createElement("summary");
    const status = document.createElement("span");
    status.className = "file-status";
    status.textContent = change.status;
    const path = document.createElement("code");
    path.textContent = change.path;
    const reviewStatus = document.createElement("span");
    reviewStatus.className = `review-file-status ${change.review_status}`;
    reviewStatus.textContent = change.review_status === "checked" ? "Checked" : "Not checked";
    summaryRow.append(status, path, reviewStatus);
    details.appendChild(summaryRow);
    const patch = document.createElement("pre");
    patch.className = "change-diff-content";
    patch.textContent = change.diff || "No text diff is available for this file (it may be binary, oversized, or conflicted).";
    details.appendChild(patch);
    if (change.review_reason) {
      const reason = document.createElement("p");
      reason.className = "review-file-reason";
      reason.textContent = `Why it was not checked: ${change.review_reason}`;
      details.appendChild(reason);
    }
    diffs.appendChild(details);
  });
  text("#changes-review-note", report.changed_files.length
    ? `${report.review.files_checked} checked · ${report.review.files_not_checked} not checked. Expand each file for its diff and status.`
    : "No changed files were included in this analysis.");

  emptyState.hidden = true;
  reportSection.hidden = false;
  renderFindings();
  cacheReport(report);
}

downloadButton.addEventListener("click", () => {
  if (!currentReport || !currentReport.report_markdown) return;
  const blob = new Blob([currentReport.report_markdown], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "mergeguard-report.md";
  link.click();
  URL.revokeObjectURL(url);
});

copyReportButton.addEventListener("click", () => {
  if (!currentReport) return;
  const reportText = currentReport.report_markdown || [
    `MergeGuard: ${currentReport.summary.total} findings`,
    ...currentReport.findings.map(findingText),
    ...(currentReport.warnings || []).map(warning => `Analysis warning: ${warning}`),
  ].join("\n\n");
  copyText(reportText, copyReportButton, "Copied");
});

fetchBranchesButton.addEventListener("click", async () => {
  setError("");
  branchFetchNote.hidden = true;
  const repositoryPath = document.querySelector("#repository").value.trim();
  if (!repositoryPath) {
    setError("Enter the local repository folder before fetching branches.");
    return;
  }

  saveInputs();
  fetchBranchesButton.disabled = true;
  fetchBranchesButton.textContent = "Fetching...";
  logEvent(`Fetching origin branches for ${repositoryPath}.`);
  try {
    const response = await fetch("/branches", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ repository_path: repositoryPath }),
    });
    let data;
    try {
      data = await response.json();
    } catch {
      throw new Error(`Branch endpoint returned a non-JSON response (HTTP ${response.status}).`);
    }
    if (!response.ok) {
      const detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail || data);
      throw new Error(detail);
    }
    if (!Array.isArray(data.branches) || !data.branches.length) {
      throw new Error("No local or origin branches were found in this repository.");
    }
    setBranchChoices(data.branches, repositoryPath,
      baseSelect.value || baseSelect.dataset.preferred || "main",
      targetSelect.value || targetSelect.dataset.preferred || "");
    saveInputs();
    const authHint = data.warning && /not found|authentication|access denied/i.test(data.warning)
      ? " For a private GitHub repo, sign in with Git Credential Manager or GitHub CLI as the same Windows user running the API, then retry."
      : "";
    branchFetchNote.textContent = data.warning
      ? `Could not refresh origin. Showing ${data.branches.length} branch refs already fetched locally; they may be stale. ${data.warning}${authHint}`
      : `Fetched ${data.branches.length} branch refs. Choose the latest origin/base and origin/feature branches from the fields.`;
    branchFetchNote.classList.remove("error");
    branchFetchNote.classList.toggle("warning", Boolean(data.warning));
    branchFetchNote.classList.toggle("success", !data.warning);
    branchFetchNote.hidden = false;
    logEvent(data.warning
      ? `Remote refresh failed; loaded ${data.branches.length} cached branch refs. ${data.warning}`
      : `Fetched ${data.branches.length} local and origin branch refs.`, data.warning ? "warning" : "success");
  } catch (error) {
    setError(error.message || "Could not fetch origin branches.");
    branchFetchNote.textContent = error.message || "Could not fetch origin branches.";
    branchFetchNote.classList.remove("success");
    branchFetchNote.classList.remove("warning");
    branchFetchNote.classList.add("error");
    branchFetchNote.hidden = false;
    logEvent(`Branch fetch failed: ${error.message || "Unknown error."}`, "error");
  } finally {
    fetchBranchesButton.disabled = false;
    fetchBranchesButton.textContent = "Fetch origin branches";
  }
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  setError("");

  const payload = {
    repository_path: document.querySelector("#repository").value.trim(),
    base_branch: document.querySelector("#base").value.trim(),
    target_branch: document.querySelector("#target").value.trim(),
      include_working_tree: workingTreeToggle.checked,
  };
  saveInputs();
  logEvent(`Starting analysis for ${payload.repository_path} (${payload.base_branch} → ${payload.target_branch})${payload.include_working_tree ? " including local working-tree changes" : ""}.`);

  button.disabled = true;
  button.innerHTML = '<span class="run-spinner button-spinner" aria-hidden="true"></span> Analyzing...';
  setRunStatus("Analysis in progress", payload.include_working_tree
    ? "Comparing the selected branches and including staged, unstaged, and untracked local changes."
    : "Checking the repository and comparing the selected branches. Your previous report stays available until this run finishes.");
  const apiStatus = document.querySelector("#status");
  apiStatus.classList.add("busy");
  apiStatus.innerHTML = "<span></span> Analyzing";

  try {
    const response = await fetch("/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    logEvent(`Analysis endpoint responded with HTTP ${response.status}.`);
    let data;
    try {
      data = await response.json();
    } catch {
      throw new Error(`Server returned a non-JSON response (HTTP ${response.status}). Check the server log.`);
    }
    if (!response.ok) {
      const detail = typeof data.detail === "string"
        ? data.detail
        : JSON.stringify(data.detail || data);
      throw new Error(detail);
    }
    renderReport(data);
    logEvent(`Analysis complete: ${data.summary.total} finding(s), ${(data.warnings || []).length} warning(s).`, "success");
  } catch (error) {
    setError(error.message || "Could not run MergeGuard.");
    runStatus.hidden = true;
    logEvent(`Analysis failed: ${error.message || "Unknown browser error."}`, "error");
  } finally {
    button.disabled = false;
    button.innerHTML = '<span class="button-icon">&#9654;</span> Analyze changes';
    apiStatus.classList.remove("busy");
    if (!errorBanner.hidden) {
      apiStatus.innerHTML = "<span></span> API ready";
    } else {
      setRunStatus("Analysis complete", "The latest report is ready below and saved for this browser tab session.");
      window.setTimeout(() => {
        if (!button.disabled && document.querySelector("#run-title").textContent === "Analysis complete") {
          runStatus.hidden = true;
        }
      }, 3200);
      apiStatus.innerHTML = "<span></span> API ready";
    }
  }
});

filter.addEventListener("change", () => {
  findingsPage = 1;
  saveInputs();
  if (currentReport) renderFindings();
});

form.addEventListener("input", saveInputs);
form.addEventListener("change", saveInputs);
for (const select of [baseSelect, targetSelect]) {
  select.addEventListener("change", () => { delete select.dataset.preferred; });
}
document.querySelector("#repository").addEventListener("input", event => {
  const repositoryPath = event.currentTarget.value.trim();
  if (branchesForRepository !== null && repositoryPath !== branchesForRepository) {
    setBranchChoices([], repositoryPath);
    branchFetchNote.hidden = true;
  }
  updateWorkingTreeAvailability();
});
restoreSession();
checkHealth();

document.querySelector("#copy-log").addEventListener("click", event => {
  const entries = [...activityLog.querySelectorAll("li:not(.log-empty)")].map(item => item.textContent.trim());
  copyText(entries.join("\n") || "No activity yet.", event.currentTarget, "Copied");
});
