import feedparser
import requests
from bs4 import BeautifulSoup
from django.conf import settings

from utils.prometheus_metrics import count_http_timeouts


def fetch_blog_entries(url):
    if not url:
        return []
    try:
        with count_http_timeouts("rss"):
            response = requests.get(url, timeout=settings.EXTERNAL_HTTP_TIMEOUT_SECONDS)
            response.raise_for_status()
    except requests.RequestException:
        return []

    entries = feedparser.parse(response.content).entries[:5]
    for entry in entries:
        excerpt = BeautifulSoup(entry.get("summary", ""), "html.parser").get_text().strip()
        entry["summary"] = excerpt.removesuffix("Continue reading →").rstrip()
    return entries
