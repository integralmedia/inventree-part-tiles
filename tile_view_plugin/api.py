"""Filament Dashboard API. Views only authenticate, authorize and translate; services do the work."""

from django.db import transaction
from django.http import HttpResponse
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from InvenTree.permissions import InvenTreeTokenMatchesOASRequirements, map_scope
from part.models import Part
from stock.models import StockItem
from users.permissions import check_user_permission

from . import dashboard, inventory, labels_config, locations, printers, reels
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
    staff_message = "Only staff can make filament corrections."

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if request.method == "OPTIONS":
            return
        self.check_view(request)
        if not check_user_permission(request.user, StockItem, "change"):
            raise PermissionDenied("You need permission to change stock.")
        if self.staff_only and not request.user.is_staff:
            raise PermissionDenied(self.staff_message)

    def place(self, request, reel, tag, slot):
        if tag is not None:
            printers.link_tag(self.plugin, request.user, {**tag, "code": reel.code})
        elif slot is not None:
            printers.assign_slot(self.plugin, request.user, slot, reel.code)
        reel.refresh_from_db()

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


class GroupParametersView(FilamentView):
    http_method_names = ["get", "post", "options"]

    def get(self, request, head):
        self.check_view(request)
        return Response(dashboard.group_parameters(self.scope(), head))

    def post(self, request, head):
        self.check_view(request)
        if not check_user_permission(request.user, Part, "change"):
            raise PermissionDenied("You need permission to edit parts.")
        return Response(dashboard.save_group_parameters(self.scope(), head, request.data))


class VariantRetirementsView(FilamentView):
    def get(self, request, part):
        self.check_view(request)
        offset = int_value(request.query_params, "offset", required=False)
        return Response(dashboard.variant_retirements(self.scope(), part, offset or 0))


class AttentionView(FilamentView):
    def get(self, request):
        self.check_view(request)
        return Response(dashboard.attention(self.scope(), request.user))


class LocationsView(FilamentView):
    def get(self, request):
        self.check_view(request)
        if request.query_params.get("sealed"):
            return Response(dashboard.sealed_locations(self.scope()))
        return Response(dashboard.opened_locations(self.scope()))


class ReelChoicesView(FilamentView):
    def get(self, request):
        self.check_view(request)
        return Response(dashboard.reel_choices(self.scope()))


class ReelInventoryView(FilamentView):
    def get(self, request):
        self.check_view(request)
        return Response(dashboard.reel_inventory(self.scope(), request.query_params))


class LookupView(FilamentView):
    def get(self, request, code):
        self.check_view(request)
        return Response(dashboard.lookup(self.scope(), code))


class LiveRemainingView(FilamentView):
    def get(self, request):
        self.check_view(request)
        raw = request.query_params.get("codes", "").split(",")
        if len(raw) > 100 or not all(raw):
            raise ValidationError({"codes": "Supply 1 to 100 comma-separated reel IDs."})
        codes = {reels.normalize_code(code) for code in raw}
        if None in codes:
            raise ValidationError({"codes": "Use valid four-character reel IDs."})
        return Response(dashboard.live_remaining(self.scope(), codes), headers={"Cache-Control": "no-store"})


def placement_target(data):
    """The optional printer tag or slot a new reel is placed in, in the same request that creates it."""
    tag = data.get("tag")
    if tag is not None and not isinstance(tag, dict):
        raise ValidationError({"tag": "Send the tag as an object with namespace and identifier."})
    slot = int_value(data, "slot", required=False)
    if tag is not None and slot is not None:
        raise ValidationError({"slot": "Send either a tag or a slot, not both."})
    return tag, slot


class OpenView(FilamentChangeView):
    def post(self, request):
        data = request.data
        tag, slot = placement_target(data)
        # Opening and linking the printer tag or assigning the slot succeed or fail together.
        with transaction.atomic():
            reel = reels.open_reel(
                self.scope(), request.user,
                stock_item=int_value(data, "stock_item"),
                location=int_value(data, "location"),
                quantity=data.get("quantity"),
                expected_quantity=data.get("expected_quantity"),
                confirm_single=data.get("confirm_single"),
                code=data.get("code"),
                remaining=data.get("remaining"),
            )
            self.place(request, reel, tag, slot)
        return self.reel_response(reel, 201)


class RegisterView(FilamentChangeView):
    def post(self, request):
        data = request.data
        tag, slot = placement_target(data)
        with transaction.atomic():
            packages = data.get("packages")
            if packages is None:
                packages = [{"code": data.get("code"), "remaining": data.get("remaining")}]
            elif (tag is not None or slot is not None) and isinstance(packages, list) and len(packages) != 1:
                raise ValidationError({"packages": "A printer tag or slot can only go to one reel."})
            created = reels.register_reels(
                self.scope(), request.user,
                stock_item=int_value(data, "stock_item"),
                expected_quantity=data.get("expected_quantity"),
                confirm_single=data.get("confirm_single"),
                packages=packages,
                quantity=data.get("quantity"),
                location=int_value(data, "location", required=False),
                sealed=data.get("sealed") is True,
            )
            self.place(request, created[0], tag, slot)
        if len(created) == 1:
            return self.reel_response(created[0], 201)
        scope = self.scope()
        return Response({"reels": [dashboard.reel_payload(reel, scope) for reel in created]}, status=201)


class OpenSealedView(FilamentChangeView):
    def post(self, request, code):
        data = request.data
        reel = reels.open_sealed_reel(
            self.scope(), request.user, code=code, location=int_value(data, "location"), remaining=data.get("remaining"),
        )
        return self.reel_response(reel)


class MarkSealedView(FilamentChangeView):
    def post(self, request, code):
        data = request.data
        reel = reels.mark_sealed(
            self.scope(), request.user, code=code, location=int_value(data, "location", required=False),
            reason=data.get("reason", ""),
        )
        return self.reel_response(reel)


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


class SplitView(FilamentChangeView):
    def post(self, request, code):
        data = request.data
        reel, split = reels.split_reel(
            self.scope(), request.user, code=code,
            expected_quantity=data.get("expected_quantity"),
            quantity=data.get("quantity"),
            remaining=data.get("remaining"),
        )
        payload = dashboard.reel_payload(reel, self.scope(), history=True)
        payload["split_stock"] = {"pk": split.pk, "quantity": reels.num(split.quantity)}
        return Response(payload)


class OnePackageView(FilamentChangeView):
    def post(self, request, code):
        reel = reels.confirm_single_package(
            self.scope(), request.user, code=code, expected_quantity=request.data.get("expected_quantity"),
        )
        return self.reel_response(reel)


class AcceptQuantityView(FilamentChangeView):
    def post(self, request, code):
        reel = reels.accept_quantity(
            self.scope(), request.user, code=code,
            expected_quantity=request.data.get("expected_quantity"),
            reason=request.data.get("reason", ""),
        )
        return self.reel_response(reel)


class DismissView(FilamentChangeView):
    def post(self, request, code):
        dismissal = reels.dismiss_alert(self.scope(), request.user, code=code)
        return self.reel_response(dismissal.reel)


class DismissUnknownView(FilamentChangeView):
    def post(self, request, code):
        reel = reels.dismiss_unknown_alert(self.scope(), request.user, code=code, source="dashboard")
        return self.reel_response(reel)


class NoRfidView(FilamentChangeView):
    def post(self, request, code):
        raw_flag = request.data.get("no_rfid", True)
        flag = raw_flag if isinstance(raw_flag, bool) else str(raw_flag).strip().lower() not in ("0", "false", "no", "off")
        reason = str(request.data.get("reason") or "")[:250]
        reel = printers.set_no_rfid(request.user, code, no_rfid=flag, reason=reason, source="dashboard")
        return self.reel_response(reel)


class RfidDeferredView(FilamentChangeView):
    def post(self, request, code):
        raw_flag = request.data.get("deferred", True)
        flag = raw_flag if isinstance(raw_flag, bool) else str(raw_flag).strip().lower() not in ("0", "false", "no", "off")
        reason = str(request.data.get("reason") or "")[:250]
        reel = inventory.set_rfid_deferred(request.user, code, deferred=flag, reason=reason, source="dashboard")
        return self.reel_response(reel)


class MarkLabelPrintedView(FilamentChangeView):
    def post(self, request):
        data = request.data
        codes = data.get("codes") if "codes" in data else data.get("code")
        reason = str(data.get("reason") or "")[:250]
        return Response(inventory.mark_label_printed(request.user, codes, source="dashboard", reason=reason))


class SupplierBarcodeLinkView(FilamentChangeView):
    def post(self, request):
        d = request.data
        raw_force = d.get("force_reassign", False)
        force = raw_force if isinstance(raw_force, bool) else str(raw_force).strip().lower() in ("1", "true", "yes")
        return Response(inventory.link_supplier_barcode_direct(
            self.scope(),
            request.user,
            barcode=d.get("barcode") or "",
            supplier_part_pk=d.get("supplier_part_pk"),
            part_pk=d.get("part_pk"),
            stock_item=d.get("stock_item"),
            reel_code=d.get("reel_code"),
            force_reassign=force,
        ))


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
        data = request.data
        reel = reels.void_reel(
            self.scope(), request.user, code=code,
            reason=data.get("reason"),
            location=int_value(data, "location", required=False),
            merge_into=int_value(data, "merge_into", required=False),
            source="dashboard",
        )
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


class CollectorView(APIView):
    """Endpoints for the printer collector service. Only the configured collector user may call them."""

    permission_classes = [IsAuthenticated]
    plugin = None

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        printers.check_collector(self.plugin, request.user)

    def collector_key(self, request):
        return printers.key_from_request(request)


class CollectorEnrollView(CollectorView):
    def post(self, request):
        return Response(printers.enroll(request.data))


class CollectorConfigView(CollectorView):
    def get(self, request):
        key = self.collector_key(request)
        payload, etag = printers.collector_config(self.plugin, key)
        if request.headers.get("If-None-Match") == etag:
            response = Response(status=304)
        else:
            response = Response(payload)
        response["ETag"] = etag
        response["Cache-Control"] = "no-store"
        response["X-Collector-Commands"] = str(printers.pending_command_count(key))
        return response


class CollectorHeartbeatView(CollectorView):
    def post(self, request):
        return Response(printers.heartbeat(self.plugin, self.collector_key(request), request.data))


class CollectorDiscoveredView(CollectorView):
    def post(self, request):
        return Response(printers.report_discovered(request.data))


class CollectorCertificateView(CollectorView):
    def post(self, request):
        return Response(printers.offer_certificate(request.data))


class CollectorObservationView(CollectorView):
    def post(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.ingest(self.plugin, request.data))


class CollectorReaderLookupView(CollectorView):
    def post(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_lookup(self.plugin, request.data))


class CollectorReaderAlertsView(CollectorView):
    def get(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_alerts(self.plugin))


class CollectorReaderLocationsView(CollectorView):
    def get(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_locations(self.plugin))


class CollectorReaderRemainingView(CollectorView):
    def post(self, request, code):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_remaining(self.plugin, request.user, code, request.data))


class CollectorReaderRetireView(CollectorView):
    def post(self, request, code):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_retire(self.plugin, request.user, code, request.data))


class CollectorReaderUnretireView(CollectorView):
    def post(self, request, code):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_unretire(self.plugin, request.user, code, request.data))


class CollectorReaderShelveView(CollectorView):
    def post(self, request, code):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_shelve(self.plugin, request.user, code, request.data))


class CollectorReaderOpenSealedView(CollectorView):
    def post(self, request, code):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_open_sealed(self.plugin, request.user, code, request.data))


class CollectorReaderMarkSealedView(CollectorView):
    def post(self, request, code):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_mark_sealed(self.plugin, request.user, code, request.data))


class CollectorReaderDismissUnknownView(CollectorView):
    def post(self, request, code):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_dismiss_unknown(self.plugin, request.user, code, request.data))


class CollectorReaderNoRfidView(CollectorView):
    def post(self, request, code):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_set_no_rfid(self.plugin, request.user, code, request.data))


class CollectorReaderRfidDeferredView(CollectorView):
    def post(self, request, code):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_set_rfid_deferred(self.plugin, request.user, code, request.data))


class CollectorReaderMarkLabelPrintedView(CollectorView):
    def post(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_mark_label_printed(self.plugin, request.user, request.data))


class CollectorReaderSupplierBarcodeLinkView(CollectorView):
    def post(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_link_supplier_barcode_direct(self.plugin, request.user, request.data))


class CollectorReaderSupplierBarcodeView(CollectorView):
    def post(self, request, code):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_link_supplier_barcode(self.plugin, request.user, code, request.data))


class CollectorReaderAcceptQuantityView(CollectorView):
    def post(self, request, code):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_accept_quantity(self.plugin, request.user, code, request.data))


class CollectorReaderUnlinkedTagsView(CollectorView):
    def get(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_unlinked_tags(self.plugin))


class CollectorReaderLinkTagView(CollectorView):
    def post(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_link_tag(self.plugin, request.user, request.data))


class CollectorReaderRegisterAndLinkTagView(CollectorView):
    def post(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_register_and_link_tag(self.plugin, request.user, request.data), status=201)


class CollectorReaderOpenAndLinkTagView(CollectorView):
    def post(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_open_and_link_tag(self.plugin, request.user, request.data), status=201)


class CollectorReaderOpenStockView(CollectorView):
    def post(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_open_stock(self.plugin, request.user, request.data), status=201)


class CollectorReaderRegisterSealedView(CollectorView):
    def post(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_register_sealed(self.plugin, request.user, request.data), status=201)


class CollectorReaderThumbnailView(CollectorView):
    def get(self, request, part_pk):
        import mimetypes
        from django.http import FileResponse, Http404

        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        scope = FilamentScope(self.plugin)
        part = Part.objects.filter(pk=part_pk, category_id__in=scope.category_ids).first()
        if part is None or not part.image:
            raise Http404("Thumbnail not found.")
        try:
            handle = part.image.open("rb")
        except Exception:
            raise Http404("Thumbnail file unavailable.")
        content_type, _ = mimetypes.guess_type(part.image.name)
        response = FileResponse(handle, content_type=content_type or "application/octet-stream")
        response["Cache-Control"] = "private, max-age=3600"
        return response


class PrintersView(FilamentView):
    def get(self, request):
        self.check_view(request)
        return Response(printers.overview(self.plugin, request.user))


class PrinterChangeView(FilamentChangeView):
    """Tag links, manual slot assignment and estimate exclusions: anyone who can change stock."""

    def overview(self, request, status=200):
        return Response(printers.overview(self.plugin, request.user), status=status)


class PrinterAdminView(PrinterChangeView):
    """Printer registry and collector trust: staff only."""

    staff_only = True
    staff_message = "Only staff can change printer settings."


class PrinterCreateView(PrinterAdminView):
    def post(self, request):
        printers.create_printer(request.user, request.data)
        return self.overview(request, 201)


class PrinterUpdateView(PrinterAdminView):
    def post(self, request, serial):
        printers.update_printer(self.plugin, request.user, serial, request.data)
        return self.overview(request)


class PrinterDeleteView(PrinterAdminView):
    def post(self, request, serial):
        printers.delete_printer(self.plugin, request.user, serial)
        return self.overview(request)


class PrinterTestView(PrinterAdminView):
    def post(self, request, serial):
        printers.request_test(request.user, serial)
        return self.overview(request)


class PrinterCertificateView(PrinterAdminView):
    def post(self, request, serial):
        printers.approve_certificate(request.user, serial, request.data.get("sha256"))
        return self.overview(request)


class DiscoveredDismissView(PrinterAdminView):
    def post(self, request, serial):
        printers.dismiss_discovered(request.user, serial)
        return self.overview(request)


class CollectorApproveView(PrinterAdminView):
    def post(self, request):
        printers.approve_key(request.user, request.data.get("fingerprint"))
        return self.overview(request)


class CollectorRevokeView(PrinterAdminView):
    def post(self, request):
        printers.revoke_key(request.user, request.data.get("fingerprint"))
        return self.overview(request)


class AmsUpdateView(PrinterAdminView):
    def post(self, request, pk):
        printers.update_ams(self.plugin, request.user, pk, request.data)
        return self.overview(request)


class SlotUpdateView(PrinterAdminView):
    def post(self, request, pk):
        printers.update_slot(self.plugin, request.user, pk, request.data)
        return self.overview(request)


class SlotAssignView(PrinterChangeView):
    def post(self, request, pk):
        printers.assign_slot(self.plugin, request.user, pk, request.data.get("code"))
        return self.overview(request)


class SlotClearView(PrinterChangeView):
    def post(self, request, pk):
        printers.clear_slot(self.plugin, request.user, pk)
        return self.overview(request)


class TagLinkView(PrinterChangeView):
    def post(self, request):
        printers.link_tag(self.plugin, request.user, request.data)
        return self.overview(request)


class TagUnlinkView(PrinterChangeView):
    def post(self, request):
        printers.unlink_tag(request.user, request.data)
        return self.overview(request)


class ReelAutoRemainingView(FilamentChangeView):
    def post(self, request, code):
        reel = printers.set_reel_auto(request.user, code, request.data)
        return self.reel_response(reel)


class PartAutoRemainingView(FilamentChangeView):
    def post(self, request, part):
        printers.set_part_auto(request.user, self.scope(), part, request.data)
        return Response({"part": part, "excluded": bool(printers.excluded_part_ids([part]))})


class ShelvingView(FilamentView):
    def get(self, request):
        self.check_view(request)
        return Response(locations.queue(self.plugin, self.scope()))


def id_list(data, key):
    values = data.get(key) or []
    if not isinstance(values, list):
        raise ValidationError({key: "Send a list."})
    return values


class ShelveView(FilamentChangeView):
    def post(self, request):
        data = request.data
        items = [int_value({"pk": value}, "pk") for value in id_list(data, "stock_items")]
        result = locations.shelve(
            self.plugin, self.scope(), request.user, reels=[str(code) for code in id_list(data, "reels")],
            stock_items=items, location=int_value(data, "location"),
        )
        return Response(result)


class ShelfCreateView(FilamentChangeView):
    def post(self, request):
        return Response(locations.create_shelf(self.plugin, request.user, request.data), status=201)


class ReelToSlotView(FilamentChangeView):
    def post(self, request, code):
        reel = locations.return_to_slot(self.plugin, request.user, code)
        return self.reel_response(reel)


class LocationSyncView(PrinterAdminView):
    def post(self, request):
        return Response(locations.sync(self.plugin, request.user, dry_run=bool(request.data.get("dry_run"))))


class SettingsView(FilamentView):
    def get(self, request):
        self.check_view(request)
        if not request.user.is_staff:
            raise PermissionDenied("Only staff can view settings.")
        return Response(printers.settings_overview(self.plugin, request.user), headers={"Cache-Control": "no-store"})


class SettingsAdminView(PrinterAdminView):
    staff_message = "Only staff can change settings."

    def settings_response(self, request, status=200, extra=None):
        payload = printers.settings_overview(self.plugin, request.user)
        if extra:
            payload.update(extra)
        return Response(payload, status=status, headers={"Cache-Control": "no-store"})


class CollectorSettingsUpdateView(SettingsAdminView):
    def post(self, request):
        printers.update_collector_settings(self.plugin, request.user, request.data)
        return self.settings_response(request)


class CollectorCommandView(SettingsAdminView):
    def post(self, request):
        printers.queue_service_command(request.user, request.data)
        return self.settings_response(request, 202)


class ReaderApproveView(SettingsAdminView):
    def post(self, request):
        printers.queue_reader_approve(request.user, request.data)
        return self.settings_response(request, 202)


class ReaderRevokeView(SettingsAdminView):
    def post(self, request):
        printers.queue_reader_revoke(request.user, request.data)
        return self.settings_response(request, 202)


class ReaderDeleteView(SettingsAdminView):
    def post(self, request):
        printers.queue_reader_delete(request.user, request.data)
        return self.settings_response(request, 202)


class ReaderRenameView(SettingsAdminView):
    def post(self, request):
        printers.queue_reader_rename(request.user, request.data)
        return self.settings_response(request, 202)


class ReaderCreateView(SettingsAdminView):
    def post(self, request):
        _, token, issued_reader = printers.queue_reader_create(request.user, request.data)
        return self.settings_response(
            request, 202, extra={"issued_token": token, "issued_reader": issued_reader},
        )


class BatchRegisterSealedView(FilamentChangeView):
    def post(self, request):
        scope = self.scope()
        created = reels.batch_register_sealed(scope, request.user, batches=request.data.get("batches"), source="dashboard")
        return Response({"reels": [dashboard.reel_payload(reel, scope) for reel in created], "count": len(created)}, status=201)


class UnlinkedRfidReelsView(FilamentView):
    def get(self, request):
        self.check_view(request)
        return Response(inventory.unlinked_rfid_reels(self.scope(), request.query_params))


class InventoryLocationsView(FilamentView):
    def get(self, request):
        self.check_view(request)
        inc = str(request.query_params.get("include_printers", "")).strip().lower() in ("1", "true", "yes")
        return Response(inventory.inventory_locations(self.scope(), include_printers=inc))


class InventoryLocationLayoutsView(FilamentView):
    http_method_names = ["get", "put", "post", "options"]

    def get(self, request):
        self.check_view(request)
        return Response(inventory.list_location_layouts(self.scope()), headers={"Cache-Control": "no-store"})

    def put(self, request):
        return self._save(request)

    def post(self, request):
        return self._save(request)

    def _save(self, request):
        self.check_view(request)
        if not request.user.is_staff:
            raise PermissionDenied("Only staff can edit shelf geometry and location layouts.")
        return Response(
            inventory.save_location_layouts(self.scope(), request.user, request.data),
            headers={"Cache-Control": "no-store"},
        )


def _preview_png_response(request, scope, pk):
    raw_w = request.query_params.get("width")
    raw_h = request.query_params.get("height")
    try:
        width = int(raw_w) if raw_w else 900
        height = int(raw_h) if raw_h else 480
    except (TypeError, ValueError):
        raise ValidationError({"detail": "Use numeric width and height."})
    inc_children = str(request.query_params.get("include_children", "true")).lower() not in ("false", "0", "no")
    show_ovf = str(request.query_params.get("overflow", "true")).lower() not in ("false", "0", "no")
    png_bytes, preview_hash = inventory.render_location_preview_png(
        scope, pk, width=width, height=height, include_children=inc_children, show_overflow=show_ovf,
    )
    etag = f'"{preview_hash[:24]}-{width}x{height}-{"ovf" if show_ovf else "noovf"}"'
    if request.headers.get("If-None-Match") == etag:
        resp = HttpResponse(status=304)
        resp["ETag"] = etag
        resp["Cache-Control"] = "private, max-age=60"
        return resp
    resp = HttpResponse(png_bytes, content_type="image/png")
    resp["ETag"] = etag
    resp["Cache-Control"] = "private, max-age=60"
    return resp


class InventoryLocationLayoutPreviewView(FilamentView):
    def get(self, request, pk):
        self.check_view(request)
        return _preview_png_response(request, self.scope(), pk)


class InventoryItemsView(FilamentView):
    def get(self, request):
        self.check_view(request)
        return Response(inventory.inventory_items(self.scope(), request.query_params))


class InventoryCountView(FilamentChangeView):
    def post(self, request):
        d = request.data
        return Response(inventory.count_stock(
            self.scope(), request.user,
            stock_item=int_value(d, "stock_item", required=False),
            reel_code=d.get("reel_code"),
            counted_quantity=d.get("counted_quantity"),
            expected_quantity=d.get("expected_quantity"),
            resolution=d.get("resolution"),
            split_keep=d.get("split_keep"),
            remaining=d.get("remaining"),
            retire_reason=d.get("retire_reason") or "consumed",
            note=d.get("note") or "",
            source="dashboard",
        ))


class InventoryMoveView(FilamentChangeView):
    def post(self, request):
        d = request.data
        return Response(inventory.move_inventory(
            self.scope(), request.user,
            reel_codes=d.get("reels") or (),
            stock_items=id_list(d, "stock_items"),
            location=int_value(d, "location"),
            transition=d.get("transition"),
            reason=d.get("reason") or "",
            source="dashboard",
        ))


class InventoryResolveBarcodeView(FilamentView):
    http_method_names = ["post", "options"]

    def post(self, request):
        self.check_view(request)
        return Response(inventory.resolve_barcode(self.scope(), request.data.get("barcode") or ""))


class LabelsBundleView(FilamentView):
    def get(self, request):
        self.check_view(request)
        return Response(labels_config.build_label_bundle(self.plugin))


class LabelsRenderView(FilamentView):
    http_method_names = ["post", "options"]

    def post(self, request):
        self.check_view(request)
        return Response(labels_config.render_preview(self.plugin, self.scope(), request.data))


class LabelsPrintView(FilamentChangeView):
    def post(self, request):
        return Response(labels_config.queue_dashboard_print(self.plugin, self.scope(), request.user, request.data), status=202)


class LabelsJobStatusView(FilamentView):
    def get(self, request, pk):
        self.check_view(request)
        return Response(labels_config.get_print_job_status(pk))


class LabelPrintersView(SettingsAdminView):
    http_method_names = ["get", "post", "options"]

    def get(self, request):
        return Response(labels_config.build_label_bundle(self.plugin))

    def post(self, request):
        bundle = labels_config.save_label_printer(self.plugin, request.user, request.data)
        return Response(bundle)


class LabelPrinterDeleteView(SettingsAdminView):
    def post(self, request, pk):
        return Response(labels_config.delete_label_printer(self.plugin, pk))


class LabelLayoutSaveView(SettingsAdminView):
    def post(self, request):
        return Response(labels_config.save_label_layout(self.plugin, request.user, request.data))


class LabelLayoutResetView(SettingsAdminView):
    def post(self, request):
        return Response(labels_config.reset_label_layout(self.plugin, request.data))


class CollectorReaderBatchRegisterSealedView(CollectorView):
    def post(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_batch_register_sealed(self.plugin, request.user, request.data), status=201)


class CollectorReaderUnlinkedRfidView(CollectorView):
    def get(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_unlinked_rfid_reels(self.plugin, request.query_params))


class CollectorReaderInventoryLocationsView(CollectorView):
    def get(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_inventory_locations(self.plugin, request.query_params))


class CollectorReaderLocationPreviewView(CollectorView):
    def get(self, request, pk):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return _preview_png_response(request, FilamentScope(self.plugin), pk)


class CollectorReaderInventoryItemsView(CollectorView):
    def get(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_inventory_items(self.plugin, request.query_params))


class CollectorReaderInventoryCountView(CollectorView):
    def post(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_inventory_count(self.plugin, request.user, request.data))


class CollectorReaderInventoryMoveView(CollectorView):
    def post(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_inventory_move(self.plugin, request.user, request.data))


class CollectorReaderInventoryResolveBarcodeView(CollectorView):
    def post(self, request):
        key = self.collector_key(request)
        if key is None or key.status != key.Status.APPROVED:
            raise PermissionDenied("The collector key is not approved.")
        return Response(printers.reader_inventory_resolve_barcode(self.plugin, request.data))


VIEWS = {
    "summary": SummaryView,
    "group": GroupView,
    "group-parameters": GroupParametersView,
    "variant-retirements": VariantRetirementsView,
    "attention": AttentionView,
    "locations": LocationsView,
    "open": OpenView,
    "register": RegisterView,
    "batch-register-sealed": BatchRegisterSealedView,
    "unlinked-rfid": UnlinkedRfidReelsView,
    "inventory-locations": InventoryLocationsView,
    "inventory-items": InventoryItemsView,
    "inventory-count": InventoryCountView,
    "inventory-move": InventoryMoveView,
    "inventory-resolve-barcode": InventoryResolveBarcodeView,
    "inventory-location-layouts": InventoryLocationLayoutsView,
    "inventory-location-layout-preview": InventoryLocationLayoutPreviewView,
    "supplier-barcode-link": SupplierBarcodeLinkView,
    "mark-label-printed": MarkLabelPrintedView,
    "labels-bundle": LabelsBundleView,
    "labels-render": LabelsRenderView,
    "labels-print": LabelsPrintView,
    "labels-job-status": LabelsJobStatusView,
    "label-printers": LabelPrintersView,
    "label-printer-delete": LabelPrinterDeleteView,
    "label-layout-save": LabelLayoutSaveView,
    "label-layout-reset": LabelLayoutResetView,
    "split": SplitView,
    "one-package": OnePackageView,
    "accept-quantity": AcceptQuantityView,
    "reel": LookupView,
    "reel-choices": ReelChoicesView,
    "reel-inventory": ReelInventoryView,
    "live-remaining": LiveRemainingView,
    "retire": RetireView,
    "open-sealed": OpenSealedView,
    "mark-sealed": MarkSealedView,
    "remaining": RemainingView,
    "dismiss": DismissView,
    "dismiss-unknown": DismissUnknownView,
    "no-rfid": NoRfidView,
    "rfid-deferred": RfidDeferredView,
    "relink": RelinkView,
    "void": VoidView,
    "reverse": ReverseView,
    "reel-auto": ReelAutoRemainingView,
    "part-auto": PartAutoRemainingView,
    "printers": PrintersView,
    "printer-create": PrinterCreateView,
    "printer-update": PrinterUpdateView,
    "printer-delete": PrinterDeleteView,
    "printer-test": PrinterTestView,
    "printer-certificate": PrinterCertificateView,
    "discovered-dismiss": DiscoveredDismissView,
    "collector-approve": CollectorApproveView,
    "collector-revoke": CollectorRevokeView,
    "ams-update": AmsUpdateView,
    "slot-update": SlotUpdateView,
    "slot-assign": SlotAssignView,
    "slot-clear": SlotClearView,
    "tag-link": TagLinkView,
    "tag-unlink": TagUnlinkView,
    "shelving": ShelvingView,
    "shelve": ShelveView,
    "shelf-create": ShelfCreateView,
    "reel-to-slot": ReelToSlotView,
    "location-sync": LocationSyncView,
    "settings": SettingsView,
    "collector-settings-update": CollectorSettingsUpdateView,
    "collector-command": CollectorCommandView,
    "reader-approve": ReaderApproveView,
    "reader-revoke": ReaderRevokeView,
    "reader-delete": ReaderDeleteView,
    "reader-rename": ReaderRenameView,
    "reader-create": ReaderCreateView,
    "collector-enroll": CollectorEnrollView,
    "collector-config": CollectorConfigView,
    "collector-heartbeat": CollectorHeartbeatView,
    "collector-discovered": CollectorDiscoveredView,
    "collector-certificate": CollectorCertificateView,
    "collector-observations": CollectorObservationView,
    "collector-reader-lookup": CollectorReaderLookupView,
    "collector-reader-alerts": CollectorReaderAlertsView,
    "collector-reader-locations": CollectorReaderLocationsView,
    "collector-reader-remaining": CollectorReaderRemainingView,
    "collector-reader-retire": CollectorReaderRetireView,
    "collector-reader-unretire": CollectorReaderUnretireView,
    "collector-reader-shelve": CollectorReaderShelveView,
    "collector-reader-open-sealed": CollectorReaderOpenSealedView,
    "collector-reader-mark-sealed": CollectorReaderMarkSealedView,
    "collector-reader-dismiss-unknown": CollectorReaderDismissUnknownView,
    "collector-reader-no-rfid": CollectorReaderNoRfidView,
    "collector-reader-rfid-deferred": CollectorReaderRfidDeferredView,
    "collector-reader-mark-label-printed": CollectorReaderMarkLabelPrintedView,
    "collector-reader-supplier-barcode": CollectorReaderSupplierBarcodeView,
    "collector-reader-supplier-barcode-link": CollectorReaderSupplierBarcodeLinkView,
    "collector-reader-accept-quantity": CollectorReaderAcceptQuantityView,
    "collector-reader-unlinked-tags": CollectorReaderUnlinkedTagsView,
    "collector-reader-link-tag": CollectorReaderLinkTagView,
    "collector-reader-register-and-link-tag": CollectorReaderRegisterAndLinkTagView,
    "collector-reader-open-and-link-tag": CollectorReaderOpenAndLinkTagView,
    "collector-reader-open-stock": CollectorReaderOpenStockView,
    "collector-reader-register-sealed": CollectorReaderRegisterSealedView,
    "collector-reader-batch-register-sealed": CollectorReaderBatchRegisterSealedView,
    "collector-reader-unlinked-rfid": CollectorReaderUnlinkedRfidView,
    "collector-reader-inventory-locations": CollectorReaderInventoryLocationsView,
    "collector-reader-location-preview": CollectorReaderLocationPreviewView,
    "collector-reader-inventory-items": CollectorReaderInventoryItemsView,
    "collector-reader-inventory-count": CollectorReaderInventoryCountView,
    "collector-reader-inventory-move": CollectorReaderInventoryMoveView,
    "collector-reader-inventory-resolve-barcode": CollectorReaderInventoryResolveBarcodeView,
    "collector-reader-thumbnail": CollectorReaderThumbnailView,
}
