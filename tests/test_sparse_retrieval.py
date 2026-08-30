import math

from app.modules.retrieval.sparse import HashedSparseEncoder, SparseVector


def test_sparse_encoder_is_deterministic_normalized_and_multilingual():
    encoder = HashedSparseEncoder(hash_space=65_536)

    first = encoder.encode("项目 A October 2026 交付")
    second = encoder.encode("项目 A October 2026 交付")

    assert first == second
    assert first.indices == tuple(sorted(set(first.indices)))
    assert math.isclose(
        math.sqrt(sum(value * value for value in first.values)),
        1.0,
    )
    assert len(first.indices) >= 5


def test_sparse_encoder_handles_empty_text_without_invalid_values():
    assert HashedSparseEncoder().encode("  ，。！") == SparseVector((), ())


def test_sparse_vector_rejects_unsorted_or_non_finite_values():
    try:
        SparseVector((2, 1), (0.5, 0.5))
    except ValueError as exc:
        assert "sorted" in str(exc)
    else:
        raise AssertionError("unsorted sparse indices were accepted")

    try:
        SparseVector((1,), (float("nan"),))
    except ValueError as exc:
        assert "finite" in str(exc)
    else:
        raise AssertionError("non-finite sparse value was accepted")
