from collections import Counter
from unittest.mock import Mock

import pytest
import requests
from django.test import RequestFactory
from urllib3.exceptions import ReadTimeoutError

from general.management.commands import create_front_page_caches
from tagrecommendation import client as tag_client
from utils import tagrecommendation_utilities
from utils.prometheus_metrics import command_timeouts, count_http_timeouts


@pytest.fixture
def timeout_counts():
    counts = Counter()
    token = command_timeouts.set(counts)
    yield counts
    command_timeouts.reset(token)


def test_tag_read_timeout_returns_unavailable_and_counts_once(monkeypatch, timeout_counts):
    monkeypatch.setattr(tag_client.requests, "get", Mock(side_effect=requests.ReadTimeout("read stalled")))
    monkeypatch.setattr(tagrecommendation_utilities.cache, "get", Mock(return_value=None))
    request = RequestFactory().post("/tags", {"input_tags": "bird"})
    assert tagrecommendation_utilities.get_recommended_tags_view(request).status_code == 503
    assert timeout_counts == {"tagrecommendation": 1}


def test_requests_body_read_timeout_is_counted_and_reraised(timeout_counts):
    response = requests.Response()
    response.raw = Mock()
    response.raw.stream.side_effect = ReadTimeoutError(None, None, "body read stalled")
    with pytest.raises(requests.ConnectionError):
        with count_http_timeouts("textencoder"):
            list(response.iter_content())
    assert timeout_counts == {"textencoder": 1}


@pytest.mark.django_db
def test_rss_connect_timeout_keeps_cached_news(monkeypatch, settings, timeout_counts):
    settings.FREESOUND_RSS = "https://example.com/feed"
    cache = create_front_page_caches.cache_persistent
    cache.set("rss_cache", "Previous news")
    monkeypatch.setattr(requests, "get", Mock(side_effect=requests.ConnectTimeout()))
    create_front_page_caches.Command().handle()
    assert cache.get("rss_cache") == "Previous news"
    assert timeout_counts == {"rss": 1}
