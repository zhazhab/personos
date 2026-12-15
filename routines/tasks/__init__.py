"""Built-in task handlers for PersonOS routines."""
from __future__ import annotations

from typing import Any, Callable

from . import daily_morning_brief, memory_dream, weekly_training_plan, weekly_training_review

TaskFn = Callable[[dict[str, Any]], dict[str, Any]]

HANDLERS: dict[str, TaskFn] = {
    "daily_morning_brief": daily_morning_brief.run,
    "weekly_training_review": weekly_training_review.run,
    "weekly_training_plan": weekly_training_plan.run,
    "memory_dream": memory_dream.run,
}


def get_handler(name: str) -> TaskFn | None:
    return HANDLERS.get(name)
