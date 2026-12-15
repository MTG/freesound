# Freesound Developer notes

## Code formatting

We use Ruff to automatically format the code in Black-style. You should automatically format your code before
committing it, either using an IDE extension or a git pre-commit hook.
Pycharm has [Black integration built-in](https://blog.jetbrains.com/pycharm/2023/07/2023-2-eap-5/), and
VS Code has [an extension](https://marketplace.visualstudio.com/items?itemName=charliermarsh.ruff) for ruff.

We have configuration for pre-commit to check linting and formatting at commit time, run

    uvx pre-commit install

one time to install the hooks if you use the commandline git client.

See also a [VS Code extension](https://marketplace.visualstudio.com/items?itemName=elagil.pre-commit-helper) for pre-commit. 


## Code documentation
We use Google-style docstrings.
You can see examples of these docstrings here: 
https://sphinxcontrib-napoleon.readthedocs.io/en/latest/example_google.html

In pycharm you can set this format by choosing in Preferences `Tools`→`Python Integrated Tools` 
and change the Docstring format.

Make sure whenever possible you add type annotations to the variables, e.g.

    Args:
        param1 (int): The first parameter.

Always use a . to end sentences of a docstring. This includes argument lists 
and other lists (see the Google example linked above). Here is an example of one
of the docstrings in our code base that you can use as reference
(from `utils.test_helpers.create_user_and_sounds`):

```
"""Creates User, Sound and Pack objects useful for testing.

A counter is used to make sound names unique as well as other fields like md5 (see `sound_counter` variable).
NOTE: creating sounds requires License objects to exist in DB. Do that by making sure your test case loads
'licenses' fixture, i.e. "fixtures = ['licenses']".

Args:
    num_sounds (int): N sounds to generate.
    num_packs (int): N packs in which the sounds above will be grouped.
    user (User): user owner of the created sounds (if not provided, a new user will be created).
    count_offset (int): start counting sounds at X.
    tags (str): string of tags to be added to the sounds (all sounds will have the same tags).
    processing_state (str): processing state of the created sounds.
    moderation_state (str): moderation state of the created sounds.
    type (str): type of the sounds to be created (e.g. 'wav').

Returns:
    (Tuple(User, List[Pack], List[Sound]): 3-element tuple containing the user owning the sounds,
        a list of the packs created and a list of the sounds created.
"""
```

## Making changes
Prefer to create a pull request for all changes. This allows us to keep a record of the changes 
that were made, and allow feedback if necessary


## Specific notes

### Template tag optional arguments

Optional arguments in template tags must always be keyword-only:

```py
@register.inclusion_tag("atoms/avatar.html")
def bw_user_avatar(avatar_url, username, *, size=40, extra_class=""):
```

and templates need to specify the keywords in order to change the default:

```html
{% bw_user_avatar url username size=32 %}
```


### Custom Django permissions

If there is a need for defining custom permissions we should define them in the corresponding model's `Meta` class
as [described in the Django docs](https://docs.djangoproject.com/en/dev/topics/auth/customizing/#custom-permissions). There
is no generic model to **host** all custom permissions, but we'll add them to the most closely related model. These
permissions should then be added to a `Group` so that we can manage them properly in the Django admin. The `Group` should
be added in the [`user_groups`](https://github.com/MTG/freesound/blob/master/accounts/fixtures/user_groups.json)
fixture and then the fixture needs to be manually loaded to the database. Loading the fixture won't duplicate
groups which are already existing if the `pk` is specified in the fixture.


NOTE: Currently this fixture needs to be loaded manually to the database. We have plans for writing a command that will
automatically load the important fixtures (in the past Django used to do that automatically with fixtures named `initial_data`).

Currently, we only use the following custom permissions:
* `tickets.can_moderate` (in `Ticket` model, used to allow sound moderation)
* `forum.can_moderate_forum` (in `Post` model, used to allow forum moderation)
* `sounds.can_describe_in_bulk` (in `BulkUploadProgress` model, used to allow bulk upload for users who don't meet the other common requirements)
* `profile.can_beta_test` (in `Profile` model, used to allow using beta search features)


### URLs that include a username

There are many URLs in Freesound which include usernames in the path. For example, the sound page has an URL like
`freesound.org/people/<username>/sounds/<sound_id>`. This is because we want to give strong presence of usernames
in URLs to reinforce the attribution concept present in Creative Commons licenses.
When a URL includes a username we try match it with a `User` object in our database. For this we have to take into
account a number of things:

* Whether there is indeed a `User` object with that `username` property in the DB
* In case a user object exists, is the user marked as having been deleted? (check `user.profile.is_anonymized_user`) 
* In case there's no `User` object with such username, is there any `OldUsername` object which maps the username in the
  URL with a `User` object in DB?

To deal with these checks, we use the `utils.username.raise_404_if_user_is_deleted` and
`utils.username.redirect_if_old_username` decorators in view functions. The first one will try to find a user
object (checking for old usernames as well) and if it can't find it or the user is marked as deleted, it will raise
HTTP 404 error. The second one will try to find a user object (also considering old usernames) and do an HTTP redirect
with an updated username if user was found in the old usernames table. Note that when using this second decorator, a
`parameter_user` property will be set to the request object so that the view can use the corresponding `User` object without
doing an extra database query. In that case however, `request.parameter_user` can be `None` if no user exists. To that end,
it is advisable to get the `parameter_user` object using a util function we provide, `user = get_parameter_user_or_404(request)`,
which will raise 404 if the user does not exist.

In general, we should use `utils.username.redirect_if_old_username` in **all public views** that have username
in the URL path. For login-required views (using `@login_required` decorator) we are not supposed to use that decorator
because most of them won't include username in the URL and also there should be no links pointing to these URLs with
old usernames. In addition, **if these public views should should not be reachable in case users have been anonymized**,
then we should also use `utils.username.raise_404_if_user_is_deleted`. When using both in combination, it is important
to use them in that order:

```
@redirect_if_old_username
@raise_404_if_user_is_deleted
def view_function(request, username, ...):
    ...
```


### About Django database migrations

We should aim to minimise the amount of downtime due to database migrations. This means that instead of doing complex 
data migration in a migration file, we should consider doing a basic migration, copying data in a management command, 
and then using the data. This may require that we do multiple releases to get all data populated and the site using 
this data.

For tables that have lots of rows, **adding a column** with a default value takes a long time. Adding this column as 
nullable is much faster. We can create a second migration to make the column not null once it is populated.


### Adding new fields to the user Profile model

When adding new fields to the `accounts.Profile` model, we should make sure that we also take care of these new fields 
in the `accounts.Profile.delete_user` method (which anonymizes a user account).


### Adding new fields to the user Sound model

When adding new fields to the `sounds.Sound` model, we should make sure that we handle this fields correctly when 
creating `DeletedSound` objects in the `sounds-models.on_delete_sound` function triggered by the `pre_delete` 
signal of the `Sound` model.

### Working with new modals for UX

Upon creating a new modal for any UX, please consider using `handleGenericModal` or `handleGenericModalWithForm` in `modal.js`.
These functions ease the logic behind modals: initialization, error handling, toast messages, and URL handles.

### Adding new search options in the search page

The available options for searching and filtering sounds in the search page ara managed using a `SearchQueryProcessor`
object (implemented in `/utils/search/search_query_processor.py`). The `SearchQueryProcessor` class is used to parse and 
process search query information from a Django `request` object, and compute a number of useful items for displaying search 
information in templates, constructing search URLs, and preparing search options to be passed to the backend search engine.

To add a new option to the search page, a new member of a specific `SearchOption` class should be added to the `SearchQueryProcessor` 
class (see `SearchQueryProcessor` definion for examples). There are a number of already existing types of `SearchOption`s 
as you can see by looking at the search options which are already implemented in `SearchQueryProcessor`. If the newly added search
option implies doing some calcualtions for determining the `query_params` to be sent to the `search_sounds` function of the search 
engine backend, this should be done in the `SearchQueryProcessor.as_query_params` method.

Adding a new search option to `SearchQueryProcessor` will make the option work with the search engine backend and with search URLs, 
but it will NOT automatically add the option to the form in the search page. This will need to be done manually by adding the 
search option in the desired place in `templates/search/search.html` (see how other search options are implemented for inspiration,
there is a `display_search_option` templatetag which will facilitate things in most cases).

All this will add the search option to the user interface and send corresponding information to the search backend. For example,
if the new search option should apply a filter in the search backend of some `new_property`, this will be handled by the `SearchQueryProcessor`.
However, it is expected that this `new_property` has been added to the search engine schema and indexed properly, otherwise there
will be errors when running the queries.

Please have a look at the documentation of `SearchQueryProcessor` and the various `SearchOption` classes to get a better
understanding of how all this works.


### User feedback experiments

The `user_feedback` app lets us ask logged-in users short questions in some pages (e.g. "does this sound belong to this
category?") and store their answers as `UserFeedback` rows (the answer goes in the JSON `data` field). Each experiment
is a Python class, a form to validate its answers, and a template with its HTML. Saving answers (`user_feedback.views.submit`),
opting out ("don't ask again"), sampling, throttling and all the JavaScript (`components/experiments.js`) are generic,
so a new experiment does not need new views, URLs or JS.

There are two base classes in `user_feedback/experiments/base.py` (both subclasses of `Experiment`), each with its
base form:

 * `SingleSoundExperiment` (form `SingleSoundFeedbackForm`): a question about one sound, shown in a box placed in the page.
   It is not shown again for a sound the user already answered. Example: `CategoryValidation` (in `category_validation.py`),
   shown in the sound page.
 * `SoundListExperiment` (form `SoundListFeedbackForm`): questions about a list of sounds shown in a page. It asks two
   kinds of questions:
   * *Sound question*: a yes/no question (e.g. "Is this what you were looking for?") displayed after the player of each
     sound of the list, when that sound is played. It is the same for every experiment: set the text with `sound_question`
     and, with `sound_container`, the element of the page that wraps each sound (the question is placed after it).
   * *Overall question*: a question about the whole list, displayed in a toast at the bottom of the page only after
     `overall_question_plays` sounds of the list are played (plus `overall_question_delay_seconds`). Each experiment
     defines it: its fields in the form (listed in `OVERALL_FIELDS`), and its question and inputs in the
     `overall_question_template` (the toast, its close and info buttons are generic). The buttons with
     `data-experiment-answer` set the field named in `overall_answer_field`. Once answered, the same list is not asked again.

   The base class knows nothing about the page: the page passes what it has to the template tag, and the experiment
   implements some hooks to tell which sounds are in the list (`get_sounds`), what identifies the list (`list_key`), and
   other info about it to save with the answers (`list_info`). Example: `CategoryFilterFeedback`
   (in `category_filter_feedback.py`), shown in the search page when results are filtered by category, which asks a 1-5
   rating with an optional comment as overall question.

If none fit, subclass `Experiment` directly and implement its hooks (`is_context_eligible`, `inline_context`, `is_throttled`,
`sampling_key`). An experiment is only shown when the user is logged in, its context is eligible, it is not throttled (e.g.
the user opted out or already answered) and the user is sampled in (deterministically, using `sampling_key`).

To add a new experiment:

 1. Create a file in `user_feedback/experiments/` with the experiment class and its form (all experiment-specific code goes
    in that file). Subclass one of the base classes above and set at least `experiment_id`, `form_class` and the template
    (`inline_template` for single-sound experiments, `overall_question_template` for sound-list ones), then override the
    hooks you need. The form subclasses the base form and adds the fields of the experiment.
 2. Add the template(s) in `templates/user_feedback/`. The JS behaviour is declared with `data-experiment-*` attributes
    (see the existing templates and the comments in `components/experiments.js`), and `user_feedback/info_button.html` adds
    the button that opens the info and opt-out modal.
 3. Register the class in `FEEDBACK_EXPERIMENTS` in `settings.py`, using `experiment_id` as key.
 4. Place it in a page template with the `feedback_experiment` template tag, passing the experiment id and whatever the
    experiment needs, e.g. `{% feedback_experiment "category_validation" sound=sound %}` (sound page) or
    `{% feedback_experiment "category_filter_feedback" docs=docs sqp=sqp %}` (search page). The tag renders nothing when the
    experiment should not be shown.
 5. Create a `FeedbackExperiment` object in the Django admin with the same `experiment_id`. It sets the `sample_rate`
    (fraction of users that see it, 0 = disabled, which is the default when there is no object) and the title and description
    shown in the info modal.
 6. Add tests in `user_feedback/tests.py` (see the existing ones).

Answers can be inspected in the Django admin (`UserFeedback`), filtering by `experiment_id`.


### Search Engine Backends

The way in which Freesound communicates with a search engine to search for sounds and forum posts is abstracted through
the utils.search.SearchEngineBase class. Freesound can use different search engines as long a *backend class* is
implemented as a subclass of the abstract utils.search.SearchEngineBase. The API of this class is defined in way
that tries to be agnostic of the actual search engine backend being used. Since Freesound 2 (2011), we have used
Solr as the search engine, and have written custom backend classes to interact with it. The search backend class used
by Freesound is defined in settings.SEARCH_ENGINE_BACKEND_CLASS.

If a new search engine backend class is to be implemented, it must closely follow the API defined in the 
utils.search.SearchEngineBase docstrings. There is a Django management command that can be used in order to test
the implementation of a search backend. You can run it like:

    docker compose run --rm web pytest -m "search_engine" --search-engine-backend utils.search.backends.solr9pysolr.Solr9PySolrSearchEngine

To run a specific test form the search engine tests suite, you can do something like this:

    docker compose run --rm web pytest -m "search_engine" utils/search/backends/test_search_engine_backend.py::test_remove_sounds


### Freesound analysis pipeline

In February 2022 we released a refactoring of the analysis pipeline that allows us to more easily incorporate new audio 
analysis algorithms in Freesound and to schedule the analysis of the whole collection of sounds. The new analysis pipeline 
is currecntly working in parallell with the older analysis pipeline therefore it has not yet replaced it, but at some point 
it will completely replace it. In this section there is an explanation about how the new analysis pipeline works and how it 
should be setup for local development. 

First of all, a clarification about what "analysis" and "processing" mean in the context of Freesound:

* `processing`: sound files are *processed* to generate the mp3/ogg previews and the waveform/spectrogram
images. `processing` also extracts some information from the audio files (like duration, number of channels) which is used
to populate the database.

* `analysis`: sound files are *analyzed* to extract low/mid/high-level audio features which can be later used
for different Freesound features. 

Before the analysis refactoring, analysis consisted in running the [Freesound Essentia extractor](https://essentia.upf.edu), 
the extractor features were used to populate the similarity search index. The new analysis pipeline adds support for adding 
extra analyzers beside Essentia's extractor. The code for the different audio analyzers is no longer in the main Freesound
repository but here: https://github.com/mtg/freesound-audio-analyzers. In order to create an analyzer that is compatible with
Freesound, it needs to be created following the specification and instructions of that repository. As a sumamry, new analyzers
need to be dockerized and incorporate a Python script which implements a simple API for analyzing sounds. That script also
takes care of logging in the Freesound infrastructure.

The new analysis pipeline uses job queues based on Celery/RabbitMQ. There is one job queue for every available analyzer. The 
available analyzers are exposed as workers that can consume tasks from their queues (this is also done by the Python script
included in the analyzers). If several workers are instantiated for a single analyzer, then the queue for that analyzer will 
be consumed at a faster rate, but there'll still be only one queue per analyzer.

Analysis jobs can be manually triggered using the `analyze(analyzer_name)` method of Freesound `Sound` objects. When a job
is triggered, it will be added to the corresponding Celery/RabbitMQ queue, and a `SoundAnalysis` object will be created in the
database. That object will be used to store the state of the analysis job as well as the results when the job finishes. Only one
`SoundAnalysis` object can exist per pair of sound ID <> analyzer name. If an analysis job for an analyzer is triggered for a
sound that has already been analyzed with that analyzer, the already existing `SoundAnalysis` object will be updated.

When an analyzer finishes an analysis job, it is supposed to write the analsyis results into a file stored in a specific location
within `freesound-data`folder (this is explained in https://github.com/mtg/freesound-audio-analyzers). Also, when an analysis job 
is finished, the analyzer will trigger another Celery task called `process_analysis_results` which will collect the analysis results 
and update the corresponding `SoundAnalysis` object in the Freesound database to reflect that. If an analyzer failed to process a sound,
that will also be reflected in the `SoundAnalysis` object by setting a status of `Failed`. The analysis logs stored are accessible through the
`SoundAnalysis` object and will hopefully show deatils about the anlaysis errors. If the analyzer has defined
a `descriptors_map` property in `settings.ANALYZERS_CONFIGURATION[analyzer_name]`, then the mapping will be used to load some of the
analysis results from the analysis output file and store them directly in the Freesound database (the `SoundAnalysis` object has a
JSON field to store `analysis_data`) (UPDATE: we no longer use `descriptors_map` to load analyzers output data to the DB, although
the feature is still available. We now use `settings.CONSOLIDATED_AUDIO_DESCRIPTORS` configuration option to determine which combination
of analyzers' outputs should be loaded into the DB in a new *meta* `SoundAnalysis` object which combines output from all analyzers).
These new *meta* `SoundAnalysis` objects are created with the method `Sound.consolidate_analysis()` which is automatically triggered from 
`process_analysis_results` jobs if required.

It is not advised to add more than a *few thousands* of jobs in the Celery/RabbitMQ queue (we've experienced problems with that although
we never furthe investigated). For this reason, if we want to, e.g. analyze the whole Freesound with a new analyzer, we won't simply
iterate over all sounds and call `analyze(new_analyzer_name)`. Instead, the new analysis pipeline adds a management command named
`orchestrate_analysis` (in the sounds app) which is run at every hour will handle the triggering of analysis jobs. The idea is that
we define which analyzers we want available in Freesound using `settings.ANALYZERS_CONFIGURATION`, and then `orchestrate_analysis` takes
care of continuously checking the current analysis status of all sounds, and triggering jobs for pairs of sound<>analyzer that are missing.
That command will also take care of re-sending analysis jobs that have failed (with a maximum number of re-trials) and also logging all this
information to that we can easily keep track of the whole analysis status.

The Freesound admin pages for `SoundAnalysis` objects have been configured to be useful for dealing with the analysis of sounds, checking 
analysis logs, filtering by state and even re-triggering analysis jobs.


#### Running new analysis pipeline in local development

The new analysis pipeline includes the use of external audio analyzers implemented in a code repository at 
https://github.com/mtg/freesound-audio-analyzers. The docker compose of the main Freesound repository has defined 
services for the external analyzers which depend on docker images having been previously built from the 
`freesound-audio-analyzers` repository. To build these images you simply need to checkout the code repository and run 
`make`. Once the images are built, Freesound can be run including the external analyzer services by of the docker compose 
file by running `docker compose --profile analyzers up`

The new analysis pipeline uses a job queue based on Celery/RabbitMQ. RabbitMQ console can be accessed at port `5673`
(e.g. `http://localhost:5673/rabbitmq-admin`) and using `guest` as both username and password. Also, accessing 
`http://localhost:8000/monitor` will show a summary of the state of different analysis job queues (as well as queues
for Freesound async tasks other than analysis).


### Supported audio descriptors for search and sound metadata

By combining the output of one or several audio analyzers (see the sections below), Freesound has a way to make audio descriptors
avialable for filtering search queries and as sound metadata fields through the API. In this way, an API user is able to make
queries and filter by both textual sound properties like tags and audio descriptors. Also, in the search results returned through the API,
a user can specify which descriptor values should be returned, much like any other standard sound metadata field (see API docs for more info).

The way to specify which audio descriptors should be available as fields/filters, is trhough the `settings.CONSOLIDATED_AUDIO_DESCRIPTORS`
configuration parameter. There, a list of descriptors is defined together with the way to find their values based on the output of audio
analyzers. When analyzing sounds with audio analyzers, the results of each analyzer will be saved in disk (either with a .json or .yaml) file.
Also, a `SoundAnalysis` object for every analyzer/sound pair will be created (see the sections above). Analyzers output will only be saved in disk,
and will not be loaded in the corresponding `SoundAnalysis` object. The `Sound` model has a `Sound.consoidate_analysis()` method which, when run, will
create a new `SoundAnalysis` object of analyzer type `consolidated` (`settings.CONSOLIDATED_ANALYZER_NAME`), will collect all the relevant descriptors
data (following the `settings.CONSOLIDATED_AUDIO_DESCRIPTORS` list) from each individual analyzer output file, and will load the collected data in 
the `analysis_datya` field of the newly created `SoundAnalysis` object. This is how only the relevant audio descriptors data is load to the DB in the
consolidated `SoundAnalysis` object. `Sound.consoidate_analysis()` is called every time a new analyzer relevant to `settings.CONSOLIDATED_AUDIO_DESCRIPTORS` 
finished an analysis task so sounds are updated "automaticlly". Also there is a management command `create_consolidated_sound_analysis_and_sim_vectors` that 
will help creating these objects in bulk.

For every descriptor defined in `settings.CONSOLIDATED_AUDIO_DESCRIPTORS` there are a number of options that can be set, including some value transformations
and whether the descriptor should be indexed in the search engine. If no options are set, sensible defaults will be used. The current definition of 
`settings.CONSOLIDATED_AUDIO_DESCRIPTORS` should hopefully be self-explanatory.

When consolidated analyses are loaded in `SoundAnalysis` objects in the DB, adding sounds to the search engine will also include these
descriptors and therefore these will be available for filtering in search queries. Note that multi-dimensional descriptors will not be indexed
(they are not useful for filtering), and also descriptors marked with `index: False` will be skipped.

When new analyzers are added to the pipeline and/or the descriptors listed in `settings.CONSOLIDATED_AUDIO_DESCRIPTORS` changes, the existing `consolidated`
`SoundAnalysis` objects need to be updated. To that end, the following management command can be used:

    docker compose run --rm web python manage.py create_consolidated_analysis

Note that this command will update existing objects and create new ones if missing. 
Running this command will also mark sounds as index dirty and invalidate template caches so search index is updated accordingly.
The command has a number of options that can be set to skip some of the steps if needed, or run it only for a specific set of sound IDs.


### Similarity search and similarity spaces

Similarly to how audio descriptors work, Freesound can also define a number of "similarity spaces" that can be used for similarity search
and that are based on the output of audio analyzers. Similarity spaces are defined through `settings.SIMILARITY_SPACES`. The entries
of `settings.SIMILARITY_SPACES` define a number of properties like from which analyzer/property value the vector should be obtained,
if the vector should be L2 normalized, etc. Checking the current definition of `settings.SIMILARITY_SPACES` should hopefully be self-explanatory.

The `Sound` model has a `Sound.load_similarity_vectors()` which will create corresponding `SoundSimilarityVector` objects for each pair of
sound and type of similarity space. Once the vectors are loaded in the DB, they can be indexed in the search engine and also be used as targets
for a similarity search. `Sound.load_similarity_vectors()` is called when any relevant analyser to `settings.SIMILARITY_SPACES` finished analysing
a sound, therefore vectors should be automatically loaded (and also indexed in the search engine as sounds will also be marked as "index dirty" when
new similarity vector objects are created). The management command `create_consolidated_sound_analysis_and_sim_vectors` can be used to help creating 
`SoundSimilarityVector` objects in bulk.

When new a new similarity space is added and new `SoundSimilarityVector` objects need to be created (or the existing ones updated), 
the following management command can be used:

    docker compose run --rm web python manage.py create_similarity_vectors  # for running over all similarity spaces
    docker compose run --rm web python manage.py create_similarity_vectors --similarity-space SIM_SPACE_NAME

Note that this command will update existing objects and create new ones if missing. 
Running this command will also mark sounds as index dirty so search index is updated accordingly.
The command has a number of options that can be set to skip some of the steps if needed, or run it only for a specific set of sound IDs.


### Prometheus metrics

Record metrics (Counters, Histograms) by sending data to prometheus. 
Define Prometheus metrics once at module level.  If a metric is used in only one place then
define it where it's used, e.g. `MONITOR_HOME_VIEWS` in `monitor/views.py`.
If a metric is used in more than one place, then store all metrics in a single place, e.g.
`utils/search_metrics.py`. If a metric is used in only one place but conceptually groups
with others, then you can also put it in a different module (e.g. `random_queries.inc()`).

Simple metrics can be imported and updated directly at the call site, for example `random_queries.inc()`.
Use a helper function when callers share behavior, such as updating several metrics or using a consistent
set of labels.

Wrap a Requests call and its response read in `count_http_timeouts("rss")` from
`utils.prometheus_metrics`, using the operation's service label. Set the timeout on the
client. The context manager counts both Requests timeout exceptions and body-read timeouts
wrapped in a connection error, then re-raises for the caller's error handling.
A Celery or Redis handler that catches its own timeout can call `record_timeout()` directly.
Record each failure once. Both paths update the latest-run tally inside a `LoggingBaseCommand`
and the application counter elsewhere.

When measuring a Histogram, use consistent bucket sizes across Freesound. See for example  
`SERVICE_DURATION_BUCKETS_SECONDS` from `utils.prometheus_metrics` which is used to record
query times from Freesound to any external service (solr, redis, database).

Django serves an internal /metrics endpoint in production and Prometheus periodically polls it.
Celery runs an HTTP server with a /metrics endpoint in production and Prometheus periodically polls it.

### Considerations when updating Django version

#### Preparation

- Make sure that there are no outstanding deprecation warnings for the version of django that we are upgrading to.

      docker compose run --rm web pytest

Check for warnings of the form `RemovedInDjango110Warning` (TODO: Make tests fail if a warning occurs)

- Check each item in the Django release notes to see if it affects code in Freesound. In the final pull request, list each item and if affects us, and a link to the commit if a change was made.

- For the 'remember password' form we had copied django code and modified it to accept an email or a username, changes in django code could break this part. Check if there are changes that could imply a modification on this form.

- Check if `django.contrib.auth.forms.PasswordResetForm` method's code has changed with respect to the previous version. If it has changed see how this should be ported to our custom version of the form in `accounts.forms.FsPasswordResetForm`.

#### Upgrade

If the upgrade requires a database migration for django models, indicate this in the pull request. Include an estimate 
of the time required to perform this migration by first running the migration on fs-test

#### Validation

After doing all the changes follow this list as a guideline to check if things are working fine:

- Upload new sound
- Moderate sound
- post comment on sound
- Download sound
- follow user
- search and filter sounds
- create new post on forum 
- search post on forum
- send message to user 
- check that cross-site embeds work
- ...
- Check that CORS headers are working, by using a javascript app


### New developer onboarding (for admins)

* Add to Github team
* Add to Slack channel
* Give access to Sentry/Graylog


## Making a dump of the local development database

To make a dump of the database in a development environment, the following commands can be used:

````
docker compose up db -d  # Run db container in the background
docker compose run --rm --user $(id -u):$(id -g) db pg_dump postgres://freesound:localfreesoundpgpassword@db/freesound -f /freesound-data/db_dev_dump/NAME_OF_THE_DUMP.sql
docker compose run --rm --user $(id -u):$(id -g) db  zstd /freesound-data/db_dev_dump/NAME_OF_THE_DUMP.sql  # This is to compress the file, will be saved in `freesound-data/db_dev_dump/NAME_OF_THE_DUMP.sql.zst`
````

This will create a file inside the `freesound-data/db_dev_dump` folder, which is mounted in the `db` service. This dump can then be loaded following instructions like in step 9 of the [main README file](https://github.com/MTG/freesound) (note that if the dump is compressed you need to decompress it first). I
