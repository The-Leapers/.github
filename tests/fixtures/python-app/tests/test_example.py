import os

import psycopg
import pytest

from example import add


def test_add() -> None:
    assert add(1, 2) == 3


def test_env_input_reaches_tests() -> None:
    assert os.environ["EXAMPLE_SETTING"] == "placeholder"


@pytest.mark.integration
def test_database() -> None:
    with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
        row = connection.execute("select 1").fetchone()
    assert row == (1,)
