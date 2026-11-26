"""Small deterministic technical reranker. Public scores remain original cosine values."""
import re
import unicodedata
from collections.abc import Mapping, Sequence
from app.modules.knowledge.schemas import KnowledgeSearchHit

# Visual homoglyphs only: never transliterate R/P or conflate different series.
HOMOGLYPHS = str.maketrans("АВЕКМНОРСТХУІ", "ABEKMHOPCTXYI")
DASHES = str.maketrans({char: "-" for char in "‐‑‒–—−﹘﹣－"})
LETTERS = "A-ZАВЕКМНОРСТХУІ"
MODEL = re.compile(
    rf"(?<![\w])(?P<prefix>[{LETTERS}]{{1,12}})[\s_-]*(?P<number>\d{{1,6}})"
    rf"(?:(?P<attached>[{LETTERS}][{LETTERS}0-9]{{0,7}}(?:-[{LETTERS}0-9]{{1,5}})*)"
    rf"|[\s_-]+(?P<spaced>[{LETTERS}]{{1,3}}(?:\s*-\s*[{LETTERS}0-9]{{1,5}})*))?"
    rf"(?![\w])", re.IGNORECASE)
STOP_SUFFIXES = {"У", "В", "НА", "ПО", "ОТ", "ИЗ", "ДО", "С", "К", "О", "ДЛЯ", "КАК", "ЧТО",
                 "THE", "FOR", "AND", "IN", "OF", "AT", "TO", "CAN", "HOW", "HAS", "GET", "SET", "USE", "ARE", "IS", "ON"}

# Query intent -> label and compatible units. Rules are not tied to a vendor or model.
PROPERTIES = {
    "power": (r"\b(?:мощност\w*|power|heat(?:ing)? output)\b", r"(?<![a-zа-я])(?:квт|мвт|вт|kw|mw|w|ватт\w*|watt\w*)(?![a-zа-я])"),
    "pressure": (r"\b(?:давлен\w*|pressure)\b", r"(?<![a-zа-я])(?:мпа|кпа|па|mpa|kpa|pa|мбар|бар|bar|mbar)(?![a-zа-я])"),
    "temperature": (r"\b(?:температур\w*|temperature)\b", r"°\s*[cсf]|\bградус\w*"),
    "flow": (r"\b(?:расход\w*|производительност\w*|flow|capacity)\b", r"(?:кг|kg|м3|м³|m3|m³|л|l)\s*/\s*(?:ч|h|мин|min)\b"),
    "voltage": (r"\b(?:напряжен\w*|voltage)\b", r"\d\s*[вv]\b|\bвольт\w*"),
    "current": (r"\b(?:ток(?:а|ом|у)?|current)\b", r"\d\s*[аa]\b|\bампер\w*"),
}
PROPERTIES = {key: (re.compile(label, re.I), re.compile(unit, re.I)) for key, (label, unit) in PROPERTIES.items()}
MOTOR = re.compile(r"\b(?:(?:электро)?двигател\w*|электромотор\w*|motor|engine)\b", re.I)


def model_designations(text: str) -> set[str]:
    normalized = unicodedata.normalize("NFKC", text).translate(DASHES)
    models = set()
    for match in MODEL.finditer(normalized):
        suffix = match["attached"] or match["spaced"] or ""
        if match["spaced"] and suffix.upper() in STOP_SUFFIXES:
            suffix = ""
        suffix = re.sub(r"\s+", "", suffix).upper().translate(HOMOGLYPHS)
        prefix = match["prefix"].upper().translate(HOMOGLYPHS)
        models.add(f'{prefix}-{match["number"]}{suffix}')
    return models


def _related(left: str, right: str) -> bool:
    # A component part number is not automatically an explicit equipment mismatch.
    a, b = re.match(r"(.+?)-(\d+)", left), re.match(r"(.+?)-(\d+)", right)
    return a[1] == b[1] or a[2] == b[2]


def _power_context(text: str) -> tuple[bool, bool]:
    equipment, motor = False, False
    for match in PROPERTIES["power"][0].finditer(text):
        preceding = "\n".join([line for line in text[:match.start()].splitlines() if line.strip()][-2:])
        same_line = text[match.start():].split("\n", 1)[0]
        if MOTOR.search(preceding + " " + same_line):
            motor = True
        else:
            equipment = True
    return equipment, motor


def rerank_score(query: str, hit: KnowledgeSearchHit, metadata: Mapping | None = None) -> float:
    metadata = metadata or {}
    requested = model_designations(query)
    mentioned = model_designations(hit.text)
    names = [hit.filename]
    equipment_models = metadata.get("equipment_models", [])
    if isinstance(equipment_models, str):
        equipment_models = [equipment_models]
    elif not isinstance(equipment_models, (list, tuple)):
        equipment_models = []
    names.extend(value for value in equipment_models if isinstance(value, str))
    described = model_designations("\n".join(names))
    score = hit.score
    if requested:
        score += 0.35 * len(requested & mentioned) / len(requested)
        score += 0.10 * len(requested & described) / len(requested)
        if not requested & mentioned and any(_related(a, b) for a in requested for b in mentioned):
            score -= 0.60
        if described and not requested & described:
            score -= 0.35
    context = hit.text + "\n" + "\n".join(metadata.get(key, "") for key in ("parameter", "unit", "section") if isinstance(metadata.get(key, ""), str))
    properties = [key for key, (label, _) in PROPERTIES.items() if label.search(query)]
    if not properties:
        properties = [key for key, (_, unit) in PROPERTIES.items() if unit.search(query)]
    for key in properties:
        label, unit = PROPERTIES[key]
        if label.search(context):
            score += 0.20 / len(properties)
        if unit.search(context):
            score += 0.12 / len(properties)
    if "power" in properties:
        equipment, motor = _power_context(context)
        if MOTOR.search(query):
            score += 0.20 if motor else -0.25 if equipment else 0
        else:
            score += 0.20 if equipment else -0.45 if motor else 0
    return score


def rerank(query: str, hits: Sequence[KnowledgeSearchHit], metadata: Mapping[str, Mapping] | None = None) -> list[KnowledgeSearchHit]:
    metadata = metadata or {}
    return sorted(hits, key=lambda hit: (-rerank_score(query, hit, metadata.get(hit.chunk_id)), -hit.score, hit.chunk_id))
