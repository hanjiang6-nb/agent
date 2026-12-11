"""Migration + deterministic tests against a real isolated PostgreSQL database."""

import os
from pathlib import Path
import subprocess
import time
import unittest
import xml.etree.ElementTree as ET
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from app.db.connection import database_url


def main():
    if os.environ.get("CI_ISOLATED_DATABASE") != "1":
        raise SystemExit(
            "Set CI_ISOLATED_DATABASE=1 only for the dedicated CI database"
        )
    engine = create_engine(database_url)
    for attempt in range(30):
        try:
            with engine.begin() as conn:
                conn.execute(text("CREATE SCHEMA IF NOT EXISTS app"))
            break
        except OperationalError:
            if attempt == 29:
                raise
            time.sleep(1)
    subprocess.run(["alembic", "upgrade", "head"], check=True)
    subprocess.run(["alembic", "check"], check=True)
    suite = unittest.defaultTestLoader.loadTestsFromNames(
        [
            "tests.test_tools",
            "tests.test_run_repository",
            "tests.test_observability",
            "tests.test_engineering_contracts",
        ]
    )
    def flatten(items):
        for item in items:
            if isinstance(item, unittest.TestSuite):
                yield from flatten(item)
            else:
                yield item.id()
    identifiers = list(flatten(suite))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    # No credentials, business snapshots or stdout are included in CI artifacts.
    root = ET.Element(
        "testsuite",
        name="backend",
        tests=str(result.testsRun),
        failures=str(len(result.failures)),
        errors=str(len(result.errors)),
        skipped=str(len(result.skipped)),
    )
    cases = {name: ET.SubElement(root, "testcase", name=name) for name in identifiers}
    for name, entries in (("failure", result.failures), ("error", result.errors), ("skipped", result.skipped)):
        for test, detail in entries:
            case = cases.get(test.id())
            if case is None:
                case = ET.SubElement(root, "testcase", name=test.id())
            ET.SubElement(case, name).text = detail
    Path("var/ci").mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(
        "var/ci/backend.xml", encoding="utf-8", xml_declaration=True
    )
    engine.dispose()
    raise SystemExit(0 if result.wasSuccessful() else 1)


if __name__ == "__main__":
    main()
