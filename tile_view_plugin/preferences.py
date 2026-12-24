from django.db import transaction
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from InvenTree.permissions import InvenTreeTokenMatchesOASRequirements, map_scope
from users.models import UserProfile

PREFERENCES_KEY = "tileview"
OPENED_FILAMENT_FILTER = "opened_filament"
FILTER_KEYS = {
    "active", "is_template", "virtual", "assembly", "component",
    "purchaseable", "salable", "trackable", "has_stock", OPENED_FILAMENT_FILTER,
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
        if value.get(OPENED_FILAMENT_FILTER) is False:
            raise serializers.ValidationError("Omit the opened filament filter to turn it off.")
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
