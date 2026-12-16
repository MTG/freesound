import os

import requests
from celery import Celery
from django.conf import settings

from utils.celery_metrics import WorkerMetrics
from utils.prometheus_metrics import count_http_timeouts

# set the default Django settings module for the 'celery' program.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "freesound.settings")

app = Celery("freesound")
app.steps["worker"].add(WorkerMetrics)

# Using a string here means the worker don't have to serialize
# the configuration object to child processes.
# - namespace='CELERY' means all celery-related configuration keys
#   should have a `CELERY_` prefix.
app.config_from_object("django.conf:settings", namespace="CELERY")

# Load tasks from only the clustering app.
app.autodiscover_tasks()


def get_queues_task_counts():
    with count_http_timeouts("rabbitmq"):
        raw_data = requests.get(
            f"http://{settings.RABBITMQ_HOST}:{settings.RABBITMQ_API_PORT}/api/queues",
            auth=(settings.RABBITMQ_USER, settings.RABBITMQ_PASS),
            timeout=settings.EXTERNAL_HTTP_TIMEOUT_SECONDS,
        ).json()
    data = []
    if "error" not in raw_data:
        for queue_data in raw_data:
            queue_name = queue_data["name"]
            if "celery" in queue_name:
                continue
            try:
                message_rate = queue_data["message_stats"]["ack_details"]["rate"]
            except KeyError:
                message_rate = -1
            data.append(
                (
                    queue_name,
                    queue_data["messages_ready"],
                    queue_data["messages_unacknowledged"],
                    queue_data["consumers"],
                    message_rate,
                )
            )

    data = sorted(data, key=lambda x: x[0])
    return data
