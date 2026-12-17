from datetime import datetime, timezone

import pytest

from accounts.attribution import AttributionDownload, attribution_csv, attribution_json, attribution_txt


@pytest.fixture
def downloads() -> list[AttributionDownload]:
    return [
        {
            "download_type": "pack",
            "item_id": 42,
            "username": "alice",
            "title": "Café, Paris",
            "license_name": None,
            "license_url": None,
            "created": datetime(2026, 1, 2, tzinfo=timezone.utc),
        },
        {
            "download_type": "sound",
            "item_id": 17,
            "username": "bob",
            "title": "Métro",
            "license_name": "Attribution",
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
            "created": datetime(2026, 1, 1, tzinfo=timezone.utc),
        },
    ]


def test_attribution_csv(downloads: list[AttributionDownload]) -> None:
    assert attribution_csv(downloads) == (
        "Download Type,File Name,User,License,Timestamp\r\n"
        'P,"Café, Paris",alice,See individual sound licenses,2026-01-02 00:00:00+00:00\r\n'
        "S,Métro,bob,Attribution 4.0,2026-01-01 00:00:00+00:00\r\n"
    )


def test_attribution_txt(downloads: list[AttributionDownload]) -> None:
    assert attribution_txt(downloads) == (
        "P: Café, Paris by alice | License: See individual sound licenses | Timestamp: 2026-01-02 00:00:00+00:00\n"
        "S: Métro by bob | License: Attribution 4.0 | Timestamp: 2026-01-01 00:00:00+00:00\n"
    )


def test_attribution_json(downloads: list[AttributionDownload]) -> None:
    pack, sound = attribution_json(downloads, base_url="https://example.org/")
    assert pack["pack_name"] == "Café, Paris"
    assert pack["license_name"] == "See individual sound licenses"
    assert pack["license_url"] == "https://example.org/people/alice/packs/42/"
    assert sound["license_name"] == "Attribution 4.0"
    assert sound["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
