from __future__ import annotations

import json
import os
import re

from . import config, h, printjson, repository, t
from . import messages as m
from .translate import _t


class GitHubIssue(t.NamedTuple):
    user: str
    repo: str
    num: str
    el: t.ElementT


def processIssuesAndExamples(doc: t.SpecT) -> None:
    # Add an auto-genned and stable-against-changes-elsewhere id to all issues and
    # examples, and link to remote issues if possible:
    issueEls = [el for el in h.findByClass(doc, doc.md.issueClass) if not h.isIgnored(el)]
    exampleEls = [el for el in h.findByClass(doc, "example") if not h.isIgnored(el)]
    for el in issueEls:
        if not el.hasAttr("id"):
            el.set("id", h.safeID(doc, "issue-" + h.hashContents(el)))
    for el in exampleEls:
        if not el.hasAttr("id"):
            el.set("id", h.safeID(doc, "example-" + h.hashContents(el)))
    for el in h.findByBs(doc, "bs-remote-issue-id"):
        if h.isIgnored(el):
            continue
        remoteIssueID = el.get("bs-remote-issue-id", "").strip()
        # Eventually need to support a way to trigger other repo url structures,
        # but defaulting to GH is fine for now.
        githubMatch = re.match(r"([\w-]+)/([\w-]+)#(\d+)$", remoteIssueID)
        numberMatch = re.match(r"#?(\d+)$", remoteIssueID)
        remoteIssueURL = None
        if githubMatch:
            org, repo, num = githubMatch.groups()
            text = _t("[{org}/{repo} Issue #{num}]").format(org=org, repo=repo, num=num)
            remoteIssueURL = f"https://github.com/{org}/{repo}/issues/{num}"
            if doc.md.inlineGithubIssues:
                el.set("bs-inline-github", f"{org} {repo} {num}")
        elif numberMatch:
            if isinstance(doc.md.repository, repository.GithubRepository):
                remoteIssueURL = doc.md.repository.formatIssueUrl(numberMatch.group(1))
                num = numberMatch.group(1)
                text = _t("[Issue #{num}]").format(num=num)
                if doc.md.inlineGithubIssues:
                    org = doc.md.repository.user
                    repo = doc.md.repository.repo
                    el.set("bs-inline-github", f"{org} {repo} {num}")
            elif doc.md.issueTrackerTemplate:
                text = _t("[Issue {id}]").format(id=remoteIssueID)
                remoteIssueURL = doc.md.issueTrackerTemplate.format(remoteIssueID)
            else:
                m.die(
                    "Saw numeric issue markup, but can't find either a GitHub repo or manual Issue Tracker Template to format it.",
                    el=el,
                )
                continue
        elif doc.md.issueTrackerTemplate:
            text = _t("[Issue {id}]").format(id=remoteIssueID)
            remoteIssueURL = doc.md.issueTrackerTemplate.format(remoteIssueID)
        else:
            m.die(f"Can't parse '{remoteIssueID}' as an issue ID.", el=el)
            continue
        if remoteIssueURL:
            if el.tag == "a":
                el.set("href", remoteIssueURL)
            else:
                el.appendChild(" ", h.E.a({"href": remoteIssueURL}, text))
    h.fixupIDs(doc, [el for el in h.findByClass(doc, doc.md.issueClass, "example") if not h.isIgnored(el)])


def inlineRemoteIssues(doc: t.SpecT) -> None:
    # Finds properly-marked-up "remote issues",
    # and inlines their contents into the issue.

    # Right now, only github inline issues are supported.
    # More can be supported when someone cares.

    if not isinstance(doc.md.repository, repository.GithubRepository):
        return

    # Collect all the inline issues in the document
    inlineIssues: list[GitHubIssue] = []
    for el in h.findByBs(doc, "bs-inline-github"):
        user, repo, num = el.get("bs-inline-github", "").split()
        inlineIssues.append(GitHubIssue(user, repo, num, el=el))
    if not inlineIssues:
        return

    import logging  # noqa: PLC0415

    import requests

    logging.captureWarnings(True)

    cacheFile = config.cachePath("github-issues.json")
    try:
        with open(cacheFile, encoding="utf-8") as fh:
            rawResponses = fh.read()
    except OSError:
        rawResponses = doc.dataFile.fetch("github-issues.json", str=True, okayToFail=True)
    responses = json.loads(rawResponses) if rawResponses else {}
    for i, issue in enumerate(inlineIssues):
        issueUserRepo = f"{issue.user}/{issue.repo}"
        key = f"{issueUserRepo}/{issue.num}"
        href = "https://github.{}/{}/issues/{}".format(doc.md.repository.ns, issueUserRepo, issue.num)
        url = "{}/repos/{}/issues/{}".format(doc.md.repository.api, issueUserRepo, issue.num)
        m.say("Fetching issue {:-3d}/{:d}: {:s}".format(i + 1, len(inlineIssues), key))

        # Fetch the issues
        headers = {"Accept": "application/vnd.github.v3.html+json"}
        if doc.token is not None:
            headers["Authorization"] = "token " + doc.token
        if key in responses:
            # Have a cached response, see if it changed
            headers["If-None-Match"] = responses[key]["ETag"]

        res = None
        try:
            res = requests.get(url, headers=headers, timeout=5)
        except requests.exceptions.ConnectionError:
            # Offline or something, recover if possible
            if key in responses:
                data = responses[key]
            else:
                m.warn(f"Connection error fetching issue #{issue.num}", el=issue.el)
                continue
        except requests.exceptions.ReadTimeout:
            # Took too long
            if key in responses:
                data = responses[key]
            else:
                m.warn(f"Timeout while fetching issue #{issue.num}", el=issue.el)
                continue
        except requests.RequestException as e:
            # Something else
            if key in responses:
                data = responses[key]
            else:
                m.warn(f"Error while fetching issue #{issue.num}:\n{e}", el=issue.el)
                continue

        if res is None:
            # Already handled in the except block
            pass
        elif res.status_code == 304:
            # Unchanged, I can use the cache
            data = responses[key]
        elif res.status_code == 200:
            # Fresh data, prep it for storage
            data = res.json()
            data["ETag"] = res.headers["ETag"]
        elif res.status_code == 401:
            error = res.json()
            if error["message"] == "Bad credentials":
                m.die(f"'{doc.token}' is not a valid GitHub OAuth token. See https://github.com/settings/tokens")
            else:
                m.die(
                    "401 error when fetching GitHub Issues:\n" + printjson.printjson(error),
                    el=issue.el,
                )
            continue
        elif res.status_code == 403:
            error = res.json()
            if error["message"].startswith("API rate limit exceeded"):
                m.die(
                    "GitHub Issues API rate limit exceeded. Get an OAuth token from https://github.com/settings/tokens to increase your limit, or just wait an hour for your limit to refresh; Bikeshed has cached all the issues so far and will resume from where it left off.",
                )
            else:
                m.die(
                    "403 error when fetching GitHub Issues:\n" + printjson.printjson(error),
                    el=issue.el,
                )
            continue
        elif res.status_code >= 400:
            try:
                error = printjson.printjson(res.json())
            except ValueError:
                error = "First 100 characters of error:\n" + res.text[0:100]
            m.die(f"{res.status_code} error when fetching GitHub Issues:\n" + error, el=issue.el)
            continue
        responses[key] = data
        # Put the issue data into the DOM
        el = issue.el
        data = responses[key]
        el.clearContents()
        if doc.md.inlineGithubIssues == "title":
            el.appendChild(
                h.E.a(
                    {"href": href, "class": "marker", "style": "text-transform:none"},
                    key,
                ),
                h.E.a({"href": href}, data["title"]),
            )
            el.addClass("no-marker")
        else:
            elLine = h.approximateLineNumber(el)
            issueContext = f"GitHub issue {key}" + (f" (referenced on line {elLine})" if elLine else "")
            el.appendChild(
                h.E.a(
                    {"href": href, "class": "marker"},
                    _t("Issue #{number} on GitHub: “{title}”").format(number=data["number"], title=data["title"]),
                ),
                *h.parseRawHTML(data["body_html"], context=issueContext),
            )
            el.addClass("no-marker")
        if el.tag == "p":
            el.tag = "div"
    # Save the cache for later
    try:
        os.makedirs(os.path.dirname(cacheFile), exist_ok=True)
        with open(cacheFile, "w", encoding="utf-8") as f:
            f.write(json.dumps(responses, ensure_ascii=False, indent=2, sort_keys=True))
    except OSError as e:
        m.warn(f"Couldn't save GitHub Issues cache to disk.\n{e}")
    return


def addNoteHeaders(doc: t.SpecT) -> None:
    # Finds <foo heading="bar"> and turns it into a marker-heading
    for el in h.findByBs(doc, "bs-heading"):
        el.addClass("no-marker")
        if el.hasClass(doc.md.noteClass):
            preText = _t("NOTE: ")
        elif el.hasClass(doc.md.issueClass):
            preText = _t("ISSUE: ")
        elif el.hasClass("example"):
            preText = _t("EXAMPLE: ")
        else:
            preText = ""
        lineNum = h.parseLineNumber(el) or 1
        parsedHeading = h.parseBikeshedHTML(
            doc,
            el.get("bs-heading", ""),
            context="heading='' attribute",
            startLine=lineNum,
        )
        el.prependChild(h.E.div({"class": "marker"}, preText, *parsedHeading))
