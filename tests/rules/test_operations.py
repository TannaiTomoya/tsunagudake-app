import pytest

from tsunagu_rules.operations import Measurement, compare, recovery


@pytest.mark.parametrize(
    ("minutes", "other", "errors", "duplicates", "answer"),
    [
        (8, 0, 0, 0, "継続候補"),
        (8, 3, 0, 0, "修正して再試行"),
        (10, 0, 0, 0, "修正して再試行"),
        (5, 0, 1, 0, "現行手順に戻す"),
        (5, 0, 0, 1, "現行手順に戻す"),
    ],
)
def test_t73_compare(
    minutes: int, other: int, errors: int, duplicates: int, answer: str
) -> None:
    assert compare([]).recommendation == "未実施"
    result = compare([Measurement(10, minutes, 1, other, 3, 2, errors, duplicates)])
    assert result.recommendation == answer and result.fewer_fields == 1


def test_t74_recovery_first_n_with_no_loss() -> None:
    for fixed in (0, 1, 9000, 20000):
        for each in (0, 500, 1000):
            for price in (500, 1000, 3500):
                for n in (0, 2, 10):
                    for received in (0, 3000, 50000):
                        metric = recovery(fixed, each, price, n, received)
                        assert metric.balance == received - fixed - each * n
                        for gap, needed in (
                            (fixed, metric.break_even),
                            (-metric.balance, metric.remaining),
                        ):
                            expected = next(
                                (j for j in range(101) if (price - each) * j >= gap),
                                None,
                            )
                            assert needed == expected
