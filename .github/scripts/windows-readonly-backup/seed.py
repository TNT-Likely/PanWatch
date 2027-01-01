"""Create two small synthetic databases accepted by the maintenance schema check."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys

folder = Path(sys.argv[1])
folder.mkdir()
for name, marker in (("seed", "checkpoint-source"), ("prior", "replacement")):
    with closing(sqlite3.connect(folder / f"{name}.db")) as db:
        db.executescript("""
            CREATE TABLE schema_migrations (version INTEGER, success INTEGER);
            INSERT INTO schema_migrations VALUES (155, 1);
            CREATE TABLE app_settings (key TEXT, value TEXT);
            CREATE TABLE positions (id INTEGER);
            CREATE TABLE accounts (id INTEGER);
            CREATE TABLE stocks (id INTEGER);
        """)
        db.execute("INSERT INTO app_settings VALUES ('qa-proof', ?)", (marker,))
        db.commit()
