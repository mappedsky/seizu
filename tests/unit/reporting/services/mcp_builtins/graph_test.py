from reporting.services.graph_engine import PlanOperator
from reporting.services.mcp_builtins import graph


def _plan(*steps: tuple[str, int]) -> list[PlanOperator]:
    return [PlanOperator(operator_type, None, None, depth) for operator_type, depth in steps]


def test_each_operator_is_fed_by_the_operators_one_level_beneath_it():
    operators = _plan(
        ("ProduceResults", 0),
        ("CartesianProduct", 1),
        ("NodeByLabelScan", 2),
        ("Expand", 2),
        ("Argument", 4),  # two levels down: no operator's direct input
        ("NodeIndexSeek", 3),
        ("Filter", 1),
    )
    assert graph._child_links(operators) == [[1, 6], [2, 3], [], [5], [], [], []]


def test_a_deep_plan_is_linked_in_one_pass():
    """Each operator's subtree is the rest of the plan: a walk per operator would be quadratic."""
    operators = _plan(*(("Expand", depth) for depth in range(50_000)))
    children = graph._child_links(operators)
    assert children[0] == [1]
    assert children[-1] == []
    assert graph._product_estimates(operators, children) == set()
    assert graph._input_rows(operators, children)[0] == (1.0, False)
