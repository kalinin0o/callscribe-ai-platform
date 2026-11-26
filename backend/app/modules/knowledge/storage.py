import re
from pathlib import Path
from zipfile import ZipFile, BadZipFile
from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException

TYPES = {".pdf": "application/pdf", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         ".txt": "text/plain", ".md": "text/markdown"}


class InvalidDocument(ValueError):
    pass


class KnowledgeStorage:
    def __init__(self, root: Path):
        self.root = root.resolve()

    def directory(self, workspace: str, knowledge: str) -> Path:
        if any(re.fullmatch(r"[0-9a-f]{32}", value) is None for value in (workspace, knowledge)):
            raise ValueError("Invalid storage identifier")
        directory = self.root / workspace / knowledge
        if any(p.is_symlink() for p in (directory.parent, directory)) or not directory.resolve().is_relative_to(self.root):
            raise ValueError("Unsafe document path")
        return directory

    def path(self, workspace: str, knowledge: str, document: str, extension: str) -> Path:
        if re.fullmatch(r"[0-9a-f]{32}", document) is None or extension not in TYPES:
            raise ValueError("Invalid document identifier or extension")
        target = self.directory(workspace, knowledge) / (document + extension)
        if target.is_symlink() or not target.resolve().is_relative_to(self.root):
            raise ValueError("Unsafe document path")
        return target

    def open_new(self, workspace, knowledge, document, extension):
        path = self.path(workspace, knowledge, document, extension)
        path.parent.mkdir(parents=True, exist_ok=True)
        return self.path(workspace, knowledge, document, extension).open("xb")

    def remove(self, workspace, knowledge, document, extension):
        self.path(workspace, knowledge, document, extension).unlink(missing_ok=True)

    def remove_directory(self, workspace, knowledge):
        path = self.directory(workspace, knowledge)
        try:
            path.rmdir()  # Never recursively delete unknown files or follow symlinks.
        except FileNotFoundError:
            pass


def validate_document(path: Path, extension: str, max_unpacked: int) -> None:
    if extension in {".txt", ".md"}:
        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeError:
            raise InvalidDocument("TXT/MD должны быть в кодировке UTF-8") from None
        if not text.strip() or any(ord(char) < 32 and char not in "\n\r\t" for char in text):
            raise InvalidDocument("Пустой текст или двоичные данные в текстовом документе")
        return
    if extension == ".pdf":
        with path.open("rb") as stream:
            header = stream.read(8)
            stream.seek(max(0, path.stat().st_size - 2048))
            tail = stream.read()
        if not re.match(rb"%PDF-[12]\.\d", header) or b"%%EOF" not in tail:
            raise InvalidDocument("Некорректный PDF")
        return
    try:
        with ZipFile(path) as archive:
            entries = archive.infolist()
            names = [entry.filename for entry in entries]
            if (len(entries) > 512 or len(names) != len(set(names)) or sum(e.file_size for e in entries) > max_unpacked
                    or any(e.flag_bits & 1 for e in entries)
                    or not {"[Content_Types].xml", "word/document.xml"}.issubset(names)):
                raise InvalidDocument("Некорректный или слишком большой DOCX")
            for entry in entries:
                if entry.filename.startswith(("/", "\\")) or ".." in entry.filename.replace("\\", "/").split("/"):
                    raise InvalidDocument("Недопустимая структура DOCX")
            content_types = fromstring(archive.read("[Content_Types].xml"), forbid_dtd=True)
            document = fromstring(archive.read("word/document.xml"), forbid_dtd=True)
            if (content_types.tag != "{http://schemas.openxmlformats.org/package/2006/content-types}Types"
                    or document.tag != "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}document"):
                raise InvalidDocument("Некорректная структура DOCX")
    except (BadZipFile, KeyError, DefusedXmlException, ValueError, SyntaxError, RuntimeError):
        raise InvalidDocument("Некорректный или неподдерживаемый DOCX") from None
