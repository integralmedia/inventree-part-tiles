from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.db.models import Q, Sum
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from common.models import Parameter, ParameterTemplate
from InvenTree.permissions import InvenTreeTokenMatchesOASRequirements, map_scope
from part.models import Part, PartCategory
from stock.models import StockItem, StockLocation
from users.permissions import check_user_permission

from .tile_view import OPENED_LOCATION

FILAMENT_CATEGORY = 120
SPOOL_PARAMETER = "With Spool"
MAX_PARTS = 100


def opened_totals(part_ids, location, category, spool_template):
    targets = list(
        Part.objects.filter(pk__in=part_ids, category__in=category.getUniqueChildren())
        .values("pk", "is_template", "tree_id", "lft", "rght")
    )
    if not targets:
        return {}

    selection = Q(part_id__in=[target["pk"] for target in targets])
    for target in targets:
        if target["is_template"]:
            selection |= Q(
                part__tree_id=target["tree_id"],
                part__lft__gt=target["lft"],
                part__rght__lt=target["rght"],
            )

    stock = list(
        StockItem.objects.filter(
            StockItem.IN_STOCK_FILTER,
            selection,
            location__in=location.getUniqueChildren(),
            part__category__in=category.getUniqueChildren(),
        )
        .order_by()
        .values("part_id", "part__tree_id", "part__lft", "part__rght")
        .annotate(quantity=Sum("quantity"))
    )
    spools = set(
        Parameter.objects.filter(
            model_type=ContentType.objects.get_for_model(Part),
            model_id__in=[row["part_id"] for row in stock],
            template=spool_template,
            data__iexact="True",
        ).values_list("model_id", flat=True)
    )

    result = {}
    for target in targets:
        spool = refill = Decimal(0)
        for row in stock:
            if row["part_id"] != target["pk"] and not (
                target["is_template"]
                and row["part__tree_id"] == target["tree_id"]
                and target["lft"] < row["part__lft"]
                and row["part__rght"] < target["rght"]
            ):
                continue
            if row["part_id"] in spools:
                spool += row["quantity"]
            else:
                refill += row["quantity"]
        if spool or refill:
            result[target["pk"]] = {
                "spool": format(spool, "f"),
                "refill": format(refill, "f"),
                "total": format(spool + refill, "f"),
            }
    return result


class OpenedFilamentView(APIView):
    permission_classes = [IsAuthenticated, InvenTreeTokenMatchesOASRequirements]
    required_alternate_scopes = map_scope(roles=["stock", "part"])
    plugin = None

    def get(self, request):
        if not all(
            check_user_permission(request.user, model, "view")
            for model in (Part, StockItem)
        ):
            raise PermissionDenied()

        part_ids = serializers.ListField(
            child=serializers.IntegerField(min_value=1),
            allow_empty=False,
            max_length=MAX_PARTS,
        ).run_validation(request.query_params.getlist("part"))

        location = StockLocation.objects.filter(pk=self.plugin.get_setting(OPENED_LOCATION)).first()
        if location is None:
            raise ValidationError({"detail": "The opened filament stock location does not exist. Update Tile View settings."})

        category = PartCategory.objects.filter(pk=FILAMENT_CATEGORY).first()
        if category is None:
            return Response({})

        part_type = ContentType.objects.get_for_model(Part)
        templates = ParameterTemplate.objects.filter(
            name__iexact=SPOOL_PARAMETER,
            checkbox=True,
        )
        spool_template = templates.filter(model_type=part_type).first() or templates.filter(
            model_type__isnull=True,
        ).first()
        if spool_template is None:
            raise ValidationError({"detail": "The With Spool checkbox parameter template is missing."})

        return Response(opened_totals(part_ids, location, category, spool_template))
