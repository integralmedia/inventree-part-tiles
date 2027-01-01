from django.db import transaction
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from InvenTree.permissions import InvenTreeTokenMatchesOASRequirements, map_scope
from users.models import UserProfile

PREFERENCES_KEY = "tileview"
OPENED_FILAMENT_FILTER = "opened_filament"
NEEDS_REVIEW_FILTER = "needs_review"
DASHBOARD_FILTERS = {OPENED_FILAMENT_FILTER, NEEDS_REVIEW_FILTER}
FILTER_KEYS = {
    "active", "is_template", "virtual", "assembly", "component",
    "purchaseable", "salable", "trackable", "has_stock", OPENED_FILAMENT_FILTER, NEEDS_REVIEW_FILTER,
}
DISPLAY_FIELDS = ("name", "IPN", "description", "in_stock", "category", "revision", "active")


class TilePreferencesSerializer(serializers.Serializer):
    filters = serializers.DictField(child=serializers.JSONField())
    categoryFilters = serializers.ListField(child=serializers.IntegerField(min_value=1))
    fields = serializers.ListField(child=serializers.ChoiceField(choices=DISPLAY_FIELDS))
    groupVariants = serializers.BooleanField()
    groupByCategory = serializers.BooleanField()
    paramTemplates = serializers.ListField(child=serializers.IntegerField(min_value=1))

    def validate_filters(self, value):
        if value.keys() - FILTER_KEYS or any(type(flag) is not bool for flag in value.values()):
            raise serializers.ValidationError("Use supported Tile View filters with boolean values.")
        if any(value.get(key) is False for key in DASHBOARD_FILTERS):
            raise serializers.ValidationError("Omit the opened filament and needs review filters to turn them off.")
        return value

    def validate(self, attrs):
        for key in ("categoryFilters", "fields", "paramTemplates"):
            attrs[key] = list(dict.fromkeys(attrs[key]))
        return attrs


class TilePreferencesView(APIView):
    permission_classes = [IsAuthenticated, InvenTreeTokenMatchesOASRequirements]
    required_alternate_scopes = map_scope()

    def get(self, request):
        profile = UserProfile.objects.get(user=request.user)
        return Response(profile.get_metadata(PREFERENCES_KEY, {}))

    def put(self, request):
        serializer = TilePreferencesSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            profile = UserProfile.objects.select_for_update().get(user=request.user)
            profile.set_metadata(PREFERENCES_KEY, serializer.validated_data, commit=False)
            profile.save(update_fields=["metadata"])
        return Response(serializer.data)


DASHBOARD_PREFERENCES_KEY = "tileview_dashboard"
DASHBOARD_ORDERINGS = (
    "urgency", "-usage", "-burn", "name", "-name", "IPN", "-IPN",
    "-in_stock", "in_stock", "-creation_date", "creation_date",
)


DASHBOARD_PERIODS = (30, 90, 180, 365)


class DashboardPreferencesSerializer(serializers.Serializer):
    filters = serializers.DictField(child=serializers.JSONField())
    categoryFilters = serializers.ListField(child=serializers.IntegerField(min_value=1))
    ordering = serializers.ChoiceField(choices=DASHBOARD_ORDERINGS)
    includeOnOrder = serializers.BooleanField()
    period = serializers.ChoiceField(choices=DASHBOARD_PERIODS, required=False)
    labelPrintDefaults = serializers.DictField(
        child=serializers.IntegerField(min_value=1, max_value=99),
        required=False,
    )

    validate_filters = TilePreferencesSerializer.validate_filters

    def validate_categoryFilters(self, value):
        return list(dict.fromkeys(value))

    def validate_labelPrintDefaults(self, value):
        clean = {}
        for key, qty in (value or {}).items():
            k = str(key or "").strip()[:128]
            if k:
                clean[k] = max(1, min(99, int(qty)))
        return clean


class DashboardPreferencesView(APIView):
    """Filament Dashboard selections, kept apart from the gallery's so each view keeps its own state."""

    permission_classes = [IsAuthenticated, InvenTreeTokenMatchesOASRequirements]
    required_alternate_scopes = map_scope()

    def get(self, request):
        profile = UserProfile.objects.get(user=request.user)
        return Response(profile.get_metadata(DASHBOARD_PREFERENCES_KEY, {}))

    def put(self, request):
        serializer = DashboardPreferencesSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            profile = UserProfile.objects.select_for_update().get(user=request.user)
            existing = profile.get_metadata(DASHBOARD_PREFERENCES_KEY, {}) or {}
            merged = dict(serializer.validated_data)
            if "labelPrintDefaults" not in merged and isinstance(existing.get("labelPrintDefaults"), dict):
                merged["labelPrintDefaults"] = existing["labelPrintDefaults"]
            profile.set_metadata(DASHBOARD_PREFERENCES_KEY, merged, commit=False)
            profile.save(update_fields=["metadata"])
        return Response(merged)

    def patch(self, request):
        raw_defaults = request.data.get("labelPrintDefaults")
        if not isinstance(raw_defaults, dict):
            raise serializers.ValidationError({"labelPrintDefaults": "Send an object mapping context keys to quantities (1-99)."})
        with transaction.atomic():
            profile = UserProfile.objects.select_for_update().get(user=request.user)
            existing = dict(profile.get_metadata(DASHBOARD_PREFERENCES_KEY, {}) or {})
            current_defaults = dict(existing.get("labelPrintDefaults") or {})
            for key, qty in raw_defaults.items():
                k = str(key or "").strip()[:128]
                if not k:
                    continue
                if qty is None:
                    current_defaults.pop(k, None)
                else:
                    try:
                        q_int = int(qty)
                    except (TypeError, ValueError):
                        raise serializers.ValidationError({"labelPrintDefaults": f"Quantity for '{k}' must be an integer 1-99."})
                    if not (1 <= q_int <= 99):
                        raise serializers.ValidationError({"labelPrintDefaults": f"Quantity for '{k}' must be between 1 and 99."})
                    current_defaults[k] = q_int
            existing["labelPrintDefaults"] = current_defaults
            profile.set_metadata(DASHBOARD_PREFERENCES_KEY, existing, commit=False)
            profile.save(update_fields=["metadata"])
        return Response(existing)
