"""GitLab merge requests through `glab`, already signed in on the server. Never reads the token."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.parse import quote, urlsplit


@dataclass(frozen=True)
class Project:
    host: str
    path: str


def project(remote: str) -> Project | None:
    """Host and path of an https or ssh remote."""
    scp = re.fullmatch(r"(?:[^@/]+@)?([^:/]+):(?!//)(.+)", remote)
    if scp:
        host, path = scp.groups()
    else:
        parts = urlsplit(remote)
        if parts.scheme not in ("https", "http", "ssh") or not parts.hostname:
            return None
        host, path = parts.hostname, parts.path
    path = path.strip("/").removesuffix(".git")
    return Project(host, path) if "/" in path else None


class ForgeError(Exception):
    pass


class GitLab:
    def __init__(self, project: Project, run):
        self.project, self._run = project, run

    def _api(self, path: str, *args: str):
        code, out, err = self._run(["glab", "api", f"projects/{quote(self.project.path, safe='')}/{path}", *args],
                                   {"GITLAB_HOST": self.project.host})
        if code:
            raise ForgeError(" ".join((err or out).split())[:300] or "glab завершился с ошибкой")
        try:
            return json.loads(out)
        except ValueError as error:
            raise ForgeError("glab вернул не JSON") from error

    def open(self, branch: str, target: str, title: str, body: str) -> dict:
        """The open request of the branch; creates it when there is none."""
        found = self._api(f"merge_requests?state=opened&source_branch={quote(branch, safe='')}")
        if not found:
            found = [self._api("merge_requests", "-X", "POST", "-f", f"source_branch={branch}",
                               "-f", f"target_branch={target}", "-f", f"title={title}", "-f", f"description={body}",
                               "-F", "remove_source_branch=true", "-F", "squash=false")]
        return {"number": found[0]["iid"], "url": found[0]["web_url"]}

    def state(self, number: int) -> dict:
        """{"state": open|merged|closed, "problem": text or ""}."""
        item = self._api(f"merge_requests/{int(number)}")
        problem = ""
        if item.get("has_conflicts"):
            problem = "конфликт с основной веткой"
        elif (item.get("head_pipeline") or {}).get("status") == "failed":
            problem = f"CI не прошёл: {item['head_pipeline'].get('web_url', '')}".strip()
        return {"state": {"opened": "open", "locked": "open"}.get(item["state"], item["state"]), "problem": problem}
