import csv
import io
from collections.abc import Iterable
from datetime import datetime
from typing import Literal, TypedDict
from urllib.parse import urljoin

from django.contrib.auth.models import User
from django.db.models import Case, CharField, F, QuerySet, Value, When
from django.urls import reverse

from general.templatetags.util import license_with_version
from sounds.models import Download, PackDownload


class SoundAttribution(TypedDict):
    created: datetime
    download_type: Literal["sound"]
    item_id: int
    username: str
    title: str
    license_name: str
    license_url: str


class PackAttribution(TypedDict):
    created: datetime
    download_type: Literal["pack"]
    item_id: int
    username: str
    title: str
    license_name: None
    license_url: None


AttributionDownload = SoundAttribution | PackAttribution


def get_attribution_downloads(user: User) -> QuerySet[Download, AttributionDownload]:
    """Get attributions for all sounds and packs downloaded by a user
    If a Sound download has a license set at time of download use that, otherwise use the
    sound's license.
    Don't return license details for packs, they have a separate license file in the archive
    """
    sounds: QuerySet[Download, SoundAttribution] = Download.objects.filter(user=user).values(
        "created",
        download_type=Value("sound"),
        item_id=F("sound_id"),
        username=F("sound__user__username"),
        title=F("sound__original_filename"),
        license_name=Case(When(license__name="", then=F("sound__license__name")), default=F("license__name")),
        license_url=Case(When(license__name="", then=F("sound__license__deed_url")), default=F("license__deed_url")),
    )
    packs: QuerySet[PackDownload, PackAttribution] = PackDownload.objects.filter(user=user).values(
        "created",
        download_type=Value("pack"),
        item_id=F("pack_id"),
        username=F("pack__user__username"),
        title=F("pack__name"),
        license_name=Value(None, output_field=CharField()),
        license_url=Value(None, output_field=CharField()),
    )
    return sounds.union(packs).order_by("-created")


def _attribution_license_name(row: AttributionDownload) -> str:
    # Show a real license name for a sound download, but a placeholder for pack downloads
    if row["download_type"] == "pack":
        return "See individual sound licenses"
    return license_with_version(row["license_name"], row["license_url"])


def attribution_csv(downloads: Iterable[AttributionDownload]) -> str:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Download Type", "File Name", "User", "License", "Timestamp"])
    for row in downloads:
        writer.writerow(
            [
                row["download_type"][0].upper(),
                row["title"],
                row["username"],
                _attribution_license_name(row),
                row["created"],
            ]
        )
    return output.getvalue()


def attribution_txt(downloads: Iterable[AttributionDownload]) -> str:
    return "".join(
        f"{row['download_type'][0].upper()}: {row['title']} by {row['username']} "
        f"| License: {_attribution_license_name(row)} | Timestamp: {row['created']}\n"
        for row in downloads
    )


def attribution_json(downloads: Iterable[AttributionDownload], base_url: str) -> list[dict[str, str]]:
    output: list[dict[str, str]] = []
    for row in downloads:
        item_type = row["download_type"]
        username = row["username"]
        item_url = urljoin(base_url, reverse(item_type, args=[username, row["item_id"]]))
        output.append(
            {
                f"{item_type}_url": item_url,
                f"{item_type}_name": row["title"],
                "author_url": urljoin(base_url, reverse("account", args=[username])),
                "author_name": username,
                "license_url": item_url if row["download_type"] == "pack" else row["license_url"],
                "license_name": _attribution_license_name(row),
                "timestamp": str(row["created"]),
            }
        )
    return output
