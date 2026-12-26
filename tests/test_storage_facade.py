"""Bridge storage facade: same handles as SE, read-only discovery/resolve."""
import pytest

from sharpedge_robinhood_bridge.storage import StorageError, list_assets, resolve


def test_discover_and_resolve():
    assets = list_assets()
    if not assets:
        pytest.skip("no storage roots on this host")
    assert len(assets) >= 1
    first = assets[0]
    got = resolve(first["handle"])
    assert got["name"] == first["name"]
    assert got["archive_sha256"] == first["archive_sha256"]


def test_bad_handle_refuses():
    with pytest.raises(StorageError):
        resolve("not-a-handle")
