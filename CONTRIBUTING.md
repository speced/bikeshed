Developing Bikeshed
===================

If you want to contribute back to Bikeshed,
first make a fork on GitHub,
then set up a local development environment using [`uv`](https://docs.astral.sh/uv/getting-started/installation/):

```bash
git clone https://github.com/<your-username>/bikeshed.git
cd bikeshed
uv sync
```

`uv sync` will automatically download a compatible Python if needed,
create a project-local `.venv`,
and install Bikeshed in editable mode along with all development and linting dependencies.
You can then invoke your local Bikeshed via `uv run bikeshed ...`
(or activate `.venv`, or run `uv tool install --editable .` to expose your local checkout globally as `bikeshed`).
This way your local changes will be reflected immediately,
making it easy to test.

See [my blog post on cleanly handling a fork](https://www.xanthir.com/b4hf0)
for guidance on how to fork responsibly
when you're making small changes to an active project;
you'll save yourself a lot of future pain
if you follow those steps.

Linting
-------

Bikeshed uses a number of services to lint its codebase.
If you don't run these beforehand,
your contributions might fail just due to violating the linting rules.

From the root directory of the project, run the `./lint` script,
which will sync the `uv` environment and invoke `ruff`, `black`, `mypy`, `deptry`, unit tests, `pylint`, and `check-manifest` in the correct way for you.
Fix anything that any of these are complaining about;
if they are all happy, you're good.

Testing
-------

Bikeshed has a decent suite of intentional tests,
and a comprehensive suite of real-world specs to test against,
which gives a reasonably good assurance that every codepath is exercised at least once.
We need to keep the tests green,
so running these before submitting a PR is important.

* `bikeshed test` will run the "fast" tests (unittests and manual, small specs; take just a few seconds),
    while `bikeshed test --all` will run the whole suite (takes a minute or two, depending on machine speed),
    giving you diffs where there's failures.

* `bikeshed test --rebase` will rebase all of the tests,
    replacing the `.html` files with their new forms,
    and the `.console.txt` files with the console output.
    This can be useful as a general testing strategy;
    git's diff can be easier to read than the simple one `bikeshed test` uses,
    and you might be even an even better diff pager than the default.
    (I highly recommend [using Delta](https://github.com/dandavison/delta)!)

    It's also necessary, however, to actually generate the new test expectations;
    the tests are generated with some special options
    that ensure they can be stably generated across different environments
    (omitting today's date, etc),
    and `bikeshed test --rebase` ensures these are all set up correctly.

* Plain `bikeshed test` defaults to running the Python unit tests (`tests/unit/`)
    and manually-written spec tests (`tests/manual/`),
    which are small and very fast,
    skipping all the real-world document tests,
    while `bikeshed test --rebase` defaults to rebasing all spec tests (`--manual --integration`).
    You can control which tests are run in several ways:

    * `--unit`, `--manual`, and `--integration` select individual test groups
        (`tests/unit/`, `tests/manual/`, and `tests/github/` respectively)
        and can be combined freely (e.g. `--unit --integration`).

    * `--all` is shorthand for `--unit --manual --integration`.

    * `--filter STR [STR ...]` runs any tests whose folder path, filename,
        or unit test module/class/method name contains any of the given substrings
        (case-insensitive; exact matches not required).
        When passed without a group flag, it searches all three groups.
        `--file` and `--folder` are accepted as legacy synonyms of `--filter`.

New behavior *must* be tested, ideally with a unittest, but using a manual test if that's either inconvenient,
or if the behavior crosses functions/stages and would benefit from being a full integration test.
Fixed bugs should also be tested to verify the bug is fixed and won't recur;
if the bug only showed up in the `--integration` tests,
then also write a unit or manual test that exercises it faster.


Managing Requirements
---------------------

Dependencies are declared in `pyproject.toml`
(runtime dependencies under `[project.dependencies]`,
development tools under `[dependency-groups]`)
and locked for development and CI in `uv.lock`.

If you add a new dependency, use `uv add <package>`
(or `uv add --dev <package>` for dev-only tools).
`pyproject.toml` sets `add-bounds = "major"` so `uv` automatically writes major-version bounds
(allowing patch/minor/wheel updates for downstream installs while blocking breaking major upgrades)
and updates `uv.lock` with exact locked versions for dev and CI.


Data and Boilerplate Channels
-----------------------------

Both [`speced/bikeshed-data`](https://github.com/speced/bikeshed-data) and [`speced/bikeshed-boilerplate`](https://github.com/speced/bikeshed-boilerplate) serve versioned channels driven by a `channels.kdl` file in their respective repositories.
In `speced/bikeshed-data`, legacy v1 (`data/`) remains git-committed (`mode="git"`, the default), while v2+ channels publish `manifest.kdl` and `data-v<N>.tar.gz` as rolling GitHub Releases (`mode="release"`) alongside prerelease timestamped snapshots retained for `retainDays` days (default `30`, plus we permanently retain the first snapshot of each month as a historical archive).
Each `channel` pins an exact `bikeshed` release and expected manifest version so new releases cannot accidentally break older installs:

```kdl
channel "data" manifest="data/manifest.txt" package="bikeshed==8.0.3" version=1 overlaySource=#true
channel "data-v2" manifest="manifest.kdl" package="bikeshed==9.0.0" version=2 mode="release" retainDays=30
```

* **Canonical static lists:** Hand-edited `languages.json` and `link-defaults.infotree` live under `source/` in `speced/bikeshed-data` (PR changes there, not under `bikeshed/spec-data/readonly/`).
* **Ordinary Bikeshed releases (no schema or updater changes):** No changes needed in either companion repo.
* **Non-breaking updater bugfix:** Publish the Bikeshed release, then bump `package="bikeshed==<version>"` on the matching channel line in `bikeshed-data/channels.kdl`.
* **Breaking `spec-data` schema change (`vN`):**
    1. Bump `DATA_FORMAT_VERSION` in `bikeshed/config/main.py` (which updates `Manifest.CURRENT_VERSION`, the remote `releases/download/data-v<N>/` URL, and the local writable `spec-data/v<N>` directory) and `version=<N>` in `bikeshed/spec-data/readonly/manifest.kdl`.
    2. Publish the Bikeshed release to PyPI.
    3. Append a `channel "data-v<N>" manifest="manifest.kdl" package="bikeshed==<version>" version=<N> mode="release" retainDays=30` line to `bikeshed-data/channels.kdl` and let the scheduled `update` workflow run (or trigger it via `workflow_dispatch`) to create and seed the `data-v<N>` release.
        *(To avoid a brief 404 window right after publishing, you can seed the `data-v<N>` release beforehand from an editable install with `python update.py --dir data-v<N> --expected-version <N> --mode release` in `bikeshed-data`.)*
* **Breaking boilerplate change (`boilerplate-vN/`):**
    1. Make a new `boilerplate-vN/` directory in `speced/bikeshed-boilerplate` and with the changed file structure.
    2. Add a corresponding `channel` entry pinned to the supporting Bikeshed release in `bikeshed-boilerplate/channels.kdl` and merge the generated manifest PR.
        *(Note: `Manifest.fromPath()` stamps Bikeshed's `DATA_FORMAT_VERSION`; if it differs from `BOILERPLATE_VERSION`, pass the manifest version explicitly.)*
    3. Bump `BOILERPLATE_VERSION` in `bikeshed/update/updateBoilerplates.py`, release Bikeshed, and update the pinned `package` on the matching `bikeshed-data/channels.kdl` channel so it pulls the new boilerplate version.
* **Reverting a bad data release:** Download `data-v<N>.tar.gz` and `manifest.kdl` from an earlier timestamped prerelease snapshot and re-upload them (tarball first) with `gh release upload data-v<N> ... --clobber` (disable the workflow or fix the root cause so the next scheduled run doesn't overwrite it).
* **Sunsetting an old channel:** Remove its line from `channels.kdl` and either replace its manifest (file on `main` for git channels, or the rolling release's `manifest.kdl` asset for release channels) with a stub (`manifest version=<N> sunset="Please upgrade Bikeshed." {}`) or delete the directory/release.
    Clients on Bikeshed v9+ exit cleanly with the upgrade notice without falling back to manual upstream updates.

