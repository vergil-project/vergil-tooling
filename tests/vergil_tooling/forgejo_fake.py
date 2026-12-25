"""A recorded-response fake of the Forgejo v1 API, served over real local HTTP.

Only the endpoints ``lib.forgejo`` uses. State is in memory; every request is
recorded in ``requests`` as ``(method, path, authorization, json_body)`` so a
test can assert what was sent, what was not, and how many times.
"""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import unquote_plus

OWNER = "org"
REPO = "repo"
# The server's cap on ``limit``: Forgejo 17 answers at most this many rows a page.
SERVER_LIMIT_CAP = 50
# The review states that have no comment row on Forgejo 17 (see ``ForgeFake.add_review``).
_UNPUBLISHED = ("PENDING", "REQUEST_REVIEW")


class ForgeFake:
    """An HTTP server holding a few issues, comments, labels and dependencies.

    A paged list answers ``limit`` capped at :attr:`max_limit` and, unless
    :attr:`send_total` is off, an ``X-Total-Count`` header of the full row count
    (:attr:`total_override`, when set, is sent instead, whatever the rows say).
    """

    def __init__(self) -> None:
        self.issues: dict[int, dict[str, Any]] = {}
        self.comments: dict[int, list[dict[str, Any]]] = {}
        self.reviews: dict[int, list[dict[str, Any]]] = {}
        self.labels: dict[str, int] = {}
        self.deps: dict[int, list[int]] = {}
        self.requests: list[tuple[str, str, str, Any]] = []
        self.pulls: dict[int, dict[str, Any]] = {}
        self.forced: dict[tuple[str, str], tuple[int, Any]] = {}
        self.redirect_to = ""  # where a forced 3xx points
        self.max_limit = SERVER_LIMIT_CAP
        self.send_total = True
        self.total_override: str | None = None
        self._total: int | None = None  # the row count of the paged list just answered
        self.login = "agent"  # the authenticated account: its ``GET /user`` and its comments
        self._next_number = 100
        self._next_comment = 1
        self._next_review = 1
        self._server = HTTPServer(("127.0.0.1", 0), self._handler())
        self.origin = f"http://127.0.0.1:{self._server.server_port}/"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> ForgeFake:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()

    # -- model -------------------------------------------------------------

    def add_label(self, name: str) -> None:
        """Make *name* a label of the repo, as a create would; an add of it then lands."""
        self.labels.setdefault(name, len(self.labels) + 1)

    def add_issue(
        self,
        number: int,
        *,
        title: str = "t",
        body: str = "",
        state: str = "open",
        labels: tuple[str, ...] = (),
        author: str = "agent",
        original_author: str = "",
        pull: bool = False,
        repo: str = REPO,
        created_at: str = "",
    ) -> None:
        for name in labels:
            self.labels.setdefault(name, len(self.labels) + 1)
        self.issues[number] = {
            "number": number,
            "title": title,
            "body": body,
            "state": state,
            "labels": [{"name": n, "id": self.labels[n]} for n in labels],
            "user": {"login": author},
            "original_author": original_author,
            "created_at": created_at,
            "comments": self._comment_rows(number),
            "pull_request": {"merged": False} if pull else None,
            "repository": {"name": repo, "owner": OWNER, "full_name": f"{OWNER}/{repo}"},
        }

    def add_pull(  # noqa: PLR0913
        self,
        number: int,
        *,
        head: str,
        base: str = "develop",
        state: str = "open",
        title: str = "t",
        author: str = "agent",
        head_sha: str = "",
        merged: bool = False,
        merge_sha: str | None = None,
        same_repo: bool = True,
        created_at: str = "2026-01-01T00:00:00Z",
        body: str = "",
    ) -> None:
        """Add PR *number*; the row is the forge's shape (state ``open`` or ``closed``).

        *head_sha* defaults to the PR number, written in hex to forty digits. A fork
        (``same_repo=False``) has a head repository other than the base's. *body* is
        the PR's description, served as the row's ``body``.
        """
        head_repo = f"{OWNER}/{REPO}" if same_repo else f"fork-owner/{REPO}"
        self.pulls[number] = {
            "number": number,
            "state": state,
            "title": title,
            "html_url": f"{self.origin}{OWNER}/{REPO}/pulls/{number}",
            "head": {
                "ref": head,
                "sha": head_sha or f"{number:040x}",
                "repo": {"full_name": head_repo},
            },
            "base": {"ref": base, "repo": {"full_name": f"{OWNER}/{REPO}"}},
            "merged": merged,
            "merge_commit_sha": merge_sha,
            "user": {"login": author},
            "created_at": created_at,
            "body": body,
        }

    def merge_pull(self, number: int, *, merge_sha: str = "f" * 40) -> None:
        """Merge PR *number*: it is ``closed`` with ``merged`` true and a merge commit."""
        self.pulls[number].update(state="closed", merged=True, merge_commit_sha=merge_sha)

    def close_pull(self, number: int) -> None:
        """Close PR *number* without a merge."""
        self.pulls[number].update(state="closed", merged=False, merge_commit_sha=None)

    def add_comment(  # noqa: PLR0913
        self,
        number: int,
        body: str,
        *,
        author: str,
        original_author: str = "",
        created_at: str = "",
    ) -> int:
        comment_id = self._next_comment
        self._next_comment += 1
        self.comments.setdefault(number, []).append(
            {
                "id": comment_id,
                "body": body,
                "user": {"login": author},
                "original_author": original_author,
                "created_at": created_at,
            }
        )
        if number in self.issues:
            self.issues[number]["comments"] = self._comment_rows(number)
        return comment_id

    def add_review(
        self,
        number: int,
        *,
        state: str = "COMMENT",
        body: str = "",
        author: str = "agent",
    ) -> int:
        """Add a review of PR *number* in *state*; return its id.

        As on Forgejo 17, only a published review (any state but ``PENDING`` and
        ``REQUEST_REVIEW``) has a comment row, so only it moves the issue's ``comments``
        count (:meth:`_comment_rows`). The comments route never lists a review.
        """
        review_id = self._next_review
        self._next_review += 1
        self.reviews.setdefault(number, []).append(
            {"id": review_id, "state": state, "body": body, "user": {"login": author}}
        )
        if number in self.issues:
            self.issues[number]["comments"] = self._comment_rows(number)
        return review_id

    def _comment_rows(self, number: int) -> int:
        """The issue's ``comments`` count: its comment rows, and one per published review."""
        published = [r for r in self.reviews.get(number, []) if r["state"] not in _UNPUBLISHED]
        return len(self.comments.get(number, [])) + len(published)

    def force(self, method: str, path: str, status: int, body: Any = None) -> None:
        """Answer *method* *path* with *status* and *body*, whatever the model says."""
        self.forced[(method, path)] = (status, body)

    def calls(self, method: str | None = None) -> list[tuple[str, str, str, Any]]:
        return [r for r in self.requests if method is None or r[0] == method]

    # -- http --------------------------------------------------------------

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002, ARG002
                return

            def _go(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                payload = json.loads(raw) if raw else None
                path = self.path
                fake.requests.append(
                    (self.command, path, self.headers.get("Authorization", ""), payload)
                )
                forced = fake.forced.get((self.command, path.split("?")[0]))
                fake._total = None
                status, out = forced if forced else fake._route(self.command, path, payload)
                if isinstance(out, bytes):  # a raw body, for a response that is not JSON
                    data = out
                else:
                    data = b"" if out is None else json.dumps(out).encode()
                self.send_response(status)
                if 300 <= status < 400:  # noqa: PLR2004
                    self.send_header("Location", fake.redirect_to)
                if fake._total is not None and fake.send_total:
                    count = fake._total if fake.total_override is None else fake.total_override
                    self.send_header("X-Total-Count", str(count))
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PATCH = do_DELETE = _go  # noqa: N815

        return Handler

    def _route(self, method: str, raw_path: str, payload: Any) -> tuple[int, Any]:  # noqa: C901, PLR0911, PLR0912
        path, _, query = raw_path.partition("?")
        params = {
            key: unquote_plus(value)
            for key, _, value in (p.partition("=") for p in query.split("&") if p)
        }
        if path == "/api/v1/user" and method == "GET":
            return 200, {"login": self.login}
        found = re.match(r"/api/v1/repos/([^/]+)/([^/]+)(?:/|$)", path)
        owner, repo = (found.group(1), found.group(2)) if found else (OWNER, REPO)
        base = f"/api/v1/repos/{owner}/{repo}"
        if path == base and method == "GET":  # the repo read: every repo the fake names is visible
            return 200, {"name": repo, "full_name": f"{owner}/{repo}"}
        if owner.lower() != OWNER.lower():  # Forgejo owners match case-insensitively
            return 404, {"message": "not found"}
        if path == f"{base}/issues" and method == "POST":
            number = self._next_number
            self._next_number += 1
            self.add_issue(number, title=payload["title"], body=payload["body"], repo=repo)
            return 201, self.issues[number]
        if path == f"{base}/issues" and method == "GET":
            return 200, self._page(self._listed(repo, params), params)
        if path == f"{base}/pulls" and method == "POST":
            number = self._next_number
            self._next_number += 1
            self.add_pull(number, head=payload["head"], base=payload["base"])
            self.pulls[number]["title"] = payload["title"]
            self.pulls[number]["body"] = payload["body"]
            return 201, self.pulls[number]
        if path == f"{base}/pulls" and method == "GET":
            wanted = params.get("state", "open")  # Forgejo also takes state=all
            rows = [p for p in self.pulls.values() if wanted in ("all", p["state"])]
            return 200, self._page(rows, params)
        found_pull = re.fullmatch(rf"{re.escape(base)}/pulls/(\d+)", path)
        if found_pull is not None and method == "GET":
            pull = self.pulls.get(int(found_pull.group(1)))
            return (200, pull) if pull is not None else (404, {"message": "not found"})
        found_reviews = re.fullmatch(rf"{re.escape(base)}/pulls/(\d+)/reviews", path)
        if found_reviews is not None and method == "GET":
            number = int(found_reviews.group(1))
            if number not in self.issues:
                return 404, {"message": "not found"}
            return 200, self._page(self.reviews.get(number, []), params)
        if path == f"{base}/labels" and method == "GET":
            rows = [{"id": i, "name": n} for n, i in self.labels.items()]
            return 200, self._page(rows, params)
        if path == f"{base}/labels" and method == "POST":
            name = payload["name"]
            if name in self.labels:
                return 409, {"message": "label already exists"}
            self.labels[name] = len(self.labels) + 1
            return 201, {"id": self.labels[name], "name": name}
        m = re.fullmatch(rf"{re.escape(base)}/issues/(\d+)(?:/(\w+)(?:/(.+))?)?", path)
        if m is None:
            return 404, {"message": "not found"}
        number, sub, tail = int(m.group(1)), m.group(2), m.group(3)
        issue = self.issues.get(number)
        if issue is None or issue["repository"]["name"] != repo:
            return 404, {"message": "issue does not exist"}
        if sub is None and method == "GET":
            return 200, issue
        if sub is None and method == "PATCH":
            blockers = [d for d in self.deps.get(number, []) if self.issues[d]["state"] == "open"]
            if payload.get("state") == "closed" and blockers:
                return 412, {"message": "blocked by open dependencies"}
            for key in ("state", "title", "body"):  # a PATCH carries any of these, or only some
                if key in payload:
                    issue[key] = payload[key]
            return 201, issue
        if sub == "comments" and method == "GET":  # Forgejo 17 ignores page/limit here
            return 200, self.comments.get(number, [])
        if sub == "comments" and method == "POST":
            comment_id = self.add_comment(number, payload["body"], author=self.login)
            return 201, {"id": comment_id}
        if sub == "labels" and method == "POST":
            # Forgejo 17 drops a name no label of the repo has, with a 200 and no error;
            # the 200 body is the issue's full label list after the add.
            for name in payload["labels"]:
                if name not in self.labels:
                    continue
                if all(x["name"] != name for x in issue["labels"]):
                    issue["labels"].append({"name": name, "id": self.labels[name]})
            return 200, issue["labels"]
        if sub == "labels" and method == "DELETE" and tail is not None:
            issue["labels"] = [x for x in issue["labels"] if x["id"] != int(tail)]
            return 204, None
        if sub == "dependencies":
            return self._deps(method, number, payload, params)
        if sub == "blocks" and method == "GET":
            rows = [self.issues[n] for n, ds in self.deps.items() if number in ds]
            return 200, self._page(rows, params)
        return 404, {"message": "not found"}

    def _listed(self, repo: str, params: dict[str, str]) -> list[dict[str, Any]]:
        """The issues of *repo* a list read asks for: its ``state``, ``type``, ``labels`` and ``q``.

        ``labels`` is comma-separated names, each of which the issue must carry; ``q`` is a
        case-insensitive substring of the title or the body.
        """
        state, kind = params.get("state", "open"), params.get("type", "")
        wanted = [name for name in params.get("labels", "").split(",") if name]
        query = params.get("q", "").lower()
        return [
            row
            for row in self.issues.values()
            if row["repository"]["name"] == repo
            and state in ("all", row["state"])
            and kind in ("", "pulls" if row["pull_request"] else "issues")
            and all(name in {x["name"] for x in row["labels"]} for name in wanted)
            and (not query or query in f"{row['title']}\n{row['body'] or ''}".lower())
        ]

    def _deps(
        self, method: str, number: int, payload: Any, params: dict[str, str]
    ) -> tuple[int, Any]:
        if method == "GET":
            rows = [self.issues[d] for d in self.deps.get(number, [])]
            return 200, self._page(rows, params)
        target = int(payload["index"])
        if method == "POST":
            self.deps.setdefault(number, []).append(target)
            return 201, self.issues[number]
        self.deps[number].remove(target)
        return 201, self.issues[number]

    def _page(self, rows: list[Any], params: dict[str, str]) -> list[Any]:
        if "page" not in params:
            return rows
        self._total = len(rows)
        limit = min(int(params["limit"]), self.max_limit)
        start = (int(params["page"]) - 1) * limit
        return rows[start : start + limit]
