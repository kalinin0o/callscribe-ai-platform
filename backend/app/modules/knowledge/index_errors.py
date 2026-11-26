class IndexingError(Exception):
    """Safe error text only; never wrap raw provider responses or document text."""


class IndexLeaseLost(Exception):
    pass
