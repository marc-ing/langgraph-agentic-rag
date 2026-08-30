from dataclasses import dataclass

from app.modules.retrieval.sparse import HashedSparseEncoder, SparseVector


@dataclass(frozen=True)
class ScopeDescriptor:
    folder_id: str
    name: str


@dataclass(frozen=True)
class ScopeRoute:
    selected: tuple[ScopeDescriptor, ...]
    fallback_used: bool


class KnowledgeScopeRouter:
    """Deterministic router whose candidate catalog is already permission-trimmed."""

    def __init__(self, *, max_scopes: int, hash_space: int = 1_048_576) -> None:
        if max_scopes <= 0:
            raise ValueError("Router max scopes must be positive")
        self._max_scopes = max_scopes
        self._encoder = HashedSparseEncoder(hash_space=hash_space)

    def route(
        self,
        *,
        question: str,
        allowed_scopes: tuple[ScopeDescriptor, ...],
    ) -> ScopeRoute:
        if not allowed_scopes:
            return ScopeRoute((), False)
        query_vector = self._encoder.encode(question)
        scored = [
            (self._similarity(query_vector, self._encoder.encode(scope.name)), scope)
            for scope in allowed_scopes
        ]
        matched = [item for item in scored if item[0] > 0]
        if matched:
            matched.sort(key=lambda item: (-item[0], item[1].name, item[1].folder_id))
            selected = tuple(scope for _, scope in matched[: self._max_scopes])
            return ScopeRoute(selected, False)
        selected = tuple(
            sorted(allowed_scopes, key=lambda item: (item.name, item.folder_id))[
                : self._max_scopes
            ]
        )
        return ScopeRoute(selected, True)

    @staticmethod
    def _similarity(left: SparseVector, right: SparseVector) -> float:
        right_map = dict(zip(right.indices, right.values, strict=True))
        return sum(
            value * right_map.get(index, 0.0)
            for index, value in zip(left.indices, left.values, strict=True)
        )
