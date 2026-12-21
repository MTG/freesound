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
import base64
import hashlib
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from bs4 import BeautifulSoup
from django.conf import settings
from django.contrib.auth.models import AnonymousUser, User
from django.contrib.contenttypes.models import ContentType
from django.contrib.sites.models import Site
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.http import Http404, HttpResponse
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from oauth2_provider.models import AccessToken, Grant, RefreshToken
from rest_framework.exceptions import ErrorDetail, ValidationError

from apiv2.admin import ApiV2ClientAdmin
from apiv2.apiv2_utils import FreesoundAPIViewMixin
from apiv2.models import ApiV2Client, ApiV2ClientThrottlingOverride
from apiv2.serializers import DEFAULT_FIELDS_IN_SOUND_LIST, SoundListSerializer, SoundSerializer, validate_tags
from bookmarks.models import Bookmark
from fscollections.models import Collection, CollectionSound
from sounds.models import DownloadAPI, PackDownloadAPI, PackDownloadSoundAPI, Sound
from utils.ratelimit import request_limit_events_total
from utils.search import SearchEngineUnavailableException, SearchResults
from utils.test_helpers import counter_samples, create_user_and_sounds

from .exceptions import (
    BadRequestException,
    NotFoundException,
    ServerErrorException,
    Throttled,
)
from .forms import SoundTextSearchFormAPI
from .handlers import api_exception_handler
from .renderers import XMLRenderer


class TestAPiViews(TestCase):
    fixtures = ["licenses"]

    def test_sound_detail_and_comments_require_public_sound(self):
        user, _, sounds = create_user_and_sounds(processing_state="OK", moderation_state="OK")
        sound = sounds[0]
        self.client.force_login(user)
        response = self.client.get(reverse("apiv2-sound-comments", args=[sound.id]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"], [])
        for moderation, processing in [("PE", "OK"), ("OK", "PE")]:
            sound.moderation_state, sound.processing_state = moderation, processing
            sound.save()
            for route in ["apiv2-sound-instance", "apiv2-sound-comments"]:
                for sound_id in [sound.id, sound.id + 1]:
                    with self.subTest(route=route, sound_id=sound_id, states=(moderation, processing)):
                        response = self.client.get(reverse(route, args=[sound_id]))
                        self.assertEqual(response.status_code, 404)
                        if route == "apiv2-sound-comments":
                            self.assertEqual(response.json(), {"detail": "Not found"})

    def test_pack_views_response_ok(self):
        user, packs, sounds = create_user_and_sounds(num_sounds=5, num_packs=1)
        for sound in sounds:
            sound.change_processing_state("OK")
            sound.change_moderation_state("OK")

        # Login so api returns session login based responses
        self.client.force_login(user)

        # 200 response on pack instance
        resp = self.client.get(reverse("apiv2-pack-instance", kwargs={"pk": packs[0].id}))
        self.assertEqual(resp.status_code, 200)

        # 200 response on pack instance sounds list (make it return all fields)
        resp = self.client.get(reverse("apiv2-pack-sound-list", kwargs={"pk": packs[0].id}) + "?fields=*")
        self.assertEqual(resp.status_code, 200)

        # 200 response on pack instance download
        # This test uses a https connection.
        resp = self.client.get(reverse("apiv2-pack-download", kwargs={"pk": packs[0].id}), secure=True)
        self.assertEqual(resp.status_code, 200)

    def test_basic_user_response_ok(self):
        user, packs, sounds = create_user_and_sounds(num_sounds=5, num_packs=1)

        # 200 response on login page
        resp = self.client.get(reverse("api-login"), secure=True)
        self.assertEqual(resp.status_code, 200)

        self.client.force_login(user)

        # 200 response on keys page
        resp = self.client.get(reverse("apiv2-apply"), secure=True)
        self.assertEqual(resp.status_code, 200)

        # 302 response on logout submission
        resp = self.client.post(reverse("api-logout"), secure=True)
        self.assertEqual(resp.status_code, 302)

    def test_user_views_response_ok(self):
        user, packs, sounds = create_user_and_sounds(num_sounds=5, num_packs=1)
        for sound in sounds:
            sound.change_processing_state("OK")
            sound.change_moderation_state("OK")
        self.client.force_login(user)

        # 200 response on user instance
        resp = self.client.get(reverse("apiv2-user-instance", kwargs={"username": user.username}))
        self.assertEqual(resp.status_code, 200)

        # 200 response on user instance sounds list (add all fields to return list)
        resp = self.client.get(reverse("apiv2-user-sound-list", kwargs={"username": user.username}) + "?fields=*")
        self.assertEqual(resp.status_code, 200)

    def test_sound_views_response_ok(self):
        user, packs, sounds = create_user_and_sounds(num_sounds=5, num_packs=1)
        for sound in sounds:
            sound.change_processing_state("OK")
            sound.change_moderation_state("OK")
        self.client.force_login(user)

        # 200 response on user instance
        resp = self.client.get(reverse("apiv2-sound-instance", kwargs={"pk": sounds[0].id}))
        self.assertEqual(resp.status_code, 200)


class TestAPI(TestCase):
    fixtures = ["licenses"]

    def test_cors_header(self):
        # Create App to login using token
        user, packs, sounds = create_user_and_sounds(num_sounds=5, num_packs=1)

        c = ApiV2Client.objects.create(
            user=user, status="OK", redirect_uri="https://freesound.com", url="https://freesound.com", name="test"
        )

        sound = sounds[0]
        sound.change_processing_state("OK")
        sound.change_moderation_state("OK")

        headers = {"HTTP_AUTHORIZATION": f"Token {c.key}", "HTTP_ORIGIN": "https://www.google.com"}
        resp = self.client.options(reverse("apiv2-sound-instance", kwargs={"pk": sound.id}), secure=True, **headers)
        self.assertEqual(resp.status_code, 200)
        # Check if header is present
        self.assertEqual(resp["ACCESS-CONTROL-ALLOW-ORIGIN"], "*")

    def test_encoding(self):
        # Create App to login using token
        user, packs, sounds = create_user_and_sounds(num_sounds=5, num_packs=1)

        c = ApiV2Client.objects.create(
            user=user, status="OK", redirect_uri="https://freesound.com", url="https://freesound.com", name="test"
        )

        sound = sounds[0]
        sound.change_processing_state("OK")
        sound.change_moderation_state("OK")

        headers = {
            "HTTP_AUTHORIZATION": f"Token {c.key}",
        }
        # make query that can't be decoded
        resp = self.client.options(
            "/apiv2/search/text/?query=ambient&filter=tag:(rain%20OR%CAfe)", secure=True, **headers
        )
        self.assertEqual(resp.status_code, 200)


class TestAPISoundWrites(TestCase):
    fixtures = ["licenses"]

    def setUp(self):
        self.user = User.objects.create_user("tag-writer")
        self.api_client = ApiV2Client.objects.create(name="Tag writer", user=self.user)
        token = AccessToken.objects.create(
            user=self.user,
            application=self.api_client.oauth_client,
            token="tag-write-test-token",
            expires=timezone.now() + timedelta(hours=1),
            scope="read write",
        )
        self.client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {token.token}"

    def test_edit_splits_tag_string(self):
        _, _, [sound] = create_user_and_sounds(
            user=self.user, tags="old-tag", moderation_state="OK", processing_state="OK"
        )
        response = self.client.post(
            reverse("apiv2-sound-edit", args=[sound.id]),
            {"tags": "bird forest wind"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertCountEqual(sound.tags.values_list("name", flat=True), ["bird", "forest", "wind"])

    @mock.patch("apiv2.views.utils.sound_upload.create_sound", return_value=SimpleNamespace(id=123))
    @mock.patch("apiv2.views.generate_tree", return_value=({}, {1: SimpleNamespace(name="bird.wav")}))
    def test_describe_calls_create_sound_with_oauth(self, generate_tree, create_sound):
        data = {
            "upload_filename": "bird.wav",
            "name": "Bird recording",
            "description": "Birds in the forest",
            "license": "Creative Commons 0",
            "tags": "bird forest wind",
        }
        response = self.client.post(reverse("apiv2-uploads-describe"), data)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["id"], 123)
        create_sound.assert_called_once_with(self.user, mock.ANY, apiv2_client=self.api_client)

        self.assertEqual(create_sound.call_args.args[1]["tags"], {"bird", "forest", "wind"})
        self.assertEqual(create_sound.call_args.args[1]["name"], "Bird recording")

    @mock.patch("apiv2.views.utils.sound_upload.create_sound", return_value=SimpleNamespace(id=123))
    @mock.patch("apiv2.views.generate_tree", return_value=({}, {1: SimpleNamespace(name="bird.wav")}))
    def test_describe_defaults_name_to_upload_filename(self, generate_tree, create_sound):
        response = self.client.post(
            reverse("apiv2-uploads-describe"),
            {
                "upload_filename": "bird.wav",
                "description": "Birds",
                "license": "Creative Commons 0",
                "tags": "bird forest wind",
            },
        )
        self.assertEqual(response.status_code, 201, response.content)
        create_sound.assert_called_once_with(self.user, mock.ANY, apiv2_client=self.api_client)
        self.assertEqual(create_sound.call_args.args[1]["name"], "bird.wav")

    @mock.patch("apiv2.views.utils.sound_upload.create_sound", return_value=SimpleNamespace(id=123))
    @mock.patch("apiv2.views.handle_uploaded_file")
    def test_upload_calls_create_sound_with_oauth(self, handle_uploaded_file, create_sound):
        response = self.client.post(
            reverse("apiv2-uploads-upload"),
            {
                "audiofile": SimpleUploadedFile("bird.wav", b"audio content"),
                "name": "Bird recording",
                "description": "Birds in the forest",
                "license": "Creative Commons 0",
                "bst_category": "ss-n",
                "tags": "bird forest wind",
            },
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["id"], 123)
        handle_uploaded_file.assert_called_once_with(self.user.id, mock.ANY)
        self.assertEqual(handle_uploaded_file.call_args.args[1].name, "bird.wav")
        create_sound.assert_called_once_with(self.user, mock.ANY, apiv2_client=self.api_client)
        fields = create_sound.call_args.args[1]
        self.assertEqual(fields["name"], "Bird recording")
        self.assertEqual(fields["tags"], {"bird", "forest", "wind"})
        self.assertEqual(fields["dest_path"], str(Path(self.user.profile.locations("uploads_dir")) / "bird.wav"))


class TestDownloadViews(TestCase):
    fixtures = ["licenses"]

    def setUp(self):
        self.password = "endpass"  # noqa: S105
        self.user, self.packs, self.sounds = create_user_and_sounds(num_sounds=3, num_packs=1, username="downloaduser")
        self.user.set_password(self.password)
        self.user.save()
        for sound in self.sounds:
            sound.change_processing_state("OK")
            sound.change_moderation_state("OK")

        self.api_client = ApiV2Client.objects.create(
            name="DownloadClient",
            user=self.user,
            allow_oauth_password_grant=True,
        )
        resp = self.client.post(
            reverse("oauth2_provider:access_token"),
            {
                "client_id": self.api_client.client_id,
                "grant_type": "password",
                "username": self.user.username,
                "password": self.password,
            },
            secure=True,
        )
        self.auth_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {resp.json()['access_token']}",
        }

    @override_settings(USE_CDN_FOR_DOWNLOADS=True, USE_CDN_FOR_API_DOWNLOADS=False)
    @mock.patch("apiv2.views.sendfile", return_value=HttpResponse("Dummy response"))
    @mock.patch("apiv2.views.os.path.exists", return_value=True)
    def test_download_sound_creates_download_api_object(self, exists, sendfile):
        sound = self.sounds[0]
        self.assertEqual(DownloadAPI.objects.count(), 0)

        resp = self.client.get(
            reverse("apiv2-sound-download", kwargs={"pk": sound.id}), secure=True, **self.auth_headers
        )
        self.assertEqual(resp.status_code, 200)

        self.assertEqual(DownloadAPI.objects.count(), 1)
        download_api = DownloadAPI.objects.get()
        self.assertEqual(download_api.sound_id, sound.id)
        self.assertEqual(download_api.user_id, self.user.id)
        self.assertEqual(download_api.api_client_id, self.api_client.id)
        self.assertEqual(download_api.license_id, sound.license_id)

    @override_settings(USE_CDN_FOR_DOWNLOADS=False, USE_CDN_FOR_API_DOWNLOADS=True)
    @mock.patch("apiv2.views.os.path.exists", return_value=True)
    @mock.patch("apiv2.views.generate_cdn_download_url")
    def test_download_sound_cdn_redirect(self, cdn_url, exists):
        sound = self.sounds[0]
        signed_url = "https://cdn.freesound.org/sounds/0/1.wav?md5=signature&expires=123&filename=sound.wav"
        cdn_url.return_value = signed_url

        response = self.client.get(reverse("apiv2-sound-download", args=[sound.id]), secure=True, **self.auth_headers)

        self.assertRedirects(response, signed_url, fetch_redirect_response=False)
        self.assertEqual(DownloadAPI.objects.filter(sound=sound).count(), 1)

    @override_settings(USE_CDN_FOR_API_DOWNLOADS=True)
    @mock.patch("apiv2.views.sendfile", return_value=HttpResponse("Dummy response"))
    @mock.patch("apiv2.views.os.path.exists", return_value=True)
    @mock.patch("apiv2.views.generate_cdn_download_url", return_value=None)
    def test_download_sound_cdn_fallback(self, cdn_url, exists, sendfile):
        sound = self.sounds[0]

        self.client.get(reverse("apiv2-sound-download", args=[sound.id]), secure=True, **self.auth_headers)

        sendfile.assert_called_once()

    @override_settings(USE_CDN_FOR_DOWNLOADS=True, USE_CDN_FOR_API_DOWNLOADS=True)
    def test_download_pack_creates_pack_download_api_objects(self):
        pack = self.packs[0]
        self.assertEqual(PackDownloadAPI.objects.count(), 0)
        self.assertEqual(PackDownloadSoundAPI.objects.count(), 0)

        resp = self.client.get(reverse("apiv2-pack-download", kwargs={"pk": pack.id}), secure=True, **self.auth_headers)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["X-Archive-Files"], "zip")

        self.assertEqual(PackDownloadAPI.objects.count(), 1)
        pack_download_api = PackDownloadAPI.objects.get()
        self.assertEqual(pack_download_api.pack_id, pack.id)
        self.assertEqual(pack_download_api.user_id, self.user.id)
        self.assertEqual(pack_download_api.api_client_id, self.api_client.id)

        pack_sounds = list(pack.sounds.all())
        self.assertEqual(
            PackDownloadSoundAPI.objects.filter(pack_download_api=pack_download_api).count(), len(pack_sounds)
        )
        for sound in pack_sounds:
            self.assertTrue(
                PackDownloadSoundAPI.objects.filter(
                    pack_download_api=pack_download_api, sound=sound, license_id=sound.license_id
                ).exists()
            )


class TestApiSearchServerError(TestCase):
    """When the search backend reports a server-side fault (5xx or unreachable), the API must
    return a 500 with a generic message and must not leak the raw Solr reason to the client."""

    SOLR_REASON = "Failed to connect to server at http://solr:8983/solr/freesound"
    EXPECTED_MESSAGE = "There was a problem performing your search, please try again later."

    def setUp(self):
        user = User.objects.create_user(username="searchuser")
        self.client_key = ApiV2Client.objects.create(
            user=user, status="OK", redirect_uri="https://freesound.com", url="https://freesound.com", name="test"
        ).key

    def _search(self):
        headers = {"HTTP_AUTHORIZATION": f"Token {self.client_key}"}
        return self.client.get(reverse("apiv2-sound-text-search") + "?query=test", secure=True, **headers)

    @mock.patch("apiv2.apiv2_utils.get_search_engine")
    def test_server_error_returns_generic_500_without_leaking_solr_reason(self, get_search_engine):
        get_search_engine.return_value.search_sounds.side_effect = SearchEngineUnavailableException(self.SOLR_REASON)

        resp = self._search()

        self.assertEqual(resp.status_code, 500)
        self.assertEqual(resp.json()["detail"], self.EXPECTED_MESSAGE)
        self.assertNotIn(self.SOLR_REASON, resp.content.decode())


class TestSoundCombinedSearchFormAPI(SimpleTestCase):
    # Query
    def test_query_empty_valid(self):
        for query in [" ", "", '" "', '""', "' '", "''"]:
            form = SoundTextSearchFormAPI(data={"query": query})
            self.assertTrue(form.is_valid())
            self.assertEqual(form.cleaned_data["query"], "")

    # Filter
    def test_filter_empty_invalid(self):
        for filt in ["", " "]:
            form = SoundTextSearchFormAPI(data={"filter": filt})
            with self.assertRaisesMessage(BadRequestException, "Invalid filter."):
                self.assertFalse(form.is_valid())

    def test_filter_valid(self):
        filt = "text"
        form = SoundTextSearchFormAPI(data={"filter": "text"})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["filter"], filt)

    # Page
    def test_page_empty_valid(self):
        form = SoundTextSearchFormAPI(data={})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["page"], 1)

    def test_page_bogus_valid(self):
        for page in ["", "test"]:
            form = SoundTextSearchFormAPI(data={"page": page})
            self.assertTrue(form.is_valid())
            self.assertEqual(form.cleaned_data["page"], 1)

    # Sort
    def test_sort_empty_valid(self):
        form = SoundTextSearchFormAPI(data={})
        self.assertTrue(form.is_valid())
        sort = form.cleaned_data["sort"]
        self.assertEqual(len(sort), 1)
        self.assertEqual(sort[0], "score desc")

    def test_sort_multiple_valid(self):
        form = SoundTextSearchFormAPI(data={"sort": "rating_desc"})
        self.assertTrue(form.is_valid())
        sort = form.cleaned_data["sort"]
        self.assertEqual(sort[0], "avg_rating desc")
        self.assertEqual(len(sort), 2)
        self.assertEqual(sort[1], "num_ratings desc")

    # Group by pack
    def test_group_by_pack_valid(self):
        group_by_pack = "1"
        form = SoundTextSearchFormAPI(data={"group_by_pack": group_by_pack})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["group_by_pack"], group_by_pack)

    def test_group_by_pack_bogus_valid(self):
        for group_by_pack in ["0", "", "test"]:
            form = SoundTextSearchFormAPI(data={"group_by_pack": group_by_pack})
            self.assertTrue(form.is_valid())
            self.assertEqual(form.cleaned_data["group_by_pack"], "")

    # Page size
    def test_page_size_empty_valid(self):
        form = SoundTextSearchFormAPI(data={})
        self.assertTrue(form.is_valid())
        self.assertTrue(form.cleaned_data[settings.APIV2["PAGE_SIZE_QUERY_PARAM"]], settings.APIV2["PAGE_SIZE"])

    def test_page_size_max_valid(self):
        param = settings.APIV2["PAGE_SIZE_QUERY_PARAM"]
        form = SoundTextSearchFormAPI(data={param: settings.APIV2["MAX_PAGE_SIZE"] + 1})
        self.assertTrue(form.is_valid())
        self.assertTrue(form.cleaned_data[param], settings.APIV2["MAX_PAGE_SIZE"])


class TestSoundListSerializer(TestCase):
    fixtures = ["licenses", "sounds"]

    def setUp(self):
        self.ss = Sound.objects.all()[0:5]
        self.sids = [s.id for s in self.ss]
        self.factory = RequestFactory()

    def test_num_fields(self):
        # Test that serializer returns only fields included in fields parameter of the request

        sounds_dict = Sound.objects.dict_ids(sound_ids=self.sids)

        # When 'fields' parameter is not used, return default ones
        dummy_request = self.factory.get(reverse("apiv2-sound-search"), {"fields": ""})
        serialized_sound = SoundListSerializer(list(sounds_dict.values())[0], context={"request": dummy_request}).data
        self.assertCountEqual(list(serialized_sound.keys()), DEFAULT_FIELDS_IN_SOUND_LIST.split(","))

        # When only some parameters are specified
        fields_parameter = "id,username"
        dummy_request = self.factory.get(reverse("apiv2-sound-search"), {"fields": fields_parameter})
        serialized_sound = SoundListSerializer(list(sounds_dict.values())[0], context={"request": dummy_request}).data
        self.assertCountEqual(list(serialized_sound.keys()), fields_parameter.split(","))

        # When all parameters are specified
        fields_parameter = ",".join(SoundListSerializer.Meta.fields)
        dummy_request = self.factory.get(reverse("apiv2-sound-search"), {"fields": fields_parameter})
        serialized_sound = SoundListSerializer(list(sounds_dict.values())[0], context={"request": dummy_request}).data
        self.assertCountEqual(list(serialized_sound.keys()), fields_parameter.split(","))

    def test_num_queries(self):
        # Test that the serializer does not perform any extra query when serializing sounds regardless of the number
        # of sounds and the number of requested fields. This will be as long as sound object passed to the serializer
        # has been obtained using Sound.objects.dict_ids or Sound.objects.bulk_query_id

        # Make sure sound content type and site objects are cached to avoid further queries
        ContentType.objects.get_for_model(Sound)
        Site.objects.get_current()

        field_sets = [
            "",  # default fields
            ",".join(SoundListSerializer.Meta.fields),  # all fields
        ]

        # Test when serializing a single sound
        for field_set in field_sets:
            sounds_dict = Sound.objects.dict_ids(
                sound_ids=self.sids[0],
                include_audio_descriptors=True,
                include_similarity_vectors=True,
                include_remix_subqueries=True,
            )
            with self.assertNumQueries(0):
                dummy_request = self.factory.get(reverse("apiv2-sound-search"), {"fields": field_set})
                # Call serializer .data to actually get the data and potentially trigger unwanted extra queries
                _ = SoundListSerializer(list(sounds_dict.values())[0], context={"request": dummy_request}).data

        # Test when serializing multiple sounds
        for field_set in field_sets:
            sounds_dict = Sound.objects.dict_ids(
                sound_ids=self.sids,
                include_audio_descriptors=True,
                include_similarity_vectors=True,
                include_remix_subqueries=True,
            )
            with self.assertNumQueries(0):
                dummy_request = self.factory.get(reverse("apiv2-sound-search"), {"fields": field_set})
                for sound in sounds_dict.values():
                    # Call serializer .data to actually get the data and potentially trigger unwanted extra queries
                    _ = SoundListSerializer(sound, context={"request": dummy_request}).data


class TestSoundSerializer(TestCase):
    fixtures = ["licenses", "sounds"]

    def setUp(self):
        self.sound_id = Sound.objects.first().id
        self.factory = RequestFactory()

    def test_num_fields_and_num_queries(self):
        # Make sure sound content type and site objects are cached to avoid further queries
        ContentType.objects.get_for_model(Sound)
        Site.objects.get_current()

        with self.assertNumQueries(1):
            # Test that the serialized sound instance includes all fields in the serializer and does not perform any
            # extra query. Because in this test we get sound info using Sound.objects.bulk_query_id, the serializer
            # should perform no extra queries to render the data
            sound = Sound.objects.bulk_query_id(
                self.sound_id,
                include_audio_descriptors=True,
                include_similarity_vectors=True,
                include_remix_subqueries=True,
            )[0]
            dummy_request = self.factory.get(reverse("apiv2-sound-instance", args=[self.sound_id]) + "?fields=*")
            serialized_sound = SoundSerializer(sound, context={"request": dummy_request}).data
            # Check that at least all fields in the serializer Meta are present in the serialized data
            self.assertTrue(
                len(set(serialized_sound.keys()).intersection(set(SoundSerializer.Meta.fields)))
                == len(SoundSerializer.Meta.fields)
            )


class TestApiV2Client(TestCase):
    fixtures = ["users"]

    def test_credentials_require_owner(self):
        owner = User.objects.get(username="User1")
        outsider = User.objects.get(username="User2")
        credential = ApiV2Client.objects.create(user=owner, name="Owner app")
        self.client.force_login(outsider)
        for route in ["apiv2-edit-credential", "apiv2-monitor-credential", "apiv2-delete-credential"]:
            with self.subTest(route=route):
                request = self.client.post if route == "apiv2-delete-credential" else self.client.get
                self.assertEqual(request(reverse(route, args=[credential.pk])).status_code, 404)
        credential.refresh_from_db()
        credential.oauth_client.refresh_from_db()
        self.client.force_login(owner)
        self.assertEqual(self.client.get(reverse("apiv2-edit-credential", args=[credential.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("apiv2-monitor-credential", args=[credential.pk])).status_code, 200)
        credentials_page = self.client.get(reverse("apiv2-apply"))
        for action in ["edit", "monitor", "delete"]:
            with self.subTest(action=action):
                self.assertContains(credentials_page, reverse(f"apiv2-{action}-credential", args=[credential.pk]))
                old_url = f"/apiv2/apply/credentials/{credential.key}/{action}/"
                self.assertNotContains(credentials_page, old_url)
                request = self.client.post if action == "delete" else self.client.get
                self.assertEqual(request(old_url).status_code, 404)
        delete_url = reverse("apiv2-delete-credential", args=[credential.pk])
        self.assertEqual(self.client.get(delete_url).status_code, 405)
        credential.refresh_from_db()
        oauth_client = credential.oauth_client
        self.assertRedirects(self.client.post(delete_url), reverse("apiv2-apply"))
        self.assertFalse(ApiV2Client.objects.filter(pk=credential.pk).exists())
        self.assertFalse(type(oauth_client).objects.filter(pk=oauth_client.pk).exists())

    def test_urls_length_validation(self):
        """URLs are limited to a length of 200 characters at the DB level, test that passing a longer URL raised a
        for validation error instead of a DB error.
        """
        user = User.objects.create_user("testuser")
        self.client.force_login(user)
        resp = self.client.post(
            reverse("apiv2-apply"),
            data={
                "name": "Name for the app",
                "url": "http://example.com/a/super/long/paaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
                "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
                "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaath",
                "redirect_uri": "http://example.com/a/super/long/paaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
                "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
                "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaath",
                "description": "test description",
                "accepted_tos": "1",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("redirect_uri", resp.context["form"].errors)
        self.assertIn("url", resp.context["form"].errors)


class TestMeResources(TestCase):
    fixtures = ["licenses"]

    def setUp(self):
        # Create users
        self.end_user_password = "endpass"  # noqa: S105
        self.end_user = User.objects.create_user("end_user", password=self.end_user_password, email="enduser@mail.com")
        self.dev_user = User.objects.create_user("dev_user", password="devpass", email="devuser@mail.com")

        # Create clients
        client = ApiV2Client.objects.create(
            name="PasswordClient",
            user=self.dev_user,
            allow_oauth_password_grant=True,
        )

        # Get access token for end_user
        resp = self.client.post(
            reverse("oauth2_provider:access_token"),
            {
                "client_id": client.client_id,
                "grant_type": "password",
                "username": self.end_user.username,
                "password": self.end_user_password,
            },
            secure=True,
        )
        self.auth_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {resp.json()['access_token']}",
        }

        # Create sounds and content
        _, _, sounds = create_user_and_sounds(user=self.end_user, num_sounds=5, num_packs=1)
        for sound in sounds:
            sound.change_processing_state("OK")
            sound.change_moderation_state("OK")

        self.sounds = sounds
        self.category = Collection.objects.create(name="Category1", user=self.end_user)
        self.default_collection = Collection.objects.create(
            name="My bookmarks", user=self.end_user, is_default_collection=True
        )
        for sound, collection in zip(sounds[:4], [self.default_collection] * 2 + [self.category] * 2):
            collection.add_sound(sound, self.end_user)

    def get_with_lifecycle_counts(self, url):
        with (
            mock.patch.object(
                FreesoundAPIViewMixin,
                "get_request_information",
                autospec=True,
                side_effect=FreesoundAPIViewMixin.get_request_information,
            ) as information,
            mock.patch.object(
                FreesoundAPIViewMixin,
                "store_monitor_usage",
                autospec=True,
                side_effect=FreesoundAPIViewMixin.store_monitor_usage,
            ) as usage,
            mock.patch.object(
                FreesoundAPIViewMixin,
                "redirect_if_needed",
                autospec=True,
                side_effect=FreesoundAPIViewMixin.redirect_if_needed,
            ) as redirect,
        ):
            response = self.client.get(url, secure=True, **self.auth_headers)
        information.assert_called_once()
        usage.assert_called_once()
        redirect.assert_called_once()
        return response

    def test_bookmark_categories_run_lifecycle_once(self):
        response = self.get_with_lifecycle_counts(reverse("apiv2-me-bookmark-categories"))
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.category.id, [category["id"] for category in response.json()["results"]])

    def test_bookmark_sounds_run_lifecycle_once(self):
        response = self.get_with_lifecycle_counts(
            reverse("apiv2-me-bookmark-category-sounds", args=[self.category.id]),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual({sound["id"] for sound in response.json()["results"]}, {s.id for s in self.sounds[2:4]})

    def test_bookmark_options_describes_post_fields(self):
        self.client.force_login(self.end_user)
        response = self.client.options(reverse("apiv2-user-create-bookmark", args=[self.sounds[0].id]), secure=True)
        self.assertEqual(response.status_code, 200)
        category = response.json()["actions"]["POST"]["category"]
        self.assertEqual(category["type"], "string")
        self.assertFalse(category["required"])

    def test_me_resource(self):
        # 200 response on me resource
        resp = self.client.get(reverse("apiv2-me"), secure=True, **self.auth_headers)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["username"], self.end_user.username)

    def test_bookmark_resources(self):
        # 200 response on list of bookmark categories
        resp = self.client.get(reverse("apiv2-me-bookmark-categories"), secure=True, **self.auth_headers)
        self.assertEqual(resp.status_code, 200)

        # 200 response on getting sounds for bookmark category without name
        resp = self.client.get(
            reverse("apiv2-me-bookmark-category-sounds", kwargs={"category_id": 0}) + "?fields=*",
            secure=True,
            **self.auth_headers,
        )
        self.assertEqual(resp.status_code, 200)

        self.assertEqual({s["id"] for s in resp.json()["results"]}, {s.id for s in self.sounds[:2]})

        # 200 response on getting sounds for bookmark category with name
        resp = self.client.get(
            reverse("apiv2-me-bookmark-category-sounds", kwargs={"category_id": self.category.id}) + "?fields=*",
            secure=True,
            **self.auth_headers,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual({s["id"] for s in resp.json()["results"]}, {s.id for s in self.sounds[2:4]})

    def test_bookmark_collection_sounds_ordered_by_date_added(self):
        # Return sounds in the order that they are added to the collection.
        self.category.add_sound(self.sounds[0], self.end_user)
        response = self.client.get(
            reverse("apiv2-me-bookmark-category-sounds", args=[self.category.id]),
            secure=True,
            **self.auth_headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [sound["id"] for sound in response.json()["results"]],
            [self.sounds[0].id, self.sounds[3].id, self.sounds[2].id],
        )

    def test_bookmark_collection_must_be_owned(self):
        other_collection = Collection.objects.create(name="Other", user=self.dev_user, public=True)
        other_collection.maintainers.add(self.end_user)
        for category_id in [other_collection.id, other_collection.id + 1]:
            with self.subTest(category_id=category_id):
                response = self.client.get(
                    reverse("apiv2-me-bookmark-category-sounds", args=[category_id]),
                    secure=True,
                    **self.auth_headers,
                )
                self.assertEqual(response.status_code, 404)

    def test_bookmark_collections_only_return_public_accepted_sounds(self):
        # Seed entries independently of form validation, then demote a bookmarked sound.
        self.sounds[0].change_moderation_state("PE")
        self.sounds[1].change_processing_state("PE")
        for collection in [self.default_collection, self.category]:
            for sound in self.sounds:
                CollectionSound.objects.get_or_create(
                    collection=collection, sound=sound, defaults={"user": self.end_user, "status": "OK"}
                )
            CollectionSound.objects.filter(collection=collection, sound=self.sounds[2]).update(status="PE")
        for category_id in [0, self.category.id]:
            with self.subTest(category_id=category_id):
                response = self.client.get(
                    reverse("apiv2-me-bookmark-category-sounds", args=[category_id]),
                    secure=True,
                    **self.auth_headers,
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual({s["id"] for s in response.json()["results"]}, {s.id for s in self.sounds[3:]})

    @override_settings(ENABLE_COLLECTIONS=False)
    def test_legacy_bookmarks_only_return_public_sounds(self):
        for sound in self.sounds[:3]:
            Bookmark.objects.create(user=self.end_user, sound=sound)
        self.sounds[0].change_moderation_state("PE")
        self.sounds[1].change_processing_state("PE")
        response = self.client.get(
            reverse("apiv2-me-bookmark-category-sounds", args=[0]), secure=True, **self.auth_headers
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual([s["id"] for s in response.json()["results"]], [self.sounds[2].id])


class PKCERegistrationMigrationTestCase(TransactionTestCase):
    def test_existing_registrations_are_optional_and_new_registrations_require_pkce(self):
        previous = [("apiv2", "0008_rename_allow_oauth_passoword_grant_apiv2client_allow_oauth_password_grant")]
        current = [("apiv2", "0009_apiv2client_require_pkce")]
        executor = MigrationExecutor(connection)
        executor.migrate(previous)
        try:
            old_apps = executor.loader.project_state(previous).apps
            user = old_apps.get_model("auth", "User").objects.create(username="legacy_developer")
            legacy = old_apps.get_model("apiv2", "ApiV2Client").objects.create(user_id=user.pk, name="Legacy app")
            executor = MigrationExecutor(connection)
            executor.migrate(current)
            # Use the historical model so the test does not break when later migrations add new fields
            CurrentApiV2Client = executor.loader.project_state(current).apps.get_model("apiv2", "ApiV2Client")
            self.assertFalse(CurrentApiV2Client.objects.get(pk=legacy.pk).require_pkce)
            new_client = CurrentApiV2Client.objects.create(user_id=user.pk, name="New app")
            self.assertTrue(new_client.require_pkce)
            new_client.refresh_from_db()
            self.assertTrue(new_client.require_pkce)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes("apiv2"))


class APIAuthenticationTestCase(TestCase):
    def setUp(self):
        # Create users
        self.end_user_password = "endpass"  # noqa: S105
        self.end_user = User.objects.create_user("end_user", password=self.end_user_password, email="enduser@mail.com")
        self.dev_user = User.objects.create_user("dev_user", password="devpass", email="devuser@mail.com")

        # Create clients
        ApiV2Client.objects.create(
            name="PasswordClient",
            user=self.dev_user,
            allow_oauth_password_grant=True,
        )
        ApiV2Client.objects.create(
            name="AuthorizationCodeClient",
            user=self.dev_user,
            allow_oauth_password_grant=False,
            require_pkce=False,  # Model an application registered before PKCE enforcement.
        )

    def test_oauth_account_switch_preserves_authorization_parameters(self):
        application = ApiV2Client.objects.create(
            user=self.dev_user, name="Account switch", redirect_uri="https://example.com/callback?mode=one&other=two"
        )
        challenge = base64.urlsafe_b64encode(hashlib.sha256(b"a" * 43).digest()).rstrip(b"=").decode()
        parameters = {
            "client_id": application.client_id,
            "response_type": "code",
            "redirect_uri": application.redirect_uri,
            "scope": "read write",
            "state": 'state&next="quoted"+value',
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }

        def form_data(response, action):
            self.assertEqual(response.status_code, 200)
            form = BeautifulSoup(response.content, "html.parser").find("form", action=action)
            self.assertIsNotNone(form)
            self.assertEqual(form["method"], "post")
            return {field["name"]: field.get("value", "") for field in form.find_all("input", attrs={"name": True})}

        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.end_user)
        response = self.client.get(reverse("oauth2_provider:authorize"), parameters, secure=True)
        action = reverse("api-logout")
        fields = form_data(response, action)
        next_url = fields["next"]
        self.assertEqual(urlsplit(next_url).path, reverse("oauth2_provider:authorize"))
        returned = parse_qs(urlsplit(next_url).query)
        for key, value in parameters.items():
            self.assertEqual(returned[key], [value])
        self.assertNotIn("allow", returned)
        self.assertNotIn("csrfmiddlewaretoken", returned)
        self.assertRedirects(self.client.post(action, fields), next_url, fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.client.force_login(self.dev_user)
        consent = self.client.get(next_url, secure=True)
        consent_fields = form_data(consent, reverse("oauth2_provider:authorize"))
        self.assertEqual(consent_fields["code_challenge"], parameters["code_challenge"])
        self.assertEqual(consent_fields["state"], parameters["state"])

    def test_new_registration_requires_s256_on_authorization_get_and_post(self):
        client = ApiV2Client.objects.create(name="PKCE client", user=self.dev_user)
        self.assertTrue(client.require_pkce)
        self.client.force_login(self.end_user)
        for pkce_params in [
            {},  # Missing PKCE challenge and method.
            {"code_challenge": "a" * 43},  # Missing method defaults to plain.
            {"code_challenge": "a" * 43, "code_challenge_method": "plain"},  # S256 is required.
            {"code_challenge_method": "S256"},  # Missing challenge.
        ]:
            for method in [self.client.get, self.client.post]:
                with self.subTest(pkce_params=pkce_params, method=method.__name__):
                    response = method(
                        reverse("oauth2_provider:authorize"),
                        {
                            "client_id": client.client_id,
                            "response_type": "code",
                            "redirect_uri": client.redirect_uri,
                            "scope": "read",
                            "allow": "Authorize",
                            **pkce_params,
                        },
                        secure=True,
                    )
                    self.assertEqual(response.status_code, 302)
                    self.assertEqual(parse_qs(urlsplit(response.url).query)["error"], ["invalid_request"])
                    self.assertFalse(client.oauth_client.grant_set.exists())

    def test_new_registration_s256_exchange_and_refresh_without_client_secret(self):
        self.client.force_login(self.end_user)
        verifier = "a" * 43
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
        client = ApiV2Client.objects.create(name="PKCE client", user=self.dev_user)
        authorization = {
            "client_id": client.client_id,
            "response_type": "code",
            "redirect_uri": client.redirect_uri,
            "scope": "read",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        self.assertEqual(
            self.client.get(reverse("oauth2_provider:authorize"), authorization, secure=True).status_code, 200
        )
        response = self.client.post(
            reverse("oauth2_provider:authorize"), {**authorization, "allow": "Authorize"}, secure=True
        )
        self.assertEqual(response.status_code, 302)
        code = parse_qs(urlsplit(response.url).query)["code"][0]
        token_url = reverse("oauth2_provider:access_token")
        response = self.client.post(
            token_url,
            {
                "client_id": client.client_id,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": client.redirect_uri,
                "code_verifier": verifier,
            },
            secure=True,
        )
        self.assertEqual(response.status_code, 200)
        response = self.client.post(
            token_url,
            {
                "client_id": client.client_id,
                "grant_type": "refresh_token",
                "refresh_token": response.json()["refresh_token"],
            },
            secure=True,
        )
        self.assertEqual(response.status_code, 200)

    @staticmethod
    def get_params_from_url(url):
        params_part = url.split("?")[1]
        return {item.split("=")[0]: item.split("=")[1] for item in params_part.split("&")}

    @staticmethod
    def fragment_params_from_url(url):
        params_part = url.split("#")[1]
        return {item.split("=")[0]: item.split("=")[1] for item in params_part.split("&")}

    def check_dict_has_fields(self, dictionary, fields):
        for field in fields:
            self.assertIn(field, dictionary)

    def check_access_token_response_fields(self, resp):
        self.check_dict_has_fields(resp.json(), ["expires_in", "scope", "refresh_token", "access_token", "token_type"])

    def check_redirect_uri_access_token_frag_params(self, params):
        self.check_dict_has_fields(params, ["expires_in", "scope", "access_token", "token_type"])

    def test_oauth2_password_grant_flow(self):
        # Return 'unauthorized_client' when trying password grant with a client with 'allow_oauth_password_grant' set
        # to false
        client = ApiV2Client.objects.get(name="AuthorizationCodeClient")
        resp = self.client.post(
            reverse("oauth2_provider:access_token"),
            {
                "client_id": client.client_id,
                "grant_type": "password",
                "username": self.end_user.username,
                "password": self.end_user_password,
            },
            secure=True,
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"], "unauthorized_client")

        # Return 200 OK when trying password grant with a client with 'allow_oauth_password_grant' set to True
        client.allow_oauth_password_grant = True
        client.save()
        resp = self.client.post(
            reverse("oauth2_provider:access_token"),
            {
                "client_id": client.client_id,
                "grant_type": "password",
                "username": self.end_user.username,
                "password": self.end_user_password,
            },
            secure=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.check_access_token_response_fields(resp)

        # Return 'invalid_client' when missing client_id
        resp = self.client.post(
            reverse("oauth2_provider:access_token"),
            {
                #'client_id': client.client_id,
                "grant_type": "password",
                "username": self.end_user.username,
                "password": self.end_user_password,
            },
            secure=True,
        )
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json()["error"], "invalid_client")

        # Return 'invalid_client' when client_id does not exist in db
        resp = self.client.post(
            reverse("oauth2_provider:access_token"),
            {
                "client_id": "thi5i5aninv3nt3dcli3ntid",
                "grant_type": "password",
                "username": self.end_user.username,
                "password": self.end_user_password,
            },
            secure=True,
        )
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json()["error"], "invalid_client")

        # Return 'unsupported_grant_type' when grant type does not exist
        resp = self.client.post(
            reverse("oauth2_provider:access_token"),
            {
                "client_id": client.client_id,
                "grant_type": "invented_grant",
                "username": self.end_user.username,
                "password": self.end_user_password,
            },
            secure=True,
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"], "unsupported_grant_type")

        # Return 'invalid_request' when no username is provided
        resp = self.client.post(
            reverse("oauth2_provider:access_token"),
            {
                "client_id": client.client_id,
                "grant_type": "password",
                #'username': self.end_user.username,
                "password": self.end_user_password,
            },
            secure=True,
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"], "invalid_request")

        # Return 'invalid_request' when no password is provided
        resp = self.client.post(
            reverse("oauth2_provider:access_token"),
            {
                "client_id": client.client_id,
                "grant_type": "password",
                "username": self.end_user.username,
                #'password': self.end_user_password,
            },
            secure=True,
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"], "invalid_request")

    def test_oauth2_authorization_code_grant_flow(self):
        # Redirect to login page when visiting authorize page with an AnonymousUser
        client = ApiV2Client.objects.get(name="AuthorizationCodeClient")
        resp = self.client.get(
            reverse("oauth2_provider:authorize"),
            {
                "client_id": client.client_id,
                "response_type": "code",
            },
            secure=True,
            follow=True,
        )
        response_path = resp.request["PATH_INFO"]
        self.assertEqual(resp.status_code, 200)
        self.assertIn("/login", response_path)

        # Redirect includes 'error' param when using non-existing response type
        self.client.force_login(self.end_user)
        resp = self.client.get(
            reverse("oauth2_provider:authorize"),
            {
                "client_id": client.client_id,
                "response_type": "non_existing_response_type",
            },
            secure=True,
        )
        self.assertEqual(resp.status_code, 302)
        resp = self.client.get(resp.request["PATH_INFO"] + "?" + resp.request["QUERY_STRING"], secure=True)
        self.assertTrue(resp.url.startswith(client.get_default_redirect_uri()))
        resp_params = self.get_params_from_url(resp.url)
        self.check_dict_has_fields(resp_params, ["error"])
        self.assertEqual(resp_params["error"], "unsupported_response_type")

        # Redirect includes 'error' param when using non-supported response type
        resp = self.client.get(
            reverse("oauth2_provider:authorize"),
            {
                "client_id": client.client_id,
                "response_type": "token",
            },
            secure=True,
        )
        self.assertEqual(resp.status_code, 302)
        resp = self.client.get(resp.request["PATH_INFO"] + "?" + resp.request["QUERY_STRING"], secure=True)
        self.assertEqual(resp.url.startswith(client.get_default_redirect_uri()), True)
        resp_params = self.get_params_from_url(resp.url)
        self.check_dict_has_fields(resp_params, ["error"])
        self.assertEqual(resp_params["error"], "unauthorized_client")

        # Authorization page is displayed with errors with non-existing client_id
        resp = self.client.get(
            reverse("oauth2_provider:authorize"),
            {
                "client_id": "thi5i5aninv3nt3dcli3ntid",
                "response_type": "code",
            },
            secure=True,
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Invalid client_id parameter value", str(resp.content))

        #  Authorization page is displayed correctly when correct response_type and client_id
        resp = self.client.get(
            reverse("oauth2_provider:authorize"),
            {
                "client_id": client.client_id,
                "response_type": "code",
            },
            secure=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn('name="allow" value="Authorize', str(resp.content))

        # Redirect includes 'code' and 'state' params
        resp = self.client.post(
            reverse("oauth2_provider:authorize"),
            {
                "client_id": client.client_id,
                "response_type": "code",
                "redirect_uri": client.get_default_redirect_uri(),
                "scope": "read",
                "state": "an_optional_state",
                "allow": "Authorize",
            },
            secure=True,
        )
        self.assertTrue(resp.url.startswith(client.get_default_redirect_uri()))
        resp_params = self.get_params_from_url(resp.url)
        self.assertEqual(resp_params["state"], "an_optional_state")  # Check state is returned and preserved
        self.check_dict_has_fields(resp_params, ["code"])  # Check code is there

        # Return 200 OK when requesting access token setting client_id and client_secret in body params
        code = resp_params["code"]
        resp = self.client.post(
            reverse("oauth2_provider:access_token"),
            {
                "client_id": client.client_id,
                "client_secret": client.client_secret,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": client.get_default_redirect_uri(),
            },
            secure=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.check_access_token_response_fields(resp)

        # Return bad request when trying to get access without client_secret
        resp = self.client.post(
            reverse("oauth2_provider:access_token"),
            {
                "client_id": client.client_id,
                #'client_secret': client.client_secret,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": client.get_default_redirect_uri(),
            },
            secure=True,
        )

        self.assertEqual(resp.status_code, 400)

    def test_token_authentication_with_header(self):
        user = User.objects.create_user("testuser")
        c = ApiV2Client.objects.create(
            user=user, status="OK", redirect_uri="https://freesound.com", url="https://freesound.com", name="test"
        )
        headers = {
            "HTTP_AUTHORIZATION": f"Token {c.key}",
        }
        resp = self.client.get("/apiv2/", secure=True, **headers)
        self.assertEqual(resp.status_code, 200)

    def test_token_authentication_with_query_param(self):
        user = User.objects.create_user("testuser")
        c = ApiV2Client.objects.create(
            user=user, status="OK", redirect_uri="https://freesound.com", url="https://freesound.com", name="test"
        )
        resp = self.client.get(f"/apiv2/?token={c.key}", secure=True)
        self.assertEqual(resp.status_code, 200)

    def test_token_authentication_disabled_client(self):
        user = User.objects.create_user("testuser")
        c = ApiV2Client.objects.create(
            user=user, status="REV", redirect_uri="https://freesound.com", url="https://freesound.com", name="test"
        )
        resp = self.client.get(f"/apiv2/?token={c.key}", secure=True)
        self.assertEqual(resp.status_code, 401)


class PermissionRevocationTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("authorized_user", email="authorized@example.com")
        self.other_user = User.objects.create_user("other_user", email="other@example.com")
        self.application = ApiV2Client.objects.create(user=self.other_user, name="Application", require_pkce=False)
        self.access, self.refresh = self.create_tokens(self.user, self.application)
        self.api = Client()
        self.client.force_login(self.user)

    def create_tokens(self, user, application):
        access = AccessToken.objects.create(
            user=user,
            application=application.oauth_client,
            token=uuid4().hex,
            expires=timezone.now() + timedelta(hours=1),
            scope="read",
        )
        refresh = RefreshToken.objects.create(
            user=user, application=application.oauth_client, access_token=access, token=uuid4().hex
        )
        return access, refresh

    def revoke(self):
        response = self.client.get(reverse("revoke-permission", args=[self.application.client_id]))
        self.assertRedirects(response, reverse("access-tokens"), fetch_redirect_response=False)

    def refresh_token(self, token, application=None):
        return self.api.post(
            reverse("oauth2_provider:access_token"),
            {
                "grant_type": "refresh_token",
                "client_id": (application or self.application).client_id,
                "refresh_token": token,
            },
            secure=True,
        )

    def test_all_refresh_tokens_are_rejected_after_revocation(self):
        _, second_refresh = self.create_tokens(self.user, self.application)
        self.revoke()
        self.assertFalse(
            RefreshToken.objects.filter(user=self.user, application=self.application.oauth_client).exists()
        )
        response = self.refresh_token(self.refresh.token)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "invalid_grant")
        self.assertEqual(self.refresh_token(second_refresh.token).json()["error"], "invalid_grant")

    def test_access_token_is_rejected_after_revocation(self):
        self.revoke()
        response = self.api.get("/apiv2/me/", secure=True, HTTP_AUTHORIZATION=f"Bearer {self.access.token}")
        self.assertEqual(response.status_code, 401)

    def test_pending_authorization_code_is_rejected_after_revocation(self):
        grant = Grant.objects.create(
            user=self.user,
            application=self.application.oauth_client,
            code=uuid4().hex,
            expires=timezone.now() + timedelta(minutes=5),
            redirect_uri=self.application.redirect_uri,
            scope="read",
        )
        self.revoke()
        response = self.api.post(
            reverse("oauth2_provider:access_token"),
            {
                "grant_type": "authorization_code",
                "client_id": self.application.client_id,
                "code": grant.code,
                "redirect_uri": self.application.redirect_uri,
            },
            secure=True,
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "invalid_grant")

    def test_refresh_token_without_access_token_is_removed(self):
        self.access.delete()
        self.refresh.refresh_from_db()
        self.assertIsNone(self.refresh.access_token_id)
        self.revoke()
        self.assertFalse(RefreshToken.objects.filter(pk=self.refresh.pk).exists())
        self.assertEqual(self.refresh_token(self.refresh.token).json()["error"], "invalid_grant")

    @override_settings(OAUTH2_PROVIDER={"REFRESH_TOKEN_GRACE_PERIOD_SECONDS": 3600})
    def test_revocation_is_immediate_with_refresh_grace_period(self):
        self.revoke()
        response = self.refresh_token(self.refresh.token)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "invalid_grant")

    def test_other_users_authorization_remains_valid(self):
        access, refresh = self.create_tokens(self.other_user, self.application)
        self.revoke()
        self.assertEqual(
            self.api.get("/apiv2/me/", secure=True, HTTP_AUTHORIZATION=f"Bearer {access.token}").status_code, 200
        )
        self.assertEqual(self.refresh_token(refresh.token).status_code, 200)

    def test_users_other_application_remains_authorized(self):
        other_application = ApiV2Client.objects.create(
            user=self.other_user, name="Other application", require_pkce=False
        )
        access, refresh = self.create_tokens(self.user, other_application)
        self.revoke()
        self.assertEqual(
            self.api.get("/apiv2/me/", secure=True, HTTP_AUTHORIZATION=f"Bearer {access.token}").status_code, 200
        )
        self.assertEqual(self.refresh_token(refresh.token, other_application).status_code, 200)


class TestAPIExceptionHandlerIntegration(SimpleTestCase):
    def test_exception_handler_is_wired_into_drf(self):
        # End-to-end check that a real request that raises a LoggedAPIException is routed through
        # our configured EXCEPTION_HANDLER.
        with (
            mock.patch("apiv2.authentication.OAuth2Authentication.authenticate", side_effect=BadRequestException()),
            self.assertLogs("api_errors", level="INFO") as logs,
        ):
            response = self.client.get("/apiv2/")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"detail": "Bad request"})
        self.assertEqual(len(logs.records), 1)


class TestAPIExceptionHandler(SimpleTestCase):
    def assert_single_log(self, logs, status_code, summary_label, detail):
        # Every LoggedAPIException emits exactly one api_errors line in a specific format
        self.assertEqual(len(logs.records), 1)
        summary, data, info = logs.records[0].getMessage().split(" #!# ")
        self.assertEqual(summary, f"{status_code} {summary_label}")
        self.assertEqual(
            json.loads(data),
            {
                "summary_message": f"{status_code} {summary_label}",
                "long_message": detail,
                "status": status_code,
            },
        )
        self.assertIsNone(json.loads(info))

    def test_plain_4xx_logs_once_and_is_not_reported_to_sentry(self):
        with mock.patch("apiv2.handlers.sentry_sdk.capture_exception") as capture_exception:
            with self.assertLogs("api_errors", level="INFO") as logs:
                response = api_exception_handler(NotFoundException(), context={})

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"detail": "Not found"})
        self.assert_single_log(logs, 404, "Not found", "Not found")
        capture_exception.assert_not_called()

    def test_server_error_is_reported_to_sentry(self):
        with mock.patch("apiv2.handlers.sentry_sdk.capture_exception") as capture_exception:
            with self.assertLogs("api_errors", level="INFO") as logs:
                exception = ServerErrorException()
                response = api_exception_handler(exception, context={})

        self.assertEqual(response.status_code, 500)
        self.assert_single_log(logs, 500, "Server error", "Server error")
        capture_exception.assert_called_once_with(exception)

    def test_non_custom_exceptions_delegate_without_telemetry(self):
        cases = (
            # A DRF exception (APIException subclass) that isn't one of ours.
            (ValidationError({"field": ["Invalid"]}), 400, {"field": ["Invalid"]}),
            # Not a DRF exception - a Django exception that DRF adapts into a response.
            (Http404("Missing"), 404, {"detail": "Missing"}),
        )

        for exception, status_code, detail in cases:
            with self.subTest(exception=type(exception).__name__):
                with (
                    mock.patch("apiv2.handlers.sentry_sdk.capture_exception") as capture_exception,
                    mock.patch("apiv2.handlers.count_request_limit_event") as count_request_limit_event,
                    self.assertNoLogs("api_errors", level="INFO"),
                ):
                    response = api_exception_handler(exception, context={})

                self.assertEqual(response.status_code, status_code)
                self.assertEqual(response.data, detail)
                capture_exception.assert_not_called()
                count_request_limit_event.assert_not_called()


class TestThrottledException(SimpleTestCase):
    @staticmethod
    def _samples():
        return counter_samples(request_limit_events_total, "reason", "enforced", "user_type")

    def _make_request(self, user):
        request = RequestFactory().get("/apiv2/search/text/")
        request.user = user
        request.successful_authenticator = None
        return request

    def test_throttled_counts_event_for_anonymous_request(self):
        request = self._make_request(AnonymousUser())
        before = self._samples().get(("api_throttle", "true", "anonymous"), 0)

        with self.assertLogs("api_errors", level="INFO"):
            response = api_exception_handler(Throttled(request=request), context={})

        assert response.status_code == 429
        assert self._samples()[("api_throttle", "true", "anonymous")] == before + 1

    def test_throttled_counts_event_for_authenticated_request(self):
        request = self._make_request(User(username="throttled_user"))
        before = self._samples().get(("api_throttle", "true", "authenticated"), 0)

        with self.assertLogs("api_errors", level="INFO"):
            response = api_exception_handler(Throttled(request=request), context={})

        assert response.status_code == 429
        assert self._samples()[("api_throttle", "true", "authenticated")] == before + 1


class TestResponseFormatNegotiation(TestCase):
    """JSON and XML are the only formats the API renders; yaml and jsonp were removed."""

    def setUp(self):
        self.user = User.objects.create_user("format_user")
        self.client.force_login(self.user)

    def test_xml_via_format_parameter(self):
        response = self.client.get("/apiv2/?format=xml", secure=True)

        assert response.status_code == 200
        assert response["Content-Type"] == "application/xml; charset=utf-8"
        assert response.content.startswith(b'<?xml version="1.0" encoding="utf-8"?>')

    def test_xml_via_accept_header(self):
        response = self.client.get("/apiv2/", secure=True, HTTP_ACCEPT="application/xml")

        assert response.status_code == 200
        assert response["Content-Type"] == "application/xml; charset=utf-8"
        assert response.content.startswith(b'<?xml version="1.0" encoding="utf-8"?>')

    def test_api_index_sanitises_dict_keys_for_xml(self):
        # Section names like "Search resources" are not valid XML tag names, so api_index rewrites them
        response = self.client.get("/apiv2/?format=xml", secure=True)

        assert b"<_Search_resources>" in response.content
        assert b"<_01_Search>" in response.content

    def test_removed_formats_are_not_found(self):
        for format_name in ["yaml", "jsonp"]:
            with self.subTest(format=format_name):
                response = self.client.get(f"/apiv2/?format={format_name}", secure=True)

                assert response.status_code == 404
                assert response["Content-Type"] == "application/json"

    def test_unauthenticated_request_for_removed_format_is_not_a_server_error(self):
        # Regression guard for FREESOUND-WEB-2MT: the 401 raised by DRF carries an ErrorDetail, which
        # the yaml renderer could not serialise, turning every such request into a 500. Content
        # negotiation now rejects the format before authentication runs, so this must be a 404.
        self.client.logout()

        # Without the format parameter this endpoint is the 401 that used to trigger the 500
        assert self.client.get("/apiv2/me/", secure=True).status_code == 401

        response = self.client.get("/apiv2/me/?format=yaml", secure=True)

        assert response.status_code == 404
        assert response.json() == {"detail": "Not found."}


class TestVendoredXMLRenderer(SimpleTestCase):
    """The renderer is vendored from the unmaintained djangorestframework-xml, so pin its output."""

    def test_renders_nested_structures(self):
        data = {
            "count": 2,
            "next": None,
            "results": [
                {"id": 1, "name": "a & b < c > d", "ok": True},
                {"id": 2, "tags": [], "score": None},
            ],
            "nested": {"a": {"b": "deep"}},
            "detail": ErrorDetail("Not found.", code="not_found"),
        }

        assert XMLRenderer().render(data) == (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            "<root>"
            "<count>2</count>"
            "<next></next>"
            "<results>"
            "<list-item><id>1</id><name>a &amp; b &lt; c &gt; d</name><ok>True</ok></list-item>"
            "<list-item><id>2</id><tags></tags><score></score></list-item>"
            "</results>"
            "<nested><a><b>deep</b></a></nested>"
            "<detail>Not found.</detail>"
            "</root>"
        )

    def test_renders_empty_string_for_no_data(self):
        assert XMLRenderer().render(None) == ""


class TagLengthValidationTests(SimpleTestCase):
    def test_rejects_tag_longer_than_100_characters(self):
        with self.assertRaises(ValidationError) as cm:
            validate_tags(f"{'x' * 101} two three")
        self.assertEqual(
            cm.exception.detail,
            ["One of the tags is too long. Each tag can have at most 100 characters."],
        )

    def test_length_is_checked_after_cleaning_and_raw_value_is_returned(self):
        for value in (f"{'x' * 100},two,three", f"--{'x' * 98}---y-- two three"):
            with self.subTest(value=value):
                self.assertEqual(validate_tags(value), value)


class TestSearchEndpoints(TestCase):
    fixtures = ["licenses"]

    def setUp(self):
        user, _, sounds = create_user_and_sounds(processing_state="OK", moderation_state="OK")
        self.sound = sounds[0]
        self.client.force_login(user)

    @mock.patch("apiv2.apiv2_utils.get_search_engine")
    def test_search_get_serializes_requested_fields(self, get_search_engine):
        get_search_engine.return_value.search_sounds.return_value = SearchResults(
            docs=[{"id": self.sound.id, "score": 1.0}], num_found=1
        )

        response = self.client.get(reverse("apiv2-sound-search") + "?query=test&fields=id", secure=True)

        assert response.status_code == 200
        assert response.json()["results"] == [{"id": self.sound.id}]

    @mock.patch("apiv2.apiv2_utils.get_search_engine")
    def test_similar_sounds_get_serializes_requested_fields(self, get_search_engine):
        get_search_engine.return_value.search_sounds.return_value = SearchResults(
            docs=[{"id": self.sound.id, "score": 1.0}], num_found=1
        )

        response = self.client.get(reverse("apiv2-similarity-sound", args=[self.sound.id]) + "?fields=id", secure=True)

        assert response.status_code == 200
        assert response.json()["results"] == [{"id": self.sound.id}]

    @mock.patch("apiv2.apiv2_utils.get_search_engine")
    def test_search_html_shows_custom_documentation_above_results(self, get_search_engine):
        get_search_engine.return_value.search_sounds.return_value = SearchResults(docs=[], num_found=0)

        response = self.client.get(reverse("apiv2-sound-search") + "?query=test", secure=True, HTTP_ACCEPT="text/html")

        assert response.status_code == 200
        assert response["Content-Type"].startswith("text/html")
        html = response.content.decode()
        description = "Search sounds in Freesound based on their tags and other metadata."
        assert description in html
        assert "Some quick examples:" in html
        assert html.index(description) < html.index('class="response-info"')


class TestThrottlingOverrides(TestCase):
    fixtures = ["licenses"]

    def setUp(self):
        self.user = User.objects.create_user("developer", password="testpass")
        self.api_client = ApiV2Client.objects.create(user=self.user, name="test", throttling_level=1)
        self.headers = {"HTTP_AUTHORIZATION": f"Token {self.api_client.key}"}

    def add_override(self, level, days=1, created=None):
        created = created or timezone.now()
        return ApiV2ClientThrottlingOverride.objects.create(
            client=self.api_client, throttling_level=level, created=created, end=created + timedelta(days=days)
        )

    def reload_client(self):
        return ApiV2Client.objects.get(pk=self.api_client.pk)

    def test_effective_throttling_level(self):
        assert self.reload_client().get_effective_throttling_level() == 1

        override = self.add_override(3)
        assert self.reload_client().get_effective_throttling_level() == 3
        # The base level is not changed
        assert self.reload_client().throttling_level == 1

        # The most recent active override is the one used
        newer = self.add_override(2)
        assert self.reload_client().get_effective_throttling_level() == 2
        newer.delete()
        assert self.reload_client().get_effective_throttling_level() == 3
        override.delete()
        assert self.reload_client().get_effective_throttling_level() == 1
        assert self.reload_client().throttling_level_override is None

    def test_expired_override_is_ignored(self):
        self.add_override(3, days=2, created=timezone.now() - timedelta(days=3))
        client = self.reload_client()
        assert client.throttling_level_override is None
        assert client.get_effective_throttling_level() == 1

        # An override that ends after it was saved stops being used without any change in the DB
        self.add_override(3, days=1)
        with mock.patch("apiv2.models.timezone.now", return_value=timezone.now() + timedelta(days=2)):
            assert client.get_effective_throttling_level() == 1
        assert self.reload_client().get_effective_throttling_level() == 3

    def test_api_uses_override_without_extra_queries(self):
        url = reverse("apiv2-current-usage")
        with CaptureQueriesContext(connection) as queries_without_override:
            resp = self.client.get(url, secure=True, **self.headers)
        assert resp.json()["current"]["sustained"]["limit"] == "2000/day"

        self.add_override(3)
        with CaptureQueriesContext(connection) as queries_with_override:
            resp = self.client.get(url, secure=True, **self.headers)
        assert resp.json()["current"]["sustained"]["limit"] == "15000/day"
        assert len(queries_with_override) == len(queries_without_override)

    def test_api_throttles_with_override_level(self):
        url = reverse("apiv2-user-instance", kwargs={"username": self.user.username})
        assert self.client.get(url, secure=True, **self.headers).status_code == 200
        self.add_override(0)
        resp = self.client.get(url, secure=True, **self.headers)
        assert resp.status_code == 429
        assert "suspended" in resp.json()["detail"]

    def test_admin_add_override(self):
        admin_user = User.objects.create_superuser("admin", "admin@example.com", "adminpass")
        self.client.force_login(admin_user)
        change_url = reverse("admin:apiv2_apiv2client_change", args=[self.api_client.pk])
        action_url = reverse("admin:apiv2_apiv2client_actions", args=[self.api_client.pk, "add_throttling_override"])

        resp = self.client.get(change_url)
        assert resp.status_code == 200
        assert action_url in resp.content.decode()

        # Both the client's throttling level and the override form have a dropdown with the meaning of each level
        soup = BeautifulSoup(resp.content, "html.parser")
        options = {o["value"]: o.text for o in soup.find("select", {"name": "throttling_level"}).find_all("option")}
        assert options["1"] == "1 - 2000 basic/day, 500 post/download/day"
        assert options["0"].startswith("0 - suspended")
        assert options["99"] == "99 - no limits"
        assert soup.find("select", {"name": "throttling_level"}).find("option", selected=True)["value"] == "1"
        resp = self.client.get(action_url)
        assert resp.status_code == 200
        assert "3 - 15000 basic/day, 3000 post/download/day" in resp.content.decode()

        resp = self.client.post(action_url, {"throttling_level": 3, "num_days": 10, "reason": "Event"})
        self.assertRedirects(resp, change_url)
        override = ApiV2ClientThrottlingOverride.objects.get(client=self.api_client)
        assert override.throttling_level == 3
        assert override.created_by == admin_user
        assert override.reason == "Event"
        assert override.end - override.created == timedelta(days=10)
        assert self.reload_client().get_effective_throttling_level() == 3

        # The list has a column and a filter for the clients with an active override, and can be sorted by it
        other_client = ApiV2Client.objects.create(user=self.user, name="other")
        changelist_url = reverse("admin:apiv2_apiv2client_changelist")
        has_override_column = list(ApiV2ClientAdmin.list_display).index("get_has_throttling_override")
        # (today's usage is mocked because it is read with a Redis-only function, and tests do not use Redis)
        with mock.patch.object(ApiV2Client, "get_today_usage_per_client_id_from_cache", return_value={}):
            resp = self.client.get(changelist_url)
            assert resp.status_code == 200
            assert "field-get_has_throttling_override" in resp.content.decode()
            for value, expected in [("yes", [self.api_client]), ("no", [other_client])]:
                resp = self.client.get(changelist_url + f"?has_throttling_override={value}")
                assert list(resp.context["cl"].queryset) == expected
            for order, expected in [("", [other_client, self.api_client]), ("-", [self.api_client, other_client])]:
                resp = self.client.get(changelist_url + f"?o={order}{has_override_column + 1}")
                assert resp.status_code == 200
                assert list(resp.context["cl"].queryset) == expected

        # Invalid data shows the form again
        resp = self.client.post(action_url, {"throttling_level": 3, "num_days": 0})
        assert resp.status_code == 200
        assert ApiV2ClientThrottlingOverride.objects.count() == 1

        # Change page shows the override, and deleting it from there ends it
        resp = self.client.get(change_url)
        assert "Event" in resp.content.decode()
        soup = BeautifulSoup(resp.content, "html.parser")
        form = soup.find("form", id="apiv2client_form")
        data = {}
        for field in form.find_all(["input", "select", "textarea"]):
            name = field.get("name")
            if not name or field.get("type") in ("submit", "checkbox"):
                continue
            if field.name == "select":
                selected = field.find("option", selected=True)
                data[name] = selected["value"] if selected else ""
            elif field.name == "textarea":
                data[name] = field.text
            else:
                data[name] = field.get("value", "")
        for field in form.find_all("input", type="checkbox", checked=True):
            data[field["name"]] = "on"
        data["throttling_overrides-0-DELETE"] = "on"
        resp = self.client.post(change_url, data)
        assert resp.status_code == 302, resp.content.decode()[:3000]
        assert not ApiV2ClientThrottlingOverride.objects.exists()
        assert self.reload_client().get_effective_throttling_level() == 1
