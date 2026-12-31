# MergeGuard

<img width="1874" height="975" alt="image" src="https://github.com/user-attachments/assets/e625a89e-3026-4873-8cd0-41bc84adb3c2" />


<img width="1530" height="560" alt="mergeguard-img" src="https://github.com/user-attachments/assets/e2bf9a48-c56e-4692-98e5-ced0cf2df3da" />



Static regression analyzer for Laravel pull requests. It compares two branches and reports code
**elsewhere in the application** that the change may break. No paid services or AI.

## Requirements

- Python 3.11+, Git, PHP 8.2+ CLI with the tokenizer extension
- Composer (only for the optional nikic/PHP-Parser and PHPStan tools)

## Setup

```bash
cd mergeguard
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Optional: nikic/PHP-Parser and PHPStan. This installs into MergeGuard, not your project.
composer install --working-dir=php-tools
python -m pytest          # run again after this: enables the parser parity test
```

## Usage

Run from the `mergeguard` directory.

```bash
git -C /path/to/laravel-project fetch        # optional for CLI use; CLI analysis never fetches
python -m mergeguard analyze /path/to/laravel-project \
    --base main --target feature/example --output ./mergeguard-report
```

This writes `report.md` and `report.json`. The output directory must be outside the analyzed repository.

| Option | Meaning |
|---|---|
| `--parser auto\|nikic\|tokenizer` | `auto` uses nikic if installed |
| `--no-phpstan` | skip PHPStan |
| `--fail-on high` | exit 1 if any finding is that severe or worse (for CI) |

Exit codes: 0 done, 1 `--fail-on` matched, 2 error.

For a GitHub pull request: `git fetch origin pull/123/head:pr-123`, then `--base origin/main --target pr-123`.
The comparison starts at the merge base, as GitHub's PR diff does.

## API

```bash
MERGEGUARD_ALLOWED_ROOTS=/path/to/projects uvicorn mergeguard.api:app --host 127.0.0.1 --port 8000

curl http://127.0.0.1:8000/health
curl -X POST http://127.0.0.1:8000/analyze -H 'Content-Type: application/json' \
  -d '{"repository_path":"/path/to/projects/app","base_branch":"main","target_branch":"feature/example"}'
```

The response is the JSON report plus `report_markdown` and `report_files`. `repository_path` can be a
local checkout path or a public HTTPS GitHub/GitLab repository URL. For a URL, MergeGuard clones a
temporary bare copy to read the requested branches, then removes it after analysis. Private repositories
and other Git hosts are not supported by URL.

## Dashboard

Before starting, update the existing `gitmergeguard` database once with [`database/setup_history.sql`](database/setup_history.sql). The supplied `history` table has a unique `user_id` and cannot save multiple analyses per account; it also has no field for the report contents. The script removes that uniqueness, makes the history ID auto-increment, and adds `report_json`.

Set the connection values in your shell (or your normal local environment file):

```powershell
$env:MERGEGUARD_DB_HOST = "127.0.0.1"
$env:MERGEGUARD_DB_PORT = "3306"
$env:MERGEGUARD_DB_NAME = "gitmergeguard"
$env:MERGEGUARD_DB_USER = "root"
$env:MERGEGUARD_DB_PASSWORD = "your-local-mysql-password"
$env:MERGEGUARD_SESSION_SECRET = "replace-with-a-long-random-secret"
uvicorn mergeguard.api:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/register` to create the first account. Passwords are stored as bcrypt hashes in `user.pswd`. The integer `activity_log.desrciption` stores event codes: 1 registration, 2 login, 3 logout, 4 analysis.

Open `http://127.0.0.1:8000/` while the local API server is running. The dashboard lets you enter a local
repository path or public GitHub/GitLab URL and two branch names, run the analysis, and review findings
in one page. Each finding shows where it was triggered and where it affects code, with a copy button;
you can also copy or download the full report. For a private company repository, use a local clone and
click **Fetch origin branches**. Git uses the credentials already configured for the account running the
API server; the button updates origin's remote-tracking branch refs, prunes refs deleted on origin, and lists them in the base/target
fields. If authentication prevents a refresh, it offers the cached `origin/*` refs with a stale-data warning. Check **Include uncommitted changes from this local checkout** to analyze staged, unstaged and non-ignored untracked changes; the checkout must be on the selected target branch. Branch comparisons otherwise use committed Git history. The **History** page saves analysis summaries, findings and warnings to the MySQL `history` table, scoped to the signed-in user. **+ New** returns to a fresh analysis. Expand **Activity log** to see browser request details
and copy them when reporting a problem. The API server prints analysis start, clone, completion and
failure details to its terminal. Keep
`MERGEGUARD_ALLOWED_ROOTS` configured to limit which repositories the dashboard can analyze.

The dashboard separates **problems found** from **files checked** and **files not checked**. A file can be marked not checked when it conflicts with the latest base, cannot be read, or is outside current PHP analysis coverage. Review the reason and file diff before treating a report with zero problems as complete.

Sessions use a signed, HTTP-only cookie. Keep the API on localhost and set a stable, private `MERGEGUARD_SESSION_SECRET`. Without `MERGEGUARD_ALLOWED_ROOTS`, a signed-in user can analyze any Git repository the server user can read.

| Variable | Purpose |
|---|---|
| `MERGEGUARD_ALLOWED_ROOTS` | permitted repository parent directories (`:` separated) |
| `MERGEGUARD_OUTPUT_DIR` | where API reports are saved |
| `MERGEGUARD_ALLOWED_HOSTS` | accepted Host headers (default `127.0.0.1,localhost`) |
| `MERGEGUARD_PHP` | PHP binary |
| `MERGEGUARD_PARSER` | `nikic` or `tokenizer` |
| `MERGEGUARD_PHPSTAN` | path to a PHPStan you trust |
| `MERGEGUARD_DB_HOST`, `MERGEGUARD_DB_PORT`, `MERGEGUARD_DB_NAME`, `MERGEGUARD_DB_USER`, `MERGEGUARD_DB_PASSWORD` | MySQL connection for `gitmergeguard` |
| `MERGEGUARD_SESSION_SECRET` | stable secret used to sign login session cookies |
| `MERGEGUARD_COOKIE_HTTPS_ONLY` | set to `true` when serving over HTTPS |

## Demo

```bash
python scripts/make_sample_repo.py /tmp/sample-app
python -m mergeguard analyze /tmp/sample-app --base main --target feature/example --output ./demo-output
```

`main` has `User::orders()` as `hasMany`; `feature/example` changes it to `hasOne`. Expected: six `MG001`
findings (`count()`, `sum()`, a `foreach` over an assigned variable, `OrderResource::collection`, Blade
`isEmpty()` and `@foreach`). `Supplier::orders` and `$user->orders()->latest()` are not reported.

The sample contains only the files needed for analysis. It is not a bootable Laravel application.

## Tests

```bash
python -m pytest
```

## Rules

| ID | Detects |
|---|---|
| MG000 | PHP syntax or compile errors in changed files |
| MG001 | relationship changed between single and collection |
| MG002 | relationship removed or renamed but still used |
| MG003 | relationship type, keys or target changed |
| MG010 | route points at a missing controller or method |
| MG011 | public controller method removed, no reference found |
| MG012 / MG013 | removed or renamed method still called / new required parameter |
| MG014 | removed or renamed class still referenced |
| MG020 / MG021 / MG022 | route name still used / URI or verb removed / middleware removed |
| MG030–MG033 | `$fillable`, `$guarded`, casts, `$hidden` |
| MG040 / MG042 | dangerous migration operation / existing migration edited |
| MG050–MG053 | validation rule removed, loosened, tightened, new required field |
| MG090 | new PHPStan error |

**confirmed_error** means the failure follows from the code. **potential_risk** depends on runtime data or
an inferred type. **Confidence** is `high` when the object's type comes from the code, `medium` when guessed
from a name such as `$user` in a Blade view, `low` when weaker still.

## How it stays safe

- Branch contents are read from Git objects. Nothing is checked out. Analysis does not write to the repository.
- The dashboard only fetches when you click **Fetch origin branches**. That action updates Git's object store
  and `origin/*` tracking refs (including pruning deleted origin branches); it does not alter the working tree
  or local branch pointers.
- External diff, textconv, hooks and fsmonitor are disabled for Git commands. Analysis does not access the network.
- PHP code is only tokenized, parsed or linted (`php -l`), never run.
- The project's `vendor/`, `phpstan.neon` and Larastan are never used, because they execute project code.

This is not a sandbox. For repositories from strangers, run MergeGuard in a container with no network and
the repository mounted read-only.

## Limitations

A report with no findings does **not** mean a pull request is safe.

- Type inference is lightweight. Missed: data passed from a controller into a view (`compact('orders')`),
  data passed between methods, dynamic property or method names, container resolution, macros.
- Blade support covers echoes, common directives, `@php` blocks and `:bound` attributes on `<x-...>` tags.
  Vue, Livewire templates and JavaScript API clients are not analyzed.
- Only `app/`, `routes/`, `resources/views/`, `database/`, `config/`, `tests/` and `bootstrap/app.php` are read.
- Route prefixes set in `bootstrap/app.php` or a service provider (such as `/api`) are not applied.
- Larastan is **not** integrated. PHPStan runs without `vendor/`, so it adds little on framework code.
- Speed: a synthetic 1,501-file repository with heavy relationship use took about 35 seconds.

## Verification status of this version

Tested with Python 3.13, PHP 8.3, Git 2.43 on Linux. Your stated PHP 8.2 and Python 3.11 were not run.
When the host PHP is newer than the project's, newer syntax is not reported as an error.

Not run, because the packages could not be downloaded in the build environment:

- **nikic/PHP-Parser backend** (`mergeguard/php/nikic.php`): passes `php -l` only. All results so far come
  from the built-in tokenizer backend. After `composer install`, run `python -m pytest`; until the parity
  test and demo pass, use `--parser tokenizer`.
- **FastAPI**: the HTTP test ran against the Starlette fallback in `api.py`. It runs against FastAPI once installed.
- **Real PHPStan**: only the wrapper was tested, using a stand-in script.

## Layout

```
mergeguard/   gitrepo.py  project.py  php/  index.py  rules/  engine.py  report.py  api.py
php-tools/    composer.json for optional PHP tools
samples/      sample Laravel 11 files
scripts/      make_sample_repo.py
tests/
```
