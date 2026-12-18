"""AIX の試行と運営費。確定した成果報酬とは独立して扱う。"""

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Measurement:
    old_minutes: int
    new_minutes: int
    old_other: int
    new_other: int
    old_fields: int
    new_fields: int
    errors: int
    duplicates: int


@dataclass(frozen=True)
class Comparison:
    count: int
    saved: int
    total_saved: int
    fewer_fields: int
    errors: int
    duplicates: int
    recommendation: str


def compare(samples: Iterable[Measurement]) -> Comparison:
    rows = list(samples)
    saved = sum(r.old_minutes - r.new_minutes for r in rows)
    total = saved + sum(r.old_other - r.new_other for r in rows)
    errors = sum(r.errors for r in rows)
    duplicates = sum(r.duplicates for r in rows)
    if not rows:
        status = "未実施"
    elif errors or duplicates:
        status = "現行手順に戻す"
    elif saved > 0 and total > 0:
        status = "継続候補"
    else:
        status = "修正して再試行"
    return Comparison(
        len(rows),
        saved,
        total,
        sum(r.old_fields - r.new_fields for r in rows),
        errors,
        duplicates,
        status,
    )


@dataclass(frozen=True)
class Recovery:
    break_even: int | None
    expenses: int
    balance: int
    remaining: int | None


def recovery(
    fixed: int, per_org: int, price: int, active: int, collected: int
) -> Recovery:
    """目標は全社同額での試算。追加社数は実入金と追加原価で計算する。"""
    margin = price - per_org
    expenses = fixed + active * per_org

    def required(gap: int) -> int | None:
        if gap <= 0:
            return 0
        return (gap + margin - 1) // margin if margin > 0 else None

    return Recovery(
        required(fixed), expenses, collected - expenses, required(expenses - collected)
    )
