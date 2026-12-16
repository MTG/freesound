from collections import Counter
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from django.test import RequestFactory
from django.urls import reverse
from redis.exceptions import TimeoutError as RedisTimeout
from urllib3.exceptions import ReadTimeoutError

from general.management.commands import create_front_page_caches
from support import views as support_views
from tagrecommendation import client as tag_client
from utils import clustering_utilities, spam, tagrecommendation_utilities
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


def test_clustering_redis_timeout_during_submission(monkeypatch, timeout_counts):
    monkeypatch.setattr(clustering_utilities.cache_clustering, "get", Mock(return_value=None))
    monkeypatch.setattr(
        clustering_utilities, "get_sound_similarity_vectors_from_search_engine_query", Mock(return_value={1: [0.1]})
    )
    query = Mock()
    query.as_query_params.return_value = {"similar_to_similarity_space": "test"}
    monkeypatch.setattr(clustering_utilities.cluster_sounds, "apply_async", Mock(side_effect=RedisTimeout()))
    assert clustering_utilities.get_clusters_for_query(query) == {"clusters": None}
    assert timeout_counts == {"redis": 1}


def test_akismet_key_timeout_fails_open_and_counts(monkeypatch, settings, timeout_counts):
    settings.AKISMET_KEY = "test-key"
    monkeypatch.setattr(spam.Site.objects, "get_current", lambda: SimpleNamespace(domain="example.com"))
    monkeypatch.setattr(spam.requests, "post", Mock(side_effect=requests.Timeout()))
    user = SimpleNamespace(is_authenticated=False, profile=SimpleNamespace(is_trustworthy=lambda: False))
    assert spam.is_spam(SimpleNamespace(user=user, headers={}), "hello") is False
    assert timeout_counts == {"akismet": 1}


@pytest.mark.django_db
def test_zendesk_timeout_shows_form_error_without_retrying(client, monkeypatch, settings, timeout_counts):
    settings.USE_ZENDESK_FOR_SUPPORT_REQUESTS = True
    monkeypatch.setattr("django_recaptcha.fields.ReCaptchaField.validate", Mock())
    settings.ZENDESK_EMAIL = "test@example.com"
    settings.ZENDESK_TOKEN = "test-token"  # noqa: S105
    ticket = support_views.zendesk_api.Ticket(subject="test", description="test")
    monkeypatch.setattr(support_views, "create_zendesk_ticket", Mock(return_value=ticket))
    send = Mock(side_effect=requests.Timeout())
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    response = client.post(reverse("contact"), {"your_email": "test@example.com", "subject": "test", "message": "test"})
    assert b"confirm that your support request was received" in response.content
    assert b"Thank you for contacting support" not in response.content
    assert send.call_count == 1
    assert timeout_counts == {"zendesk": 1}


@pytest.mark.django_db
def test_rss_connect_timeout_keeps_cached_news(monkeypatch, settings, timeout_counts):
    settings.FREESOUND_RSS = "https://example.com/feed"
    cache = create_front_page_caches.cache_persistent
    cache.set("rss_cache", "Previous news")
    monkeypatch.setattr(requests, "get", Mock(side_effect=requests.ConnectTimeout()))
    create_front_page_caches.Command().handle()
    assert cache.get("rss_cache") == "Previous news"
    assert timeout_counts == {"rss": 1}
