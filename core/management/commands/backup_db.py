"""
Back up the SQLite database (safely, while the app is running) and the uploaded files.

    manage.py backup_db            # into BACKUP_DIR, keep the newest 30
    manage.py backup_db --keep 60
"""

import gzip
import os
import shutil
import sqlite3
import tarfile
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone


class Command(BaseCommand):
    help = "Back up the database and uploaded files into BACKUP_DIR, keeping the newest copies."

    def add_arguments(self, parser):
        parser.add_argument("--keep", type=int, default=30, help="How many backups to keep (default 30).")
        parser.add_argument("--no-media", action="store_true", help="Skip uploaded files.")

    def handle(self, *args, keep, no_media, **options):
        backup_dir = Path(settings.BACKUP_DIR)
        backup_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(backup_dir, 0o700)  # backups contain student names
        stamp = timezone.localtime().strftime("%Y%m%d-%H%M%S")

        database = Path(settings.DATABASES["default"]["NAME"])
        if not database.exists():
            raise CommandError(f"No database at {database}")
        raw = backup_dir / f"inventory-{stamp}.sqlite3"
        # sqlite3's backup API copies a consistent snapshot even while the app is writing (WAL mode).
        # Never copy the live .sqlite3 file with cp.
        source = sqlite3.connect(database)
        target = sqlite3.connect(raw)
        with target:
            source.backup(target)
        result = target.execute("PRAGMA integrity_check").fetchone()[0]
        source.close()
        target.close()
        if result != "ok":
            raw.unlink(missing_ok=True)
            raise CommandError(f"Backup failed the integrity check: {result}")
        packed = raw.with_suffix(".sqlite3.gz")
        with open(raw, "rb") as src, gzip.open(packed, "wb") as dst:
            shutil.copyfileobj(src, dst)
        raw.unlink()
        self.stdout.write(f"Database → {packed}")

        media = Path(settings.MEDIA_ROOT)
        if not no_media and media.exists() and any(media.iterdir()):
            archive = backup_dir / f"media-{stamp}.tar.gz"
            with tarfile.open(archive, "w:gz") as tar:
                tar.add(media, arcname="media")
            self.stdout.write(f"Files    → {archive}")

        for pattern in ("inventory-*.sqlite3.gz", "media-*.tar.gz"):
            for old in sorted(backup_dir.glob(pattern))[:-keep]:
                old.unlink()
        self.stdout.write(self.style.SUCCESS("Backup complete."))
