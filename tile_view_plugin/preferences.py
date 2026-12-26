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

    validate_filters = TilePreferencesSerializer.validate_filters

    def validate_categoryFilters(self, value):
        return list(dict.fromkeys(value))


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
            profile.set_metadata(DASHBOARD_PREFERENCES_KEY, serializer.validated_data, commit=False)
            profile.save(update_fields=["metadata"])
        return Response(serializer.data)
