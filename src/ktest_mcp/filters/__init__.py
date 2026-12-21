"""The filters of the answers: one pipeline for each answer of a tool.

A filter removes data from an answer before the agent gets it:
- k8s.py: the filters of a Kubernetes object (kind "k8s_object").
- files.py: the filters of the content of a file (kind "file").

The field `filters` of a profile holds the filters of each answer, in order (profiles.py).
A tool gives each Kubernetes object and each file to filtered(), with the filters of its profile.
tests/tool_enforcement/test_filters.py fails if a tool gives such an answer without filtered().

To add a filter:
1. Write a function that changes the data in place, in k8s.py or files.py.
2. Add a constant FILTER_<NAME> = Filter("<module>.<name>", <kind>, <function>).
3. Add the constant to filters= of each profile that must have it."""

import copy
import dataclasses
from collections.abc import Callable
from typing import Any, Literal

# The data that a filter changes:
# - "k8s_object": a Kubernetes object, as the API gives it.
# - "file": the dict {"path", "text", "truncated"} of a file that a tool read.
Kind = Literal["k8s_object", "file"]


@dataclasses.dataclass(frozen=True)
class Filter:
    """One step of the pipeline: a function that removes data from one kind of data."""

    name: str  # the name in the start log, for example "k8s.secrets"
    kind: Kind  # the data that apply changes
    apply: Callable[[dict[str, Any]], None]  # changes the data in place


def filtered(filters: tuple[Filter, ...], kind: Kind, data: dict[str, Any]) -> dict[str, Any]:
    """Run each filter of this kind on the data, in the order of filters.

    Returns:
        The data as it is if no filter has this kind. Else a copy of the data, after each filter of this
        kind. The data of the caller does not change.

    Raises:
        Nothing."""
    steps = [f for f in filters if f.kind == kind]
    if not steps:
        return data
    found = copy.deepcopy(data)
    for step in steps:
        step.apply(found)
    return found
