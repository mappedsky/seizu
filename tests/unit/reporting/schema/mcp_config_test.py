import pytest

from reporting.schema.mcp_config import (
    MAX_SLUG_COMPONENT_LEN,
    CreateToolRequest,
    ToolDisplayParamDef,
    ToolParamDef,
    cypher_parameter_names,
    masked_cypher,
    render_skill_parts,
    render_skill_template,
    template_placeholders,
    undeclared_cypher_parameters,
    validate_lower_snake_id,
    validate_mcp_slug_component,
    validate_mcp_tool_refs,
    validate_skill_template,
)


def test_cypher_parameter_names_extracts_refs_ignoring_strings_and_comments():
    cypher = (
        "MATCH (n:CVE) WHERE n.id = $cve_id // not a param: $nope\n"
        "AND n.note = 'mentions $ignored' "
        'AND n.other = "also $ignored" '
        "AND n.`$quoted_identifier` = $`odd name` "
        "/* block $ignored */ RETURN n LIMIT $limit"
    )
    assert cypher_parameter_names(cypher) == {"cve_id", "odd name", "limit"}


def test_cypher_parameter_names_handles_escaped_quotes_and_unterminated_input():
    cypher = (
        "RETURN 'escaped \\' $ignored', "
        '"escaped \\" $also_ignored", '
        "'doubled '' $ignored_too', $visible, $`quoted `` name`, "
        "/* unterminated $ignored"
    )
    assert cypher_parameter_names(cypher) == {"visible", "quoted ` name"}


def test_cypher_parameter_names_scans_adversarial_input_in_linear_time():
    repeated = "a/*" * 50_000
    escaped_quotes = '\\"' * 50_000
    cypher = f"RETURN '{escaped_quotes}', '{repeated}', $kept"

    assert cypher_parameter_names(cypher) == {"kept"}


@pytest.mark.parametrize(
    ("cypher", "masked"),
    [
        ("MATCH (n {s: 'a (m:B {k: 1})'}) RETURN n", "MATCH (n {s: ''}) RETURN n"),
        ("RETURN \"x\", 'it''s', 'esc \\' q'", "RETURN '', '', ''"),
        ("MATCH (n) // don't\nMATCH (m:B) // it's", "MATCH (n)  \nMATCH (m:B)  "),
        ("MATCH /* (n:B {k: 1}) */ (n:`A 'b`)", "MATCH   (n:`A 'b`)"),
        ("RETURN 1 /* unterminated", "RETURN 1  "),
        ("RETURN 'unterminated", "RETURN ''"),
    ],
)
def test_masked_cypher_blanks_strings_and_comments_and_keeps_names(cypher, masked):
    assert masked_cypher(cypher) == masked


def test_undeclared_cypher_parameters_flags_missing_declarations():
    cypher = "MATCH (n) WHERE n.id = $cve_id RETURN n LIMIT $limit"
    only_limit = [ToolParamDef(name="limit", type="integer")]
    assert undeclared_cypher_parameters(cypher, only_limit) == ["cve_id"]

    both = [ToolParamDef(name="cve_id", type="string"), ToolParamDef(name="limit", type="integer")]
    assert undeclared_cypher_parameters(cypher, both) == []
    # A declared-but-unused parameter is fine (not flagged).
    assert undeclared_cypher_parameters("MATCH (n) RETURN n", both) == []


_PARAM_REQUEST = ToolParamDef(name="request", type="string", required=True)
_PARAM_DRY_RUN = ToolParamDef(name="dry_run", type="boolean", required=False, default=True)


def test_validate_mcp_slug_component_enforces_length_cap():
    # At the cap is fine; two capped components fit the 64-char provider limit.
    at_cap = "a" * MAX_SLUG_COMPONENT_LEN
    assert validate_mcp_slug_component(at_cap) == at_cap
    assert len(f"{at_cap}__{at_cap}") == 64

    with pytest.raises(ValueError, match="at most 31 characters"):
        validate_mcp_slug_component("a" * (MAX_SLUG_COMPONENT_LEN + 1))

    # Pattern errors still take precedence.
    with pytest.raises(ValueError, match="lower_snake_case"):
        validate_mcp_slug_component("Not_Snake")


def test_tool_parameter_names_are_not_capped_by_mcp_slug_limit():
    long_param = "this_is_a_valid_long_parameter_name"

    assert len(long_param) > MAX_SLUG_COMPONENT_LEN
    assert validate_lower_snake_id(long_param) == long_param
    assert ToolParamDef(name=long_param, type="string").name == long_param


def test_catalog_parameters_preserve_external_json_schema_names() -> None:
    assert ToolDisplayParamDef(name="perPage", type="float").name == "perPage"

    with pytest.raises(ValueError, match="lower_snake_case"):
        ToolParamDef(name="perPage", type="float")


def test_create_tool_id_still_uses_mcp_slug_limit():
    with pytest.raises(ValueError, match="at most 31 characters"):
        CreateToolRequest(
            tool_id="a" * (MAX_SLUG_COMPONENT_LEN + 1),
            name="Too long",
            cypher="MATCH (n) RETURN n",
        )


def test_external_mcp_tool_names_are_valid_skill_requirements():
    name = "ext__github__get_file_contents"

    assert validate_mcp_tool_refs([name]) == [name]


def test_template_placeholders_finds_vars():
    assert template_placeholders("Hello {% $request %}") == {"request"}


def test_template_placeholders_ignores_escaped():
    assert template_placeholders(r"Use \{% $name %} syntax") == set()


def test_template_placeholders_mixed():
    tmpl = r"Value: {% $request %} — escaped: \{% $example %}"
    assert template_placeholders(tmpl) == {"request"}


def test_validate_skill_template_ok():
    errors = validate_skill_template([_PARAM_REQUEST], "Request: {% $request %}")
    assert errors == []


def test_validate_skill_template_unknown_placeholder():
    errors = validate_skill_template([_PARAM_REQUEST], "{% $unknown %}")
    assert any("unknown" in e for e in errors)


def test_validate_skill_template_escaped_not_validated():
    # \{% $name %} is literal text — no parameter named 'name' is required
    errors = validate_skill_template([_PARAM_REQUEST], r"Use \{% $name %} syntax. Value: {% $request %}")
    assert errors == []


def test_render_skill_template_substitutes_vars():
    rendered, errors = render_skill_template(
        [_PARAM_REQUEST],
        "Request: {% $request %}",
        {"request": "hello"},
    )
    assert errors == []
    assert rendered == "Request: hello"


def test_render_skill_template_unescapes_escaped_vars():
    rendered, errors = render_skill_template(
        [_PARAM_REQUEST],
        r"Syntax: \{% $name %}. Value: {% $request %}",
        {"request": "world"},
    )
    assert errors == []
    assert rendered == "Syntax: {% $name %}. Value: world"


def test_render_skill_template_escaped_only():
    rendered, errors = render_skill_template(
        [],
        r"Use \{% $param %} for variables.",
        {},
    )
    assert errors == []
    assert rendered == "Use {% $param %} for variables."


def test_render_skill_template_boolean_coercion():
    rendered, errors = render_skill_template(
        [_PARAM_DRY_RUN],
        "dry_run={% $dry_run %}",
        {"dry_run": True},
    )
    assert errors == []
    assert rendered == "dry_run=True"


def test_render_skill_parts_keeps_a_static_body_and_renders_inputs():
    """AGT-039: the instructions are the same bytes on every invocation."""
    parameters = [
        ToolParamDef(name="repo", type="string", required=True),
        ToolParamDef(name="limit", type="integer", required=False, default=10),
    ]
    body = "Review the `repo` input. Keep at most `limit` findings."

    first, errors = render_skill_parts(parameters, body, {"repo": "octo/a"}, [], [])
    second, _ = render_skill_parts(parameters, body, {"repo": "octo/b", "limit": 3}, [], [])

    assert errors == []
    assert first.body == second.body == body
    assert first.inputs != second.inputs
    assert "`repo`: `octo/a`" in first.inputs
    # An omitted optional falls back to its declared default.
    assert "`limit`: `10`" in first.inputs
    assert "`limit`: `3`" in second.inputs
    assert first.messages == [first.body, first.inputs]


def test_render_skill_parts_still_substitutes_a_templated_body():
    """Packages written against the older convention render as they did."""
    parameters = [ToolParamDef(name="topic", type="string", required=True)]

    prompt, errors = render_skill_parts(parameters, "Summarize {% $topic %}.", {"topic": "alerts"}, [], [])

    assert errors == []
    assert prompt.body == "Summarize alerts."
    assert "`topic`: `alerts`" in prompt.inputs


def test_render_skill_inputs_marks_a_value_that_was_not_provided():
    parameters = [ToolParamDef(name="ref", type="string", required=False)]

    prompt, _ = render_skill_parts(parameters, "Inspect the `ref` input.", {}, [], [])

    assert "_(not provided)_" in prompt.inputs


def test_a_skill_without_inputs_renders_one_message():
    prompt, _ = render_skill_parts([], "Do the thing.", {}, [], [])

    assert prompt.inputs == ""
    assert prompt.messages == ["Do the thing."]
