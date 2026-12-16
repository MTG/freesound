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

import requests
from django.conf import settings

from utils.prometheus_metrics import count_http_timeouts

_BASE_URL = "http://%s:%i/" % (settings.TAGRECOMMENDATION_ADDRESS, settings.TAGRECOMMENDATION_PORT)
_URL_RECOMMEND_TAGS = "recommend_tags/"


def _get_url_as_json(url, params):
    with count_http_timeouts("tagrecommendation"):
        with requests.get(url, params=params, timeout=settings.EXTERNAL_HTTP_TIMEOUT_SECONDS) as response:
            response.raise_for_status()
            return response.json()


def _result_or_exception(result):
    if not result["error"]:
        return result["result"]
    else:
        raise Exception(result["result"])


class TagRecommendation(object):
    @classmethod
    def recommend_tags(cls, input_tags, max_number_of_tags=None):
        params = {"input_tags": ",".join(input_tags)}
        if max_number_of_tags:
            params["max_number_of_tags"] = max_number_of_tags
        return _result_or_exception(_get_url_as_json(_BASE_URL + _URL_RECOMMEND_TAGS, params))
