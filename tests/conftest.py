import shutil
from pathlib import Path

import pytest

from costlens import store


@pytest.fixture()
def fresh_conn(tmp_path):
    conn = store.connect(tmp_path / "test.sqlite")
    yield conn
    conn.close()


def copy_deliveries(root: Path, dest: Path, names: list[str]) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for index, name in enumerate(names):
        shutil.copytree(root / name, dest / f"{index:03d}-{name}")
    return dest


def total_nanos(conn, period: str | None = None) -> int:
    if period:
        return conn.execute(
            "SELECT COALESCE(SUM(unblended_nanos),0) FROM line_items WHERE billing_period=?",
            (period,),
        ).fetchone()[0]
    return conn.execute("SELECT COALESCE(SUM(unblended_nanos),0) FROM line_items").fetchone()[0]
