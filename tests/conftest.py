"""Every test runs with an in-memory secret store: nothing reads or writes the real Keychain or a secrets file."""
import pytest

from fastcu import keychain


@pytest.fixture(autouse=True)
def _memory_secrets():
    keychain.set_store(keychain.MemoryStore())
    yield
    keychain.set_store(None)
