import hmac
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal, get_args

from django.conf import settings
from django.http import HttpResponse
from django.views.decorators.http import require_GET
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    generate_latest,
    push_to_gateway,
)
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.multiprocess import MultiProcessCollector
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import Timeout as RequestsTimeout
from urllib3.exceptions import ReadTimeoutError

TimeoutService = Literal[
    "textencoder",
    "tagrecommendation",
    "akismet",
    "zendesk",
    "mapbox",
    "rss",
    "clustering",
    "redis",
    "paypal",
    "rabbitmq",
    "graylog",
    "plausible",
    "solr_admin",
]

service_timeouts = Counter("freesound_service_timeouts_total", "Terminal service timeouts", ["service"])
# Expose a baseline so Prometheus can detect the first timeout.
for service in get_args(TimeoutService):
    service_timeouts.labels(service)

command_timeouts = ContextVar("command_timeouts", default=None)


def record_timeout(service: TimeoutService) -> None:
    """Record one terminal timeout in the command tally or application counter."""
    tally = command_timeouts.get()
    if tally is not None:
        tally[service] += 1
    else:
        service_timeouts.labels(service).inc()


@contextmanager
def count_http_timeouts(service: TimeoutService) -> Iterator[None]:
    """Record a terminal Requests timeout and re-raise the original exception.

    Requests raises Timeout for connect and read timeouts. While consuming a
    response body it can instead raise ConnectionError wrapping urllib3's
    ReadTimeoutError. Count that specific cause so ordinary connection failures
    stay out of the timeout metric. Wrap the request and body read together.
    """
    try:
        yield
    except RequestsTimeout:
        record_timeout(service)
        raise
    except RequestsConnectionError as error:
        if error.args and isinstance(error.args[0], ReadTimeoutError):
            record_timeout(service)
        raise


SERVICE_DURATION_BUCKETS_SECONDS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1,
    2,
    3,
    4,
    5,
    10,
)

logger = logging.getLogger("commands")


def _authorized(request):
    return metrics_authorized(request.META.get("HTTP_AUTHORIZATION", ""))


def metrics_authorized(header):
    expected = getattr(settings, "PROMETHEUS_METRICS_TOKEN", None)
    prefix = "Bearer "
    if not expected or not header.startswith(prefix):
        return False
    return hmac.compare_digest(header[len(prefix) :].encode(), expected.encode())


@require_GET
def prometheus_metrics_view(request):
    """GET view that returns prometheus metrics for this webserver.
    Because gunicorn runs multiple subprocesses, we use the built-in
    PROMETHEUS_MULTIPROC_DIR functionality in prometheus_client: If it's set
    to a directory then different processes automatically write metrics there and
    whatever process gets the request will aggregate and return them.
    When running as a single process (dev server) then just return in-memory metrics."""
    if not getattr(settings, "PROMETHEUS_METRICS_TOKEN", None):
        return HttpResponse(status=404)
    if not _authorized(request):
        return HttpResponse("Unauthorized", status=401)
    if "PROMETHEUS_MULTIPROC_DIR" in os.environ:
        registry = CollectorRegistry()
        MultiProcessCollector(registry)
        output = generate_latest(registry)
    else:
        output = generate_latest()
    return HttpResponse(output, content_type=CONTENT_TYPE_LATEST)


def push_to_gateway_safe(job, registry):
    url: str | None = getattr(settings, "PROMETHEUS_PUSHGATEWAY_URL", None)
    if not url:
        return
    timeout = getattr(settings, "PROMETHEUS_PUSHGATEWAY_TIMEOUT_SECONDS", 5)
    try:
        push_to_gateway(url, job=job, registry=registry, timeout=timeout)
    except Exception:
        logger.warning("Failed to push metrics to Pushgateway", exc_info=True)


class ManagementCommandCollector:
    """Stats to store for a management command. We store one metric per command marking
    how long the last run took and what its status was. Details of the command are sent
    to the pushgateway."""

    def __init__(self, duration_seconds, success, timeouts=None):
        self.duration_seconds = duration_seconds
        self.success = success
        self.timeouts = timeouts or {}

    def collect(self):
        duration = GaugeMetricFamily(
            "freesound_management_command_last_duration_seconds",
            "Duration of last command run",
        )
        duration.add_metric([], self.duration_seconds)
        yield duration

        success = GaugeMetricFamily(
            "freesound_management_command_last_success",
            "Whether last command run succeeded (1=ok, 0=error)",
        )
        success.add_metric([], 1 if self.success else 0)
        yield success

        timeouts = GaugeMetricFamily(
            "freesound_management_command_last_timeouts",
            "Timeouts during the last command run",
            labels=["service"],
        )
        for service, count in self.timeouts.items():
            timeouts.add_metric([service], count)
        yield timeouts


def make_command_registry(duration_seconds, success, timeouts=None):
    registry = CollectorRegistry()
    registry.register(ManagementCommandCollector(duration_seconds, success, timeouts))
    return registry
