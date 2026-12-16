import json

from dexter_mcp.tools import TOOL_DEFINITIONS, ActArgs


def test_the_planner_can_use_the_examples_from_tools_list():
    # The planner may only have tools/list. Both example calls must parse
    # without access to the skill or to the server's longer instructions.
    act_tool, _ = TOOL_DEFINITIONS
    schema = act_tool.inputSchema
    offered = schema["properties"]["actions"]["items"]["discriminator"]["mapping"]
    opening, example = [json.loads(line) for line in act_tool.description.splitlines() if line.startswith("{")]
    assert not ActArgs.model_validate(opening).actions
    batch = ActArgs.model_validate(example)
    assert [step.tool for step in batch.actions] == ["pointer"]
    assert batch.actions[0].tool in offered
    pointer = schema["$defs"]["PointerSpec"]["properties"]
    prompts = pointer["instruction"]["description"]
    assert "English" in prompts
    assert 'Click the "Сохранить" button' in prompts
    assert 'Drag "Buy milk" onto "Fix the bike"' in prompts
    for gesture in ("canvas", "slider", "Scroll"):
        assert gesture in prompts
    assert "destination" in pointer["view"]["description"]
    assert "released" in pointer["end"]["description"]
    assert "status" in pointer["end"]["description"]
    assert "timeout_s" in pointer["timeout_s"]["description"]
