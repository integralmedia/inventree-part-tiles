"""InvenTree stock locations that follow filament reels.

Printers, AMS units and slots get plugin-managed locations under the opened filament location.
Reels that leave a printer wait in an Unloaded queue until someone shelves them, and a shelf is
any other usable location in the opened tree. Slot placement in the printer registry stays
authoritative: stock is only moved here after a placement actually changes.

Plugin-managed locations carry ``metadata["tileview"] = {"role": ..., "key": ...}`` so they are
found again after a reset, and recreated by Sync if someone deletes them.
"""

import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from stock.models import StockItem, StockLocation, StockLocationType

from .models import AmsUnit, FilamentReel, Printer, ReelEvent, Slot
from .reels import ReelConflict, counted, holds_several, in_stock, location_name, lock_item, lock_reel, user_name
from .scope import AUTO_SLOT_LOCATIONS, PRINTERS_LOCATION, UNLOADED_LOCATION, UNLOADED_REMINDER_HOURS, opened_location
from .stock_hooks import plugin_operation

logger = logging.getLogger("inventree")

META = "tileview"
PRINTERS_NAME = "Printers"
DETACHED_NAME = "Detached AMS"
UNLOADED_NAME = "Unloaded \u2013 needs shelving"
TYPES = {
    "shelf": ("Filament shelf", "Shelf for opened filament reels", "ti:books:outline"),
    "slot": ("Printer slot", "AMS tray or external spool holder (managed by Part Tile View)", "ti:circle-dot:outline"),
    "queue": ("Filament queue", "Opened reels waiting to be shelved", "ti:inbox:outline"),
    "printer": ("Printer", "3D printer (managed by Part Tile View)", "ti:printer:outline"),
    "ams": ("AMS", "Bambu AMS unit (managed by Part Tile View)", "ti:stack-2:outline"),
}


def _setting(plugin, key, default):
    from .printers import setting

    return setting(plugin, key, default)


def auto_enabled(plugin):
    return bool(plugin) and _setting(plugin, AUTO_SLOT_LOCATIONS, True)


def reminder_hours(plugin):
    return max(0, _setting(plugin, UNLOADED_REMINDER_HOURS, 24))


def active_plugin():
    """The running plugin instance, for hooks that InvenTree calls without one."""
    try:
        from plugin.registry import registry

        return registry.get_plugin("tileview")
    except Exception:  # pragma: no cover - registry not ready
        return None


def location_type(kind, create=True):
    name, description, icon = TYPES[kind]
    found = StockLocationType.objects.filter(name=name).first()
    if found is None and create:
        found = StockLocationType.objects.create(name=name, description=description, icon=icon)
    return found


def tagged(role, key=None):
    query = StockLocation.objects.filter(**{f"metadata__{META}__role": role})
    if key is not None:
        query = query.filter(**{f"metadata__{META}__key": key})
    return query.order_by("pk")


def free_name(parent, name, exclude=None, alternative=None):
    """A sibling-unique name; InvenTree refuses duplicate names under one parent."""
    name = (name or "Location")[:100]
    siblings = StockLocation.objects.filter(parent=parent)
    if exclude is not None:
        siblings = siblings.exclude(pk=exclude)
    taken = set(siblings.values_list("name", flat=True))
    if name not in taken:
        return name
    candidates = [f"{name} ({alternative})"] if alternative else []
    candidates += [f"{name} ({n})" for n in range(2, 100)]
    return next(candidate[:100] for candidate in candidates if candidate[:100] not in taken)


class Layout:
    """The opened tree, Printers subtree and Unloaded queue, resolved once per request or ingest."""

    def __init__(self, plugin, *, create=False, root=None, opened_ids=None):
        self.plugin = plugin
        self.created = []
        self.root = root if root is not None else (opened_location(plugin, required=False) if plugin else None)
        self.enabled = self.root is not None and auto_enabled(plugin)
        self.create = create and self.enabled
        self._opened_ids = opened_ids
        self._printer_ids = None
        self.printers = self._resolve(PRINTERS_LOCATION, "printers", PRINTERS_NAME, structural=True)
        self.unloaded = self._resolve(UNLOADED_LOCATION, "unloaded", UNLOADED_NAME, structural=False, kind="queue")

    def _resolve(self, setting_key, role, name, *, structural, kind=None):
        if self.root is None:
            return None
        configured = _setting(self.plugin, setting_key, 0)
        location = StockLocation.objects.filter(pk=configured).first() if configured else None
        if location is None:
            location = tagged(role).first()
        if location is None and self.create:
            location = self.make(self.root, name, role, None, structural=structural, kind=kind)
        return location

    def make(self, parent, name, role, key, *, structural, kind=None, alternative=None):
        location = StockLocation(
            parent=parent, name=free_name(parent, name, alternative=alternative), structural=structural,
            location_type=location_type(kind) if kind else None,
            metadata={META: {"role": role, **({"key": key} if key is not None else {})}},
        )
        location.save()
        self.created.append(location)
        self._printer_ids = None
        self._opened_ids = None
        return location

    def refresh(self):
        self._printer_ids = None
        self._opened_ids = None

    @property
    def opened_ids(self):
        if self._opened_ids is None:
            self._opened_ids = set(self.root.getUniqueChildren().values_list("pk", flat=True)) if self.root else set()
        return self._opened_ids

    @property
    def printer_ids(self):
        if self._printer_ids is None:
            self._printer_ids = (
                set(self.printers.getUniqueChildren().values_list("pk", flat=True)) if self.printers else set()
            )
            # Overridden printer, AMS and slot locations count as printer locations wherever they are.
            for model in (Printer, AmsUnit, Slot):
                self._printer_ids |= set(
                    model.objects.filter(location__isnull=False).values_list("location_id", flat=True)
                )
        return self._printer_ids

    def role(self, location_id):
        """unloaded, printer, root, shelf (anywhere else in the opened tree), outside, or none."""
        if location_id is None:
            return "none"
        if self.unloaded is not None and location_id == self.unloaded.pk:
            return "unloaded"
        if location_id in self.printer_ids:
            return "printer"
        if self.root is not None and location_id == self.root.pk:
            return "root"
        if location_id in self.opened_ids:
            return "shelf"
        return "outside"

    def needs_shelving(self, location_id):
        return self.role(location_id) in ("unloaded", "printer", "root")


# ── Managed printer / AMS / slot locations ──────────────────────────────────

def _reconcile(location, parent, name, alternative=None):
    """Keep a plugin-managed location under its parent with its current name."""
    changed = False
    if location.parent_id != (parent.pk if parent else None):
        location.parent = parent
        changed = True
    wanted = free_name(parent, name, exclude=location.pk, alternative=alternative)
    if location.name != wanted:
        location.name = wanted
        changed = True
    if changed:
        location.save()
    return changed


def _managed(layout, owner, *, parent, name, role, key, structural, kind, alternative=None):
    """Return the owner's location, creating or repairing it when the plugin manages it."""
    current = owner.location if owner.location_id else None
    if current is not None and not owner.location_managed:
        return current
    if current is None:
        current = tagged(role, key).first()
        if current is None:
            if not layout.create or parent is None:
                return None
            current = layout.make(parent, name, role, key, structural=structural, kind=kind, alternative=alternative)
        owner.location = current
        owner.location_managed = True
        owner.save(update_fields=["location", "location_managed"])
    if parent is not None and _reconcile(current, parent, name, alternative):
        layout.refresh()
    return current


def printer_location(layout, printer):
    if printer is None or layout.root is None:
        return None
    parent = layout.printers
    if parent is None and layout.create:
        parent = layout.printers = layout.make(layout.root, PRINTERS_NAME, "printers", None, structural=True)
    return _managed(layout, printer, parent=parent, name=printer.name or printer.serial, role="printer",
                    key=printer.serial, structural=True, kind="printer", alternative=printer.serial[-4:])


def detached_location(layout):
    location = tagged("detached").first()
    if location is None and layout.create and layout.printers is not None:
        location = layout.make(layout.printers, DETACHED_NAME, "detached", None, structural=True)
    return location


def ams_location(layout, unit):
    from .printers import ams_label

    if unit is None or layout.root is None:
        return None
    parent = printer_location(layout, unit.printer) if unit.printer_id and not unit.retired else detached_location(layout)
    return _managed(layout, unit, parent=parent, name=ams_label(unit), role="ams", key=unit.key, structural=True,
                    kind="ams", alternative=unit.serial[-4:] if unit.serial else None)


def slot_location_name(slot):
    if slot.kind == Slot.Kind.EXTERNAL:
        base = {255: "External", 254: "External left"}.get(slot.tray, f"External {slot.tray}")
    else:
        base = f"Slot {slot.tray + 1}"
    return f"{base} \u2013 {slot.name}" if slot.name else base


def slot_location(layout, slot):
    if layout.root is None:
        return None
    if slot.ams_id:
        parent = ams_location(layout, slot.ams)
    elif slot.printer_id:
        parent = printer_location(layout, slot.printer)
    else:
        parent = None
    return _managed(layout, slot, parent=parent, name=slot_location_name(slot), role="slot", key=slot.key,
                    structural=False, kind="slot")


def reconcile_printer(layout, printer):
    """Create or repair the location tree below one printer."""
    printer_location(layout, printer)
    for unit in AmsUnit.objects.filter(printer=printer, retired=False).select_related("printer"):
        ams_location(layout, unit)
    for slot in Slot.objects.filter(printer=printer).select_related("printer", "ams__printer"):
        if slot.ams_id is None or not slot.ams.retired:
            slot_location(layout, slot)


# ── Moving reels ────────────────────────────────────────────────────────────

def note_location(layout, reel, location):
    """Record where a reel's stock now is, its home shelf and its time in the Unloaded queue."""
    reel.location_pk = location.pk if location else None
    reel.location_name = location_name(location)
    role = layout.role(reel.location_pk) if layout is not None else "outside"
    if role == "shelf" and location is not None and not location.structural:
        reel.home_location = location
        reel.home_location_name = location_name(location)
    if role == "unloaded":
        if reel.unloaded_at is None:
            reel.unloaded_at = timezone.now()
            reel.unloaded_notified_at = None
    else:
        reel.unloaded_at = None
        reel.unloaded_notified_at = None


def several(reel, item):
    """A stock entry that probably holds more than this one reel never moves into a printer slot."""
    return holds_several(item.part.units, item.quantity) and not (reel.single_package and not counted(item.part.units))


def move_reel(layout, reel, location, *, user=None, actor="", source="printers", reason="", action=ReelEvent.Action.MOVED):
    """Move a reel's whole stock entry with StockItem.move. Returns True when the stock moved."""
    if location is None or location.structural or reel.status != FilamentReel.Status.ACTIVE:
        return False
    item = lock_item(reel.stock_item_id)
    if item is None or not in_stock(item) or item.location_id == location.pk:
        return False
    if layout.role(location.pk) == "printer" and several(reel, item):
        logger.info("tileview: not moving %s into %s; its stock holds several packages", reel.code, location.pk)
        return False
    before = {"location": item.location_id, "location_name": location_name(item.location)}
    if layout.role(item.location_id) == "shelf" and not item.location.structural:
        # Leaving a shelf (e.g. to be loaded): that shelf is where the reel goes back to.
        reel.home_location = item.location
        reel.home_location_name = location_name(item.location)
    notes = f"Filament reel {reel.code}: {reason}" if reason else f"Filament reel {reel.code}"
    with plugin_operation():
        moved = item.move(location, notes[:250], user)
    if not moved:
        return False
    note_location(layout, reel, location)
    reel.save()
    ReelEvent.objects.create(
        reel_id=reel.pk, action=action, user=user, user_name=user_name(user) or actor[:150], source=source,
        reason=reason, before=before, after={"location": location.pk, "location_name": location_name(location)},
    )
    return True


def to_slot(layout, reel, slot, *, user=None, actor=""):
    from .printers import slot_label
    from .reels import opened_now

    if reel.status == FilamentReel.Status.ACTIVE and reel.sealed:
        opened_now(reel, user, actor=actor, source="printers", reason=f"Loaded in {slot_label(slot)}")
    if not layout.enabled:
        return False
    location = slot_location(layout, slot)
    return move_reel(layout, reel, location, user=user, actor=actor, reason=f"Loaded in {slot_label(slot)}")


def to_unloaded(layout, reel, *, user=None, actor="", reason="Left its printer slot"):
    """Send a reel that left its slot to the Unloaded queue, unless it was already put somewhere else."""
    if not layout.enabled or reel.status != FilamentReel.Status.ACTIVE or Slot.objects.filter(reel_id=reel.pk).exists():
        return False
    item = StockItem.objects.filter(pk=reel.stock_item_id).values_list("location_id", flat=True).first()
    if layout.role(item) != "printer":
        return False
    if layout.unloaded is None and layout.create:
        layout.unloaded = layout.make(layout.root, UNLOADED_NAME, "unloaded", None, structural=False, kind="queue")
    return move_reel(layout, reel, layout.unloaded, user=user, actor=actor, reason=reason)


def apply_moves(layout, placed, departed, *, user=None, actor=""):
    """Move stock after placements changed: {reel_pk: slot} loaded, and reel pks that left a slot."""
    for reel_pk, slot in placed.items():
        reel = FilamentReel.objects.select_for_update().filter(pk=reel_pk).first()
        if reel is not None:
            to_slot(layout, reel, slot, user=user, actor=actor)
    for reel_pk in departed:
        if reel_pk in placed:
            continue
        reel = FilamentReel.objects.select_for_update().filter(pk=reel_pk).first()
        if reel is not None:
            to_unloaded(layout, reel, user=user, actor=actor)


def placements():
    """{slot_pk: (reel_pk, identity)} for every placed slot."""
    return {
        pk: (reel_id, (ns, identity), present)
        for pk, reel_id, ns, identity, present in Slot.objects.filter(reel__isnull=False).values_list(
            "pk", "reel_id", "identity_ns", "identity", "present",
        )
    }


def diff_placements(before):
    """Reels newly placed (with their slot) and reels that physically left a slot since ``before``."""
    after = placements()
    now_in = {reel_pk: slot_pk for slot_pk, (reel_pk, _, _) in after.items()}
    was_in = {reel_pk: slot_pk for slot_pk, (reel_pk, _, _) in before.items()}
    placed_pks = {reel_pk: slot_pk for reel_pk, slot_pk in now_in.items() if was_in.get(reel_pk) != slot_pk}
    slots = Slot.objects.in_bulk(set(placed_pks.values()) | set(before))
    placed = {reel_pk: slots[slot_pk] for reel_pk, slot_pk in placed_pks.items()}
    departed = set()
    for slot_pk, (reel_pk, identity, _) in before.items():
        if reel_pk in now_in:
            continue
        slot = slots.get(slot_pk)
        # A placement cleared while the same spool is still read (tag conflict, retired reel) is not an unload.
        if slot is None or slot.present is False or (slot.identity_ns, slot.identity) != identity:
            departed.add(reel_pk)
    return placed, departed


@transaction.atomic
def return_to_slot(plugin, user, code):
    """Move a placed reel's stock back into its slot location after someone moved it elsewhere."""
    reel = lock_reel(code)
    slot = Slot.objects.select_related("printer", "ams__printer").filter(reel_id=reel.pk).first()
    if slot is None:
        raise ReelConflict(f"{reel.code} is not in a printer slot.")
    layout = Layout(plugin, create=True)
    if not layout.enabled:
        raise ReelConflict("Slot locations are turned off in the Part Tile View settings.")
    location = slot_location(layout, slot)
    item = StockItem.objects.select_related("part").filter(pk=reel.stock_item_id).first()
    if location is not None and item is not None and item.location_id != location.pk and several(reel, item):
        raise ReelConflict(f"{reel.code}'s stock holds several packages. Split it first.")
    to_slot(layout, reel, slot, user=user)
    reel.refresh_from_db()
    return reel


# ── Native InvenTree moves ──────────────────────────────────────────────────

def after_native_move(item, location, user):
    """A reel's stock was moved in InvenTree: follow it, and drop a manual slot assignment it left."""
    from django.apps import apps

    Reel = apps.get_model("tile_view_plugin", "FilamentReel")
    Event = apps.get_model("tile_view_plugin", "ReelEvent")
    SlotModel = apps.get_model("tile_view_plugin", "Slot")
    PrinterEventModel = apps.get_model("tile_view_plugin", "PrinterEvent")
    reel = Reel.objects.select_for_update().filter(stock_item_id=item.pk, status=Reel.Status.ACTIVE).first()
    if reel is None or reel.location_pk == location.pk:
        return
    plugin = active_plugin()
    layout = Layout(plugin) if plugin is not None else None
    before = {"location": reel.location_pk, "location_name": reel.location_name}
    note_location(layout, reel, location)
    reel.save()
    Event.objects.create(
        reel_id=reel.pk, action=Event.Action.MOVED, user=user, user_name=user_name(user), source="inventree",
        reason="Moved in InvenTree", before=before, after={"location": location.pk, "location_name": location_name(location)},
    )
    if reel.opened_at is None and layout is not None and location.pk in layout.opened_ids:
        reel.opened_at = timezone.now()
        reel.save(update_fields=["opened_at"])
        Event.objects.create(
            reel_id=reel.pk, action=Event.Action.OPENED, user=user, user_name=user_name(user), source="inventree",
            reason="Moved into the opened location in InvenTree", before={"sealed": True} | before,
            after={"sealed": False, "location": location.pk, "location_name": location_name(location)},
        )
    for slot in SlotModel.objects.select_for_update().filter(reel_id=reel.pk, reel_source=SlotModel.Source.MANUAL):
        if slot.location_id == location.pk:
            continue
        slot.reel = None
        slot.reel_source = SlotModel.Source.NONE
        slot.reel_since = None
        slot.save(update_fields=["reel", "reel_source", "reel_since"])
        PrinterEventModel.objects.create(
            kind="slot_cleared", user=user, user_name=user_name(user), printer_id=slot.printer_id, slot_id=slot.pk,
            reel_id=reel.pk, message=f"{reel.code} was moved out of its slot in InvenTree; manual assignment cleared",
        )


# ── Shelving ────────────────────────────────────────────────────────────────

def shelf_destination(layout, pk):
    location = StockLocation.objects.filter(pk=pk).first() if pk not in (None, "") else None
    if location is None:
        raise ValidationError({"location": "Choose a shelf."})
    if layout.role(location.pk) != "shelf":
        raise ValidationError({"location": "Choose a shelf inside the opened filament location, outside Printers and Unloaded."})
    if location.structural:
        raise ValidationError({"location": "Structural locations cannot hold stock. Choose a shelf inside it."})
    return location


def shelves(layout):
    """Every location reels can be shelved in, with the filament-shelf type flagged."""
    shelf_type = location_type("shelf", create=False)
    rows = StockLocation.objects.filter(pk__in=layout.opened_ids, structural=False).order_by("pathstring")
    return [
        {"pk": location.pk, "name": location.name, "path": location_name(location),
         "typed": shelf_type is not None and location.location_type_id == shelf_type.pk}
        for location in rows if layout.role(location.pk) == "shelf"
    ]


def shelf_parents(layout):
    """Where a new shelf can be created: the opened location and any shelf area inside it."""
    rows = StockLocation.objects.filter(pk__in=layout.opened_ids).order_by("pathstring")
    return [{"pk": location.pk, "path": location_name(location)} for location in rows
            if layout.role(location.pk) in ("root", "shelf")]


def _clear_for_shelving(reel, user):
    from .printers import clear_placement, event, slot_label

    for slot in Slot.objects.select_for_update(of=("self",)).select_related("printer", "ams").filter(reel_id=reel.pk):
        loaded = slot.present is True and not (slot.ams_id and slot.ams.missing_since)
        if slot.reel_source == Slot.Source.RFID and loaded:
            raise ReelConflict(f"{reel.code} is still loaded in {slot_label(slot)}. Take it out of the printer first.")
        clear_placement(slot)
        slot.save()
        event("slot_cleared", audit=True, user=user, printer=slot.printer, slot=slot, reel=reel,
              message=f"{reel.code} was shelved; cleared from {slot_label(slot)}")


@transaction.atomic
def shelve(plugin, scope, user, *, reels=(), stock_items=(), location, source="dashboard"):
    """Put reels (by code) and opened stock without a reel ID on a shelf.

    The service behind the dashboard's quick shelving; a future barcode handler calls it the same way.
    """
    if not reels and not stock_items:
        raise ValidationError({"reels": "Choose at least one reel or stock item."})
    if len(reels) + len(stock_items) > 200:
        raise ValidationError({"reels": "Shelve at most 200 items at once."})
    layout = Layout(plugin, create=True)
    destination = shelf_destination(layout, location)
    moved, unchanged = [], []
    for code in reels:
        reel = lock_reel(code)
        if reel.status != FilamentReel.Status.ACTIVE:
            raise ReelConflict(f"{reel.code} is {reel.get_status_display().lower()}; only active reels can be shelved.")
        _clear_for_shelving(reel, user)
        item = lock_item(reel.stock_item_id)
        if item is None or not in_stock(item):
            raise ReelConflict(f"{reel.code} has no stock in InvenTree. Review it first.")
        if item.location_id == destination.pk:
            note_location(layout, reel, destination)
            reel.save()
            unchanged.append(reel.code)
            continue
        if not move_reel(layout, reel, destination, user=user, source=source, action=ReelEvent.Action.SHELVED,
                         reason=f"Shelved in {location_name(destination)}"):
            raise ReelConflict(f"InvenTree did not move {reel.code}.")
        moved.append(reel.code)
    for pk in stock_items:
        item = lock_item(pk)
        if item is None or not in_stock(item):
            raise NotFound(f"Stock item {pk} is not in stock.")
        if not scope.part_in_scope(item.part) or layout.role(item.location_id) not in ("unloaded", "printer", "root", "shelf"):
            raise ValidationError({"stock_items": f"Stock item {pk} is not opened filament."})
        if FilamentReel.objects.filter(stock_item=item, status=FilamentReel.Status.ACTIVE).exists():
            raise ValidationError({"stock_items": f"Stock item {pk} has a reel ID; shelve it by reel."})
        if item.location_id == destination.pk:
            unchanged.append(f"#{pk}")
            continue
        with plugin_operation():
            if not item.move(destination, f"Shelved in {location_name(destination)}"[:250], user):
                raise ReelConflict(f"InvenTree did not move stock item {pk}.")
        moved.append(f"#{pk}")
    return {"moved": moved, "unchanged": unchanged, "location": {"pk": destination.pk, "name": location_name(destination)}}


@transaction.atomic
def create_shelf(plugin, user, data):
    layout = Layout(plugin, create=True)
    name = (data.get("name") or "").strip()
    if not name:
        raise ValidationError({"name": "Enter a name."})
    if len(name) > 100:
        raise ValidationError({"name": "Use at most 100 characters."})
    parent_pk = data.get("parent") or (layout.root.pk if layout.root else None)
    parent = StockLocation.objects.filter(pk=parent_pk).first()
    if parent is None or layout.role(parent.pk) not in ("root", "shelf"):
        raise ValidationError({"parent": "Create shelves inside the opened filament location, outside Printers and Unloaded."})
    if StockLocation.objects.filter(parent=parent, name=name).exists():
        raise ValidationError({"name": "A location with that name already exists there."})
    location = StockLocation(parent=parent, name=name, description=(data.get("description") or "")[:250],
                             location_type=location_type("shelf"))
    location.save()
    return {"pk": location.pk, "name": location.name, "path": location_name(location)}


# ── Unloaded queue ──────────────────────────────────────────────────────────

def loose_stock_needs_shelving(layout, location_id):
    return location_id in layout.opened_ids and layout.role(location_id) in ("root", "unloaded")


def queue(plugin, scope):
    """Reels and reel-less opened stock waiting to be shelved, oldest first."""
    from .printers import reel_placements

    layout = scope.layout
    if layout.root is None:
        return {"enabled": False, "reels": [], "stock": [], "shelves": [], "parents": []}
    waiting = [pk for pk in layout.opened_ids if layout.needs_shelving(pk)]
    items = list(StockItem.objects.filter(StockItem.IN_STOCK_FILTER, location_id__in=waiting)
                 .select_related("part", "location").order_by("pk"))
    reels = {reel.stock_item_id: reel for reel in FilamentReel.objects.filter(
        stock_item_id__in=[item.pk for item in items], status=FilamentReel.Status.ACTIVE,
    ).select_related("home_location")}
    placed = reel_placements([reel.pk for reel in reels.values()], plugin)
    rows, stock = [], []
    now = timezone.now()
    for item in items:
        reel = reels.get(item.pk)
        if reel is None:
            if scope.part_in_scope(item.part) and loose_stock_needs_shelving(layout, item.location_id):
                stock.append({"pk": item.pk, "part": {"pk": item.part_id, "name": item.part.full_name},
                              "quantity": str(item.quantity.normalize()), "location": location_name(item.location),
                              "location_pk": item.location_id})
            continue
        if reel.pk in placed or reel.sealed:
            continue
        rows.append({
            "code": reel.code, "part": {"pk": reel.part_pk, "name": reel.part_name}, "kind": reel.kind,
            "location": location_name(item.location), "location_pk": item.location_id,
            "role": layout.role(item.location_id),
            "unloaded_since": reel.unloaded_at.isoformat() if reel.unloaded_at else None,
            "hours": round((now - reel.unloaded_at).total_seconds() / 3600, 1) if reel.unloaded_at else None,
            "home": home_payload(reel),
        })
    rows.sort(key=lambda row: (row["unloaded_since"] or "9999", row["code"]))
    return {
        "enabled": layout.enabled,
        "unloaded": {"pk": layout.unloaded.pk, "name": location_name(layout.unloaded)} if layout.unloaded else None,
        "reminder_hours": reminder_hours(plugin),
        "reels": rows,
        "stock": stock,
        "shelves": shelves(layout),
        "parents": shelf_parents(layout),
    }


def home_payload(reel):
    if not reel.home_location_id:
        return None
    return {"pk": reel.home_location_id, "name": reel.home_location_name}


def shelving(layout, reel, item, placement, available):
    """Shelving facts for a reel payload; ``needed`` drives the red reel-ID pill."""
    location_id = item.location_id if item is not None else None
    role = layout.role(location_id)
    slot_location_pk = placement.get("location") if placement else None
    return {
        "needed": bool(available and not reel.sealed and placement is None and layout.needs_shelving(location_id)),
        "role": role,
        "unloaded_since": reel.unloaded_at.isoformat() if reel.unloaded_at and role == "unloaded" else None,
        "home": home_payload(reel),
        "slot_location": slot_location_pk,
        "slot_mismatch": bool(available and slot_location_pk and location_id != slot_location_pk),
    }


def remind(plugin, layout):
    """Notify once per reminder period about reels that have waited in Unloaded too long."""
    from .printers import notify

    hours = reminder_hours(plugin)
    if not hours or layout.unloaded is None:
        return
    now = timezone.now()
    due = now - timedelta(hours=hours)
    waiting = FilamentReel.objects.select_for_update().filter(
        status=FilamentReel.Status.ACTIVE, unloaded_at__lte=due, location_pk=layout.unloaded.pk,
    ).exclude(unloaded_notified_at__gt=due)
    codes = []
    for reel in waiting:
        codes.append(reel.code)
        reel.unloaded_notified_at = now
        reel.save(update_fields=["unloaded_notified_at"])
    if codes:
        listed = ", ".join(sorted(codes)[:20]) + ("\u2026" if len(codes) > 20 else "")
        plural = "s" if len(codes) != 1 else ""
        notify(plugin, f"unloaded-{int(now.timestamp())}", "Filament waiting to be shelved",
               f"{len(codes)} reel{plural} waited over {hours} h in {layout.unloaded.name}: {listed}")


# ── Overrides and sync ──────────────────────────────────────────────────────

def override(layout, owner, data, *, slot=False):
    """Apply a staff location override ("location": pk) or "location_reset" to a printer, AMS or slot."""
    if data.get("location_reset"):
        owner.location = None
        owner.location_managed = True
        owner.save(update_fields=["location", "location_managed"])
        layout.refresh()
        return "location reset"
    if "location" not in data:
        return None
    location = StockLocation.objects.filter(pk=data.get("location")).first() if data.get("location") else None
    if location is None or location.pk not in layout.opened_ids or location.pk == getattr(layout.root, "pk", None):
        raise ValidationError({"location": "Choose a location inside the opened filament location."})
    if layout.unloaded is not None and location.pk == layout.unloaded.pk:
        raise ValidationError({"location": "The Unloaded queue cannot be a printer location."})
    if slot and location.structural:
        raise ValidationError({"location": "Slot locations hold stock, so they cannot be structural."})
    owner.location = location
    owner.location_managed = False
    owner.save(update_fields=["location", "location_managed"])
    layout.refresh()
    return "location"


def sync(plugin, user, *, dry_run=False):
    """Create or repair every printer location, then put stock where the registry says it is.

    Moves placed reels into their slots, sends reels that left a printer to Unloaded, queues
    stock sitting directly in the opened location, and types untyped shelves. Idempotent.
    """
    actions = []
    with transaction.atomic():
        layout = Layout(plugin, create=True)
        if not layout.enabled:
            raise ValidationError({"detail": "Turn on \"Move reels with printer slots\" in the Part Tile View settings first."})
        actor = user_name(user)
        detached_location(layout)
        for printer in Printer.objects.all():
            reconcile_printer(layout, printer)
        for unit in AmsUnit.objects.filter(Q_detached()).select_related("printer"):
            ams_location(layout, unit)
        layout.refresh()
        for location in layout.created:
            actions.append({"kind": "created", "text": f"Created {location_name(location)}"})
        for slot in Slot.objects.filter(reel__isnull=False, reel__status=FilamentReel.Status.ACTIVE).select_related(
            "reel", "printer", "ams__printer",
        ):
            reel = FilamentReel.objects.select_for_update().get(pk=slot.reel_id)
            location = slot_location(layout, slot)
            if location is None:
                continue
            item = StockItem.objects.select_related("part").filter(pk=reel.stock_item_id).first()
            if item is not None and item.location_id != location.pk and several(reel, item):
                actions.append({"kind": "skipped", "text": f"{reel.code} holds several packages; split it before it can move into its slot"})
            elif move_reel(layout, reel, location, user=user, actor=actor, reason="Location sync: in its printer slot"):
                actions.append({"kind": "moved", "text": f"{reel.code} \u2192 {location_name(location)}"})
        placed = set(Slot.objects.filter(reel__isnull=False).values_list("reel_id", flat=True))
        if layout.unloaded is None:
            layout.unloaded = layout.make(layout.root, UNLOADED_NAME, "unloaded", None, structural=False, kind="queue")
            actions.append({"kind": "created", "text": f"Created {location_name(layout.unloaded)}"})
        loose = StockItem.objects.filter(StockItem.IN_STOCK_FILTER, location_id__in=[
            pk for pk in layout.opened_ids if layout.role(pk) in ("root", "printer")
        ]).order_by("pk")
        for item in loose:
            reel = FilamentReel.objects.select_for_update().filter(stock_item=item, status=FilamentReel.Status.ACTIVE).first()
            if reel is not None:
                if reel.pk in placed:
                    continue
                if move_reel(layout, reel, layout.unloaded, user=user, actor=actor, reason="Location sync: not in a printer"):
                    actions.append({"kind": "moved", "text": f"{reel.code} \u2192 {layout.unloaded.name}"})
                continue
            if layout.role(item.location_id) == "printer" and Slot.objects.filter(location_id=item.location_id).exists():
                continue  # unregistered stock in a slot is flagged on the Printers panel, not moved
            with plugin_operation():
                if item.move(layout.unloaded, "Location sync: opened filament waiting to be shelved", user):
                    actions.append({"kind": "moved", "text": f"Stock #{item.pk} ({item.part.full_name}) \u2192 {layout.unloaded.name}"})
        shelf_type = location_type("shelf")
        for location in StockLocation.objects.filter(pk__in=layout.opened_ids, structural=False, location_type__isnull=True):
            if layout.role(location.pk) == "shelf":
                location.location_type = shelf_type
                location.save()
                actions.append({"kind": "typed", "text": f"Marked {location_name(location)} as a filament shelf"})
        if dry_run:
            transaction.set_rollback(True)
    return {"dry_run": dry_run, "actions": actions}


def Q_detached():
    from django.db.models import Q

    return Q(printer__isnull=True) | Q(retired=True)
