# TauCetiDependents

Who uses [Tau Ceti](https://github.com/TauCetiProject/TauCeti)? This repository keeps the record
behind the "Who uses Tau Ceti?" chart on the
[Tau Ceti growth page](https://taucetiproject.org/growth.html), and the
[full list](https://taucetiproject.org/users.html) it links to.

- `dependents.json` is the ledger: every public GitHub repository found using Tau Ceti, with how it
  uses it, when it started, and whether it still does; plus the Palomar registrations that build
  against Tau Ceti.
- `collect.py` updates the ledger. `render.py` draws `site/dependents.svg` and
  `site/dependents.html` from it, in the shared chart style from TauCetiTools.
- `.github/workflows/collect.yml` runs both hourly and commits any change; each run makes the
  next of the four code searches in a rotation kept in the ledger, so the searches take turns
  even when GitHub skips scheduled runs. It uses the `DEPENDENTS_SEARCH_TOKEN` secret, when set,
  instead of the Actions token, which is locked out of code search after two or three requests. The taucetiproject.org build (TauCetiProject/TauCetiWebsite) reads
  `dependents.json` on each three-hourly deploy and draws the chart and list itself; the rendered
  files in `site/` are a standalone preview.

## How repositories are found and classified

GitHub's dependency graph does not understand Lake, so discovery uses code search for
`TauCetiProject/TauCeti` and its former name `FormalFrontier/TauCeti` in `lake-manifest.json`,
and for `TauCeti` in `lakefile.toml` and `lakefile.lean`. Each candidate's Lake files on its
default branch are then read directly: the root `lake-manifest.json`, `lakefile.toml` and
`lakefile.lean`, the files the search matched, and other Lake files from the git tree. GitHub
truncates the tree of large repositories, so a repository whose truncated tree shows no use of
Tau Ceti is not recorded as rejected, and an existing entry is not dropped on that evidence.

- **git dependency**: a Lake file names the Tau Ceti repository as a git package;
- **vendored copy**: no such dependency, but a lakefile builds a copy of the Tau Ceti sources.

Forks, private repositories and the project's own repositories are excluded. The start date is the
commit date at which the repository's matching Lake file first used Tau Ceti.

Code search only covers default branches, skips most forks, and returns different results from
day to day, so the counts are a lower bound. Because of that variability the ledger is never
rebuilt from search: a repository is only marked as no longer using Tau Ceti when a direct check
(about weekly) shows its Lake files no longer do, or that it is gone.

## Running locally

```sh
GITHUB_TOKEN=$(gh auth token) python3 collect.py
python3 render.py --chart-style-dir ../TauCetiTools/tauceti_tools/assets/scripts
```

A run costs one to ten code-search requests (`--query all` runs every query). A query cut off
by the rate limit keeps the pages it got and resumes at that page on the following run. Each
run also costs a few REST requests per newly found repository and two per repository
rechecked; file contents come from raw.githubusercontent.com.

Palomar registrations come from the registry's public CC0 data API
(<https://data.palomar-registry.org>). Entry versions never change, and the browse index gives
each day's version count, so a run only reads the days whose count changed since the last one.
