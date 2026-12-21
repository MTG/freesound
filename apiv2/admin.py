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

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.db.models import BooleanField, Case, IntegerField, Value, When
from django.db.models.functions import Now
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.safestring import mark_safe
from django_object_actions import DjangoObjectActions, action

from apiv2.models import ApiV2Client, ApiV2ClientThrottlingOverride


def make_set_throttling_level_action(level):
    def set_throttling_level(modeladmin, request, queryset):
        queryset.update(throttling_level=level)

    set_throttling_level.__name__ = f"set_throttling_level_{level}"
    set_throttling_level.short_description = f"Set throttling level to {level}"
    return set_throttling_level


def get_throttling_level_choices():
    """Choices for the throttling levels, with labels saying the daily requests allowed in each level for the
    basic requests and for the post/download requests (see APIV2_*_THROTTLING_RATES_PER_LEVELS settings)."""

    def daily_limit(rates):
        # The sustained limit (2nd one) is the daily limit, e.g. "2000/day"
        return rates[1].split("/")[0] if len(rates) > 1 and rates[1] else "unlimited"

    choices = []
    for level, basic_rates in settings.APIV2_BASIC_THROTTLING_RATES_PER_LEVELS.items():
        post_rates = settings.APIV2_POST_THROTTLING_RATES_PER_LEVELS.get(level, basic_rates)
        if level == 0:
            label = f"{level} - suspended (no requests allowed)"
        elif not basic_rates and not post_rates:
            label = f"{level} - no limits"
        else:
            label = f"{level} - {daily_limit(basic_rates)} basic/day, {daily_limit(post_rates)} post/download/day"
        choices.append((level, label))
    return choices


class ThrottlingOverrideForm(forms.Form):
    throttling_level = forms.TypedChoiceField(
        coerce=int,
        choices=get_throttling_level_choices,
        help_text="Throttling level to use while the override is active.",
    )
    num_days = forms.IntegerField(
        min_value=1, max_value=3650, label="Number of days", help_text="The override starts now and lasts this long."
    )
    reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), required=False)


# True for the clients with an active throttling override, computed in the DB so the list can be sorted by it.
# Note that throttling_level_override and throttling_level_override_end are always set (or cleared) together.
has_active_throttling_override_expression = Case(
    When(throttling_level_override_end__gt=Now(), then=Value(True)), default=Value(False), output_field=BooleanField()
)


class HasThrottlingOverrideFilter(admin.SimpleListFilter):
    title = "has throttling override"
    parameter_name = "has_throttling_override"

    def lookups(self, request, model_admin):
        return (("yes", "Yes"), ("no", "No"))

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(throttling_level_override_end__gt=timezone.now())
        if self.value() == "no":
            return queryset.exclude(throttling_level_override_end__gt=timezone.now())
        return queryset


class ApiV2ClientThrottlingOverrideInline(admin.TabularInline):
    model = ApiV2ClientThrottlingOverride
    fields = ("throttling_level", "created", "end", "is_active", "created_by", "reason")
    readonly_fields = fields
    extra = 0
    verbose_name = "throttling level override"
    verbose_name_plural = "Throttling level overrides (use the button at the top to add one, delete to end one early)"

    @admin.display(boolean=True, description="Active")
    def is_active(self, obj):
        return obj.is_active

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(ApiV2Client)
class ApiV2ClientAdmin(DjangoObjectActions, admin.ModelAdmin):
    raw_id_fields = ("user", "oauth_client")
    readonly_fields = ("created", "get_throttling_override", "get_last_7_days_usage")
    search_fields = ("=user__username", "name", "=oauth_client__client_id", "=key", "description")
    list_filter = ("status", "throttling_level", HasThrottlingOverrideFilter, "is_commercial")
    list_display = (
        "name",
        "url",
        "get_user_link",
        "status",
        "throttling_level",
        "get_has_throttling_override",
        "get_today_usage",
        "created",
    )
    actions = [make_set_throttling_level_action(level) for level in settings.APIV2_BASIC_THROTTLING_RATES_PER_LEVELS]
    inlines = [ApiV2ClientThrottlingOverrideInline]
    change_actions = ("add_throttling_override",)

    @action(description="Temporarily change the throttling level of this client", label="Add throttling override")
    def add_throttling_override(self, request, obj):
        if request.method == "POST":
            form = ThrottlingOverrideForm(request.POST)
            if form.is_valid():
                now = timezone.now()
                ApiV2ClientThrottlingOverride.objects.create(
                    client=obj,
                    throttling_level=form.cleaned_data["throttling_level"],
                    created=now,
                    end=now + datetime.timedelta(days=form.cleaned_data["num_days"]),
                    reason=form.cleaned_data["reason"],
                    created_by=request.user,
                )
                messages.success(
                    request,
                    f"Throttling level set to {obj.throttling_level_override} until {obj.throttling_level_override_end:%Y-%m-%d %H:%M}",
                )
                return redirect("admin:apiv2_apiv2client_change", obj.pk)
        else:
            form = ThrottlingOverrideForm(initial={"throttling_level": obj.throttling_level, "num_days": 7})
        tvars = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "original": obj,
            "form": form,
            "title": "Add throttling override",
        }
        return render(request, "admin_custom/apiv2_add_throttling_override.html", tvars)

    @admin.display(description="Has override", boolean=True, ordering=has_active_throttling_override_expression)
    def get_has_throttling_override(self, obj):
        return obj.has_active_throttling_override()

    @admin.display(description="Throttling override")
    def get_throttling_override(self, obj):
        if obj.has_active_throttling_override():
            return f"{obj.throttling_level_override} until {obj.throttling_level_override_end:%Y-%m-%d %H:%M}"
        return "-"

    def has_add_permission(self, request):
        return False

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        if db_field.name == "throttling_level":
            # Dropdown with the meaning of each level instead of a plain integer field
            return forms.TypedChoiceField(
                coerce=int,
                choices=get_throttling_level_choices,
                label=db_field.verbose_name.capitalize(),
                required=True,
            )
        return super().formfield_for_dbfield(db_field, request, **kwargs)

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if request.resolver_match and request.resolver_match.url_name.endswith("_changelist"):
            # Annotate today's usage (which lives in the cache, not in the DB) so the list can be sorted by it
            usage_per_client_id = ApiV2Client.get_today_usage_per_client_id_from_cache()
            qs = qs.annotate(
                today_usage=Case(
                    *[
                        When(oauth_client__client_id=client_id, then=Value(count))
                        for client_id, count in usage_per_client_id.items()
                    ],
                    default=Value(0),
                    output_field=IntegerField(),
                )
            )
        return qs

    @admin.display(description="User", ordering="user__username")
    def get_user_link(self, obj):
        return mark_safe(
            '<a href="{}">{}</a>'.format(reverse("admin:auth_user_change", args=[obj.user_id]), obj.user.username)
        )

    @admin.display(description="Requests today", ordering="today_usage")
    def get_today_usage(self, obj):
        if hasattr(obj, "today_usage"):
            return obj.today_usage
        return obj.get_current_today_usage_from_cache()

    @admin.display(description="Requests per day in the last 7 days")
    def get_last_7_days_usage(self, obj):
        usage = obj.get_usage_history(n_days_back=7)
        today = timezone.now().date()
        rows = "".join(
            "<tr><td>{}</td><td>{}</td></tr>".format(
                date, obj.get_current_today_usage_from_cache() if date == today else count
            )
            for date, count in usage
        )
        return mark_safe(f"<table>{rows}</table>")
