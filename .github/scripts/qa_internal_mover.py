#!/usr/bin/env python3
"""Move tickets closed by PRs merged into `dev` to "QA internal" on the ORISO Roadmap.

A ticket counts as delivered when a merged PR into `dev` names it with a closing
keyword (Closes/Fixes/Resolves). "Refs" and "Part of" mean partial work and are
reported for manual review. Before the move the ticket must have an assignee and the PR a human
reviewer. If either is missing, related PRs remain open, or evidence is incomplete,
the ticket is left for manual triage. Referenced PRs are a conservative signal,
not proof that unlinked work is complete.

Environment:
  GH_TOKEN        token with org Projects read/write and Issues + Pull requests write
  ORG             default OpenResilienceInitiative
  PROJECT_NUMBER  default 1
  STATUS_NAME     default "QA internal"
  BASE_BRANCH     default dev
  LOOKBACK_HOURS  default 3
  DRY_RUN         defaults to preview. Only "false" permits writes
  ORISO_RELEASE_WINDOWS  JSON array of [UTC start, UTC end, release name]
  ACTIVE_PEOPLE   comma list; only these human reviewers are accepted
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

API = "https://api.github.com"
ORG = os.environ.get("ORG", "OpenResilienceInitiative")
PROJECT_NUMBER = int(os.environ.get("PROJECT_NUMBER", "1"))
STATUS_NAME = os.environ.get("STATUS_NAME", "QA internal")
BASE_BRANCH = os.environ.get("BASE_BRANCH", "dev")
LOOKBACK_HOURS = float(os.environ.get("LOOKBACK_HOURS", "3"))
DRY_RUN = os.environ.get("DRY_RUN", "true").lower() != "false"

# Statuses a merge may advance from. On hold, QA and Done are left alone.
MOVABLE = {None, "Backlog", "Ready", "In progress", "In review"}
BOT_LOGINS = {"coderabbitai", "chatgpt-codex-connector", "copilot-pull-request-reviewer",
              "kiodreambau", "copilot", "github-actions", "dependabot"}
# Active roster (oriso-delivery reviewer routing). People who left stay in the
# history but must never be assigned or asked to review.
ACTIVE_PEOPLE = {p.strip().lower() for p in os.environ.get(
    "ACTIVE_PEOPLE", "shazia-k,Shirloin,Hassan9215,dave-andrew").split(",") if p.strip()}
MARKER = "<!-- oriso-qa-auto-move:{pr} -->"

CLOSING_RE = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b:?\s+"
    r"((?:(?:https://github\.com/[\w.-]+/[\w.-]+/issues/\d+|(?:[\w.-]+/)?[\w.-]+#\d+|#\d+)"
    r"(?:\s*(?:,|and)\s*)?)+)",
    re.IGNORECASE)
REF_RE = re.compile(r"https://github\.com/([\w.-]+)/([\w.-]+)/issues/(\d+)|(?:([\w.-]+)/)?([\w.-]+)?#(\d+)")


def parse_closing_refs(body, org, repo):
    """Return [(owner, repo, number)] named with a closing keyword in a PR body."""
    refs = []
    for match in CLOSING_RE.finditer(body or ""):
        for r in REF_RE.finditer(match.group(1)):
            if r.group(3):
                ref = (r.group(1), r.group(2), int(r.group(3)))
            else:
                owner = r.group(4) or org
                name = r.group(5) or repo
                ref = (owner, name, int(r.group(6)))
            # Only tickets in our own org; a body may name anything.
            if ref[0].lower() == org.lower() and ref not in refs:
                refs.append(ref)
    return refs


def is_human(actor):
    if not actor or actor.get("__typename", "User") != "User":
        return False
    login = actor.get("login", "").lower()
    return not login.endswith("[bot]") and login not in BOT_LOGINS and login in ACTIVE_PEOPLE


def first_human(candidates, exclude=()):
    """First (login, reason) whose login is a human and not excluded."""
    for actor, reason in candidates:
        if is_human(actor) and actor["login"] not in exclude:
            return actor["login"], reason
    return None, None


# ---------------------------------------------------------------- GitHub I/O

def _request(method, url, payload=None):
    req = urllib.request.Request(url, method=method, data=json.dumps(payload).encode() if payload is not None else None)
    req.add_header("Authorization", f"Bearer {os.environ['GH_TOKEN']}")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req) as resp:
        body = resp.read()
        return json.loads(body) if body else None


def gql(query, **variables):
    data = _request("POST", f"{API}/graphql", {"query": query, "variables": variables})
    if data.get("errors"):
        raise RuntimeError(json.dumps(data["errors"]))
    return data["data"]


def rest(method, path, payload=None):
    return _request(method, f"{API}{path}", payload)


RELEASE_FIELD = "IFMS_kgDOArcqMA"  # ORISO organization issue field, not a project column
FIELD_SELECTION = """
issueFieldValues(first: 40) {
  pageInfo { hasNextPage }
  nodes { ... on IssueFieldMultiSelectValue {
    field { ... on IssueFieldMultiSelect { id } } options { id }
  } }
}
"""
SET_RELEASE = """
mutation($issue: ID!, $field: ID!, $options: [ID!]!) {
  setIssueFieldValue(input: {issueId: $issue, issueFields: [{
    fieldId: $field, multiSelectOptionIds: $options
  }]}) { issue { %s } }
}""" % FIELD_SELECTION


def release_at(merged_at, windows, options):
    """Match the integration window, including its start but excluding its end."""
    def utc(stamp):
        return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")

    instant = utc(merged_at)
    matches = [name for start, end, name in windows if utc(start) <= instant < utc(end)]
    if len(matches) != 1:
        raise ValueError("Expected exactly one release window for this merge")
    selected = [option for option in options if option["name"] == matches[0]]
    if len(selected) != 1:
        raise ValueError("Unknown or ambiguous Platform release")
    return selected[0]


def selection(record):
    values = record["issueFieldValues"]
    if values["pageInfo"]["hasNextPage"]:
        raise RuntimeError("Issue field inventory incomplete")
    return [o["id"] for v in values["nodes"]
            if (v.get("field") or {}).get("id") == RELEASE_FIELD for o in v["options"]]


def replace_release(issue, wanted):
    result = gql(SET_RELEASE, issue=issue["id"], field=RELEASE_FIELD, options=[wanted])
    if selection(result["setIssueFieldValue"]["issue"]) != [wanted]:
        raise RuntimeError("Release verification failed, QA not advanced")


ACTOR = "__typename login"

SEARCH_Q = """
query($q: String!, $after: String) {
  search(query: $q, type: ISSUE, first: 50, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest {
      number url body mergedAt lastEditedAt headRefOid
      repository { name owner { login } }
      author { %(a)s } mergedBy { %(a)s }
      reviews(last: 100) { pageInfo { hasPreviousPage } nodes { state commit { oid } author { %(a)s } } }
    } }
  }
}""" % {"a": ACTOR}

ISSUE_Q = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { issue(number: $number) {
    id number url title stateReason %(fields)s
    assignees(first: 10) { nodes { %(a)s } }
    comments(last: 100) { pageInfo { hasPreviousPage } nodes { body author { %(a)s } } }
    linkedPullRequests: timelineItems(first: 100, itemTypes: [CROSS_REFERENCED_EVENT]) {
      pageInfo { hasNextPage }
      nodes { ... on CrossReferencedEvent { source { __typename ... on PullRequest { state url } } } }
    }
    projectItems(first: 20) { pageInfo { hasNextPage } nodes {
      id project { id }
      fieldValueByName(name: "Status") { ... on ProjectV2ItemFieldSingleSelectValue { name } } } }
  } }
}""" % {"a": ACTOR, "fields": FIELD_SELECTION}

PROJECT_Q = """
query($org: String!, $number: Int!, $field: ID!) {
  release: node(id: $field) { ... on IssueFieldMultiSelect { name options { id name } } }
  organization(login: $org) { projectV2(number: $number) {
    id viewerCanUpdate field(name: "Status") { ... on ProjectV2SingleSelectField { id options { id name } } } } }
}"""


def merged_prs(since):
    q = f"org:{ORG} is:pr is:merged base:{BASE_BRANCH} merged:>={since.strftime('%Y-%m-%dT%H:%M:%SZ')}"
    after, prs = None, []
    while True:
        page = gql(SEARCH_Q, q=q, after=after)["search"]
        prs += [n for n in page["nodes"] if n]
        if not page["pageInfo"]["hasNextPage"]:
            return sorted(prs, key=lambda p: p["mergedAt"])
        after = page["pageInfo"]["endCursor"]


# ------------------------------------------------------------------- logic

def pick_reviewer(pr):
    """(login, reason, already_reviewed) for the PR's reviewer."""
    author = (pr["author"] or {}).get("login")
    reviews = pr.get("reviews") or {}
    if reviews.get("pageInfo", {}).get("hasPreviousPage") is not False:
        return None, None, False
    latest_decision = {}
    valid_reviews = []
    expected_head = pr.get("headRefOid")
    if not expected_head:
        return None, None, False
    for review in reviews.get("nodes", []):
        actor = review.get("author")
        state = review.get("state")
        if not actor or actor.get("__typename") != "User":
            continue
        login = (actor.get("login") or "").lower()
        if not login or login.endswith("[bot]") or login in BOT_LOGINS or login == (author or "").lower():
            continue
        if state in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest_decision[login] = state
        if state == "APPROVED" and is_human(actor) and (review.get("commit") or {}).get("oid") == expected_head:
            valid_reviews.append((actor, ""))
    if any(state == "CHANGES_REQUESTED" for state in latest_decision.values()):
        return None, None, False
    valid_reviews = [(actor, reason) for actor, reason in valid_reviews
                     if latest_decision.get(actor["login"].lower()) == "APPROVED"]
    reviewed, _ = first_human(valid_reviews)
    return (reviewed, "reviewed the PR", True) if reviewed else (None, None, False)



def delivery_refs(body, org, repo):
    """Allow an explicit QA handoff without closing the issue on merge."""
    refs = []
    fence = None
    comment = False
    for line in (body or "").splitlines():
        stripped = line.lstrip()
        if fence:
            if re.fullmatch(re.escape(fence[0]) + "{" + str(len(fence)) + ",}", stripped.rstrip()):
                fence = None
            continue
        if comment:
            comment = "-->" not in line or "<!--" in line.rsplit("-->", 1)[-1]
            continue
        start = re.match(r"`{3,}|~{3,}", stripped)
        if start:
            fence = start.group()
            continue
        # Mask inline literals only when checking for a comment opener.
        markup = re.sub(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)", " ", line)
        if "<!--" in markup:
            comment = "<!--" in markup.rsplit("-->", 1)[-1]
            continue
        ready = re.fullmatch(r"QA-ready: (ORISO-[\w.-]+)#([1-9]\d*)", line)
        closing = CLOSING_RE.match(line)
        if ready:
            candidates = [(org, ready[1], int(ready[2]))]
        elif closing:
            candidates = parse_closing_refs(closing[0], org, repo)
        else:
            continue
        for ref in candidates:
            if ref not in refs:
                refs.append(ref)
    return refs


def process(pr, project, log):
    owner, repo = pr["repository"]["owner"]["login"], pr["repository"]["name"]
    pr_ref = f"{repo}#{pr['number']}"
    # The body is editable after the merge; only trust what was there when it merged.
    if pr.get("lastEditedAt") and pr["lastEditedAt"] > pr["mergedAt"]:
        log(f"- {pr_ref}: description edited after the merge, skipped (move the ticket by hand)")
        return
    refs = delivery_refs(pr["body"], ORG, repo) if owner.lower() == ORG.lower() else []
    partial = re.sub(r"(?i)\b(?:refs?|part of|issue(?=:))\b", "Closes", pr["body"] or "")
    for ref in parse_closing_refs(partial, ORG, repo):
        if ref not in refs:
            log(f"- {pr_ref} -> {ref[1]}#{ref[2]}: partial link, manual review only")
    if not refs:
        log(f"- {pr_ref}: no closing reference, nothing to move")
        return
    reviewer, rev_reason, reviewed = pick_reviewer(pr)
    if not reviewer or not reviewed:
        log(f"- {pr_ref}: no eligible human approval on this revision, manual review only")
        return
    for i_owner, i_repo, number in refs:
        try:
            issue = gql(ISSUE_Q, owner=i_owner, name=i_repo, number=number)["repository"]["issue"]
        except RuntimeError as err:
            log(f"- {pr_ref} -> {i_repo}#{number}: not an issue or not readable ({err})")
            continue
        handle_issue(pr, pr_ref, issue, f"{i_repo}#{number}", (i_owner, i_repo),
                     (reviewer, rev_reason, reviewed), project, log)


def handle_issue(pr, pr_ref, issue, ticket, issue_repo, review, project, log):
    if not issue:
        log(f"- {pr_ref} -> {ticket}: issue unavailable, manual review only")
        return
    if issue.get("stateReason") in ("DUPLICATE", "NOT_PLANNED"):
        log(f"- {pr_ref} -> {ticket}: cancelled or duplicate, left alone")
        return
    marker = MARKER.format(pr=pr_ref)
    comments = issue.get("comments") or {}
    if comments.get("pageInfo", {}).get("hasPreviousPage") is not False:
        log(f"- {pr_ref} -> {ticket}: comment history incomplete; left alone")
        return
    if any(marker in (c["body"] or "") for c in comments["nodes"]):
        log(f"- {pr_ref} -> {ticket}: already handled earlier")
        return
    project_items = issue.get("projectItems") or {}
    if project_items.get("pageInfo", {}).get("hasNextPage") is not False:
        log(f"- {pr_ref} -> {ticket}: project inventory incomplete; left alone")
        return
    item = next((i for i in project_items["nodes"] if i["project"]["id"] == project["id"]), None)
    status = item and (item["fieldValueByName"] or {}).get("name")
    if status not in MOVABLE:
        log(f"- {pr_ref} -> {ticket}: status `{status}`, left alone")
        return

    linked = issue.get("linkedPullRequests")
    if not linked or linked.get("pageInfo", {}).get("hasNextPage") is not False:
        log(f"- {pr_ref} -> {ticket}: linked PR inventory incomplete; left alone")
        return
    sources = [node.get("source") for node in linked.get("nodes", [])]
    if any(not source or source.get("__typename") not in ("Issue", "PullRequest")
           or (source["__typename"] == "PullRequest" and source.get("state") not in ("OPEN", "CLOSED", "MERGED"))
           for source in sources):
        log(f"- {pr_ref} -> {ticket}: referenced item unavailable; left alone")
        return
    if any(source["__typename"] == "PullRequest" and source["state"] == "OPEN" for source in sources):
        log(f"- {pr_ref} -> {ticket}: another referenced PR is open; left alone")
        return
    assignees = [a["login"] for a in issue["assignees"]["nodes"]]
    if not assignees or not review[0] or not review[2]:
        log(f"- {pr_ref} -> {ticket}: missing assignee or current human review; left alone")
        return
    release = release_at(pr["mergedAt"], project["windows"], project["options"])
    current = selection(issue)
    wanted = release["id"]
    previous = [o["name"] for o in project["options"] if o["id"] in current]
    log(f"- {ticket}: {previous or ['unplanned']} -> only {release['name']}")
    lines = [f"- Assignee: {', '.join(f'`{a}`' for a in assignees)}",
             f"- Reviewer: `{review[0]}`"]
    log(f"- {pr_ref} -> {ticket}: `{status}` -> `{STATUS_NAME}`")
    for line in lines:
        log(f"  {line}")
    if DRY_RUN:
        return
    if current != [wanted]:
        replace_release(issue, wanted)
    item_id = item["id"] if item else gql(
        "mutation($p: ID!, $c: ID!) { addProjectV2ItemById(input: {projectId: $p, contentId: $c}) { item { id } } }",
        p=project["id"], c=issue["id"])["addProjectV2ItemById"]["item"]["id"]
    changed = gql("""mutation($p: ID!, $i: ID!, $f: ID!, $o: String!) {
      updateProjectV2ItemFieldValue(input: {projectId: $p, itemId: $i, fieldId: $f,
        value: {singleSelectOptionId: $o}}) { projectV2Item {
          id fieldValueByName(name: "Status") {
            ... on ProjectV2ItemFieldSingleSelectValue { optionId }
          }
        } } }""",
        p=project["id"], i=item_id, f=project["field_id"], o=project["option_id"])
    updated = changed["updateProjectV2ItemFieldValue"]["projectV2Item"]
    if (updated.get("fieldValueByName") or {}).get("optionId") != project["option_id"]:
        raise RuntimeError("Status verification failed. Check the board before retrying.")
    merged_by = (pr["mergedBy"] or {}).get("login", "unknown")
    body = "\n".join([
        f"Moved to **{STATUS_NAME}**: {pr['url']} was merged into `{BASE_BRANCH}` by `{merged_by}`.",
        f"Platform release: {release['name']}", "", *lines, "",
        f"Test on Dev once the next `{BASE_BRANCH}` image is deployed.", marker])
    rest("POST", f"/repos/{issue_repo[0]}/{issue_repo[1]}/issues/{issue['number']}/comments", {"body": body})


def validate_windows(windows, options):
    if not isinstance(windows, list) or not windows:
        raise ValueError("Missing ORISO_RELEASE_WINDOWS")
    for start, end, _ in windows:
        datetime.strptime(end, "%Y-%m-%dT%H:%M:%SZ")
        if start >= end:
            raise ValueError("Integration window must end after it starts")
        release_at(start, windows, options)


def check_access(project, dry_run):
    if not project:
        raise RuntimeError("Roadmap is unavailable to the automation credential")
    if not project.get("viewerCanUpdate"):
        if not dry_run:
            raise RuntimeError("Automation credential cannot update the Roadmap")
        print("::warning::Roadmap is read-only for this credential. Keep writes disabled.")


def main():
    if STATUS_NAME != "QA internal" or BASE_BRANCH != "dev":
        sys.exit("This job only routes dev merges to QA internal")
    if not os.environ.get("GH_TOKEN"):
        sys.exit("GH_TOKEN is empty: set the ORISO_PROJECT_AUTOMATION_TOKEN secret")
    windows = json.loads(os.environ.get("ORISO_RELEASE_WINDOWS") or "[]")
    if not windows:
        sys.exit("Set ORISO_RELEASE_WINDOWS before enabling QA routing. No writes made.")
    data = gql(PROJECT_Q, org=ORG, number=PROJECT_NUMBER, field=RELEASE_FIELD)
    if not data["release"] or data["release"]["name"] != "Platform release":
        sys.exit("Platform release field not accessible. Check organization issue-field access.")
    proj = data["organization"]["projectV2"]
    check_access(proj, DRY_RUN)
    validate_windows(windows, data["release"]["options"])
    option = next((o for o in proj["field"]["options"] if o["name"] == STATUS_NAME), None)
    if not option:
        sys.exit(f"Status option {STATUS_NAME!r} not found on project {PROJECT_NUMBER}")
    project = {"id": proj["id"], "field_id": proj["field"]["id"], "option_id": option["id"],
               "windows": windows, "options": data["release"]["options"]}

    since = datetime.now(timezone.utc) - timedelta(hours=LOOKBACK_HOURS)
    out = [f"## Merged into `{BASE_BRANCH}` since {since:%Y-%m-%d %H:%M} UTC" + (" (dry run)" if DRY_RUN else "")]
    log = out.append
    failed = 0
    for pr in merged_prs(since):
        try:
            process(pr, project, log)
        except Exception as err:  # one bad PR must not stop the rest
            failed += 1
            log(f"- {pr['repository']['name']}#{pr['number']}: FAILED {err}")
    report = "\n".join(out)
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write(report + "\n")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
