import { showToast } from './toast';
import { makePostRequest } from '../utils/postRequest';
import { dismissModal, activateModal } from './modal';
import { prepareCategoryFormFields } from './bstCategoryFormField';
import { getCookie } from '../utils/cookies';

// Shared code for the inline "feedback experiment" boxes (see user_feedback).
// Each box sets its behaviour with data attributes, so new experiments need no changes here.

// First field-error message out of the submit view's JSON 400 body.
const firstFormError = responseText => {
  try {
    const errors = JSON.parse(responseText).errors || {};
    const firstField = Object.keys(errors)[0];
    return firstField ? errors[firstField][0].message : null;
  } catch (error) {
    return null;
  }
};

// Every named input inside an element, as a plain {name: value} object.
const collectNamedInputs = root =>
  [...root.querySelectorAll('[name]')].reduce((data, input) => {
    data[input.name] = input.value;
    return data;
  }, {});

// Inputs shared by all the boxes of an experiment (e.g. info about the search).
// They are written once in the page in a [data-experiment-shared] element.
const collectSharedInputs = experimentId => {
  const shared = document.querySelector(
    `[data-experiment-shared="${experimentId}"]`
  );
  return shared ? collectNamedInputs(shared) : {};
};

// Sounds played in the page, when each was first played, and how many times.
const playedSounds = new Map();
const playCallbacks = [];
// Milliseconds to seconds, with one decimal
const toSeconds = milliseconds => Math.round(milliseconds / 100) / 10;
const secondsInPage = () => toSeconds(performance.now());

let trackingPlays = false;
const trackPlays = () => {
  if (trackingPlays) return;
  trackingPlays = true;
  document.addEventListener(
    'play',
    event => {
      const player = event.target.closest('[data-sound-id]');
      if (!player) return;
      const soundId = player.dataset.soundId;
      const sound = playedSounds.get(soundId);
      if (sound) {
        sound.times += 1;
        sound.playingSince = performance.now();
        return;
      }
      playedSounds.set(soundId, {
        seconds: secondsInPage(),
        times: 1,
        listened: 0,
        playingSince: performance.now(),
      });
      playCallbacks.forEach(callback => callback());
    },
    true
  );
  // Add the time listened when the sound stops (also when it ends)
  document.addEventListener(
    'pause',
    event => {
      const player = event.target.closest('[data-sound-id]');
      const sound = player && playedSounds.get(player.dataset.soundId);
      if (!sound || sound.playingSince === null) return;
      sound.listened += performance.now() - sound.playingSince;
      sound.playingSince = null;
    },
    true
  );
};

// Milliseconds listened to a sound, and if it is still playing
const listenedTime = sound =>
  sound.listened +
  (sound.playingSince === null ? 0 : performance.now() - sound.playingSince);

// Fills in the fields about the plays before an answer is sent.
const fillPlayInputs = () => {
  const fill = (selector, value) =>
    document.querySelectorAll(selector).forEach(input => {
      input.value = value;
    });
  fill(
    '[data-experiment-played-sounds]',
    [...playedSounds]
      .map(
        ([id, sound]) =>
          `${id}:${sound.seconds}:${sound.times}:${toSeconds(listenedTime(sound))}`
      )
      .join(',')
  );
  fill('[data-experiment-seconds-in-page]', secondsInPage());
  fill('[data-experiment-referrer]', document.referrer);
};

// Seconds when the page is hidden and seen again (hide, show, hide...).
// After an answer, they are sent every time the page is hidden.
const hideShowSeconds = [];
// The page starts visible, so the first one is a hide
let pageHidden = false;
const answeredExperimentIds = new Set();

const sendPageEvents = () => {
  answeredExperimentIds.forEach(experimentId => {
    const shared = document.querySelector(
      `[data-experiment-shared="${experimentId}"]`
    );
    if (!shared || !shared.dataset.experimentPageViewField) return;
    fillPlayInputs();
    const sharedInputs = collectNamedInputs(shared);
    const data = new FormData();
    data.append('csrfmiddlewaretoken', getCookie('csrftoken'));
    data.append('experiment_id', experimentId);
    data.append(
      'page_view_id',
      sharedInputs[shared.dataset.experimentPageViewField]
    );
    data.append('hide_show_seconds', hideShowSeconds.join(','));
    data.append('played_sounds', sharedInputs.played_sounds || '');
    data.append('seconds_in_page', secondsInPage());
    // sendBeacon also works when the page is closing
    navigator.sendBeacon(shared.dataset.experimentPageEventsUrl, data);
  });
};

let trackingPageEvents = false;
const trackPageEvents = () => {
  if (trackingPageEvents) return;
  trackingPageEvents = true;
  // Only when it changes, so they alternate
  const hide = () => {
    if (!pageHidden) hideShowSeconds.push(secondsInPage());
    pageHidden = true;
    sendPageEvents();
  };
  const show = () => {
    if (pageHidden) hideShowSeconds.push(secondsInPage());
    pageHidden = false;
  };
  document.addEventListener('visibilitychange', () =>
    document.visibilityState === 'hidden' ? hide() : show()
  );
  // Leaving the page hides it, and coming back with the back button shows it
  window.addEventListener('pagehide', hide);
  window.addEventListener('pageshow', event => {
    if (event.persisted) show();
  });
};

// Values kept in the tab across pages.
const readFromTab = key => {
  try {
    return JSON.parse(sessionStorage.getItem(key));
  } catch (error) {
    return null;
  }
};

const writeToTab = (key, value) => {
  try {
    sessionStorage.setItem(key, JSON.stringify(value));
  } catch (error) {
    // Then it is not known
  }
};

// What the user did from the query until filtering by a category: seconds, sounds played and pages seen.
// It is kept in the tab and only sent with an answer. It is empty if not known (e.g. a link to the filtered page).
/* global userIsAuthenticated */
const BEFORE_CATEGORY_KEY = 'experimentsBeforeCategory';
let beforeCategory = '';

const trackSearchBeforeCategory = () => {
  if (typeof userIsAuthenticated === 'undefined' || !userIsAuthenticated)
    return;
  const params = new URLSearchParams(window.location.search);
  const query = params.get('q') || '';
  const hasCategory = (params.get('f') || '').includes('category:');
  // A reload or the back button is not a new page
  const navigation = performance.getEntriesByType('navigation')[0];
  const isNewPage = !navigation || navigation.type === 'navigate';
  let state = readFromTab(BEFORE_CATEGORY_KEY);

  if (hasCategory) {
    // The first page with a category ends the count
    if (state && state.query === query) {
      if (!state.categorySeconds) {
        state.categorySeconds = toSeconds(Date.now() - state.start);
        writeToTab(BEFORE_CATEGORY_KEY, state);
      }
      beforeCategory = `${state.categorySeconds}:${state.plays.length}:${state.pages}`;
    }
    return;
  }

  // A new query starts the count, another page of the same query adds one
  if (!state || state.query !== query) {
    state = { query, start: Date.now(), plays: [], pages: 1 };
  } else if (state.categorySeconds) {
    // Already counted until the category
    return;
  } else if (isNewPage) {
    state.pages += 1;
  }
  writeToTab(BEFORE_CATEGORY_KEY, state);
  document.addEventListener(
    'play',
    event => {
      const player = event.target.closest('[data-sound-id]');
      if (!player || state.plays.includes(player.dataset.soundId)) return;
      state.plays.push(player.dataset.soundId);
      writeToTab(BEFORE_CATEGORY_KEY, state);
    },
    true
  );
};

// Sends once that a question was shown, so the questions not answered can be counted.
const sendShown = box => {
  if (box.dataset.experimentShown || !box.dataset.shownUrl) return;
  box.dataset.experimentShown = '1';
  const shared = document.querySelector(
    `[data-experiment-shared="${box.dataset.experimentId}"]`
  );
  const sharedInputs = shared ? collectNamedInputs(shared) : {};
  const data = new FormData();
  data.append('csrfmiddlewaretoken', getCookie('csrftoken'));
  data.append('experiment_id', box.dataset.experimentId);
  data.append('list', shared ? shared.dataset.experimentList || '' : '');
  data.append('sound_id', collectNamedInputs(box).sound_id || '');
  if (shared && shared.dataset.experimentPageViewField)
    data.append(
      'page_view_id',
      sharedInputs[shared.dataset.experimentPageViewField]
    );
  data.append('seconds_in_page', secondsInPage());
  navigator.sendBeacon(box.dataset.shownUrl, data);
};

// Runs the callback Y seconds after X different sounds are played in the page.
const afterPlays = (element, callback) => {
  const plays = Number(element.dataset.experimentPlays || 0);
  const delay = Number(element.dataset.experimentDelay || 0) * 1000;
  let waiting = true;
  const runIfEnoughPlays = () => {
    if (!waiting || playedSounds.size < plays) return;
    waiting = false;
    setTimeout(callback, delay);
  };
  playCallbacks.push(runIfEnoughPlays);
  runIfEnoughPlays();
};

// Shows a box when its sound is played, or when enough sounds are played.
const bindShowOnPlay = box => {
  const soundId = box.dataset.experimentShowOnPlay;
  const show = () => {
    box.style.display = '';
    sendShown(box);
  };
  const showIfPlayed = () => {
    if (playedSounds.has(soundId)) show();
  };
  playCallbacks.push(showIfPlayed);
  showIfPlayed();
  // afterPlays(box, show);  // Do not show all "was this useful" quesions after X plays from other sounds, only after a sound is played
};

// Boxes with [data-experiment-toast] are shown as a toast at the bottom of the page.
// The toast waits for the plays and the delay of afterPlays.
const TOAST_ANIMATION_DURATION_MS = 260;
const HIDE_AFTER_THANKS_MS = 3000;

const showToastBox = toast => {
  sendShown(toast);
  toast.classList.add('toast-experiment');
  toast.style.display = 'block';
  // Force reflow so the show animation runs.
  void toast.offsetWidth;
  toast.classList.add('toast--visible');
};

const hideToastBox = toast => {
  toast.classList.remove('toast--visible');
  toast.classList.add('toast--hiding');
  setTimeout(() => {
    toast.classList.remove('toast--hiding');
    toast.classList.remove('toast-experiment');
    toast.style.display = 'none';
  }, TOAST_ANIMATION_DURATION_MS);
};

// Fades a box out and collapses its height, then removes it.
const removeBox = box => {
  // Start from the current height so max-height can transition to 0.
  box.style.maxHeight = `${box.scrollHeight}px`;
  void box.offsetWidth;
  box.classList.add('experiment-box--hiding');
  // Hidden boxes never fire transitionend, so also remove them after a timeout.
  setTimeout(() => box.remove(), TOAST_ANIMATION_DURATION_MS + 100);
};

const bindToastBox = toast => {
  afterPlays(toast, () => showToastBox(toast));
  const closeButton = toast.querySelector('[data-experiment-toast-close]');
  if (closeButton)
    closeButton.addEventListener('click', () => hideToastBox(toast));
};

// Boxes with [data-experiment-place-after] are moved right after the sound with that id, inside the
// element of the page that wraps the sound ([data-experiment-place-in]). Without it, they are removed.
// Returns whether the box was placed.
const placeAfterSound = box => {
  const sound = document.querySelector(
    `[data-sound-id="${box.dataset.experimentPlaceAfter}"]`
  );
  const container = sound && sound.closest(box.dataset.experimentPlaceIn);
  if (!container) {
    box.remove();
    return false;
  }
  let block = sound;
  while (block.parentElement !== container) block = block.parentElement;
  block.insertAdjacentElement('afterend', box);
  return true;
};

// Questions answered in this tab. The back button can show an old copy of a page,
// with questions answered after it was loaded, so those are removed.
const ANSWERED_KEY = 'experimentsAnswered';

const readAnswered = () => readFromTab(ANSWERED_KEY) || [];

// A question is known by its experiment, its list (e.g. a search) and its sound.
// The overall question of a list has no sound.
const questionId = (box, soundId) => {
  const shared = document.querySelector(
    `[data-experiment-shared="${box.dataset.experimentId}"]`
  );
  const list = shared ? shared.dataset.experimentList : '';
  return [box.dataset.experimentId, list, soundId || ''].join('|');
};

const boxQuestionId = box => questionId(box, collectNamedInputs(box).sound_id);

const rememberAnswered = box =>
  writeToTab(ANSWERED_KEY, [...readAnswered(), boxQuestionId(box)]);

// Answering the overall question closes all the questions of its list.
const removeIfAnswered = box => {
  const answered = readAnswered();
  if (
    !answered.includes(boxQuestionId(box)) &&
    !answered.includes(questionId(box))
  )
    return false;
  box.remove();
  return true;
};

// The back button can also show the page as it was left, without loading it again.
window.addEventListener('pageshow', event => {
  if (event.persisted)
    document
      .querySelectorAll('[data-experiment-box]')
      .forEach(removeIfAnswered);
});

// One box: pick an answer (which may reveal extra fields), then Send posts it over
// AJAX. A box without a Send button is saved when an answer is clicked.
// Validation is left to the server, which replies with a JSON 400 we surface.
const bindFeedbackBox = box => {
  if (removeIfAnswered(box)) return;
  if (box.dataset.experimentPlaceAfter && !placeAfterSound(box)) return;
  // Wire the two-level category picker if this experiment's box uses one.
  if (box.querySelector('.bst-category-field')) {
    prepareCategoryFormFields(box);
  }
  const isToast = box.hasAttribute('data-experiment-toast');
  if (isToast) bindToastBox(box);
  if (box.dataset.experimentShowOnPlay) bindShowOnPlay(box);
  // The other boxes are in the page from the start
  if (!isToast && !box.dataset.experimentShowOnPlay) sendShown(box);
  const expand = box.querySelector('[data-experiment-expand]');
  const answerButtons = [...box.querySelectorAll('[data-experiment-answer]')];
  const extras = [...box.querySelectorAll('[data-experiment-answer-extra]')];
  const sendButton = box.querySelector('[data-experiment-send]');
  // Name of the field where the answer is sent.
  const answerName = box.dataset.experimentAnswerName || 'answer';
  let chosenAnswer = null;
  let sending = false;

  // Click out of the toast to minimize it, click in to open it.
  if (isToast && expand) {
    document.addEventListener('click', event => {
      if (!box.contains(event.target)) expand.style.display = 'none';
      else if (chosenAnswer) expand.style.display = '';
    });
  }

  const send = () => {
    if (!chosenAnswer || sending) return;
    // Disabled until the reply arrives (double-click cannot save twice).
    sending = true;
    if (sendButton) sendButton.disabled = true;
    fillPlayInputs();
    makePostRequest(
      `${box.dataset.submitUrl}?ajax=1`,
      // Object.assign instead of object spread, which old browsers (e.g. Firefox 52) can't parse
      Object.assign(
        {},
        collectSharedInputs(box.dataset.experimentId),
        { before_category: beforeCategory },
        collectNamedInputs(box),
        {
          experiment_id: box.dataset.experimentId,
          [answerName]: chosenAnswer,
        }
      ),
      () => {
        // Before the thanks replaces the inputs of the box.
        rememberAnswered(box);
        answeredExperimentIds.add(box.dataset.experimentId);
        box.innerHTML = `${box.dataset.thanks || 'Thanks for your feedback!'}`;
        // Hide the answered toast and boxes a bit after the thanks.
        if (isToast) setTimeout(() => hideToastBox(box), HIDE_AFTER_THANKS_MS);
        else if (box.hasAttribute('data-experiment-hide-after-thanks'))
          setTimeout(() => removeBox(box), HIDE_AFTER_THANKS_MS);
      },
      responseText => {
        sending = false;
        if (sendButton) sendButton.disabled = false;
        showToast(
          firstFormError(responseText) ||
            'Something went wrong, please try again.'
        );
      }
    );
  };

  answerButtons.forEach(button => {
    button.addEventListener('click', () => {
      chosenAnswer = button.dataset.experimentAnswer;
      // Highlight the chosen answer; keep the others outlined so the choice can change.
      // Not needed without a Send button, because the answer is saved right away.
      if (sendButton) {
        answerButtons.forEach(other => {
          other.classList.toggle('btn-primary', other === button);
          other.classList.toggle('btn-inverse', other !== button);
        });
      }
      if (expand) expand.style.display = '';
      // Reveal only the extras tied to this answer (e.g. the "no" category picker).
      extras.forEach(extra => {
        extra.style.display =
          extra.dataset.experimentAnswerExtra === chosenAnswer ? '' : 'none';
      });
      // No Send button, save now.
      if (!sendButton) send();
    });
  });

  if (sendButton) sendButton.addEventListener('click', send);
};

// "Don't ask again": AJAX opt-out so we can acknowledge and drop the box(es) without a
// reload. Falls back to a plain POST + redirect if this JS never runs.
const bindOptOut = form => {
  form.addEventListener('submit', event => {
    event.preventDefault();
    const experimentId = form.querySelector('[name="experiment_id"]').value;
    makePostRequest(
      `${form.action}?ajax=1`,
      { experiment_id: experimentId },
      () => {
        if (form.dataset.dismissModal) dismissModal(form.dataset.dismissModal);
        // Remove all the boxes of the experiment from the page.
        document
          .querySelectorAll(`[data-experiment-id="${experimentId}"]`)
          .forEach(element => element.remove());
        showToast("Got it, we won't ask you this again.");
      },
      () => showToast('Something went wrong, please try again.')
    );
  });
};

// Buttons that open an experiment's self-contained info modal already in the DOM.
const bindInfoButton = button =>
  button.addEventListener('click', () =>
    activateModal(button.dataset.infoModal)
  );

// Binds the elements only once, so it can be called again after more boxes are added to the page.
const bindOnce = (selector, bind) =>
  [...document.querySelectorAll(selector)].forEach(element => {
    if (element.dataset.experimentBound) return;
    element.dataset.experimentBound = '1';
    bind(element);
  });

const bindFeedbackExperimentBoxes = () => {
  trackPlays();
  trackPageEvents();
  bindOnce('[data-experiment-box]', bindFeedbackBox);
  bindOnce('form[data-experiment-optout]', bindOptOut);
  bindOnce('[data-info-modal]', bindInfoButton);
};

export { bindFeedbackExperimentBoxes, trackSearchBeforeCategory };
