"""Filament Dashboard API. Views only authenticate, authorize and translate; services do the work."""

from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from InvenTree.permissions import InvenTreeTokenMatchesOASRequirements, map_scope
from part.models import Part
from stock.models import StockItem
from users.permissions import check_user_permission

from . import dashboard, reels
from .scope import FilamentScope


def int_value(data, key, required=True):
    value = data.get(key)
    if value in (None, ""):
        if required:
            raise ValidationError({key: "This field is required."})
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValidationError({key: "Use a numeric ID."})


class FilamentView(APIView):
    permission_classes = [IsAuthenticated, InvenTreeTokenMatchesOASRequirements]
    required_alternate_scopes = map_scope(roles=["stock", "part"])
    plugin = None

    def check_view(self, request):
        if not all(check_user_permission(request.user, model, "view") for model in (Part, StockItem)):
            raise PermissionDenied("You need permission to view parts and stock.")

    def scope(self):
        return FilamentScope(self.plugin)


class FilamentChangeView(FilamentView):
    http_method_names = ["post", "options"]
    required_alternate_scopes = map_scope(roles=["stock"], override_all_actions="change")
    staff_only = False

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if request.method == "OPTIONS":
            return
        self.check_view(request)
        if not check_user_permission(request.user, StockItem, "change"):
            raise PermissionDenied("You need permission to change stock.")
        if self.staff_only and not request.user.is_staff:
            raise PermissionDenied("Only staff can make filament corrections.")

    def reel_response(self, reel, status=200):
        return Response(dashboard.reel_payload(reel, self.scope(), history=True), status=status)


class SummaryView(FilamentView):
    def get(self, request):
        self.check_view(request)
        params = request.query_params
        panel_category = int_value(params, "category")
        include = params.get("include_on_order") == "true"
        return Response(dashboard.summary(request, self.scope(), params, panel_category, include))


class GroupView(FilamentView):
    def get(self, request, head):
        self.check_view(request)
        return Response(dashboard.group_detail(self.scope(), head))


class VariantRetirementsView(FilamentView):
    def get(self, request, part):
        self.check_view(request)
        offset = int_value(request.query_params, "offset", required=False)
        return Response(dashboard.variant_retirements(self.scope(), part, offset or 0))


class AttentionView(FilamentView):
    def get(self, request):
        self.check_view(request)
        return Response(dashboard.attention(self.scope()))


class LocationsView(FilamentView):
    def get(self, request):
        self.check_view(request)
        return Response(dashboard.opened_locations(self.scope()))


class LookupView(FilamentView):
    def get(self, request, code):
        self.check_view(request)
        return Response(dashboard.lookup(self.scope(), code))


class OpenView(FilamentChangeView):
    def post(self, request):
        data = request.data
        reel = reels.open_reel(
            self.scope(), request.user,
            stock_item=int_value(data, "stock_item"),
            location=int_value(data, "location"),
            quantity=data.get("quantity"),
            expected_quantity=data.get("expected_quantity"),
            confirm_single=data.get("confirm_single"),
            code=data.get("code"),
        )
        return self.reel_response(reel, 201)


class RegisterView(FilamentChangeView):
    def post(self, request):
        data = request.data
        reel = reels.register_reel(
            self.scope(), request.user,
            stock_item=int_value(data, "stock_item"),
            expected_quantity=data.get("expected_quantity"),
            confirm_single=data.get("confirm_single"),
            code=data.get("code"),
        )
        return self.reel_response(reel, 201)


class RetireView(FilamentChangeView):
    def post(self, request, code):
        data = request.data
        retirement = reels.retire_reel(
            self.scope(), request.user, code=code,
            reason=data.get("reason"),
            note=data.get("note", ""),
            expected_quantity=data.get("expected_quantity"),
            expected_location=int_value(data, "expected_location", required=False),
        )
        return self.reel_response(retirement.reel)


class RemainingView(FilamentChangeView):
    def post(self, request, code):
        reading = reels.record_remaining(self.scope(), request.user, code=code, value=request.data.get("value"))
        return self.reel_response(reading.reel, 201)


class DismissView(FilamentChangeView):
    def post(self, request, code):
        dismissal = reels.dismiss_alert(self.scope(), request.user, code=code)
        return self.reel_response(dismissal.reel)


class RelinkView(FilamentChangeView):
    staff_only = True

    def post(self, request, code):
        reel = reels.relink_reel(
            self.scope(), request.user, code=code,
            stock_item=int_value(request.data, "stock_item"), reason=request.data.get("reason"),
        )
        return self.reel_response(reel)


class VoidView(FilamentChangeView):
    staff_only = True

    def post(self, request, code):
        reel = reels.void_reel(self.scope(), request.user, code=code, reason=request.data.get("reason"))
        return self.reel_response(reel)


class ReverseView(FilamentChangeView):
    staff_only = True

    def post(self, request, pk):
        reel = reels.reverse_retirement(
            self.scope(), request.user, retirement=pk,
            reason=request.data.get("reason"),
            location=int_value(request.data, "location", required=False),
        )
        return self.reel_response(reel)


VIEWS = {
    "summary": SummaryView,
    "group": GroupView,
    "variant-retirements": VariantRetirementsView,
    "attention": AttentionView,
    "locations": LocationsView,
    "open": OpenView,
    "register": RegisterView,
    "reel": LookupView,
    "retire": RetireView,
    "remaining": RemainingView,
    "dismiss": DismissView,
    "relink": RelinkView,
    "void": VoidView,
    "reverse": ReverseView,
}
