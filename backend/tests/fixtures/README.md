# Test fixtures

**These are test fixtures, not live data.** `*.json` files are snapshots of public TCGdex API responses
recorded on 2026-12-01 so unit tests run offline and deterministically. Prices in them are stale by design.
The live behaviour is covered by `tests/test_live.py` (`pytest -m live`), which calls the real APIs.
Claude responses in `test_api.py` are hand-written mocks of the Messages API wire format.
