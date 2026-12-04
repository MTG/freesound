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

from urllib.parse import unquote

from django.conf import settings
from django.http import HttpResponseForbidden

from utils.search_metrics import suspicious_requests


def suspicious_search_response(request):
    """
    Attackers tend to try to overload us by sending bogus search requests with lots of tag filters.
    Stop the requests from getting to solr as soon as possible.
    """
    if request.user.is_authenticated:
        return None

    if request.headers.get("Referer") not in (None, "", "-"):
        return None

    query_filter = unquote(request.GET.get("f", ""))
    if query_filter.count("tag:") < 3:
        return None

    suspicious_requests.inc()
    return HttpResponseForbidden(
        '<!doctype html><title>Search</title>Suspicious search detected. <a href="">Retry search</a>',
        headers={"Cache-Control": "no-store"},
    )


class PaginationAbuseBlocked(Exception):
    """raised if a request has an invalid pagination value"""


def is_over_hard_page_limit(page: int):
    """True if the requested page exceeds the configured maximum page limit.

    Returns False (is disabled) when ``SEARCH_MAX_PAGE_HARD_LIMIT`` is None.
    """
    limit = settings.SEARCH_MAX_PAGE_HARD_LIMIT
    return limit is not None and page > limit
