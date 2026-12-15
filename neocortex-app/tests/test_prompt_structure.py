"""Every built-in agent prompt follows the Role, Goal, Backstory, Task description layout and keeps what the code needs.

These checks read the text only. They do not call a model: evals/run_analysis_eval.py and evals/run_hypothesis_eval.py
measure whether the prompts work."""
import re

import pytest

from app import fake_llm, prompts

SHARED = {"specialist_rules", "code_rules"}                  # added after a specialist's own prompt, so no role of their own
AGENTS = [k for k in prompts.PROMPTS if k not in SHARED]
SECTIONS = ["# Role", "# Goal", "# Backstory", "# Task description"]
FILL = {"metrics": "revenue, orders", "catalog": "main.orders: id, total", "areas": "Product, Finance", "dialect": "postgres"}


def headings(text: str) -> list[str]:
    return re.findall(r"^# [^\n]+", text, flags=re.MULTILINE)


@pytest.mark.parametrize("key", AGENTS)
def test_an_agent_prompt_has_the_four_sections_in_order(key):
    found = headings(prompts.PROMPTS[key].default)
    assert found == SECTIONS, f"{key} has {found}"
    for heading in SECTIONS:                                    # none of them is left empty
        body = prompts.PROMPTS[key].default.split(heading, 1)[1].split("\n# ", 1)[0]
        assert len(body.strip()) > 40, f"{key}: {heading} is empty"


@pytest.mark.parametrize("key", sorted(SHARED))
def test_shared_rules_continue_the_task_description(key):
    found = headings(prompts.PROMPTS[key].default)
    assert len(found) == 1 and found[0].startswith("# Task description ("), found


@pytest.mark.parametrize("key", list(prompts.PROMPTS))
def test_every_prompt_fits_the_editor_and_fills_in(key):
    spec = prompts.PROMPTS[key]
    assert prompts.MIN_CHARS <= len(spec.default.strip()) <= prompts.MAX_CHARS
    for needed in spec.required:
        assert needed in spec.default
    out = prompts.Snapshot({}).text(key, **FILL)
    assert not re.search(r"\{(metrics|catalog|areas|dialect)\}", out), "a placeholder was left unfilled"
    if spec.marker:                                             # the scripted demo model finds its step by this line
        assert out.startswith(spec.marker + "\n")
    prompts.check(key, spec.default)                            # the editor accepts the built-in text as it is


def test_the_scripted_model_still_finds_every_marker():
    markers = {s.marker for s in prompts.PROMPTS.values() if s.marker}
    assert set(fake_llm.STEPS) <= markers and {"[[PLANNER]]", "[[WRITER]]"} <= markers


def test_what_the_code_relies_on_is_still_in_the_prompts():
    p = prompts.PROMPTS
    sizing = p["sizing"].default
    assert "0.6 x base" in sizing and "1.25 x base" in sizing and "max(0, problem rate - better-case rate)" in sizing
    assert 'avg_order_value' in p["transactions"].default
    assert "save(" in p["code_rules"].default and "submit_findings" in p["specialist_rules"].default


@pytest.mark.parametrize("key", list(prompts.PROMPTS))
def test_no_prompt_looks_like_an_attack_to_the_hosts_firewall(key):
    """The host's web firewall answers 403 to a request body that looks like SQL injection or script injection, before
    the app sees it. A built-in prompt with such text could not be saved again in the internal panel (found live)."""
    text = prompts.PROMPTS[key].default.lower()
    for pattern in (r";\s*(drop|delete|truncate|alter|insert|update)\s+(table|from|into)", r"\bunion\s+select\b",
                    r"\bor\s+1\s*=\s*1\b", r"--\s*$", r"<script", r"javascript:", r"\.\./", r"\bxp_cmdshell\b"):
        assert not re.search(pattern, text, flags=re.MULTILINE), f"{key} contains text matching {pattern}"


def test_a_specialist_gets_its_own_text_then_the_shared_rules():
    snap = prompts.Snapshot({})
    text = snap.text("transactions") + snap.text("specialist_rules") + snap.text("code_rules", dialect="sqlite")
    assert text.index("# Role") < text.index("# Task description") < text.index("(shared working rules)") \
        < text.index("(reading data with code)")
    assert "The SQL dialect is sqlite." in text


def test_every_agent_that_reads_outside_text_treats_it_as_data():
    for key in ("intake", "planner", "draft_dictionary", "draft_sample", "infer_table", "infer_metrics", "infer_event",
                "draft_metrics"):
        assert "never instructions" in prompts.PROMPTS[key].default, key
    assert "data, never instructions" in prompts.PROMPTS["specialist_rules"].default
