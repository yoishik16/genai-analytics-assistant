import pytest

from assistant.dataset import demo


@pytest.fixture(scope="session")
def data(tmp_path_factory):
    return demo(tmp_path_factory.mktemp("db"))
