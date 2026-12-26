"""S02 correctness tests: golden fixtures, decoders, loopback server shape.
Rendered/browser checks live in the evidence runner, not unit tests."""
import asyncio
import gzip
import json

import pytest

# The decoder comparison imports msgspec and Pydantic, which are the `spikes`
# extra (`uv sync --extra spikes`). Skip, do not fail, on a runtime-only install.
pytest.importorskip("msgspec")
pytest.importorskip("pydantic")

from spikes.s02 import fixtures, models  # noqa: E402
from spikes.s02.server import FixtureServer  # noqa: E402


def test_golden_hash_stable():
    assert len(fixtures.GOLDEN) == 20
    assert fixtures.GOLDEN_HASH == \
        "de93753febb2b5461efad0dd019df7f97f5fc86d0c094032640a947d94bd905f"


def test_all_decoders_agree_on_valid():
    raw = fixtures.json_payload()
    for recs in (models.MSG_DECODER.decode(raw),
                 models.PYD_ADAPTER.validate_json(raw),
                 models.decode_stdlib(raw)):
        assert models.normalize(recs) == fixtures.GOLDEN


@pytest.mark.parametrize("raw", [
    b'[{"id":"a","name":"x","lat":91,"lon":2,"rating":null,"categories":[]}]',
    b'[{"id":"a","name":"x","lat":"1","lon":2,"rating":null,"categories":[]}]',
    b'[{"id":"a","name":"x","lat":1,"lon":2,"rating":null,"categories":[],"x":1}]',
    b'[{"id":"a","lat":1,"lon":2,"rating":null,"categories":[]}]',
    b'[{"id":"a","name":"x","lat":NaN,"lon":2,"rating":null,"categories":[]}]',
])
def test_decoders_reject_invalid(raw):
    for fn in (models.MSG_DECODER.decode, models.PYD_ADAPTER.validate_json,
               models.decode_stdlib):
        with pytest.raises(Exception):
            fn(raw)


def test_duplicate_keys_need_guard():
    raw = (b'[{"id":"a","id":"b","name":"x","lat":1,"lon":2,'
           b'"rating":null,"categories":[]}]')
    # Documented S02 finding: typed decoders alone accept duplicates.
    assert models.MSG_DECODER.decode(raw)[0].id == "b"
    with pytest.raises(ValueError):
        models.duplicate_key_scan(raw)
    with pytest.raises(ValueError):
        models.decode_stdlib(raw)


def test_gzip_fixtures():
    assert gzip.decompress(fixtures.gzip_payload()) == fixtures.json_payload()
    bomb = fixtures.gzip_bomb_payload()
    assert len(bomb) < 100_000
    assert len(gzip.decompress(bomb)) > 5 * 1024 * 1024


def test_server_loopback_and_log():
    async def go():
        import httpx
        with FixtureServer() as srv:
            assert srv.base.startswith("http://127.0.0.1:")
            # trust_env=False: sandbox proxy env breaks httpx default client
            # construction (S02 operational finding); governor must pin this.
            async with httpx.AsyncClient(follow_redirects=False,
                                         trust_env=False) as c:
                r = await c.get(srv.base + "/places.json")
                assert r.status_code == 200
                assert models.normalize(
                    models.MSG_DECODER.decode(r.content)) == fixtures.GOLDEN
                r = await c.get(srv.base + "/redirect/1")
                assert r.status_code == 302
            assert [e["path"] for e in srv.log] == ["/places.json", "/redirect/1"]
    asyncio.run(go())


def test_html_fixture_contains_golden_ids():
    html = fixtures.html_payload().decode()
    for r in fixtures.GOLDEN:
        assert f'data-id="{r["id"]}"' in html
    js = fixtures.js_html_payload().decode()
    assert json.dumps(fixtures.GOLDEN[0]["id"]) in js
