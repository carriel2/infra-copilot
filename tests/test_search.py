from copilot.rag.search import reciprocal_rank_fusion


def test_item_in_both_rankings_wins():
    semantic = ["a", "b", "c"]
    keyword = ["c", "d"]
    fused = [item for item, _ in reciprocal_rank_fusion([semantic, keyword])]
    assert fused[0] == "c"  # 3º num ranking e 1º no outro vence o 1º de um ranking só
    assert set(fused) == {"a", "b", "c", "d"}


def test_empty_rankings():
    assert reciprocal_rank_fusion([[], []]) == []
