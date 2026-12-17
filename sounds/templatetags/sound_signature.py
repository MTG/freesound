from django import template

from utils.url import url2absurl

register = template.Library()

SOUND_SIGNATURE_SOUND_ID_PLACEHOLDER = "${sound_id}"
SOUND_SIGNATURE_SOUND_URL_PLACEHOLDER = "${sound_url}"


@register.filter(name="sound_signature_replace")
def sound_signature_replace(value, sound):
    abs_url = url2absurl(sound.get_absolute_url())

    replace = [(SOUND_SIGNATURE_SOUND_ID_PLACEHOLDER, str(sound.id)), (SOUND_SIGNATURE_SOUND_URL_PLACEHOLDER, abs_url)]
    for placeholder, v in replace:
        value = value.replace(placeholder, v)
    return value
