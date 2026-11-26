from pathlib import Path
import re

class AudioStorage:
    def __init__(self, root):
        self.root = Path(root).resolve()

    def directory(self, workspace, identifier):
        if any(not re.fullmatch(r"[0-9a-f]{32}", value) for value in (workspace, identifier)):
            raise ValueError("Invalid audio storage identifier")
        target = self.root / workspace / identifier
        for path in (self.root, self.root / workspace, target):
            if path.is_symlink():
                raise ValueError("Symlinks are forbidden")
        if not target.resolve().is_relative_to(self.root):
            raise ValueError("Invalid audio storage path")
        return target

    def path(self, workspace, identifier, extension):
        if extension not in (".wav", ".mp3", ".m4a"):
            raise ValueError("Unsupported audio extension")
        target = self.directory(workspace, identifier) / ("original" + extension)
        if target.is_symlink():
            raise ValueError("Symlinks are forbidden")
        return target

    def open_new(self, workspace, identifier, extension):
        self.directory(workspace, identifier).mkdir(parents=True, exist_ok=True)
        return self.path(workspace, identifier, extension).open("xb")

    def remove(self, workspace, identifier, extension):
        directory = self.directory(workspace, identifier)
        self.path(workspace, identifier, extension).unlink(missing_ok=True)
        if directory.exists():
            # Only this server-generated job directory; refuse unknown/symlink content.
            for temporary in directory.glob("asr-*"):
                if temporary.is_symlink() or not temporary.is_dir() or not temporary.resolve().is_relative_to(directory.resolve()):
                    raise ValueError("Invalid ASR temporary path")
                for child in temporary.iterdir():
                    if child.is_symlink() or not child.is_file() or child.name != "result.json":
                        raise ValueError("Unexpected ASR temporary file")
                    child.unlink()
                temporary.rmdir()
            directory.rmdir()
