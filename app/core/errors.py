class DomainError(Exception):
    """Base exception for expected business-rule failures."""

    code = "DOMAIN_ERROR"

    def __init__(self, message: str = "Business rule rejected the operation") -> None:
        super().__init__(message)

