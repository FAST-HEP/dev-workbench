"""Validate tracking targets and close a confirmed GitHub or GitLab issue."""

import json
import re
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

from .planning import issue_url
from .providers import credential

ISSUE_PATHS = {
    "github": re.compile(r"/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/issues/([1-9][0-9]*)/?"),
    "gitlab": re.compile(r"/([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)/-/issues/([1-9][0-9]*)/?"),
}


@dataclass(frozen=True)
class IssueTarget:
    url: str
    provider: str
    host: str
    repository: str
    number: int


def issue_target(document: Mapping, reference: str) -> IssueTarget | None:
    try:
        url = urlsplit(issue_url(reference))
    except ValueError:
        return None
    if url.scheme != "https":
        return None
    host = url.netloc.lower()
    providers = {provider for provider in ISSUE_PATHS if host == f"{provider}.com"}
    providers.update(source["provider"] for source in document.get("sources", [])
                     if source.get("provider") in ISSUE_PATHS and str(source.get("host", "")).lower() == host)
    if len(providers) != 1:
        return None
    provider = providers.pop()
    match = ISSUE_PATHS[provider].fullmatch(url.path)
    if match is None or any(part in {".", ".."} for part in match[1].split("/")):
        return None
    return IssueTarget(reference, provider, host, match[1], int(match[2]))


def matches_issue_url(target: IssueTarget, value: str) -> bool:
    verified = issue_target({"sources": [{"host": target.host, "provider": target.provider}]}, value)
    if verified is None or (verified.host, verified.number) != (target.host, target.number):
        return False
    if target.provider == "github":
        return verified.repository.casefold() == target.repository.casefold()
    return verified.repository == target.repository


def close_github(target: IssueTarget, token: str) -> str:
    from github import Auth, Github, GithubException

    host = target.host
    api = "https://api.github.com" if host == "github.com" else f"https://{host}/api/v3"
    try:
        with Github(base_url=api, auth=Auth.Token(token), timeout=20) as client:
            try:
                issue = client.get_repo(target.repository).get_issue(target.number)
                if not matches_issue_url(target, issue.html_url):
                    return "changed"
                if issue.pull_request is not None:
                    return "not_issue"
                if issue.state == "closed":
                    return "already_closed"
                if issue.state != "open":
                    return "unavailable"
            except (GithubException, OSError):
                return "unavailable"
            issue.edit(state="closed")
            return "closed" if issue.state == "closed" else "failed"
    except GithubException:
        return "failed"


def gitlab_cli(target: IssueTarget, *, close: bool) -> str:
    endpoint = f"projects/{quote(target.repository, safe='')}/issues/{target.number}"
    args = ["glab", "api", "--hostname", target.host, "--output", "json", endpoint]
    if close:
        args.extend(("--method", "PUT", "--raw-field", "state_event=close"))
    result = subprocess.run(args, capture_output=True, text=True, check=True, timeout=30)
    issue = json.loads(result.stdout)
    if not matches_issue_url(target, issue["web_url"]):
        return "changed"
    return issue["state"]


def close_gitlab(target: IssueTarget, token: str | None) -> str:
    if token is None:
        try:
            status = gitlab_cli(target, close=False)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError):
            return "unavailable"
        if status == "closed":
            return "already_closed"
        if status == "changed":
            return status
        if status != "opened":
            return "unavailable"
        return "closed" if gitlab_cli(target, close=True) == "closed" else "failed"
    from gitlab import Gitlab
    from gitlab.exceptions import GitlabError

    try:
        with Gitlab(f"https://{target.host}", private_token=token, timeout=20) as client:
            try:
                issue = client.projects.get(target.repository, lazy=True).issues.get(target.number, allow_redirects=False)
                if not matches_issue_url(target, issue.web_url):
                    return "changed"
                if issue.state == "closed":
                    return "already_closed"
                if issue.state != "opened":
                    return "unavailable"
            except (GitlabError, OSError):
                return "unavailable"
            issue.state_event = "close"
            issue.save(allow_redirects=False)
            return "closed" if issue.state == "closed" else "failed"
    except GitlabError:
        return "failed"


def close_confirmed_issue(target: IssueTarget, credentials, recheck: Callable[[], bool]) -> str:
    if not recheck():
        return "changed"
    try:
        token = credential(target.provider, target.host, credentials)
    except (OSError, ValueError, EOFError, KeyboardInterrupt):
        return "unavailable"
    if not recheck():
        return "changed"
    try:
        if target.provider == "github":
            return close_github(target, token) if token else "unavailable"
        return close_gitlab(target, token)
    except ModuleNotFoundError as error:
        if error.name in {"github", "gitlab"}:
            return "unavailable"
        return "failed"
    except (OSError, ValueError, subprocess.SubprocessError, KeyError, TypeError):
        # Provider exception text can include credentials, response bodies, or request details.
        return "failed"
