from __future__ import annotations

from typing import Annotated, Any, Literal, TypedDict

from langgraph.graph.message import add_messages


class AgentState(TypedDict):
    messages: Annotated[list, add_messages]
    user_goal: str
    session_id: str
    task_id: str
    plan: list[str]
    research_plan: dict[str, Any]
    route: Literal["tools", "research", "direct", ""]
    tool_results: list[dict[str, Any]]
    citations: list[dict[str, Any]]
    exports: list[dict[str, Any]]
    reflection: str
    should_retry: bool
    retry_hint: str
    iteration: int
    final_answer: str
    status: str
    error: str
    # 考研: rule-based intent (guardrails.detect_kaoyan_intent) and derived notes /
    # number-validation results ({"notes": [...], "validation": {...}}).
    intent: dict[str, Any]
    facts: dict[str, Any]
