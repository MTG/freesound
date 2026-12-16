#
# Freesound is (c) MUSIC TECHNOLOGY GROUP, UNIVERSITAT POMPEU FABRA
#
# Freesound is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# Freesound is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
# Authors:
#     See AUTHORS file.
#

import datetime
from collections import Counter

import requests
from django.conf import settings
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.models import AbstractBaseUser, AnonymousUser, User
from django.core.cache import caches
from django.db.models import Count
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from prometheus_client import Counter as PrometheusCounter

import tickets
from freesound.celery import get_queues_task_counts
from monitor import donations_stats
from sounds.models import Sound, SoundAnalysis, SoundSimilarityVector
from tickets import TICKET_STATUS_CLOSED
from utils.prometheus_metrics import count_http_timeouts
from utils.search import SearchEngineException, get_search_engine

MONITOR_HOME_VIEWS = PrometheusCounter(
    "freesound_monitor_home_views_total",
    "Number of times the staff monitor home page has been viewed (test metric)",
)


def user_is_staff(user: AbstractBaseUser | AnonymousUser) -> bool:
    return isinstance(user, User) and user.is_staff


@login_required
@user_passes_test(user_is_staff, login_url="/")
def get_queues_status(request):
    try:
        celery_task_counts = get_queues_task_counts()
    except Exception:
        celery_task_counts = []
    return render(
        request,
        "monitor/queues_status.html",
        {
            "celery_task_counts": celery_task_counts,
            "RABBITMQ_MANAGEMENT_URL": settings.RABBITMQ_MANAGEMENT_URL,
        },
    )


@login_required
@user_passes_test(user_is_staff, login_url="/")
def monitor_home(request):
    # Test instrumentation: bump a counter so we can confirm it appears on /metrics.
    MONITOR_HOME_VIEWS.inc()
    return HttpResponseRedirect(reverse("monitor-stats"))


@login_required
@user_passes_test(user_is_staff, login_url="/")
def monitor_processing(request):
    # Processing
    sounds_queued_count = Sound.objects.filter(processing_ongoing_state="QU").count()
    sounds_pending_count = (
        Sound.objects.filter(processing_state="PE")
        .exclude(processing_ongoing_state="PR")
        .exclude(processing_ongoing_state="QU")
        .count()
    )
    sounds_processing_count = Sound.objects.filter(processing_ongoing_state="PR").count()
    sounds_failed_count = Sound.objects.filter(processing_state="FA").count()
    sounds_ok_count = Sound.objects.filter(processing_state="OK").count()
    tvars = {
        "sounds_queued_count": sounds_queued_count,
        "sounds_pending_count": sounds_pending_count,
        "sounds_processing_count": sounds_processing_count,
        "sounds_failed_count": sounds_failed_count,
        "sounds_ok_count": sounds_ok_count,
        "queues_stats_url": reverse("queues-stats"),
        "activePage": "processing",
        "RABBITMQ_MANAGEMENT_URL": settings.RABBITMQ_MANAGEMENT_URL,
    }
    return render(request, "monitor/processing.html", tvars)


@login_required
@user_passes_test(user_is_staff, login_url="/")
def monitor_analysis(request):
    # Analysis
    analyzers_data = {}
    all_sound_ids = Sound.objects.all().values_list("id", flat=True).order_by("id")
    n_sounds = len(all_sound_ids)
    for analyzer_name in settings.ANALYZERS_CONFIGURATION.keys():
        ok = SoundAnalysis.objects.filter(analyzer=analyzer_name, analysis_status="OK").count()
        sk = SoundAnalysis.objects.filter(analyzer=analyzer_name, analysis_status="SK").count()
        fa = SoundAnalysis.objects.filter(analyzer=analyzer_name, analysis_status="FA").count()
        qu = SoundAnalysis.objects.filter(analyzer=analyzer_name, analysis_status="QU").count()
        missing = n_sounds - (ok + sk + fa + qu)
        percentage_done = (ok + sk + fa) * 100.0 / n_sounds
        analyzers_data[analyzer_name] = {
            "OK": ok,
            "SK": sk,
            "FA": fa,
            "QU": qu,
            "Missing": missing,
            "Percentage": percentage_done,
        }

    # Get stats about consolidated sound analysis objects
    consolidated_ok = SoundAnalysis.objects.filter(
        analyzer=settings.CONSOLIDATED_ANALYZER_NAME, analysis_status="OK"
    ).count()
    consolidated_sk = SoundAnalysis.objects.filter(
        analyzer=settings.CONSOLIDATED_ANALYZER_NAME, analysis_status="SK"
    ).count()
    consolidated_fa = SoundAnalysis.objects.filter(
        analyzer=settings.CONSOLIDATED_ANALYZER_NAME, analysis_status="FA"
    ).count()
    consolidated_qu = SoundAnalysis.objects.filter(
        analyzer=settings.CONSOLIDATED_ANALYZER_NAME, analysis_status="QU"
    ).count()

    tvars = {
        "analyzers_data": [(key, value) for key, value in analyzers_data.items()],
        "queues_stats_url": reverse("queues-stats"),
        "activePage": "analysis",
        "RABBITMQ_MANAGEMENT_URL": settings.RABBITMQ_MANAGEMENT_URL,
        "consolidated": {
            "ok": consolidated_ok,
            "sk": consolidated_sk,
            "fa": consolidated_fa,
            "qu": consolidated_qu,
            "percentage_ok": consolidated_ok * 100.0 / n_sounds,
        },
    }
    return render(request, "monitor/analysis.html", tvars)


@login_required
@user_passes_test(user_is_staff, login_url="/")
def monitor_similarity(request):
    # Get stats about similarity vectors indexed in Solr
    try:
        sim_vector_stats = get_search_engine().get_num_sim_vectors_indexed_per_similarity_space()
    except SearchEngineException:
        sim_vector_stats = {}

    # Add sim vector stats from DB
    for similarity_space_name in settings.SIMILARITY_SPACES_NAMES:
        num_vectors_in_db = SoundSimilarityVector.objects.filter(
            similarity_space_name=similarity_space_name,
            sound__processing_state="OK",
            sound__moderation_state="OK",
        ).count()
        if similarity_space_name not in sim_vector_stats:
            sim_vector_stats[similarity_space_name] = {}
        sim_vector_stats[similarity_space_name]["num_vectors_in_db"] = num_vectors_in_db

    tvars = {
        "sim_vector_stats": sim_vector_stats,
        "activePage": "similarity",
    }
    return render(request, "monitor/similarity.html", tvars)


@login_required
@user_passes_test(user_is_staff, login_url="/")
def monitor_moderation(request):
    sounds_in_moderators_queue_count = tickets.views._get_sounds_in_moderators_queue_count(request.user)
    new_upload_count = tickets.views.new_sound_tickets_count()
    _, tardy_moderator_sounds_count = tickets.views._get_tardy_moderator_tickets_and_count()
    _, tardy_user_sounds_count = tickets.views._get_tardy_user_tickets_and_count()

    time_span = timezone.now() - datetime.timedelta((6 * 365) // 12)
    # Maybe we should user created and not modified
    user_ids = tickets.models.Ticket.objects.filter(
        status=TICKET_STATUS_CLOSED, created__gt=time_span, assignee__isnull=False
    ).values_list("assignee_id", flat=True)
    counter = Counter(user_ids)
    moderators = User.objects.filter(id__in=list(counter.keys()))
    moderators = [(counter.get(m.id), m) for m in moderators.all()]
    ordered = sorted(moderators, key=lambda m: m[0], reverse=True)

    tvars = {
        "new_upload_count": new_upload_count,
        "tardy_moderator_sounds_count": tardy_moderator_sounds_count,
        "tardy_user_sounds_count": tardy_user_sounds_count,
        "sounds_in_moderators_queue_count": sounds_in_moderators_queue_count,
        "moderators": ordered,
        "activePage": "moderation",
    }
    return render(request, "monitor/moderation.html", tvars)


@login_required
@user_passes_test(user_is_staff, login_url="/")
def monitor_stats(request):
    tvars = {"activePage": "stats"}
    return render(request, "monitor/stats.html", tvars)


@login_required
@user_passes_test(user_is_staff, login_url="/")
def monitor_donations(request):
    tvars = {"activePage": "donations"}
    return render(request, "monitor/donations.html", tvars)


@login_required
@user_passes_test(user_is_staff, login_url="/")
def moderators_stats(request):
    return HttpResponseRedirect(reverse("monitor-moderation"))


@login_required
@user_passes_test(user_is_staff, login_url="/")
def queries_stats_ajax(request):
    try:
        auth = (settings.GRAYLOG_USERNAME, settings.GRAYLOG_PASSWORD)
        params = {
            "query": "*",
            "range": 14 * 60 * 60 * 24,
            "filter": f"streams:{settings.GRAYLOG_SEARCH_STREAM_ID}",
            "field": "query",
        }
        with count_http_timeouts("graylog"):
            req = requests.get(
                settings.GRAYLOG_DOMAIN + "/api/search/universal/relative/terms",
                auth=auth,
                params=params,
                timeout=settings.EXTERNAL_HTTP_TIMEOUT_SECONDS,
            )
        req.raise_for_status()
        return JsonResponse(req.json())
    except (requests.RequestException, ValueError):
        return HttpResponse(status=500)


@login_required
@user_passes_test(user_is_staff, login_url="/")
def tags_stats_ajax(request):
    tags_stats = caches["persistent"].get("tags_stats")
    return JsonResponse(tags_stats or {})


@login_required
@user_passes_test(user_is_staff, login_url="/")
def sounds_stats_ajax(request):
    sounds_stats = caches["persistent"].get("sounds_stats")
    return JsonResponse(sounds_stats or {})


@login_required
@user_passes_test(user_is_staff, login_url="/")
def active_users_stats_ajax(request):
    active_users_stats = caches["persistent"].get("active_users_stats")
    return JsonResponse(active_users_stats or {})


@login_required
@user_passes_test(user_is_staff, login_url="/")
def users_stats_ajax(request):
    users_stats = caches["persistent"].get("users_stats")
    return JsonResponse(users_stats or {})


@login_required
@user_passes_test(user_is_staff, login_url="/")
def downloads_stats_ajax(request):
    downloads_stats = caches["persistent"].get("downloads_stats")
    return JsonResponse(downloads_stats or {})


def _parse_date_param(value):
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"Invalid date: {value}")


@login_required
@user_passes_test(user_is_staff, login_url="/")
def donations_stats_ajax(request):
    """Donation statistics for the Donations panel.

    The optional `start` and `end` GET parameters (YYYY-MM-DD, both inclusive) set the date range used for the daily
    data, the monthly data and the period statistics. Without them, the daily data covers the last
    donations_stats.DEFAULT_DAYS days, and the monthly data and period statistics the last
    donations_stats.DEFAULT_MONTHS months (including the current ones). The yearly data always covers every year
    since the first donation.
    """
    try:
        start = _parse_date_param(request.GET.get("start"))
        end = _parse_date_param(request.GET.get("end"))
    except ValueError as e:
        return JsonResponse({"error": str(e)}, status=400)

    today = timezone.localdate()
    if start is None and end is None:
        daily_start, daily_end = today - datetime.timedelta(days=donations_stats.DEFAULT_DAYS - 1), today
        monthly_start, monthly_end = donations_stats.months_ago(today, donations_stats.DEFAULT_MONTHS - 1), today
    else:
        end = end or today
        start = start or end - datetime.timedelta(days=donations_stats.DEFAULT_DAYS - 1)
        if start > end:
            return JsonResponse({"error": "start date must not be after end date"}, status=400)
        daily_start, daily_end = monthly_start, monthly_end = start, end

    return JsonResponse(
        {
            "daily": donations_stats.daily(daily_start, daily_end),
            "monthly": donations_stats.monthly(monthly_start, monthly_end),
            "yearly": donations_stats.yearly(),
            "period": donations_stats.period(monthly_start, monthly_end),
        }
    )


@login_required
@user_passes_test(user_is_staff, login_url="/")
def totals_stats_ajax(request):
    totals_stats = caches["persistent"].get("totals_stats")
    return JsonResponse(totals_stats or {})


@login_required
@user_passes_test(user_is_staff, login_url="/")
def process_sounds(request):
    # Send sounds to processing according to their processing_state
    processing_status = request.GET.get("prs", None)
    if processing_status:
        sounds_to_process = None
        if processing_status in ["FA", "PE"]:
            sounds_to_process = Sound.objects.filter(processing_state=processing_status)

        # Remove sounds from the list that are already in the queue or are being processed right now
        if sounds_to_process:
            sounds_to_process = sounds_to_process.exclude(processing_ongoing_state="PR").exclude(
                processing_ongoing_state="QU"
            )
            for sound in sounds_to_process:
                sound.process(force=True)

    # Send sounds to processing according to their processing_ongoing_state
    processing_ongoing_state = request.GET.get("pros", None)
    if processing_ongoing_state:
        sounds_to_process = None
        if processing_ongoing_state in ["QU", "PR"]:
            sounds_to_process = Sound.objects.filter(processing_ongoing_state=processing_ongoing_state)

        if sounds_to_process:
            for sound in sounds_to_process:
                sound.process(force=True)

    return HttpResponseRedirect(reverse("monitor-processing"))


@login_required
@user_passes_test(user_is_staff, login_url="/")
def moderator_stats_ajax(request):
    user_id = request.GET.get("user_id", None)
    time_span = timezone.now() - datetime.timedelta((6 * 365) // 12)
    tickets_mod = (
        tickets.models.Ticket.objects.filter(assignee_id=user_id, status=TICKET_STATUS_CLOSED, created__gt=time_span)
        .extra(select={"day": "date(modified)"})
        .values("day")
        .order_by()
        .annotate(Count("id"))
    )

    return JsonResponse(list(tickets_mod), safe=False)
