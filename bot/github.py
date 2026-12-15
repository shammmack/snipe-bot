"""Saves the product list into the GitHub repo, on its own branch.

It never writes to the branch Railway deploys from (main): every commit there would restart the bot.
Needs a GitHub token that can write the repo's contents (GITHUB_TOKEN) and the repo name (GITHUB_REPO).
"""
from __future__ import annotations

import base64
import logging

import requests

log = logging.getLogger(__name__)
API = "https://api.github.com"


class GitHubError(Exception):
    pass


class GitHubFile:
    def __init__(self, token: str, repo: str, branch: str, path: str, session=None):
        if branch in ("main", "master"):
            raise ValueError("Don't save the product list to main: every commit would redeploy the bot")
        self.repo, self.branch, self.path = repo, branch, path
        self.session = session or requests.Session()
        self.headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28"}

    def _call(self, method: str, path: str, extra_headers: dict | None = None, **kwargs):
        headers = {**self.headers, **(extra_headers or {})}
        r = self.session.request(method, f"{API}/repos/{self.repo}{path}", headers=headers, timeout=60, **kwargs)
        if r.status_code == 401:
            raise GitHubError("GitHub says the token is wrong or expired (401): make a new one and paste it "
                              "into GITHUB_TOKEN")
        if r.status_code == 403:
            raise GitHubError(f"GitHub refused (403): the token can see {self.repo} but needs "
                              f"'Contents: Read and write'. {r.text[:150]}")
        return r

    def _ensure_branch(self) -> None:
        if self._call("GET", f"/branches/{self.branch}").status_code == 200:
            return
        repo = self._call("GET", "")
        if repo.status_code != 200:
            raise GitHubError(f"Can't find the repo {self.repo} ({repo.status_code}): check GITHUB_REPO is "
                              f"owner/name, and that the token's Repository access includes it")
        default = repo.json()["default_branch"]
        ref = self._call("GET", f"/git/ref/heads/{default}")
        if ref.status_code != 200:
            raise GitHubError(f"Can't read {default} ({ref.status_code})")
        made = self._call("POST", "/git/refs", json={"ref": f"refs/heads/{self.branch}",
                                                     "sha": ref.json()["object"]["sha"]})
        if made.status_code not in (201, 422):  # 422: created meanwhile
            raise GitHubError(f"Couldn't create the {self.branch} branch ({made.status_code}): {made.text[:150]}")
        log.info("Created the %s branch for the product list", self.branch)

    def read(self) -> bytes | None:
        """The file's current contents, or None if the branch or file doesn't exist yet."""
        r = self._call("GET", f"/contents/{self.path}", params={"ref": self.branch},
                       extra_headers={"Accept": "application/vnd.github.raw+json"})
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise GitHubError(f"Couldn't read {self.path} ({r.status_code}): {r.text[:150]}")
        return r.content

    def write(self, data: bytes, message: str) -> bool:
        """Saves the file. Returns False if it was already identical (nothing committed)."""
        self._ensure_branch()
        current = self._call("GET", f"/contents/{self.path}", params={"ref": self.branch})
        body = {"message": message, "branch": self.branch, "content": base64.b64encode(data).decode()}
        if current.status_code == 200:
            info = current.json()
            if info.get("content") and base64.b64decode(info["content"]) == data:
                return False
            body["sha"] = info["sha"]
        elif current.status_code != 404:
            raise GitHubError(f"Couldn't read {self.path} ({current.status_code}): {current.text[:150]}")
        put = self._call("PUT", f"/contents/{self.path}", json=body)
        if put.status_code not in (200, 201):
            raise GitHubError(f"Couldn't save {self.path} ({put.status_code}): {put.text[:150]}")
        return True
