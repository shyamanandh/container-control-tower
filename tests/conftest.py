import pytest

from simulator.generate import generate
from simulator.models import SimConfig


@pytest.fixture(scope="session")
def small_dataset(tmp_path_factory):
    """A small simulator run (8 vessels) shared by the parser and loader tests."""
    out = tmp_path_factory.mktemp("small_clean")
    truth = generate(SimConfig(seed=3, n_vessels=8, boxes_per_vessel=(10, 20)), out)
    return out, truth
