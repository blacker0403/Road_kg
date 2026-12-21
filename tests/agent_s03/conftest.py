from contextlib import closing

import pytest

from .support import Work


@pytest.fixture
def work(tmp_path):
    with closing(Work(tmp_path)) as w:
        yield w
