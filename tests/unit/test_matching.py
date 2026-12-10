"""Title folding and similarity used for MangaDex suggestions."""

from __future__ import annotations

from kamome.domain.matching import best_similarity, fold_title, similarity


def test_fold_keeps_every_script() -> None:
    assert fold_title("Sample Saga: Tome 2!") == "sample saga tome 2"
    assert fold_title("Éclair d'été") == "eclair d ete"
    assert fold_title("SAMPLE SAGA 学園") == "sample saga 学園"
    assert fold_title("Straße") == "strasse"


def test_other_script_suffix_is_not_an_exact_match() -> None:
    assert similarity("Sample Saga", "SAMPLE SAGA 学園") < 1.0
    assert best_similarity("Sample Saga", ["Sample Saga Academy", "SAMPLE SAGA 学園"]) < 1.0
    assert similarity("Sample Saga", "sample-saga") == 1.0
