"""Self-check for the slice check and dotnet test selection and ruling: python -I tests/test_slice_check.py"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import dotnet_tests as dt  # noqa: E402
import slice_check as sc  # noqa: E402

TEST_SOURCE = """using Xunit;
namespace App.Tests;

public sealed class FooTests
{
    [Fact] public void Works() {}
    private class Helper {}
}
"""
TRX = '<TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010">%s<ResultSummary><Counters total="%d" passed="%d" failed="%d" /></ResultSummary></TestRun>'
PASSED = TRX % ("", 2, 2, 0)
FAILED = TRX % ("""<Results>
  <UnitTestResult testName="App.Tests.FooTests.Works" outcome="Failed"><Output><ErrorInfo><Message>Expected 1
But was 2</Message></ErrorInfo></Output></UnitTestResult>
  <UnitTestResult testName="App.Tests.FooTests.Other" outcome="Passed" />
</Results>""", 2, 1, 1)
EMPTY = TRX % ("", 0, 0, 0)
APP_TESTS, UI_TESTS = "tests/App.Tests/App.Tests.csproj", "tests/Ui.Tests/Ui.Tests.csproj"
OLD_TEST = "tests/App.Tests/OldTests.cs"
NEW_TEST = "tests/App.Tests/FooTests.cs"
CODE = "src/App/A.cs"
NEW_CODE = "src/App/New.cs"


def is_test(path):
    return path.startswith("tests/")


def write(root, path, text):
    os.makedirs(os.path.dirname(os.path.join(root, path)), exist_ok=True)
    with open(os.path.join(root, path), "w", encoding="utf-8") as file:
        file.write(text)


def read(root, path):
    with open(os.path.join(root, path), encoding="utf-8") as file:
        return file.read()


def fake_dotnet(results=PASSED, code=0, log="", calls=None, made=None, then=None, seen=None):
    """A runner that stands in for dotnet. It writes the result file and log the command points at and returns the exit code.
    then is the (result, exit code, log) to use from the second run on. made is a file written during the run (absolute path), seen is a function called on every run."""
    count = [0]

    def runner(cmd, log_path):
        count[0] += 1
        text, exit_code, output = (results, code, log) if count[0] == 1 or then is None else then
        if calls is not None:
            calls.append(cmd)
        if seen is not None:
            seen()
        with open(log_path, "w", encoding="utf-8") as file:
            file.write(output)
        if cmd[1] == "test" and text is not None:
            name = cmd[cmd.index("--logger") + 1].split("LogFileName=")[1]
            with open(os.path.join(cmd[cmd.index("--results-directory") + 1], name), "w", encoding="utf-8") as file:
                file.write(text)
        if made:
            with open(made, "w", encoding="utf-8") as file:
                file.write("made by the build\n")
        return types.SimpleNamespace(returncode=exit_code)
    return runner


def plan_slice(root, **contract):
    """Write this slice's (task/demo-s1) proof contract into the state file."""
    path = sc.state_path(root, "demo")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        json.dump({"loop_branch": "loop/demo", "slices": [{"id": "s1", **contract}]}, file)


@contextlib.contextmanager
def slice_repo(branch="task/demo-s1"):
    """A temporary .NET repository: a slice branch forked from origin/loop/demo. It has one app project, two test projects, and the loop config."""
    with tempfile.TemporaryDirectory() as tmp:
        def run(*args):
            return subprocess.run(["git", *args], cwd=tmp, check=True, capture_output=True, text=True).stdout.strip()
        run("init", "-q")
        run("config", "user.email", "t@example.com")
        run("config", "user.name", "t")
        write(tmp, ".agent-loop/config.json", "{}")
        write(tmp, "App.sln", "\n")
        write(tmp, "src/App/App.csproj", "<Project />\n")
        write(tmp, APP_TESTS, "<Project />\n")
        write(tmp, UI_TESTS, "<Project />\n")
        write(tmp, OLD_TEST, TEST_SOURCE.replace("FooTests", "OldTests"))
        write(tmp, CODE, "class A {}\n")
        run("add", "-A")
        run("commit", "-qm", "base")
        run("update-ref", "refs/remotes/origin/loop/demo", "HEAD")
        run("switch", "-qc", branch)
        yield tmp, run


def quiet(call, *args, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
        code = call(*args, **kwargs)
    return code, out.getvalue() + err.getvalue()


NO_SHAPE = {"roots": [], "max_depth": 3}


def check(root, runner, shape_config=NO_SHAPE, assets_only=lambda paths: False, **kwargs):
    """sc.check with the shape rules and the assets-only shortcut off unless a test turns them on."""
    return sc.check(root, is_test, shape_config, assets_only, runner, **kwargs)


def option(cmd, name):
    return cmd[cmd.index(name) + 1]


class ChoosingTests(unittest.TestCase):
    def test_fixture_names_carry_the_namespace_and_every_class(self):
        self.assertEqual(dt.fixtures(TEST_SOURCE), ["App.Tests.FooTests", "App.Tests.Helper"])

    def test_nunit_and_mstest_attributes_mark_a_test_file_too(self):
        for attribute in ("[Test]", "[TestMethod]", "[Theory]", "[StaFact]"):
            self.assertEqual(dt.fixtures(f"namespace X;\npublic class T {{ {attribute} public void A() {{}} }}\n"), ["X.T"])

    def test_file_without_a_test_attribute_gives_nothing_to_run(self):
        self.assertEqual(dt.fixtures("namespace X { public class Builder {} }"), [])

    def test_nearest_project_file_above_decides_where_a_test_runs(self):
        with slice_repo() as (root, _):
            write(root, "tests/App.Tests/Sub/FooTests.cs", TEST_SOURCE)
            write(root, "tests/Ui.Tests/BarTests.cs", TEST_SOURCE.replace("FooTests", "BarTests"))
            write(root, "loose/BazTests.cs", TEST_SOURCE.replace("FooTests", "BazTests"))
            chosen = dt.plan(root, ["tests/App.Tests/Sub/FooTests.cs", "tests/Ui.Tests/BarTests.cs", "loose/BazTests.cs", "tests/x.json"])
        self.assertEqual(chosen, {"": ["App.Tests.BazTests", "App.Tests.Helper"],
                                  APP_TESTS: ["App.Tests.FooTests", "App.Tests.Helper"],
                                  UI_TESTS: ["App.Tests.BarTests", "App.Tests.Helper"]})

    def test_commands_build_the_root_or_test_one_project_by_class_name(self):
        self.assertEqual(dt.command("/r", "/out", None), ["dotnet", "build", "/r", "-nologo"])
        cmd = dt.command("/r", "/out", APP_TESTS, ["A.B", "A.C"])
        self.assertEqual(cmd[:3], ["dotnet", "test", os.path.join("/r", APP_TESTS)])
        self.assertEqual(option(cmd, "--filter"), "FullyQualifiedName~A.B.|FullyQualifiedName~A.C.")
        self.assertEqual((option(cmd, "--logger"), option(cmd, "--results-directory")), ("trx;LogFileName=App.Tests.trx", "/out"))
        self.assertEqual(dt.command("/r", "/out", "", ["A.B"])[2], "/r", "A test whose project cannot be found runs against the root solution")


class JudgingTests(unittest.TestCase):
    def judged(self, target, code, results=None, log=""):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [os.path.join(tmp, name) for name in ("r.trx", "r.log")]
            for path, text in zip(paths, (results, log)):
                if text is not None:
                    with open(path, "w", encoding="utf-8") as file:
                        file.write(text)
            return dt.judge(target, code, *paths)

    def test_all_passed(self):
        self.assertEqual(self.judged(APP_TESTS, 0, PASSED), (dt.PASS, ["App.Tests passed 2/2"]))

    def test_failed_case_is_named_with_the_first_line_of_its_message(self):
        status, lines = self.judged(APP_TESTS, 1, FAILED)
        self.assertEqual(status, dt.FAIL)
        self.assertEqual(lines, ["App.Tests failed 1/2 (dotnet exit code 1)", "- App.Tests.FooTests.Works: Expected 1"])

    def test_filter_matching_no_test_is_a_failure(self):
        self.assertEqual(self.judged(APP_TESTS, 0, EMPTY)[0], dt.UNKNOWN)

    def test_missing_results_is_a_failure(self):
        self.assertEqual(self.judged(APP_TESTS, 0)[0], dt.UNKNOWN)

    def test_compile_error_in_the_log_fails_and_is_listed_once(self):
        log = "A.cs(1,1): error CS1002: ; expected\nnoise\nA.cs(1,1): error CS1002: ; expected\nMain.xaml(3,5): error MC3072: no such property\n"
        status, lines = self.judged(None, 1, log=log)
        self.assertEqual(status, dt.COMPILE)
        self.assertEqual(lines, ["build: 2 compile errors", "A.cs(1,1): error CS1002: ; expected", "Main.xaml(3,5): error MC3072: no such property"])

    def test_build_only_passes_on_clean_exit_and_not_on_another_failure(self):
        self.assertEqual(self.judged(None, 0), (dt.PASS, ["Build passed"]))
        self.assertEqual(self.judged(None, 1, log="error MSB1011: more than one solution\n")[0], dt.UNKNOWN)


class TreeTests(unittest.TestCase):
    def test_clean_work_tree_hashes_to_the_commit_tree(self):
        with slice_repo() as (root, run):
            self.assertEqual(sc.work_tree(root), run("rev-parse", "HEAD^{tree}"))

    def test_untracked_file_changes_the_hash_and_leaves_the_index_alone(self):
        with slice_repo() as (root, run):
            write(root, "src/App/New.xaml", "<Window />\n")
            self.assertNotEqual(sc.work_tree(root), run("rev-parse", "HEAD^{tree}"))
            self.assertEqual(run("diff", "--cached", "--name-only"), "")

    def test_same_size_edit_in_the_same_second_as_the_last_index_write_still_changes_the_hash(self):
        with slice_repo() as (root, run):
            path, index = os.path.join(root, CODE), os.path.join(root, ".git", "index")
            before = os.stat(path)
            os.utime(index, (int(before.st_mtime), int(before.st_mtime)))  # Treat the index as written in the same second as the file
            write(root, CODE, "class B {}\n")  # Same size
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))  # The modification time is the same too, as if edited in the same second
            self.assertNotEqual(sc.work_tree(root), run("rev-parse", "HEAD^{tree}"))

    def test_loop_base_is_the_longest_loop_name_the_task_branch_starts_with(self):
        with slice_repo("task/demo-ui-s2") as (root, run):
            run("update-ref", "refs/remotes/origin/loop/demo-ui", "HEAD")
            self.assertEqual(sc.loop_base(root, "task/demo-ui-s2"), "origin/loop/demo-ui")
            self.assertEqual(sc.loop_base(root, "task/demo-s1"), "origin/loop/demo")
            self.assertIsNone(sc.loop_base(root, "task/other-s1"))
            self.assertIsNone(sc.loop_base(root, "fix/demo-s1"))


class CheckTests(unittest.TestCase):
    def test_changed_tests_run_by_class_and_the_committed_tree_is_recorded(self):
        with slice_repo() as (root, run):
            write(root, NEW_TEST, TEST_SOURCE)
            write(root, CODE, "class A { int x; }\n")
            calls = []
            code, _ = quiet(check, root, fake_dotnet(calls=calls))
            self.assertEqual(code, 0)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][:3], ["dotnet", "test", os.path.join(root, APP_TESTS)])
            self.assertEqual(option(calls[0], "--filter"), "FullyQualifiedName~App.Tests.FooTests.|FullyQualifiedName~App.Tests.Helper.")
            run("add", "-A")
            run("commit", "-qm", "slice")
            self.assertEqual(quiet(sc.has, root, "HEAD")[0], 0)
            self.assertEqual(quiet(check, root, fake_dotnet(calls=calls))[0], 0)
            self.assertEqual(len(calls), 1, "A tree that passed is not built again")
            write(root, CODE, "class A { int y; }\n")
            run("commit", "-qam", "more")
            self.assertEqual(quiet(sc.has, root, "HEAD")[0], 1, "A commit changed after the check has no record")

    def test_no_changed_test_builds_only_and_skips_deleted_tests(self):
        with slice_repo() as (root, run):
            write(root, CODE, "class A { int x; }\n")
            os.remove(os.path.join(root, OLD_TEST))
            calls = []
            self.assertEqual(quiet(check, root, fake_dotnet(calls=calls))[0], 0)
            self.assertEqual(calls, [["dotnet", "build", root, "-nologo"]])

    def test_assets_only_slice_is_recorded_without_dotnet(self):
        with slice_repo() as (root, run):
            write(root, "src/Hero.png", "png")
            calls = []
            code, text = quiet(check, root, fake_dotnet(calls=calls), assets_only=lambda paths: all(p.endswith(".png") for p in paths))
            self.assertEqual((code, calls), (0, []))
            self.assertIn("build and test run is skipped", text)
            run("add", "-A")
            run("commit", "-qm", "art")
            self.assertEqual(quiet(sc.has, root, "HEAD")[0], 0)

    def test_failing_test_leaves_no_record_and_reports_the_case(self):
        with slice_repo() as (root, run):
            write(root, NEW_TEST, TEST_SOURCE)
            code, text = quiet(check, root, fake_dotnet(FAILED, code=1))
            self.assertEqual(code, 1)
            self.assertIn("App.Tests.FooTests.Works", text)
            run("add", "-A")
            run("commit", "-qm", "slice")
            self.assertEqual(quiet(sc.has, root, "HEAD")[0], 1)

    def test_failure_in_one_test_project_stops_before_the_next(self):
        with slice_repo() as (root, _):
            write(root, NEW_TEST, TEST_SOURCE)
            write(root, "tests/Ui.Tests/BarTests.cs", TEST_SOURCE.replace("FooTests", "BarTests"))
            calls = []
            self.assertEqual(quiet(check, root, fake_dotnet(FAILED, code=1, calls=calls))[0], 1)
            self.assertEqual(len(calls), 1)

    def test_file_made_during_the_run_fails_the_check_and_is_named(self):
        with slice_repo() as (root, _):
            write(root, NEW_TEST, TEST_SOURCE)
            code, text = quiet(check, root, fake_dotnet(made=os.path.join(root, "src/App/Generated.g.cs")))
            self.assertEqual(code, 1)
            self.assertIn("src/App/Generated.g.cs", text)

    def test_tracked_file_rewritten_during_the_run_is_put_back_and_the_check_still_passes(self):
        with slice_repo() as (root, run):
            write(root, CODE, "class A { int x; }\n")
            self.assertEqual(quiet(check, root, fake_dotnet(made=os.path.join(root, "App.sln")))[0], 0)
            self.assertEqual(read(root, "App.sln"), "\n")
            self.assertEqual(read(root, CODE), "class A { int x; }\n", "The slice's uncommitted changes are left as they were")
            run("add", "-A")
            run("commit", "-qm", "slice")
            self.assertEqual(quiet(sc.has, root, "HEAD")[0], 0)

    def test_outside_a_slice_branch_it_refuses(self):
        with slice_repo("fix/x") as (root, _):
            with self.assertRaises(SystemExit):
                quiet(check, root, fake_dotnet())


class ContractTests(unittest.TestCase):
    """The slice's proof contract (kind, guards, retire) and the stop budget."""

    def change_slice(self, root):
        plan_slice(root, kind="change", guards=[], retire={})
        write(root, NEW_TEST, TEST_SOURCE)
        write(root, NEW_CODE, "class New {}\n")
        write(root, CODE, "class A { int x; }\n")

    def test_change_slice_passes_when_its_test_fails_on_the_code_before_it(self):
        with slice_repo() as (root, run):
            self.change_slice(root)
            before = []
            dotnet = fake_dotnet(then=(FAILED, 1, ""), seen=lambda: before.append(
                (read(root, CODE), os.path.exists(os.path.join(root, NEW_CODE)), os.path.exists(os.path.join(root, NEW_TEST)))))
            code, text = quiet(check, root, dotnet)
            self.assertEqual(code, 0, text)
            self.assertIn("Red to green", text)
            self.assertEqual(before[0], ("class A { int x; }\n", True, True), "The first run is the current tree, with the implementation")
            self.assertEqual(before[1], ("class A {}\n", False, True), "The second run is the pre-implementation code with only the tests laid on")
            self.assertEqual((read(root, CODE), read(root, NEW_CODE)), ("class A { int x; }\n", "class New {}\n"), "Afterward the implementation is back")
            run("add", "-A")
            run("commit", "-qm", "slice")
            self.assertEqual(quiet(sc.has, root, "HEAD")[0], 0)

    def test_test_that_also_passes_without_the_change_proves_nothing(self):
        with slice_repo() as (root, _):
            self.change_slice(root)
            code, text = quiet(check, root, fake_dotnet())
            self.assertEqual(code, 1)
            self.assertIn("also pass on the pre-implementation code", text)
            self.assertEqual(read(root, NEW_CODE), "class New {}\n")

    def test_code_that_does_not_compile_without_the_change_counts_as_red(self):
        with slice_repo() as (root, _):
            self.change_slice(root)
            dotnet = fake_dotnet(then=(None, 1, "tests/App.Tests/FooTests.cs(3,1): error CS0246: New\n"))
            code, text = quiet(check, root, dotnet)
            self.assertEqual(code, 0, text)
            self.assertIn("does not compile", text)

    def test_change_slice_without_a_test_fails_before_the_build(self):
        with slice_repo() as (root, _):
            plan_slice(root, kind="change", guards=[], retire={})
            write(root, CODE, "class A { int x; }\n")
            calls = []
            self.assertEqual(quiet(check, root, fake_dotnet(calls=calls))[0], 1)
            self.assertEqual(calls, [])

    def test_existing_test_outside_the_retire_list_cannot_be_touched(self):
        with slice_repo() as (root, _):
            plan_slice(root, kind="keep", guards=[], retire={})
            write(root, OLD_TEST, TEST_SOURCE.replace("FooTests", "OldTests").replace("Works", "WorksNow"))
            calls = []
            code, text = quiet(check, root, fake_dotnet(calls=calls))
            self.assertEqual((code, calls), (1, []))
            self.assertIn(OLD_TEST, text)
            self.assertIn("for a ruling", text)

    def test_retired_test_may_be_deleted_and_is_named_in_the_record(self):
        with slice_repo() as (root, run):
            plan_slice(root, kind="keep", guards=[], retire={OLD_TEST: "tests the removed Helper class"})
            os.remove(os.path.join(root, OLD_TEST))
            write(root, CODE, "class A { int x; }\n")
            code, text = quiet(check, root, fake_dotnet())
            self.assertEqual(code, 0, text)
            self.assertIn("Retired tests: " + OLD_TEST, text)

    def test_guard_tests_run_untouched_and_cannot_be_changed(self):
        with slice_repo() as (root, _):
            plan_slice(root, kind="keep", guards=[OLD_TEST], retire={})
            write(root, CODE, "class A { int x; }\n")
            calls = []
            self.assertEqual(quiet(check, root, fake_dotnet(calls=calls))[0], 0)
            self.assertIn("App.Tests.OldTests.", option(calls[0], "--filter"))
            write(root, OLD_TEST, TEST_SOURCE)
            code, text = quiet(check, root, fake_dotnet(calls=calls))
            self.assertEqual((code, len(calls)), (1, 1))
            self.assertIn("Guard test", text)

    def test_shape_rules_fail_before_the_build_and_an_allowed_exception_is_recorded(self):
        shape_config = {"roots": ["src"], "max_depth": 3}
        files = ["src/App/ILink.cs", "src/App/Link.cs"]
        with slice_repo() as (root, _):
            plan_slice(root, kind="keep", guards=[], retire={}, files=files)
            write(root, files[0], "public interface ILink { void Send(); }\n")
            write(root, files[1], "public sealed class Link : ILink { public void Send() { } }\n")
            calls = []
            code, text = quiet(check, root, fake_dotnet(calls=calls), shape_config=shape_config)
            self.assertEqual((code, calls), (1, []))
            self.assertIn("[interface] ILink", text)
            plan_slice(root, kind="keep", guards=[], retire={}, files=files, allow={"ILink": "external boundary: network"})
            code, text = quiet(check, root, fake_dotnet(calls=calls), shape_config=shape_config)
            self.assertEqual(code, 0, text)
            self.assertIn("Allowed shape exceptions: ILink", text)

    def test_added_line_hitting_a_lint_rule_fails_before_the_build_unless_the_rule_allows_its_path(self):
        rule = {"id": "no-suppress", "why": "correction", "globs": ["*.cs"], "pattern": "#pragma warning disable",
                "message": "fix the cause", "bad": "#pragma warning disable CS1", "good": "x();"}
        for allow, expected in (({}, 1), ({CODE: "external generated code"}, 0)):
            with slice_repo() as (root, run):
                write(root, ".agent-loop/lint.json", json.dumps({"rules": [{**rule, "allow": allow}]}))
                run("add", "-A")
                run("commit", "-qm", "rules")
                run("update-ref", "refs/remotes/origin/loop/demo", "HEAD")
                write(root, CODE, "#pragma warning disable CS0618\nclass A {}\n")
                write(root, ".agent-loop/lint.json", json.dumps({"rules": []}))
                calls = []
                code, text = quiet(check, root, fake_dotnet(calls=calls))
                self.assertEqual(code, expected, text)
                if expected:
                    self.assertEqual(calls, [], "Even if the slice empties lint.json, the fork point's rules block it before the build")
                    self.assertIn(CODE + ":1: [no-suppress]", text)

    def test_a_broken_lint_rule_stops_without_counting_a_failed_attempt(self):
        rule = {"id": "r", "why": "w", "globs": ["*.cs"], "pattern": "x", "message": "m", "bad": "y", "good": "z"}
        with slice_repo() as (root, run):
            write(root, ".agent-loop/lint.json", json.dumps({"rules": [rule]}))
            run("add", "-A")
            run("commit", "-qm", "rules")
            run("update-ref", "refs/remotes/origin/loop/demo", "HEAD")
            write(root, CODE, "class A { int x; }\n")
            with self.assertRaises(SystemExit):
                quiet(check, root, fake_dotnet())
            self.assertFalse(os.path.exists(sc.attempts_path(root, "task/demo-s1")))

    def test_after_the_budget_of_failures_it_stops_until_told_to_go_again(self):
        with slice_repo() as (root, _):
            write(root, NEW_TEST, TEST_SOURCE)
            calls = []
            for _ in range(sc.BUDGET):
                self.assertEqual(quiet(check, root, fake_dotnet(FAILED, 1, calls=calls))[0], 1)
            code, text = quiet(check, root, fake_dotnet(calls=calls))
            self.assertEqual((code, len(calls)), (1, sc.BUDGET), "Once the budget is spent, it does not build")
            self.assertIn("Stop fixing", text)
            self.assertEqual(quiet(check, root, fake_dotnet(calls=calls), again=True)[0], 0)
            write(root, NEW_TEST, TEST_SOURCE + "// more\n")
            self.assertEqual(quiet(check, root, fake_dotnet(FAILED, 1, calls=calls))[0], 1, "A pass refills the budget")
            self.assertEqual(len(calls), sc.BUDGET + 2)

    def test_check_cut_off_in_the_before_state_is_undone_by_the_next_run(self):
        with slice_repo() as (root, run):
            self.change_slice(root)
            tree = sc.work_tree(root)
            marker = os.path.join(root, ".git", "agent-loop", "restore-tree")
            with open(marker, "w", encoding="utf-8") as file:  # The folder is next to the state file plan_slice made
                file.write(tree)
            os.remove(os.path.join(root, NEW_CODE))  # As if interrupted in the pre-implementation state
            write(root, CODE, "class A {}\n")
            write(root, "src/App/Stray.g.cs", "made by the build\n")
            self.assertEqual(quiet(check, root, fake_dotnet(then=(FAILED, 1, "")))[0], 0)
            self.assertEqual((read(root, CODE), read(root, NEW_CODE)), ("class A { int x; }\n", "class New {}\n"))
            self.assertFalse(os.path.exists(os.path.join(root, "src/App/Stray.g.cs")))


class GuardTests(unittest.TestCase):
    def push(self, root, command="git push -u origin HEAD"):
        return quiet(sc.guard, {"tool_input": {"command": command}, "cwd": root})

    def test_push_without_a_passing_record_is_blocked_with_the_command_to_run(self):
        with slice_repo() as (root, _):
            write(root, CODE, "class A { int x; }\n")
            code, text = self.push(root)
            self.assertEqual(code, 2)
            self.assertIn("slice_check.py", text)

    def test_push_after_a_passing_check_goes_through_even_before_the_commit(self):
        with slice_repo() as (root, _):
            write(root, CODE, "class A { int x; }\n")
            quiet(check, root, fake_dotnet())
            self.assertEqual(self.push(root, "git add -A && git commit -m slice && git push")[0], 0)

    def test_other_commands_branches_and_repositories_are_left_alone(self):
        with slice_repo() as (root, run):
            self.assertEqual(self.push(root, 'git commit -m "push the fix"')[0], 0)
            self.assertEqual(self.push(root, "gh pr create")[0], 0)
            run("switch", "-qc", "fix/x")
            self.assertEqual(self.push(root)[0], 0)
            run("switch", "-q", "task/demo-s1")
            os.remove(os.path.join(root, ".agent-loop", "config.json"))
            self.assertEqual(self.push(root)[0], 0)
        with tempfile.TemporaryDirectory() as plain:
            self.assertEqual(self.push(plain)[0], 0)

    def test_push_is_recognised_with_git_options_before_it(self):
        self.assertTrue(sc.PUSH.search("git -C wt push origin task/x"))
        self.assertTrue(sc.PUSH.search("cd wt; git push"))
        self.assertFalse(sc.PUSH.search("git log --grep push"))


if __name__ == "__main__":
    unittest.main()
