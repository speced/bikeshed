Bikeshed Testing
================

This is Bikeshed's test suite, consisting of Python unit tests and end-to-end integration tests.
Run the testsuite with `bikeshed test`.

The `unit/` folder contains fast Python `unittest` modules exercising core subsystems
directly (DOM tree/index invariants, CSS selectors, treebuilder, serializer, parser,
config/refs/metadata helpers, and lifecycle/lint passes).
Select with `--unit` (or run directly via `python3 -m unittest discover -s tests/unit`).

The `manual/` folder contains hand-written tiny specs,
designed to exercise one feature.
Select with `--manual`.
Together with `unit/`, these are what's run by default with `bikeshed test`,
as they're very fast.

The `github/` folder contains real-world specs
sourced from several standards orgs (mostly the W3C).
Select with `--integration`.

The group flags (`--unit`, `--manual`, `--integration`) can be combined freely
(for example, `--unit --integration`), or use `--all` as shorthand for all three.

You can run individual tests or groups of tests with `--filter STR [STR ...]`
(or its legacy synonyms `--file` and `--folder`), which does a case-insensitive
substring match across folder paths, filenames, and unit test module/class/method names.
When `--filter` is passed without a group flag, it searches all three groups;
combine with `--unit`, `--manual`, and/or `--integration` to narrow the scope.

Judging Tests
-------------

As these are integration tests,
correctness is verified just by processing `TESTNAME.bs`,
and comparing the serialized output to a golden file (`TESTNAME.html`).
The console output is also checked,
by comparing against `TESTNAME.console.txt`.
Only byte-identical results are considered a pass.

Rebasing Tests
--------------

If golden files need to be updated due to a code change,
run with the `--rebase` flag.
All the filtering flags can be used to scope down the rebase.

Creating New Tests
------------------

New manual tests should be created by adding a new folder under `manual`,
ideally with a name like `feature001`,
and a `feature001.bs` test file.
Use `bikeshed template test > feature001.bs` to give a starting point,
or copy from an existing test.
Then rebase the test with the `bikeshed test --rebase`,
verify both the build output and the console output are what you expect,
and commit the test.