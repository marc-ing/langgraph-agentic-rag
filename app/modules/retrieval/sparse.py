import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass


_TOKEN_PATTERN = re.compile(r"[a-z0-9]+|[\u3400-\u4dbf\u4e00-\u9fff]+")


@dataclass(frozen=True)
class SparseVector:
    indices: tuple[int, ...]
    values: tuple[float, ...]

    def __post_init__(self) -> None:
        if len(self.indices) != len(self.values):
            raise ValueError("Sparse vector indices and values must have equal length")
        if any(index < 0 for index in self.indices):
            raise ValueError("Sparse vector indices must be non-negative")
        if tuple(sorted(set(self.indices))) != self.indices:
            raise ValueError("Sparse vector indices must be unique and sorted")
        if not all(math.isfinite(value) and value > 0 for value in self.values):
            raise ValueError("Sparse vector values must be finite and positive")


class HashedSparseEncoder:
    """Deterministic multilingual lexical encoder for Qdrant sparse retrieval.

    Latin words/numbers are kept as tokens. CJK runs produce unigrams and
    overlapping bigrams so exact terms and short phrases both remain searchable.
    Feature hashing keeps the schema fixed and avoids a mutable global vocabulary.
    """

    def __init__(self, *, hash_space: int = 1_048_576) -> None:
        if hash_space < 65_536:
            raise ValueError("Sparse hash space must contain at least 65536 features")
        self._hash_space = hash_space

    @property
    def revision(self) -> str:
        return f"hashed-cjk-bigram-v1-{self._hash_space}"

    def encode(self, text: str) -> SparseVector:
        counts = Counter(self._tokens(text))
        if not counts:
            return SparseVector((), ())
        hashed: Counter[int] = Counter()
        for token, frequency in counts.items():
            index = int.from_bytes(
                hashlib.sha256(token.encode("utf-8")).digest()[:8],
                "big",
            ) % self._hash_space
            hashed[index] += 1.0 + math.log(frequency)
        norm = math.sqrt(sum(value * value for value in hashed.values())) or 1.0
        ordered = sorted(hashed.items())
        return SparseVector(
            indices=tuple(index for index, _ in ordered),
            values=tuple(value / norm for _, value in ordered),
        )

    @staticmethod
    def _tokens(text: str) -> tuple[str, ...]:
        tokens: list[str] = []
        for raw in _TOKEN_PATTERN.findall(text.casefold()):
            if raw.isascii():
                tokens.append(raw)
                continue
            characters = tuple(raw)
            tokens.extend(characters)
            tokens.extend(
                "".join(characters[index : index + 2])
                for index in range(len(characters) - 1)
            )
        return tuple(tokens)
