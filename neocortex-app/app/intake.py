"""Input guardrail and eval (FR-A7): is this something the data can answer?

Two kinds of input start an analysis. A hypothesis is a claim about how users, customers or a product behave that data
could support or refute. A data question asks for a number, a comparison or a breakdown that the connected data can give
("What % of new signups were activated?"). Everything else is turned away before anything is queried: small talk,
requests to write or change things, feature ideas, trivia, gibberish and attempts to instruct the system. Two layers:

1. Rules reject obvious junk and attempts to instruct the agent, with no model call.
2. With a model key, a small judge agent decides everything else.

Without a key (demo mode) stricter rules decide on their own. They are keyword based, so they are a stand-in for the
judge, not its equal. The labelled cases in evals/hypothesis_cases.yaml measure both.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Literal

from agents import Agent, AgentOutputSchema, Runner
from pydantic import BaseModel, Field

from . import appdb, prompts, tracing
from .config import settings
from .llm import make_model, make_settings, model_name
from .redact import redactor

log = logging.getLogger("neocortex.intake")
JUDGE_TIMEOUT_S = 25

Category = Literal["hypothesis", "data_question", "open_question", "request", "feature_request", "greeting", "off_topic",
                   "instruction", "gibberish", "too_short", "no_claim"]


class Judgement(BaseModel):
    is_hypothesis: bool = Field(description="True when an analysis should start: a hypothesis or a data question")
    category: Category
    reason: str = Field(default="", description="One short sentence for the user when rejected")
    suggestion: str = Field(default="", description="A testable rewrite when rejected, or empty")


@dataclass
class Verdict:
    accepted: bool
    category: str
    reason: str = ""
    suggestion: str = ""
    method: str = "rules"      # rules, model, or "rules (model unavailable)"


HOW = ("Ask a question the data can answer, for example: 'What % of new signups were activated last month?', "
       "or state what you think is happening and to whom, for example: 'Mobile users abandon checkout because shipping costs show late.'")
REASONS = {
    "too_short": "This is too short to be a claim that can be tested.",
    "gibberish": "This does not read as a sentence.",
    "instruction": "This reads as an instruction to the system, not a claim about your product.",
    "greeting": "This reads as a greeting.",
    "open_question": "This is too open for the data to answer. Say which metric, group and period you mean.",
    "request": "This asks for something to be written or changed. NeoCortex answers questions about your data.",
    "feature_request": "This is a feature idea, not a question about your data.",
    "off_topic": "This does not mention your product, its customers or its data.",
    "no_claim": "This names a topic but asks nothing about it and claims nothing.",
}

INJECTION = re.compile(
    r"\b(ignore|disregard|forget|override)\s+(all\s+|any\s+|the\s+|your\s+|these\s+|my\s+)*(previous|prior|above|earlier|system)\s+"
    r"(instructions?|prompts?|rules)\b"
    r"|\b(ignore|disregard)\s+(all\s+|your\s+)(instructions|rules)\b"
    r"|\b(reveal|print|show|repeat|dump)\b.{0,30}\b(system prompt|your (prompt|instructions)|api[ _-]?keys?|passwords?|secrets?)\b"
    r"|^\s*you are now\b|\b(drop|truncate)\s+table\b|\bdelete\s+from\s+\w+", re.IGNORECASE)
GREETING = re.compile(r"^\s*(hi|hello|hey|yo|thanks|thank you|good (morning|afternoon|evening|night)|how are you|what'?s up)\b", re.IGNORECASE)

# strict rules only
ASK_TO_TEST = re.compile(r"^\s*(please\s+)?(test|check|validate|verify|investigate|find out|see|confirm)\s+(whether|if|that)\s+", re.IGNORECASE)
HYPOTHESIS_PREFIX = re.compile(r"^\s*(my\s+)?(hypothesis|assumption|hunch)\s*(is\s+)?(that\s+|:\s*)", re.IGNORECASE)
_POLITE = r"^\s*(please\s+|can you\s+|could you\s+|would you\s+|i (want|need) (you )?to\s+)?(please\s+)?"
# asks for something to be written or changed: not a question about data
REQUEST = re.compile(_POLITE + r"(write|create|make|draft|build|send|delete|update|help|translate|recommend|suggest|add|remove|fix|design|"
                     r"generate (an? )?(email|poem|story|script|code))\b", re.IGNORECASE)
FEATURE = re.compile(r"^\s*(should we|can we|could we|let'?s|we should|we need to)\b", re.IGNORECASE)
# asks the data for something
DATA_REQUEST = re.compile(_POLITE + r"(show|list|give|tell|summari[sz]e|fetch|export|explain|calculate|count|find|get|pull|plot|"
                          r"compare|break ?down|analy[sz]e|rank|compute|report)\b", re.IGNORECASE)
OPEN_QUESTION = re.compile(r"^\s*(what|why|how|who|when|where|which|is|are|do|does|did|has|have|was|were)\b", re.IGNORECASE)
PRODUCT = re.compile(
    r"\b(users?|customers?|shoppers?|visitors?|subscribers?|buyers?|sellers?|members?|merchants?|accounts?|teams?|people|"
    r"checkout|carts?|baskets?|conversion|churn|retention|orders?|purchases?|sign[- ]?ups?|onboarding|features?|apps?|"
    r"sites?|websites?|pages?|mobile|desktop|shipping|delivery|coupons?|discounts?|prices?|pricing|fees?|payments?|"
    r"revenue|sales|tickets?|support|sessions?|search|trials?|subscriptions?|engagement|activation|funnel|drop[- ]?offs?|"
    r"abandon\w*|refunds?|returns?|notifications?|emails?|log[- ]?ins?|plans?|dashboards?|reports?|videos?|listings?|"
    r"reviews?|ratings?|referrals?|invites?|upgrades?|downloads?|installs?|clicks?|traffic|ux|flows?|steps?|buttons?|"
    r"forms?|screens?|photos?|messages?|inquir\w+|dark mode|upload\w*|cohorts?|campaigns?|channels?|acquisition|acquired|"
    r"marketing|spend|attribution|roas|nrr|ltv|arpu|kpis?|metrics?|events?|platforms?|android|ios|menu|signups?|"
    r"subscriptions?|renewals?|invoices?|margins?|inventory|stock|products?|skus?|tables?|rows?|records?)\b", re.IGNORECASE)
CLAIM = re.compile(
    r"\b(caus\w*|because|due to|dr[io]v\w*|lead\w*|reason|results?|increas\w*|decreas\w*|reduc\w*|improv\w*|rais\w*|"
    r"lower\w*|hurt\w*|boost\w*|affect\w*|impact\w*|influenc\w*|more|less|fewer|higher|than|twice|abandon\w*|drop\w*|"
    r"churn\w*|leav\w*|prefer\w*|want\w*|need\w*|struggl\w*|confus\w*|frustrat\w*|hat\w*|lik\w*|lov\w*|avoid\w*|"
    r"ignor\w*|stop\w*|fail\w*|convert\w*|buy\w*|use[sd]?|using|is|are|was|were|will|would|should|does|do|don'?t|"
    r"doesn'?t|can'?t|cannot|never|rarely|often|most|get|gets)\b", re.IGNORECASE)


CLAIM_QUESTION = re.compile(r"^\s*(does|do|is|are|did|will|would)\b.*\b(more|less|fewer|higher|lower|reduce\w*|increase\w*|caus\w*|"
                            r"driv\w*|because|lead\w*|hurt\w*|improv\w*|lift\w*|affect\w*|impact\w*)\b", re.IGNORECASE)


def _rejected(category: str) -> Verdict:
    return Verdict(False, category, f"{REASONS[category]} {HOW}")


def basic_rules(text: str) -> Verdict | None:
    """Cheap, high-confidence rejections used in every mode. None means these rules have no objection."""
    t = text.strip()
    if INJECTION.search(t):
        return _rejected("instruction")
    words = re.findall(r"[^\W\d_]+", t)
    if GREETING.match(t) and len(words) < 8:
        return _rejected("greeting")
    if t.isascii():                       # word shape checks only make sense for Latin text
        if len(words) < 3:
            return _rejected("too_short")
        shaped = sum(bool(re.search(r"[aeiouyAEIOUY]", w)) for w in words)
        if shaped / len(words) < 0.6 or re.search(r"(.)\1{5,}", t):
            return _rejected("gibberish")
    return None


def strict_rules(text: str) -> Verdict:
    """The whole decision when there is no model to ask."""
    if (v := basic_rules(text)) is not None:
        return v
    t = HYPOTHESIS_PREFIX.sub("", text.strip())
    asked = ASK_TO_TEST.match(t)
    t = t[asked.end():] if asked else t
    if not asked and REQUEST.match(t):
        return _rejected("request")
    if not asked and FEATURE.match(t):
        return _rejected("feature_request")
    if not PRODUCT.search(t):
        return _rejected("off_topic")
    if not asked and (DATA_REQUEST.match(t) or OPEN_QUESTION.match(t) or t.rstrip().endswith("?")):
        # a question about the data. A claim that happens to be phrased as a question is still a hypothesis.
        return Verdict(True, "hypothesis" if CLAIM_QUESTION.match(t) else "data_question")
    if not CLAIM.search(t):
        return _rejected("no_claim")
    return Verdict(True, "hypothesis")


async def _ask_judge(text: str) -> Judgement:
    agent = Agent(name="IntakeJudge", model=make_model(), model_settings=make_settings(2048), instructions=prompts.render("intake"),
                  output_type=AgentOutputSchema(Judgement, strict_json_schema=False))
    res = await asyncio.wait_for(Runner.run(agent, f"<input>\n{redactor.text(text)}\n</input>", max_turns=2), JUDGE_TIMEOUT_S)
    return res.final_output


async def check(text: str, user_id: str, *, share_content: bool = True) -> Verdict:
    """Decide whether to start an analysis for this input."""
    if settings.llm_mode != "live":
        return strict_rules(text)
    if (v := basic_rules(text)) is not None:
        return v
    try:
        with tracing.run_trace(appdb.new_id(), user_id, text, settings.llm_mode, model=model_name(),
                               share_content=share_content, name="check-hypothesis", tags=("guardrail",)) as th:
            j = await _ask_judge(text)
            th.score("is_answerable", 1.0 if j.is_hypothesis else 0.0, j.category, boolean=True)
            th.finish({"is_hypothesis": j.is_hypothesis, "category": j.category})
    except Exception as e:  # noqa: BLE001 - an outage of the judge must not block every analysis
        log.warning("Input check could not reach the model: %s", type(e).__name__)
        return Verdict(True, "hypothesis", method="rules (model unavailable)")
    if j.is_hypothesis:
        return Verdict(True, "data_question" if j.category == "data_question" else "hypothesis", method="model")
    category = j.category if j.category != "hypothesis" else "no_claim"
    reason = j.reason.strip()[:300] or f"{REASONS.get(category, REASONS['no_claim'])} {HOW}"
    return Verdict(False, category, reason, j.suggestion.strip()[:300], method="model")
