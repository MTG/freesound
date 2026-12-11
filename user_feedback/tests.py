import re
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import AnonymousUser, User
from django.template import Context, Template
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from sounds.models import Download, SoundAnalysis
from user_feedback.experiments.base import Experiment
from user_feedback.experiments.category_filter_feedback import CategoryFilterFeedback
from user_feedback.experiments.category_validation import CategoryValidation
from user_feedback.models import FeedbackExperiment, FeedbackOptOut, FeedbackShown, UserFeedback
from utils.search.search_query_processor import SearchQueryProcessor
from utils.test_helpers import create_user_and_sounds


class _ToyExperiment(Experiment):
    """Test-only experiment: exercises the generic base seam in isolation, with no
    dependency on real models/context. Proves the machinery is reusable. Not shipped."""

    experiment_id = "toy"


def set_sample_rate(experiment_id, sample_rate):
    # Set how often an experiment is shown. Its configuration is created if it does not exist.
    FeedbackExperiment.objects.update_or_create(experiment_id=experiment_id, defaults={"sample_rate": sample_rate})


class _FakeSound:
    """Duck-typed stand-in: is_context_eligible only reads .category_names, so a real Sound is not needed here."""

    def __init__(self, category_names):
        self.category_names = category_names


class ExperimentBaseTest(TestCase):
    def setUp(self):
        set_sample_rate("toy", 1.0)
        self.factory = RequestFactory()
        self.user = User.objects.create_user("alice", email="alice@freesound.org", password="testpass")

    def _request(self, user):
        request = self.factory.get("/")
        request.user = user
        return request

    def test_anonymous_never_shown(self):
        self.assertFalse(_ToyExperiment().should_show(self._request(AnonymousUser())))

    def test_rate_zero_never_sampled(self):
        set_sample_rate("toy", 0.0)
        self.assertFalse(_ToyExperiment().is_sampled_in(self._request(self.user)))

    def test_rate_one_always_sampled(self):
        self.assertTrue(_ToyExperiment().is_sampled_in(self._request(self.user)))

    def test_sampling_is_deterministic(self):
        set_sample_rate("toy", 0.5)
        experiment = _ToyExperiment()
        request = self._request(self.user)
        # Same user -> same verdict every time (no re-rolling per page load).
        self.assertEqual(experiment.is_sampled_in(request), experiment.is_sampled_in(request))

    def test_throttled_after_answering(self):
        experiment = _ToyExperiment()
        request = self._request(self.user)
        self.assertTrue(experiment.should_show(request))  # shown before answering
        experiment.save_response(self.user, {"answer": "yes"})  # yes/no only
        self.assertFalse(experiment.should_show(request))  # not shown again after

    def test_opt_out_hides_it(self):
        experiment = _ToyExperiment()
        request = self._request(self.user)
        self.assertTrue(experiment.should_show(request))  # shown before
        experiment.opt_out(self.user)  # "don't ask again"
        self.assertTrue(experiment.has_opted_out(self.user))
        self.assertFalse(experiment.should_show(request))  # hidden, permanently

    def test_category_validation_needs_a_category(self):
        experiment = CategoryValidation()
        request = self._request(self.user)
        self.assertFalse(experiment.is_context_eligible(request, sound=None))
        self.assertFalse(experiment.is_context_eligible(request, sound=_FakeSound([None, None])))
        self.assertTrue(experiment.is_context_eligible(request, sound=_FakeSound(["Music", "Solo percussion"])))


class SubmitViewTest(TestCase):
    """The generic submit view, driven through its real URL with the
    test client -- i.e. exactly what the box hits in the browser."""

    fixtures = ["licenses"]

    def setUp(self):
        self.user, _, sounds = create_user_and_sounds(bst_category="fx-o")
        self.sound = sounds[0]
        self.client.force_login(self.user)
        self.submit_url = reverse("user-feedback-submit")

    def _rows(self):
        return UserFeedback.objects.filter(experiment_id="category_validation")

    def _submit(self, ajax=False, **data):
        data.setdefault("experiment_id", "category_validation")
        data.setdefault("sound_id", self.sound.id)
        return self.client.post(self.submit_url + ("?ajax=1" if ajax else ""), data)

    # -- submit: saved answers --
    def test_yes_saves_row_and_redirects(self):
        response = self._submit(answer="yes")
        self.assertEqual(response.status_code, 302)
        row = self._rows().get()
        self.assertEqual(row.user, self.user)
        # cleaned_data of the whole form is stored; the two extras are empty for "yes".
        self.assertEqual(
            row.data,
            {
                "answer": "yes",
                "sound_id": self.sound.id,
                "selected_category": "",
                "text": "",
                "played_sounds": [],
                "seconds_in_page": None,
                "referrer": "",
                "sound_category": "fx-o",
                "sound_category_source": "u",
            },
        )

    def test_plays_and_time_are_saved(self):
        self._submit(answer="yes", played_sounds=f"{self.sound.id}:9.1:2:20.5", seconds_in_page="31.4")
        data = self._rows().get().data
        self.assertEqual(data["played_sounds"], [[self.sound.id, 9.1, 2, 20.5]])
        self.assertEqual(data["seconds_in_page"], 31.4)

    def test_referrer_is_saved(self):
        self._submit(answer="yes", referrer="https://freesound.org/search/?q=rain")
        self.assertEqual(self._rows().get().data["referrer"], "https://freesound.org/search/?q=rain")

    def test_yes_ajax_returns_json(self):
        response = self._submit(ajax=True, answer="yes")
        self.assertEqual(response.status_code, 200)
        self.assertIn("application/json", response["content-type"])
        self.assertEqual(self._rows().count(), 1)

    def test_yes_drops_a_leftover_category(self):
        # Picking a category under "no" and then switching to "yes" still posts it.
        self._submit(ajax=True, answer="yes", selected_category="ss-n")
        self.assertEqual(self._rows().get().data["selected_category"], "")

    def test_yes_drops_a_leftover_top_level_category(self):
        # Top level only ("ss") is not a valid choice, but a "yes" must still save.
        response = self._submit(ajax=True, answer="yes", selected_category="ss")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._rows().get().data["selected_category"], "")

    def test_no_with_category_saves(self):
        response = self._submit(ajax=True, answer="no", selected_category="ss-n", text="wrong one")
        self.assertIn("application/json", response["content-type"])
        row = self._rows().get()
        self.assertEqual(row.data["answer"], "no")
        self.assertEqual(row.data["selected_category"], "ss-n")
        self.assertEqual(row.data["text"], "wrong one")

    # -- submit: client ip --
    @override_settings(DEBUG=False)
    def test_submit_stores_country_of_forwarded_ip(self):
        with mock.patch("user_feedback.views.get_country_iso_code", return_value="ES") as lookup:
            self.client.post(
                self.submit_url,
                {"experiment_id": "category_validation", "sound_id": self.sound.id, "answer": "yes"},
                HTTP_X_FORWARDED_FOR="5.6.7.8",
            )
        lookup.assert_called_once_with("5.6.7.8")
        self.assertEqual(self._rows().get().country_iso_code, "ES")

    @override_settings(DEBUG=False)
    def test_submit_without_proxy_header_stores_no_country(self):
        self.client.post(
            self.submit_url,
            {"experiment_id": "category_validation", "sound_id": self.sound.id, "answer": "yes"},
        )
        self.assertEqual(self._rows().get().country_iso_code, "")

    def test_ip_is_not_stored(self):
        self.assertNotIn("ip", [field.name for field in UserFeedback._meta.get_fields()])

    # -- submit: rejected, nothing saved --
    def test_no_without_category_is_rejected(self):
        response = self._submit(ajax=True, answer="no")
        # Rejected ajax submit returns a 400, so the caller can't mistake it for a save.
        self.assertEqual(response.status_code, 400)
        self.assertIn("application/json", response["content-type"])
        self.assertEqual(
            response.json()["errors"]["selected_category"][0]["message"], "Please choose a category and subcategory."
        )
        self.assertEqual(self._rows().count(), 0)

    def test_no_with_only_top_level_category_is_rejected(self):
        # Top-level only ("ss") is not a subcategory choice; it gets the same readable message.
        response = self._submit(ajax=True, answer="no", selected_category="ss")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["errors"]["selected_category"][0]["message"], "Please choose a category and subcategory."
        )
        self.assertEqual(self._rows().count(), 0)

    def test_tampered_sound_id_is_rejected(self):
        response = self._submit(ajax=True, answer="yes", sound_id=999999999)
        self.assertEqual(response.status_code, 400)
        self.assertIn("sound_id", response.json()["errors"])
        self.assertEqual(self._rows().count(), 0)

    def test_unknown_experiment_returns_404(self):
        self.assertEqual(self._submit(experiment_id="does-not-exist", answer="yes").status_code, 404)

    # -- submit: method / auth guards --
    def test_get_not_allowed(self):
        self.assertEqual(self.client.get(self.submit_url).status_code, 405)

    def test_anonymous_redirected_to_login(self):
        self.client.logout()
        response = self._submit(answer="yes")
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response["Location"])
        self.assertEqual(self._rows().count(), 0)

    # -- opt-out view --
    def _opt_out(self, **data):
        data.setdefault("experiment_id", "category_validation")
        return self.client.post(reverse("user-feedback-opt-out"), data)

    def test_opt_out_records_row_and_redirects(self):
        response = self._opt_out()
        self.assertEqual(response.status_code, 302)
        self.assertTrue(FeedbackOptOut.objects.filter(user=self.user, experiment_id="category_validation").exists())

    def test_opt_out_is_idempotent(self):
        self._opt_out()
        self._opt_out()  # clicking twice must not create two rows
        self.assertEqual(FeedbackOptOut.objects.filter(user=self.user, experiment_id="category_validation").count(), 1)

    def test_opt_out_unknown_experiment_404(self):
        self.assertEqual(self._opt_out(experiment_id="nope").status_code, 404)

    def test_opt_out_get_not_allowed(self):
        self.assertEqual(self.client.get(reverse("user-feedback-opt-out")).status_code, 405)


class PerSoundThrottleTest(TestCase):
    """Answering about one sound must not stop the box appearing on other sounds:
    category_validation throttles per sound, not once per user like the base class."""

    fixtures = ["licenses"]

    def setUp(self):
        set_sample_rate("category_validation", 1.0)
        self.user, _, self.sounds = create_user_and_sounds(num_sounds=2, bst_category="fx-o")
        self.experiment = CategoryValidation()

    def _request(self):
        request = RequestFactory().get("/")
        request.user = self.user
        return request

    def test_answering_one_sound_does_not_throttle_another(self):
        first, second = self.sounds
        request = self._request()
        self.assertTrue(self.experiment.should_show(request, sound=first))
        self.assertTrue(self.experiment.should_show(request, sound=second))

        self.experiment.save_response(self.user, {"answer": "yes", "sound_id": first.id})

        self.assertFalse(self.experiment.should_show(request, sound=first))  # answered -> hidden
        self.assertTrue(self.experiment.should_show(request, sound=second))  # untouched -> still shown

    def test_opt_out_hides_every_sound(self):
        first, second = self.sounds
        request = self._request()
        self.assertTrue(self.experiment.should_show(request, sound=first))
        self.experiment.opt_out(self.user)  # "don't ask again" -> hides all sounds
        self.assertFalse(self.experiment.should_show(request, sound=first))
        self.assertFalse(self.experiment.should_show(request, sound=second))


class PerUserSoundSamplingTest(TestCase):
    """category_validation samples per (user, sound): every user can be asked and the
    rate gates each sound they open, rather than a fixed cohort of users."""

    fixtures = ["licenses"]

    def setUp(self):
        set_sample_rate("category_validation", 0.5)
        self.user, _, self.sounds = create_user_and_sounds(num_sounds=2, bst_category="fx-o")
        self.experiment = CategoryValidation()

    def _request(self):
        request = RequestFactory().get("/")
        request.user = self.user
        return request

    def test_key_depends_on_both_user_and_sound(self):
        request = self._request()
        first, second = self.sounds
        key_first = self.experiment.sampling_key(request, sound=first)
        self.assertIn(str(self.user.id), key_first)
        self.assertIn(str(first.id), key_first)
        # same user, different sound -> different key (so the rate is rolled per sound)
        self.assertNotEqual(key_first, self.experiment.sampling_key(request, sound=second))

    def test_verdict_is_stable_for_same_user_and_sound(self):
        request = self._request()
        sound = self.sounds[0]
        # deterministic: same (user, sound) lands the same way on every page load
        self.assertEqual(
            self.experiment.is_sampled_in(request, sound=sound),
            self.experiment.is_sampled_in(request, sound=sound),
        )


class RenderInlineHtmlTest(TestCase):
    """render_inline_html: the experiment renders its own box, so the host page just
    outputs the string (empty when it should not show) and stays experiment-agnostic."""

    fixtures = ["licenses"]

    def setUp(self):
        self.user, _, sounds = create_user_and_sounds(bst_category="fx-o")
        self.sound = sounds[0]
        self.experiment = CategoryValidation()

    def _request(self):
        request = RequestFactory().get("/")
        request.user = self.user
        return request

    def test_renders_box_when_shown(self):
        set_sample_rate("category_validation", 1.0)
        html = self.experiment.render_inline_html(self._request(), sound=self.sound)
        self.assertIn("data-experiment-box", html)
        self.assertIn('name="selected_category"', html)  # the correction form is built in
        # Check the category links to its description in the taxonomy page
        self.assertIn(reverse("bst-info-page") + "#fx-o", html)
        # Check the info modal has the name of the study, which is in the model
        self.assertIn("Validating Sound Categorization in Freesound", html)

    def test_sound_page_shows_box(self):
        # Check the sound page shows the box, with the tag of its template
        set_sample_rate("category_validation", 1.0)
        self.sound.change_processing_state("OK")
        self.sound.change_moderation_state("OK")
        self.client.force_login(self.user)
        response = self.client.get(reverse("sound", args=[self.user.username, self.sound.id]))
        self.assertContains(response, 'data-experiment-id="category_validation"')
        # Check it is not shown when the experiment is off
        set_sample_rate("category_validation", 0.0)
        response = self.client.get(reverse("sound", args=[self.user.username, self.sound.id]))
        self.assertNotContains(response, 'data-experiment-id="category_validation"')

    def test_renders_box_for_automatic_category(self):
        # Check a sound without a category from the user is asked about its automatic category
        set_sample_rate("category_validation", 1.0)
        self.sound.bst_category = None
        self.sound.save()
        SoundAnalysis.objects.create(
            sound=self.sound,
            analyzer=settings.CONSOLIDATED_ANALYZER_NAME,
            analysis_status="OK",
            analysis_data={"category": "Music", "subcategory": "Solo percussion"},
        )
        html = self.experiment.render_inline_html(self._request(), sound=self.sound)
        self.assertIn("Music > Solo percussion", html)
        self.assertIn(reverse("bst-info-page") + "#m-sp", html)
        # Check the answer saves the automatic category that was asked about
        row = self.experiment.save_response(self.user, {"answer": "yes", "sound_id": self.sound.id})
        self.assertEqual(row.data["sound_category"], "m-sp")
        self.assertEqual(row.data["sound_category_source"], "a")

    def test_empty_string_when_not_shown(self):
        set_sample_rate("category_validation", 0.0)
        self.assertEqual(self.experiment.render_inline_html(self._request(), sound=self.sound), "")

    def test_tag_of_unknown_experiment_renders_nothing(self):
        # Check a template that places an experiment that is not in the settings still renders
        template = Template('{% load feedback_experiments %}{% feedback_experiment "does-not-exist" sound=sound %}')
        self.assertEqual(template.render(Context({"request": self._request(), "sound": self.sound})), "")


class CategoryFilterFeedbackTest(TestCase):
    """Tests for the category filter experiment of the search page."""

    fixtures = ["licenses"]
    # Info about the search that is sent with every answer
    SEARCH = {
        "category": "Music",
        "query": "piano",
        "search_filter": 'category:"Music"',
        "sort": "Automatic by relevance",
        "page": 1,
        "search_url": "/search/?q=piano&f=category%3A%22Music%22",
        "search_id": "miao123",
    }

    def setUp(self):
        set_sample_rate("category_filter_feedback", 1.0)
        # One page of search results
        self.user, _, self.sounds = create_user_and_sounds(num_sounds=settings.SOUNDS_PER_PAGE)
        self.client.force_login(self.user)
        self.experiment = CategoryFilterFeedback()

    def _render(self, user=None, **params):
        # Render the experiment with the tag of the search page, for a search that shows the sounds.
        # By default the search is "piano" filtered by the Music category
        request = RequestFactory().get(reverse("sounds-search"), {"q": "piano", "f": 'category:"Music"', **params})
        request.user = user or self.user
        template = Template(
            '{% load feedback_experiments %}{% feedback_experiment "category_filter_feedback" docs=docs sqp=sqp %}'
        )
        docs = [{"id": sound.id, "sound": sound} for sound in self.sounds]
        return template.render(Context({"request": request, "docs": docs, "sqp": SearchQueryProcessor(request)}))

    @staticmethod
    def _question_sound_ids(html):
        # Sounds that get the yes/no question, in order
        return [int(sound_id) for sound_id in re.findall(r'data-experiment-place-after="(\d+)"', html)]

    def _submit(self, **data):
        data = {
            "experiment_id": "category_filter_feedback",
            "list_sound_ids": ",".join(str(sound.id) for sound in self.sounds),
            **self.SEARCH,
            **data,
        }
        return self.client.post(reverse("user-feedback-submit") + "?ajax=1", data)

    def _rows(self):
        return UserFeedback.objects.filter(experiment_id="category_filter_feedback")

    def test_overall_answer_saves(self):
        # Check rating, comment and search info are saved
        response = self._submit(kind="overall", rating="4", text="handy")
        self.assertEqual(response.status_code, 200)
        data = self._rows().get().data
        self.assertEqual(data["kind"], "overall")
        self.assertEqual(data["rating"], 4)
        self.assertEqual(data["text"], "handy")
        self.assertEqual(data["category"], "Music")
        self.assertEqual(data["search_url"], self.SEARCH["search_url"])
        self.assertEqual(data["list_sound_ids"], [sound.id for sound in self.sounds])
        # Check sound question fields are not saved
        self.assertNotIn("answer", data)

    def test_result_answer_saves(self):
        # Check yes/no, sound, position and plays are saved
        sound = self.sounds[2]
        response = self._submit(
            kind="sound",
            answer="no",
            sound_id=sound.id,
            position=3,
            played_sounds=f"{sound.id}:12:3:20.5",
            seconds_in_page="30",
            referrer="https://freesound.org/search/?q=piano",
        )
        self.assertEqual(response.status_code, 200)
        data = self._rows().get().data
        self.assertEqual(data["kind"], "sound")
        self.assertEqual(data["answer"], "no")
        self.assertEqual(data["sound_id"], sound.id)
        self.assertEqual(data["position"], 3)
        self.assertEqual(data["played_sounds"], [[sound.id, 12, 3, 20.5]])
        self.assertEqual(data["seconds_in_page"], 30)
        self.assertEqual(data["referrer"], "https://freesound.org/search/?q=piano")
        # Check "overall" fields are not saved
        self.assertNotIn("rating", data)

    def test_wrong_played_sounds_do_not_lose_the_answer(self):
        # Check the answer is saved, with the played sounds as not known
        response = self._submit(kind="overall", rating="4", played_sounds="9:2")
        self.assertEqual(response.status_code, 200)
        data = self._rows().get().data
        self.assertEqual(data["rating"], 4)
        self.assertIsNone(data["played_sounds"])

    def test_incomplete_answers_are_rejected(self):
        # Try overall answer without rating
        self.assertIn("rating", self._submit(kind="overall").json()["errors"])
        # Try result answer without yes/no
        self.assertIn("answer", self._submit(kind="sound", sound_id=self.sounds[0].id, position=1).json()["errors"])
        # Try result answer for unknown sound
        errors = self._submit(kind="sound", answer="yes", sound_id=999999999, position=1).json()["errors"]
        self.assertIn("sound_id", errors)
        # Check nothing was saved
        self.assertEqual(self._rows().count(), 0)

    def test_results_get_the_question(self):
        html = self._render()
        # Check all the results of the page get the question, placed after them in the results
        self.assertEqual(self._question_sound_ids(html), [sound.id for sound in self.sounds])
        self.assertIn('data-experiment-place-in="[data-score]"', html)
        self.assertIn('data-experiment-list="Music::piano"', html)
        self.assertIn("Is this the kind of sound you were looking for?", html)
        # Check the question has the sound and its position
        self.assertIn(f'name="sound_id" value="{self.sounds[0].id}"', html)
        self.assertIn('name="position" value="1"', html)
        # Check the search info is sent with the answers
        self.assertIn('name="category" value="Music"', html)
        self.assertIn('name="query" value="piano"', html)
        # Check the overall question is in the toast, and its buttons set the rating
        self.assertIn("data-experiment-toast", html)
        self.assertIn('data-experiment-answer-name="rating"', html)
        self.assertIn("How useful was it for the query", html)
        # Check the results of another page get the question too
        html = self._render(page=2)
        self.assertEqual(len(self._question_sound_ids(html)), len(self.sounds))
        self.assertIn('name="page" value="2"', html)

    def test_no_question_when_it_should_not_show(self):
        # Search without category filter
        self.assertEqual(self._render(f=""), "")
        # Anonymous user
        self.assertEqual(self._render(user=AnonymousUser()), "")
        # User opted out
        self.experiment.opt_out(self.user)
        self.assertEqual(self._render(), "")

    def test_answered_result_is_not_asked_again(self):
        answered = self.sounds[2].id
        self._submit(kind="sound", answer="yes", sound_id=answered, position=3)
        # Check the answered result has no question, but the others do
        sound_ids = self._question_sound_ids(self._render())
        self.assertNotIn(answered, sound_ids)
        self.assertEqual(len(sound_ids), len(self.sounds) - 1)
        # Check it is asked again for a different query
        self.assertIn(answered, self._question_sound_ids(self._render(q="guitar")))

    def test_rated_search_is_not_asked_again(self):
        # Check the toast is shown, with the info modal and the opt-out
        html = self._render()
        self.assertIn("data-experiment-toast", html)
        self.assertIn('How useful was it for the query "piano" to filter by the', html)
        self.assertIn("Music</a> category?", html)
        self.assertIn("data-experiment-optout", html)
        self.assertIn("Evaluating Category Filters in Freesound Search", html)
        # Check the toast is not shown again after rating this search, but the sound questions are
        self._submit(kind="overall", rating="4")
        html = self._render()
        self.assertNotIn("data-experiment-toast", html)
        self.assertEqual(len(self._question_sound_ids(html)), len(self.sounds))
        # Check the toast is shown again for another search in the same category
        self.assertIn("data-experiment-toast", self._render(q="guitar"))

    def test_sampling_is_per_search(self):
        def key(**params):
            request = RequestFactory().get(reverse("sounds-search"), {"q": "piano", "f": 'category:"Music"', **params})
            request.user = self.user
            return self.experiment.sampling_key(request, sqp=SearchQueryProcessor(request))

        # Check the pages of a search have the same key
        self.assertEqual(key(), key(page=2))
        # Check another query or another category has a different key
        self.assertNotEqual(key(), key(q="guitar"))
        self.assertNotEqual(key(), key(f='category:"Speech"'))

    def test_subcategory_is_asked_separately(self):
        subcategory_filter = 'category:"Music" subcategory:"Solo percussion"'
        # Check the toast names the subcategory when it is selected
        html = self._render(f=subcategory_filter)
        self.assertIn("Music > Solo percussion</a> category?", html)
        # Check it links to the subcategory in the taxonomy page
        self.assertIn(reverse("bst-info-page") + "#m-sp", html)
        # Rate the category and answer one result, without subcategory
        self._submit(kind="overall", rating="4")
        self._submit(kind="sound", answer="yes", sound_id=self.sounds[0].id, position=1)
        # Check the toast and all the results are still asked with the subcategory
        html = self._render(f=subcategory_filter)
        self.assertIn("data-experiment-toast", html)
        self.assertEqual(len(self._question_sound_ids(html)), len(self.sounds))

    def test_before_category_is_saved(self):
        def saved(value):
            self._submit(kind="overall", rating="4", before_category=value)
            return self._rows().first().data["before_category"]

        # Check seconds, plays, and pages before the category are saved, and empty or wrong is not known
        self.assertEqual(saved("95.1:3:2"), {"seconds": 95.1, "plays": 3, "pages": 2})
        self.assertIsNone(saved(""))
        self.assertIsNone(saved("95:3"))
        self.assertIsNone(saved("95:-1:2"))

    def _send_page_events(self, hide_show_seconds="20,35,60", **data):
        data = {
            "experiment_id": "category_filter_feedback",
            "page_view_id": self.SEARCH["search_id"],
            "hide_show_seconds": hide_show_seconds,
            "played_sounds": f"{self.sounds[0].id}:5:1:3",
            "seconds_in_page": 60,
            **data,
        }
        return self.client.post(reverse("user-feedback-page-events"), data)

    def _page_rows(self):
        return self._rows().filter(data__kind="page")

    def test_page_events_are_saved_after_an_answer(self):
        # Check nothing is saved for a page without answers
        self._send_page_events()
        self.assertEqual(self._rows().count(), 0)
        # Check they are saved after an answer, and the last ones sent replace the others
        self._submit(kind="sound", answer="yes", sound_id=self.sounds[0].id, position=1)
        self._send_page_events()
        self._send_page_events(hide_show_seconds="20.4,35,60,90,120.7")
        self.assertEqual(self._page_rows().get().data["hide_show_seconds"], [20.4, 35, 60, 90, 120.7])
        # Check a copy of the page loaded again keeps the data of the first load
        self._send_page_events(hide_show_seconds="5", seconds_in_page=5)
        self.assertEqual(
            self._page_rows().get().data["earlier_loads"][0]["hide_show_seconds"], [20.4, 35, 60, 90, 120.7]
        )
        # Check they are not saved for another page
        self._send_page_events(page_view_id="otherpage")
        self.assertEqual(self._page_rows().count(), 1)

    def test_wrong_page_events_are_not_saved(self):
        self._submit(kind="sound", answer="yes", sound_id=self.sounds[0].id, position=1)
        for wrong in ["20,hide", "-3", "20,10", "nan"]:
            self.assertEqual(self._send_page_events(hide_show_seconds=wrong).status_code, 400)
        self.assertEqual(self._page_rows().count(), 0)


class ShownViewTest(TestCase):
    def test_shown_question_is_saved(self):
        user = User.objects.create_user("listener")
        self.client.force_login(user)
        url = reverse("user-feedback-shown")
        data = {"experiment_id": "category_filter_feedback", "list": "Music::piano", "sound_id": 7}
        self.assertEqual(self.client.post(url, data).status_code, 204)
        shown = FeedbackShown.objects.get()
        self.assertEqual(shown.user, user)
        self.assertEqual(shown.data["sound_id"], 7)
        # Check it is not an answer
        self.assertEqual(UserFeedback.objects.count(), 0)
        # Check wrong data and unknown experiments are not saved
        self.assertEqual(self.client.post(url, {**data, "sound_id": "x"}).status_code, 400)
        self.assertEqual(self.client.post(url, {**data, "experiment_id": "nope"}).status_code, 404)
        self.assertEqual(FeedbackShown.objects.count(), 1)

    def test_shown_category_validation_keeps_the_category(self):
        self.client.force_login(User.objects.create_user("listener"))
        data = {"experiment_id": "category_validation", "sound_category": "m-sp", "sound_category_source": "a"}
        self.client.post(reverse("user-feedback-shown"), data)
        self.assertEqual(FeedbackShown.objects.get().data, {"sound_category": "m-sp", "sound_category_source": "a"})


class FeedbackExperimentTest(TestCase):
    fixtures = ["licenses"]

    def test_experiments_in_settings_have_configuration(self):
        # Check the migrations created the configuration of every experiment, with sample rate 0
        for experiment_id in settings.FEEDBACK_EXPERIMENTS:
            experiment = FeedbackExperiment.objects.get(experiment_id=experiment_id)
            self.assertEqual(experiment.sample_rate, 0.0)
            self.assertNotEqual(experiment.title, "")

    def test_download_feedback_from_admin(self):
        user = User.objects.create_superuser("admin", email="admin@freesound.org", password="testpass")
        UserFeedback.objects.create(experiment_id="category_validation", data={"answer": "yes"})
        UserFeedback.objects.create(experiment_id="category_filter_feedback", data={"rating": 4})
        experiment = FeedbackExperiment.objects.get(experiment_id="category_validation")
        self.client.force_login(user)
        url = reverse("admin:user_feedback_feedbackexperiment_actions", args=[experiment.id, "download_feedback"])
        FeedbackShown.objects.create(experiment_id="category_validation", data={"sound_id": 1})
        FeedbackShown.objects.create(experiment_id="category_filter_feedback", data={"sound_id": 2})
        # Check the file has only the feedback of this experiment
        file = self.client.post(url).json()
        self.assertEqual([row["data"] for row in file["answers"]], [{"answer": "yes"}])
        self.assertEqual([row["data"] for row in file["shown"]], [{"sound_id": 1}])

    def test_download_feedback_has_the_downloads_of_who_answered(self):
        admin_user = User.objects.create_superuser("admin", email="admin@freesound.org", password="testpass")
        user, _, sounds = create_user_and_sounds()
        other_user = User.objects.create_user("other")
        UserFeedback.objects.create(experiment_id="category_validation", user=user, data={"answer": "yes"})
        for downloader in [user, other_user]:
            Download.objects.create(user=downloader, sound=sounds[0], license=sounds[0].license)
        # A download of the same user, but two hours after the answer
        late = Download.objects.create(user=user, sound=sounds[0], license=sounds[0].license)
        Download.objects.filter(id=late.id).update(created=late.created + timedelta(hours=2))
        experiment = FeedbackExperiment.objects.get(experiment_id="category_validation")
        self.client.force_login(admin_user)
        url = reverse("admin:user_feedback_feedbackexperiment_actions", args=[experiment.id, "download_feedback"])
        # Check only the download of the user that answered, around the answer, is there
        downloads = self.client.get(url).json()["downloads"]
        self.assertEqual([(d["user_id"], d["sound_id"]) for d in downloads], [(user.id, sounds[0].id)])

    def test_download_feedback_between_dates(self):
        user = User.objects.create_superuser("admin", email="admin@freesound.org", password="testpass")
        for day in ["2026-11-01", "2026-11-05", "2026-11-09"]:
            feedback = UserFeedback.objects.create(experiment_id="category_validation", data={"day": day})
            UserFeedback.objects.filter(id=feedback.id).update(created=f"{day}T12:00:00+01:00")
        experiment = FeedbackExperiment.objects.get(experiment_id="category_validation")
        self.client.force_login(user)
        url = reverse("admin:user_feedback_feedbackexperiment_actions", args=[experiment.id, "download_feedback"])

        def days(**dates):
            return [row["data"]["day"] for row in self.client.get(url, dates).json()["answers"]]

        # Check both days are included, and an empty date has no limit
        self.assertEqual(days(date_from="2026-11-05", date_to="2026-11-09"), ["2026-11-05", "2026-11-09"])
        self.assertEqual(days(date_to="2026-11-05"), ["2026-11-01", "2026-11-05"])
