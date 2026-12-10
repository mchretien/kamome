def test_bare_ranges_for_the_volume_picker() -> None:
    from decimal import Decimal

    from kamome.domain.query import parse_ranges

    assert [str(r) for r in parse_ranges("1-13, 20, 25 à 27")] == ["1-13", "20", "25-27"]
    assert [str(r) for r in parse_ranges("13-1")] == ["1-13"]
    assert parse_ranges("") == () and parse_ranges("abc") == ()
    assert Decimal(7) in parse_ranges("5-9")[0]
