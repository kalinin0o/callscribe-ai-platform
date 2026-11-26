"""Format detection and three small adapters into the shared dialogue model."""
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
import math
import re
import unicodedata

from app.modules.files.dialogue_models import Dialogue, Message


class InvalidExcel(ValueError):
    pass


FORMATS = {
    "dialogues": ("УТ", "Диалог"),
    "utterances": ("УТ клиента", "Реплика", "Роль"),
    "infinity": ("id_infinity_connection", "role_name", "text", "begin_time"),
}
INFINITY_METADATA = ("begin_time", "УТ Головного клиента", "Головной клиент", "end_time", "duration",
                     "operator_sentiment", "client_negative_totalweight", "info_event")


def normalize_header(value) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).strip().lstrip("\ufeff").split()).casefold()


def detect_format(header) -> tuple[str, dict[str, int]]:
    columns = {}
    for index, cell in enumerate(header):
        name = normalize_header(cell.value)
        if not name:
            continue
        if name in columns:
            raise InvalidExcel(f"Повторяющийся заголовок колонки: {str(cell.value).strip()}")
        columns[name] = index
    matches = [name for name, required in FORMATS.items() if all(normalize_header(key) in columns for key in required)]
    if len(matches) > 1:
        raise InvalidExcel("Неоднозначный формат Excel: найдены полные наборы колонок нескольких форматов (" + ", ".join(matches) + ")")
    if not matches:
        raise InvalidExcel("Нужны колонки: УТ / Диалог; УТ клиента / Реплика / Роль; либо id_infinity_connection / role_name / text / begin_time")
    return matches[0], columns


@dataclass
class ExcelRow:
    number: int
    values: dict
    types: dict

    def value(self, name):
        key = normalize_header(name)
        if self.types.get(key) in {"f", "e"}:
            raise InvalidExcel(f"Строка {self.number}: формула или Excel-ошибка в колонке {name}")
        return self.values.get(key)

    def text(self, name):
        value = self.value(name)
        text = "" if value is None else str(value).strip()
        if not text or len(text) > 32767:
            raise InvalidExcel(f"Строка {self.number}: колонка {name} должна быть непустой, до 32767 символов")
        return text


def whole_dialogues(rows) -> list[Dialogue]:
    return [Dialogue(external_id=row.text("УТ"), messages=[Message(role=None, text=row.text("Диалог"))]) for row in rows]


def utterance_dialogues(rows) -> list[Dialogue]:
    groups = OrderedDict()
    for row in rows:
        groups.setdefault(row.text("УТ клиента"), []).append(Message(role=row.text("Роль"), text=row.text("Реплика")))
    return [Dialogue(external_id=key, messages=value) for key, value in groups.items()]


def metadata_value(value, row_number):
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, int):
        # BSON integers are signed int64. Preserve larger identifiers as exact strings.
        return value if -(2 ** 63) <= value < 2 ** 63 else str(value)
    if isinstance(value, float) and math.isfinite(value):
        return value
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    raise InvalidExcel(f"Строка {row_number}: неподдерживаемое значение метаданных")


def timestamp(value, row_number):
    """Return (domain, sortable seconds); do not infer numeric Excel days or timezones."""
    if value is None or isinstance(value, str) and not value.strip():
        return None
    if isinstance(value, bool):
        raise InvalidExcel(f"Строка {row_number}: некорректный begin_time")
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=UTC)
        return "absolute", dt.astimezone(UTC).timestamp()
    if isinstance(value, date):
        return timestamp(datetime.combine(value, time.min), row_number)
    if isinstance(value, time):
        if value.tzinfo is not None:
            raise InvalidExcel(f"Строка {row_number}: время с часовым поясом требует даты")
        return "relative", value.hour * 3600 + value.minute * 60 + value.second + value.microsecond / 1000000
    if isinstance(value, timedelta):
        return "relative", value.total_seconds()
    if isinstance(value, (int, float)):
        if math.isfinite(value) and value >= 0:
            return "relative", value
    if isinstance(value, str):
        text = value.strip()
        try:
            number = Decimal(text.replace(",", "."))
        except InvalidOperation:
            number = None
        if number is not None:
            if number.is_finite() and number >= 0 and math.isfinite(float(number)):
                return "relative", number
        else:
            match = re.fullmatch(r"(\d+):([0-5]\d):([0-5]\d(?:[.,]\d+)?)", text)
            if match:
                hours, minutes, seconds = match.groups()
                return "relative", Decimal(hours) * 3600 + Decimal(minutes) * 60 + Decimal(seconds.replace(",", "."))
            try:
                dt = datetime.fromisoformat(text)
            except ValueError:
                dt = None
            if dt is not None:
                return timestamp(dt, row_number)
    raise InvalidExcel(f"Строка {row_number}: некорректный begin_time; нужны секунды, HH:MM:SS или ISO-дата/время")


def infinity_dialogues(rows) -> list[Dialogue]:
    groups = OrderedDict()
    for row in rows:
        connection = row.text("id_infinity_connection")
        raw_role = row.value("role_name")
        if not isinstance(raw_role, str) or not raw_role.strip() or raw_role.strip().casefold() in {"none", "null", "nan"}:
            raise InvalidExcel(f"Строка {row.number}: role_name должен содержать непустое название роли")
        role = row.text("role_name")
        text = row.text("text")
        key = timestamp(row.value("begin_time"), row.number)
        metadata = {name: metadata_value(row.value(name), row.number) for name in INFINITY_METADATA
                    if normalize_header(name) in row.values}
        metadata["source_row"] = row.number
        groups.setdefault(connection, []).append((key, Message(role=role, text=text, metadata=metadata)))
    result = []
    for connection, entries in groups.items():
        timed = [(key, message) for key, message in entries if key is not None]
        if len({key[0] for key, _ in timed}) > 1:
            raise InvalidExcel(f"Разговор {connection}: нельзя смешивать абсолютные даты и относительное время begin_time")
        # Stable sort only timed slots. Missing timestamps retain their exact source positions.
        ordered = iter(message for _, message in sorted(timed, key=lambda pair: pair[0][1]))
        messages = [next(ordered) if key is not None else message for key, message in entries]
        result.append(Dialogue(external_id=connection, messages=messages,
                               metadata={"id_infinity_connection": connection}))
    return result


CONVERTERS = {"dialogues": whole_dialogues, "utterances": utterance_dialogues, "infinity": infinity_dialogues}
