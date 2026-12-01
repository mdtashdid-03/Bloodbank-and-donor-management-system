"""Backup & restore.   python backup.py backup   |   python backup.py restore <file>
MySQL  -> uses mysqldump / mysql (must be on PATH)
SQLite -> uses SQLite's online backup API
"""
import os, shutil, sqlite3, subprocess, sys
from datetime import datetime

import config

OUT = os.path.join(config.BASE_DIR, "backups")


def backup():
    os.makedirs(OUT, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if config.DB_BACKEND == "mysql":
        path = os.path.join(OUT, f"bbdms_{stamp}.sql")
        with open(path, "w", encoding="utf-8") as fh:
            subprocess.run(["mysqldump", f"-h{config.MYSQL_HOST}", f"-P{config.MYSQL_PORT}", f"-u{config.MYSQL_USER}",
                            f"-p{config.MYSQL_PASSWORD}", "--routines", "--triggers", "--single-transaction",
                            config.MYSQL_DATABASE], stdout=fh, check=True)
    else:
        path = os.path.join(OUT, f"bbdms_{stamp}.sqlite3")
        src = sqlite3.connect(config.SQLITE_PATH); dst = sqlite3.connect(path)
        src.backup(dst); dst.close(); src.close()
    print("Backup written:", path)


def restore(path):
    if not os.path.exists(path):
        raise SystemExit("File not found: " + path)
    if config.DB_BACKEND == "mysql":
        with open(path, encoding="utf-8") as fh:
            subprocess.run(["mysql", f"-h{config.MYSQL_HOST}", f"-P{config.MYSQL_PORT}", f"-u{config.MYSQL_USER}",
                            f"-p{config.MYSQL_PASSWORD}", config.MYSQL_DATABASE], stdin=fh, check=True)
    else:
        for s in ("-wal", "-shm"):
            if os.path.exists(config.SQLITE_PATH + s): os.remove(config.SQLITE_PATH + s)
        shutil.copyfile(path, config.SQLITE_PATH)
    print("Restored from", path)


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "backup": backup()
    elif len(sys.argv) >= 3 and sys.argv[1] == "restore": restore(sys.argv[2])
    else: print(__doc__)
