from datetime import datetime, time, timedelta
from io import BytesIO
from zipfile import ZipFile

import pytest

from app.infrastructure.excel import InvalidExcel, parse_excel
from app.modules.files.dialogue_models import Dialogue, Message
from app.infrastructure.excel_formats import metadata_value
from excel_helpers import xlsx

HEADERS = ["id_infinity_connection", "role_name", "text", "begin_time"]


def parse(tmp_path, rows, max_rows=10000):
    path = tmp_path / "synthetic.xlsx"
    path.write_bytes(xlsx(rows))
    return parse_excel(path, max_rows, 67108864)


@pytest.mark.parametrize("headers,rows,format_name,dialogues,messages", [
    (["\ufeff УТ ", " ДИАЛОГ\n"], [["001", "Text"], ["001", "Separate"]], "dialogues", 2, 2),
    ([" УТ\u00a0 клиента ", "РЕПЛИКА", "роль"], [["a", "First", "Operator"], ["b", "Other", "Client"], ["a", "Second", "Client"]], "utterances", 2, 3),
    ([" ID_INFINITY_CONNECTION ", "ROLE_NAME", "text\n", "begin_time"], [["a", "Operator", "Late", 2], ["b", "Client", "Other", 1], ["a", "Client", "Early", 1]], "infinity", 2, 3),
])
def test_three_formats_normalize_headers_and_use_shared_models(tmp_path, headers, rows, format_name, dialogues, messages):
    result = parse(tmp_path, [headers, *rows])
    assert result.format == format_name and len(result.dialogues) == dialogues
    assert sum(len(dialogue.messages) for dialogue in result.dialogues) == messages
    assert all(isinstance(dialogue, Dialogue) for dialogue in result.dialogues)
    assert all(isinstance(message, Message) for dialogue in result.dialogues for message in dialogue.messages)


def test_infinity_separates_connections_with_the_same_customer(tmp_path):
    headers = HEADERS + ["УТ Головного клиента", "Головной клиент", "end_time", "duration",
                         "operator_sentiment", "client_negative_totalweight", "info_event"]
    rows = [
        ["conn-a", "Operator", "Late", 3, "customer-1", "Synthetic company", 4, 1, 0.5, 2, "event-a"],
        ["conn-b", "Client", "Other call", 2, "customer-1", "Synthetic company", 3, 1, None, 0, "event-b"],
        ["conn-a", "Client", "Early", 1, "customer-1", "Synthetic company", 2, 1, -0.5, 3, "event-c"],
        ["conn-a", "Operator", "Equal time", 1, "customer-1", "Synthetic company", None, None, None, None, None],
        ["conn-a", "Supervisor", "Missing time", None, "customer-1", "Synthetic company", None, None, None, None, "custom-role"],
    ]
    result = parse(tmp_path, [headers, *rows])
    assert result.rows == 5 and len(result.dialogues) == 2
    assert sum(len(dialogue.messages) for dialogue in result.dialogues) == 5
    first, second = result.dialogues
    assert first.external_id == "conn-a" and second.external_id == "conn-b"
    assert [line.text for line in first.messages] == ["Early", "Equal time", "Late", "Missing time"]
    assert [line.role for line in first.messages] == ["Client", "Operator", "Operator", "Supervisor"]
    assert second.messages[0].metadata["УТ Головного клиента"] == "customer-1"
    assert first.metadata == {"id_infinity_connection": "conn-a"}
    late = first.messages[2]
    assert late.metadata == {"begin_time": 3, "УТ Головного клиента": "customer-1", "Головной клиент": "Synthetic company",
        "end_time": 4, "duration": 1, "operator_sentiment": 0.5, "client_negative_totalweight": 2, "info_event": "event-a", "source_row": 2}


def test_missing_timestamps_keep_original_slots_and_ties_are_stable(tmp_path):
    result = parse(tmp_path, [HEADERS, ["a", "Operator", "Late", 3], ["a", "Client", "Missing", None],
        ["a", "Client", "Early", 1], ["a", "Operator", "Tie", 1], ["a", "Client", "Missing again", None]])
    assert [line.text for line in result.dialogues[0].messages] == ["Early", "Missing", "Tie", "Late", "Missing again"]
    assert [line.metadata["source_row"] for line in result.dialogues[0].messages] == [4, 3, 5, 2, 6]


@pytest.mark.parametrize("early,late", [(1, 2), ("00:00:01.500", "00:00:02"), ("1,5", "2"),
    (time(0, 0, 1), time(0, 0, 2)), (timedelta(seconds=1), timedelta(seconds=2)),
    (datetime(2026, 1, 1, 12, 0, 1), datetime(2026, 1, 1, 12, 0, 2)),
    ("2026-01-01T12:00:01+03:00", "2026-01-01T09:00:02Z")])
def test_infinity_supported_timestamp_representations(tmp_path, early, late):
    result = parse(tmp_path, [HEADERS, ["a", "Operator", "Late", late], ["a", "Client", "Early", early]])
    assert [line.text for line in result.dialogues[0].messages] == ["Early", "Late"]
    assert result.dialogues[0].messages[0].metadata["begin_time"] is not None


@pytest.mark.parametrize("headers", [
    ["УТ", "Диалог", "УТ клиента", "Реплика", "Роль"],
    HEADERS + ["УТ", "Диалог"], HEADERS + ["УТ клиента", "Реплика", "Роль"],
])
def test_ambiguous_complete_signatures_are_rejected(tmp_path, headers):
    with pytest.raises(InvalidExcel, match="Неоднозначный"):
        parse(tmp_path, [headers, ["value"] * len(headers)])


@pytest.mark.parametrize("headers", [HEADERS[:-1], ["id_infinity_connection", "text", "begin_time"],
    HEADERS + [" ROLE_NAME "], HEADERS + ["duration", " DURATION "]])
def test_missing_or_duplicate_normalized_columns_are_rejected(tmp_path, headers):
    with pytest.raises(InvalidExcel):
        parse(tmp_path, [headers, ["value"] * len(headers)])


@pytest.mark.parametrize("role", [None, "", " ", 42, True, "null", "nan"])
def test_invalid_infinity_roles_are_not_silently_mapped(tmp_path, role):
    with pytest.raises(InvalidExcel, match="role_name"):
        parse(tmp_path, [HEADERS, ["a", role, "Text", 1]])


@pytest.mark.parametrize("text", [None, "", " \t "])
def test_missing_infinity_text_is_rejected(tmp_path, text):
    with pytest.raises(InvalidExcel, match="text"):
        parse(tmp_path, [HEADERS, ["a", "Client", text, 1]])


@pytest.mark.parametrize("timestamp", [True, "broken", "-1", "NaN", "00:99:00"])
def test_invalid_time_is_rejected(tmp_path, timestamp):
    with pytest.raises(InvalidExcel, match="begin_time"):
        parse(tmp_path, [HEADERS, ["a", "Client", "Text", timestamp]])


def test_mixed_time_domains_within_a_connection_are_rejected(tmp_path):
    with pytest.raises(InvalidExcel, match="смешивать"):
        parse(tmp_path, [HEADERS, ["a", "Operator", "Absolute", "2026-01-01T00:00:00"], ["a", "Client", "Relative", 1]])


def test_empty_rows_and_absent_times(tmp_path):
    result = parse(tmp_path, [HEADERS, [None] * 4, [" "] * 4,
                             ["a", "Client", "First", None], ["a", "Operator", "Second", None]])
    assert result.rows == 2 and len(result.dialogues) == 1
    assert [line.text for line in result.dialogues[0].messages] == ["First", "Second"]


def test_worksheet_row_dimensions_do_not_hide_actual_data(tmp_path):
    source = xlsx([HEADERS, ["a", "Client", "First", 1], ["b", "Client", "Second", 2]])
    buffer = BytesIO()
    with ZipFile(BytesIO(source)) as original, ZipFile(buffer, "w") as edited:
        for entry in original.infolist():
            content = original.read(entry.filename)
            if entry.filename == "xl/worksheets/sheet1.xml":
                content = content.replace(b'ref="A1:D3"', b'ref="A1:D1"')
            edited.writestr(entry, content)
    path = tmp_path / "misleading-dimensions.xlsx"
    path.write_bytes(buffer.getvalue())
    result = parse_excel(path, 2, 67108864)
    assert len(result.dialogues) == 2
    with pytest.raises(InvalidExcel, match="строк"):
        parse_excel(path, 1, 67108864)


def test_temporal_and_large_integer_metadata_are_bson_safe(tmp_path):
    result = parse(tmp_path, [HEADERS + ["end_time", "duration", "УТ Головного клиента"],
        ["a", "Client", "Text", datetime(2026, 1, 1, 12), time(12, 1), timedelta(seconds=60), 10 ** 20]])
    metadata = result.dialogues[0].messages[0].metadata
    assert metadata["begin_time"] == "2026-01-01T12:00:00"
    assert metadata["end_time"] == "12:01:00"
    assert metadata["duration"] == 60
    assert metadata["УТ Головного клиента"] == 1e20  # Excel serialized this numeric cell as a float.
    assert metadata_value(2 ** 80, 2) == str(2 ** 80)
