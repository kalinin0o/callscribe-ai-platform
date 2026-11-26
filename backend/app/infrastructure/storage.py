import re
from pathlib import Path


class FileStorage:
    def __init__(self, root: Path):
        self.root = root.resolve()

    def path(self, workspace_id: str, file_id: str) -> Path:
        if any(re.fullmatch(r"[0-9a-f]{32}", value) is None for value in (workspace_id, file_id)):
            raise ValueError("Invalid storage identifier")
        directory = self.root / workspace_id / "files"
        target = directory / f"{file_id}.xlsx"
        if any(path.is_symlink() for path in (directory.parent, directory, target)):
            raise ValueError("Symlinks are not allowed in file storage")
        if not target.resolve().is_relative_to(self.root):
            raise ValueError("File escapes storage root")
        return target

    def open_new(self, workspace_id: str, file_id: str):
        target = self.path(workspace_id, file_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        return self.path(workspace_id, file_id).open("xb")

    def remove(self, workspace_id: str, file_id: str) -> None:
        self.path(workspace_id, file_id).unlink(missing_ok=True)
