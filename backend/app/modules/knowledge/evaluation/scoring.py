"""Deterministic checks are diagnostics, never factual correctness proofs."""
import re
import unicodedata
from statistics import mean
from app.modules.knowledge.schemas import KnowledgeSearchHit, RAGResponse
from .models import Case

DASHES = str.maketrans({char: "-" for char in "‐‑‒–—−﹣－"})

def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower().replace("ё", "е").translate(DASHES)
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)
    text = re.sub(r"(?<![a-zа-я])(?:kilowatts?|киловатт(?:а|ов)?|kw|квт)(?!\w)", "квт", text)
    text = re.sub(r"(?<=\d)[ \u00a0\u202f](?=\d{3}(?:\D|$))", "", text)
    text = re.sub(r"(?<=\d)\s*-\s*(?=\d)", "-", text)
    text = re.sub(r"(?<=\d)\s*(?=квт\b)", " ", text)
    return " ".join(text.split())

def contains(text: str, term: str) -> bool:
    return bool(re.search(r"(?<![\w.-])" + re.escape(normalize(term)) + r"(?!\w|[.,]\d)", normalize(text)))

def retrieval_score(case: Case, hits: list[KnowledgeSearchHit], documents: dict[str, str]) -> dict:
    # A page is one labeled relevant source, however many chunks it contains.
    eligible = case.reviewed and not case.should_abstain and case.expected_page is not None
    relevant, seen = [], set()
    for rank, hit in enumerate(hits[:5], 1):
        if hit.chunk_id in seen:
            continue
        seen.add(hit.chunk_id)
        if eligible and documents.get(hit.document_id) == case.expected_document_id and hit.page_number == case.expected_page:
            relevant.append(rank)
    first = relevant[0] if relevant else None
    return {"eligible": eligible, "hit_at_5": int(bool(first)) if eligible else None,
        "recall_at_5": int(bool(first)) if eligible else None,
        "reciprocal_rank_at_5": 1 / first if first else 0.0 if eligible else None,
        "relevant_chunks_at_5": len(relevant) if eligible else None, "first_relevant_rank": first}

POWER = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?:-\d+(?:\.\d+)?)? квт\b")
SUBJECT = re.compile(r"(?P<motor>(?:электро)?двигател\w*(?:\s+горел\w*)?|мотор\w*)|(?P<burner>горел\w*)")

def parameter_consistent(case: Case, answer: str) -> bool:
    if case.parameter not in {"burner_power", "motor_power"}:
        return True
    target = "motor" if case.parameter == "motor_power" else "burner"
    text = normalize(answer)
    for clause in re.split(r"[;!?]|(?<!\d)\.|\.(?!\d)", text):
        subjects = list(SUBJECT.finditer(clause))
        for value in POWER.finditer(clause):
            preceding = [item for item in subjects if item.end() <= value.start()]
            subject = preceding[-1].lastgroup if preceding else None
            expected = any(contains(value.group(), term) for term in case.expected_terms)
            if (expected and subject is not None and subject != target) or (subject == target and not expected):
                return False
    return True

def answer_score(case: Case, response: RAGResponse, documents: dict[str, str]) -> dict:
    if case.should_abstain:
        text = normalize(response.answer)
        refusal = bool(re.search(r"не найден|недостаточ|нет информац|не содерж", text))
        correct = response.insufficient_context and refusal and not response.sources and not POWER.search(text)
        return {"passed": correct, "reviewed": case.reviewed, "abstention_correct": correct,
            "terms_present": None, "source_correct": None, "parameter_consistent": None}
    terms = all(contains(response.answer, term) for term in case.expected_terms)
    source = bool(response.sources) and all(
        documents.get(item.document_id) == case.expected_document_id
        and (case.expected_page is None or item.page_number == case.expected_page) for item in response.sources)
    consistent = parameter_consistent(case, response.answer)
    return {"passed": not response.insufficient_context and terms and source and consistent,
        "reviewed": case.reviewed, "abstention_correct": not response.insufficient_context,
        "terms_present": terms, "source_correct": source, "parameter_consistent": consistent,
        "source_label_complete": case.expected_page is not None}

def aggregate(results: list[dict]) -> dict:
    retrieval = [row["retrieval"] for row in results if row["retrieval"]["eligible"]]
    ranks = [row["first_relevant_rank"] for row in retrieval if row["first_relevant_rank"] is not None]
    answers = [row for row in results if row.get("answer_evaluation") is not None]
    reviewed = [row for row in answers if row["answer_evaluation"]["reviewed"]]
    return {"questions": len(results), "errors": sum(row.get("error") is not None for row in results),
        "retrieval_labeled_questions": len(retrieval), "hit_at_5": mean(row["hit_at_5"] for row in retrieval) if retrieval else None,
        "recall_at_5": mean(row["recall_at_5"] for row in retrieval) if retrieval else None,
        "mrr_at_5": mean(row["reciprocal_rank_at_5"] for row in retrieval) if retrieval else None,
        "relevant_chunks_at_5": sum(row["relevant_chunks_at_5"] for row in retrieval),
        "mean_first_relevant_rank_on_hits": mean(ranks) if ranks else None,
        "answer_checks": len(answers), "answer_check_passes": sum(row["answer_evaluation"]["passed"] for row in answers),
        "reviewed_answer_checks": len(reviewed),
        "reviewed_answer_check_pass_rate": mean(row["answer_evaluation"]["passed"] for row in reviewed) if reviewed else None}
