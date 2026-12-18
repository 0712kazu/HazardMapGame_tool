"""Restartable staging for one manual HMG publication (under the destination lock)."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from converter.job_progress import log_event


def _digest(path):
    h = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _marker(path):
    return path.with_suffix(".ok")


def checkpoint(path, signature):
    # Written only after the GeoPackage writer has closed and renamed its output.
    _write(_marker(path), {"source": signature, "sha256": _digest(path)})


def reusable(path, signature):
    marker = _marker(path)
    if not path.is_file() or not marker.is_file():
        return False
    try:
        data = _read(marker)
    except ValueError:
        return False
    return (isinstance(data, dict) and data.get("source") == signature
            and data.get("sha256") == _digest(path))


class Publication:
    """The atomic index rename is the commit point. Never edit the live index in place."""

    def __init__(self, root, key, file_for, version):
        self.root = root
        self.key = key
        self.file_for = file_for
        self.stage = root / ("work-" + key)
        self.owner = {"format": "HMG-work", "version": version, "key": key}
        self.journal = self.stage / "commit.json"
        self.next_index = self.stage / "next.json"
        self.index = root / "index.json"

    def _paths(self, tile):
        new = self.file_for(self.stage, self.key, tile)
        target = self.file_for(self.root, self.key, tile)
        backup = self.stage / (target.name + ".old")
        if any(p.is_symlink() for p in (new, target, backup, new.parent, target.parent)):
            raise ValueError(f"保存先のリンクを確認してください: {target}")
        return new, target, backup

    def open(self):
        if not self.stage.exists():
            with TemporaryDirectory(dir=self.root, prefix="init-") as tmp:
                ready = Path(tmp) / "ready"
                ready.mkdir()
                _write(ready / "owner.json", self.owner)
                ready.rename(self.stage)
        marker = self.stage / "owner.json"
        if (self.stage.is_symlink() or not marker.is_file() or _read(marker) != self.owner
                or (self.stage / self.key).is_symlink()):
            raise ValueError(f"作業フォルダーを確認してください: {self.stage}")
        log_event(f"{self.key} 作業フォルダー　{self.stage}")

    def recover(self):
        if not self.journal.exists():
            return
        plan = _read(self.journal)
        current = _digest(self.index) if self.index.exists() else None
        if not self.next_index.exists():
            # next.json was atomically renamed. Never roll back an accepted index.
            if current != plan["after"]:
                raise ValueError(f"確定後の一覧を確認してください: {self.stage}")
            self.journal.unlink()
            log_event(f"{self.key} 保存確定済みを確認")
            self.cleanup()
            return
        if current != plan["before"] or _digest(self.next_index) != plan["after"]:
            raise ValueError(f"復旧用の一覧を確認してください: {self.stage}")

        # Roll back in reverse order. A restored new file doubles as a checkpoint.
        # The file locations also describe progress if recovery itself is interrupted.
        for tile, installing, had_previous in reversed(plan["moves"]):
            new, target, backup = self._paths(tile)
            if had_previous and not backup.exists():
                # This move was never started or was already rolled back.
                if not target.is_file() or (installing and not new.is_file()):
                    raise ValueError(f"復旧用の旧ファイルを確認してください: {target}")
                continue
            if installing and not new.exists():
                if not target.is_file():
                    raise ValueError(f"復旧用ファイルが見つかりません: {target}")
                target.replace(new)
            if backup.exists():
                if target.exists():
                    raise ValueError(f"復旧先に別のファイルがあります: {target}")
                backup.replace(target)
        self.journal.unlink()
        log_event(f"{self.key} 前回の確定状態に復旧しました")

    def commit(self, index, changed, retired):
        moves = []
        for tiles, installing in ((retired, False), (changed, True)):
            for tile in tiles:
                new, target, backup = self._paths(tile)
                if backup.exists() or (installing and not new.is_file()):
                    raise ValueError(f"確定用のファイルを確認してください: {self.stage}")
                moves.append((tile, installing, target.exists()))
        _write(self.next_index, index)
        _write(self.journal, {
            "before": _digest(self.index) if self.index.exists() else None,
            "after": _digest(self.next_index), "moves": moves,
        })
        try:
            for tile, installing, had_previous in moves:
                new, target, backup = self._paths(tile)
                if had_previous:
                    target.replace(backup)
                if installing:
                    new.replace(target)
            self.next_index.replace(self.index)
        except Exception:
            self.recover()
            raise
        self.journal.unlink()

    def cleanup(self):
        # Detach completed work before deleting it. A crash during removal cannot
        # leave a half-deleted directory that would be interpreted as resumable.
        with TemporaryDirectory(dir=self.root, prefix="done-") as tmp:
            self.stage.rename(Path(tmp) / "finished")
