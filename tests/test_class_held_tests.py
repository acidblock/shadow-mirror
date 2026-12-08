"""A mutant is killed only by a test that the engine can run.

The engine names each covering test by a pytest nodeid and reads a non-zero
exit of that selection, under a mutant, as a kill. Two things make that reading
false, and both are pinned here:

* a test held in a class needs its class in the nodeid. Without it pytest finds
  no such test and exits 4, with the source mutated or not;
* a selection that already fails on the unmutated source fails under every
  mutant too.

In both cases every mutant read "killed" and every node read ``proven``,
whatever the tests assert. The controls run first: the same module, with tests
at module level, must read ``gap-unasserted`` when the tests assert nothing and
``proven`` when they do. Without the controls the rows below say nothing.
"""

import textwrap
import types
from pathlib import Path

import pytest

from shadow_mirror import _run
from shadow_mirror._run import _ctx_to_nodeid, run_selected_tests
from shadow_mirror.map import build_full_map
from shadow_mirror.resilient import GAP_UNASSERTED, NO_SIGNAL, PROVEN

pytestmark = pytest.mark.slow

MODULE = """
def add(a, b):
    return a + b


def clamp(x, low, high):
    if x < low:
        return low
    if x > high:
        return high
    return x
"""

CALLS = {
    "test_add": ("add(2, 3)", "5"),
    "test_clamp_low": ("clamp(-1, 0, 10)", "0"),
    "test_clamp_high": ("clamp(11, 0, 10)", "10"),
    "test_clamp_inside": ("clamp(5, 0, 10)", "5"),
}


@pytest.fixture(autouse=True)
def _process_in_the_project(tmp_path, monkeypatch):
    """The engine applies a mutant to a path it resolves against the process,
    so each case runs with the process in its own project folder."""
    monkeypatch.chdir(tmp_path)


def _tests_source(*, in_class: bool, asserting: bool) -> str:
    """One construction for every case: only the two switches differ."""
    pad = "    " if in_class else ""
    arg = "self" if in_class else ""
    lines = ["from calc import add, clamp", "", ""]
    if in_class:
        lines.append("class TestCalc:")
    for name, (call, expected) in CALLS.items():
        body = f"assert {call} == {expected}" if asserting else call
        lines += [f"{pad}def {name}({arg}):", f"{pad}    {body}", ""]
    return "\n".join(lines)


def _project(tmp_path: Path, tests_source: str, name: str = "test_calc.py") -> Path:
    (tmp_path / "calc.py").write_text(textwrap.dedent(MODULE).lstrip(), encoding="utf-8")
    (tmp_path / name).write_text(tests_source, encoding="utf-8")
    return tmp_path


def _functional(project: Path, tests: str = "test_calc.py") -> dict[str, str]:
    cmap = build_full_map("calc.py", tests, cwd=str(project))
    return {n.qualname: {lv.level: lv.verdict for lv in n.levels}["functional"] for n in cmap.nodes}


# --- controls: tests at module level -----------------------------------------


def test_control_module_level_tests_that_assert_nothing_read_unasserted(tmp_path):
    project = _project(tmp_path, _tests_source(in_class=False, asserting=False))
    assert _functional(project) == {"add": GAP_UNASSERTED, "clamp": GAP_UNASSERTED}


def test_control_module_level_tests_that_assert_read_proven(tmp_path):
    project = _project(tmp_path, _tests_source(in_class=False, asserting=True))
    assert _functional(project) == {"add": PROVEN, "clamp": PROVEN}


# --- tests held in a class ---------------------------------------------------


def test_class_held_tests_that_assert_nothing_read_unasserted(tmp_path):
    project = _project(tmp_path, _tests_source(in_class=True, asserting=False))
    assert _functional(project) == {"add": GAP_UNASSERTED, "clamp": GAP_UNASSERTED}


def test_class_held_tests_that_assert_read_proven(tmp_path):
    project = _project(tmp_path, _tests_source(in_class=True, asserting=True))
    assert _functional(project) == {"add": PROVEN, "clamp": PROVEN}


def test_one_class_held_test_does_not_prove_what_only_it_covers(tmp_path):
    """``add`` is asserted at module level; ``clamp`` is only called, in a class."""
    source = "\n".join([
        "from calc import add, clamp", "", "",
        "def test_add():", "    assert add(2, 3) == 5", "", "",
        "class TestClamp:",
        "    def test_low(self):", "        clamp(-1, 0, 10)", "",
        "    def test_high(self):", "        clamp(11, 0, 10)", "",
        "    def test_inside(self):", "        clamp(5, 0, 10)", "",
    ])
    assert _functional(_project(tmp_path, source)) == {"add": PROVEN, "clamp": GAP_UNASSERTED}


# --- a timing test held in a class --------------------------------------------


def _performant(project: Path) -> dict[str, str]:
    cmap = build_full_map("calc.py", "test_calc.py", cwd=str(project))
    return {n.qualname: {lv.level: lv.verdict for lv in n.levels}["performant"] for n in cmap.nodes}


def _timing_source(*, in_class: bool) -> str:
    pad = "    " if in_class else ""
    arg = "self" if in_class else ""
    lines = ["import time", "", "from calc import add, clamp", "", ""]
    if in_class:
        lines.append("class TestSpeed:")
    lines += [
        f"{pad}def test_add_is_fast({arg}):",
        f"{pad}    started = time.perf_counter()",
        f"{pad}    assert add(2, 3) == 5",
        f"{pad}    assert time.perf_counter() - started < 5",
        "",
    ]
    return "\n".join(lines)


def test_control_a_module_level_timing_test_reads_performant(tmp_path):
    project = _project(tmp_path, _timing_source(in_class=False))
    assert _performant(project) == {"add": PROVEN, "clamp": "n/a"}


def test_a_class_held_timing_test_reads_performant(tmp_path):
    """The covering tests and the timing tests are named in one nodeid space."""
    project = _project(tmp_path, _timing_source(in_class=True))
    assert _performant(project) == {"add": PROVEN, "clamp": "n/a"}


# --- a line that a fixture runs ------------------------------------------------
#
# coverage credits a line to the test function whose frame is running. A fixture
# runs before that frame exists, so the tests that reach a line only through a
# fixture are named by no context. Selecting only the named tests then misses
# the tests that would catch the mutant, and the node reads a gap it does not have.


def _fixture_source(*, in_class: bool, asserting: bool) -> str:
    """``add`` runs in a fixture and in one test body. Only the test that takes
    the fixture can catch a mutant of ``add``, and only when it asserts."""
    pad = "    " if in_class else ""
    first = "self, " if in_class else ""
    only = "self" if in_class else ""
    check = "assert total == 5" if asserting else "total"
    lines = [
        "import pytest", "", "from calc import add", "", "",
        "@pytest.fixture()", "def total():", "    return add(2, 3)", "", "",
    ]
    if in_class:
        lines.append("class TestTotal:")
    lines += [
        f"{pad}def test_total({first}total):", f"{pad}    {check}", "",
        f"{pad}def test_add_runs({only}):", f"{pad}    add(1, 1)", "",
    ]
    return "\n".join(lines)


@pytest.mark.parametrize("in_class", [False, True], ids=["module-level", "in-a-class"])
def test_control_a_fixture_reached_line_that_nothing_asserts_reads_unasserted(tmp_path, in_class):
    project = _project(tmp_path, _fixture_source(in_class=in_class, asserting=False))
    assert _functional(project)["add"] == GAP_UNASSERTED


@pytest.mark.parametrize("in_class", [False, True], ids=["module-level", "in-a-class"])
def test_a_test_that_asserts_through_a_fixture_proves_the_line(tmp_path, in_class):
    project = _project(tmp_path, _fixture_source(in_class=in_class, asserting=True))
    assert _functional(project)["add"] == PROVEN


def test_a_selected_path_stands_for_its_own_tests():
    """What pytest does with a file named beside one of its own tests differs
    between its versions, so the selection is reduced before pytest sees it."""
    selection = ["a/test_x.py", "a/test_x.py::TestA::test_one", "a/test_y.py::test_two"]
    assert _run._without_tests_of_selected_paths(selection) == ["a/test_x.py", "a/test_y.py::test_two"]
    # the control: with no whole path selected, nothing is dropped
    named = ["a/test_x.py::TestA::test_one", "a/test_y.py::test_two"]
    assert _run._without_tests_of_selected_paths(named) == named


def test_the_runner_reduces_the_selection_it_hands_to_pytest(monkeypatch):
    """The reduction is wired into the runner, not only defined beside it. pytest
    is not started here: the command line the runner builds is what is read."""
    commands: list[list[str]] = []

    def record(command, **_kwargs):
        commands.append(command)
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(_run.subprocess, "run", record)
    selection = ["a/test_x.py", "a/test_x.py::TestA::test_one", "a/test_y.py::test_two"]
    assert run_selected_tests(selection, ".") == 0
    assert [arg for arg in commands[0] if arg.startswith("a/")] == ["a/test_x.py", "a/test_y.py::test_two"]


# --- a selection that fails before any mutation -------------------------------


def test_a_selection_that_fails_unmutated_reads_no_signal(tmp_path):
    """The covering test of ``add`` fails on the unmutated source. It would fail
    under every mutant, so it kills none: ``no-signal``, and never ``proven``."""
    source = "\n".join([
        "from calc import add, clamp", "", "",
        "def test_add_is_wrong():", "    assert add(2, 3) == 6", "", "",
        "def test_clamp_low():", "    assert clamp(-1, 0, 10) == 0", "",
        "def test_clamp_high():", "    assert clamp(11, 0, 10) == 10", "",
        "def test_clamp_inside():", "    assert clamp(5, 0, 10) == 5", "",
    ])
    assert _functional(_project(tmp_path, source)) == {"add": NO_SIGNAL, "clamp": PROVEN}


# --- the nodeid, case by case -------------------------------------------------

TESTS = "tests/unit/test_calc.py"


@pytest.mark.parametrize(
    ("context", "nodeid"),
    [
        ("test_calc.test_add", f"{TESTS}::test_add"),
        ("test_calc.TestCalc.test_add", f"{TESTS}::TestCalc::test_add"),
        ("tests.unit.test_calc.TestCalc.test_add", f"{TESTS}::TestCalc::test_add"),
        ("test_calc.TestOuter.TestInner.test_add", f"{TESTS}::TestOuter::TestInner::test_add"),
        ("test_calc.TestCalc.test_add|run", f"{TESTS}::TestCalc::test_add"),
        # a test named like its file, at module level and in a class
        ("test_calc.test_calc", f"{TESTS}::test_calc"),
        ("test_calc.TestCalc.test_calc", f"{TESTS}::TestCalc::test_calc"),
        # a package named like the file
        ("test_calc.test_calc.TestCalc.test_add", f"{TESTS}::TestCalc::test_add"),
        # defined in another module (an inherited test), or inside a function:
        # no nodeid can be built from the context, so the whole file is selected
        ("base_cases.BaseCase.test_add", TESTS),
        ("test_calc.make_case.<locals>.test_add", TESTS),
    ],
)
def test_nodeid_of_a_context(context, nodeid):
    assert _ctx_to_nodeid(context, TESTS) == nodeid


def test_a_folder_of_tests_is_selected_whole():
    assert _ctx_to_nodeid("tests.unit.test_calc.TestCalc.test_add", "tests/unit") == "tests/unit"


def test_an_empty_context_names_no_test():
    assert _ctx_to_nodeid("", TESTS) is None


def test_the_nodeid_of_a_class_held_test_is_one_pytest_can_run(tmp_path):
    """The nodeid is not compared with a string here: pytest runs it."""
    project = _project(tmp_path, _tests_source(in_class=True, asserting=True))
    nodeid = _ctx_to_nodeid("test_calc.TestCalc.test_add", "test_calc.py")
    assert run_selected_tests([nodeid], str(project)) == 0
    # the control of that reading: a nodeid without its class is refused
    assert run_selected_tests(["test_calc.py::test_add"], str(project)) == 4
