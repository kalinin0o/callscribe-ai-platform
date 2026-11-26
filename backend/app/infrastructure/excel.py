from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring
from openpyxl import load_workbook


from app.modules.files.dialogue_models import Dialogue
from app.infrastructure.excel_formats import (
    CONVERTERS, FORMATS, INFINITY_METADATA, ExcelRow, InvalidExcel, detect_format, normalize_header,
)


@dataclass
class ParsedExcel:
    format: str
    rows: int
    dialogues: list[Dialogue]


def parse_excel(path: Path, max_rows: int, max_unpacked_bytes: int) -> ParsedExcel:
    try:
        with ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > 512 or sum(entry.file_size for entry in entries) > max_unpacked_bytes:
                raise InvalidExcel("Превышен лимит распакованного XLSX")
            names = {entry.filename for entry in entries}
            if len(names) != len(entries) or not {"[Content_Types].xml", "xl/workbook.xml"}.issubset(names):
                raise InvalidExcel("Файл не является XLSX")
            if any(entry.flag_bits & 1 for entry in entries):
                raise InvalidExcel("Зашифрованные XLSX не поддерживаются")
            types = fromstring(archive.read("[Content_Types].xml"))
            if not any(item.attrib.get("ContentType") ==
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
                       for item in types):
                raise InvalidExcel("Поддерживается только XLSX без макросов")
            if any(name.lower().endswith("vbaproject.bin") for name in names):
                raise InvalidExcel("Файлы с макросами не поддерживаются")
        source = path.open("rb")
        workbook = None
        iterator = None
        try:
            workbook = load_workbook(source, read_only=True, data_only=False, keep_links=False)
            if not workbook.worksheets:
                raise InvalidExcel("В книге нет листов")
            sheet = workbook.worksheets[0]
            if sheet.max_column and sheet.max_column > 256:
                raise InvalidExcel("Не более 256 столбцов")
            sheet.reset_dimensions()  # Do not trust declared row dimensions.
            iterator = sheet.iter_rows(max_col=256)
            header = next(iterator, None)
            if header is None:
                raise InvalidExcel("Excel пуст")
            format_name, columns = detect_format(header)
            names = set(FORMATS[format_name])
            if format_name == "infinity":
                names.update(INFINITY_METADATA)
            recognized = {normalize_header(name) for name in names}
            columns = {name: index for name, index in columns.items() if name in recognized}
            rows = []
            for position, row in enumerate(iterator, start=1):
                if position > max_rows:
                    raise InvalidExcel(f"Не более {max_rows} строк данных (включая пустые строки)")
                if all(cell.value is None or isinstance(cell.value, str) and not cell.value.strip() for cell in row):
                    continue
                rows.append(ExcelRow(number=position + 1,
                    values={name: row[index].value for name, index in columns.items()},
                    types={name: row[index].data_type for name, index in columns.items()}))
            count = len(rows)
            dialogues = CONVERTERS[format_name](rows)
            if not dialogues:
                raise InvalidExcel("Excel не содержит диалогов")
            return ParsedExcel(format_name, count, dialogues)
        finally:
            if iterator is not None:
                iterator.close()
            if workbook is not None:
                workbook.close()
            source.close()
    except InvalidExcel:
        raise
    except Exception as exc:
        # Parser details and paths must never be exposed in API errors.
        raise InvalidExcel("Не удалось прочитать XLSX: файл повреждён или не поддерживается") from exc
