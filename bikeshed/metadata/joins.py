from __future__ import annotations

import enum
from collections import defaultdict

from .. import config, t


class MergeStrategy(enum.Enum):
    VALUE = "value"
    LIST = "list"
    DICT = "dict"
    BOOL_SET = "bool_set"
    DD_LIST = "dd_list"

    def copy(self, val: t.Any) -> t.Any:
        match self:
            case MergeStrategy.VALUE:
                return val
            case MergeStrategy.LIST:
                return list(val)
            case MergeStrategy.DICT | MergeStrategy.BOOL_SET:
                return dict(val)
            case MergeStrategy.DD_LIST:
                return defaultdict(list, {k: list(v) for k, v in val.items()})

    def combine(self, a: t.Any, b: t.Any) -> t.Any:
        match self:
            case MergeStrategy.VALUE:
                return b
            case MergeStrategy.LIST:
                return [*a, *b]
            case MergeStrategy.DICT | MergeStrategy.BOOL_SET:
                return {**a, **b}
            case MergeStrategy.DD_LIST:
                merged: defaultdict[str, list[t.Any]] = defaultdict(list)
                for k, v in a.items():
                    merged[k].extend(v)
                for k, v in b.items():
                    merged[k].extend(v)
                return merged

    def apply(self, base: t.Any, delta: t.Any) -> t.Any:
        if self is MergeStrategy.BOOL_SET:
            merged = config.BoolSet(base, default=base.default)
            merged.update(delta)
            return merged
        return self.combine(base, delta)
