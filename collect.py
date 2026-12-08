#!/usr/bin/env python3
"""Update dependents.json: public GitHub repositories and Palomar registrations that use Tau Ceti.

GitHub code search is the only way to discover repositories that use a Lake package, and it is
neither complete nor repeatable: the same query can return different repositories on different
days. The ledger therefore only grows from search. A repository leaves the "active" set only when
a direct fetch shows its Lake files no longer mention Tau Ceti, or the repository is gone.

Each repository is classified once, from the Lake files on its default branch:

* ``dependency``: a lake-manifest.json, lakefile.toml or lakefile.lean names
  TauCetiProject/TauCeti (or its former name FormalFrontier/TauCeti) as a git package.
* ``vendored``: no such git dependency, but a lakefile builds a copy of the Tau Ceti sources
  (a library or package named TauCeti, or modules under TauCeti).

``added`` is the commit date of the earliest commit, among those touching the matching file, at
which the file already matches (binary search over that file's history, so a dependency that was
added, removed and re-added is dated by one of the additions).

File contents are read from raw.githubusercontent.com, which does not count against the REST API
rate limit. Code search costs one search request per result page (about 10 to 20 per run); each
newly discovered repository costs about 3 to 6 REST requests, once.

Stdlib only. Needs GITHUB_TOKEN (or GH_TOKEN) in the environment.
"""

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
UA = "TauCetiDependents-collector"

URL_RE = re.compile(r"(?i)(TauCetiProject|FormalFrontier)/TauCeti(?:\.git)?(?![A-Za-z0-9_.-])")
# Case-sensitive on purpose: "taucetiproject.org" cache endpoints are not uses of the library.
VENDOR_RE = re.compile(r"(?<![A-Za-z0-9_])(?:TauCeti|«TauCeti»)(?![A-Za-z0-9_])")
LAKE_FILE_RE = re.compile(r"(?:^|/)(lake-manifest\.json|lakefile\.toml|lakefile\.lean)$")

# Four queries, run in rotation. The broad lakefile queries also match the
# repository URL, so they cover the lakefile.toml and lakefile.lean dependency cases; the
# manifest queries catch repositories whose lakefile is absent or names the package differently.
# (`"import TauCeti" language:Lean` was tried and dropped: it matches every importing source file,
# costs many pages, and finds vendored copies the lakefile queries already find.)
SEARCHES = [
    '"TauCetiProject/TauCeti" filename:lake-manifest.json',
    '"FormalFrontier/TauCeti" filename:lake-manifest.json',
    "TauCeti filename:lakefile.toml",
    "TauCeti filename:lakefile.lean",
]
# The Actions token gets only a burst of two or three code-search requests before a lockout of
# about twelve minutes (HTTP 429 "try again in 7xx s"); a personal or app token does much better.
# Each run makes one query. The ledger's "search" record says which query and result page come
# next, so the queries take turns however many scheduled runs GitHub drops, and a query cut off
# by the rate limit resumes at the page it reached. Requests are paced, never sleep long, and
# searching stops after a fixed budget. The ledger only grows from search, so a repository a run
# misses is found by a later one.
SEARCH_INTERVAL = 20
MAX_RATE_LIMIT_SLEEP = 120
SEARCH_BUDGET = 25 * 60

# The project's own repositories are not downstream users.
EXCLUDED_OWNERS = {"taucetiproject"}
RECHECK_DAYS = 7
MAX_LAKE_FILES = 40
ROOT_LAKE_FILES = ("lake-manifest.json", "lakefile.toml", "lakefile.lean")
# Rejections recorded before inspection read the root Lake files and the search-hit paths directly
# (method 1) may be wrong for large repositories, so they are inspected again.
INSPECT_METHOD = 2


def log(msg):
    print(msg, file=sys.stderr, flush=True)


class GitHub:
    def __init__(self, token):
        self.token = token
        self.core_calls = 0
        self.search_calls = 0
        self.last_search = 0.0

    def _get(self, url, accept="application/vnd.github+json", auth=True, max_sleep=900):
        headers = {"User-Agent": UA, "Accept": accept}
        if auth:
            headers["Authorization"] = f"Bearer {self.token}"
        for attempt in range(6):
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    return resp.status, resp.read(), resp.headers
            except urllib.error.HTTPError as e:
                body = e.read()
                if e.code in (403, 429) and (e.headers.get("Retry-After")
                                             or e.headers.get("X-RateLimit-Remaining") == "0"):
                    reset = e.headers.get("X-RateLimit-Reset")
                    wait = int(e.headers.get("Retry-After") or 0) or (
                        max(5, int(reset) - int(time.time()) + 2) if reset else 60)
                    if wait > max_sleep:
                        return e.code, body, e.headers
                    log(f"rate limited on {url}; sleeping {wait}s")
                    time.sleep(wait)
                    continue
                if e.code >= 500:
                    time.sleep(2 ** attempt)
                    continue
                return e.code, body, e.headers
            except (urllib.error.URLError, TimeoutError) as e:
                log(f"network error on {url}: {e}; retrying")
                time.sleep(2 ** attempt)
        raise RuntimeError(f"giving up on {url}")

    def api(self, path):
        self.core_calls += 1
        status, body, _ = self._get(f"{API}/{path}")
        if status == 200:
            return json.loads(body)
        if status in (404, 409, 410, 451):
            return None
        raise RuntimeError(f"GET {path}: HTTP {status}: {body[:200]!r}")

    def raw(self, repo, ref, path):
        url = f"{RAW}/{repo}/{ref}/{urllib.parse.quote(path)}"
        status, body, _ = self._get(url, accept="*/*", auth=False)
        return body.decode("utf-8", "replace") if status == 200 else None

    def search_code(self, query, first_page=1):
        """(hits, next_page) for a code search query, starting at `first_page`.

        `hits` is a list of (repo, path) pairs (GitHub caps a query at 1000 results). `next_page`
        is None when the query finished; otherwise it is the page at which a request failed, and
        the hits from the pages before it are still returned."""
        hits = []
        for page in range(first_page, 11):
            delay = SEARCH_INTERVAL - (time.time() - self.last_search)
            if delay > 0:
                time.sleep(delay)
            self.last_search = time.time()
            self.search_calls += 1
            q = urllib.parse.urlencode({"q": query, "per_page": 100, "page": page})
            try:
                status, body, _ = self._get(f"{API}/search/code?{q}", max_sleep=MAX_RATE_LIMIT_SLEEP)
            except RuntimeError as e:
                log(f"warning: code search {query!r} page {page}: {e}")
                return hits, page
            if status == 401:  # an expired or revoked token: fail the job loudly
                raise RuntimeError(f"code search: HTTP 401: {body[:300]!r}")
            if status != 200:
                log(f"warning: code search {query!r} page {page}: HTTP {status}: {body[:300]!r}")
                return hits, page
            data = json.loads(body)
            items = data.get("items", [])
            hits += [(i["repository"]["full_name"], i["path"]) for i in items]
            if len(items) < 100 or page * 100 >= data.get("total_count", 0):
                break
        return hits, None


def strip_comments(text, path):
    if path.endswith(".toml"):
        return "\n".join(line.split("#", 1)[0] for line in text.splitlines())
    if path.endswith(".lean"):
        text = re.sub(r"/-.*?-/", "", text, flags=re.S)
        return "\n".join(line.split("--", 1)[0] for line in text.splitlines())
    return text


def manifest_dependency(text):
    try:
        manifest = json.loads(text)
    except ValueError:
        return False
    return any(URL_RE.search(p.get("url") or "") for p in manifest.get("packages", []))


def classify_file(text, path):
    """'dependency', 'vendored' or None for one Lake file's contents."""
    if text is None:
        return None
    if path.endswith("lake-manifest.json"):
        return "dependency" if manifest_dependency(text) else None
    code = strip_comments(text, path)
    if URL_RE.search(code):
        return "dependency"
    if VENDOR_RE.search(code):
        return "vendored"
    return None


RANK = {"dependency": 2, "vendored": 1, None: 0}


def inspect_repo(gh, repo, hint_paths=()):
    """Current state of a repository: metadata plus which Lake files use Tau Ceti and how.

    The root Lake files and `hint_paths` (code search hits, previously matching files) are always
    read. Other Lake files are found from the git tree. For large repositories GitHub truncates
    that tree, and at most MAX_LAKE_FILES files are read; in either case `complete` is False and
    a negative answer is not to be trusted."""
    meta = gh.api(f"repos/{repo}")
    if meta is None:
        return {"gone": True}
    full = meta["full_name"]
    info = {
        "gone": False,
        "repo": full,
        "fork": meta.get("fork", False),
        "private": meta.get("private", False),
        "archived": meta.get("archived", False),
        "stars": meta.get("stargazers_count", 0),
        "description": meta.get("description") or "",
        "default_branch": meta.get("default_branch"),
        "files": {},
    }
    branch = info["default_branch"]
    tree = gh.api(f"repos/{full}/git/trees/{urllib.parse.quote(branch)}?recursive=1") if branch else None
    tree_paths = [t["path"] for t in (tree or {}).get("tree", [])
                  if t.get("type") == "blob" and LAKE_FILE_RE.search(t["path"])]
    direct = list(ROOT_LAKE_FILES) + sorted(set(hint_paths) - set(ROOT_LAKE_FILES))
    rest = sorted(set(tree_paths) - set(direct), key=lambda p: (p.count("/"), p))
    paths = [p for p in direct + rest if LAKE_FILE_RE.search(p) and "/.lake/" not in "/" + p]
    # An empty repository (HTTP 409) has no tree; only truncation or the cap leaves files unread.
    info["complete"] = not (tree and tree.get("truncated", False)) and len(paths) <= MAX_LAKE_FILES
    paths = paths[:MAX_LAKE_FILES]
    for path in paths if branch else []:
        kind = classify_file(gh.raw(full, branch, path), path)
        if kind:
            info["files"][path] = kind
    kinds = set(info["files"].values())
    info["kind"] = "dependency" if "dependency" in kinds else ("vendored" if kinds else None)
    return info


def first_matching_commit(gh, repo, path, kind):
    """Commit date of the earliest commit touching `path` at which it already has `kind`."""
    commits = []
    for page in range(1, 31):
        batch = gh.api(f"repos/{repo}/commits?" + urllib.parse.urlencode(
            {"path": path, "per_page": 100, "page": page})) or []
        commits += batch
        if len(batch) < 100:
            break
    if not commits:
        return None
    commits.reverse()  # oldest first; the newest is known to match
    matches = lambda c: RANK[classify_file(gh.raw(repo, c["sha"], path), path)] >= RANK[kind]
    lo, hi = 0, len(commits) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if matches(commits[mid]):
            hi = mid
        else:
            lo = mid + 1
    c = commits[lo]["commit"]
    return (c.get("committer") or c.get("author") or {}).get("date")


def date_added(gh, info):
    kind = info["kind"]
    dates = [first_matching_commit(gh, info["repo"], path, kind)
             for path, k in info["files"].items() if k == kind]
    dates = [d for d in dates if d]
    return min(dates)[:10] if dates else None


PALOMAR = "https://data.palomar-registry.org"


def palomar_record(entry):
    """The ledger record for one Palomar entry version, or None if it does not use Tau Ceti."""
    deps = (entry.get("formalization") or {}).get("project_dependencies") or []
    if not any(x.get("name", "").lower() == "tauceti" or URL_RE.search(x.get("repository", "") + " ")
               for x in deps):
        return None
    return {
        "id": entry["id"],
        "version": entry.get("version", 0),
        "title": entry.get("title") or entry["id"],
        "registered": entry.get("first_registered_on"),
        "status": entry.get("status"),
        "authors": [a.get("name") for a in entry.get("authors", []) if a.get("name")],
    }


def update_palomar(gh, state):
    """Bring the Palomar part of the ledger up to date from the public CC0 data API.

    Entry versions are immutable, and the browse index gives each day's version count, so only
    days whose count changed since the last run are read again: a few requests a day.
    """
    def get(path):
        status, body, _ = gh._get(f"{PALOMAR}/{path}", accept="application/json", auth=False)
        if status != 200:
            raise RuntimeError(f"Palomar {path}: HTTP {status}")
        return json.loads(body)

    processed = state.setdefault("days_processed", {})
    by_id = {e["id"]: e for e in state.get("entries", [])}
    fetched = 0
    for year in get("browse/index.json")["years"]:
        for day in get(f"browse/{year['year']}.json")["days"]:
            if processed.get(day["day"]) == day["versions"]:
                continue
            for page in range(day["first_page"], day["last_page"] + 1):
                for item in get(f"browse/{day['day']}/{page}.json")["entries"]:
                    prior = by_id.get(item["id"])
                    if prior and prior["version"] >= item["version"]:
                        continue
                    record = palomar_record(get(item["path"]))
                    fetched += 1
                    if record:
                        by_id[item["id"]] = record
                    elif prior:  # a later version no longer uses Tau Ceti
                        by_id.pop(item["id"])
            processed[day["day"]] = day["versions"]
    state["entries"] = sorted(by_id.values(), key=lambda e: (e["registered"] or "", e["id"]))
    state["days_processed"] = dict(sorted(processed.items()))
    log(f"Palomar: {len(state['entries'])} entries use Tau Ceti; read {fetched} entry versions")
    return state


def today():
    return dt.datetime.now(dt.timezone.utc).date().isoformat()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--ledger", default="dependents.json")
    ap.add_argument("--skip-palomar", action="store_true")
    ap.add_argument("--candidates", help="extra 'owner/repo' lines to consider (seeding)")
    ap.add_argument("--skip-search", action="store_true", help="only recheck and process --candidates")
    ap.add_argument("--query", default="next",
                    help="'all', 'next' (the next query in the ledger's rotation), or an index into SEARCHES")
    args = ap.parse_args()

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        sys.exit("GITHUB_TOKEN or GH_TOKEN must be set")
    gh = GitHub(token)
    ledger_path = Path(args.ledger)
    ledger = json.loads(ledger_path.read_text()) if ledger_path.exists() else {}
    ledger.setdefault("schema", 1)
    repos = ledger.setdefault("repos", {})
    now = today()

    hint_paths = {}  # repo -> Lake file paths that code search matched
    search_failures = []
    if not args.skip_search:
        deadline = time.time() + SEARCH_BUDGET
        rotation = ledger.get("search") or {}
        if args.query == "all":
            queries = [(i, 1) for i in range(len(SEARCHES))]
        elif args.query == "next":
            queries = [(rotation.get("next", 0) % len(SEARCHES), rotation.get("page", 1))]
        else:
            queries = [(int(args.query), 1)]
        for i, first_page in queries:
            q = SEARCHES[i]
            if time.time() > deadline:
                log(f"warning: search budget spent; skipping {q!r}")
                search_failures.append(q)
                continue
            hits, next_page = gh.search_code(q, first_page)
            log(f"{q}: {len(hits)} hits from page {first_page}"
                + (f", stopped at page {next_page}" if next_page else ""))
            for r, path in hits:
                hint_paths.setdefault(r, set()).add(path)
            if next_page:
                search_failures.append(q)
            if args.query == "next":
                ledger["search"] = ({"next": i, "page": next_page} if next_page
                                    else {"next": (i + 1) % len(SEARCHES), "page": 1})
    candidates = set(hint_paths)
    if args.candidates:
        candidates |= {l.strip() for l in Path(args.candidates).read_text().splitlines() if l.strip()}
    rejected = ledger.setdefault("rejected", {})
    # Rejections from the older inspection method are checked again, whether or not search finds
    # the repository this run.
    candidates |= {r for r, v in rejected.items()
                   if v["reason"] == "no Lake file uses Tau Ceti" and v.get("method", 1) < INSPECT_METHOD}
    known_lower = {k.lower(): k for k in repos}
    candidates = {c for c in candidates if c.split("/")[0].lower() not in EXCLUDED_OWNERS}

    # Newly discovered repositories. Rejections are remembered so the same search hits do not
    # cost requests every day, and retried after RECHECK_DAYS in case the repository changes.
    stale_before = (dt.date.fromisoformat(now) - dt.timedelta(days=RECHECK_DAYS)).isoformat()
    rejected_lower = {k.lower(): v for k, v in rejected.items()}
    new = sorted(c for c in candidates if c.lower() not in known_lower)
    for repo in new:
        prior = rejected_lower.get(repo.lower())
        if prior and prior["checked"] > stale_before and not (
                prior["reason"] == "no Lake file uses Tau Ceti" and prior.get("method", 1) < INSPECT_METHOD):
            continue
        info = inspect_repo(gh, repo, hint_paths.get(repo, ()))
        if info["gone"]:
            reason = "gone"
        elif info["fork"]:
            reason = "fork"
        elif info["private"]:
            reason = "private"
        elif info["repo"].split("/")[0].lower() in EXCLUDED_OWNERS:
            reason = "project repository"
        elif not info["kind"] and not info["complete"]:
            # A truncated tree or the file cap may hide the Lake file that matched; do not remember
            # a rejection, so the repository is inspected again the next time search finds it.
            rejected.pop(repo, None)
            log(f"inconclusive (truncated tree or too many Lake files, no Tau Ceti in {repo}'s root or search-hit Lake files)")
            continue
        elif not info["kind"]:
            reason = "no Lake file uses Tau Ceti"
        else:
            reason = None
        if reason:
            rejected[repo] = {"checked": now, "reason": reason, "method": INSPECT_METHOD}
            continue
        if info["repo"] in repos:  # a renamed repository found under its old name
            rejected.pop(repo, None)
            continue
        added = date_added(gh, info) or now
        repos[info["repo"]] = {
            "kind": info["kind"],
            "files": info["files"],
            "added": added,
            "first_seen": now,
            "last_confirmed": now,
            "status": "active",
            "stars": info["stars"],
            "description": info["description"],
            "archived": info["archived"],
        }
        rejected.pop(repo, None)
        log(f"new {info['kind']}: {info['repo']} (added {added})")

    # Recheck the oldest confirmations so drops and renames are noticed within about a week.
    for repo in list(repos):
        entry = repos[repo]
        checked = entry.get("dropped_checked", "") if entry["status"] == "dropped" else entry["last_confirmed"]
        checked = max(checked, entry.get("inconclusive_checked", ""))
        if checked > stale_before:
            continue
        info = inspect_repo(gh, repo, entry.get("files", {}).keys())
        if not info["gone"] and not info.get("private") and not info["kind"] and not info["complete"]:
            log(f"inconclusive recheck (truncated tree or too many Lake files): {repo}; keeping it")
            entry["inconclusive_checked"] = now
            continue
        entry.pop("inconclusive_checked", None)
        if info["gone"] or info.get("private") or not info["kind"]:
            if entry["status"] != "dropped":
                entry["status"] = "dropped"
                entry["dropped_on"] = now
                log(f"dropped: {repo}")
            entry["dropped_checked"] = now
            continue
        if info["repo"] != repo:  # renamed
            repos[info["repo"]] = repos.pop(repo)
            entry = repos[info["repo"]]
        if entry["status"] == "dropped":
            entry["status"] = "active"
            entry.pop("dropped_on", None)
            entry.pop("dropped_checked", None)
        entry.update(kind=info["kind"], files=info["files"], last_confirmed=now,
                     stars=info["stars"], description=info["description"], archived=info["archived"])

    if not args.skip_palomar:
        try:
            ledger["palomar"] = update_palomar(gh, ledger.get("palomar") or {})
            ledger["palomar"]["checked"] = now
        except (RuntimeError, KeyError, ValueError) as e:
            log(f"warning: Palomar update failed, keeping the previous entries: {e}")

    ledger["updated"] = now
    ledger.pop("search_failures", None)
    ledger["repos"] = dict(sorted(repos.items(), key=lambda kv: kv[0].lower()))
    ledger["rejected"] = dict(sorted(rejected.items(), key=lambda kv: kv[0].lower()))
    ledger_path.write_text(json.dumps(ledger, indent=1, ensure_ascii=False) + "\n")
    active = [r for r in repos.values() if r["status"] == "active"]
    log(f"{len(active)} active ({sum(r['kind'] == 'dependency' for r in active)} dependency), "
        f"{len(new)} candidates new this run, {gh.search_calls} search and {gh.core_calls} REST calls")
    if search_failures:
        log("::warning::code search failed for " + ", ".join(search_failures)
            + "; a later run retries it")


if __name__ == "__main__":
    main()
