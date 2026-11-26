from typing import Mapping
from app.modules.analyses.schemas import AnalysisSummary, Category


def summarize(counts: Mapping[Category, int]) -> AnalysisSummary:
    normalized = {category: counts.get(category, 0) for category in ("yes", "no", "unknown")}
    total = sum(normalized.values())
    return AnalysisSummary(total_dialogues=total, counts=normalized,
        percentages={category: round(count * 100 / total, 2) if total else 0.0
                     for category, count in normalized.items()})
